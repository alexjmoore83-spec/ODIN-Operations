"""
RSS and Atom XML feed loader for OSINT monitoring.
Parses XML feeds from file or string and ingests into normalized documents.
"""

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Any, Optional
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.security import compute_sha256
from app.database.models import Document, Source
from app.normalization.text_cleaner import clean_text
from app.normalization.timestamp_normalizer import normalize_timestamp

logger = get_logger("ingestion.rss")


def parse_rss_xml(xml_content: str, default_source_name: str = "RSS Feed") -> List[Dict[str, Any]]:
    """Parse RSS 2.0 or Atom XML content into normalized records."""
    records = []
    try:
        root = ET.fromstring(xml_content)
    except Exception as e:
        logger.error(f"Error parsing RSS XML: {e}")
        return []

    # Detect RSS 2.0 vs Atom
    channel = root.find("channel")
    if channel is not None:
        source_title = clean_text(channel.findtext("title") or default_source_name)
        for item in channel.findall("item"):
            title = clean_text(item.findtext("title") or "")
            desc = clean_text(item.findtext("description") or "")
            text = f"{title}. {desc}" if title and desc else (title or desc)
            if not text:
                continue

            link = item.findtext("link") or ""
            author = clean_text(item.findtext("author") or item.findtext("{http://purl.org/dc/elements/1.1/}creator") or "RSS Publisher")
            pub_date = item.findtext("pubDate")

            records.append({
                "source_name": source_title,
                "platform": "rss_news",
                "title": title or text[:60],
                "text": text,
                "author": author,
                "url": link.strip(),
                "published_at": normalize_timestamp(pub_date),
                "metadata": {"format": "rss2.0"},
            })
    else:
        # Check Atom feed
        feed_title = clean_text(root.findtext("{http://www.w3.org/2005/Atom}title") or default_source_name)
        for entry in root.findall("{http://www.w3.org/2005/Atom}entry"):
            title = clean_text(entry.findtext("{http://www.w3.org/2005/Atom}title") or "")
            summary = clean_text(
                entry.findtext("{http://www.w3.org/2005/Atom}summary")
                or entry.findtext("{http://www.w3.org/2005/Atom}content")
                or ""
            )
            text = f"{title}. {summary}" if title and summary else (title or summary)
            if not text:
                continue

            link_elem = entry.find("{http://www.w3.org/2005/Atom}link")
            link = link_elem.get("href") if link_elem is not None else ""
            author_elem = entry.find("{http://www.w3.org/2005/Atom}author/{http://www.w3.org/2005/Atom}name")
            author = clean_text(author_elem.text if author_elem is not None else "Atom Publisher")
            published = (
                entry.findtext("{http://www.w3.org/2005/Atom}published")
                or entry.findtext("{http://www.w3.org/2005/Atom}updated")
            )

            records.append({
                "source_name": feed_title,
                "platform": "atom_feed",
                "title": title or text[:60],
                "text": text,
                "author": author,
                "url": link.strip(),
                "published_at": normalize_timestamp(published),
                "metadata": {"format": "atom"},
            })

    return records


def ingest_rss_file_to_db(file_path: Path | str, session: Session) -> int:
    """Ingest RSS / Atom XML file into database."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"RSS file not found: {path}")

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()

    records = parse_rss_xml(content, default_source_name=path.stem)
    if not records:
        return 0

    src_name = records[0]["source_name"]
    source = session.query(Source).filter_by(name=src_name).first()
    if not source:
        source = Source(
            name=src_name,
            platform="rss_news",
            source_type="rss_feed",
            language="en",
        )
        session.add(source)
        session.flush()

    from app.ingestion.reconciler import ingest_or_reconcile_record

    count = 0
    for rec in records:
        doc, appearance, is_new_doc, is_new_app = ingest_or_reconcile_record(session, rec, source)
        if is_new_doc:
            count += 1

    session.commit()
    logger.info(f"Ingested {count} records from RSS XML: {file_path}")
    return count
