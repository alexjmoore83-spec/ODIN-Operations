"""
Personal-data erasure by TOMBSTONING (data-protection support).

What it does, for the selected documents (an author handle and/or explicit document ids):
  * ``documents``: text -> ``ERASED_TEXT``; title, url removed; author -> "unknown". The row, its id, SHA-256 ``content_hash``,
    timestamps, platform and source link are KEPT, so evidence tokens, case membership and citations still resolve,
    and re-collecting the same article is recognised as a duplicate instead of being stored again.
  * ``document_appearances``: author, url, headline removed; metadata reduced to the case-assignment keys that scoping needs.
  * ``evidence``: excerpts of erased documents -> ``ERASED_EXCERPT`` (analyst notes are NOT touched).
  * ``document_translations``: translated text and hash removed.
  * ``entity_mentions`` of erased documents deleted; PERSON/ACCOUNT entities left without any mention (or an ACCOUNT entity
    named by the handle) are anonymised.
  * ``watchlist_matches.external_id`` of erased documents cleared.
  * An appearance that names the handle on a document written by someone else is scrubbed, but that document's text is kept.

What it deliberately does NOT do, and reports instead:
  * It never edits analyst-written findings, notes, hypotheses, narrative names or case titles. It lists the table, column
    and row ids that still contain the handle ("residual references") so a person can decide.
  * It cannot alter the append-only audit trail (which holds analyst usernames, never subject handles; the erase event itself
    records only a hash prefix of the handle).
  * It cannot remove the data from backups, logs, or the in-memory search index of a running portal.

``erase`` always executes the real changes inside one transaction and either commits (``apply=True``) or rolls back, so a dry run is
exactly what an apply would do.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import String, Text, delete, func, select, text, update
from sqlalchemy.orm import Session

from app.database.models import (
    Base, Document, DocumentAppearance, DocumentTranslation, Entity, EntityMention, Evidence, WatchlistMatch,
)
from app.normalization.entity_normalizer import normalize_account_handle

ERASED_TEXT = "[CONTENT ERASED]"
ERASED_EXCERPT = "[EXCERPT ERASED]"
ERASED_AUTHOR = "unknown"
ANONYMISED_ENTITY_TYPES = ("PERSON", "ACCOUNT")
_KEEP_META_KEYS = ("investigation_id", "investigation_ids", "is_snippet_only")
_SCAN_SKIP_TABLES = {"audit_events", "alembic_version"}
_MAX_IDS_LISTED = 25


class ErasureRefused(ValueError):
    """The request is unsafe or ambiguous (e.g. the handle is 'unknown' or nothing was selected)."""


def is_erased_text(value: Optional[str]) -> bool:
    return (value or "").strip() == ERASED_TEXT


def handle_fingerprint(handle: str) -> str:
    """Short, non-reversible-in-practice tag for audit records (the handle itself is never audited)."""
    return hashlib.sha256(normalize_account_handle(handle).encode("utf-8")).hexdigest()[:12]


def _norm_author(col):
    return func.ltrim(func.lower(func.trim(col)), "@")


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _scrub_metadata(raw: Optional[str]) -> str:
    try:
        meta = json.loads(raw or "{}")
    except Exception:
        return "{}"
    if not isinstance(meta, dict):
        return "{}"
    return json.dumps({k: meta[k] for k in _KEEP_META_KEYS if k in meta})


def _residual_references(session: Session, handle: str) -> Dict[str, Dict[str, Any]]:
    """Every text column (except the audit trail) that still contains the handle, with row ids only (never content)."""
    pattern = f"%{_like_escape(handle)}%"
    found: Dict[str, Dict[str, Any]] = {}
    for table in Base.metadata.sorted_tables:
        if table.name in _SCAN_SKIP_TABLES:
            continue
        pk = list(table.primary_key.columns)
        for col in table.columns:
            if not isinstance(col.type, (String, Text)):
                continue
            q = select(*pk).where(func.lower(col).like(pattern, escape="\\")).limit(5000)
            rows = session.execute(q).all()
            if rows:
                ids = [("-".join(str(v) for v in r)) for r in rows]
                found[f"{table.name}.{col.name}"] = {"rows": len(ids), "ids": ids[:_MAX_IDS_LISTED]}
    return found


def erase(
    session: Session,
    *,
    author: Optional[str] = None,
    document_ids: Optional[Iterable[int]] = None,
    apply: bool = False,
) -> Dict[str, Any]:
    """
    Tombstone the selected personal data. The caller owns backup, locking and audit (see scripts/erase_personal_data.py).
    Returns counts and residual references. ``apply=False`` rolls everything back.
    """
    handle = normalize_account_handle(author) if author else None
    explicit: Set[int] = {int(i) for i in (document_ids or [])}
    if handle is None and not explicit:
        raise ErasureRefused("Select something: an author handle and/or one or more document ids.")
    if handle is not None and handle == "unknown":
        raise ErasureRefused("The handle 'unknown' is the placeholder for missing authors; refusing to match every such document.")
    if handle is not None and len(handle) < 2:
        raise ErasureRefused("The handle is too short to be selective.")

    doc_ids: Set[int] = set()
    if handle is not None:
        doc_ids |= {r[0] for r in session.execute(select(Document.id).where(_norm_author(Document.author) == handle))}
    if explicit:
        doc_ids |= {r[0] for r in session.execute(select(Document.id).where(Document.id.in_(explicit)))}
    missing = sorted(explicit - doc_ids)

    already = {r[0] for r in session.execute(select(Document.id).where(Document.id.in_(doc_ids), Document.text == ERASED_TEXT))} if doc_ids else set()
    todo_docs = sorted(doc_ids - already)

    report: Dict[str, Any] = {
        "selector": {"author": bool(handle), "document_ids": len(explicit), "fingerprint": handle_fingerprint(handle) if handle else None},
        "documents_matched": len(doc_ids),
        "documents_already_erased": len(already),
        "documents_erased": len(todo_docs),
        "document_ids_not_found": missing,
        "document_ids": todo_docs[:_MAX_IDS_LISTED],
    }

    try:
        counts = {"appearances_scrubbed": 0, "evidence_excerpts_erased": 0, "translations_erased": 0,
                  "entity_mentions_deleted": 0, "entities_anonymised": 0, "watchlist_matches_cleared": 0}

        if todo_docs:
            session.execute(
                update(Document).where(Document.id.in_(todo_docs)).values(text=ERASED_TEXT, title=None, url=None, author=ERASED_AUTHOR)
            )

        # Appearances: all of an erased document's, plus any (on someone else's document) that name the handle.
        app_filter = DocumentAppearance.document_id.in_(todo_docs) if todo_docs else None
        if handle is not None:
            named = _norm_author(DocumentAppearance.author) == handle
            app_filter = named if app_filter is None else (app_filter | named)
        if app_filter is not None:
            for ap in session.execute(select(DocumentAppearance).where(app_filter)).scalars():
                new_meta = _scrub_metadata(ap.raw_metadata)
                if ap.author != ERASED_AUTHOR or ap.url is not None or ap.headline is not None or ap.raw_metadata != new_meta:
                    ap.author, ap.url, ap.headline, ap.raw_metadata = ERASED_AUTHOR, None, None, new_meta
                    counts["appearances_scrubbed"] += 1
            session.flush()

        if todo_docs:
            counts["evidence_excerpts_erased"] = session.execute(
                update(Evidence).where(Evidence.document_id.in_(todo_docs), Evidence.excerpt != ERASED_EXCERPT).values(excerpt=ERASED_EXCERPT)
            ).rowcount or 0
            counts["translations_erased"] = session.execute(
                update(DocumentTranslation)
                .where(DocumentTranslation.document_id.in_(todo_docs), DocumentTranslation.translated_text.is_not(None))
                .values(translated_text=None, translated_text_hash=None, error_message=None, translation_status="TRANSLATION_UNAVAILABLE")
            ).rowcount or 0
            counts["watchlist_matches_cleared"] = session.execute(
                update(WatchlistMatch).where(WatchlistMatch.document_id.in_(todo_docs), WatchlistMatch.external_id.is_not(None)).values(external_id=None)
            ).rowcount or 0

            touched = {r[0] for r in session.execute(select(EntityMention.entity_id).where(EntityMention.document_id.in_(todo_docs)))}
            counts["entity_mentions_deleted"] = session.execute(delete(EntityMention).where(EntityMention.document_id.in_(todo_docs))).rowcount or 0
        else:
            touched = set()

        candidates: Set[int] = set()
        if touched:
            still = {r[0] for r in session.execute(select(EntityMention.entity_id).where(EntityMention.entity_id.in_(touched)))}
            candidates |= {r[0] for r in session.execute(
                select(Entity.id).where(Entity.id.in_(touched - still), Entity.entity_type.in_(ANONYMISED_ENTITY_TYPES)))}
        if handle is not None:
            candidates |= {r[0] for r in session.execute(
                select(Entity.id).where(Entity.entity_type == "ACCOUNT", _norm_author(Entity.canonical_name) == handle))}
        for ent in session.execute(select(Entity).where(Entity.id.in_(candidates))).scalars() if candidates else []:
            label = f"erased-entity-{ent.id}"
            if ent.canonical_name != label or ent.aliases_json != "[]" or ent.extra_metadata != "{}":
                ent.canonical_name, ent.aliases_json, ent.extra_metadata = label, "[]", "{}"
                counts["entities_anonymised"] += 1
        session.flush()

        report.update(counts)
        report["residual_references"] = _residual_references(session, handle) if handle else None
        report["residual_note"] = (
            "Rows listed here still contain the handle. They were NOT changed because they are analyst-written, belong to other "
            "authors' content, or are metadata. Review them by hand." if handle else
            "No handle was given, so no residual scan was done."
        )
        if apply:
            session.commit()
        else:
            session.rollback()
    except Exception:
        session.rollback()
        raise
    report["applied"] = bool(apply)
    return report
