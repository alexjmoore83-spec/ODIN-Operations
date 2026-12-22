"""
Unit and System Tests for Public Collection Layer Engine.
Tests P through AR: Deduplication, Document + DocumentAppearance integration,
provenance preservation, rate limiting, error isolation, scheduling, and security boundaries.
"""

import json
from unittest.mock import patch, MagicMock
from datetime import datetime, timezone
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
    utcnow,
)
from app.collection.models import CollectionItem, ProviderStatus
from app.collection.deduplication import ingest_collected_item
from app.collection.orchestrator import CollectionOrchestrator, SystemContext
from app.collection.scheduler import CollectionScheduler
from app.collection.policies import RateLimiter, scrub_secrets
from app.collection.status import SourceHealthRegistry
from app.collection.registry import CollectionProviderRegistry
from app.collection.base import CollectionProvider
from app.collection.providers.google_news import GoogleNewsProvider
from app.core.security import compute_sha256


@pytest.fixture
def db_session():
    """In-memory SQLite database session isolated per test."""
    test_engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=test_engine)
    Session = sessionmaker(bind=test_engine)
    session = Session()
    yield session
    session.close()


# Test P: Normalized Collection Result Structure
def test_p_normalized_collection_result_structure():
    item = CollectionItem(
        source="Test Wire",
        source_type="news",
        platform="Google News",
        collection_provider="google_news",
        collected_at=datetime.now(timezone.utc),
        source_url="https://testwire.com",
        item_url="https://testwire.com/article/1",
        title="Baltic Infrastructure Status",
        author="Reporter A",
        published_at=datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc),
        content=None,
        snippet="Summary of Baltic operations.",
        raw_metadata={"key": "val"},
        collection_method="rss_discovery",
        external_id="12345",
        query="Baltic",
    )
    d = item.to_dict()
    assert d["source"] == "Test Wire"
    assert d["platform"] == "Google News"
    assert d["query"] == "Baltic"
    assert d["content"] is None
    assert d["snippet"] == "Summary of Baltic operations."


# Test Q: Duplicate Document Handling (Same Content + Same URL)
def test_q_duplicate_document_handling(db_session):
    item1 = CollectionItem(
        source="Maritime Daily",
        source_type="news",
        platform="RSS",
        collection_provider="rss",
        collected_at=datetime.now(timezone.utc),
        item_url="https://maritimedaily.com/post/100",
        title="Vessel Transits Baltic Strait",
        published_at=datetime(2026, 10, 7, 10, 0, tzinfo=timezone.utc),
        content="Bulk carrier anchored in territorial waters under harbor escort.",
        snippet="Bulk carrier anchored in territorial waters.",
    )
    doc1, app1, is_new1, is_new_app1 = ingest_collected_item(db_session, item1)
    db_session.commit()

    assert is_new1 is True
    assert is_new_app1 is True
    assert db_session.query(Document).count() == 1
    assert db_session.query(DocumentAppearance).count() == 1

    # Replay identical item (same content, same URL)
    doc2, app2, is_new2, is_new_app2 = ingest_collected_item(db_session, item1)
    db_session.commit()

    assert is_new2 is False
    assert is_new_app2 is False
    assert doc2.id == doc1.id
    assert app2.id == app1.id
    assert db_session.query(Document).count() == 1
    assert db_session.query(DocumentAppearance).count() == 1


# Test R & AQ: Syndicated Appearance Handling (Same Content + Different URL/Source)
def test_r_aq_syndicated_appearance_handling(db_session):
    shared_text = "Critical subsea communication cables damaged between Finland and Germany."

    # Origin Publisher
    item_origin = CollectionItem(
        source="Helsingin Sanomat",
        source_type="news",
        platform="Google News",
        collection_provider="google_news",
        collected_at=datetime.now(timezone.utc),
        item_url="https://hs.fi/world/cables-severed-1",
        title="Subsea Cables Damaged",
        published_at=datetime(2026, 10, 7, 8, 0, tzinfo=timezone.utc),
        content=shared_text,
    )
    doc_orig, app_orig, is_new_doc1, _ = ingest_collected_item(db_session, item_origin)
    db_session.commit()
    assert is_new_doc1 is True

    # Syndicated Republisher 1 (Same text, different publisher & URL)
    item_synd1 = CollectionItem(
        source="Tagesschau",
        source_type="news",
        platform="GDELT",
        collection_provider="gdelt",
        collected_at=datetime.now(timezone.utc),
        item_url="https://tagesschau.de/ostsee-kabel-2",
        title="Ostsee: Datenkabel unterbrochen",
        published_at=datetime(2026, 10, 7, 9, 30, tzinfo=timezone.utc),
        content=shared_text,
    )
    doc_synd1, app_synd1, is_new_doc2, is_new_app2 = ingest_collected_item(db_session, item_synd1)
    db_session.commit()

    assert is_new_doc2 is False  # Reused canonical Document!
    assert is_new_app2 is True   # Created new DocumentAppearance!
    assert doc_synd1.id == doc_orig.id

    # Syndicated Republisher 2
    item_synd2 = CollectionItem(
        source="Reuters Wire",
        source_type="news",
        platform="Google News",
        collection_provider="google_news",
        collected_at=datetime.now(timezone.utc),
        item_url="https://reuters.com/baltic-cable-wire-3",
        title="Subsea Telecom Link Severed",
        published_at=datetime(2026, 10, 7, 10, 0, tzinfo=timezone.utc),
        content=shared_text,
    )
    doc_synd2, app_synd2, is_new_doc3, is_new_app3 = ingest_collected_item(db_session, item_synd2)
    db_session.commit()

    assert is_new_doc3 is False
    assert is_new_app3 is True
    assert doc_synd2.id == doc_orig.id

    # Exactly 1 Document, 3 Appearances!
    assert db_session.query(Document).count() == 1
    assert db_session.query(DocumentAppearance).count() == 3
    summary = doc_orig.get_appearances_summary()
    assert summary["appearance_count"] == 3


# Test S & T & AM: Collection -> Ingestion Integration & Provenance Preservation
def test_s_t_am_provenance_and_hash_integrity(db_session):
    test_text = "Naval task force deployed to patrol maritime energy corridor."
    expected_hash = compute_sha256(test_text)

    pub_time = datetime(2026, 10, 5, 14, 0, tzinfo=timezone.utc)
    item = CollectionItem(
        source="Regional Patrol Office",
        source_type="government",
        platform="GovInfo",
        collection_provider="govinfo",
        collected_at=datetime.now(timezone.utc),
        item_url="https://patrol.example.org/release/patrol-01",
        title="Naval Task Force Deployed",
        author="Spokesperson",
        published_at=pub_time,
        content=test_text,
        external_id="DEF-2026-999",
        query="maritime corridor",
    )
    doc, app, _, _ = ingest_collected_item(db_session, item)
    db_session.commit()

    assert doc.content_hash == expected_hash
    assert doc.url == "https://patrol.example.org/release/patrol-01"
    assert doc.author == "Spokesperson"
    assert doc.publication_timestamp.replace(tzinfo=timezone.utc) == pub_time

    # DocumentAppearance metadata stores provenance details
    meta = app.get_metadata()
    assert meta["collection_provider"] == "govinfo"
    assert meta["external_id"] == "DEF-2026-999"
    assert meta["query"] == "maritime corridor"


# Test U & AR: Investigation Scoping and Boundary Isolation
def test_u_ar_investigation_scoping(db_session):
    inv1 = Investigation(title="Operation Baltic Monitor", research_question="Monitor undersea assets.")
    inv2 = Investigation(title="Operation Black Sea", research_question="Monitor grain corridor.")
    db_session.add_all([inv1, inv2])
    db_session.commit()

    item = CollectionItem(
        source="Naval Bulletin",
        source_type="news",
        platform="Google News",
        collection_provider="google_news",
        collected_at=datetime.now(timezone.utc),
        title="Baltic Patrol Report",
        content="Subsea reconnaissance operations ongoing.",
    )
    doc, app, _, _ = ingest_collected_item(db_session, item, investigation_id=inv1.id)
    db_session.commit()

    meta = app.get_metadata()
    assert meta["investigation_id"] == inv1.id
    assert meta["investigation_id"] != inv2.id


# Test V, W, AF: CollectionJob Lifecycle, Manual Run, & Audit Record
def test_v_w_af_job_lifecycle_and_manual_run(db_session):
    job = CollectionJob(
        name="Baltic Critical Infrastructure",
        schedule="manual",
        enabled=False,  # Disabled by default
    )
    job.set_queries(["Baltic Sea cables", "subsea infrastructure"])
    job.set_providers(["mock_provider"])
    db_session.add(job)
    db_session.commit()

    assert job.id is not None
    assert job.status == "IDLE"

    # Create mock collector
    mock_prov = MagicMock()
    mock_prov.provider_key = "mock_provider"
    mock_prov.discover.return_value = [
        CollectionItem(
            source="Baltic News",
            source_type="news",
            platform="Mock",
            collection_provider="mock_provider",
            collected_at=datetime.now(timezone.utc),
            title="Discovery Item 1",
            content="Discovered record text 1.",
        ),
        CollectionItem(
            source="Baltic News",
            source_type="news",
            platform="Mock",
            collection_provider="mock_provider",
            collected_at=datetime.now(timezone.utc),
            title="Discovery Item 2",
            content="Discovered record text 2.",
        ),
    ]

    registry = CollectionProviderRegistry()
    registry.register(mock_prov)

    orchestrator = CollectionOrchestrator(session=db_session, registry=registry)
    run_rec = orchestrator.run_job(job.id)

    assert run_rec.job_id == job.id
    assert run_rec.status == "SUCCESS"
    assert run_rec.items_discovered == 4  # 2 queries * 2 items each
    assert run_rec.items_new == 2         # Same 2 items re-encountered on second query
    assert run_rec.items_duplicate == 2
    assert run_rec.items_failed == 0
    assert run_rec.duration_seconds >= 0.0

    # Job status updated
    db_session.refresh(job)
    assert job.last_run_at is not None
    assert job.status == "COMPLETED"


# Test X & AH: Provider Failure Isolation
def test_x_ah_provider_failure_isolation(db_session):
    # Provider 1 fails with an exception
    failing_prov = MagicMock()
    failing_prov.provider_key = "failing_prov"
    failing_prov.discover.side_effect = RuntimeError("503 Upstream Service Unavailable")

    # Provider 2 succeeds
    working_prov = MagicMock()
    working_prov.provider_key = "working_prov"
    working_prov.discover.return_value = [
        CollectionItem(
            source="Independent Source",
            source_type="news",
            platform="Working",
            collection_provider="working_prov",
            collected_at=datetime.now(timezone.utc),
            title="Successfully Retrieved Record",
            content="Working provider delivered valid intelligence data.",
        )
    ]

    registry = CollectionProviderRegistry()
    registry.register(failing_prov)
    registry.register(working_prov)

    orchestrator = CollectionOrchestrator(session=db_session, registry=registry)
    run_rec = orchestrator.execute_collection(
        queries=["test query"],
        provider_keys=["failing_prov", "working_prov"],
        system_context=SystemContext("test_engine"),
    )

    # Verifies failure isolation: working provider completed despite failing provider!
    assert run_rec.status == "PARTIAL_SUCCESS"
    assert run_rec.items_discovered == 1
    assert run_rec.items_new == 1
    assert run_rec.items_failed == 1

    errors = run_rec.get_errors()
    assert len(errors) == 1
    assert errors[0]["provider"] == "failing_prov"
    assert "503 Upstream" in errors[0]["error"]


# Test Z: Rate Limiting & Backoff on HTTP 429
def test_z_rate_limiting_and_backoff():
    limiter = RateLimiter(default_interval_sec=0.01)

    # Initial success
    limiter.record_success("test_prov")
    assert limiter._backoff_multipliers.get("test_prov", 1.0) == 1.0

    # Record rate limit
    limiter.record_rate_limit("test_prov")
    assert limiter._backoff_multipliers["test_prov"] == 2.0

    # Subsequent rate limit increases multiplier exponentially
    limiter.record_rate_limit("test_prov")
    assert limiter._backoff_multipliers["test_prov"] == 4.0

    # Success decays multiplier
    limiter.record_success("test_prov")
    assert limiter._backoff_multipliers["test_prov"] == 2.0


# Test AA: Source Health Registry Status Transitions
def test_aa_source_health_registry():
    health_reg = SourceHealthRegistry()
    health_reg.register_provider("mock_source", "Mock Source Name")

    h = health_reg.get_health("mock_source")
    assert h.status == ProviderStatus.AVAILABLE

    # Record failure
    health_reg.record_failure("mock_source", "Rate limit exceeded (HTTP 429)", "RATE_LIMIT", latency_ms=120.0)
    assert health_reg.get_health("mock_source").status == ProviderStatus.RATE_LIMITED

    # Record auth failure
    health_reg.record_failure("mock_source", "HTTP 401 Unauthorized", "AUTH_REQUIRED", latency_ms=80.0)
    assert health_reg.get_health("mock_source").status == ProviderStatus.AUTH_REQUIRED

    # Record recovery
    health_reg.record_success("mock_source", latency_ms=45.0)
    assert health_reg.get_health("mock_source").status == ProviderStatus.AVAILABLE


# Test AB: No Secret Leakage in Errors or Logs
def test_ab_no_secret_leakage():
    leak_prone_str = (
        "Failed request with Bearer sk-testonly123456789 and nvapi-secretkey987654321 "
        "and api_key=xyzSecretKey12345"
    )
    scrubbed = scrub_secrets(leak_prone_str)

    assert "sk-testonly123456789" not in scrubbed
    assert "nvapi-secretkey987654321" not in scrubbed
    assert "xyzSecretKey12345" not in scrubbed
    assert "[REDACTED]" in scrubbed


# Test AC: No Automatic Analyst Validation
def test_ac_no_automatic_analyst_validation(db_session):
    item = CollectionItem(
        source="News Wire",
        source_type="news",
        platform="Google News",
        collection_provider="google_news",
        collected_at=datetime.now(timezone.utc),
        title="Unverified Cable Report",
        content="Reports circulating of severed internet connection.",
    )
    doc, app, _, _ = ingest_collected_item(db_session, item)
    db_session.commit()

    # Verify that ingestion does NOT automatically create Evidence records!
    assert db_session.query(Evidence).count() == 0


# Test AD & AE: No Invented Content and No Invented URLs
def test_ad_ae_no_invented_content_or_urls(db_session):
    item_no_content = CollectionItem(
        source="Official Index",
        source_type="catalog",
        platform="Data.gov",
        collection_provider="datagov",
        collected_at=datetime.now(timezone.utc),
        item_url="https://catalog.data.gov/dataset/official-record",
        title="Oceanographic Spatial Survey 2026",
        content=None,
        snippet="Metadata only dataset.",
    )
    doc, _, _, _ = ingest_collected_item(db_session, item_no_content)
    db_session.commit()

    # The doc.text must only faithfully preserve title + snippet, never fabricate facts
    assert "Oceanographic Spatial Survey 2026" in doc.text
    assert "Metadata only dataset." in doc.text
    assert doc.url == "https://catalog.data.gov/dataset/official-record"


# Test AG: Scheduling Disabled By Default
def test_ag_scheduling_disabled_by_default(db_session):
    job = CollectionJob(name="Scheduled Monitor", schedule="hourly")
    db_session.add(job)
    db_session.commit()

    assert job.enabled is False
    assert job.schedule == "hourly"

    scheduler = CollectionScheduler(db_session)
    due_jobs = scheduler.get_due_jobs()
    assert len(due_jobs) == 0  # Not due because enabled == False!


# Test AI & AJ: Empty Result & Malformed Provider Response
def test_ai_aj_empty_and_malformed_response():
    provider = GoogleNewsProvider()

    # Empty result
    empty_items = provider.parse_rss_feed(b"<rss><channel></channel></rss>")
    assert empty_items == []

    # Malformed XML
    malformed_items = provider.parse_rss_feed(b"<corrupted><unclosed_tag>")
    assert malformed_items == []


# Test AN, AO, AP: Exact Query, Collection, and Publication Timestamp Preservation
def test_an_ao_ap_timestamp_and_query_preservation(db_session):
    pub_ts = datetime(2026, 10, 6, 9, 15, tzinfo=timezone.utc)
    coll_ts = datetime(2026, 10, 7, 22, 30, tzinfo=timezone.utc)

    item = CollectionItem(
        source="Port Herald",
        source_type="news",
        platform="RSS",
        collection_provider="rss",
        collected_at=coll_ts,
        item_url="https://portherald.com/123",
        title="Navigation Update",
        published_at=pub_ts,
        content="Fairway navigational beacon restored.",
        query="navigational beacon restoration",
    )
    doc, app, _, _ = ingest_collected_item(db_session, item)
    db_session.commit()

    assert doc.publication_timestamp.replace(tzinfo=timezone.utc) == pub_ts
    assert doc.collection_timestamp.replace(tzinfo=timezone.utc) == coll_ts
    assert app.publication_timestamp.replace(tzinfo=timezone.utc) == pub_ts
    assert app.collection_timestamp.replace(tzinfo=timezone.utc) == coll_ts

    meta = app.get_metadata()
    assert meta["query"] == "navigational beacon restoration"
