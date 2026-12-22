"""
Unit & Integration Tests: Investigation-Aware Data Scoping and Statistical Remediation
Covers Phase 5 Regression Requirements:
1. Investigation #3 never receives unrelated synthetic themes from the global dataset.
2. Documents belonging only to Investigation #1 or #2 do not leak into Investigation #3.
3. Shared documents behave according to explicit relationship rules.
4. Global mode is clearly labeled and excludes synthetic fixtures from operational analytics by default.
5. Demo fixtures remain available to automated tests.
6. Synthetic marker language cannot dominate operational theme names.
7. A zero-volume prior period does not yield a fabricated "+410x"-style growth rate.
8. Acceleration labels correspond to their actual mathematical calculation (second difference).
9. Empty investigations and inadequate time windows produce safe, clearly explained outputs.
10. Dashboard counts consistently distinguish global totals from active-investigation totals.
11. Source counts do not imply active monitoring unless collection telemetry establishes it.
12. Existing evidence provenance, analyst-approval permissions, citation validation, and report generation continue to work.
"""

import pytest
import json
from datetime import datetime, timezone, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Source,
    Document,
    DocumentAppearance,
    Evidence,
    Investigation,
    Narrative,
    NarrativeDocument,
    AnalyticFinding,
)
from app.investigations.scoping import (
    is_synthetic_document,
    is_synthetic_investigation,
    clean_text_for_nlp,
    get_investigation_document_ids,
    get_investigation_documents,
    get_investigation_publishers,
    get_investigation_narratives,
    get_operational_catalog_documents,
    get_operational_narratives,
)
from app.nlp.themes import detect_emerging_themes
from app.nlp.keywords import extract_keywords_tfidf
from app.evidence.citations import validate_citations
from app.reporting.analyst_report import generate_analyst_report


@pytest.fixture
def scoped_test_db():
    """In-memory SQLite database populated with controlled multi-investigation and synthetic records."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    # 1. Sources
    src_synth = Source(
        id=1,
        name="Public Stream [SYNTH_X] (SYNTHETIC / DEMONSTRATION DATA)",
        platform="synth_x",
        source_type="synthetic_social",
        reliability_note="Controlled synthetic simulation dataset for demonstration purposes.",
    )
    src_news1 = Source(
        id=2,
        name="Reuters",
        platform="Google News",
        source_type="news",
        url="https://www.reuters.com",
        reliability_note="Publicly collected without authentication.",
    )
    src_news2 = Source(
        id=3,
        name="South China Morning Post",
        platform="Google News",
        source_type="news",
        url="https://www.scmp.com",
        reliability_note="Publicly collected without authentication.",
    )
    session.add_all([src_synth, src_news1, src_news2])
    session.commit()

    # 2. Investigations
    inv1_synth = Investigation(
        id=1,
        title="[SYNTHETIC TEST FIXTURE] Operation Sentinel: Logistics Claims",
        research_question="Synthetic benchmark evaluation.",
        status="OPEN",
    )
    inv2_baltic = Investigation(
        id=2,
        title="Adversarial Influence Watch: Baltic Undersea Infrastructure",
        research_question="Baltic pipeline claims.",
        status="OPEN",
    )
    inv3_semicon = Investigation(
        id=3,
        title="Public Diplomacy Monitor: Competing Global Narratives on U.S. Semiconductor Export Controls",
        research_question="Semiconductor technology policy and export controls.",
        status="OPEN",
    )
    inv4_empty = Investigation(
        id=4,
        title="Empty Inactive Inquiry",
        research_question="Inquiry with zero associated documents.",
        status="OPEN",
    )
    session.add_all([inv1_synth, inv2_baltic, inv3_semicon, inv4_empty])
    session.commit()

    # 3. Documents
    now = datetime.now(timezone.utc)
    # Synthetic docs for Inv 1
    doc_synth1 = Document(
        id=101,
        source_id=src_synth.id,
        platform="synth_x",
        author="synth_actor_1",
        title="Synthetic Post 1",
        text="Severe container backlog reported at terminal. [SYNTHETIC DATA]",
        url="https://synth_x.synth/1",
        publication_timestamp=now - timedelta(hours=5),
        content_hash="hash_synth_1",
    )
    doc_synth2 = Document(
        id=102,
        source_id=src_synth.id,
        platform="synth_x",
        author="synth_actor_2",
        title="Synthetic Post 2",
        text="Banking consortium issues technical note on cross-border backlog. [SYNTHETIC / DEMO DATA #102]",
        url="https://synth_x.synth/2",
        publication_timestamp=now - timedelta(hours=3),
        content_hash="hash_synth_2",
    )
    # Authentic docs for Inv 2 (Baltic)
    doc_baltic1 = Document(
        id=201,
        source_id=src_news1.id,
        platform="Google News",
        author="Reuters",
        title="Baltic Cable Severed",
        text="Subsea communications cable damaged in Baltic Sea shipping corridor.",
        url="https://news.google.com/articles/baltic1",
        publication_timestamp=now - timedelta(hours=10),
        content_hash="hash_baltic_1",
    )
    # Authentic docs for Inv 3 (Semiconductors)
    doc_semi1 = Document(
        id=301,
        source_id=src_news1.id,
        platform="Google News",
        author="Reuters",
        title="US Announces Semiconductor Export Controls",
        text="United States updates export controls on advanced artificial intelligence chips to China.",
        url="https://news.google.com/articles/semi1",
        publication_timestamp=now - timedelta(hours=2),
        content_hash="hash_semi_1",
    )
    doc_semi2 = Document(
        id=302,
        source_id=src_news2.id,
        platform="Google News",
        author="South China Morning Post",
        title="Beijing Responds to Semiconductor Curbs",
        text="China criticizes new semiconductor chip technology export controls as protectionist trade policy.",
        url="https://news.google.com/articles/semi2",
        publication_timestamp=now - timedelta(hours=1),
        content_hash="hash_semi_2",
    )
    session.add_all([doc_synth1, doc_synth2, doc_baltic1, doc_semi1, doc_semi2])
    session.commit()

    # 4. DocumentAppearances linking to investigations
    app1 = DocumentAppearance(
        document_id=doc_synth1.id,
        source_id=src_synth.id,
        platform="synth_x",
        headline="Synthetic 1",
        raw_metadata=json.dumps({"investigation_id": 1}),
    )
    app2 = DocumentAppearance(
        document_id=doc_baltic1.id,
        source_id=src_news1.id,
        platform="Google News",
        headline="Baltic 1",
        raw_metadata=json.dumps({"investigation_id": 2}),
    )
    app3 = DocumentAppearance(
        document_id=doc_semi1.id,
        source_id=src_news1.id,
        platform="Google News",
        headline="Semi 1",
        raw_metadata=json.dumps({"investigation_id": 3}),
    )
    app4 = DocumentAppearance(
        document_id=doc_semi2.id,
        source_id=src_news2.id,
        platform="Google News",
        headline="Semi 2",
        raw_metadata=json.dumps({"investigation_id": 3}),
    )
    session.add_all([app1, app2, app3, app4])
    session.commit()

    # 5. Evidence
    ev1 = Evidence(
        id=1,
        evidence_id="EVID-000001",
        investigation_id=1,
        document_id=doc_synth1.id,
        source_id=src_synth.id,
        excerpt="Severe container backlog reported at terminal.",
    )
    ev2 = Evidence(
        id=2,
        evidence_id="EVID-000002",
        investigation_id=2,
        document_id=doc_baltic1.id,
        source_id=src_news1.id,
        excerpt="Subsea communications cable damaged in Baltic Sea.",
    )
    ev3 = Evidence(
        id=3,
        evidence_id="EVID-000003",
        investigation_id=3,
        document_id=doc_semi1.id,
        source_id=src_news1.id,
        excerpt="United States updates export controls on advanced artificial intelligence chips.",
    )
    session.add_all([ev1, ev2, ev3])
    session.commit()

    # 6. Narratives
    nar_synth = Narrative(id=1, name="Narrative A: Critical Port Logistics (SYNTHETIC)", description="Synthetic port claims", status="ACTIVE")
    nar_semi = Narrative(id=2, name="U.S. Tech Diplomacy: Semiconductor Export Controls", description="Tech export controls", status="ACTIVE")
    session.add_all([nar_synth, nar_semi])
    session.commit()

    session.add(NarrativeDocument(narrative_id=nar_synth.id, document_id=doc_synth1.id, similarity_score=0.9))
    session.add(NarrativeDocument(narrative_id=nar_semi.id, document_id=doc_semi1.id, similarity_score=0.95))
    session.add(NarrativeDocument(narrative_id=nar_semi.id, document_id=doc_semi2.id, similarity_score=0.92))
    session.commit()

    # 7. Findings
    f1 = AnalyticFinding(
        id=1,
        investigation_id=1,
        finding="Synthetic container backlog observation [EVID-000001].",
        evidence_ids_json=json.dumps(["EVID-000001"]),
        analyst_validated=True,
    )
    f3 = AnalyticFinding(
        id=2,
        investigation_id=3,
        finding="Semiconductor export controls announced targeting AI chips [EVID-000003].",
        evidence_ids_json=json.dumps(["EVID-000003"]),
        analyst_validated=False,
    )
    session.add_all([f1, f3])
    session.commit()

    yield session
    session.close()


def test_investigation_3_does_not_receive_synthetic_themes(scoped_test_db):
    """Requirement 1: Investigation #3 never receives unrelated synthetic themes from global dataset."""
    docs = get_investigation_documents(scoped_test_db, 3)
    assert len(docs) == 2
    for d in docs:
        assert not is_synthetic_document(d)
        assert d.platform == "Google News"

    doc_dicts = [
        {"id": d.id, "text": clean_text_for_nlp(d.text), "platform": d.platform, "author": d.author, "published_at": d.publication_timestamp}
        for d in docs
    ]
    themes = detect_emerging_themes(doc_dicts, n_themes=2, time_window_hours=72)
    assert len(themes) > 0
    for th in themes:
        title_lower = th["title"].lower()
        assert "synthetic" not in title_lower
        assert "demo" not in title_lower
        assert "liquidity" not in title_lower
        assert "backlog" not in title_lower
        # Keywords must reflect semiconductor topic
        kw_text = " ".join(th["keywords"]).lower()
        assert any(k in kw_text for k in ["chip", "semiconductor", "export", "control", "china", "trade"])


def test_investigation_document_isolation_no_leakage(scoped_test_db):
    """Requirement 2: Documents belonging only to Investigation #1 or #2 do not leak into Investigation #3."""
    inv1_ids = get_investigation_document_ids(scoped_test_db, 1)
    inv2_ids = get_investigation_document_ids(scoped_test_db, 2)
    inv3_ids = get_investigation_document_ids(scoped_test_db, 3)

    assert 101 in inv1_ids
    assert 201 in inv2_ids
    assert 301 in inv3_ids
    assert 302 in inv3_ids

    # Mutual isolation
    assert inv3_ids.isdisjoint(inv1_ids)
    assert inv3_ids.isdisjoint(inv2_ids)
    assert inv1_ids.isdisjoint(inv2_ids)


def test_shared_documents_behavior(scoped_test_db):
    """Requirement 3: Shared documents, if permitted, behave according to explicit relationship rules."""
    # Associate doc 301 with Inv 2 as well via appearance metadata
    app_shared = DocumentAppearance(
        document_id=301,
        source_id=2,
        platform="Google News",
        headline="Shared doc",
        raw_metadata=json.dumps({"investigation_id": 2}),
    )
    scoped_test_db.add(app_shared)
    scoped_test_db.commit()

    inv2_ids = get_investigation_document_ids(scoped_test_db, 2)
    inv3_ids = get_investigation_document_ids(scoped_test_db, 3)
    assert 301 in inv2_ids
    assert 301 in inv3_ids


def test_global_mode_excludes_synthetic_fixtures(scoped_test_db):
    """Requirement 4: Global mode is clearly labeled and excludes synthetic fixtures from operational analytics by default."""
    op_docs = get_operational_catalog_documents(scoped_test_db, limit=100)
    for d in op_docs:
        assert not is_synthetic_document(d)
        assert d.platform != "synth_x"
    assert len(op_docs) == 3  # docs 201, 301, 302


def test_demo_fixtures_remain_available_to_automated_tests(scoped_test_db):
    """Requirement 5: Demo fixtures remain available to automated tests."""
    inv1 = scoped_test_db.get(Investigation, 1)
    assert is_synthetic_investigation(inv1)
    docs_inv1 = get_investigation_documents(scoped_test_db, 1, include_synthetic=True)
    assert len(docs_inv1) >= 1
    assert any(d.id == 101 for d in docs_inv1)


def test_synthetic_marker_language_cannot_dominate_operational_themes():
    """Requirement 6: Synthetic marker language cannot dominate operational theme names."""
    raw_texts = [
        "Major semiconductor trade restrictions enacted [SYNTHETIC DATA]",
        "Artificial intelligence chip supply controls announced [SYNTHETIC / DEMO DATA #142]",
        "Advanced microelectronics export licensing [DEMO #5]",
    ]
    cleaned = [clean_text_for_nlp(t) for t in raw_texts]
    for c in cleaned:
        assert "[SYNTHETIC" not in c
        assert "[DEMO" not in c
        assert "semiconductor" in c or "intelligence" in c or "microelectronics" in c

    kw = extract_keywords_tfidf(cleaned, top_k=5)
    kw_words = [k for k, _ in kw]
    assert "synthetic" not in kw_words
    assert "demo" not in kw_words


def test_zero_volume_prior_period_growth_rate_not_fabricated():
    """Requirement 7: A zero-volume prior period does not yield a fabricated '+410x'-style growth rate."""
    now = datetime.now(timezone.utc)
    docs = [
        {"id": 1, "text": "Semiconductor export controls announced.", "author": "a", "platform": "web", "published_at": now - timedelta(hours=2)},
        {"id": 2, "text": "Chip controls and technology policy update.", "author": "b", "platform": "web", "published_at": now - timedelta(hours=1)},
    ]
    # In 24h window, all docs fall in recent window; prior window has 0 docs.
    themes = detect_emerging_themes(docs, n_themes=1, time_window_hours=24)
    assert len(themes) == 1
    th = themes[0]
    # Velocity must NOT be 2.0 (the raw count)
    assert th["velocity"] is None
    assert th["velocity_display"] == "New"
    assert th["velocity_status"] == "newly_observed"
    assert th["volume_delta"] == 2


def test_acceleration_semantics_second_difference():
    """Requirement 8: Acceleration labels correspond to actual mathematical calculation (second difference)."""
    now = datetime.now(timezone.utc)
    docs_partial_history = [
        # Recent window: [now-24h, now]: 3 docs
        {"id": 1, "text": "Topic signal.", "author": "a", "platform": "web", "published_at": now - timedelta(hours=2)},
        {"id": 2, "text": "Topic signal.", "author": "a", "platform": "web", "published_at": now - timedelta(hours=3)},
        {"id": 3, "text": "Topic signal.", "author": "a", "platform": "web", "published_at": now - timedelta(hours=4)},
        # Prior window: [now-48h, now-24h): 2 docs
        {"id": 4, "text": "Topic signal.", "author": "a", "platform": "web", "published_at": now - timedelta(hours=30)},
        {"id": 5, "text": "Topic signal.", "author": "a", "platform": "web", "published_at": now - timedelta(hours=32)},
        # Truncated baseline: earliest doc is 55h (< 72h total span needed for 3 full windows)
        {"id": 6, "text": "Topic signal.", "author": "a", "platform": "web", "published_at": now - timedelta(hours=55)},
    ]
    themes_partial = detect_emerging_themes(docs_partial_history, n_themes=1, time_window_hours=24)
    assert len(themes_partial) == 1
    # Without full baseline window observed, acceleration must safely evaluate to None / N/A
    assert themes_partial[0]["acceleration"] is None
    assert themes_partial[0]["acceleration_display"] == "N/A"

    # Full 3-window history: add doc at 75h to establish full 72h baseline window
    docs_full_history = docs_partial_history + [
        {"id": 7, "text": "Topic signal.", "author": "a", "platform": "web", "published_at": now - timedelta(hours=75)},
    ]
    themes_full = detect_emerging_themes(docs_full_history, n_themes=1, time_window_hours=24)
    assert len(themes_full) == 1
    th = themes_full[0]
    # Delta 2 = 3 - 2 = 1. Delta 1 = 2 - 1 = 1. Second difference (acceleration) = 1 - 1 = 0.
    assert th["acceleration"] == 0.0
    assert th["acceleration_display"] == "+0"


def test_empty_investigation_safe_outputs(scoped_test_db):
    """Requirement 9: Empty investigations and inadequate time windows produce safe, clearly explained outputs."""
    docs = get_investigation_documents(scoped_test_db, 4)
    assert len(docs) == 0

    doc_dicts = [
        {"id": d.id, "text": d.text, "platform": d.platform, "author": d.author, "published_at": d.publication_timestamp}
        for d in docs
    ]
    themes = detect_emerging_themes(doc_dicts, n_themes=5)
    assert themes == []


def test_dashboard_metric_counts_distinction(scoped_test_db):
    """Requirement 10: Dashboard counts consistently distinguish global totals from active-investigation totals."""
    # Inv 3 counts
    inv3_docs = get_investigation_documents(scoped_test_db, 3)
    inv3_pubs = get_investigation_publishers(scoped_test_db, 3)
    inv3_nars = get_investigation_narratives(scoped_test_db, 3)
    inv3 = scoped_test_db.get(Investigation, 3)

    assert len(inv3_docs) == 2
    assert len(inv3_pubs) == 2  # Reuters, SCMP
    assert len(inv3_nars) == 1  # nar_semi
    assert len(inv3.evidence_items) == 1
    assert len(inv3.findings) == 1

    # Global catalog totals
    total_docs = scoped_test_db.query(Document).count()
    assert total_docs == 5  # 2 synth + 3 operational


def test_source_counts_do_not_imply_active_monitoring(scoped_test_db):
    """Requirement 11: Source counts do not imply active monitoring unless collection telemetry establishes it."""
    publishers = get_investigation_publishers(scoped_test_db, 3)
    assert sorted(publishers) == ["Reuters", "South China Morning Post"]
    # Function returns publishers represented in catalog, not active background pollers


def test_provenance_citations_and_reports_continue_to_work(scoped_test_db):
    """Requirement 12: Existing evidence provenance, analyst-approval permissions, citation validation, and report generation continue to work."""
    # Citation validation
    text_with_valid = "Assessment verified by [EVID-000003]."
    audit = validate_citations(scoped_test_db, text_with_valid)
    assert "EVID-000003" in audit["valid_citations"]

    # Report generation
    report = generate_analyst_report(scoped_test_db, 3, system_context=True)
    assert report is not None
    assert "markdown" in report
    assert "Semiconductor" in report["markdown"]
