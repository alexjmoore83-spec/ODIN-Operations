"""
Ingestion Verification Script.
Exhaustively tests all 6 supported formats:
CSV, JSON, RSS/XML, Plain Text, HTML, Synthetic Social Data.
Verifies: Input -> Normalization -> Database -> Evidence Record -> Retrievability.
Verifies SHA-256 duplicate content rejection.
"""

import sys
from pathlib import Path
import json
import csv
from datetime import datetime, timezone

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.database.session import SessionLocal
from app.database.models import Document, Source, Evidence
from app.ingestion.csv_loader import ingest_csv_to_db
from app.ingestion.json_loader import ingest_json_to_db
from app.ingestion.rss_loader import ingest_rss_file_to_db
from app.ingestion.document_loader import ingest_document_file_to_db
from app.evidence.provenance import create_evidence_item, get_evidence_provenance
from app.evidence.retrieval import get_vector_index


def verify_all_ingestion_formats():
    print("=" * 70)
    print("STEP 5: INGESTION PIPELINE & FORMAT VERIFICATION")
    print("=" * 70)

    session = SessionLocal()
    test_dir = BASE_DIR / "data" / "test_ingestion_tmp"
    test_dir.mkdir(parents=True, exist_ok=True)

    # 1. Format 1: CSV
    print("\n--- 1. Testing CSV Ingestion ---")
    csv_file = test_dir / "test_feed.csv"
    with open(csv_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["author", "text", "platform", "published_at", "url"])
        writer.writerow(["csv_author_1", "CSV Alert: Port logistics operations normal #ClearPort", "csv_stream", "2026-06-01T08:00:00Z", "https://csv.synth/1"])

    c1 = ingest_csv_to_db(csv_file, session, source_name="CSV Test Source", platform="csv_stream")
    print(f"  Initial CSV Ingestion: {c1} doc(s) added -> {'PASS' if c1 == 1 else 'FAIL'}")
    c1_dup = ingest_csv_to_db(csv_file, session, source_name="CSV Test Source", platform="csv_stream")
    print(f"  Duplicate CSV Ingestion: {c1_dup} doc(s) added (Expected 0) -> {'PASS' if c1_dup == 0 else 'FAIL'}")

    # 2. Format 2: JSON
    print("\n--- 2. Testing JSON Ingestion ---")
    json_file = test_dir / "test_stream.json"
    with open(json_file, "w", encoding="utf-8") as f:
        json.dump([
            {"author": "json_author_1", "text": "JSON Telemetry: Satellite RF carrier signal active #SatNet", "platform": "json_stream", "timestamp": "2026-06-01T09:00:00Z", "link": "https://json.synth/1"}
        ], f)

    c2 = ingest_json_to_db(json_file, session)
    print(f"  Initial JSON Ingestion: {c2} doc(s) added -> {'PASS' if c2 == 1 else 'FAIL'}")
    c2_dup = ingest_json_to_db(json_file, session)
    print(f"  Duplicate JSON Ingestion: {c2_dup} doc(s) added (Expected 0) -> {'PASS' if c2_dup == 0 else 'FAIL'}")

    # 3. Format 3: RSS / XML
    print("\n--- 3. Testing RSS / XML Ingestion ---")
    rss_file = test_dir / "test_feed.xml"
    with open(rss_file, "w", encoding="utf-8") as f:
        f.write("""<?xml version="1.0" encoding="UTF-8" ?>
        <rss version="2.0">
        <channel>
            <title>Maritime RSS NewsWire</title>
            <item>
                <title>Vessel Traffic Report</title>
                <description>RSS Alert: Baltic Sea communications link operational under standard parameters.</description>
                <link>https://rss.synth/vessel/1</link>
                <pubDate>Mon, 01 Jun 2026 10:00:00 GMT</pubDate>
                <author>RSS News Desk</author>
            </item>
        </channel>
        </rss>""")

    c3 = ingest_rss_file_to_db(rss_file, session)
    print(f"  Initial RSS Ingestion: {c3} doc(s) added -> {'PASS' if c3 == 1 else 'FAIL'}")
    c3_dup = ingest_rss_file_to_db(rss_file, session)
    print(f"  Duplicate RSS Ingestion: {c3_dup} doc(s) added (Expected 0) -> {'PASS' if c3_dup == 0 else 'FAIL'}")

    # 4. Format 4: Plain Text
    print("\n--- 4. Testing Plain Text Ingestion ---")
    txt_file = test_dir / "research_brief.txt"
    with open(txt_file, "w", encoding="utf-8") as f:
        f.write("Plain Text Briefing: Regional energy consortium announces routine electrical substation upgrades across Sector 4.")

    doc_id_txt = ingest_document_file_to_db(txt_file, session)
    print(f"  Initial Plain Text Ingestion: doc ID {doc_id_txt} -> {'PASS' if doc_id_txt is not None else 'FAIL'}")
    doc_id_txt_dup = ingest_document_file_to_db(txt_file, session)
    print(f"  Duplicate Text Ingestion: Returned existing doc ID {doc_id_txt_dup} (No duplicate created) -> {'PASS' if doc_id_txt_dup == doc_id_txt else 'FAIL'}")

    # 5. Format 5: HTML
    print("\n--- 5. Testing HTML Ingestion ---")
    html_file = test_dir / "press_release.html"
    with open(html_file, "w", encoding="utf-8") as f:
        f.write("<html><body><h1>Harbor Press Release</h1><p>HTML Briefing: Port gates scheduled for routine maintenance &amp; inspection.</p></body></html>")

    doc_id_html = ingest_document_file_to_db(html_file, session)
    print(f"  Initial HTML Ingestion: doc ID {doc_id_html} -> {'PASS' if doc_id_html is not None else 'FAIL'}")
    html_doc = session.query(Document).filter_by(id=doc_id_html).first()
    print(f"  HTML Tag Stripping Check: '<p>' not in text -> {'PASS' if '<p>' not in html_doc.text else 'FAIL'}")
    print(f"  HTML Entity Unescaping: '&amp;' -> '&' -> {'PASS' if '& inspection' in html_doc.text else 'FAIL'}")

    # 6. Format 6: Synthetic Social JSONL
    print("\n--- 6. Testing Synthetic Social Data Ingestion ---")
    jsonl_file = test_dir / "social_stream.jsonl"
    with open(jsonl_file, "w", encoding="utf-8") as f:
        f.write(json.dumps({"author": "synth_agent_01", "text": "Social Post: Monitoring naval telemetry corridors #MaritimeWatch", "platform": "synth_social", "published_at": "2026-06-01T12:00:00Z"}) + "\n")
        f.write(json.dumps({"author": "synth_agent_02", "text": "Social Post: Secondary confirmation of vessel telemetry #MaritimeWatch", "platform": "synth_social", "published_at": "2026-06-01T12:05:00Z"}) + "\n")

    c6 = ingest_json_to_db(jsonl_file, session)
    print(f"  Initial JSONL Ingestion: {c6} doc(s) added -> {'PASS' if c6 == 2 else 'FAIL'}")

    # 7. Test Evidence Token Minting & Retrievability for Ingested Docs
    print("\n--- 7. Testing Provenance Minting & Retrievability ---")
    ev = create_evidence_item(session, document_id=doc_id_txt, excerpt="substation upgrades across Sector 4", analyst_notes="Ingestion verification excerpt")
    print(f"  Minted Evidence Token: {ev.evidence_id} -> PASS")

    prov = get_evidence_provenance(session, ev.evidence_id)
    assert prov is not None
    assert prov["content_hash_sha256"] is not None
    print(f"  Traceability: {ev.evidence_id} -> Doc ID {prov['document_id']} -> SHA-256: {prov['content_hash_sha256'][:16]}... -> PASS")

    # Clean up test files and DB records
    session.delete(ev)
    for d_id in [doc_id_txt, doc_id_html]:
        d = session.query(Document).filter_by(id=d_id).first()
        if d:
            session.delete(d)
    for p in ["csv_stream", "json_stream", "rss_news", "synth_social"]:
        for d in session.query(Document).filter_by(platform=p).all():
            session.delete(d)
        for s in session.query(Source).filter_by(platform=p).all():
            session.delete(s)
    session.commit()
    session.close()

    # Delete temp directory
    for f in test_dir.glob("*"):
        f.unlink()
    test_dir.rmdir()

    print("\nIngestion Pipeline Cleanup: Completed cleanly.")
    print("=" * 70)


if __name__ == "__main__":
    verify_all_ingestion_formats()
