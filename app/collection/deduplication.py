"""
Collection Ingestion and Deduplication Bridge.
Reuses existing Document + DocumentAppearance 2-step idempotent reconciliation.
Guarantees:
1. Same content + same source URL = 1 Document + 1 Appearance
2. Same content + different source URL = 1 Document + N Appearances (syndication)
3. Different content = different Document
4. Never automatically creates analyst-validated evidence.
"""

from typing import Dict, Any, Tuple, Optional
from sqlalchemy.orm import Session
from datetime import datetime, timezone

from app.database.models import Document, DocumentAppearance, Source, utcnow
from app.ingestion.reconciler import ingest_or_reconcile_record
from app.collection.models import CollectionItem
from app.core.security import compute_sha256
from app.core.logging import get_logger

logger = get_logger("collection.deduplication")


def get_or_create_source(session: Session, item: CollectionItem) -> Source:
    """
    Find existing Source by name and platform, or create a new Source.
    """
    src_name = (item.source or item.platform or "Public Web").strip()
    platform = (item.platform or "Web").strip()

    source = (
        session.query(Source)
        .filter(Source.name == src_name, Source.platform == platform)
        .first()
    )

    if not source:
        source = Source(
            name=src_name,
            platform=platform,
            url=item.source_url or item.item_url,
            source_type=item.source_type or "public_web",
            collection_timestamp=item.collected_at or utcnow(),
            publication_timestamp=item.published_at or item.collected_at or utcnow(),
            language="en",
            reliability_note="Publicly collected without authentication.",
        )
        meta = {
            "collection_provider": item.collection_provider,
            "collection_method": item.collection_method,
        }
        source.set_metadata(meta)
        session.add(source)
        session.flush()

    return source


def extract_canonical_text(item: CollectionItem) -> Tuple[str, bool]:
    """
    Construct canonical text representation and snippet flag from CollectionItem.
    Preserves exact headline and snippet without inventing content.
    """
    text_content = item.content
    is_snippet_only = False
    if not text_content or not text_content.strip():
        is_snippet_only = True
        parts = []
        if item.title:
            parts.append(item.title)
        if item.snippet:
            parts.append(item.snippet)
        text_content = " — ".join(parts).strip() if parts else (item.title or "Discovered public record")
    return text_content, is_snippet_only


def is_new_canonical_document(session: Session, item: CollectionItem) -> bool:
    """
    Determine if a CollectionItem will result in a new canonical Document record
    under the platform's content-hash deduplication rules.
    """
    text_content, _ = extract_canonical_text(item)
    content_hash = compute_sha256(text_content)
    existing = session.query(Document.id).filter_by(content_hash=content_hash).first()
    return existing is None


def ingest_collected_item(
    session: Session,
    item: CollectionItem,
    investigation_id: Optional[int] = None,
    run_id: Optional[str] = None,
) -> Tuple[Document, DocumentAppearance, bool, bool]:
    """
    Ingest a normalized CollectionItem into the canonical database.
    Returns:
        (document, appearance, is_new_document, is_new_appearance)
    """
    source = get_or_create_source(session, item)

    text_content, is_snippet_only = extract_canonical_text(item)

    meta = dict(item.raw_metadata or {})
    meta["collection_provider"] = item.collection_provider
    meta["collection_method"] = item.collection_method
    meta["external_id"] = item.external_id
    meta["query"] = item.query
    if run_id:
        meta["run_id"] = run_id
    if investigation_id:
        meta["investigation_id"] = investigation_id
    meta["feed_url"] = meta.get("feed_url") or item.source_url or item.item_url
    meta["is_snippet_only"] = is_snippet_only

    record = {
        "text": text_content,
        "author": item.author or "unknown",
        "platform": item.platform,
        "url": item.item_url or item.source_url,
        "title": item.title or (text_content[:60] + "..."),
        "published_at": item.published_at or item.collected_at or utcnow(),
        "collected_at": item.collected_at or utcnow(),
        "language": "en",
        "metadata": meta,
    }

    doc, app, is_new_doc, is_new_app = ingest_or_reconcile_record(
        session=session,
        record=record,
        source=source,
    )

    return doc, app, is_new_doc, is_new_app
