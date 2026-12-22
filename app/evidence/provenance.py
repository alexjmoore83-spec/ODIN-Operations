"""
Evidence and Provenance Management Module.
Generates unique EVID-xxxxxx identifiers and maintains strict audit trails
linking every piece of evidence to its source, platform, timestamp, and SHA-256 hash.
"""

from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
import re
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.database.models import Evidence, Document, Source, Investigation
from app.core.logging import get_logger
from app.core.security import compute_sha256

logger = get_logger("evidence.provenance")

# Bounded retries when a concurrent writer claims the same EVID sequence number first.
MAX_EVIDENCE_MINT_ATTEMPTS = 5


class EvidenceMintingError(RuntimeError):
    """Raised when a unique EVID token could not be minted within the bounded retry budget."""


def _propose_evidence_token(session: Session) -> str:
    """
    Propose the next free EVID token from the single sanctioned sequence (max(Evidence.id) + 1,
    skipping tokens already present). Uniqueness is finally guaranteed by the database unique
    constraint on ``Evidence.evidence_id``; callers must retry on IntegrityError.
    """
    max_id = session.query(func.max(Evidence.id)).scalar() or 0
    next_id = max_id + 1
    evidence_id = Evidence.format_evidence_id(next_id)
    while session.query(Evidence.id).filter_by(evidence_id=evidence_id).first() is not None:
        next_id += 1
        evidence_id = Evidence.format_evidence_id(next_id)
    return evidence_id


def create_evidence_item(
    session: Session,
    document_id: int,
    excerpt: str,
    evidence_type: str = "text_excerpt",
    analyst_notes: Optional[str] = None,
    investigation_id: Optional[int] = None,
    *,
    user: Optional[Any] = None,
    require_excerpt_in_source: bool = False,
) -> Evidence:
    """
    Create a new verifiable Evidence token with complete provenance linkage.
    This is the ONLY sanctioned path for minting EVID tokens.

    Service-boundary checks (opt-in for backward compatibility; the UI always supplies them):
    * ``user``: must be an active analyst/admin; if ``investigation_id`` is set the user must be
      authorized for it. Raises PermissionError otherwise.
    * ``require_excerpt_in_source``: the excerpt must occur in the source document text
      (exact or whitespace-normalized), so evidence can never quote text the source lacks.

    Validates document existence, non-empty excerpt, and foreign key integrity. Token minting is
    safe under concurrent writers: if another transaction commits the proposed token first, the
    unique constraint raises IntegrityError, the attempt is rolled back and a fresh number is
    proposed (up to MAX_EVIDENCE_MINT_ATTEMPTS, then EvidenceMintingError).
    """
    if not excerpt or not excerpt.strip():
        raise ValueError("Evidence excerpt cannot be empty.")

    doc = session.query(Document).filter_by(id=document_id).first()
    if not doc:
        raise ValueError(f"Document ID {document_id} not found.")

    if investigation_id is not None:
        inv = session.query(Investigation).filter_by(id=investigation_id).first()
        if not inv:
            raise ValueError(f"Investigation ID {investigation_id} not found.")

    if user is not None:
        from app.auth.rbac import can_submit_finding
        from app.investigations.access import can_view_investigation
        from app.investigations.scoping import document_visibility

        if not getattr(user, "is_active", False) or not can_submit_finding(user):
            raise PermissionError("An active analyst or administrator account is required to mint evidence.")
        if investigation_id is not None and not can_view_investigation(user, investigation_id):
            raise PermissionError(f"Not authorized for Investigation #{investigation_id}.")
        # Object-level access: a user may only quote a document they may see. Without this, a case-restricted
        # analyst could copy another case's text into their own case by guessing a document id.
        if not document_visibility(session, user).allows(int(document_id)):
            # Same message as a missing document: do not confirm that it exists.
            raise ValueError(f"Document ID {document_id} not found.")

    if require_excerpt_in_source:
        norm = lambda s: re.sub(r"\s+", " ", s or "").strip().casefold()  # noqa: E731
        if norm(excerpt) not in norm(doc.text):
            raise ValueError("Excerpt does not occur in the source document text; evidence must quote the source verbatim.")

    source_id = doc.source_id
    doc_pk = doc.id
    clean_excerpt = excerpt.strip()
    last_error: Optional[Exception] = None

    actor = getattr(user, "username", None)
    for attempt in range(1, MAX_EVIDENCE_MINT_ATTEMPTS + 1):
        evidence_id = _propose_evidence_token(session)
        evid = Evidence(
            evidence_id=evidence_id,
            investigation_id=investigation_id,
            source_id=source_id,
            document_id=doc_pk,
            excerpt=clean_excerpt,
            evidence_type=evidence_type,
            collected_at=datetime.now(timezone.utc),
            analyst_notes=analyst_notes or "Extracted for analytical verification.",
        )
        try:
            session.add(evid)
            session.commit()
            session.refresh(evid)
        except IntegrityError as e:
            session.rollback()
            last_error = e
            logger.warning(
                f"Evidence token {evidence_id} was claimed concurrently (attempt {attempt}/{MAX_EVIDENCE_MINT_ATTEMPTS}); retrying."
            )
            continue
        except Exception as e:
            session.rollback()
            logger.error(f"Failed to commit evidence record {evidence_id}: {e}")
            raise

        from app.core import audit as _audit

        _audit.record(
            session, "evidence.mint", actor=actor or "system:internal", target=f"evidence:{evidence_id}",
            details={"document": document_id, "investigation": investigation_id, "type": evidence_type},
        )
        logger.info(
            f"AUDIT evidence_minted token={evidence_id} doc={document_id} "
            f"investigation={investigation_id} actor={actor or 'internal'}"
        )
        return evid

    raise EvidenceMintingError(
        f"Could not mint a unique evidence token after {MAX_EVIDENCE_MINT_ATTEMPTS} attempts: {last_error}"
    )


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def verify_evidence_integrity(session: Session, evidence_id: str) -> Dict[str, Any]:
    """
    Re-verify an evidence record against its source document.

    * Hash: recomputes SHA-256 over ``Document.text`` with the ingestion function
      (``app.core.security.compute_sha256``) and compares it with ``Document.content_hash``.
    * Excerpt: checks that ``Evidence.excerpt`` occurs in ``Document.text`` exactly, or after
      whitespace normalisation (a trailing "..."/"…" truncation marker is tolerated).

    Returns:
      evidence_id, found (bool), document_id, investigation_id,
      stored_hash, computed_hash,
      hash_status: "verified" | "mismatch" | "unavailable", hash_verified (bool),
      excerpt_status: "exact" | "normalized" | "not_found" | "unavailable", excerpt_found (bool),
      verified (bool: hash_verified and excerpt_found), messages (list[str]), checked_at (ISO-8601 UTC).
    """
    result: Dict[str, Any] = {
        "evidence_id": evidence_id,
        "found": False,
        "document_id": None,
        "investigation_id": None,
        "stored_hash": None,
        "computed_hash": None,
        "hash_status": "unavailable",
        "hash_verified": False,
        "excerpt_status": "unavailable",
        "excerpt_found": False,
        "verified": False,
        "messages": [],
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    evid = (
        session.query(Evidence)
        .options(joinedload(Evidence.document))
        .filter_by(evidence_id=evidence_id)
        .first()
    )
    if evid is None:
        result["messages"].append(f"Evidence {evidence_id} not found in the registry.")
        return result

    result["found"] = True
    result["investigation_id"] = evid.investigation_id
    doc = evid.document
    if doc is None:
        result["messages"].append("Evidence is not linked to a source document; integrity cannot be verified.")
        return result

    result["document_id"] = doc.id
    result["stored_hash"] = doc.content_hash
    from app.core.erasure import is_erased_text

    if is_erased_text(doc.text):
        # Deliberate personal-data erasure (scripts/erase_personal_data.py): not tampering, and not verifiable.
        result["hash_status"] = "erased"
        result["excerpt_status"] = "erased"
        result["messages"].append(
            "Source content was ERASED on request (personal-data erasure). The recorded SHA-256 is retained, but the text can no "
            "longer be re-verified and the excerpt cannot be checked."
        )
        return result
    if doc.text is None:
        result["messages"].append("Source document has no stored text; hash cannot be recomputed.")
    else:
        computed = compute_sha256(doc.text)
        result["computed_hash"] = computed
        if not doc.content_hash:
            result["messages"].append("Source document has no stored content hash.")
        elif computed == doc.content_hash:
            result["hash_status"] = "verified"
            result["hash_verified"] = True
            result["messages"].append("Hash verified: SHA-256 of the stored document text matches the recorded content hash.")
        else:
            result["hash_status"] = "mismatch"
            result["messages"].append(
                "Hash mismatch: SHA-256 of the stored document text differs from the recorded content hash "
                "(text altered after ingestion, or the record was hashed with a different scheme)."
            )

    excerpt = (evid.excerpt or "").strip()
    text = doc.text or ""
    if not excerpt or not text:
        result["messages"].append("Excerpt or document text is empty; excerpt cannot be located.")
    else:
        trimmed = re.sub(r"(?:\.\.\.|\u2026)\s*$", "", excerpt).strip()
        if excerpt in text:
            result["excerpt_status"] = "exact"
        elif _normalize_ws(excerpt) in _normalize_ws(text) or (trimmed and _normalize_ws(trimmed) in _normalize_ws(text)):
            result["excerpt_status"] = "normalized"
        else:
            result["excerpt_status"] = "not_found"
        result["excerpt_found"] = result["excerpt_status"] in ("exact", "normalized")
        result["messages"].append(
            {
                "exact": "Excerpt found in source text (exact match).",
                "normalized": "Excerpt found in source text after whitespace normalisation.",
                "not_found": "Excerpt NOT found in source text.",
            }[result["excerpt_status"]]
        )

    result["verified"] = bool(result["hash_verified"] and result["excerpt_found"])
    return result


def get_evidence_provenance(session: Session, evidence_id: str) -> Optional[Dict[str, Any]]:
    """
    Retrieve full audit provenance for an evidence ID:
    document, source URL, collection/publication timestamp, platform, author, and SHA-256 hash.
    Uses joinedload to eagerly load related Document and Source in a single query.
    """
    evid = (
        session.query(Evidence)
        .options(
            joinedload(Evidence.document).joinedload(Document.appearances),
            joinedload(Evidence.source),
        )
        .filter_by(evidence_id=evidence_id)
        .first()
    )
    if not evid:
        return None

    doc = evid.document
    src = evid.source
    doc_apps = list(doc.appearances) if (doc and getattr(doc, "appearances", None)) else []

    return {
        "evidence_id": evid.evidence_id,
        "evidence_type": evid.evidence_type,
        "excerpt": evid.excerpt,
        "analyst_notes": evid.analyst_notes,
        "collected_at": evid.collected_at.isoformat() if evid.collected_at else None,
        "document_id": doc.id if doc else None,
        "document_title": doc.title if doc else None,
        "platform": doc.platform if doc else (src.platform if src else "unknown"),
        "author": doc.author if doc else "unknown",
        "publication_timestamp": doc.publication_timestamp.isoformat() if doc and doc.publication_timestamp else None,
        "content_hash_sha256": doc.content_hash if doc else None,
        "source_name": src.name if src else "Direct Import",
        "source_url": (doc.url if doc else None) or (src.url if src else None),
        "investigation_id": evid.investigation_id,
        "appearances_count": len(doc_apps) or 1,
        "appearances": [
            {
                "id": a.id,
                "platform": a.platform,
                "author": a.author,
                "url": a.url,
                "published_at": a.publication_timestamp.isoformat() if a.publication_timestamp else None,
                "source_name": a.source.name if a.source else a.platform,
            }
            for a in doc_apps
        ],
    }


def list_evidence_for_investigation(session: Session, investigation_id: int) -> List[Dict[str, Any]]:
    """
    List all evidence attached to an investigation with eager-loaded provenance.
    Eliminates N+1 queries by leveraging joinedload across the evidence collection.
    """
    items = (
        session.query(Evidence)
        .options(
            joinedload(Evidence.document).joinedload(Document.appearances),
            joinedload(Evidence.source),
        )
        .filter_by(investigation_id=investigation_id)
        .order_by(Evidence.collected_at.desc(), Evidence.id.desc())
        .all()
    )
    results = []
    for evid in items:
        doc = evid.document
        src = evid.source
        doc_apps = list(doc.appearances) if (doc and getattr(doc, "appearances", None)) else []
        results.append({
            "evidence_id": evid.evidence_id,
            "evidence_type": evid.evidence_type,
            "excerpt": evid.excerpt,
            "analyst_notes": evid.analyst_notes,
            "collected_at": evid.collected_at.isoformat() if evid.collected_at else None,
            "document_id": doc.id if doc else None,
            "document_title": doc.title if doc else None,
            "platform": doc.platform if doc else (src.platform if src else "unknown"),
            "author": doc.author if doc else "unknown",
            "publication_timestamp": doc.publication_timestamp.isoformat() if doc and doc.publication_timestamp else None,
            "content_hash_sha256": doc.content_hash if doc else None,
            "source_name": src.name if src else "Direct Import",
            "source_url": (doc.url if doc else None) or (src.url if src else None),
            "investigation_id": evid.investigation_id,
            "appearances_count": len(doc_apps) or 1,
            "appearances": [
                {
                    "id": a.id,
                    "platform": a.platform,
                    "author": a.author,
                    "url": a.url,
                    "published_at": a.publication_timestamp.isoformat() if a.publication_timestamp else None,
                    "source_name": a.source.name if a.source else a.platform,
                }
                for a in doc_apps
            ],
        })
    return results

