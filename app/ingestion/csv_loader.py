"""
CSV data ingestion loader.
Loads and maps arbitrary CSV data into normalized documents with content deduplication.
"""

import csv
from pathlib import Path
from typing import Dict, List, Any, Optional
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.security import compute_sha256
from app.database.models import Document, Source
from app.normalization.text_cleaner import clean_text
from app.normalization.timestamp_normalizer import normalize_timestamp

logger = get_logger("ingestion.csv")


def load_csv_records(
    file_path: Path | str,
    source_name: Optional[str] = None,
    platform: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Parse CSV file into normalized record dictionaries."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"CSV file not found: {path}")

    records = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        for row in reader:
            # Map flexible column names
            text = row.get("text") or row.get("content") or row.get("body") or row.get("message") or ""
            text = clean_text(text)
            if not text:
                continue

            author = row.get("author") or row.get("user") or row.get("username") or row.get("account") or "unknown"
            row_platform = platform or row.get("platform") or "csv_import"
            url = row.get("url") or row.get("link") or ""
            title = row.get("title") or (text[:60] + "..." if len(text) > 60 else text)
            pub_ts = row.get("published_at") or row.get("timestamp") or row.get("date") or row.get("created_at")

            records.append({
                "source_name": source_name or path.stem,
                "platform": row_platform,
                "title": title,
                "text": text,
                "author": author.strip(),
                "url": url.strip(),
                "published_at": normalize_timestamp(pub_ts),
                "metadata": {k: v for k, v in row.items() if k not in ["text", "content", "body", "message"]},
            })

    return records


def ingest_csv_to_db(
    file_path: Path | str,
    session: Session,
    source_name: Optional[str] = None,
    platform: Optional[str] = None,
) -> int:
    """Ingest CSV records into DB with deduplication based on content hash. Returns count ingested."""
    records = load_csv_records(file_path, source_name, platform)
    if not records:
        return 0

    # Ensure source exists
    src_name = records[0]["source_name"]
    plat = records[0]["platform"]
    source = session.query(Source).filter_by(name=src_name, platform=plat).first()
    if not source:
        source = Source(
            name=src_name,
            platform=plat,
            source_type="csv_upload",
            language="en",
        )
        session.add(source)
        session.flush()

    from app.ingestion.reconciler import ingest_or_reconcile_record

    ingested_count = 0
    for rec in records:
        doc, appearance, is_new_doc, is_new_app = ingest_or_reconcile_record(session, rec, source)
        if is_new_doc:
            ingested_count += 1

    session.commit()
    logger.info(f"Ingested {ingested_count} new documents from CSV: {file_path}")
    return ingested_count
