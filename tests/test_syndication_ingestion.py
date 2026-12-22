"""
Phase 3A Comprehensive Test Suite: Content/Appearance Decoupling & Syndication-Aware Ingestion.

Validates the Option B Non-Disruptive Architecture:
1. Canonical Document represents invariant content payload (content_hash UNIQUE).
2. Multiple DocumentAppearance records represent individual publication events.
3. Ingestion is idempotent: duplicate replays create zero extra appearances.
4. Syndicated content from N distinct sources yields exactly 1 corroboration credit.
5. Propagation represents appearances chronologically without implying causality.
6. Evidence, provenance, investigation isolation, and reporting remain 100% backward-compatible.
7. Referential integrity, cascading deletes, and foreign key boundaries are strictly enforced.
"""

import pytest
from datetime import datetime, timezone, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Document,
    Source,
    DocumentAppearance,
    Investigation,
    Evidence,
    AnalyticFinding,
)
from app.ingestion.reconciler import ingest_or_reconcile_record, find_existing_appearance
from app.nlp.syndication import (
    analyze_cross_source_syndication,
    analyze_document_appearances,
    SyndicationCategory,
)
from app.network.propagation import (
    analyze_cross_platform_propagation,
    analyze_canonical_document_propagation,
    unpack_propagation_records,
)
from app.evidence.provenance import (
    create_evidence_item,
    get_evidence_provenance,
    list_evidence_for_investigation,
)
from app.investigations.workflow import (
    attach_evidence_to_investigation,
    approve_and_validate_finding,
)
from app.reporting.analyst_report import generate_analyst_report
from app.reporting.executive_summary import generate_executive_brief


@pytest.fixture
def p3a_db():
    """In-memory SQLite database for isolated Phase 3A testing."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


# ==============================================================================
# TEST A: SINGLE INGESTION (1 Document + 1 Appearance)
# ==============================================================================

def test_single_ingestion_creates_one_document_and_one_appearance(p3a_db):
    """Verify that ingesting a single document creates 1 canonical Document and 1 DocumentAppearance."""
    src = Source(name="Maritime Wire Agency", platform="rss_news", source_type="rss_feed")
    p3a_db.add(src)
    p3a_db.commit()

    rec = {
        "text": "Panama Canal daily booking slots scheduled to increase by three vessels next month.",
        "author": "wire_editor",
        "platform": "rss_news",
        "url": "https://maritimewire.org/news/2026/04/panama-slots",
        "title": "Panama Canal Booking Expansion",
        "published_at": datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc),
    }

    doc, appearance, is_new_doc, is_new_app = ingest_or_reconcile_record(p3a_db, rec, src)
    p3a_db.commit()

    assert is_new_doc is True
    assert is_new_app is True
    assert p3a_db.query(Document).count() == 1
    assert p3a_db.query(DocumentAppearance).count() == 1

    # Verify appearance links correctly to canonical document and source
    assert appearance.document_id == doc.id
    assert appearance.source_id == src.id
    assert appearance.url == "https://maritimewire.org/news/2026/04/panama-slots"
    assert appearance.author == "wire_editor"
    assert appearance.platform == "rss_news"
    assert len(doc.appearances) == 1
    assert doc.appearances[0].id == appearance.id


# ==============================================================================
# TEST B: SYNDICATED INGESTION (1 Document + 5 Appearances from 5 Sources)
# ==============================================================================

def test_syndicated_ingestion_creates_one_document_and_multiple_appearances(p3a_db):
    """
    Verify that 5 distinct publishers republishing identical wire text produce:
    1 canonical Document + 5 DocumentAppearance records.
    """
    wire_text = "The Panama Canal Authority confirmed Gatun Lake water levels reached 81.2 feet."
    publishers = [
        ("Reuters Shipping", "https://reuters.com/maritime/gatun-levels", "reuters_wire"),
        ("FreightWaves", "https://freightwaves.com/news/panama-gatun-update", "fw_desk"),
        ("gCaptain", "https://gcaptain.com/panama-gatun-lake-water-levels", "gcap_staff"),
        ("Splash247", "https://splash247.com/gatun-lake-level-update", "splash_rep"),
        ("Container News", "https://container-news.com/gatun-drought-relief", "cn_desk"),
    ]

    base_time = datetime(2026, 4, 2, 8, 0, tzinfo=timezone.utc)

    for idx, (pub_name, pub_url, author) in enumerate(publishers):
        src = Source(name=pub_name, platform="trade_press", source_type="web")
        p3a_db.add(src)
        p3a_db.commit()

        rec = {
            "text": wire_text,
            "title": f"Update from {pub_name}",
            "author": author,
            "platform": "trade_press",
            "url": pub_url,
            "published_at": base_time + timedelta(hours=idx * 2),
        }
        doc, app, is_new_doc, is_new_app = ingest_or_reconcile_record(p3a_db, rec, src)
        p3a_db.commit()

        if idx == 0:
            assert is_new_doc is True
        else:
            assert is_new_doc is False  # Canonical document reused!
        assert is_new_app is True  # Every source receives distinct appearance

    # 1 Document + 5 Appearances
    assert p3a_db.query(Document).count() == 1
    assert p3a_db.query(DocumentAppearance).count() == 5

    canonical_doc = p3a_db.query(Document).first()
    assert len(canonical_doc.appearances) == 5
    source_names = {a.source.name for a in canonical_doc.appearances}
    assert len(source_names) == 5


# ==============================================================================
# TEST C: DUPLICATE REPLAY (Idempotency)
# ==============================================================================

def test_duplicate_replay_idempotency_prevents_duplicate_appearances(p3a_db):
    """Verify that re-ingesting the exact same source + URL + content creates NO additional appearances."""
    src = Source(name="Harbor Press", platform="rss_news")
    p3a_db.add(src)
    p3a_db.commit()

    rec = {
        "text": "Tugboat strike averted following collective bargaining agreement.",
        "author": "maritime_labor_rep",
        "platform": "rss_news",
        "url": "https://harborpress.org/labor/strike-averted",
        "title": "Tugboat Strike Averted",
        "published_at": datetime(2026, 4, 3, 12, 0, tzinfo=timezone.utc),
    }

    # First ingest
    doc1, app1, new_doc1, new_app1 = ingest_or_reconcile_record(p3a_db, rec, src)
    p3a_db.commit()
    assert new_doc1 is True
    assert new_app1 is True
    assert p3a_db.query(Document).count() == 1
    assert p3a_db.query(DocumentAppearance).count() == 1

    # Second ingest of exact same item (Replay)
    doc2, app2, new_doc2, new_app2 = ingest_or_reconcile_record(p3a_db, rec, src)
    p3a_db.commit()
    assert new_doc2 is False
    assert new_app2 is False
    assert doc2.id == doc1.id
    assert app2.id == app1.id
    assert p3a_db.query(Document).count() == 1
    assert p3a_db.query(DocumentAppearance).count() == 1


# ==============================================================================
# TEST D: DIFFERENT CONTENT (Separate Canonical Documents)
# ==============================================================================

def test_different_content_creates_separate_canonical_documents(p3a_db):
    """Verify that distinct text bodies create separate canonical Documents and individual appearances."""
    src = Source(name="General OSINT Desk", platform="web")
    p3a_db.add(src)
    p3a_db.commit()

    rec_a = {
        "text": "Report Alpha: Canal transit wait times reduced to 4.2 days on Pacific side.",
        "author": "analyst_a",
        "url": "https://osint.org/alpha",
        "published_at": datetime(2026, 4, 4, 10, 0, tzinfo=timezone.utc),
    }
    rec_b = {
        "text": "Report Bravo: Bunker fuel prices in Balboa surge to 680 dollars per metric ton.",
        "author": "analyst_b",
        "url": "https://osint.org/bravo",
        "published_at": datetime(2026, 4, 4, 11, 0, tzinfo=timezone.utc),
    }

    doc_a, app_a, is_new_a, _ = ingest_or_reconcile_record(p3a_db, rec_a, src)
    doc_b, app_b, is_new_b, _ = ingest_or_reconcile_record(p3a_db, rec_b, src)
    p3a_db.commit()

    assert is_new_a is True
    assert is_new_b is True
    assert doc_a.id != doc_b.id
    assert app_a.id != app_b.id
    assert p3a_db.query(Document).count() == 2
    assert p3a_db.query(DocumentAppearance).count() == 2


# ==============================================================================
# TEST E: CORROBORATION BOUNDING (corroboration_credit = 1 for Syndication)
# ==============================================================================

def test_corroboration_bounding_credit_equals_one_for_syndicated_appearances(p3a_db):
    """
    Verify that 5 syndicated appearances of identical text yield exactly:
    corroboration_credit = 1
    avoiding false corroboration multiplication.
    """
    wire_body = "Urgent Advisory: Red Sea routing surcharges increased by carrier consortium."
    recs = []
    for i in range(1, 6):
        src = Source(name=f"Publisher_{i}", platform="wire_service")
        p3a_db.add(src)
        p3a_db.commit()
        rec = {
            "text": wire_body,
            "author": f"author_{i}",
            "source_name": f"Publisher_{i}",
            "platform": "wire_service",
            "url": f"https://pub{i}.com/wire",
            "published_at": datetime(2026, 4, 5, 8 + i, 0, tzinfo=timezone.utc),
        }
        doc, app, _, _ = ingest_or_reconcile_record(p3a_db, rec, src)
        p3a_db.commit()
        recs.append(rec)

    # Analyze via syndication engine
    res = analyze_cross_source_syndication(recs)
    assert len(res["clusters"]) == 1
    c = res["clusters"][0]
    assert c["appearance_count"] == 5
    assert c["unique_source_count"] == 5
    assert c["corroboration_credit"] == 1  # NON-NEGOTIABLE INTELLIGENCE STANDARD
    assert res["corroboration_summary"]["corroboration_inflation_avoided"] == 4

    # Test analyze_document_appearances on the canonical document
    doc = p3a_db.query(Document).first()
    doc_res = analyze_document_appearances(p3a_db, doc.id)
    assert doc_res["total_records"] == 5
    assert doc_res["unique_content_clusters"] == 1
    assert doc_res["clusters"][0]["corroboration_credit"] == 1


# ==============================================================================
# TEST F: PROPAGATION SEQUENCING & CHRONOLOGICAL LAGS
# ==============================================================================

def test_appearance_propagation_chronological_ordering_and_lags(p3a_db):
    """
    Verify that 5 appearances retain their individual publication timestamps
    and can be ordered chronologically into sequence with time lags.
    """
    text = "Breakthrough in canal drought mitigation technology announced."
    t0 = datetime(2026, 4, 1, 6, 0, tzinfo=timezone.utc)
    platforms = ["telegram_origin", "reddit_community", "trade_blog", "news_wire", "broadcast_tv"]

    src_list = []
    for idx, plat in enumerate(platforms):
        src = Source(name=f"Source_{plat}", platform=plat)
        p3a_db.add(src)
        p3a_db.commit()
        rec = {
            "text": text,
            "platform": plat,
            "author": f"actor_{idx}",
            "url": f"https://net.org/{plat}",
            "published_at": t0 + timedelta(hours=idx * 3),  # 0h, 3h, 6h, 9h, 12h
        }
        ingest_or_reconcile_record(p3a_db, rec, src)
        p3a_db.commit()

    doc = p3a_db.query(Document).first()
    assert len(doc.appearances) == 5

    # Test propagation analysis on the canonical document
    prop = analyze_canonical_document_propagation(doc)
    assert prop["first_observed_platform"] == "telegram_origin"
    assert len(prop["platform_sequence"]) == 5
    assert prop["platform_sequence"][0]["platform"] == "telegram_origin"
    assert prop["platform_sequence"][0]["time_lag_hours_from_origin"] == 0.0
    assert prop["platform_time_lags"]["broadcast_tv"] == pytest.approx(12.0, 0.1)
    assert "EPISTEMIC NOTICE" in prop["epistemic_boundary"]


# ==============================================================================
# TEST G: EVIDENCE LINKED TO CANONICAL DOCUMENT REMAINS VALID
# ==============================================================================

def test_evidence_attached_to_canonical_document_preserves_provenance(p3a_db):
    """
    Verify that an Evidence item created against a canonical Document
    resolves all provenance and exposes appearance metadata without mutating EVID tokens.
    """
    src = Source(name="Baltic Intelligence Feed", platform="wire")
    p3a_db.add(src)
    p3a_db.commit()

    rec = {
        "text": "Critical maintenance on fairway buoy #14 completed ahead of schedule.",
        "author": "nav_safety",
        "platform": "wire",
        "url": "https://baltic.gov/buoy14",
        "published_at": datetime(2026, 4, 2, 10, 0, tzinfo=timezone.utc),
    }
    doc, app, _, _ = ingest_or_reconcile_record(p3a_db, rec, src)
    p3a_db.commit()

    # Create verifiable Evidence record linked to canonical Document
    ev = create_evidence_item(
        session=p3a_db,
        document_id=doc.id,
        excerpt="Critical maintenance on fairway buoy #14 completed",
        analyst_notes="Verified navigation safety notice",
    )
    assert ev.evidence_id.startswith("EVID-")

    # Second appearance of same content from another publisher arrives
    src2 = Source(name="Maritime Security Gazette", platform="trade_press")
    p3a_db.add(src2)
    p3a_db.commit()
    rec2 = {
        "text": rec["text"],
        "author": "press_desk",
        "platform": "trade_press",
        "url": "https://maritimesecurity.org/buoy14-reprint",
        "published_at": datetime(2026, 4, 2, 14, 0, tzinfo=timezone.utc),
    }
    ingest_or_reconcile_record(p3a_db, rec2, src2)
    p3a_db.commit()

    # Provenance lookup
    prov = get_evidence_provenance(p3a_db, ev.evidence_id)
    assert prov is not None
    assert prov["evidence_id"] == ev.evidence_id
    assert prov["document_id"] == doc.id
    assert prov["content_hash_sha256"] == doc.content_hash
    # Appearance metadata is accessible
    assert prov["appearances_count"] == 2
    assert len(prov["appearances"]) == 2
    assert any(a["platform"] == "wire" for a in prov["appearances"])
    assert any(a["platform"] == "trade_press" for a in prov["appearances"])


# ==============================================================================
# TEST H: INVESTIGATION ISOLATION PRESERVED
# ==============================================================================

def test_appearance_handling_preserves_investigation_boundaries(p3a_db):
    """
    Verify that appearance handling cannot bypass cross-investigation evidence boundaries.
    Evidence attached to Case 1 cannot be hijacked or cited into Case 2.
    """
    inv1 = Investigation(title="Case 1: Baltic Operations", research_question="Q1", status="OPEN")
    inv2 = Investigation(title="Case 2: Isthmus Monitor", research_question="Q2", status="OPEN")
    src = Source(name="Feed Source", platform="web")
    p3a_db.add_all([inv1, inv2, src])
    p3a_db.commit()

    rec = {"text": "Confidential logistics report body.", "author": "agent_x", "platform": "web"}
    doc, app, _, _ = ingest_or_reconcile_record(p3a_db, rec, src)
    p3a_db.commit()

    ev = create_evidence_item(
        p3a_db,
        document_id=doc.id,
        excerpt="Confidential logistics report",
        investigation_id=inv1.id,
    )

    # Attempt to attach to Case 2 without transfer permission must fail
    _, ok, msg = attach_evidence_to_investigation(p3a_db, inv2.id, ev.evidence_id, allow_transfer=False, system_context=True)
    assert ok is False
    assert "currently attached to Investigation #1" in msg

    # Finding in Case 2 citing Case 1 evidence cannot be approved
    f2 = AnalyticFinding(
        investigation_id=inv2.id,
        finding=f"Finding in Case 2 citing Case 1 evidence [{ev.evidence_id}].",
        analyst_validated=False,
    )
    f2.set_evidence_ids([ev.evidence_id])
    p3a_db.add(f2)
    p3a_db.commit()

    _, app_ok, app_msg = approve_and_validate_finding(p3a_db, inv2.id, f2.id, system_context=True)
    assert app_ok is False
    assert "assigned to Case #1" in app_msg


# ==============================================================================
# TEST I: BACKWARD COMPATIBILITY (Investigations & Reports Function Unchanged)
# ==============================================================================

def test_backward_compatibility_investigations_and_reports(p3a_db):
    """Verify that existing investigation reporting and executive briefs function flawlessly."""
    inv = Investigation(title="Strategic Corridor Case", research_question="Assess transit throughput", status="OPEN")
    src = Source(name="Port Registry", platform="web")
    p3a_db.add_all([inv, src])
    p3a_db.commit()

    rec = {"text": "Weekly canal throughput recorded 182 commercial vessels.", "author": "port_admin", "platform": "web"}
    doc, app, _, _ = ingest_or_reconcile_record(p3a_db, rec, src)
    p3a_db.commit()

    ev = create_evidence_item(
        p3a_db,
        document_id=doc.id,
        excerpt="Weekly canal throughput recorded 182 commercial vessels.",
        investigation_id=inv.id,
    )

    f = AnalyticFinding(
        investigation_id=inv.id,
        finding=f"Throughput stable at 182 commercial vessels [{ev.evidence_id}].",
        confidence="High",
        analyst_validated=True,
    )
    f.set_evidence_ids([ev.evidence_id])
    p3a_db.add(f)
    p3a_db.commit()

    # Generate the analyst report (13 canonical + 6 integrity sections)
    rep = generate_analyst_report(p3a_db, inv.id, system_context=True)
    assert rep is not None
    assert len(rep["sections"]) == 19
    assert "[HUMAN VALIDATED]" in rep["sections"]["5. Key Findings"]

    # Generate 8-section Executive Brief
    brief = generate_executive_brief(p3a_db, inv.id, system_context=True)
    assert brief is not None
    assert len(brief["sections"]) == 8


# ==============================================================================
# TEST J: DATABASE INTEGRITY (Cascades, Foreign Keys, Indexes)
# ==============================================================================

def test_database_integrity_cascade_deletion_and_foreign_keys(p3a_db):
    """
    Verify that deleting a canonical Document automatically cascades to its DocumentAppearance records
    while preserving Source records and foreign key constraints.
    """
    src = Source(name="Temporary Source", platform="temp_web")
    p3a_db.add(src)
    p3a_db.commit()

    rec = {"text": "Temporary bulletin text.", "author": "temp_author", "platform": "temp_web"}
    doc, app, _, _ = ingest_or_reconcile_record(p3a_db, rec, src)
    p3a_db.commit()

    doc_id = doc.id
    app_id = app.id
    src_id = src.id

    assert p3a_db.query(DocumentAppearance).filter_by(id=app_id).first() is not None

    # Delete Document -> DocumentAppearance must cascade delete
    p3a_db.delete(doc)
    p3a_db.commit()

    assert p3a_db.query(Document).filter_by(id=doc_id).first() is None
    assert p3a_db.query(DocumentAppearance).filter_by(id=app_id).first() is None
    # Source must remain intact
    assert p3a_db.query(Source).filter_by(id=src_id).first() is not None
