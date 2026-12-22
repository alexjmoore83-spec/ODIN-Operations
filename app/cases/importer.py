"""
Investigation Case Bundle Importer.
Validates archive integrity, parses .odin-case packages, checks tamper status,
and transactionally reconstructs the complete investigation in the destination database.
"""

import json
import os
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Any, Union, Optional, Set
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database.models import (
    Investigation,
    Hypothesis,
    EvidenceHypothesisEvaluation,
    Evidence,
    Document,
    DocumentAppearance,
    Source,
    AnalyticFinding,
)
from app.cases.bundle import (
    BUNDLE_FORMAT_VERSION,
    DATA_FILES,
    METADATA_FILES,
    ALL_BUNDLE_FILES,
    MAX_BUNDLE_ENTRIES,
    MAX_SINGLE_FILE_BYTES,
    MAX_TOTAL_UNCOMPRESSED_BYTES,
    canonical_json_loads,
)
from app.cases.integrity import verify_bundle_integrity
from app.cases.exporter import find_secret_pattern, authorize_case_bundle_operation
from app.cases.exceptions import (
    CaseBundleError,
    IntegrityVerificationError,
    SecurityValidationError,
    UnsupportedBundleVersionError,
    EVIDConflictError,
    InvestigationCollisionError,
    CorruptedBundleError,
    TamperDetectedError,
)
from app.investigations.ach import compute_ach_matrix
from app.core.security import compute_sha256
from app.core.logging import get_logger

logger = get_logger("cases.importer")


def parse_iso_datetime(val: Optional[str]) -> Optional[datetime]:
    """Parse ISO 8601 string to timezone-aware UTC datetime."""
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def safe_read_bundle_archive(bundle_path: Path) -> Dict[str, bytes]:
    """
    Safely open and read all members of a case bundle archive into memory.
    
    Protections:
    1. Rejects archives with more than MAX_BUNDLE_ENTRIES members.
    2. Rejects members exceeding MAX_SINGLE_FILE_BYTES.
    3. Rejects archives with total payload exceeding MAX_TOTAL_UNCOMPRESSED_BYTES.
    4. Rejects symlinks and unusual attribute flags.
    5. Rejects path traversal attempts (../, ..\\, absolute paths, drive letters).
    6. Rejects nested subdirectories (bundle is strictly flat).
    """
    if not bundle_path.exists():
        raise CaseBundleError(f"Bundle file not found: '{bundle_path}'")

    if not zipfile.is_zipfile(bundle_path):
        raise CorruptedBundleError(f"File '{bundle_path}' is not a valid ZIP archive.")

    file_bytes_map: Dict[str, bytes] = {}
    total_uncompressed_bytes = 0

    try:
        with zipfile.ZipFile(bundle_path, mode="r") as zf:
            infolist = zf.infolist()
            if len(infolist) > MAX_BUNDLE_ENTRIES:
                raise SecurityValidationError(
                    f"Archive exceeds maximum member count ({len(infolist)} > {MAX_BUNDLE_ENTRIES})."
                )

            for info in infolist:
                # Check for symlink
                if (info.external_attr >> 16) & 0o120000 == 0o120000:
                    raise SecurityValidationError(
                        f"Archive contains prohibited symlink entry: '{info.filename}'"
                    )

                fname = info.filename
                if fname in file_bytes_map:
                    raise SecurityValidationError(
                        f"Archive contains duplicate member name: '{fname}'"
                    )
                # Path traversal protections
                if ".." in fname.split("/") or ".." in fname.split("\\"):
                    raise SecurityValidationError(
                        f"Path traversal detected in archive entry: '{fname}'"
                    )
                if os.path.isabs(fname) or fname.startswith("/") or fname.startswith("\\") or ":" in fname:
                    raise SecurityValidationError(
                        f"Prohibited absolute or rooted path in archive entry: '{fname}'"
                    )
                if "/" in fname or "\\" in fname:
                    raise SecurityValidationError(
                        f"Prohibited directory hierarchy in bundle entry: '{fname}'"
                    )

                # Size limits (decompression bomb defense)
                if info.file_size > MAX_SINGLE_FILE_BYTES:
                    raise SecurityValidationError(
                        f"Archive entry '{fname}' exceeds single file size limit ({info.file_size} > {MAX_SINGLE_FILE_BYTES})."
                    )

                total_uncompressed_bytes += info.file_size
                if total_uncompressed_bytes > MAX_TOTAL_UNCOMPRESSED_BYTES:
                    raise SecurityValidationError(
                        f"Archive total uncompressed payload exceeds limit ({total_uncompressed_bytes} > {MAX_TOTAL_UNCOMPRESSED_BYTES})."
                    )

                # Read entry bytes
                file_bytes_map[fname] = zf.read(info)
    except (SecurityValidationError, CorruptedBundleError):
        raise
    except zipfile.BadZipFile as e:
        raise CorruptedBundleError(f"Bad or damaged zip archive: {e}")
    except Exception as e:
        raise CorruptedBundleError(f"Failed to read case bundle archive: {e}")

    return file_bytes_map


IMPORTED_VALIDATED_NOTE = "Imported; originally validated in source bundle — requires local re-validation"
IMPORTED_UNVALIDATED_NOTE = "Imported; not validated in source bundle — requires local validation"
_EVID_TOKEN_RE = re.compile(r"EVID-\d{6,}")


def _mint_local_evidence_token(session: Session, reserved: Set[str]) -> str:
    """
    Mint a fresh EVID token using the same sequencing rule as
    app.evidence.provenance.create_evidence_item (max(Evidence.id)+1, skipping collisions).
    create_evidence_item itself commits, which would break import atomicity, so the
    token derivation is mirrored here and the row is inserted inside the import transaction.
    """
    max_id = session.query(func.max(Evidence.id)).scalar() or 0
    next_id = max_id + 1
    while True:
        token = Evidence.format_evidence_id(next_id)
        if token not in reserved and session.query(Evidence.id).filter_by(evidence_id=token).first() is None:
            reserved.add(token)
            return token
        next_id += 1


def _remap_tokens_in_text(text: Optional[str], token_map: Dict[str, str]) -> Optional[str]:
    if not text or not token_map:
        return text
    return _EVID_TOKEN_RE.sub(lambda m: token_map.get(m.group(0), m.group(0)), text)


def _rescope_appearance_metadata(raw: Any, local_investigation_id: int) -> str:
    """
    Rewrite investigation scoping in imported appearance metadata so imported documents are
    attributed to the newly created local investigation, never to whatever investigation ID
    happened to exist in the source database.
    """
    if raw is None:
        return "{}"
    if isinstance(raw, dict):
        meta = dict(raw)
    else:
        try:
            meta = json.loads(raw)
        except Exception:
            return raw if isinstance(raw, str) else "{}"
        if not isinstance(meta, dict):
            return raw if isinstance(raw, str) else "{}"
    if "investigation_id" in meta or "investigation_ids" in meta:
        meta["source_bundle_investigation_ids"] = (
            meta.get("investigation_ids")
            if isinstance(meta.get("investigation_ids"), list)
            else ([meta["investigation_id"]] if meta.get("investigation_id") is not None else [])
        )
        meta["investigation_id"] = local_investigation_id
        meta["investigation_ids"] = [local_investigation_id]
        return json.dumps(meta)
    return raw if isinstance(raw, str) else json.dumps(meta)


def _attach_investigation_to_existing_appearance(app: DocumentAppearance, local_investigation_id: int) -> None:
    try:
        meta = json.loads(app.raw_metadata or "{}")
    except Exception:
        return
    if not isinstance(meta, dict):
        return
    ids = meta.get("investigation_ids")
    if not isinstance(ids, list):
        ids = [meta["investigation_id"]] if meta.get("investigation_id") is not None else []
    if local_investigation_id not in ids:
        ids.append(local_investigation_id)
        meta["investigation_ids"] = ids
        app.raw_metadata = json.dumps(meta)


def import_investigation_bundle(
    session: Session,
    bundle_path: Union[str, Path],
    collision_strategy: str = "new_investigation",
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Investigation:
    """
    Import an entire investigation bundle into the destination database transactionally.
    
    Guarantees:
    1. Validates archive security (zip-slip, bomb, symlink defenses).
    2. Validates manifest, format version, individual file SHA-256 hashes, and deterministic root hash.
    3. Strictly checks tamper status; rejects altered or corrupted archives with zero DB changes.
    4. Recomputes every Document's SHA-256 from its text; bundle-declared hashes are never trusted.
    5. Scans every component for credential patterns (same scanner as export).
    6. Never links imported material to another local case: EVID tokens that already exist
       locally are re-minted and all references (evaluations, findings) are remapped.
    7. Imported findings arrive with analyst_validated=False (origin recorded in methodology).
    8. 100% transactional: any validation or insertion error triggers complete rollback.
    9. Role boundary: requires an Administrator ``user``; ``user=None`` fails closed unless the
       explicit ``system_context=True`` keyword is passed.
    """
    authorize_case_bundle_operation(user, system_context, "import")

    b_path = Path(bundle_path)
    file_bytes_map = safe_read_bundle_archive(b_path)

    # 1. Parse manifest.json and integrity.json
    if "manifest.json" not in file_bytes_map:
        raise CorruptedBundleError("Bundle is missing required 'manifest.json'.")
    if "integrity.json" not in file_bytes_map:
        raise CorruptedBundleError("Bundle is missing required 'integrity.json'.")

    try:
        manifest = canonical_json_loads(file_bytes_map["manifest.json"].decode("utf-8"))
    except Exception as e:
        raise CorruptedBundleError(f"Failed to parse 'manifest.json': {e}")

    try:
        integrity_doc = canonical_json_loads(file_bytes_map["integrity.json"].decode("utf-8"))
    except Exception as e:
        raise CorruptedBundleError(f"Failed to parse 'integrity.json': {e}")

    # 2. Bundle Format Version Validation
    fmt_ver = manifest.get("bundle_format_version", "")
    major_ver = fmt_ver.split(".")[0] if fmt_ver else ""
    if major_ver != "1":
        raise UnsupportedBundleVersionError(
            f"Unsupported bundle format version '{fmt_ver}'. This platform supports '1.x' bundles."
        )

    # 3. Cryptographic Integrity & Tamper Verification
    verify_bundle_integrity(file_bytes_map, manifest, integrity_doc)

    # 3b. Credential scan (imports are held to the same zero-secret standard as exports)
    for fname in DATA_FILES:
        payload = file_bytes_map[fname].decode("utf-8", errors="replace")
        if find_secret_pattern(payload) is not None:
            raise SecurityValidationError(
                f"Import refused: potential credential or secret pattern detected in '{fname}'."
            )

    # 4. Parse substantive JSON datasets
    try:
        inv_data = canonical_json_loads(file_bytes_map["investigation.json"].decode("utf-8"))
        hyps_data = canonical_json_loads(file_bytes_map["hypotheses.json"].decode("utf-8"))
        evals_data = canonical_json_loads(file_bytes_map["evaluations.json"].decode("utf-8"))
        ev_data = canonical_json_loads(file_bytes_map["evidence.json"].decode("utf-8"))
        docs_data = canonical_json_loads(file_bytes_map["documents.json"].decode("utf-8"))
        apps_data = canonical_json_loads(file_bytes_map["appearances.json"].decode("utf-8"))
        sources_data = canonical_json_loads(file_bytes_map["sources.json"].decode("utf-8"))
        findings_data = canonical_json_loads(file_bytes_map["findings.json"].decode("utf-8"))
    except Exception as e:
        raise CorruptedBundleError(f"Failed to parse case bundle JSON components: {e}")

    # 4b. Recompute canonical document hashes from text; reject any mismatch.
    for d in docs_data:
        declared = d.get("content_hash") if isinstance(d, dict) else None
        text = d.get("text") if isinstance(d, dict) else None
        if not isinstance(text, str) or not declared:
            raise TamperDetectedError("Bundle document is missing text or content_hash.")
        recomputed = compute_sha256(text)
        if recomputed != declared:
            raise TamperDetectedError(
                f"Document content hash mismatch: bundle declares {str(declared)[:16]}..., "
                f"SHA-256 of text is {recomputed[:16]}.... Refusing to import."
            )

    # 5. Collision & Duplicate Checks
    if collision_strategy == "reject_duplicate":
        existing_inv = session.query(Investigation).filter_by(title=inv_data.get("title")).first()
        if existing_inv:
            raise InvestigationCollisionError(
                f"Investigation with title '{inv_data.get('title')}' already exists in database (ID #{existing_inv.id})."
            )

    # 6. EVID Token Integrity Check against existing database
    tokens_to_remint: Set[str] = set()
    for ev_item in ev_data:
        token = ev_item["evidence_id"]
        existing_ev = session.query(Evidence).filter_by(evidence_id=token).first()
        if existing_ev:
            # Check content hash and excerpt match
            existing_hash = existing_ev.document.content_hash if existing_ev.document else None
            imported_hash = ev_item.get("document_content_hash")
            if existing_hash != imported_hash or existing_ev.excerpt.strip() != ev_item.get("excerpt", "").strip():
                raise EVIDConflictError(
                    f"Conflicting EVID token '{token}' already exists in database with different content or hash."
                )
            if existing_ev.investigation_id is not None and collision_strategy == "reject_duplicate":
                raise InvestigationCollisionError(
                    f"Evidence '{token}' is already attached to existing Investigation #{existing_ev.investigation_id}."
                )
            # Same content but the token is already in use locally: the imported case gets its
            # own Evidence row under a freshly minted token.
            tokens_to_remint.add(token)

    # -------------------------------------------------------------------------
    # TRANSACTIONAL RECONSTRUCTION PHASE
    # -------------------------------------------------------------------------
    try:
        # Step A: Create Investigation
        title_to_use = inv_data["title"]
        if collision_strategy == "new_investigation":
            existing_cnt = session.query(Investigation).filter(
                Investigation.title.startswith(inv_data["title"])
            ).count()
            if existing_cnt > 0 and session.query(Investigation).filter_by(title=title_to_use).first():
                title_to_use = f"{inv_data['title']} (Imported #{existing_cnt + 1})"

        created_ts = parse_iso_datetime(inv_data.get("created_at")) or datetime.now(timezone.utc)
        new_inv = Investigation(
            title=title_to_use,
            research_question=inv_data.get("research_question", "Imported Investigation"),
            status=inv_data.get("status", "OPEN"),
            created_at=created_ts,
        )
        session.add(new_inv)
        session.flush()

        # Step B: Sources
        source_map: Dict[str, Source] = {}
        for s in sources_data:
            s_name = s["name"]
            s_plat = s.get("platform", "unknown")
            existing_src = session.query(Source).filter_by(name=s_name, platform=s_plat).first()
            if not existing_src:
                existing_src = Source(
                    name=s_name,
                    platform=s_plat,
                    url=s.get("url"),
                    source_type=s.get("source_type", "public_web"),
                    collection_timestamp=parse_iso_datetime(s.get("collection_timestamp")) or datetime.now(timezone.utc),
                    publication_timestamp=parse_iso_datetime(s.get("publication_timestamp")) or datetime.now(timezone.utc),
                )
                session.add(existing_src)
                session.flush()
            source_map[s_name] = existing_src

        # Step C: Canonical Documents (hash already recomputed and verified above;
        # existing local canonical documents are reused and never modified)
        doc_map: Dict[str, Document] = {}
        for d in docs_data:
            c_hash = compute_sha256(d["text"])
            existing_doc = session.query(Document).filter_by(content_hash=c_hash).first()
            if not existing_doc:
                src = source_map.get(d.get("source_name"))
                existing_doc = Document(
                    source_id=src.id if src else None,
                    content_hash=c_hash,
                    title=d.get("title", ""),
                    text=d["text"],
                    author=d.get("author", "unknown"),
                    platform=d.get("platform", "unknown"),
                    url=d.get("url"),
                    publication_timestamp=parse_iso_datetime(d.get("publication_timestamp")) or datetime.now(timezone.utc),
                    collection_timestamp=parse_iso_datetime(d.get("collection_timestamp")) or datetime.now(timezone.utc),
                    language=d.get("language", "en"),
                )
                session.add(existing_doc)
                session.flush()
            doc_map[c_hash] = existing_doc

        # Step D: Document Appearances (Syndication preservation)
        for app in apps_data:
            doc_hash = app.get("document_content_hash")
            doc = doc_map.get(doc_hash)
            if not doc:
                continue

            app_plat = app.get("platform", "unknown")
            app_author = app.get("author", "unknown")
            app_url = app.get("url")
            pub_ts = parse_iso_datetime(app.get("publication_timestamp")) or datetime.now(timezone.utc)

            existing_app = session.query(DocumentAppearance).filter_by(
                document_id=doc.id,
                platform=app_plat,
                author=app_author,
                url=app_url,
            ).first()

            if not existing_app:
                src = source_map.get(app.get("source_name"))
                new_app = DocumentAppearance(
                    document_id=doc.id,
                    source_id=src.id if src else None,
                    platform=app_plat,
                    author=app_author,
                    url=app_url,
                    headline=app.get("headline"),
                    publication_timestamp=pub_ts,
                    collection_timestamp=parse_iso_datetime(app.get("collection_timestamp")) or datetime.now(timezone.utc),
                    raw_metadata=_rescope_appearance_metadata(app.get("raw_metadata", "{}"), new_inv.id),
                )
                session.add(new_app)
                session.flush()
            else:
                _attach_investigation_to_existing_appearance(existing_app, new_inv.id)
                session.flush()

        # Step E: Evidence Records (always new rows owned by the imported investigation)
        reserved_tokens: Set[str] = {ev["evidence_id"] for ev in ev_data}
        token_map: Dict[str, str] = {}
        for ev in ev_data:
            orig_token = ev["evidence_id"]
            token = orig_token
            if orig_token in tokens_to_remint:
                token = _mint_local_evidence_token(session, reserved_tokens)
                token_map[orig_token] = token
            doc = doc_map.get(ev.get("document_content_hash"))
            src = source_map.get(ev.get("source_name"))
            notes = ev.get("analyst_notes")
            if token != orig_token:
                remint_note = f"[Imported as {token}; source bundle token {orig_token}]"
                notes = f"{notes} {remint_note}".strip() if notes else remint_note
            new_ev = Evidence(
                evidence_id=token,
                investigation_id=new_inv.id,
                document_id=doc.id if doc else None,
                source_id=src.id if src else None,
                excerpt=ev.get("excerpt", ""),
                evidence_type=ev.get("evidence_type", "text_excerpt"),
                collected_at=parse_iso_datetime(ev.get("collected_at")) or datetime.now(timezone.utc),
                analyst_notes=notes,
            )
            session.add(new_ev)
            session.flush()

        # Step F: Hypotheses
        hyp_map: Dict[int, Hypothesis] = {}
        for h in hyps_data:
            new_hyp = Hypothesis(
                investigation_id=new_inv.id,
                title=h["title"],
                description=h["description"],
                status=h.get("status", "ACTIVE"),
                created_at=parse_iso_datetime(h.get("created_at")) or datetime.now(timezone.utc),
                updated_at=parse_iso_datetime(h.get("updated_at")) or datetime.now(timezone.utc),
            )
            session.add(new_hyp)
            session.flush()
            hyp_map[h["id"]] = new_hyp

        # Step G: ACH Evaluations (token references remapped to this case's evidence)
        for e in evals_data:
            dest_hyp = hyp_map.get(e["hypothesis_id"])
            if not dest_hyp:
                continue

            token = token_map.get(e["evidence_id"], e["evidence_id"])
            new_eval = EvidenceHypothesisEvaluation(
                hypothesis_id=dest_hyp.id,
                evidence_id=token,
                assessment=e["assessment"],
                diagnostic_weight=float(e.get("diagnostic_weight", 1.0)),
                analyst_note=_remap_tokens_in_text(e.get("analyst_note"), token_map),
                is_ai_suggested=bool(e.get("is_ai_suggested", False)),
                analyst_validated=bool(e.get("analyst_validated", False)),
                created_at=parse_iso_datetime(e.get("created_at")) or datetime.now(timezone.utc),
                updated_at=parse_iso_datetime(e.get("updated_at")) or datetime.now(timezone.utc),
            )
            session.add(new_eval)
            session.flush()

        # Step H: Findings — always arrive unvalidated; origin recorded in methodology.
        for f in findings_data:
            originally_validated = bool(f.get("analyst_validated", False))
            note = IMPORTED_VALIDATED_NOTE if originally_validated else IMPORTED_UNVALIDATED_NOTE
            orig_method = f.get("methodology")
            methodology = f"{orig_method} [{note}]" if orig_method else f"[{note}]"
            new_f = AnalyticFinding(
                investigation_id=new_inv.id,
                finding=_remap_tokens_in_text(f["finding"], token_map),
                confidence=f.get("confidence", "Moderate"),
                methodology=methodology,
                analyst_validated=False,
                created_at=parse_iso_datetime(f.get("created_at")) or datetime.now(timezone.utc),
            )
            new_f.set_evidence_ids([token_map.get(t, t) for t in (f.get("evidence_ids") or [])])
            session.add(new_f)
            session.flush()

        # Step I: Recompute ACH to ensure internal consistency
        if hyp_map:
            _ = compute_ach_matrix(session, new_inv.id, include_unvalidated=False)

        session.commit()
        session.refresh(new_inv)
        logger.info(
            f"Successfully imported investigation bundle into Investigation #{new_inv.id} ('{new_inv.title}'); "
            f"{len(token_map)} EVID token(s) re-minted."
        )
        return new_inv

    except (CaseBundleError, IntegrityVerificationError, TamperDetectedError, EVIDConflictError, InvestigationCollisionError):
        session.rollback()
        raise
    except Exception as e:
        session.rollback()
        logger.error(f"Transaction rollback: failed to import case bundle: {e}")
        raise CaseBundleError(f"Database transaction failure during case import: {e}")
