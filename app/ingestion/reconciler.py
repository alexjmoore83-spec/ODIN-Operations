"""
Syndication-Aware Ingestion and Reconciliation Engine.
Implements the 2-step idempotent insert pattern:
STEP 1: Calculate canonical content hash.
STEP 2: Find or create the canonical Document.
STEP 3: Regardless of whether the Document already exists, create or reconcile the corresponding DocumentAppearance.
"""

from datetime import datetime, timezone
from typing import Dict, Any, Optional, Tuple
import json
from sqlalchemy.orm import Session

from app.core.security import compute_sha256
from app.database.models import Document, Source, DocumentAppearance, utcnow
from app.core.logging import get_logger

logger = get_logger("ingestion.reconciler")

# First-seen provenance fields on an appearance are immutable once recorded; later
# sightings are appended to a bounded ``reconciliation_history`` list instead.
FIRST_SEEN_PROVENANCE_FIELDS = ("run_id", "collection_provider", "query", "feed_url")
MAX_RECONCILIATION_HISTORY = 50


def find_existing_appearance(
    session: Session,
    document_id: int,
    source_id: Optional[int],
    url: Optional[str] = None,
    author: Optional[str] = None,
    publication_timestamp: Optional[datetime] = None,
) -> Optional[DocumentAppearance]:
    """
    Check if a matching appearance already exists for this document and source.
    Enforces idempotency on duplicate replays.
    """
    q = session.query(DocumentAppearance).filter(
        DocumentAppearance.document_id == document_id,
        DocumentAppearance.source_id == source_id,
    )
    clean_url = (url or "").strip()
    if clean_url:
        existing_by_url = q.filter(DocumentAppearance.url == clean_url).first()
        if existing_by_url:
            return existing_by_url

    # Fallback to matching author and timestamp if URL is absent or empty
    if author or publication_timestamp:
        if author:
            q = q.filter(DocumentAppearance.author == author.strip())
        if publication_timestamp:
            q = q.filter(DocumentAppearance.publication_timestamp == publication_timestamp)
        return q.first()

    return q.first()


def ingest_or_reconcile_record(
    session: Session,
    record: Dict[str, Any],
    source: Source,
) -> Tuple[Document, DocumentAppearance, bool, bool]:
    """
    Idempotent 2-step ingestion of a normalized content record.
    
    Returns:
        (document, appearance, is_new_document, is_new_appearance)
    """
    raw_text = record.get("text", "")
    content_hash = compute_sha256(raw_text)

    author = (record.get("author") or "unknown").strip()
    platform = record.get("platform") or getattr(source, "platform", "unknown")
    url = (record.get("url") or "").strip() or None
    title = record.get("title") or (raw_text[:60] + "..." if len(raw_text) > 60 else raw_text)
    pub_ts = record.get("published_at") or utcnow()
    coll_ts = record.get("collected_at") or utcnow()
    meta = record.get("metadata") or {}

    is_new_doc = False
    doc = session.query(Document).filter_by(content_hash=content_hash).first()
    if not doc:
        # STEP 2: Create canonical Document
        doc = Document(
            source_id=source.id,
            title=title,
            text=raw_text,
            author=author,
            platform=platform,
            url=url,
            publication_timestamp=pub_ts,
            collection_timestamp=coll_ts,
            content_hash=content_hash,
            language=record.get("language", "en"),
        )
        session.add(doc)
        session.flush()  # Obtain doc.id
        is_new_doc = True
        logger.info(f"Created canonical Document #{doc.id} (hash {content_hash[:12]}...) from source '{source.name}'")

        # Step 2b: Safe non-blocking multilingual processing
        try:
            from app.translation.service import get_translation_service
            get_translation_service().process_document_on_ingest(session, doc)
        except Exception as e:
            logger.warning(f"Multilingual ingest hook bypassed on error: {e}")

    # STEP 3: Create or reconcile DocumentAppearance
    is_new_appearance = False
    existing_app = find_existing_appearance(
        session=session,
        document_id=doc.id,
        source_id=source.id,
        url=url,
        author=author,
        publication_timestamp=pub_ts,
    )

    if existing_app:
        appearance = existing_app
        if meta and isinstance(meta, dict):
            try:
                curr_meta = json.loads(appearance.raw_metadata or "{}")
            except Exception:
                curr_meta = {}
            if not isinstance(curr_meta, dict):
                curr_meta = {}

            updated = False

            # Multi-investigation association preservation (SEC-04)
            curr_inv_ids = curr_meta.get("investigation_ids")
            if not isinstance(curr_inv_ids, list):
                curr_inv_ids = []
                if curr_meta.get("investigation_id") is not None:
                    curr_inv_ids.append(curr_meta["investigation_id"])

            new_inv_id = meta.get("investigation_id")
            if new_inv_id is not None and new_inv_id not in curr_inv_ids:
                curr_inv_ids.append(new_inv_id)
                updated = True

            curr_meta["investigation_ids"] = curr_inv_ids

            # Preserve original scalar investigation_id if already present;
            # only set if previously unassigned
            if curr_meta.get("investigation_id") is None and new_inv_id is not None:
                curr_meta["investigation_id"] = new_inv_id
                updated = True

            # Accumulate run_ids for provenance auditability
            curr_run_ids = curr_meta.get("run_ids")
            if not isinstance(curr_run_ids, list):
                curr_run_ids = []
                if curr_meta.get("run_id") is not None:
                    curr_run_ids.append(curr_meta["run_id"])

            new_run_id = meta.get("run_id")
            if new_run_id is not None and new_run_id not in curr_run_ids:
                curr_run_ids.append(new_run_id)
                updated = True

            curr_meta["run_ids"] = curr_run_ids

            # First-seen provenance is preserved: only fill fields that were never recorded.
            for k in FIRST_SEEN_PROVENANCE_FIELDS:
                if curr_meta.get(k) in (None, "") and meta.get(k):
                    curr_meta[k] = meta[k]
                    updated = True

            # Later sightings go to an append-only, bounded history.
            sighting = {
                "run_id": meta.get("run_id"),
                "provider": meta.get("collection_provider"),
                "query": meta.get("query"),
                "feed_url": meta.get("feed_url"),
                "investigation_id": new_inv_id,
                "observed_at": datetime.now(timezone.utc).isoformat(),
            }
            if any(sighting[k] is not None for k in ("run_id", "provider", "query", "feed_url")):
                history = curr_meta.get("reconciliation_history")
                if not isinstance(history, list):
                    history = []
                history.append(sighting)
                if len(history) > MAX_RECONCILIATION_HISTORY:
                    history = history[-MAX_RECONCILIATION_HISTORY:]
                curr_meta["reconciliation_history"] = history
                updated = True

            if updated:
                appearance.raw_metadata = json.dumps(curr_meta)
                session.flush()
    else:
        meta_dict = dict(meta) if isinstance(meta, dict) else {}
        inv_id = meta_dict.get("investigation_id")
        if inv_id is not None and "investigation_ids" not in meta_dict:
            meta_dict["investigation_ids"] = [inv_id]
        run_id = meta_dict.get("run_id")
        if run_id is not None and "run_ids" not in meta_dict:
            meta_dict["run_ids"] = [run_id]

        appearance = DocumentAppearance(
            document_id=doc.id,
            source_id=source.id,
            url=url,
            author=author,
            platform=platform,
            headline=title,
            publication_timestamp=pub_ts,
            collection_timestamp=coll_ts,
            raw_metadata=json.dumps(meta_dict) if meta_dict else (json.dumps(meta) if isinstance(meta, dict) else str(meta)),
        )
        session.add(appearance)
        session.flush()
        is_new_appearance = True
        logger.info(
            f"Created DocumentAppearance #{appearance.id} for Doc #{doc.id} "
            f"from source '{source.name}' ({platform})"
        )

    return doc, appearance, is_new_doc, is_new_appearance
