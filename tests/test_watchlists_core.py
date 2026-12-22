"""
Tests for Phase 4B: Watchlists & Continuous Monitoring.
Tests A through S: Creation, scoping, exact queries, provider selection,
NEW / PREVIOUSLY_SEEN / UPDATED classification, scheduling, error isolation,
secret scrubbing, evidence boundaries, and UI smoke testing.
"""

import json
from unittest.mock import patch, MagicMock
from datetime import datetime, timezone, timedelta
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
    CollectionJob,
    CollectionRun,
    Watchlist,
    WatchlistRun,
    WatchlistMatch,
    utcnow,
)
from app.collection.models import CollectionItem, ProviderStatus
from app.collection.base import CollectionProvider
from app.collection.registry import CollectionProviderRegistry
from app.collection.scheduler import CollectionScheduler
from app.watchlists.models import WatchlistStatus, MatchState
from app.watchlists.service import WatchlistService
from app.watchlists.scheduler import WatchlistScheduler
from app.evidence.provenance import create_evidence_item
from app.collection.orchestrator import SystemContext

# Watchlist execution fails closed without a user or explicit SystemContext.
TEST_CTX = SystemContext("pytest_watchlists_core")


# Dummy Mock Provider for Deterministic Testing
class MockControlledProvider(CollectionProvider):
    def __init__(self, key="mock_controlled", items=None, fail=False, fail_message="Mock provider failure"):
        super().__init__(
            provider_key=key,
            provider_name="Mock Controlled Provider",
            source_type="news",
            unauthenticated_capable=True,
        )
        self.mock_items = items or []
        self.fail = fail
        self.fail_message = fail_message

    def discover(self, query: str, parameters=None):
        if self.fail:
            raise RuntimeError(self.fail_message)
        return self.mock_items

    def normalize(self, raw_record, query=None):
        if isinstance(raw_record, CollectionItem):
            return raw_record
        return CollectionItem(
            source="Mock Source",
            source_type="news",
            platform="Mock",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            item_url="https://example.com/mock",
            title=str(raw_record),
            content=str(raw_record),
            query=query,
        )

    def capabilities(self):
        return {
            "unauthenticated_capable": True,
            "supports_keyword_search": True,
            "filters": [],
        }


@pytest.fixture
def db_session():
    """In-memory SQLite database session isolated per test."""
    test_engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=test_engine)
    Session = sessionmaker(bind=test_engine)
    session = Session()
    yield session
    session.close()


# Test A: Watchlist Creation
def test_a_watchlist_creation(db_session):
    service = WatchlistService(db_session)
    wl = service.create_watchlist(
        name="Baltic Critical Infrastructure",
        queries=['"undersea cable"', "Nord Stream"],
        description="Tracking Baltic maritime incidents",
        providers=["google_news", "gdelt"],
        domains=["reuters.com", "bbc.com"],
        schedule="hourly",
        enabled=False, system_context=SystemContext("test-setup"),  # default conservative
    )

    assert wl.id is not None
    assert wl.name == "Baltic Critical Infrastructure"
    assert wl.description == "Tracking Baltic maritime incidents"
    assert wl.enabled is False
    assert wl.status == WatchlistStatus.NEVER_RUN.value
    assert wl.get_queries() == ['"undersea cable"', "Nord Stream"]
    assert wl.get_providers() == ["google_news", "gdelt"]
    assert wl.get_domains() == ["reuters.com", "bbc.com"]
    assert wl.schedule == "hourly"
    assert wl.next_run_at is None  # Since disabled by default


# Test B: Investigation Scoping
def test_b_investigation_scoping(db_session):
    inv1 = Investigation(title="Investigation 1", research_question="Scope test question 1")
    inv2 = Investigation(title="Investigation 2", research_question="Scope test question 2")
    db_session.add_all([inv1, inv2])
    db_session.commit()

    service = WatchlistService(db_session)
    wl1 = service.create_watchlist(
        name="Scope Inv 1",
        queries=["query1"],
        investigation_id=inv1.id, system_context=SystemContext("test-setup"),
    )
    wl2 = service.create_watchlist(
        name="Scope Inv 2",
        queries=["query2"],
        investigation_id=inv2.id, system_context=SystemContext("test-setup"),
    )
    wl_global = service.create_watchlist(
        name="Scope Global",
        queries=["query3"],
        investigation_id=None, system_context=SystemContext("test-setup"),
    )

    # Scoped listings
    inv1_watchlists = service.list_watchlists(investigation_id=inv1.id)
    assert len(inv1_watchlists) == 1
    assert inv1_watchlists[0].id == wl1.id

    inv2_watchlists = service.list_watchlists(investigation_id=inv2.id)
    assert len(inv2_watchlists) == 1
    assert inv2_watchlists[0].id == wl2.id

    all_watchlists = service.list_watchlists()
    assert len(all_watchlists) == 3


# Test C: Exact Query Preservation
def test_c_exact_query_preservation(db_session):
    service = WatchlistService(db_session)
    complex_query = 'Baltic Sea ("undersea cable" OR "pipeline") site:reuters.com -tag:opinion'
    wl = service.create_watchlist(
        name="Exact Preserved Query",
        queries=[complex_query], system_context=SystemContext("test-setup"),
    )

    loaded = service.get_watchlist(wl.id)
    queries = loaded.get_queries()
    assert len(queries) == 1
    assert queries[0] == complex_query


# Test D: Provider Selection
def test_d_provider_selection(db_session):
    item1 = CollectionItem(
        source="Source 1",
        source_type="news",
        platform="Prov1",
        collection_provider="prov1",
        collected_at=datetime.now(timezone.utc),
        item_url="https://source1.com/item1",
        title="Title 1",
        content="Content 1",
        query="test query",
    )
    prov1 = MockControlledProvider("prov1", [item1])
    prov2 = MockControlledProvider("prov2", [])

    registry = CollectionProviderRegistry()
    registry.register(prov1)
    registry.register(prov2)

    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(
        name="Select Prov1 Only",
        queries=["test query"],
        providers=["prov1"], system_context=SystemContext("test-setup"),
    )

    run = service.run_watchlist(wl.id, system_context=TEST_CTX)
    assert "prov1" in run.get_providers_attempted()
    assert "prov2" not in run.get_providers_attempted()
    assert run.items_discovered == 1


# Test E: Disabled Watchlist Does Not Execute Automatically
def test_e_disabled_watchlist_does_not_execute(db_session):
    service = WatchlistService(db_session)
    wl = service.create_watchlist(
        name="Disabled Monitor",
        queries=["test query"],
        schedule="hourly",
        enabled=False, system_context=SystemContext("test-setup"),
    )

    scheduler = CollectionScheduler(db_session)
    due = scheduler.get_due_watchlists()
    assert len(due) == 0

    runs = scheduler.process_due_jobs()
    assert len(runs) == 0


# Test F: Manual Execution
def test_f_manual_execution(db_session):
    item = CollectionItem(
        source="Manual Wire",
        source_type="news",
        platform="Mock Provider",
        collection_provider="mock_p",
        collected_at=datetime.now(timezone.utc),
        item_url="https://manualwire.com/item1",
        title="Incident Reported",
        content="Cable severed near Bornholm.",
        query="cable severed",
    )
    prov = MockControlledProvider("mock_p", [item])
    registry = CollectionProviderRegistry()
    registry.register(prov)

    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(
        name="Manual Exec Watchlist",
        queries=["cable severed"],
        providers=["mock_p"],
        enabled=False, system_context=SystemContext("test-setup"),
    )

    assert wl.last_run_at is None
    run = service.run_watchlist(wl.id, system_context=TEST_CTX)

    assert run.status == WatchlistStatus.SUCCESS.value
    assert run.items_discovered == 1
    assert run.items_new == 1

    db_session.refresh(wl)
    assert wl.last_run_at is not None
    assert wl.status == WatchlistStatus.SUCCESS.value


# Test G: Scheduled Execution Through process_due_jobs()
def test_g_scheduled_execution_through_process_due_jobs(db_session):
    item = CollectionItem(
        source="Scheduled Wire",
        source_type="news",
        platform="Mock Provider",
        collection_provider="mock_p",
        collected_at=datetime.now(timezone.utc),
        item_url="https://scheduledwire.com/item1",
        title="Subsea Alert",
        content="Subsea alert triggered.",
        query="subsea alert",
    )
    prov = MockControlledProvider("mock_p", [item])
    registry = CollectionProviderRegistry()
    registry.register(prov)

    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(
        name="Scheduled Watchlist",
        queries=["subsea alert"],
        providers=["mock_p"],
        schedule="hourly",
        enabled=True, system_context=SystemContext("test-setup"),
    )

    # Artificially set next_run_at in the past
    past_time = datetime.now(timezone.utc) - timedelta(minutes=10)
    wl.next_run_at = past_time
    db_session.commit()

    scheduler = CollectionScheduler(db_session)
    with patch("app.watchlists.service.get_collection_registry", return_value=registry):
        runs = scheduler.process_due_jobs(include_watchlists=True)

    assert len(runs) >= 1
    db_session.refresh(wl)
    assert wl.last_run_at is not None
    next_run = wl.next_run_at.replace(tzinfo=timezone.utc) if wl.next_run_at.tzinfo is None else wl.next_run_at
    assert next_run > datetime.now(timezone.utc) - timedelta(minutes=1)


# Test H & I: NEW Item Detection and PREVIOUSLY_SEEN Classification
def test_h_i_new_and_previously_seen_detection(db_session):
    item = CollectionItem(
        source="Maritime Monitor",
        source_type="news",
        platform="Mock Provider",
        collection_provider="mock_p",
        collected_at=datetime.now(timezone.utc),
        item_url="https://monitor.org/item100",
        title="Offshore Patrol Sighted",
        content="Offshore patrol vessel observed hovering near pipeline.",
        query="offshore patrol",
    )
    prov = MockControlledProvider("mock_p", [item])
    registry = CollectionProviderRegistry()
    registry.register(prov)

    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(
        name="Patrol Watchlist",
        queries=["offshore patrol"],
        providers=["mock_p"], system_context=SystemContext("test-setup"),
    )

    # First Run -> NEW
    run1 = service.run_watchlist(wl.id, system_context=TEST_CTX)
    assert run1.items_discovered == 1
    assert run1.items_new == 1
    assert run1.items_seen == 0

    matches1 = service.get_watchlist_matches(wl.id)
    assert len(matches1) == 1
    assert matches1[0].match_state == MatchState.NEW.value
    assert matches1[0].seen_count == 1

    # Second Run -> PREVIOUSLY_SEEN
    run2 = service.run_watchlist(wl.id, system_context=TEST_CTX)
    assert run2.items_discovered == 1
    assert run2.items_new == 0
    assert run2.items_seen == 1

    matches2 = service.get_watchlist_matches(wl.id)
    assert len(matches2) == 1
    assert matches2[0].match_state == MatchState.PREVIOUSLY_SEEN.value
    assert matches2[0].seen_count == 2
    assert matches2[0].last_seen_at >= matches1[0].first_seen_at


# Test J: Deterministic Replay
def test_j_deterministic_replay(db_session):
    items = [
        CollectionItem(
            source="Feed A",
            source_type="news",
            platform="Mock Provider",
            collection_provider="mock_p",
            collected_at=datetime.now(timezone.utc),
            item_url=f"https://feeda.com/item/{i}",
            title=f"Report {i}",
            content=f"Report content {i}",
            query="report",
        )
        for i in range(3)
    ]
    prov = MockControlledProvider("mock_p", items)
    registry = CollectionProviderRegistry()
    registry.register(prov)

    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(
        name="Replay Watchlist",
        queries=["report"],
        providers=["mock_p"], system_context=SystemContext("test-setup"),
    )

    # First execution
    r1 = service.run_watchlist(wl.id, system_context=TEST_CTX)
    assert r1.items_discovered == 3
    assert r1.items_new == 3

    # Total documents in DB
    docs_count1 = db_session.query(Document).count()
    assert docs_count1 == 3

    # Replay 1
    r2 = service.run_watchlist(wl.id, system_context=TEST_CTX)
    assert r2.items_discovered == 3
    assert r2.items_new == 0
    assert r2.items_seen == 3
    assert db_session.query(Document).count() == 3

    # Replay 2
    r3 = service.run_watchlist(wl.id, system_context=TEST_CTX)
    assert r3.items_discovered == 3
    assert r3.items_new == 0
    assert r3.items_seen == 3
    assert db_session.query(Document).count() == 3


# Test K: Syndicated Content & Updated Appearance State
def test_k_syndicated_content_no_false_corroboration(db_session):
    identical_text = "Standard wire report: Gas leak detected in international waters."
    item_wire = CollectionItem(
        source="Global Wire",
        source_type="news",
        platform="Mock Provider",
        collection_provider="mock_p",
        collected_at=datetime.now(timezone.utc),
        item_url="https://globalwire.com/news/1",
        title="Gas Leak Reported",
        content=identical_text,
        query="gas leak",
    )
    item_republish = CollectionItem(
        source="Regional News Hub",
        source_type="news",
        platform="Mock Provider",
        collection_provider="mock_p",
        collected_at=datetime.now(timezone.utc),
        item_url="https://regionalhub.com/syndicated/gas-leak",
        title="Gas Leak Reported",
        content=identical_text,
        query="gas leak",
    )

    prov = MockControlledProvider("mock_p", [item_wire])
    registry = CollectionProviderRegistry()
    registry.register(prov)

    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(
        name="Syndication Test Watchlist",
        queries=["gas leak"],
        providers=["mock_p"], system_context=SystemContext("test-setup"),
    )

    # Ingest first item
    r1 = service.run_watchlist(wl.id, system_context=TEST_CTX)
    assert r1.items_new == 1
    assert db_session.query(Document).count() == 1
    assert db_session.query(DocumentAppearance).count() == 1

    # Now provider returns syndicated reprint from another source
    prov.mock_items = [item_republish]
    r2 = service.run_watchlist(wl.id, system_context=TEST_CTX)
    assert r2.items_updated == 1  # Identified as UPDATED appearance!

    # Exactly 1 canonical document remains
    assert db_session.query(Document).count() == 1
    # But 2 appearances
    assert db_session.query(DocumentAppearance).count() == 2

    # Verify matches track appearance update
    match = service.get_watchlist_matches(wl.id)[0]
    assert match.match_state == MatchState.UPDATED.value


# Test L: Provider Failure Isolation
def test_l_provider_failure_isolation(db_session):
    good_item = CollectionItem(
        source="Working Source",
        source_type="news",
        platform="Working Prov",
        collection_provider="working_p",
        collected_at=datetime.now(timezone.utc),
        item_url="https://working.com/1",
        title="Working Item",
        content="Good content",
        query="test query",
    )
    good_prov = MockControlledProvider("working_p", [good_item])
    failing_prov = MockControlledProvider("failing_p", fail=True, fail_message="HTTP 500 Connection Timeout")

    registry = CollectionProviderRegistry()
    registry.register(good_prov)
    registry.register(failing_prov)

    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(
        name="Fault Tolerant Watchlist",
        queries=["test query"],
        providers=["working_p", "failing_p"], system_context=SystemContext("test-setup"),
    )

    run = service.run_watchlist(wl.id, system_context=TEST_CTX)
    # The run finishes with PARTIAL status
    assert run.status == WatchlistStatus.PARTIAL.value
    assert run.items_discovered == 1
    assert run.items_failed == 1
    assert len(run.get_errors()) == 1
    assert "HTTP 500" in run.get_errors()[0]["error"]


# Test M: Secret Scrubbing in Run Errors
def test_m_secret_scrubbing_in_errors(db_session):
    leaked_secret = "OPENROUTER_API_KEY=sk-or-v1-abcdef01234567890abcdef"
    failing_prov = MockControlledProvider(
        "secret_leaker",
        fail=True,
        fail_message=f"Authentication error with {leaked_secret}",
    )
    registry = CollectionProviderRegistry()
    registry.register(failing_prov)

    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(
        name="Secret Scrubbing Watchlist",
        queries=["query"],
        providers=["secret_leaker"], system_context=SystemContext("test-setup"),
    )

    run = service.run_watchlist(wl.id, system_context=TEST_CTX)
    errors = run.get_errors()
    assert len(errors) == 1
    # Secret must be scrubbed
    assert "sk-or-v1-" not in errors[0]["error"]
    assert "[REDACTED]" in errors[0]["error"]


# Test N: Evidence Promotion Boundary (Analyst Validation Never Automatic)
def test_n_evidence_promotion_boundary(db_session):
    item = CollectionItem(
        source="Raw Discovery",
        source_type="news",
        platform="Mock Provider",
        collection_provider="mock_p",
        collected_at=datetime.now(timezone.utc),
        item_url="https://discovery.org/item1",
        title="Unconfirmed Subsea Contact",
        content="Vessel ping recorded at 03:00 UTC.",
        query="subsea contact",
    )
    prov = MockControlledProvider("mock_p", [item])
    registry = CollectionProviderRegistry()
    registry.register(prov)

    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(
        name="Boundary Test Watchlist",
        queries=["subsea contact"],
        providers=["mock_p"], system_context=SystemContext("test-setup"),
    )

    run = service.run_watchlist(wl.id, system_context=TEST_CTX)
    doc = db_session.query(Document).first()
    assert doc is not None

    # NO Evidence record should exist automatically!
    ev_count = db_session.query(Evidence).count()
    assert ev_count == 0

    # Explicit promotion by analyst:
    ev_item = create_evidence_item(
        session=db_session,
        document_id=doc.id,
        excerpt=doc.text,
        analyst_notes="Validated by human analyst Alex",
    )
    db_session.commit()

    assert ev_item.evidence_id.startswith("EVID-")
    assert ev_item.analyst_notes == "Validated by human analyst Alex"
    assert db_session.query(Evidence).count() == 1


# Test O: Cross-Investigation Isolation
def test_o_cross_investigation_isolation(db_session):
    inv_a = Investigation(title="Investigation Alpha", research_question="Research Alpha question")
    inv_b = Investigation(title="Investigation Beta", research_question="Research Beta question")
    db_session.add_all([inv_a, inv_b])
    db_session.commit()

    service = WatchlistService(db_session)
    wl_a = service.create_watchlist(name="Watchlist Alpha", queries=["alpha"], investigation_id=inv_a.id, system_context=SystemContext("test-setup"))
    wl_b = service.create_watchlist(name="Watchlist Beta", queries=["beta"], investigation_id=inv_b.id, system_context=SystemContext("test-setup"))

    # Verify query isolation
    assert wl_a.investigation_id == inv_a.id
    assert wl_b.investigation_id == inv_b.id

    watchlists_a = service.list_watchlists(investigation_id=inv_a.id)
    assert len(watchlists_a) == 1
    assert watchlists_a[0].id == wl_a.id

    watchlists_b = service.list_watchlists(investigation_id=inv_b.id)
    assert len(watchlists_b) == 1
    assert watchlists_b[0].id == wl_b.id


# Test P: Run History Auditable
def test_p_run_history_auditable(db_session):
    # Hermetic: previously used the default registry (live google_news/gdelt providers).
    registry = CollectionProviderRegistry()
    registry.register(MockControlledProvider("mock_p", []))
    service = WatchlistService(db_session, registry=registry)
    wl = service.create_watchlist(name="Audit Watchlist", queries=["query"], providers=["mock_p"], system_context=SystemContext("test-setup"))

    run1 = service.run_watchlist(wl.id, system_context=TEST_CTX)
    run2 = service.run_watchlist(wl.id, system_context=TEST_CTX)

    runs = db_session.query(WatchlistRun).filter_by(watchlist_id=wl.id).order_by(WatchlistRun.id.asc()).all()
    assert len(runs) == 2
    assert runs[0].run_id.startswith("WLRUN-")
    assert runs[1].run_id.startswith("WLRUN-")
    assert runs[0].duration_seconds >= 0.0
    assert runs[1].duration_seconds >= 0.0


# Test Q: Status Transitions
def test_q_status_transitions(db_session):
    service = WatchlistService(db_session)
    wl = service.create_watchlist(name="Status Transition Watchlist", queries=["query"], system_context=SystemContext("test-setup"))
    assert wl.status == WatchlistStatus.NEVER_RUN.value

    # Enable recurring schedule
    service.enable_watchlist(wl.id, schedule="hourly", system_context=SystemContext("test-setup"))
    assert wl.enabled is True
    assert wl.status == WatchlistStatus.IDLE.value
    assert wl.next_run_at is not None

    # Disable
    service.disable_watchlist(wl.id, system_context=SystemContext("test-setup"))
    assert wl.enabled is False
    assert wl.status == WatchlistStatus.DISABLED.value
    assert wl.next_run_at is None


# Test R: Scheduler Behavior (Disabled by default)
def test_r_scheduler_behavior_disabled_by_default(db_session):
    service = WatchlistService(db_session)
    wl = service.create_watchlist(name="Scheduler Test", queries=["query"], schedule="daily", system_context=SystemContext("test-setup"))
    assert wl.enabled is False
    assert wl.next_run_at is None

    scheduler = WatchlistScheduler(db_session)
    due = scheduler.get_due_watchlists()
    assert len(due) == 0

    # Enable
    service.enable_watchlist(wl.id, system_context=SystemContext("test-setup"))
    assert wl.enabled is True
    assert wl.next_run_at is not None


# Test S: UI Integration Smoke Test
def test_s_ui_integration_smoke_test(db_session):
    from app.ui.collection_view import render_collection_view

    # Mock streamlit components to verify render_collection_view executes smoothly
    with patch("streamlit.markdown") as mock_md, \
         patch("streamlit.tabs") as mock_tabs, \
         patch("streamlit.columns") as mock_cols, \
         patch("streamlit.expander") as mock_expander, \
         patch("streamlit.session_state", {"active_investigation_id": None}):

        # Setup tab context managers
        mock_tab = MagicMock()
        mock_tabs.return_value = [mock_tab, mock_tab, mock_tab, mock_tab, mock_tab]
        mock_cols.side_effect = lambda spec, **kw: [MagicMock() for _ in range(spec if isinstance(spec, int) else len(spec))]

        # Call view function
        render_collection_view(db_session)
        assert mock_md.called
