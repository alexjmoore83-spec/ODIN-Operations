"""
JSON / JSONL data ingestion loader.
Loads formatted or synthetic social media datasets with deduplication.
"""

import json
from pathlib import Path
from typing import Dict, List, Any, Optional
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.security import compute_sha256
from app.database.models import Document, Source
from app.normalization.text_cleaner import clean_text
from app.normalization.timestamp_normalizer import normalize_timestamp

logger = get_logger("ingestion.json")


def load_json_records(file_path: Path | str) -> List[Dict[str, Any]]:
    """Parse JSON or JSONL file into normalized record dictionaries."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"JSON file not found: {path}")

    raw_items = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read().strip()
        if not content:
            return []
        if content.startswith("["):
            # JSON array
            try:
                raw_items = json.loads(content)
            except Exception as e:
                logger.error(f"Failed to parse JSON array: {e}")
                return []
        else:
            # Line-delimited JSON (JSONL)
            for line in content.splitlines():
                line = line.strip()
                if line:
                    try:
                        raw_items.append(json.loads(line))
                    except Exception:
                        continue

    normalized = []
    for item in raw_items:
        text = clean_text(item.get("text") or item.get("content") or item.get("body") or "")
        if not text:
            continue

        author = item.get("author") or item.get("user") or item.get("username") or "unknown"
        platform = item.get("platform") or "json_import"
        url = item.get("url") or item.get("link") or ""
        title = item.get("title") or (text[:60] + "..." if len(text) > 60 else text)
        pub_ts = item.get("published_at") or item.get("timestamp") or item.get("created_at")

        normalized.append({
            "source_name": item.get("source_name") or path.stem,
            "platform": platform,
            "title": title,
            "text": text,
            "author": author.strip(),
            "url": url.strip(),
            "published_at": normalize_timestamp(pub_ts),
            "metadata": item.get("metadata", {}),
        })

    return normalized


def ingest_json_to_db(file_path: Path | str, session: Session) -> int:
    """Ingest JSON records into database. Returns count ingested."""
    records = load_json_records(file_path)
    if not records:
        return 0

    # Group or map sources
    source_cache: Dict[str, Source] = {}
    ingested_count = 0

    for rec in records:
        key = f"{rec['source_name']}::{rec['platform']}"
        if key not in source_cache:
            src = session.query(Source).filter_by(name=rec["source_name"], platform=rec["platform"]).first()
            if not src:
                src = Source(
                    name=rec["source_name"],
                    platform=rec["platform"],
                    source_type="json_import",
                    language="en",
                )
                session.add(src)
                session.flush()
            source_cache[key] = src

        source = source_cache[key]
        from app.ingestion.reconciler import ingest_or_reconcile_record

        doc, appearance, is_new_doc, is_new_app = ingest_or_reconcile_record(session, rec, source)
        if is_new_doc:
            ingested_count += 1

    session.commit()
    logger.info(f"Ingested {ingested_count} new documents from JSON: {file_path}")
    return ingested_count
