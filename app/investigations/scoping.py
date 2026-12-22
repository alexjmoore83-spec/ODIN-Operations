"""
Investigation-Aware Data Scoping and Classification Module.

SINGLE SOURCE OF TRUTH FOR "IN SCOPE"
-------------------------------------
A canonical Document is *in scope* for investigation ``N`` if and only if at least one of:

1. an ``Evidence`` record with ``investigation_id == N`` links to it (``Evidence.document_id``), or
2. one of its ``DocumentAppearance`` rows carries collection provenance metadata naming the
   investigation: JSON ``{"investigation_id": N}`` or ``{"investigation_ids": [..., N, ...]}``.

``get_investigation_document_ids`` implements this definition; every consumer (AI context
builder, reports, UI views, evaluation) must call it (or ``get_investigation_documents``)
instead of re-deriving scope from ``Investigation.evidence_items`` alone.

Only rule (1) makes a document *citable*: EVID tokens are citable for an investigation only
when the Evidence record is attached to that investigation. Documents in scope via rule (2)
only are "unregistered" — they are context, not evidence, until promoted through
``app.evidence.provenance.create_evidence_item``.

Also provides utilities to:
- Distinguish synthetic benchmark test fixtures from authentic public-source collection records.
- Exclude synthetic fixtures from operational analytics while preserving them for automated testing.
- Clean artificial synthetic/demo markers from document text prior to NLP processing.
- Summarise an investigation's data scope for disclosure in reports and AI context.
"""

from collections import Counter
from datetime import timezone
from typing import Set, List, Dict, Any, Optional, Iterable
import json
import re
from sqlalchemy.orm import Session, Query
from sqlalchemy import or_, and_

from app.database.models import (
    Document,
    DocumentAppearance,
    Evidence,
    Investigation,
    Narrative,
    NarrativeDocument,
    Source,
)
from app.core.logging import get_logger

logger = get_logger("investigations.scoping")

# Regular expression to strip transparency/benchmark markers without removing natural vocabulary
SYNTHETIC_MARKER_REGEX = re.compile(
    r"\[(?:SYNTHETIC|DEMO)[^\]]*\]",
    re.IGNORECASE,
)


def clean_text_for_nlp(text: str) -> str:
    """
    Remove benchmark transparency markers (e.g. '[SYNTHETIC DATA]', '[SYNTHETIC / DEMO DATA #6744]', '[DEMO #12]')
    from text before keyword or topic extraction.
    
    Preserves all natural analytical words (such as 'data', 'synthetic', 'test', 'demo')
    when they occur as normal sentence prose.
    """
    if not text:
        return ""
    cleaned = SYNTHETIC_MARKER_REGEX.sub("", text)
    # Also clean consecutive whitespace left behind
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def is_synthetic_document(doc: Document) -> bool:
    """
    Classify whether a Document record is a synthetic/benchmark test fixture.
    
    Checks multiple independent existing metadata signals:
    1. Associated source is marked 'synthetic_social'.
    2. Associated source name contains synthetic notice.
    3. Document platform uses 'synth_' namespace.
    4. Document URL targets '.synth' benchmark TLD.
    5. Document text contains explicit synthetic fixture markers.
    """
    if not doc:
        return False

    if doc.source:
        if getattr(doc.source, "source_type", None) == "synthetic_social":
            return True
        if "SYNTHETIC" in (getattr(doc.source, "name", "") or "").upper():
            return True

    platform = (doc.platform or "").lower()
    if platform.startswith("synth_"):
        return True

    url = (doc.url or "").lower()
    if ".synth" in url:
        return True

    text = doc.text or ""
    if "[SYNTHETIC" in text or "[DEMO" in text:
        return True

    return False


def is_synthetic_investigation(inv: Optional[Investigation]) -> bool:
    """
    Determine whether an Investigation is explicitly marked as a synthetic benchmark test fixture
    (such as Investigation #1: '[SYNTHETIC TEST FIXTURE] Operation Sentinel').
    """
    if not inv:
        return False
    title = (inv.title or "").upper()
    rq = (inv.research_question or "").upper()
    return "[SYNTHETIC" in title or "SYNTHETIC TEST FIXTURE" in rq or "[DEMO" in title


def _as_int(value: Any) -> Optional[int]:
    """Coerce JSON metadata identifiers (int or digit string) to int; reject bools/garbage."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def metadata_names_investigation(meta: Any, investigation_id: int) -> bool:
    """True when appearance metadata (parsed JSON) assigns the document to ``investigation_id``."""
    if not isinstance(meta, dict):
        return False
    if _as_int(meta.get("investigation_id")) == investigation_id:
        return True
    inv_ids = meta.get("investigation_ids")
    if isinstance(inv_ids, list):
        return any(_as_int(v) == investigation_id for v in inv_ids)
    return False


def get_investigation_document_ids(session: Session, investigation_id: int) -> Set[int]:
    """
    Determine the complete set of unique canonical Document IDs belonging to an investigation.

    This is the authoritative scope definition (see module docstring):
    1. Direct evidence attachment: Evidence.investigation_id == investigation_id and Evidence.document_id
    2. Ingestion appearance provenance: DocumentAppearance metadata JSON names the investigation via
       'investigation_id' or the 'investigation_ids' list.

    The SQL LIKE clauses are only a pre-filter; every candidate row is JSON-parsed and checked
    exactly, so pre-filter matches on unrelated numbers never produce false positives.
    """
    if (
        not investigation_id
        or isinstance(investigation_id, bool)
        or not isinstance(investigation_id, int)
        or investigation_id <= 0
    ):
        return set()

    doc_ids: Set[int] = set()

    # 1. Document IDs linked through Evidence records attached to this investigation
    ev_docs = (
        session.query(Evidence.document_id)
        .filter(
            Evidence.investigation_id == investigation_id,
            Evidence.document_id.isnot(None),
        )
        .all()
    )
    for (d_id,) in ev_docs:
        if d_id:
            doc_ids.add(d_id)

    # 2. Document IDs linked through DocumentAppearance metadata.
    # Any JSON text that names investigation N (as a scalar or inside the list) must contain the
    # decimal string of N, so requiring it narrows the candidate rows (previously every row with an
    # "investigation_ids" key was loaded and parsed) without losing true matches.
    inv_str = str(investigation_id)
    meta_col = DocumentAppearance.raw_metadata
    app_query = (
        session.query(DocumentAppearance.document_id, meta_col)
        .filter(
            meta_col.like(f"%{inv_str}%"),
            or_(meta_col.like('%"investigation_id"%'), meta_col.like('%"investigation_ids"%')),
        )
        .all()
    )
    for d_id, meta_str in app_query:
        if not d_id or not meta_str or d_id in doc_ids:
            continue
        try:
            meta = json.loads(meta_str)
        except (TypeError, ValueError):
            continue
        if metadata_names_investigation(meta, investigation_id):
            doc_ids.add(d_id)

    return doc_ids


def document_ids_hidden_from_user(session: Session, user: Any) -> Set[int]:
    """
    Document IDs a user must NOT see through catalog-style (cross-case) views.

    A document is hidden when it is in scope of at least one investigation the user may not access
    AND is not in scope of any investigation the user may access. Documents in no investigation's scope
    (the unassigned catalog) stay visible, matching the read-only catalog policy of the Collection and
    Evidence pages. Administrators and unscoped analysts hide nothing; ``user=None`` with authentication
    enforced hides every case-scoped document (fail closed).

    The set is bounded by the size of the cases, not of the corpus.
    """
    from app.investigations.access import accessible_investigation_ids

    allowed = accessible_investigation_ids(session, user)
    if allowed is None:
        return set()
    hidden: Set[int] = set()
    visible: Set[int] = set()
    for (inv_id,) in session.query(Investigation.id).all():
        ids = get_investigation_document_ids(session, inv_id)
        (visible if inv_id in allowed else hidden).update(ids)
    return hidden - visible


def catalog_restricted(user: Any) -> bool:
    """
    True when ``user`` may NOT see items that belong to no investigation (the unassigned catalog).

    Policy (``settings.UNASSIGNED_CATALOG_VISIBLE_TO_SCOPED``, default False): administrators and unrestricted
    analysts see everything; a case-restricted analyst sees only their authorized cases. Fail closed: with
    authentication enforced, ``user=None`` or an inactive user is restricted. With authentication disabled
    (isolated local development) ``user=None`` is the local operator and is not restricted.
    """
    from app.core.config import settings
    from app.investigations.access import auth_enforced
    from app.auth.rbac import is_admin

    if getattr(settings, "UNASSIGNED_CATALOG_VISIBLE_TO_SCOPED", False):
        return False
    if user is None:
        return auth_enforced()
    if not getattr(user, "is_active", False):
        return True
    if is_admin(user):
        return False
    return getattr(user, "authorized_investigation_ids", None) is not None


class DocumentVisibility:
    """What documents a user may see in catalog-style (cross-case) views. Build with ``document_visibility``."""

    def __init__(self, allow: Optional[Set[int]] = None, deny: Optional[Set[int]] = None):
        self.allow = allow      # not None: ONLY these ids are visible (restricted user)
        self.deny = deny or set()  # ids that are never visible (other cases' documents)

    @property
    def unrestricted(self) -> bool:
        return self.allow is None and not self.deny

    def allows(self, doc_id: int) -> bool:
        if self.allow is not None:
            return doc_id in self.allow
        return doc_id not in self.deny

    def apply(self, query: Query) -> Query:
        """Restrict a ``session.query(Document)``. Chunked to stay under SQLite's bound-variable limit."""
        if self.allow is not None:
            ids = sorted(self.allow)
            if not ids:
                return query.filter(Document.id == -1)
            return query.filter(or_(*[Document.id.in_(ids[i:i + 500]) for i in range(0, len(ids), 500)]))
        ordered = sorted(self.deny)
        for i in range(0, len(ordered), 500):
            query = query.filter(~Document.id.in_(ordered[i:i + 500]))
        return query


def document_visibility(session: Session, user: Any) -> DocumentVisibility:
    """Single source of truth for which documents ``user`` may see outside a specific investigation."""
    from app.investigations.access import accessible_investigation_ids

    allowed = accessible_investigation_ids(session, user)
    if catalog_restricted(user):
        visible: Set[int] = set()
        for inv_id in (allowed or set()):
            visible |= get_investigation_document_ids(session, inv_id)
        return DocumentVisibility(allow=visible)
    return DocumentVisibility(deny=document_ids_hidden_from_user(session, user))


def get_investigation_documents(
    session: Session,
    investigation_id: int,
    include_synthetic: Optional[bool] = None,
    limit: Optional[int] = None,
) -> List[Document]:
    """
    Retrieve Document records associated with a specific investigation.
    
    By default:
    - If the investigation itself is an explicit synthetic test fixture, synthetic documents are permitted.
    - If the investigation is an operational inquiry (e.g. Investigation #2 or #3),
      synthetic test fixtures are strictly excluded from results.
    """
    doc_ids = get_investigation_document_ids(session, investigation_id)
    if not doc_ids:
        return []

    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if include_synthetic is None:
        include_synthetic = is_synthetic_investigation(inv)

    q = session.query(Document).filter(Document.id.in_(doc_ids))
    docs = q.order_by(Document.publication_timestamp.desc()).all()

    if not include_synthetic:
        docs = [d for d in docs if not is_synthetic_document(d)]

    if limit is not None and limit > 0:
        docs = docs[:limit]

    return docs


def exclude_synthetic_documents(query: Query) -> Query:
    """
    Apply SQL-level synthetic-fixture exclusion to a ``session.query(Document)`` query.
    Mirrors ``is_synthetic_document`` (callers should still re-check in Python for the
    text-marker variants SQL LIKE cannot express exactly).
    """
    return (
        query.outerjoin(Source, Document.source_id == Source.id)
        .filter(
            Document.platform.notlike("synth_%"),
            or_(Source.source_type.is_(None), Source.source_type != "synthetic_social"),
            or_(Source.name.is_(None), ~Source.name.like("%SYNTHETIC%")),
            or_(Document.url.is_(None), ~Document.url.like("%.synth%")),
            ~Document.text.like("%[SYNTHETIC%"),
            ~Document.text.like("%[DEMO%"),
        )
    )


def get_operational_catalog_documents(
    session: Session,
    limit: Optional[int] = 1000,
    user: Any = None,
    enforce_visibility: bool = False,
) -> List[Document]:
    """
    Retrieve operational public-source documents from the global catalog,
    strictly filtering out synthetic test fixtures by default.

    ``enforce_visibility=True`` additionally applies the catalog visibility policy for ``user``
    (see ``catalog_restricted``). Every user-facing caller must set it; internal tooling may omit it.
    """
    q = exclude_synthetic_documents(session.query(Document))
    if enforce_visibility:
        q = document_visibility(session, user).apply(q)
    q = q.order_by(Document.publication_timestamp.desc())
    if limit is not None and limit > 0:
        q = q.limit(limit)
    return q.all()


def get_investigation_publishers(session: Session, investigation_id: int) -> List[str]:
    """
    Retrieve distinct publisher/source names represented in an investigation's document corpus.
    """
    docs = get_investigation_documents(session, investigation_id)
    publishers: Set[str] = set()
    for d in docs:
        if d.source and d.source.name:
            publishers.add(d.source.name)
        elif d.author and d.author != "unknown":
            publishers.add(d.author)
        elif d.platform:
            publishers.add(d.platform)
    return sorted(list(publishers))


def get_investigation_narratives(session: Session, investigation_id: int) -> List[Narrative]:
    """
    Retrieve narrative clusters that contain document associations within the specified investigation scope.
    """
    doc_ids = get_investigation_document_ids(session, investigation_id)
    if not doc_ids:
        return []

    narratives = (
        session.query(Narrative)
        .join(NarrativeDocument, NarrativeDocument.narrative_id == Narrative.id)
        .filter(NarrativeDocument.document_id.in_(doc_ids))
        .distinct()
        .all()
    )
    return narratives


def is_synthetic_narrative(narrative: Optional[Narrative]) -> bool:
    """True when a narrative cluster is labelled as a synthetic benchmark fixture."""
    if not narrative:
        return False
    name_upper = (narrative.name or "").upper()
    desc_upper = (narrative.description or "").upper()
    return "(SYNTHETIC)" in name_upper or "[SYNTHETIC" in name_upper or "[SYNTHETIC" in desc_upper


def get_operational_narratives(session: Session, user: Any = None, enforce_visibility: bool = False) -> List[Narrative]:
    """
    Retrieve active operational narrative clusters, excluding synthetic benchmark clusters by default.

    With ``enforce_visibility`` a narrative is returned only when at least one of its documents is visible to
    ``user``; a narrative that exists only through documents the user may not see is hidden entirely.
    """
    narratives = [n for n in session.query(Narrative).all() if not is_synthetic_narrative(n)]
    if not enforce_visibility:
        return narratives
    vis = document_visibility(session, user)
    if vis.unrestricted:
        return narratives
    out = []
    for n in narratives:
        ids = [a.document_id for a in n.document_associations]
        if ids and any(vis.allows(i) for i in ids):
            out.append(n)
    return out


def _iso(ts: Any) -> Optional[str]:
    return ts.isoformat() if ts is not None and hasattr(ts, "isoformat") else None


def _naive_utc(ts: Any) -> Any:
    if getattr(ts, "tzinfo", None) is not None:
        return ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts


def _range(values: Iterable[Any]) -> Dict[str, Optional[str]]:
    vals = [_naive_utc(v) for v in values if v is not None]
    if not vals:
        return {"earliest": None, "latest": None}
    return {"earliest": _iso(min(vals)), "latest": _iso(max(vals))}


def undated_document_ids(session: Session, doc_ids: Iterable[int]) -> Set[int]:
    """
    Documents whose publication date is NOT known.

    The schema requires ``publication_timestamp``; when a source states no publication date,
    ingestion substitutes the collection time and records ``publication_date_known: false`` in the
    appearance provenance. Such timestamps must never be treated as real publication dates in
    ranges, ordering or propagation. A document is undated only if no appearance asserts a known
    date (``publication_date_known`` true or absent on any appearance means dated).
    """
    ids = [int(i) for i in doc_ids if i]
    if not ids:
        return set()
    flagged: Set[int] = set()
    dated: Set[int] = set()
    for start in range(0, len(ids), 900):
        chunk = ids[start:start + 900]
        for d_id, raw in (
            session.query(DocumentAppearance.document_id, DocumentAppearance.raw_metadata)
            .filter(DocumentAppearance.document_id.in_(chunk))
            .all()
        ):
            try:
                meta = json.loads(raw or "{}")
            except (TypeError, ValueError):
                meta = {}
            if isinstance(meta, dict) and meta.get("publication_date_known") is False:
                flagged.add(d_id)
            else:
                dated.add(d_id)
    return flagged - dated


def get_investigation_scope_summary(
    session: Session,
    investigation_id: int,
    include_synthetic: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Compute a data-scope disclosure for an investigation from the authoritative scope.

    Returned keys (all computed, never templated):
      investigation_id, investigation_title, investigation_status, investigation_found,
      is_synthetic_investigation, include_synthetic, contains_synthetic_data,
      document_ids (sorted list of in-scope IDs after synthetic filtering),
      document_count, documents_via_evidence, documents_via_collection_metadata,
      synthetic_document_count, synthetic_documents_excluded,
      evidence_count, evidence_without_document, unregistered_document_count,
      publication_range {earliest, latest}, collection_range {earliest, latest},
      documents_missing_publication_timestamp, appearance_count,
      snippet_metadata_available, snippet_only_document_count, snippet_only_share,
      platform_counts {platform: n}
    ``snippet_only_*`` are ``None`` when no appearance carries an ``is_snippet_only`` flag.
    """
    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    synthetic_inv = is_synthetic_investigation(inv)
    if include_synthetic is None:
        include_synthetic = synthetic_inv

    all_ids = get_investigation_document_ids(session, investigation_id)
    docs_all = session.query(Document).filter(Document.id.in_(all_ids)).all() if all_ids else []
    synthetic_ids = {d.id for d in docs_all if is_synthetic_document(d)}
    docs = docs_all if include_synthetic else [d for d in docs_all if d.id not in synthetic_ids]
    doc_ids = {d.id for d in docs}

    evidence = (
        session.query(Evidence).filter(Evidence.investigation_id == investigation_id).all()
        if investigation_id
        else []
    )
    evidence_doc_ids = {e.document_id for e in evidence if e.document_id}

    appearances = (
        session.query(DocumentAppearance).filter(DocumentAppearance.document_id.in_(doc_ids)).all()
        if doc_ids
        else []
    )
    snippet_flagged_docs: Set[int] = set()
    snippet_only_docs: Set[int] = set()
    for app_row in appearances:
        try:
            meta = json.loads(app_row.raw_metadata or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(meta, dict) and "is_snippet_only" in meta:
            snippet_flagged_docs.add(app_row.document_id)
            if meta.get("is_snippet_only") is True:
                snippet_only_docs.add(app_row.document_id)

    snippet_available = bool(snippet_flagged_docs)
    undated = undated_document_ids(session, doc_ids)
    return {
        "investigation_id": investigation_id,
        "investigation_found": inv is not None,
        "investigation_title": inv.title if inv else None,
        "investigation_status": inv.status if inv else None,
        "is_synthetic_investigation": synthetic_inv,
        "include_synthetic": bool(include_synthetic),
        "contains_synthetic_data": synthetic_inv or bool(synthetic_ids & doc_ids),
        "document_ids": sorted(doc_ids),
        "document_count": len(docs),
        "documents_via_evidence": len(doc_ids & evidence_doc_ids),
        "documents_via_collection_metadata": len(doc_ids - evidence_doc_ids),
        "synthetic_document_count": len(synthetic_ids),
        "synthetic_documents_excluded": 0 if include_synthetic else len(synthetic_ids),
        "evidence_count": len(evidence),
        "evidence_without_document": sum(1 for e in evidence if not e.document_id),
        "unregistered_document_count": len(doc_ids - evidence_doc_ids),
        "publication_range": _range(d.publication_timestamp for d in docs if d.id not in undated),
        "collection_range": _range(d.collection_timestamp for d in docs),
        "documents_missing_publication_timestamp": sum(
            1 for d in docs if d.publication_timestamp is None or d.id in undated
        ),
        "documents_publication_date_unknown": len(undated),
        "appearance_count": len(appearances),
        "snippet_metadata_available": snippet_available,
        "snippet_only_document_count": len(snippet_only_docs) if snippet_available else None,
        "snippet_only_share": (round(len(snippet_only_docs) / len(docs), 4) if (snippet_available and docs) else None),
        "platform_counts": dict(sorted(Counter(d.platform or "unknown" for d in docs).items())),
    }
