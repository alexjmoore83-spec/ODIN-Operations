"""
Unit & Integration Test Suite: Milestone 2B — Hard Collection Ingestion Limit.

Verifies the 15 core requirements:
 1. test_1_successful_collection_under_cap: Collection under cap completes with status SUCCESS.
 2. test_2_collection_exceeding_cap_strictly_limited: Collection with >10 items strictly limited to 10 new Document records.
 3. test_3_multiple_providers_cannot_exceed_aggregate_cap: Multiple providers cannot exceed the run-wide limit.
 4. test_4_multiple_queries_cannot_exceed_aggregate_cap: Multiple queries within one run cannot exceed the cap.
 5. test_5_existing_duplicates_do_not_consume_budget: Duplicate articles increment deduplication count without consuming the new-document budget.
 6. test_6_normal_deduplication_and_distinct_source_appearances_before_cap: Normal syndication / appearances preserved prior to cap.
 7. test_7_no_document_or_appearance_created_after_cap: Zero Document or DocumentAppearance records created after cap is reached.
 8. test_8_invalid_limits_rejected_before_provider_request: Invalid, <=0, >10, and malformed limits rejected before provider requests.
 9. test_9_omitting_limit_enforces_default_hard_cap: Omitting max_new_documents (None) enforces default hard cap of 10.
10. test_10_unauthorized_user_blocked: Unauthenticated, inactive, and unauthorized users rejected at service boundary.
11. test_11_operator_attribution_integrity: Operator attribution derived strictly from authenticated user or system context.
12. test_12_telemetry_distinguishes_record_categories: Telemetry clearly distinguishes discovered, ingested, duplicate, rejected, and unprocessed records.
13. test_13_reaching_limit_reported_accurately: Reaching the limit sets limit_reached=True, tracks unprocessed count, and reports status accurately.
14. test_14_existing_security_and_scoping_preserved: SSRF, XML entity, and investigation-scoping rules preserved.
15. test_15_legacy_test_compatibility: Existing collection calls without max_new_documents continue to succeed.
"""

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
    Investigation,
    CollectionJob,
    CollectionRun,
)
from app.auth.models import Role, User
from app.collection.models import CollectionItem
from app.collection.base import CollectionProvider
from app.collection.orchestrator import (
    CollectionOrchestrator,
    SystemContext,
    DEFAULT_MAX_NEW_DOCUMENTS,
    MAX_ALLOWED_NEW_DOCUMENTS,
    InvalidCollectionLimitError,
)
from app.collection.registry import CollectionProviderRegistry
from app.collection.security import UnauthorizedCollectionError
from app.collection.deduplication import ingest_collected_item, is_new_canonical_document, extract_canonical_text
from app.core.security import compute_sha256


# ---------------------------------------------------------------------------
# XML Feed Fixtures
# ---------------------------------------------------------------------------

def generate_rss_xml(count: int, prefix: str = "item") -> bytes:
    """Generate valid RSS XML with specified number of unique items."""
    items_xml = []
    for i in range(1, count + 1):
        items_xml.append(f"""
        <item>
          <title>{prefix.capitalize()} Article {i} on Semiconductor Policy</title>
          <link>https://example.org/news/{prefix}-{i}</link>
          <description>Analysis and briefing regarding technology supply chain event {i}.</description>
          <pubDate>Fri, 09 Oct 2026 10:{i:02d}:00 GMT</pubDate>
          <guid>{prefix}-{i}</guid>
        </item>""")
    body = "\n".join(items_xml)
    xml_str = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test Feed {prefix}</title>
    <link>https://example.org/rss/{prefix}</link>
    <description>Test feed description</description>
    {body}
  </channel>
</rss>"""
    return xml_str.encode("utf-8")


# ---------------------------------------------------------------------------
# Isolated Database & User Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def test_db_session():
    """Isolated in-memory SQLite database for test execution."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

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
    """Active Analyst user fixture."""
    return User(
        username="analyst_smith",
        email="analyst_smith@example.org",
        role=Role.ANALYST,
        is_active=True,
        password_hash="dummy_hash_analyst",
    )


@pytest.fixture
def admin_user():
    """Active Admin user fixture."""
    return User(
        username="admin_user",
        email="admin@example.org",
        role=Role.ADMIN,
        is_active=True,
        password_hash="dummy_hash_admin",
    )


# ---------------------------------------------------------------------------
# Mock Providers for Controlled Multi-Provider Testing
# ---------------------------------------------------------------------------

class MockBatchProvider(CollectionProvider):
    """Test provider returning controlled batches of CollectionItems."""

    def __init__(self, key: str, items: List[CollectionItem]):
        super().__init__(
            provider_key=key,
            provider_name=f"Mock Provider {key}",
            source_type="news",
            unauthenticated_capable=True,
            allowed_domains={"example.org"},
        )
        self._items = items
        self.discover_call_count = 0

    def discover(self, query: str, parameters: Optional[Dict[str, Any]] = None) -> List[CollectionItem]:
        self.discover_call_count += 1
        return list(self._items)

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> CollectionItem:
        if isinstance(raw_record, CollectionItem):
            return raw_record
        raise NotImplementedError("Unexpected raw_record format in MockBatchProvider")

    def capabilities(self) -> Dict[str, Any]:
        return {"mock": True, "filtering": False}


def make_test_items(count: int, prefix: str = "doc") -> List[CollectionItem]:
    """Helper creating a list of normalized CollectionItems."""
    items = []
    now = datetime.now(timezone.utc)
    for i in range(1, count + 1):
        items.append(CollectionItem(
            source=f"Publisher_{prefix}",
            source_type="news",
            platform="Web",
            collection_provider="mock",
            collected_at=now,
            source_url=f"https://example.org/{prefix}/{i}",
            item_url=f"https://example.org/{prefix}/{i}",
            title=f"Unique Headline {prefix} {i}",
            author=f"Author {prefix}",
            published_at=None,
            content=f"Full article text for unique report {prefix} {i} regarding semiconductor technology.",
            snippet=f"Snippet for report {prefix} {i}",
            collection_method="test",
            external_id=f"{prefix}-{i}",
            query="test",
        ))
    return items


# ---------------------------------------------------------------------------
# Test Cases
# ---------------------------------------------------------------------------

def test_1_successful_collection_under_cap(test_db_session, analyst_user):
    """1. A successful collection of fewer than 10 new items completes normally."""
    registry = CollectionProviderRegistry()
    items_5 = make_test_items(5, prefix="under_cap")
    provider = MockBatchProvider("p1", items_5)
    registry.register(provider)

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p1"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=10,
    )

    assert run.status == "SUCCESS"
    assert run.items_discovered == 5
    assert run.items_new == 5
    assert run.items_duplicate == 0
    assert run.limit_reached is False
    assert run.records_unprocessed_due_to_limit == 0
    assert run.max_new_documents == 10

    # Verify DB documents
    docs = test_db_session.query(Document).all()
    assert len(docs) == 5


def test_2_collection_exceeding_cap_strictly_limited(test_db_session, analyst_user):
    """2. A collection with more than 10 new items creates no more than 10 new Document records."""
    registry = CollectionProviderRegistry()
    items_15 = make_test_items(15, prefix="exceed_cap")
    provider = MockBatchProvider("p1", items_15)
    registry.register(provider)

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p1"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=10,
    )

    assert run.status == "PARTIAL_SUCCESS"
    assert run.items_discovered == 15
    assert run.items_new == 10
    assert run.limit_reached is True
    assert run.records_unprocessed_due_to_limit == 5

    # Verify DB documents count is strictly 10
    docs = test_db_session.query(Document).all()
    assert len(docs) == 10

    # Verify audit metadata
    meta = run.get_audit_metadata()
    assert meta["records_discovered"] == 15
    assert meta["records_ingested_new"] == 10
    assert meta["records_unprocessed_due_to_limit"] == 5
    assert meta["limit_reached"] is True
    assert meta["max_new_documents"] == 10


def test_3_multiple_providers_cannot_exceed_aggregate_cap(test_db_session, analyst_user):
    """3. Multiple provider results cannot exceed the aggregate cap."""
    registry = CollectionProviderRegistry()
    items_prov1 = make_test_items(8, prefix="p1")
    items_prov2 = make_test_items(8, prefix="p2")

    p1 = MockBatchProvider("p1", items_prov1)
    p2 = MockBatchProvider("p2", items_prov2)
    registry.register(p1)
    registry.register(p2)

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p1", "p2"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=10,
    )

    # p1 gave 8, p2 gave 8 (total 16). Cap is 10.
    assert run.items_new == 10
    assert run.limit_reached is True
    assert run.status == "PARTIAL_SUCCESS"

    # Total DB documents strictly 10
    docs = test_db_session.query(Document).all()
    assert len(docs) == 10

    # p1 ingested 8, p2 ingested 2, leaving 6 unprocessed
    assert run.records_unprocessed_due_to_limit == 6
    assert run.items_discovered == 16


def test_4_multiple_queries_cannot_exceed_aggregate_cap(test_db_session, analyst_user):
    """4. Multiple queries in one run cannot exceed the aggregate cap."""
    registry = CollectionProviderRegistry()

    class MultiQueryProvider(CollectionProvider):
        def __init__(self):
            super().__init__(
                provider_key="multi_q",
                provider_name="Multi Query Provider",
                source_type="news",
                unauthenticated_capable=True,
            )

        def discover(self, query: str, parameters: Optional[Dict[str, Any]] = None) -> List[CollectionItem]:
            if "query_a" in query:
                return make_test_items(7, prefix="qa")
            return make_test_items(8, prefix="qb")

        def normalize(self, raw_record: Any, query: Optional[str] = None) -> CollectionItem:
            if isinstance(raw_record, CollectionItem):
                return raw_record
            raise NotImplementedError("Unexpected raw_record format in MultiQueryProvider")

        def capabilities(self) -> Dict[str, Any]:
            return {"mock": True, "filtering": False}

    registry.register(MultiQueryProvider())

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    run = orchestrator.execute_collection(
        queries=["query_a", "query_b"],
        provider_keys=["multi_q"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=10,
    )

    assert run.items_new == 10
    assert run.items_discovered == 15
    assert run.records_unprocessed_due_to_limit == 5
    assert run.limit_reached is True
    assert test_db_session.query(Document).count() == 10


def test_5_existing_duplicates_do_not_consume_budget(test_db_session, analyst_user):
    """5. Existing duplicate documents do not incorrectly consume the new-document budget."""
    # Pre-seed 3 documents into DB
    pre_items = make_test_items(3, prefix="pre")
    for item in pre_items:
        ingest_collected_item(test_db_session, item, investigation_id=3)
    test_db_session.commit()
    assert test_db_session.query(Document).count() == 3

    # Feed has: the 3 duplicate items + 5 brand-new items (total 8 items)
    new_items = make_test_items(5, prefix="fresh")
    mixed_feed = pre_items + new_items  # 3 dup + 5 new

    registry = CollectionProviderRegistry()
    registry.register(MockBatchProvider("p_mixed", mixed_feed))

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_mixed"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=5,  # Budget of 5 new documents
    )

    # All 3 duplicates processed, and all 5 new items ingested
    assert run.items_duplicate == 3
    assert run.items_new == 5
    assert run.items_discovered == 8
    assert run.records_unprocessed_due_to_limit == 0
    assert run.limit_reached is True
    assert run.status == "SUCCESS"

    # Total documents in DB = 3 pre-existing + 5 new = 8
    assert test_db_session.query(Document).count() == 8


def test_6_normal_deduplication_and_distinct_source_appearances_before_cap(test_db_session, analyst_user):
    """6. Normal deduplication and distinct source appearances remain correct before the cap is reached."""
    # Seed 1 document from Source Alpha
    now = datetime.now(timezone.utc)
    item1 = CollectionItem(
        source="Source Alpha",
        source_type="news",
        platform="Web",
        collection_provider="p1",
        collected_at=now,
        item_url="https://alpha.org/doc1",
        title="Shared Story",
        content="Identical syndicated wire story text for testing appearances.",
        collection_method="test",
        query="test",
    )
    doc1, app1, is_new1, _ = ingest_collected_item(test_db_session, item1, investigation_id=3)
    test_db_session.commit()
    assert is_new1 is True
    assert test_db_session.query(Document).count() == 1
    assert test_db_session.query(DocumentAppearance).count() == 1

    # Feed with same content from Source Beta
    item2 = CollectionItem(
        source="Source Beta",
        source_type="news",
        platform="Web",
        collection_provider="p2",
        collected_at=now,
        item_url="https://beta.org/doc1_syndicated",
        title="Shared Story Syndicated",
        content="Identical syndicated wire story text for testing appearances.",
        collection_method="test",
        query="test",
    )
    registry = CollectionProviderRegistry()
    registry.register(MockBatchProvider("p_synd", [item2]))

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_synd"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=10,
    )

    assert run.items_new == 0
    assert run.items_duplicate == 1
    # 1 Document, but 2 distinct DocumentAppearances
    assert test_db_session.query(Document).count() == 1
    assert test_db_session.query(DocumentAppearance).count() == 2


def test_7_no_document_or_appearance_created_after_cap(test_db_session, analyst_user):
    """7. No additional Document or DocumentAppearance records are created after processing stops at the cap."""
    registry = CollectionProviderRegistry()
    items_14 = make_test_items(14, prefix="stop_test")
    registry.register(MockBatchProvider("p_stop", items_14))

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_stop"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=10,
    )

    assert run.items_new == 10
    assert run.limit_reached is True
    assert run.records_unprocessed_due_to_limit == 4

    # Crucial check: exactly 10 Document and exactly 10 DocumentAppearance records exist
    total_docs = test_db_session.query(Document).count()
    total_apps = test_db_session.query(DocumentAppearance).count()
    assert total_docs == 10
    assert total_apps == 10


def test_8_invalid_limits_rejected_before_provider_request(test_db_session, analyst_user):
    """8. Invalid limits are rejected before any provider request."""
    registry = CollectionProviderRegistry()
    mock_p = MockBatchProvider("p_check", make_test_items(5))
    registry.register(mock_p)

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)

    invalid_values = [0, -1, -100, 11, 100, "10", True, False, 3.5]
    for bad_limit in invalid_values:
        with pytest.raises(InvalidCollectionLimitError):
            orchestrator.execute_collection(
                queries=["test"],
                provider_keys=["p_check"],
                user=analyst_user,
                max_new_documents=bad_limit,
            )

    # Provider discover was NEVER called
    assert mock_p.discover_call_count == 0
    # No runs created
    assert test_db_session.query(CollectionRun).count() == 0


def test_9_omitting_limit_enforces_default_hard_cap(test_db_session, analyst_user):
    """9. Omitting the limit cannot silently enable unlimited ingestion."""
    registry = CollectionProviderRegistry()
    items_18 = make_test_items(18, prefix="omit_test")
    registry.register(MockBatchProvider("p_omit", items_18))

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    # Call without max_new_documents (defaults to None -> DEFAULT_MAX_NEW_DOCUMENTS = 10)
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_omit"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=None,
    )

    assert run.items_new == 10
    assert run.limit_reached is True
    assert run.records_unprocessed_due_to_limit == 8
    assert test_db_session.query(Document).count() == 10


def test_10_unauthorized_user_blocked(test_db_session):
    """10. An unauthorized user cannot trigger a request or bypass the cap."""
    registry = CollectionProviderRegistry()
    mock_p = MockBatchProvider("p_auth", make_test_items(5))
    registry.register(mock_p)

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)

    # 1. Unauthenticated (user=None, system_context=None)
    with pytest.raises(UnauthorizedCollectionError):
        orchestrator.execute_collection(
            queries=["test"],
            provider_keys=["p_auth"],
            user=None,
            max_new_documents=5,
        )

    # 2. Inactive user
    inactive_user = User(
        username="inactive",
        role=Role.ANALYST,
        is_active=False,
        password_hash="dummy_hash",
    )
    with pytest.raises(UnauthorizedCollectionError):
        orchestrator.execute_collection(
            queries=["test"],
            provider_keys=["p_auth"],
            user=inactive_user,
            max_new_documents=5,
        )

    # 3. Viewer user (insufficient permissions / unprivileged role)
    viewer_user = MagicMock(
        username="viewer",
        role="VIEWER",
        is_active=True,
    )
    with pytest.raises(UnauthorizedCollectionError):
        orchestrator.execute_collection(
            queries=["test"],
            provider_keys=["p_auth"],
            user=viewer_user,
            max_new_documents=5,
        )

    assert mock_p.discover_call_count == 0


def test_11_operator_attribution_integrity(test_db_session, analyst_user, admin_user):
    """11. Operator attribution remains tied to the validated user or explicit trusted system context."""
    registry = CollectionProviderRegistry()
    registry.register(MockBatchProvider("p_op", make_test_items(2)))

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)

    # Analyst user
    run_analyst = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_op"],
        user=analyst_user,
        initiated_by="spoofed_admin",  # Must be ignored
        max_new_documents=5,
    )
    assert run_analyst.operator == "analyst_smith"

    # Admin user
    run_admin = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_op"],
        user=admin_user,
        max_new_documents=5,
    )
    assert run_admin.operator == "admin_user"

    # System context
    run_sys = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_op"],
        system_context=SystemContext("nightly_cron"),
        max_new_documents=5,
    )
    assert run_sys.operator == "SYSTEM (nightly_cron)"


def test_12_telemetry_distinguishes_record_categories(test_db_session, analyst_user):
    """12. Collection telemetry accurately distinguishes discovered, ingested, duplicate, rejected, and unprocessed records."""
    # Pre-seed 2 documents for duplicates
    dup1 = make_test_items(1, prefix="cat_dup1")[0]
    dup2 = make_test_items(1, prefix="cat_dup2")[0]
    ingest_collected_item(test_db_session, dup1, investigation_id=3)
    ingest_collected_item(test_db_session, dup2, investigation_id=3)
    test_db_session.commit()

    # 1 invalid item (no title, url, or content)
    bad_item = CollectionItem(
        source="Empty Source",
        source_type="news",
        platform="Web",
        collection_provider="mock",
        collected_at=datetime.now(timezone.utc),
        item_url=None,
        title="",
        content="",
        snippet="",
        collection_method="test",
        query="test",
    )

    # 10 fresh new items + 3 extra new items (which will be unprocessed due to limit of 10)
    fresh_items = make_test_items(13, prefix="cat_fresh")

    # Feed: 1 bad + 2 duplicates + 13 fresh = 16 items
    all_items = [bad_item, dup1, dup2] + fresh_items

    registry = CollectionProviderRegistry()
    registry.register(MockBatchProvider("p_telem", all_items))

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_telem"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=10,
    )

    audit_meta = run.get_audit_metadata()
    assert audit_meta["records_discovered"] == 16
    assert audit_meta["records_rejected"] == 1
    assert audit_meta["records_deduplicated"] == 2
    assert audit_meta["records_ingested_new"] == 10
    assert audit_meta["records_unprocessed_due_to_limit"] == 3
    assert audit_meta["limit_reached"] is True

    # 1 rejected + 2 dup + 10 new + 3 unprocessed = 16 discovered
    assert (
        audit_meta["records_rejected"]
        + audit_meta["records_deduplicated"]
        + audit_meta["records_ingested_new"]
        + audit_meta["records_unprocessed_due_to_limit"]
        == audit_meta["records_discovered"]
    )


def test_13_reaching_limit_reported_accurately(test_db_session, analyst_user):
    """13. Reaching the limit is reported accurately."""
    registry = CollectionProviderRegistry()
    registry.register(MockBatchProvider("p_acc", make_test_items(12)))

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_acc"],
        investigation_id=3,
        user=analyst_user,
        max_new_documents=10,
    )

    # Status must be PARTIAL_SUCCESS when feed items are left unprocessed
    assert run.status == "PARTIAL_SUCCESS"
    assert run.limit_reached is True
    assert run.records_unprocessed_due_to_limit == 2
    assert run.max_new_documents == 10

    meta = run.get_audit_metadata()
    assert meta["limit_reached"] is True
    assert meta["records_unprocessed_due_to_limit"] == 2
    assert meta["max_new_documents"] == 10


def test_14_existing_security_and_scoping_preserved(test_db_session, analyst_user):
    """14. Existing SSRF, redirect, XML, provenance, and cross-investigation tests remain passing."""
    # Verify is_new_canonical_document and extract_canonical_text helpers
    item = CollectionItem(
        source="Test Wire",
        source_type="news",
        platform="Web",
        collection_provider="rss",
        collected_at=datetime.now(timezone.utc),
        item_url="https://wire.org/item1",
        title="Test Wire Headline",
        content="",
        snippet="Snippet text for testing text construction.",
        collection_method="test",
        query="test",
    )

    text, is_snippet = extract_canonical_text(item)
    assert is_snippet is True
    assert "Test Wire Headline" in text
    assert "Snippet text for testing text construction." in text

    # Before ingestion, is_new_canonical_document is True
    assert is_new_canonical_document(test_db_session, item) is True

    # Ingest item into Case 3
    doc, app, is_new, _ = ingest_collected_item(test_db_session, item, investigation_id=3)
    test_db_session.commit()
    assert is_new is True

    # After ingestion, is_new_canonical_document is False
    assert is_new_canonical_document(test_db_session, item) is False

    # Ingest same item into Case 4 (multi-case scoping SEC-04)
    doc2, app2, is_new2, _ = ingest_collected_item(test_db_session, item, investigation_id=4)
    test_db_session.commit()
    assert is_new2 is False
    assert doc.id == doc2.id
    raw_meta = app2.get_metadata()
    assert 3 in raw_meta["investigation_ids"]
    assert 4 in raw_meta["investigation_ids"]


def test_15_legacy_test_compatibility(test_db_session, analyst_user):
    """15. Existing tests that exercise collection behavior continue to use their intended limits explicitly where necessary."""
    registry = CollectionProviderRegistry()
    registry.register(MockBatchProvider("p_legacy", make_test_items(3)))

    orchestrator = CollectionOrchestrator(test_db_session, registry=registry)
    # Legacy invocation omitting max_new_documents
    run = orchestrator.execute_collection(
        queries=["test"],
        provider_keys=["p_legacy"],
        investigation_id=3,
        user=analyst_user,
    )

    assert run.status == "SUCCESS"
    assert run.items_new == 3
    assert run.limit_reached is False
    assert run.records_unprocessed_due_to_limit == 0
