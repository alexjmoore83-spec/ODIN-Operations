"""
Collection run metric reconciliation.

Pure, side-effect-free helpers that turn a persisted CollectionRun (or an equivalent
mapping) into an internally consistent set of counts. Used by the collection UI and the
database integrity report so that every surface reports the same numbers.

Accounting identity (every discovered record lands in exactly one bucket):

    discovered == new_documents
                + duplicates_reconciled
                + rejected
                + unprocessed_due_to_limit
                + filtered_out            (watchlist domain/platform filters)
                + rolled_back             (final commit failed; nothing persisted)
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

IDENTITY_BUCKETS = (
    "new_documents",
    "duplicates_reconciled",
    "rejected",
    "unprocessed_due_to_limit",
    "filtered_out",
    "rolled_back",
)


def _as_int(value: Any) -> int:
    try:
        if value is None or isinstance(value, bool):
            return 0
        return int(value)
    except (TypeError, ValueError):
        return 0


def _read(run: Any, name: str, default: Any = None) -> Any:
    if isinstance(run, Mapping):
        return run.get(name, default)
    return getattr(run, name, default)


def _audit_metadata(run: Any) -> Dict[str, Any]:
    if isinstance(run, Mapping):
        meta = run.get("audit_metadata")
        return dict(meta) if isinstance(meta, Mapping) else {}
    getter = getattr(run, "get_audit_metadata", None)
    if callable(getter):
        try:
            meta = getter()
            return dict(meta) if isinstance(meta, Mapping) else {}
        except Exception:
            return {}
    return {}


def _naive_utc(value: Any):
    from datetime import timezone as _tz

    if value is None:
        return None
    if getattr(value, "tzinfo", None) is not None:
        return value.astimezone(_tz.utc).replace(tzinfo=None)
    return value


def derive_snippet_split_from_appearances(
    session: Any,
    run_id: Optional[str],
    started_at: Any = None,
    completed_at: Any = None,
) -> Optional[Dict[str, int]]:
    """
    For runs that pre-date split tracking, derive the full-text / snippet-only split of the
    documents CREATED by ``run_id`` from DocumentAppearance provenance metadata
    (first appearance tagged with ``run_id`` + ``is_snippet_only``). Read-only.

    Because legacy reconciliation overwrote the scalar ``run_id`` on pre-existing appearances,
    a document only counts as created by the run when its canonical ``collection_timestamp``
    also falls inside the run window (when the window is known). Returns None when the
    provenance needed is absent or ambiguous.
    """
    if session is None or not run_id:
        return None
    import json
    from datetime import timedelta

    from app.database.models import Document, DocumentAppearance

    window_start = _naive_utc(started_at)
    window_end = _naive_utc(completed_at) or window_start
    if window_start is not None:
        window_start -= timedelta(minutes=5)
        window_end += timedelta(minutes=5)

    rows = (
        session.query(DocumentAppearance.document_id, DocumentAppearance.id, DocumentAppearance.raw_metadata)
        .filter(DocumentAppearance.raw_metadata.like(f"%{run_id}%"))
        .order_by(DocumentAppearance.id.asc())
        .all()
    )
    if not rows:
        return None
    doc_ids = {r[0] for r in rows}
    first_app: Dict[int, Any] = {}
    for doc_id, app_id, raw in (
        session.query(DocumentAppearance.document_id, DocumentAppearance.id, DocumentAppearance.raw_metadata)
        .filter(DocumentAppearance.document_id.in_(doc_ids))
        .order_by(DocumentAppearance.id.asc())
        .all()
    ):
        first_app.setdefault(doc_id, raw)
    created_at = {
        d_id: _naive_utc(ts)
        for d_id, ts in session.query(Document.id, Document.collection_timestamp).filter(Document.id.in_(doc_ids)).all()
    }
    full = snippet = unknown = 0
    for doc_id, raw in first_app.items():
        if window_start is not None:
            ts = created_at.get(doc_id)
            if ts is None or not (window_start <= ts <= window_end):
                continue  # canonical document pre-dates this run (reconciled duplicate)
        try:
            meta = json.loads(raw or "{}")
        except Exception:
            continue
        if not isinstance(meta, dict) or meta.get("run_id") != run_id:
            continue  # document existed before this run (reconciled duplicate)
        flag = meta.get("is_snippet_only")
        if flag is True:
            snippet += 1
        elif flag is False:
            full += 1
        else:
            unknown += 1
    if full + snippet + unknown == 0 or unknown:
        return None
    return {"full_text": full, "snippet_only": snippet}


def reconcile_collection_run_metrics(run: Any, session: Any = None) -> Dict[str, Any]:
    """
    Reconcile the counters of a CollectionRun.

    ``run`` may be a ``CollectionRun`` ORM instance or a mapping with the same column
    names plus an optional ``audit_metadata`` dict. When ``session`` is supplied and the run
    did not record the snippet/full-text split, the split is derived (read-only) from
    DocumentAppearance provenance and reported with ``snippet_split_source='derived'``.

    Returned keys (stable contract for UI / integrity report):
        run_id, status, legacy_run,
        discovered, new_documents, new_full_text_documents, new_snippet_only_documents,
        snippet_split_available, duplicates_reconciled, rejected, unprocessed_due_to_limit,
        filtered_out, rolled_back, accounted, identity_holds, discrepancy,
        provider_requests_attempted, provider_requests_failed, items_failed_column,
        limit_reached, max_new_documents, notes
    """
    meta = _audit_metadata(run)
    legacy = not meta
    notes: List[str] = []

    discovered = _as_int(_read(run, "items_discovered"))
    new_docs = _as_int(_read(run, "items_new"))
    dups = _as_int(_read(run, "items_duplicate"))
    items_failed_col = _as_int(_read(run, "items_failed"))

    rejected = _as_int(meta.get("records_rejected"))
    unprocessed = _as_int(meta.get("records_unprocessed_due_to_limit"))
    filtered_out = _as_int(meta.get("records_filtered_out"))
    rolled_back = _as_int(meta.get("records_rolled_back"))

    # Cross-check audit metadata against the columns when both exist.
    for meta_key, col_val, label in (
        ("records_discovered", discovered, "items_discovered"),
        ("records_ingested_new", new_docs, "items_new"),
        ("records_deduplicated", dups, "items_duplicate"),
    ):
        if meta_key in meta and _as_int(meta.get(meta_key)) != col_val:
            notes.append(
                f"audit_metadata.{meta_key}={_as_int(meta.get(meta_key))} disagrees with column {label}={col_val}"
            )

    full_text: Optional[int]
    snippet_only: Optional[int]
    split_source: Optional[str] = None
    if "records_ingested_new_full_text" in meta and "records_ingested_new_snippet_only" in meta:
        full_text = _as_int(meta.get("records_ingested_new_full_text"))
        snippet_only = _as_int(meta.get("records_ingested_new_snippet_only"))
        split_available = True
        split_source = "recorded"
        if full_text + snippet_only != new_docs:
            notes.append(
                f"full_text ({full_text}) + snippet_only ({snippet_only}) != new_documents ({new_docs})"
            )
    else:
        full_text = None
        snippet_only = None
        split_available = False
        derived = None
        if new_docs and session is not None:
            try:
                derived = derive_snippet_split_from_appearances(
                    session, _read(run, "run_id"), _read(run, "started_at"), _read(run, "completed_at")
                )
            except Exception:
                derived = None
        if derived and derived["full_text"] + derived["snippet_only"] == new_docs:
            full_text, snippet_only = derived["full_text"], derived["snippet_only"]
            split_available = True
            split_source = "derived"
            notes.append(
                "Snippet-only vs full-text split derived from document appearance provenance "
                "(the run itself did not record it)."
            )
        elif new_docs:
            notes.append("Snippet-only vs full-text split not recorded for this run (pre-dates tracking).")

    if legacy:
        notes.append("Run has no audit metadata (legacy record); rejected/unprocessed counts unknown.")

    accounted = new_docs + dups + rejected + unprocessed + filtered_out + rolled_back
    discrepancy = discovered - accounted
    identity_holds = discrepancy == 0
    if not identity_holds:
        notes.append(
            f"Identity violated: discovered={discovered} but buckets sum to {accounted} (discrepancy {discrepancy:+d})."
        )

    max_new = meta.get("max_new_documents")
    return {
        "run_id": _read(run, "run_id"),
        "status": _read(run, "status"),
        "legacy_run": legacy,
        "discovered": discovered,
        "new_documents": new_docs,
        "new_full_text_documents": full_text,
        "new_snippet_only_documents": snippet_only,
        "snippet_split_available": split_available,
        "snippet_split_source": split_source,
        "duplicates_reconciled": dups,
        "rejected": rejected,
        "unprocessed_due_to_limit": unprocessed,
        "filtered_out": filtered_out,
        "rolled_back": rolled_back,
        "accounted": accounted,
        "identity_holds": identity_holds,
        "discrepancy": discrepancy,
        "provider_requests_attempted": _as_int(meta.get("source_requests_attempted")),
        "provider_requests_failed": _as_int(meta.get("failed_retrievals")),
        "items_failed_column": items_failed_col,
        "limit_reached": bool(meta.get("limit_reached", False)),
        "max_new_documents": _as_int(max_new) if max_new is not None else None,
        "notes": notes,
    }
