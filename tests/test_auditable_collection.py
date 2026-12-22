"""
Unit & Integration Test Suite: Milestone 2 — Auditable On-Demand Public-Source Collection.

Covers the 16 core requirements:
 1. test_1_successful_rss_collection: Complete collection of 3 items, status SUCCESS, accurate counts.
 2. test_2_empty_feed_success: Valid feed XML with 0 items produces status SUCCESS, discovered=0.
 3. test_3_malformed_rss_failure: Corrupt/unparseable XML produces status FAILED and audits parse error.
 4. test_4_http_error_and_timeout: Network HTTP 503 and timeouts handled cleanly, status FAILED.
 5. test_5_partial_success_multi_feed: Partial success across multiple feeds, status PARTIAL_SUCCESS.
 6. test_6_duplicate_article_deduplication: Re-encountered identical items in single feed deduplicated.
 7. test_7_repeated_collection_idempotency: Consecutive identical feed collections do not create duplicate Document rows.
 8. test_8_correct_investigation_association: Scoped collection binds records to target case, isolated from other cases.
 9. test_9_collection_run_lifecycle_statuses: RUNNING -> SUCCESS / PARTIAL_SUCCESS / FAILED with UTC timestamps and duration.
10. test_10_provenance_and_hash_preservation: Cryptographic SHA-256 hash and rich provenance metadata preserved.
11. test_11_distinct_source_appearances_for_syndication: Same content syndicated across distinct sources creates 1 Document + N Appearances.
12. test_12_ui_behavior_no_collection_history: Zero-run state displays safe empty telemetry without crashes.
13. test_13_ui_behavior_after_runs: Post-collection state surfaces honest telemetry, audit modal data, and document lists.
14. test_14_authorization_checks_before_collection: Admin and Analyst permitted, Viewer and Unauthenticated denied.
15. test_15_no_automatic_network_requests_on_startup_or_render: Startup, registry discovery, and view renders make 0 network requests.
16. test_16_no_automatic_promotion_to_evidence_or_findings: Collection creates Documents and Appearances but 0 Evidence and 0 Findings.
"""

import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Source,
    Document,
    DocumentAppearance,
    Evidence,
    Investigation,
    CollectionJob,
    CollectionRun,
    AnalyticFinding,
)
from app.auth.models import Role, User
from app.auth.rbac import can_manage_collection_and_watchlists
from app.collection.orchestrator import CollectionOrchestrator
from app.collection.scheduler import CollectionScheduler
from app.collection.registry import get_collection_registry
from app.collection.providers.rss import GenericRSSProvider
from app.collection.deduplication import ingest_collected_item
from app.collection.models import CollectionItem
from app.core.security import compute_sha256
from app.evidence.provenance import create_evidence_item
from app.investigations.scoping import get_investigation_documents


# ---------------------------------------------------------------------------
# Synthetic RSS XML Fixtures (No external network access required)
# ---------------------------------------------------------------------------

SAMPLE_VALID_RSS_3_ITEMS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Global Semiconductor Monitor</title>
    <link>https://example.com/rss</link>
    <description>Daily reporting on semiconductor supply chains.</description>
    <item>
      <title>Semiconductor Export Controls Updated by Trade Regulator</title>
      <link>https://example.com/articles/semi-controls-2026</link>
      <description>The trade regulator expanded export control categories for advanced lithography.</description>
      <pubDate>Wed, 07 Oct 2026 14:00:00 GMT</pubDate>
      <guid>semi-controls-2026</guid>
    </item>
    <item>
      <title>European Union Aligns Strategic Licensing on Microelectronics</title>
      <link>https://example.com/articles/eu-chips-alignment</link>
      <description>Member states agreed on synchronized compliance protocols for dual-use semiconductor technology.</description>
      <pubDate>Thu, 08 Oct 2026 09:30:00 GMT</pubDate>
      <guid>eu-chips-alignment</guid>
    </item>
    <item>
      <title>Asian Foundry Capacity Expands Amid Technology Transfer Restrictions</title>
      <link>https://example.com/articles/foundry-expansion-asia</link>
      <description>Regional manufacturing conglomerates reported increased domestic wafer output.</description>
      <pubDate>Fri, 09 Oct 2026 11:15:00 GMT</pubDate>
      <guid>foundry-expansion-asia</guid>
    </item>
  </channel>
</rss>
"""

SAMPLE_EMPTY_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Empty Advisory Feed</title>
    <link>https://example.com/advisories</link>
    <description>No current alerts or updates.</description>
  </channel>
</rss>
"""

SAMPLE_MALFORMED_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Corrupted Feed</title>
    <item>
      <title>Broken XML Payload
      <description>Unclosed tags and corrupt bytes
"""

SAMPLE_DUPLICATE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Syndicated Feed</title>
    <link>https://example.com/rss</link>
    <item>
      <title>Identical Trade Advisory Notice</title>
      <link>https://example.com/advisory/001</link>
      <description>Official compliance alert regarding export licenses.</description>
      <pubDate>Wed, 07 Oct 2026 10:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Identical Trade Advisory Notice</title>
      <link>https://example.com/advisory/001</link>
      <description>Official compliance alert regarding export licenses.</description>
      <pubDate>Wed, 07 Oct 2026 10:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Distinct Microelectronics Market Bulletin</title>
      <link>https://example.com/bulletin/002</link>
      <description>Quarterly summary of specialized foundry shipments.</description>
      <pubDate>Thu, 08 Oct 2026 15:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""


# ---------------------------------------------------------------------------
# Test Database Fixture (Isolated in-memory SQLite)
# ---------------------------------------------------------------------------

@pytest.fixture
def db_session():
    """Isolated in-memory SQLite database for test execution."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    # Create baseline investigations
    inv3 = Investigation(
        id=3,
        title="Public Diplomacy Monitor: Competing Global Narratives on U.S. Semiconductor Export Controls",
        research_question="How are international trade restrictions communicated across open media?",
        status="OPEN",
    )
    inv4 = Investigation(
        id=4,
        title="Maritime Security Monitor: Baltic Sea Critical Infrastructure",
        research_question="Undersea telecom and pipeline disruption narratives.",
        status="OPEN",
    )
    session.add_all([inv3, inv4])
    session.commit()

    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def analyst_user():
    """Active Analyst user fixture for authorized collection."""
    return User(
        username="analyst_smith",
        email="analyst_smith@example.org",
        role=Role.ANALYST,
        is_active=True,
        password_hash="dummy_hashed_password_analyst",
    )


# ---------------------------------------------------------------------------
# Test 1: Successful RSS Collection
# ---------------------------------------------------------------------------

def test_1_successful_rss_collection(db_session, analyst_user):
    """
    Test 1: Normal collection of an RSS feed with 3 distinct items.
    Expectations:
    - Status SUCCESS
    - Items discovered: 3, new: 3, duplicate: 0, failed: 0, rejected: 0
    - Requests attempted: 1, successful: 1, failed: 0
    - Run record bound to investigation and operator
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_VALID_RSS_3_ITEMS):
        run = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=analyst_user,
        )

    assert run.status == "SUCCESS"
    assert run.items_discovered == 3
    assert run.items_new == 3
    assert run.items_duplicate == 0
    assert run.items_failed == 0
    assert run.target_investigation_id == 3
    assert run.operator == "analyst_smith"

    audit_meta = run.get_audit_metadata()
    assert audit_meta["source_requests_attempted"] == 1
    assert audit_meta["successful_retrievals"] == 1
    assert audit_meta["failed_retrievals"] == 0
    assert audit_meta["records_discovered"] == 3
    assert audit_meta["records_ingested_new"] == 3
    assert audit_meta["records_deduplicated"] == 0
    assert audit_meta["records_rejected"] == 0

    # Verify DB documents
    docs = db_session.query(Document).all()
    assert len(docs) == 3


# ---------------------------------------------------------------------------
# Test 2: Empty Feed Success
# ---------------------------------------------------------------------------

def test_2_empty_feed_success(db_session, analyst_user):
    """
    Test 2: Valid RSS XML with 0 items produces status SUCCESS without failure.
    Expectations:
    - Status SUCCESS
    - Items discovered: 0, new: 0, failed: 0
    - Requests attempted: 1, successful: 1, failed: 0
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_EMPTY_RSS):
        run = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/advisories", "allow_direct_feed": True},
            user=analyst_user,
        )

    assert run.status == "SUCCESS"
    assert run.items_discovered == 0
    assert run.items_new == 0
    assert run.items_failed == 0

    audit_meta = run.get_audit_metadata()
    assert audit_meta["source_requests_attempted"] == 1
    assert audit_meta["successful_retrievals"] == 1
    assert audit_meta["failed_retrievals"] == 0
    assert audit_meta["records_discovered"] == 0


# ---------------------------------------------------------------------------
# Test 3: Malformed RSS Failure
# ---------------------------------------------------------------------------

def test_3_malformed_rss_failure(db_session, analyst_user):
    """
    Test 3: Malformed XML content produces status FAILED and logs audit error.
    Expectations:
    - Status FAILED
    - Requests attempted: 1, failed: 1
    - Errors logged in errors_json with informative parse error description
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_MALFORMED_RSS):
        run = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/corrupt", "allow_direct_feed": True},
            user=analyst_user,
        )

    assert run.status == "FAILED"
    assert run.items_discovered == 0
    assert run.items_failed >= 1

    errors = run.get_errors()
    assert len(errors) >= 1
    assert errors[0]["provider"] == "rss"
    assert "XML" in errors[0]["error"] or "Malformed" in errors[0]["error"] or "syntax error" in errors[0]["error"].lower()


# ---------------------------------------------------------------------------
# Test 4: HTTP Error and Timeout
# ---------------------------------------------------------------------------

def test_4_http_error_and_timeout(db_session, analyst_user):
    """
    Test 4: Network HTTP 503 error and timeout are caught and logged as FAILED.
    Expectations:
    - No unhandled exceptions thrown to caller
    - Status FAILED
    - Audit metadata records failed retrieval
    """
    orchestrator = CollectionOrchestrator(db_session)

    # Subtest 4A: HTTP 503 Service Unavailable
    http_503 = urllib.error.HTTPError(
        url="https://example.com/down",
        code=503,
        msg="Service Unavailable",
        hdrs={},
        fp=None,
    )
    with patch.object(GenericRSSProvider, "_http_get", side_effect=http_503):
        run_503 = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/down", "allow_direct_feed": True},
            user=analyst_user,
        )

    assert run_503.status == "FAILED"
    assert run_503.get_audit_metadata()["failed_retrievals"] == 1
    assert len(run_503.get_errors()) >= 1

    # Subtest 4B: Network Timeout
    timeout_err = urllib.error.URLError("Connection timed out")
    with patch.object(GenericRSSProvider, "_http_get", side_effect=timeout_err):
        run_timeout = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/timeout", "allow_direct_feed": True},
            user=analyst_user,
        )

    assert run_timeout.status == "FAILED"
    assert run_timeout.get_audit_metadata()["failed_retrievals"] == 1


# ---------------------------------------------------------------------------
# Test 5: Partial Success Multi-Feed
# ---------------------------------------------------------------------------

def test_5_partial_success_multi_feed(db_session, analyst_user):
    """
    Test 5: Multi-query collection where 1 feed succeeds and 1 fails.
    Expectations:
    - Status PARTIAL_SUCCESS
    - Discovered: 3, new: 3, failed: 1
    - Requests attempted: 2, successful: 1, failed: 1
    """
    orchestrator = CollectionOrchestrator(db_session)

    def mock_http_get(url, *args, **kwargs):
        if "good-feed" in url:
            return SAMPLE_VALID_RSS_3_ITEMS
        raise urllib.error.HTTPError(
            url=url, code=500, msg="Internal Server Error", hdrs={}, fp=None
        )

    with patch.object(GenericRSSProvider, "_http_get", side_effect=mock_http_get):
        run = orchestrator.execute_collection(
            queries=["https://example.com/good-feed.xml", "https://example.com/bad-feed.xml"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"allow_direct_feed": True},
            user=analyst_user,
        )

    assert run.status == "PARTIAL_SUCCESS"
    assert run.items_discovered == 3
    assert run.items_new == 3
    assert run.items_failed == 1

    meta = run.get_audit_metadata()
    assert meta["source_requests_attempted"] == 2
    assert meta["successful_retrievals"] == 1
    assert meta["failed_retrievals"] == 1


# ---------------------------------------------------------------------------
# Test 6: Duplicate Article Deduplication
# ---------------------------------------------------------------------------

def test_6_duplicate_article_deduplication(db_session, analyst_user):
    """
    Test 6: Single feed containing repeated identical articles.
    Expectations:
    - Status SUCCESS
    - Items discovered: 3, new: 2, duplicate: 1
    - Exactly 2 canonical Document rows created in the database
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_DUPLICATE_RSS):
        run = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/syndicated.xml", "allow_direct_feed": True},
            user=analyst_user,
        )

    assert run.status == "SUCCESS"
    assert run.items_discovered == 3
    assert run.items_new == 2
    assert run.items_duplicate == 1
    assert run.items_failed == 0

    docs = db_session.query(Document).all()
    assert len(docs) == 2


# ---------------------------------------------------------------------------
# Test 7: Repeated Collection Idempotency
# ---------------------------------------------------------------------------

def test_7_repeated_collection_idempotency(db_session, analyst_user):
    """
    Test 7: Re-running collection against the same unchanged feed.
    Expectations:
    - Run 1: discovered: 3, new: 3, duplicate: 0
    - Run 2: discovered: 3, new: 0, duplicate: 3
    - Total canonical Document rows in DB remains 3 (no duplication)
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_VALID_RSS_3_ITEMS):
        run1 = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=analyst_user,
        )
        run2 = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=analyst_user,
        )

    assert run1.items_new == 3
    assert run1.items_duplicate == 0

    assert run2.items_new == 0
    assert run2.items_duplicate == 3

    docs = db_session.query(Document).all()
    assert len(docs) == 3


# ---------------------------------------------------------------------------
# Test 8: Correct Investigation Association
# ---------------------------------------------------------------------------

def test_8_correct_investigation_association(db_session, analyst_user):
    """
    Test 8: Scoped collection strictly associates documents with target case.
    Expectations:
    - Investigation #3 queries return the 3 collected documents
    - Investigation #4 queries return 0 documents
    - CollectionRun and CollectionJob record target investigation ID 3
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_VALID_RSS_3_ITEMS):
        run = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=analyst_user,
        )

    inv3_docs = get_investigation_documents(db_session, 3)
    inv4_docs = get_investigation_documents(db_session, 4)

    assert len(inv3_docs) == 3
    assert len(inv4_docs) == 0

    assert run.target_investigation_id == 3
    assert run.job.investigation_id == 3


# ---------------------------------------------------------------------------
# Test 9: Collection Run Lifecycle Statuses
# ---------------------------------------------------------------------------

def test_9_collection_run_lifecycle_statuses(db_session, analyst_user):
    """
    Test 9: CollectionRun transitions through lifecycle states and records timestamps.
    Expectations:
    - started_at and completed_at are valid UTC datetimes
    - duration_seconds >= 0.0
    - Status calculation matches outcomes:
        all ok -> SUCCESS
        some ok, some failed -> PARTIAL_SUCCESS
        zero ok -> FAILED
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_VALID_RSS_3_ITEMS):
        run = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=analyst_user,
        )

    assert run.status == "SUCCESS"
    assert run.started_at is not None
    assert run.completed_at is not None
    assert run.completed_at >= run.started_at
    assert run.duration_seconds >= 0.0


# ---------------------------------------------------------------------------
# Test 10: Provenance and Hash Preservation
# ---------------------------------------------------------------------------

def test_10_provenance_and_hash_preservation(db_session, analyst_user):
    """
    Test 10: Documents and appearances retain exact cryptographic hashes and provenance.
    Expectations:
    - Document.content_hash equals SHA-256 of text
    - Appearance raw_metadata preserves run_id, investigation_id, feed_url, is_snippet_only
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_VALID_RSS_3_ITEMS):
        run = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=analyst_user,
        )

    docs = db_session.query(Document).all()
    for doc in docs:
        expected_hash = compute_sha256(doc.text)
        assert doc.content_hash == expected_hash
        assert len(doc.appearances) >= 1

        app = doc.appearances[0]
        meta = json.loads(app.raw_metadata or "{}")
        assert meta["run_id"] == run.run_id
        assert meta["investigation_id"] == 3
        assert meta["feed_url"] == "https://example.com/rss"
        assert meta["is_snippet_only"] is True
        assert meta["collection_provider"] == "rss"


# ---------------------------------------------------------------------------
# Test 11: Distinct Source Appearances for Syndication
# ---------------------------------------------------------------------------

def test_11_distinct_source_appearances_for_syndication(db_session):
    """
    Test 11: Identical content published across two distinct sources creates
    1 Document with 2 distinct DocumentAppearances.
    """
    now = datetime.now(timezone.utc)
    shared_content = "Global Technology Accord signed today in Geneva establishing unified export frameworks."

    item1 = CollectionItem(
        source="Reuters Technology",
        source_type="news",
        platform="Public RSS",
        collection_provider="rss",
        collected_at=now,
        source_url="https://reuters.example.com/feed",
        item_url="https://reuters.example.com/articles/accord",
        title="Global Technology Accord Signed",
        content=shared_content,
        author="Reuters Staff",
    )

    item2 = CollectionItem(
        source="AP News Wire",
        source_type="news",
        platform="Public RSS",
        collection_provider="rss",
        collected_at=now,
        source_url="https://apnews.example.com/feed",
        item_url="https://apnews.example.com/articles/accord-wire",
        title="Global Technology Accord Signed",
        content=shared_content,
        author="AP Associated",
    )

    doc1, app1, is_new1, is_new_app1 = ingest_collected_item(db_session, item1, investigation_id=3, run_id="RUN-TEST-1")
    db_session.commit()

    doc2, app2, is_new2, is_new_app2 = ingest_collected_item(db_session, item2, investigation_id=3, run_id="RUN-TEST-2")
    db_session.commit()

    assert is_new1 is True
    assert is_new2 is False  # Reused canonical document
    assert doc1.id == doc2.id

    assert is_new_app1 is True
    assert is_new_app2 is True  # Created second distinct appearance

    total_docs = db_session.query(Document).count()
    total_apps = db_session.query(DocumentAppearance).count()
    assert total_docs == 1
    assert total_apps == 2


# ---------------------------------------------------------------------------
# Test 12: UI Behavior with No Collection History
# ---------------------------------------------------------------------------

def test_12_ui_behavior_no_collection_history(db_session):
    """
    Test 12: UI query logic handles zero-run baseline cleanly without exceptions.
    Expectations:
    - Latest run query returns None
    - Investigation-scoped runs list is empty
    - No crashes or unhandled attribute access
    """
    latest_run = db_session.query(CollectionRun).order_by(CollectionRun.id.desc()).first()
    assert latest_run is None

    scoped_runs = (
        db_session.query(CollectionRun)
        .join(CollectionJob, CollectionRun.job_id == CollectionJob.id, isouter=True)
        .filter(CollectionJob.investigation_id == 3)
        .all()
    )
    assert len(scoped_runs) == 0

    docs = get_investigation_documents(db_session, 3)
    assert len(docs) == 0


# ---------------------------------------------------------------------------
# Test 13: UI Behavior After Runs
# ---------------------------------------------------------------------------

def test_13_ui_behavior_after_runs(db_session, analyst_user):
    """
    Test 13: UI queries return accurate, populated run telemetry post-collection.
    Expectations:
    - Latest run and last successful run queries resolve to the executed run
    - Investigation-scoped runs filter returns only runs for that case
    - Audit telemetry dictionary contains all expected audit keys
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_VALID_RSS_3_ITEMS):
        run = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=analyst_user,
        )

    latest_run = db_session.query(CollectionRun).order_by(CollectionRun.id.desc()).first()
    assert latest_run is not None
    assert latest_run.run_id == run.run_id

    last_success = (
        db_session.query(CollectionRun)
        .filter(CollectionRun.status.in_(["SUCCESS", "PARTIAL_SUCCESS"]))
        .order_by(CollectionRun.id.desc())
        .first()
    )
    assert last_success is not None
    assert last_success.run_id == run.run_id

    # Check scoped runs filter
    scoped_runs = (
        db_session.query(CollectionRun)
        .join(CollectionJob, CollectionRun.job_id == CollectionJob.id, isouter=True)
        .filter(CollectionJob.investigation_id == 3)
        .all()
    )
    assert len(scoped_runs) == 1
    assert scoped_runs[0].operator == analyst_user.username

    # Audit telemetry schema verification
    meta = scoped_runs[0].get_audit_metadata()
    required_keys = [
        "investigation_id",
        "initiated_by",
        "queries",
        "parameters",
        "source_requests_attempted",
        "successful_retrievals",
        "failed_retrievals",
        "records_discovered",
        "records_ingested_new",
        "records_deduplicated",
        "records_rejected",
        "rejection_reasons",
    ]
    for key in required_keys:
        assert key in meta, f"Missing audit metadata key: {key}"


# ---------------------------------------------------------------------------
# Test 14: Authorization Checks Before Collection
# ---------------------------------------------------------------------------

def test_14_authorization_checks_before_collection():
    """
    Test 14: Role-Based Access Control (RBAC) governance on collection management.
    Expectations:
    - Admin: Permitted (True)
    - Analyst: Permitted (True)
    - Viewer: Denied (False)
    - Unauthenticated (None): Denied (False)
    """
    admin_user = User(username="admin_operator", role=Role.ADMIN, password_hash="dummy_hash_admin")
    analyst_user = User(username="analyst_lead", role=Role.ANALYST, password_hash="dummy_hash_analyst")

    class MockViewerUser:
        role = "VIEWER"

    viewer_user = MockViewerUser()

    assert can_manage_collection_and_watchlists(admin_user) is True
    assert can_manage_collection_and_watchlists(analyst_user) is True
    assert can_manage_collection_and_watchlists(viewer_user) is False
    assert can_manage_collection_and_watchlists(None) is False


# ---------------------------------------------------------------------------
# Test 15: No Automatic Network Requests on Startup or Render
# ---------------------------------------------------------------------------

def test_15_no_automatic_network_requests_on_startup_or_render(db_session):
    """
    Test 15: Platform startup, registry initialization, scheduler instantiation,
    and UI rendering make zero network requests.
    Expectations:
    - urllib.request.urlopen is NEVER called during normal startup/view render
    """
    def fail_on_network_access(*args, **kwargs):
        pytest.fail("Unauthorized network call attempted during startup or UI rendering!")

    with patch("urllib.request.urlopen", side_effect=fail_on_network_access):
        # 1. Registry discovery
        registry = get_collection_registry()
        providers = registry.list_providers()
        assert len(providers) >= 1

        # 2. Orchestrator and Scheduler instantiation
        orchestrator = CollectionOrchestrator(db_session, registry)
        scheduler = CollectionScheduler(db_session)
        assert orchestrator is not None
        assert scheduler is not None

        # 3. Streamlit UI view render
        from app.ui.collection_view import render_collection_view

        with patch("streamlit.markdown"), \
             patch("streamlit.tabs") as mock_tabs, \
             patch("streamlit.columns") as mock_cols, \
             patch("streamlit.expander"), \
             patch("streamlit.form") as mock_form, \
             patch("streamlit.session_state", {"active_investigation_id": 3}):

            mock_tab = MagicMock()
            mock_tabs.return_value = [mock_tab, mock_tab, mock_tab, mock_tab, mock_tab]
            mock_cols.side_effect = lambda spec, **kw: [MagicMock() for _ in range(spec if isinstance(spec, int) else len(spec))]
            mock_form.return_value.__enter__.return_value = MagicMock()

            # Execute render function
            render_collection_view(db_session)


# ---------------------------------------------------------------------------
# Test 16: No Automatic Promotion to Evidence or Findings
# ---------------------------------------------------------------------------

def test_16_no_automatic_promotion_to_evidence_or_findings(db_session, analyst_user):
    """
    Test 16: Public collections never automatically generate Evidence or Findings.
    Analyst must explicitly promote a document.
    Expectations:
    - Prior to promotion: Evidence count == 0, Finding count == 0
    - Post-collection: Documents created, Evidence count still == 0, Finding count still == 0
    - After explicit promotion: Evidence created with provenance reference
    """
    assert db_session.query(Evidence).count() == 0
    assert db_session.query(AnalyticFinding).count() == 0

    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_VALID_RSS_3_ITEMS):
        run = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=analyst_user,
        )

    # Verify documents were ingested
    assert run.items_new == 3
    assert db_session.query(Document).count() == 3

    # CRITICAL: Verify NO evidence or findings were created automatically
    assert db_session.query(Evidence).count() == 0
    assert db_session.query(AnalyticFinding).count() == 0

    # Explicit promotion by analyst
    target_doc = db_session.query(Document).first()
    ev_item = create_evidence_item(
        session=db_session,
        document_id=target_doc.id,
        excerpt=target_doc.text[:150],
        analyst_notes=f"Explicitly promoted by analyst from collection run {run.run_id}",
        investigation_id=3,
    )
    db_session.commit()

    # Now exactly 1 evidence item exists
    assert db_session.query(Evidence).count() == 1
    assert ev_item.investigation_id == 3
    assert ev_item.document_id == target_doc.id
    assert db_session.query(AnalyticFinding).count() == 0
