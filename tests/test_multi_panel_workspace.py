"""
Unit & Integration Tests for Phase 2B: Multi-Panel Investigation Workspace.
Covers:
1. Workspace Initialization and Default Session State
2. Active Investigation State & Selection Persistence
3. Clearing Stale Selections on Investigation Switch (State Isolation)
4. Evidence -> Inspector Provenance Linkage
5. Network Node -> Authored Documents -> Evidence Linkage
6. Geospatial Feature -> Locus -> Evidence Linkage
7. Propagation Event -> Platform Transition -> Document Linkage
8. AI Investigation Context Scoping (Zero Leakage Across Cases)
9. Finding Promotion Workflow (Draft -> Finding -> Human Validation Boundary)
10. Cross-Investigation Isolation (Strict Separation)
"""

import pytest
from datetime import datetime, timezone, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Source,
    Document,
    Evidence,
    Investigation,
    AnalyticFinding,
)
from app.investigations.workspace_state import (
    init_workspace_state,
    clear_workspace_selections,
    switch_active_investigation,
    set_selected_evidence,
    set_selected_network_node,
    set_selected_geo_feature,
    set_selected_propagation_event,
    set_active_analysis_canvas,
)
from app.investigations.workflow import (
    attach_evidence_to_investigation,
    save_synthesis_as_finding,
    approve_and_validate_finding,
)
from app.evidence.provenance import get_evidence_provenance
from app.osint.geolocation import extract_geospatial_features
from app.network.propagation import analyze_cross_platform_propagation
from app.ai.analyst_agent import AnalystAgent
from app.ai.mock import MockProvider


@pytest.fixture
def workspace_db():
    """In-memory SQLite database populated with two distinct investigations."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    src = Source(name="OSINT Maritime Monitor", platform="rss_maritime", source_type="osint_feed")
    session.add(src)
    session.flush()

    # Case 1: Operation Sentinel (Baltic focus)
    inv1 = Investigation(
        title="Operation Sentinel: Baltic Fleet Monitoring",
        research_question="Monitor logistics flow in the Baltic Sea corridor.",
        status="OPEN",
    )
    # Case 2: Operation Isthmus (Panama focus)
    inv2 = Investigation(
        title="Operation Isthmus: Panama Canal Transit Squeeze",
        research_question="Evaluate draft restrictions and transit delays at the Panama Canal.",
        status="OPEN",
    )
    session.add_all([inv1, inv2])
    session.flush()

    # Case 1 Documents & Evidence
    d1 = Document(
        source_id=src.id,
        author="baltic_watcher",
        platform="synth_x",
        text="Vessel movements detected near Rotterdam and Baltic Sea corridor.",
        publication_timestamp=datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc),
        content_hash="hash_case1_01",
    )
    session.add(d1)
    session.flush()
    ev1 = Evidence(
        evidence_id="EVID-000001",
        investigation_id=inv1.id,
        document_id=d1.id,
        excerpt="Vessel movements detected near Rotterdam and Baltic Sea corridor.",
        evidence_type="text_excerpt",
    )
    session.add(ev1)

    # Case 2 Documents & Evidence
    d2 = Document(
        source_id=src.id,
        author="canal_observer",
        platform="synth_x",
        text="Panama Canal draft restricted to 44 feet; waiting times at Balboa reach 14 days.",
        publication_timestamp=datetime(2026, 4, 2, 8, 0, tzinfo=timezone.utc),
        content_hash="hash_case2_01",
    )
    d3 = Document(
        source_id=src.id,
        author="canal_observer",
        platform="synth_telegram",
        text="Carrier surcharges announced following Panama Canal transit auction spike.",
        publication_timestamp=datetime(2026, 4, 2, 16, 0, tzinfo=timezone.utc),
        content_hash="hash_case2_02",
    )
    session.add_all([d2, d3])
    session.flush()

    ev2 = Evidence(
        evidence_id="EVID-000002",
        investigation_id=inv2.id,
        document_id=d2.id,
        excerpt="Panama Canal draft restricted to 44 feet; waiting times at Balboa reach 14 days.",
        evidence_type="text_excerpt",
    )
    ev3 = Evidence(
        evidence_id="EVID-000003",
        investigation_id=inv2.id,
        document_id=d3.id,
        excerpt="Carrier surcharges announced following Panama Canal transit auction spike.",
        evidence_type="text_excerpt",
    )
    session.add_all([ev2, ev3])
    session.flush()

    yield session
    session.close()


# ==============================================================================
# 1. WORKSPACE STATE & INITIALIZATION TESTS
# ==============================================================================

def test_workspace_initialization_and_defaults():
    """Verify that init_workspace_state initializes all expected session keys."""
    state = {}
    init_workspace_state(state)

    assert "active_investigation_id" in state
    assert state["active_investigation_id"] is None
    assert "selected_evidence_id" in state
    assert state["selected_evidence_id"] is None
    assert "selected_network_node" in state
    assert state["selected_network_node"] is None
    assert "selected_geo_feature" in state
    assert state["selected_geo_feature"] is None
    assert "selected_propagation_event" in state
    assert state["selected_propagation_event"] is None
    assert state["active_analysis_canvas"] == "🕸️ NETWORK"


def test_active_investigation_state_and_selection_persistence():
    """Verify that selection functions correctly set state and inspector modes."""
    state = {}
    set_selected_evidence(state, "EVID-000002")
    assert state["selected_evidence_id"] == "EVID-000002"
    assert state["inspector_active_mode"] == "EVIDENCE"

    set_selected_network_node(state, "canal_observer")
    assert state["selected_network_node"] == "canal_observer"
    assert state["inspector_active_mode"] == "NETWORK_NODE"

    geo_feat = {"name": "Panama Canal", "lat": 9.08, "lon": -79.68}
    set_selected_geo_feature(state, geo_feat)
    assert state["selected_geo_feature"] == geo_feat
    assert state["inspector_active_mode"] == "GEO_FEATURE"

    prop_event = {"source_name": "synth_x", "target_name": "synth_telegram", "lag_hours": 8.0}
    set_selected_propagation_event(state, prop_event)
    assert state["selected_propagation_event"] == prop_event
    assert state["inspector_active_mode"] == "PROPAGATION_EVENT"

    set_active_analysis_canvas(state, "🗺️ GEOSPATIAL")
    assert state["active_analysis_canvas"] == "🗺️ GEOSPATIAL"


def test_clearing_stale_selections_on_investigation_switch():
    """Verify that switching active investigations clears all object selections to prevent leaks."""
    state = {}
    init_workspace_state(state)
    state["active_investigation_id"] = 1
    state["last_workspace_investigation_id"] = 1

    # Set selections inside Investigation 1
    state["selected_evidence_id"] = "EVID-000001"
    state["selected_network_node"] = "baltic_watcher"
    state["selected_geo_feature"] = {"name": "Rotterdam"}
    state["selected_propagation_event"] = {"source": "x"}

    # Switch to Investigation 2
    changed = switch_active_investigation(state, 2)
    assert changed is True
    assert state["active_investigation_id"] == 2
    assert state["last_workspace_investigation_id"] == 2

    # All stale selections must be reset to None
    assert state["selected_evidence_id"] is None
    assert state["selected_network_node"] is None
    assert state["selected_geo_feature"] is None
    assert state["selected_propagation_event"] is None

    # Redundant switch to the same investigation should not wipe active selections
    state["selected_evidence_id"] = "EVID-000002"
    changed_again = switch_active_investigation(state, 2)
    assert changed_again is False
    assert state["selected_evidence_id"] == "EVID-000002"


# ==============================================================================
# 2. EVIDENCE TRACEABILITY & INSPECTOR LINKAGE TESTS
# ==============================================================================

def test_evidence_to_inspector_linkage(workspace_db):
    """Verify that selecting an evidence ID resolves all forensic provenance fields."""
    prov = get_evidence_provenance(workspace_db, "EVID-000002")
    assert prov is not None
    assert prov["evidence_id"] == "EVID-000002"
    assert prov["author"] == "canal_observer"
    assert "Panama Canal draft restricted" in prov["excerpt"]
    assert prov["platform"] == "synth_x"
    assert prov["content_hash_sha256"] == "hash_case2_01"
    assert prov["investigation_id"] == 2


def test_network_node_to_inspector_linkage(workspace_db):
    """Verify that a selected network node maps to authored documents and minted EVID tokens."""
    node_id = "canal_observer"
    docs = workspace_db.query(Document).filter_by(author=node_id).all()
    assert len(docs) == 2

    ev_tokens = {ev.evidence_id for d in docs for ev in d.evidence_records}
    assert "EVID-000002" in ev_tokens
    assert "EVID-000003" in ev_tokens
    assert "EVID-000001" not in ev_tokens  # Isolated from Case 1


def test_geospatial_to_inspector_linkage(workspace_db):
    """Verify that a geographic locus extracts from evidence and preserves EVID linkage."""
    inv2 = workspace_db.query(Investigation).filter_by(id=2).first()
    records = [
        {
            "document_id": ev.document_id,
            "evidence_id": ev.evidence_id,
            "text": ev.excerpt,
            "author": ev.document.author,
            "platform": ev.document.platform,
        }
        for ev in inv2.evidence_items
    ]

    features = extract_geospatial_features(records)
    assert len(features) >= 1

    panama_f = next((f for f in features if "Panama" in f["name"]), None)
    assert panama_f is not None
    assert panama_f["evidence_id"] == "EVID-000002"
    assert panama_f["lat"] == pytest.approx(9.08, 0.01)
    assert panama_f["lon"] == pytest.approx(-79.68, 0.01)


def test_propagation_to_inspector_linkage(workspace_db):
    """Verify that cross-platform transitions calculate lags and trace back to case documents."""
    inv2 = workspace_db.query(Investigation).filter_by(id=2).first()
    doc_dicts = [
        {"id": d.id, "platform": d.platform, "published_at": d.publication_timestamp, "text": d.text}
        for ev in inv2.evidence_items
        for d in [ev.document]
        if d
    ]

    prop = analyze_cross_platform_propagation(doc_dicts)
    assert prop["first_observed_platform"] == "synth_x"
    assert "synth_telegram" in prop["platform_time_lags"]
    assert prop["platform_time_lags"]["synth_telegram"] == pytest.approx(8.0, 0.5)

    links = prop["sankey_data"]["links"]
    assert len(links) >= 1
    assert links[0]["source_name"] == "synth_x"
    assert links[0]["target_name"] == "synth_telegram"
    assert links[0]["lag_hours"] == pytest.approx(8.0, 0.5)


# ==============================================================================
# 3. AI SCOPING & FINDING PROMOTION TESTS
# ==============================================================================

def test_ai_investigation_scoping(workspace_db):
    """Verify that AI synthesis strictly respects the active investigation scope."""
    agent = AnalystAgent(session=workspace_db, provider=MockProvider())

    # Query scoped to Case 2
    res_case2 = agent.answer_question(
        user_question="What transit restrictions are observed?",
        investigation_id=2,
    )
    retrieved_ev_ids = [e["evidence_id"] for e in res_case2["retrieved_evidence"]]
    assert "EVID-000002" in retrieved_ev_ids or "EVID-000003" in retrieved_ev_ids
    # Crucial boundary: Case 1 evidence must NOT be in Case 2 retrieval context
    assert "EVID-000001" not in retrieved_ev_ids


def test_finding_promotion_workflow(workspace_db):
    """Verify promoting AI synthesis to AnalyticFinding with human validation boundary."""
    synthesis = "Panama Canal draft limits have produced a 14-day queue at Balboa [EVID-000002]."
    finding_obj, saved, msg = save_synthesis_as_finding(
        session=workspace_db,
        investigation_id=2,
        synthesis=synthesis,
        default_confidence="High",
        methodology="Multi-panel AI synthesis", system_context=True,
    )

    assert saved is True
    assert finding_obj is not None
    assert finding_obj.investigation_id == 2
    # Boundary: Analyst validated must be strictly False upon promotion
    assert finding_obj.analyst_validated is False
    assert "EVID-000002" in finding_obj.get_evidence_ids()

    # Analyst validates finding manually (test harness uses system_context)
    val_obj, approved, val_msg = approve_and_validate_finding(workspace_db, 2, finding_obj.id, system_context=True)
    assert approved is True
    assert val_obj.analyst_validated is True


def test_cross_investigation_isolation(workspace_db):
    """Verify complete isolation between Case 1 and Case 2 evidence and findings."""
    inv1 = workspace_db.query(Investigation).filter_by(id=1).first()
    inv2 = workspace_db.query(Investigation).filter_by(id=2).first()

    ev1_ids = {e.evidence_id for e in inv1.evidence_items}
    ev2_ids = {e.evidence_id for e in inv2.evidence_items}

    # Intersections must be completely disjoint
    assert len(ev1_ids.intersection(ev2_ids)) == 0
    assert "EVID-000001" in ev1_ids
    assert "EVID-000002" in ev2_ids
    assert "EVID-000003" in ev2_ids
