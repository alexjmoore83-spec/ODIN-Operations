"""
Investigation Case Bundle Exporter.
Serializes a complete, investigation-scoped case into a portable .odin-case archive.
Enforces deterministic JSON formatting, cryptographic SHA-256 hashing, and zero credential leakage.
"""

import os
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Any, Optional, Union, Set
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
    Relationship,
)
from app.cases.bundle import (
    BUNDLE_FORMAT_VERSION,
    BUNDLE_EXTENSION,
    DATA_FILES,
    METADATA_FILES,
    canonical_json_dumps,
)
from app.cases.integrity import (
    compute_sha256_bytes,
    compute_deterministic_root_hash,
)
from app.cases.exceptions import CaseBundleError
from app.core.logging import get_logger

logger = get_logger("cases.exporter")

# Patterns to scan and guarantee zero secret leakage in exported bundles
SECRET_PATTERNS = [
    re.compile(r"(?:api[_-]?key|secret|token|password)[\"'\s:=]+[a-zA-Z0-9_\-\.]{12,}", re.IGNORECASE),
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),                          # Google API key format
    re.compile(r"sk-[a-zA-Z0-9]{20,}"),                              # OpenAI API key format
    re.compile(r"\bsk-(?:or-v1-|proj-|ant-)[A-Za-z0-9_\-]{16,}"),     # OpenRouter / project / Anthropic keys
    re.compile(r"\bnvapi-[A-Za-z0-9_\-]{16,}"),                      # NVIDIA API keys
    # Bearer tokens (require a digit so ordinary prose such as "bearer of ..." never matches)
    re.compile(r"\bBearer\s+(?=[A-Za-z0-9_\-\.=+/]*\d)[A-Za-z0-9_\-\.=+/]{20,}", re.IGNORECASE),
]


def find_secret_pattern(payload_str: str) -> Optional[str]:
    """Return the pattern source of the first secret-like match in ``payload_str`` (never the secret)."""
    for pattern in SECRET_PATTERNS:
        if pattern.search(payload_str):
            return pattern.pattern
    return None


def assert_zero_secrets_in_payload(filename: str, payload_str: str) -> None:
    """Scan serialized JSON/text string to guarantee no credentials or secrets exist."""
    if find_secret_pattern(payload_str) is not None:
        raise CaseBundleError(
            f"Security assertion failed: potential credential or secret pattern detected in '{filename}'."
        )


def authorize_case_bundle_operation(
    user: Optional[Any],
    system_context: bool,
    action: str,
    investigation_id: Optional[int] = None,
) -> str:
    """
    Fail-closed authorization for case bundle export/import. Returns an operator label.
    ``user=None`` is refused unless the caller passes the explicit ``system_context=True`` keyword
    (trusted offline tooling and tests only).
    """
    if user is None:
        if system_context is True:
            return "SYSTEM"
        raise CaseBundleError(
            f"Permission denied: an authenticated Administrator is required to {action} case bundles "
            "(Administrator privileges required)."
        )
    from app.auth.rbac import can_export_case_bundles

    if not can_export_case_bundles(user):
        raise CaseBundleError(f"Permission denied: Administrator privileges required to {action} case bundles.")
    if investigation_id is not None:
        from app.investigations.access import can_view_investigation

        if not can_view_investigation(user, investigation_id):
            raise CaseBundleError(
                f"Permission denied: not authorized for Investigation #{investigation_id}."
            )
    return getattr(user, "username", "administrator")


def export_investigation_bundle(
    session: Session,
    investigation_id: int,
    output_path: Union[str, Path],
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Path:
    """
    Export an entire investigation and its scoped evidentiary/ACH universe into a portable bundle.
    
    Guarantees:
    1. Comprehensive analytical state capture (Evidence, Hypotheses, Evaluations, Findings, Documents, Appearances).
    2. Deterministic, sorted canonical JSON serialization.
    3. SHA-256 component file digests and deterministic content-derived root hash.
    4. Strict verification that zero API keys or secrets are exported.
    5. Clean ZIP packaging with .odin-case extension.
    6. Role boundary: requires an Administrator ``user``; ``user=None`` fails closed unless
       the explicit ``system_context=True`` keyword is passed.
    """
    authorize_case_bundle_operation(user, system_context, "export", investigation_id)

    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        raise CaseBundleError(f"Target investigation #{investigation_id} not found in database.")

    out_p = Path(output_path)
    if out_p.is_dir():
        slug = re.sub(r"[^\w\-]+", "_", inv.title[:30]).strip("_")
        out_p = out_p / f"case_{inv.id}_{slug}{BUNDLE_EXTENSION}"
    elif not str(out_p).endswith(BUNDLE_EXTENSION) and not str(out_p).endswith(".zip"):
        out_p = out_p.with_suffix(BUNDLE_EXTENSION)

    out_p.parent.mkdir(parents=True, exist_ok=True)

    # 1. Gather Hypotheses
    hypotheses = (
        session.query(Hypothesis)
        .filter_by(investigation_id=investigation_id)
        .order_by(Hypothesis.id.asc())
        .all()
    )
    hyp_ids = [h.id for h in hypotheses]

    # 2. Gather Evaluations
    evaluations: List[EvidenceHypothesisEvaluation] = []
    if hyp_ids:
        evaluations = (
            session.query(EvidenceHypothesisEvaluation)
            .filter(EvidenceHypothesisEvaluation.hypothesis_id.in_(hyp_ids))
            .order_by(EvidenceHypothesisEvaluation.id.asc())
            .all()
        )

    # 3. Gather Evidence items
    evidence_items = (
        session.query(Evidence)
        .filter_by(investigation_id=investigation_id)
        .order_by(Evidence.collected_at.asc(), Evidence.id.asc())
        .all()
    )

    # 4. Gather Documents and Appearances
    docs_map: Dict[str, Document] = {}
    sources_map: Dict[int, Source] = {}

    for ev in evidence_items:
        if ev.source and ev.source.id not in sources_map:
            sources_map[ev.source.id] = ev.source
        if ev.document and ev.document.content_hash not in docs_map:
            docs_map[ev.document.content_hash] = ev.document
            if ev.document.source and ev.document.source.id not in sources_map:
                sources_map[ev.document.source.id] = ev.document.source

    appearances: List[DocumentAppearance] = []
    for doc in docs_map.values():
        for app in doc.appearances:
            appearances.append(app)
            if app.source and app.source.id not in sources_map:
                sources_map[app.source.id] = app.source

    # 5. Gather Findings
    findings = (
        session.query(AnalyticFinding)
        .filter_by(investigation_id=investigation_id)
        .order_by(AnalyticFinding.id.asc())
        .all()
    )

    # 6. Gather Persisted Relationships (if any match the investigation documents)
    doc_ids = [d.id for d in docs_map.values()]
    relationships: List[Relationship] = []
    if doc_ids:
        relationships = (
            session.query(Relationship)
            .filter(Relationship.document_id.in_(doc_ids))
            .order_by(Relationship.id.asc())
            .all()
        )

    # -------------------------------------------------------------------------
    # SERIALIZATION PHASE
    # -------------------------------------------------------------------------
    file_bytes_map: Dict[str, bytes] = {}

    # investigation.json
    inv_data = {
        "title": inv.title,
        "research_question": inv.research_question,
        "status": inv.status,
        "created_at": inv.created_at.isoformat() if inv.created_at else None,
    }
    file_bytes_map["investigation.json"] = canonical_json_dumps(inv_data).encode("utf-8")

    # hypotheses.json
    sorted_hypotheses = sorted(hypotheses, key=lambda h: (h.title, h.description or ""))
    hyp_id_map = {h.id: idx for idx, h in enumerate(sorted_hypotheses, 1)}

    hyps_data = [
        {
            "id": hyp_id_map[h.id],
            "title": h.title,
            "description": h.description,
            "status": h.status,
            "created_at": h.created_at.isoformat() if h.created_at else None,
            "updated_at": h.updated_at.isoformat() if h.updated_at else None,
        }
        for h in sorted_hypotheses
    ]
    file_bytes_map["hypotheses.json"] = canonical_json_dumps(hyps_data).encode("utf-8")

    # evaluations.json
    evals_data = [
        {
            "hypothesis_id": hyp_id_map.get(e.hypothesis_id, e.hypothesis_id),
            "evidence_id": e.evidence_id,
            "assessment": e.assessment,
            "diagnostic_weight": float(e.diagnostic_weight or 1.0),
            "analyst_note": e.analyst_note,
            "is_ai_suggested": bool(e.is_ai_suggested),
            "analyst_validated": bool(e.analyst_validated),
            "created_at": e.created_at.isoformat() if e.created_at else None,
            "updated_at": e.updated_at.isoformat() if e.updated_at else None,
        }
        for e in sorted(evaluations, key=lambda x: (x.evidence_id, hyp_id_map.get(x.hypothesis_id, 0), x.assessment))
    ]
    file_bytes_map["evaluations.json"] = canonical_json_dumps(evals_data).encode("utf-8")

    # evidence.json
    ev_data = [
        {
            "evidence_id": ev.evidence_id,
            "excerpt": ev.excerpt,
            "evidence_type": ev.evidence_type,
            "collected_at": ev.collected_at.isoformat() if ev.collected_at else None,
            "analyst_notes": ev.analyst_notes,
            "document_content_hash": ev.document.content_hash if ev.document else None,
            "source_name": ev.source.name if ev.source else (ev.document.source.name if (ev.document and ev.document.source) else None),
            "source_platform": ev.source.platform if ev.source else (ev.document.platform if ev.document else "unknown"),
        }
        for ev in sorted(evidence_items, key=lambda x: x.evidence_id)
    ]
    file_bytes_map["evidence.json"] = canonical_json_dumps(ev_data).encode("utf-8")

    # documents.json
    docs_data = [
        {
            "content_hash": d.content_hash,
            "title": d.title,
            "text": d.text,
            "author": d.author,
            "platform": d.platform,
            "url": d.url,
            "publication_timestamp": d.publication_timestamp.isoformat() if d.publication_timestamp else None,
            "collection_timestamp": d.collection_timestamp.isoformat() if d.collection_timestamp else None,
            "source_name": d.source.name if d.source else None,
            "language": getattr(d, "language", "en") or "en",
        }
        for d in sorted(docs_map.values(), key=lambda x: x.content_hash)
    ]
    file_bytes_map["documents.json"] = canonical_json_dumps(docs_data).encode("utf-8")

    # appearances.json
    apps_data = [
        {
            "document_content_hash": a.document.content_hash if a.document else None,
            "platform": a.platform,
            "author": a.author,
            "url": a.url,
            "headline": a.headline,
            "publication_timestamp": a.publication_timestamp.isoformat() if a.publication_timestamp else None,
            "collection_timestamp": a.collection_timestamp.isoformat() if a.collection_timestamp else None,
            "source_name": a.source.name if a.source else None,
            "raw_metadata": a.raw_metadata or "{}",
        }
        for a in sorted(
            appearances,
            key=lambda x: (
                x.document.content_hash if x.document else "",
                x.platform or "",
                x.author or "",
                x.url or "",
                str(x.publication_timestamp),
            ),
        )
    ]
    file_bytes_map["appearances.json"] = canonical_json_dumps(apps_data).encode("utf-8")

    # sources.json
    sources_data = [
        {
            "name": s.name,
            "platform": s.platform,
            "url": s.url,
            "source_type": s.source_type,
            "collection_timestamp": s.collection_timestamp.isoformat() if s.collection_timestamp else None,
            "publication_timestamp": s.publication_timestamp.isoformat() if s.publication_timestamp else None,
        }
        for s in sorted(sources_map.values(), key=lambda x: (x.name, x.platform))
    ]
    file_bytes_map["sources.json"] = canonical_json_dumps(sources_data).encode("utf-8")

    # findings.json
    findings_data = [
        {
            "finding": f.finding,
            "evidence_ids": f.get_evidence_ids(),
            "confidence": f.confidence,
            "methodology": f.methodology,
            "analyst_validated": bool(f.analyst_validated),
            "created_at": f.created_at.isoformat() if f.created_at else None,
        }
        for f in sorted(findings, key=lambda x: (x.finding, str(x.created_at)))
    ]
    file_bytes_map["findings.json"] = canonical_json_dumps(findings_data).encode("utf-8")

    # relationships.json
    rels_data = [
        {
            "relationship_type": r.relationship_type,
            "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            "confidence": float(r.confidence or 1.0),
            "document_content_hash": r.document.content_hash if r.document else None,
        }
        for r in sorted(relationships, key=lambda x: (x.relationship_type, str(x.timestamp)))
    ]
    file_bytes_map["relationships.json"] = canonical_json_dumps(rels_data).encode("utf-8")

    # README.txt
    readme_text = (
        "================================================================================\n"
        "INFORMATION OPERATIONS & OSINT ANALYTICS PLATFORM\n"
        "PORTABLE INVESTIGATION CASE BUNDLE (.odin-case)\n"
        "================================================================================\n\n"
        f"Case Title: {inv.title}\n"
        f"Source Case ID: {inv.id}\n"
        f"Format Version: {BUNDLE_FORMAT_VERSION}\n"
        "Hash Algorithm: SHA-256\n\n"
        "NOTICE & DISCLAIMER:\n"
        "This package contains public/synthetic OSINT analytical data,\n"
        "verifiable evidence tokens (EVID-xxxxxx), and human-analyst validated\n"
        "evaluations.\n\n"
        "CRYPTOGRAPHIC INTEGRITY vs. AUTHENTICITY:\n"
        "The SHA-256 digests in this bundle verify CRYPTOGRAPHIC INTEGRITY (tamper detection).\n"
        "They do NOT constitute cryptographic authenticity or identity proof.\n\n"
        "DATA PRIVACY & ZERO CREDENTIAL HYGIENE:\n"
        "This bundle contains zero API keys, model passwords, or private user files.\n"
        "================================================================================\n"
    )
    file_bytes_map["README.txt"] = readme_text.encode("utf-8")

    # Security scan on all payload strings
    for fname, b_payload in file_bytes_map.items():
        assert_zero_secrets_in_payload(fname, b_payload.decode("utf-8"))

    # -------------------------------------------------------------------------
    # INTEGRITY & MANIFEST PHASE
    # -------------------------------------------------------------------------
    data_file_hashes: Dict[str, str] = {}
    for fname in DATA_FILES:
        data_file_hashes[fname] = compute_sha256_bytes(file_bytes_map[fname])

    root_hash = compute_deterministic_root_hash(data_file_hashes)

    # integrity.json
    integrity_data = {
        "algorithm": "SHA-256",
        "files": data_file_hashes,
        "root_hash": root_hash,
    }
    file_bytes_map["integrity.json"] = canonical_json_dumps(integrity_data).encode("utf-8")

    # manifest.json
    all_file_hashes = dict(data_file_hashes)
    all_file_hashes["integrity.json"] = compute_sha256_bytes(file_bytes_map["integrity.json"])

    manifest_data = {
        "bundle_format_version": BUNDLE_FORMAT_VERSION,
        "export_timestamp": datetime.now(timezone.utc).isoformat(),
        "app_version": "0.1.0",
        "investigation_id": inv.id,
        "investigation_title": inv.title,
        "entity_counts": {
            "hypotheses": len(hyps_data),
            "evaluations": len(evals_data),
            "evidence": len(ev_data),
            "documents": len(docs_data),
            "appearances": len(apps_data),
            "sources": len(sources_data),
            "findings": len(findings_data),
            "relationships": len(rels_data),
        },
        "files": sorted(list(DATA_FILES + METADATA_FILES)),
        "file_hashes": all_file_hashes,
        "root_hash": root_hash,
        "hash_algorithm": "SHA-256",
        "integrity_version": "1.0",
    }
    file_bytes_map["manifest.json"] = canonical_json_dumps(manifest_data).encode("utf-8")

    # -------------------------------------------------------------------------
    # PACKAGING PHASE (.odin-case ZIP)
    # -------------------------------------------------------------------------
    temp_zip_path = out_p.with_suffix(f"{out_p.suffix}.tmp")
    fixed_date_time = (2026, 1, 1, 0, 0, 0)

    try:
        with zipfile.ZipFile(temp_zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fname in sorted(file_bytes_map.keys()):
                zinfo = zipfile.ZipInfo(filename=fname, date_time=fixed_date_time)
                # Standard read permissions
                zinfo.external_attr = 0o644 << 16
                zf.writestr(zinfo, file_bytes_map[fname])

        if out_p.exists():
            out_p.unlink()
        temp_zip_path.rename(out_p)
    except Exception as e:
        if temp_zip_path.exists():
            temp_zip_path.unlink()
        raise CaseBundleError(f"Failed to create case bundle archive: {e}")

    logger.info(
        f"Exported investigation #{inv.id} ('{inv.title}') to '{out_p}' "
        f"with root hash {root_hash[:12]}..."
    )
    return out_p
