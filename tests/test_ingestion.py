"""Tests for Stage 3: Normalization and Ingestion loaders."""

import pytest
import json
import csv
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Document, Source
from app.normalization.text_cleaner import clean_text, extract_hashtags, extract_mentions, extract_urls
from app.normalization.timestamp_normalizer import normalize_timestamp
from app.normalization.entity_normalizer import normalize_account_handle, normalize_hashtag, extract_domain
from app.ingestion.csv_loader import ingest_csv_to_db
from app.ingestion.json_loader import ingest_json_to_db
from app.ingestion.rss_loader import parse_rss_xml


@pytest.fixture
def mem_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def test_text_cleaning_and_extractions():
    raw_html = "<p>Breaking alert: Critical update &amp; news on https://sec.org/alert #GridSecurity from @intel_desk!</p>"
    cleaned = clean_text(raw_html)
    assert "<p>" not in cleaned
    assert "&amp;" not in cleaned
    assert "& news" in cleaned

    urls = extract_urls(cleaned)
    assert "https://sec.org/alert" in urls

    tags = extract_hashtags(cleaned)
    assert "#GridSecurity" in tags

    mentions = extract_mentions(cleaned)
    assert "@intel_desk" in mentions


def test_timestamp_normalization():
    dt_iso = normalize_timestamp("2026-05-12T14:30:00Z")
    assert dt_iso.year == 2026
    assert dt_iso.month == 5
    assert dt_iso.hour == 14

    epoch_s = 1778509800
    dt_epoch = normalize_timestamp(epoch_s)
    assert dt_epoch.tzinfo is not None


def test_entity_normalization():
    assert normalize_account_handle("@SecAnalyst_01") == "secanalyst_01"
    assert normalize_hashtag("CyberOps") == "#cyberops"
    assert extract_domain("https://subdomain.example.org/briefing/123") == "subdomain.example.org"


def test_csv_ingestion_with_deduplication(tmp_path, mem_db):
    csv_file = tmp_path / "feed.csv"
    with open(csv_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["author", "text", "platform", "published_at"])
        writer.writerow(["user_a", "Public statement about port operations.", "synthetic_x", "2026-05-01T10:00:00Z"])
        writer.writerow(["user_b", "Second statement regarding cargo volume.", "synthetic_x", "2026-05-01T10:05:00Z"])
        # Duplicate text
        writer.writerow(["user_c", "Public statement about port operations.", "synthetic_x", "2026-05-01T10:10:00Z"])

    count = ingest_csv_to_db(csv_file, mem_db, source_name="FeedCSV")
    assert count == 2  # The 3rd duplicate text must be skipped

    # Re-running same file should add 0 new docs
    count2 = ingest_csv_to_db(csv_file, mem_db, source_name="FeedCSV")
    assert count2 == 0


def test_json_ingestion(tmp_path, mem_db):
    json_file = tmp_path / "stream.json"
    data = [
        {"author": "node_1", "text": "Monitoring communication channels.", "platform": "telegram_synth"},
        {"author": "node_2", "text": "Satellite tracking anomaly observed.", "platform": "telegram_synth"},
    ]
    with open(json_file, "w", encoding="utf-8") as f:
        json.dump(data, f)

    count = ingest_json_to_db(json_file, mem_db)
    assert count == 2


def test_rss_xml_parsing():
    rss_xml = """<?xml version="1.0" encoding="UTF-8" ?>
    <rss version="2.0">
    <channel>
        <title>Strategic Intelligence Digest</title>
        <item>
            <title>Energy Corridor Report</title>
            <description>Pipeline throughput indicators stabilized over 48 hours.</description>
            <link>https://intel.org/report1</link>
            <pubDate>Mon, 01 May 2026 12:00:00 GMT</pubDate>
            <author>Bureau Analyst</author>
        </item>
    </channel>
    </rss>
    """
    records = parse_rss_xml(rss_xml)
    assert len(records) == 1
    assert "Energy Corridor Report" in records[0]["title"]
    assert "Pipeline throughput" in records[0]["text"]
    assert records[0]["author"] == "Bureau Analyst"
