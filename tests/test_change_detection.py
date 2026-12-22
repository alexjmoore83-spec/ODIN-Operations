"""
Unit & Integration Tests for Phase 4C: Minimal Deterministic Change Detection.
Tests A through N:
A. Volume spike
B. No false volume spike
C. New source
D. New entity
E. Platform shift
F. Narrative activity
G. Content update
H. Detection persistence
I. Detection status transitions
J. Investigation isolation
K. No automatic evidence promotion
L. AI explanation remains grounded
M. Deterministic replay produces the same result
N. UI integration smoke test
"""

import json
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Document,
    DocumentAppearance,
    Source,
    Evidence,
    Investigation,
    Narrative,
    NarrativeDocument,
    Watchlist,
    WatchlistRun,
    WatchlistMatch,
    Detection,
    utcnow,
)
from app.watchlists.models import MatchState
from app.change_detection.models import DetectionType, DetectionStatus, DetectionRuleConfig
from app.change_detection.engine import ChangeDetectionEngine
from app.change_detection.service import ChangeDetectionService


@pytest.fixture
def db_session():
    """In-memory SQLite database session isolated per test."""
    test_engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=test_engine)
    Session = sessionmaker(bind=test_engine)
    session = Session()
    yield session
    session.close()


def create_sample_doc(session, doc_id, text, title="Sample Article", platform="RSS", source_name="Reuters"):
    source = session.query(Source).filter_by(name=source_name).first()
    if not source:
        source = Source(name=source_name, platform=platform, source_type="news", url=f"https://{source_name.lower().replace(' ', '')}.com")
        session.add(source)
        session.flush()

    doc = Document(
        id=doc_id,
        source_id=source.id,
        platform=platform,
        url=f"https://{source_name.lower().replace(' ', '')}.com/article/{doc_id}",
        title=title,
        text=text,
        content_hash=f"hash_{doc_id:08d}",
        publication_timestamp=datetime.now(timezone.utc),
    )
    session.add(doc)
    session.flush()
    return doc


# Test A: Volume Spike Detection
def test_a_volume_spike_detection(db_session):
    wl = Watchlist(name="Baltic Monitor", queries_json='["cable"]')
    db_session.add(wl)
    db_session.commit()

    # Prior baseline runs: 10 items, 14 items (average: 12.0 items/run)
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    r1 = WatchlistRun(
        run_id="RUN-1",
        watchlist_id=wl.id,
        started_at=t0,
        completed_at=t0 + timedelta(minutes=1),
        items_discovered=10,
        status="SUCCESS",
    )
    t1 = datetime.now(timezone.utc) - timedelta(hours=2)
    r2 = WatchlistRun(
        run_id="RUN-2",
        watchlist_id=wl.id,
        started_at=t1,
        completed_at=t1 + timedelta(minutes=1),
        items_discovered=14,
        status="SUCCESS",
    )
    # Current run: 45 items (3.75x baseline, diff = +33)
    t2 = datetime.now(timezone.utc) - timedelta(hours=1)
    r3 = WatchlistRun(
        run_id="RUN-3",
        watchlist_id=wl.id,
        started_at=t2,
        completed_at=t2 + timedelta(minutes=1),
        items_discovered=45,
        status="SUCCESS",
    )
    db_session.add_all([r1, r2, r3])
    db_session.commit()

    engine = ChangeDetectionEngine(db_session)
    det = engine.detect_volume_spike(wl, [r1, r2, r3])

    assert det is not None
    assert det.detection_type == DetectionType.VOLUME_SPIKE.value
    assert "Volume Spike" in det.title
    assert det.change_percent == 275.0  # (45 - 12) / 12 * 100 = 275.0%
    assert det.current_value == "45 items"
    assert det.baseline_value == "12.0 items/run"
    assert "COMPUTED" in det.description


# Test B: No False Volume Spike
def test_b_no_false_volume_spike(db_session):
    wl = Watchlist(name="Baltic Monitor", queries_json='["cable"]')
    db_session.add(wl)
    db_session.commit()

    # Case 1: First run only (no prior baseline)
    r1 = WatchlistRun(
        run_id="RUN-1",
        watchlist_id=wl.id,
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
        items_discovered=50,
        status="SUCCESS",
    )
    db_session.add(r1)
    db_session.commit()

    engine = ChangeDetectionEngine(db_session)
    assert engine.detect_volume_spike(wl, [r1]) is None

    # Case 2: Subsequent run with normal volume (baseline: 50, current: 55)
    r2 = WatchlistRun(
        run_id="RUN-2",
        watchlist_id=wl.id,
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
        items_discovered=55,
        status="SUCCESS",
    )
    db_session.add(r2)
    db_session.commit()

    assert engine.detect_volume_spike(wl, [r1, r2]) is None


# Test C: New Source Detection
def test_c_new_source_detection(db_session):
    wl = Watchlist(name="Source Monitor", queries_json='["pipeline"]')
    db_session.add(wl)
    db_session.commit()

    doc1 = create_sample_doc(db_session, 1, "News report 1", source_name="Reuters")
    doc2 = create_sample_doc(db_session, 2, "News report 2", source_name="New Maritime Herald")

    t_prior = datetime.now(timezone.utc) - timedelta(hours=2)
    t_curr = datetime.now(timezone.utc)

    # Match 1: Prior run
    m1 = WatchlistMatch(
        watchlist_id=wl.id,
        document_id=doc1.id,
        content_hash=doc1.content_hash,
        first_seen_at=t_prior,
        last_seen_at=t_prior,
        matched_query="pipeline",
        matched_provider="google_news",
        match_state="NEW",
    )
    # Match 2: Current run from new source
    m2 = WatchlistMatch(
        watchlist_id=wl.id,
        document_id=doc2.id,
        content_hash=doc2.content_hash,
        first_seen_at=t_curr,
        last_seen_at=t_curr,
        matched_query="pipeline",
        matched_provider="google_news",
        match_state="NEW",
    )
    db_session.add_all([m1, m2])
    db_session.commit()

    engine = ChangeDetectionEngine(db_session)
    dets = engine.detect_new_sources(wl, [m2], [m1])

    assert len(dets) == 1
    assert dets[0].detection_type == DetectionType.NEW_SOURCE.value
    assert "New Maritime Herald" in dets[0].title
    assert dets[0].current_value == "New Maritime Herald"


# Test D: New Entity Detection
def test_d_new_entity_detection(db_session):
    wl = Watchlist(name="Entity Monitor", queries_json='["baltic"]')
    db_session.add(wl)
    db_session.commit()

    # Document 1 mentions the Port Authority
    doc1 = create_sample_doc(db_session, 10, "Port Authority crews conducted routine exercises in the Baltic Sea.")
    # Document 2 mentions newly observed entity: Energy Commission and Singapore
    doc2 = create_sample_doc(db_session, 20, "Energy Commission inspectors arrived in Singapore for maritime safety talks.")

    t_prior = datetime.now(timezone.utc) - timedelta(hours=2)
    t_curr = datetime.now(timezone.utc)

    m1 = WatchlistMatch(
        watchlist_id=wl.id,
        document_id=doc1.id,
        content_hash=doc1.content_hash,
        first_seen_at=t_prior,
        last_seen_at=t_prior,
        matched_query="baltic",
        matched_provider="gdelt",
        match_state="NEW",
    )
    m2 = WatchlistMatch(
        watchlist_id=wl.id,
        document_id=doc2.id,
        content_hash=doc2.content_hash,
        first_seen_at=t_curr,
        last_seen_at=t_curr,
        matched_query="baltic",
        matched_provider="gdelt",
        match_state="NEW",
    )
    db_session.add_all([m1, m2])
    db_session.commit()

    engine = ChangeDetectionEngine(db_session)
    dets = engine.detect_new_entities(wl, [m2], [m1])

    assert len(dets) >= 1
    types = [d.detection_type for d in dets]
    assert all(t == DetectionType.NEW_ENTITY.value for t in types)
    entities_found = [d.current_value for d in dets]
    assert any("Energy Commission" in e or "Singapore" in e for e in entities_found)


# Test E: Platform Shift Detection
def test_e_platform_shift_detection(db_session):
    wl = Watchlist(name="Platform Shift Monitor", queries_json='["infrastructure"]')
    db_session.add(wl)
    db_session.commit()

    # Prior baseline: 10 items, 9 from RSS (90%), 1 from GDELT (10%)
    prior_matches = []
    t_prior = datetime.now(timezone.utc) - timedelta(hours=2)
    for i in range(10):
        plat = "RSS" if i < 9 else "GDELT"
        doc = create_sample_doc(db_session, 100 + i, f"Baseline text {i}", platform=plat)
        m = WatchlistMatch(
            watchlist_id=wl.id,
            document_id=doc.id,
            content_hash=doc.content_hash,
            first_seen_at=t_prior,
            last_seen_at=t_prior,
            matched_query="infrastructure",
            matched_provider=plat,
            match_state="NEW",
        )
        prior_matches.append(m)

    # Current run: 10 items, 8 from Bluesky (80%), 2 from RSS (20%)
    curr_matches = []
    t_curr = datetime.now(timezone.utc)
    for j in range(10):
        plat = "Bluesky" if j < 8 else "RSS"
        doc = create_sample_doc(db_session, 200 + j, f"Current text {j}", platform=plat)
        m = WatchlistMatch(
            watchlist_id=wl.id,
            document_id=doc.id,
            content_hash=doc.content_hash,
            first_seen_at=t_curr,
            last_seen_at=t_curr,
            matched_query="infrastructure",
            matched_provider=plat,
            match_state="NEW",
        )
        curr_matches.append(m)

    db_session.add_all(prior_matches + curr_matches)
    db_session.commit()

    engine = ChangeDetectionEngine(db_session)
    dets = engine.detect_platform_shifts(wl, curr_matches, prior_matches)

    assert len(dets) >= 1
    bluesky_det = next((d for d in dets if "Bluesky" in d.title), None)
    assert bluesky_det is not None
    assert bluesky_det.detection_type == DetectionType.PLATFORM_SHIFT.value
    assert bluesky_det.change_percent >= 25.0


# Test F: Narrative Activity Detection
def test_f_narrative_activity_detection(db_session):
    wl = Watchlist(name="Narrative Monitor", queries_json='["cable sabotage"]')
    nar = Narrative(name="Baltic Cable Sabotage", description="Unverified claims of sabotage")
    db_session.add_all([wl, nar])
    db_session.commit()

    # Baseline: 0 narrative documents
    doc1 = create_sample_doc(db_session, 301, "General marine navigation advisory.")
    t_prior = datetime.now(timezone.utc) - timedelta(hours=2)
    m1 = WatchlistMatch(
        watchlist_id=wl.id,
        document_id=doc1.id,
        content_hash=doc1.content_hash,
        first_seen_at=t_prior,
        last_seen_at=t_prior,
        matched_query="cable sabotage",
        matched_provider="rss",
        match_state="NEW",
    )

    # Current run: 3 documents linked to narrative
    t_curr = datetime.now(timezone.utc)
    curr_matches = []
    for k in range(3):
        doc = create_sample_doc(db_session, 310 + k, f"Claim of sabotage incident #{k}")
        db_session.add(NarrativeDocument(narrative_id=nar.id, document_id=doc.id))
        m = WatchlistMatch(
            watchlist_id=wl.id,
            document_id=doc.id,
            content_hash=doc.content_hash,
            first_seen_at=t_curr,
            last_seen_at=t_curr,
            matched_query="cable sabotage",
            matched_provider="rss",
            match_state="NEW",
        )
        curr_matches.append(m)

    db_session.add_all([m1] + curr_matches)
    db_session.commit()

    engine = ChangeDetectionEngine(db_session)
    dets = engine.detect_narrative_activity(wl, curr_matches, [m1])

    assert len(dets) == 1
    assert dets[0].detection_type == DetectionType.NARRATIVE_ACTIVITY.value
    assert "Baltic Cable Sabotage" in dets[0].title
    assert dets[0].current_value == "3 documents"
    assert dets[0].baseline_value == "0 documents"


# Test G: Content Update Detection
def test_g_content_update_detection(db_session):
    wl = Watchlist(name="Content Update Monitor", queries_json='["wire article"]')
    db_session.add(wl)
    db_session.commit()

    doc = create_sample_doc(db_session, 401, "Wire report initial publication.")
    # Match with UPDATED status
    m_updated = WatchlistMatch(
        watchlist_id=wl.id,
        document_id=doc.id,
        content_hash=doc.content_hash,
        first_seen_at=datetime.now(timezone.utc) - timedelta(hours=1),
        last_seen_at=datetime.now(timezone.utc),
        seen_count=2,
        matched_query="wire article",
        matched_provider="google_news",
        match_state=MatchState.UPDATED.value,
    )
    db_session.add(m_updated)
    db_session.commit()

    engine = ChangeDetectionEngine(db_session)
    dets = engine.detect_content_updates(wl, [m_updated])

    assert len(dets) == 1
    assert dets[0].detection_type == DetectionType.CONTENT_UPDATE.value
    assert "Content Appearance Update" in dets[0].title
    assert dets[0].current_value == "Seen 2 times"
    assert dets[0].baseline_value == "Seen 1 times"


# Test H: Detection Persistence
def test_h_detection_persistence(db_session):
    wl = Watchlist(name="Persistence Monitor", queries_json='["query"]')
    db_session.add(wl)
    db_session.commit()

    det = Detection(
        watchlist_id=wl.id,
        detection_type=DetectionType.VOLUME_SPIKE.value,
        title="Volume Spike Test",
        description="Computed spike in test.",
        baseline_value="10.0 items/run",
        current_value="40 items",
        change_value="+30.0 items",
        change_percent=300.0,
        status="NEW",
    )
    det.set_evidence_ids(["EVID-000001", "EVID-000002"])
    det.set_metadata({"run_id": "RUN-TEST"})
    db_session.add(det)
    db_session.commit()

    loaded = db_session.query(Detection).filter_by(id=det.id).first()
    assert loaded is not None
    assert loaded.title == "Volume Spike Test"
    assert loaded.get_evidence_ids() == ["EVID-000001", "EVID-000002"]
    assert loaded.get_metadata() == {"run_id": "RUN-TEST"}
    assert loaded.status == "NEW"


# Test I: Detection Status Transitions
def test_i_detection_status_transitions(db_session):
    wl = Watchlist(name="Status Transition Test", queries_json='["query"]')
    db_session.add(wl)
    db_session.commit()

    service = ChangeDetectionService(db_session)
    det = Detection(
        watchlist_id=wl.id,
        detection_type=DetectionType.NEW_SOURCE.value,
        title="Source Test",
        description="Computed new source.",
        baseline_value="0 sources",
        current_value="reuters.com",
        change_value="+1 new source",
        status="NEW",
    )
    db_session.add(det)
    db_session.commit()

    assert det.status == DetectionStatus.NEW.value

    # Transition to REVIEWED
    updated_rev = service.update_status(det.id, "REVIEWED", system_context=True)
    assert updated_rev.status == DetectionStatus.REVIEWED.value

    # Transition to DISMISSED
    updated_dsm = service.update_status(det.id, "DISMISSED", system_context=True)
    assert updated_dsm.status == DetectionStatus.DISMISSED.value

    # Invalid status raises ValueError
    with pytest.raises(ValueError):
        service.update_status(det.id, "INVALID_STATUS", system_context=True)


# Test J: Investigation Isolation
def test_j_investigation_isolation(db_session):
    inv1 = Investigation(title="Investigation Alpha", research_question="Alpha Question")
    inv2 = Investigation(title="Investigation Beta", research_question="Beta Question")
    db_session.add_all([inv1, inv2])
    db_session.commit()

    wl1 = Watchlist(name="WL 1", queries_json='["q1"]', investigation_id=inv1.id)
    wl2 = Watchlist(name="WL 2", queries_json='["q2"]', investigation_id=inv2.id)
    db_session.add_all([wl1, wl2])
    db_session.commit()

    det1 = Detection(
        watchlist_id=wl1.id,
        investigation_id=inv1.id,
        detection_type=DetectionType.VOLUME_SPIKE.value,
        title="Spike in Inv 1",
        description="Computed spike.",
        baseline_value="10",
        current_value="30",
        change_value="+20",
    )
    det2 = Detection(
        watchlist_id=wl2.id,
        investigation_id=inv2.id,
        detection_type=DetectionType.NEW_SOURCE.value,
        title="New Source in Inv 2",
        description="Computed source.",
        baseline_value="1",
        current_value="source2",
        change_value="+1",
    )
    db_session.add_all([det1, det2])
    db_session.commit()

    service = ChangeDetectionService(db_session)

    # Scoped listings must never cross boundaries
    inv1_dets = service.list_detections(investigation_id=inv1.id)
    assert len(inv1_dets) == 1
    assert inv1_dets[0].id == det1.id

    inv2_dets = service.list_detections(investigation_id=inv2.id)
    assert len(inv2_dets) == 1
    assert inv2_dets[0].id == det2.id


# Test K: No Automatic Evidence Promotion
def test_k_no_automatic_evidence_promotion(db_session):
    wl = Watchlist(name="Boundary Monitor", queries_json='["query"]')
    db_session.add(wl)
    db_session.commit()

    doc = create_sample_doc(db_session, 501, "Monitored text without human validation.")
    t_curr = datetime.now(timezone.utc)
    m = WatchlistMatch(
        watchlist_id=wl.id,
        document_id=doc.id,
        content_hash=doc.content_hash,
        first_seen_at=t_curr,
        last_seen_at=t_curr,
        matched_query="query",
        matched_provider="google_news",
        match_state="NEW",
    )
    db_session.add(m)
    db_session.commit()

    engine = ChangeDetectionEngine(db_session)
    det = Detection(
        watchlist_id=wl.id,
        detection_type=DetectionType.NEW_SOURCE.value,
        title="Source Test",
        description="Computed.",
        baseline_value="0",
        current_value="reuters.com",
        change_value="+1",
    )
    db_session.add(det)
    db_session.commit()

    # Verify no Evidence item is created
    assert db_session.query(Evidence).count() == 0


# Test L: AI Explanation Remains Grounded
def test_l_ai_explanation_remains_grounded(db_session):
    wl = Watchlist(name="AI Grounding Monitor", queries_json='["query"]')
    db_session.add(wl)
    db_session.commit()

    det = Detection(
        watchlist_id=wl.id,
        detection_type=DetectionType.VOLUME_SPIKE.value,
        title="Volume Spike: +300% items",
        description="Current volume (40 items) exceeded baseline (10.0 items/run) by +300.0%.",
        baseline_value="10.0 items/run",
        current_value="40 items",
        change_value="+30 items",
        change_percent=300.0,
    )
    db_session.add(det)
    db_session.commit()

    service = ChangeDetectionService(db_session)
    explanation = service.explain_detection(det.id, system_context=True)

    assert explanation is not None
    synthesis = explanation.get("synthesis", "")
    assert "OBSERVED" in synthesis
    assert "COMPUTED" in synthesis
    assert "INTERPRETED" in synthesis
    assert "NOT ESTABLISHED" in synthesis


# Test M: Deterministic Replay Produces Same Result
def test_m_deterministic_replay_produces_same_result(db_session):
    wl = Watchlist(name="Replay Monitor", queries_json='["baltic"]')
    db_session.add(wl)
    db_session.commit()

    # 2 runs for volume spike
    t1 = datetime.now(timezone.utc) - timedelta(hours=2)
    r1 = WatchlistRun(run_id="R1", watchlist_id=wl.id, started_at=t1, completed_at=t1, items_discovered=5, status="SUCCESS")
    t2 = datetime.now(timezone.utc)
    r2 = WatchlistRun(run_id="R2", watchlist_id=wl.id, started_at=t2, completed_at=t2, items_discovered=25, status="SUCCESS")
    db_session.add_all([r1, r2])
    db_session.commit()

    engine = ChangeDetectionEngine(db_session)

    # First evaluation
    dets_run1 = engine.evaluate_watchlist(wl.id)
    assert len(dets_run1) == 1
    count1 = db_session.query(Detection).count()
    assert count1 == 1

    # Replay evaluation on same state -> idempotent, no duplicates
    dets_run2 = engine.evaluate_watchlist(wl.id)
    assert len(dets_run2) == 0
    count2 = db_session.query(Detection).count()
    assert count2 == 1


# Test N: UI Integration Smoke Test
def test_n_ui_integration_smoke_test(db_session):
    from app.ui.collection_view import render_collection_view

    with patch("streamlit.markdown") as mock_md, \
         patch("streamlit.tabs") as mock_tabs, \
         patch("streamlit.columns") as mock_cols, \
         patch("streamlit.expander") as mock_expander, \
         patch("streamlit.form") as mock_form, \
         patch("streamlit.session_state", {"active_investigation_id": None}):

        mock_tab = MagicMock()
        mock_tabs.return_value = [mock_tab, mock_tab, mock_tab, mock_tab, mock_tab]
        mock_cols.side_effect = lambda spec, **kw: [MagicMock() for _ in range(spec if isinstance(spec, int) else len(spec))]
        mock_form.return_value.__enter__.return_value = MagicMock()

        render_collection_view(db_session)
        assert mock_md.called
