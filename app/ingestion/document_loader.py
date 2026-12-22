"""
Document loader for plain text, Markdown, and HTML research files.
"""

from pathlib import Path
from typing import Dict, Any, Optional
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.security import compute_sha256
from app.database.models import Document, Source
from app.normalization.text_cleaner import clean_text
from app.normalization.timestamp_normalizer import normalize_timestamp

logger = get_logger("ingestion.document")


def load_text_document(
    file_path: Path | str,
    platform: str = "document_repo",
    author: str = "Analyst",
) -> Dict[str, Any]:
    """Read a text or HTML file and normalize into a document record."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Document not found: {path}")

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        raw_text = f.read()

    cleaned = clean_text(raw_text)
    title = path.stem.replace("_", " ").replace("-", " ").title()

    # Get file modification time as fallback timestamp
    mod_time = path.stat().st_mtime

    return {
        "source_name": path.parent.name or "Local Documents",
        "platform": platform,
        "title": title,
        "text": cleaned,
        "author": author,
        "url": f"file://{path.resolve()}",
        "published_at": normalize_timestamp(mod_time),
        "metadata": {"filename": path.name, "size_bytes": path.stat().st_size},
    }


def ingest_document_file_to_db(file_path: Path | str, session: Session) -> Optional[int]:
    """Ingest a text document into the DB with hash deduplication. Returns document ID or None."""
    rec = load_text_document(file_path)
    if not rec["text"]:
        return None

    src_name = rec["source_name"]
    source = session.query(Source).filter_by(name=src_name).first()
    if not source:
        source = Source(
            name=src_name,
            platform=rec["platform"],
            source_type="file_upload",
            language="en",
        )
        session.add(source)
        session.flush()

    from app.ingestion.reconciler import ingest_or_reconcile_record
    doc, appearance, is_new_doc, is_new_app = ingest_or_reconcile_record(session, rec, source)
    session.commit()
    logger.info(f"Ingested document file {file_path} as doc ID {doc.id} (new_doc={is_new_doc}, new_app={is_new_app})")
    return doc.id
