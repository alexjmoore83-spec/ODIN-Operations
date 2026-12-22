"""
Unit & Integration Tests: Investigation Workspace Evidence Attachment & Detachment
Covers:
1. Active investigation evidence scope
2. Attaching existing evidence
3. Duplicate attachment prevention
4. Evidence token preservation
5. Provenance remains unchanged
6. Underlying Evidence record is not duplicated
7. Underlying Evidence record is not deleted when removing an association
8. Evidence count updates
9. No active investigation safe state
10. Search available evidence and empty states
11. Analyst-controlled attachment only (AI does not auto-attach)
12. No AI/provider/routing behavior changes
13. No database schema alterations
"""

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Source, Document, Evidence, Investigation, AnalyticFinding
from app.investigations.workflow import (
    attach_evidence_to_investigation,
    detach_evidence_from_investigation,
    search_available_evidence,
)
from app.evidence.provenance import get_evidence_provenance
from app.evidence.citations import validate_citations
from app.ai.analyst_agent import AnalystAgent
from app.ai.mock import MockProvider
from app.ai.gateway import get_ai_gateway


@pytest.fixture
def ev_db():
    """In-memory SQLite database fixture initialized with seed evidence and investigations."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    src = Source(name="Baltic Maritime Monitor", platform="web_synth", source_type="osint_feed")
    session.add(src)
    session.commit()

    doc1 = Document(
        source_id=src.id,
        platform="web_synth",
        text="Port of Tallinn reports automated vessel routing discrepancies during evening hours.",
        author="maritime_intel",
        content_hash="sha256_mock_hash_doc1",
    )
    doc2 = Document(
        source_id=src.id,
        platform="web_synth",
        text="Regional AIS transponder anomalies detected across Gulf of Finland shipping lanes.",
        author="coastal_watch",
        content_hash="sha256_mock_hash_doc2",
    )
    session.add_all([doc1, doc2])
    session.commit()

    # Evidence 1: Unattached in platform catalog
    ev1 = Evidence(
        evidence_id="EVID-000301",
        investigation_id=None,
        source_id=src.id,
        document_id=doc1.id,
        excerpt="Port of Tallinn reports automated vessel routing discrepancies",
        evidence_type="telemetry",
    )
    # Evidence 2: Unattached in platform catalog
    ev2 = Evidence(
        evidence_id="EVID-000302",
        investigation_id=None,
        source_id=src.id,
        document_id=doc2.id,
        excerpt="Regional AIS transponder anomalies detected across Gulf of Finland",
        evidence_type="sensor_log",
    )
    session.add_all([ev1, ev2])
    session.commit()

    # Investigation 1: Target investigation
    inv1 = Investigation(
        id=1,
        title="Operation Baltic Router",
        research_question="Were maritime transponders intentionally spoofed?",
        status="OPEN",
    )
    # Investigation 2: Empty baseline
    inv2 = Investigation(
        id=2,
        title="Operation Control Group",
        research_question="Baseline control inquiry.",
        status="OPEN",
    )
    session.add_all([inv1, inv2])
    session.commit()

    try:
        yield session
    finally:
        session.close()


def test_active_investigation_evidence_scope(ev_db):
    """Test 1: Investigation evidence_items only includes records explicitly linked."""
    inv = ev_db.query(Investigation).filter_by(id=1).first()
    assert len(inv.evidence_items) == 0

    all_ev = ev_db.query(Evidence).all()
    assert len(all_ev) == 2
    assert all(e.investigation_id is None for e in all_ev)


def test_attaching_existing_evidence(ev_db):
    """Test 2: Attach an existing unattached evidence record to the active investigation."""
    inv = ev_db.query(Investigation).filter_by(id=1).first()
    ev_obj, success, msg = attach_evidence_to_investigation(ev_db, inv.id, "EVID-000301", system_context=True)

    assert success is True
    assert ev_obj is not None
    assert ev_obj.evidence_id == "EVID-000301"
    assert ev_obj.investigation_id == 1

    ev_db.refresh(inv)
    assert len(inv.evidence_items) == 1
    assert inv.evidence_items[0].evidence_id == "EVID-000301"
    assert "successfully attached" in msg


def test_duplicate_attachment_prevention(ev_db):
    """Test 3: Attaching the same evidence record again is prevented and leaves count unchanged."""
    # First attachment
    _, success1, _ = attach_evidence_to_investigation(ev_db, 1, "EVID-000301", system_context=True)
    assert success1 is True

    # Duplicate attempt
    ev_total_before = ev_db.query(Evidence).count()
    ev_obj, success2, msg2 = attach_evidence_to_investigation(ev_db, 1, "EVID-000301", system_context=True)

    assert success2 is False
    assert "already attached" in msg2
    assert ev_obj.investigation_id == 1

    # Verify no new row was created in Evidence table
    ev_total_after = ev_db.query(Evidence).count()
    assert ev_total_after == ev_total_before

    # Verify relationship count remains 1
    inv = ev_db.query(Investigation).filter_by(id=1).first()
    assert len(inv.evidence_items) == 1


def test_evidence_token_preservation(ev_db):
    """Test 4: EVID token is preserved verbatim without alteration or regeneration."""
    ev_before = ev_db.query(Evidence).filter_by(evidence_id="EVID-000301").first()
    orig_token = ev_before.evidence_id
    assert orig_token == "EVID-000301"

    _, success, _ = attach_evidence_to_investigation(ev_db, 1, orig_token, system_context=True)
    assert success is True

    ev_after = ev_db.query(Evidence).filter_by(id=ev_before.id).first()
    assert ev_after.evidence_id == "EVID-000301"
    assert ev_after.evidence_id == orig_token


def test_provenance_remains_unchanged(ev_db):
    """Test 5: Provenance metadata (excerpt, document, platform, hashes) remains completely identical."""
    prov_before = get_evidence_provenance(ev_db, "EVID-000301")

    _, success, _ = attach_evidence_to_investigation(ev_db, 1, "EVID-000301", system_context=True)
    assert success is True

    prov_after = get_evidence_provenance(ev_db, "EVID-000301")

    assert prov_after["evidence_id"] == prov_before["evidence_id"]
    assert prov_after["excerpt"] == prov_before["excerpt"]
    assert prov_after["document_id"] == prov_before["document_id"]
    assert prov_after["platform"] == prov_before["platform"]
    assert prov_after["author"] == prov_before["author"]
    assert prov_after["content_hash_sha256"] == prov_before["content_hash_sha256"]
    assert prov_after["source_name"] == prov_before["source_name"]
    # Only investigation_id should reflect the new scope
    assert prov_after["investigation_id"] == 1


def test_underlying_evidence_not_duplicated(ev_db):
    """Test 6: Total records in Evidence table is strictly invariant under attachment."""
    initial_count = ev_db.query(Evidence).count()

    attach_evidence_to_investigation(ev_db, 1, "EVID-000301", system_context=True)
    assert ev_db.query(Evidence).count() == initial_count

    attach_evidence_to_investigation(ev_db, 1, "EVID-000302", system_context=True)
    assert ev_db.query(Evidence).count() == initial_count


def test_underlying_evidence_not_deleted_when_removing_association(ev_db):
    """Test 7: Removing evidence association does NOT delete the underlying Evidence record."""
    # Attach evidence
    attach_evidence_to_investigation(ev_db, 1, "EVID-000301", system_context=True)
    inv = ev_db.query(Investigation).filter_by(id=1).first()
    assert len(inv.evidence_items) == 1

    # Detach evidence
    ev_obj, detached, msg = detach_evidence_from_investigation(ev_db, 1, "EVID-000301", system_context=True)
    assert detached is True
    assert "removed from Investigation" in msg

    # Verify investigation relationship is empty
    ev_db.refresh(inv)
    assert len(inv.evidence_items) == 0

    # CRITICAL: Verify underlying Evidence record still exists in database!
    ev_record = ev_db.query(Evidence).filter_by(evidence_id="EVID-000301").first()
    assert ev_record is not None
    assert ev_record.investigation_id is None
    assert ev_record.excerpt == "Port of Tallinn reports automated vessel routing discrepancies"
    assert ev_record.document_id is not None
    assert ev_db.query(Evidence).count() == 2


def test_evidence_count_updates(ev_db):
    """Test 8: Investigation evidence count updates monotonically on attach and detach."""
    inv = ev_db.query(Investigation).filter_by(id=1).first()
    assert len(inv.evidence_items) == 0

    attach_evidence_to_investigation(ev_db, 1, "EVID-000301", system_context=True)
    ev_db.refresh(inv)
    assert len(inv.evidence_items) == 1

    attach_evidence_to_investigation(ev_db, 1, "EVID-000302", system_context=True)
    ev_db.refresh(inv)
    assert len(inv.evidence_items) == 2

    detach_evidence_from_investigation(ev_db, 1, "EVID-000301", system_context=True)
    ev_db.refresh(inv)
    assert len(inv.evidence_items) == 1

    detach_evidence_from_investigation(ev_db, 1, "EVID-000302", system_context=True)
    ev_db.refresh(inv)
    assert len(inv.evidence_items) == 0


def test_no_active_investigation_safe_state(ev_db):
    """Test 9: Invalid investigation IDs fail safely without raising unhandled errors."""
    ev_obj, success, msg = attach_evidence_to_investigation(ev_db, -999, "EVID-000301", system_context=True)
    assert success is False
    assert ev_obj is None
    assert "Target investigation #-999 not found" in msg

    ev_obj_rm, success_rm, msg_rm = detach_evidence_from_investigation(ev_db, -999, "EVID-000301", system_context=True)
    assert success_rm is False
    assert ev_obj_rm is None
    assert "Target investigation #-999 not found" in msg_rm

    # Invalid evidence ID
    _, succ_inv, msg_inv = attach_evidence_to_investigation(ev_db, 1, "EVID-NONEXISTENT", system_context=True)
    assert succ_inv is False
    assert "not found in database" in msg_inv


def test_search_available_evidence_and_empty_states(ev_db):
    """Test 10: Searching available evidence filters already-attached items and handles empty states."""
    # Initially both unattached
    all_unattached = search_available_evidence(ev_db, 1, system_context=True)
    assert len(all_unattached) == 2

    # Search with keyword
    tallinn_results = search_available_evidence(ev_db, 1, search_term="Tallinn", system_context=True)
    assert len(tallinn_results) == 1
    assert tallinn_results[0].evidence_id == "EVID-000301"

    # Search by token
    token_results = search_available_evidence(ev_db, 1, search_term="EVID-000302", system_context=True)
    assert len(token_results) == 1
    assert token_results[0].evidence_id == "EVID-000302"

    # Search with non-matching term returns empty list cleanly
    empty_results = search_available_evidence(ev_db, 1, search_term="completely_irrelevant_keyword_xyz", system_context=True)
    assert empty_results == []

    # Attach EVID-000301
    attach_evidence_to_investigation(ev_db, 1, "EVID-000301", system_context=True)

    # Now search_available_evidence excludes EVID-000301
    remaining_unattached = search_available_evidence(ev_db, 1, system_context=True)
    assert len(remaining_unattached) == 1
    assert remaining_unattached[0].evidence_id == "EVID-000302"

    # Attach remaining
    attach_evidence_to_investigation(ev_db, 1, "EVID-000302", system_context=True)
    assert search_available_evidence(ev_db, 1, system_context=True) == []


def test_analyst_controlled_attachment_only_no_ai_auto_attachment(ev_db):
    """Test 11: AI Analyst querying never automatically attaches evidence to the active investigation."""
    agent = AnalystAgent(session=ev_db, provider=MockProvider())
    inv = ev_db.query(Investigation).filter_by(id=1).first()
    assert len(inv.evidence_items) == 0

    # Agent runs an investigation-scoped question
    result = agent.answer_question("What vessel anomalies were observed?", investigation_id=1)
    assert result["success"] is True

    # Investigation evidence count must remain 0: AI does not auto-attach!
    ev_db.refresh(inv)
    assert len(inv.evidence_items) == 0


def test_no_ai_provider_routing_behavior_changes(ev_db):
    """Test 12: Gateway manifest, routing modes, and citation validation are unchanged."""
    gw = get_ai_gateway()
    manifest = gw.get_provider_manifest()
    assert len(manifest) >= 5

    # Citation validation still strictly evaluates tokens against DB
    audit = validate_citations(ev_db, "Observed fact [EVID-000301].")
    assert "EVID-000301" in audit["valid_citations"]
    assert audit["invalid_citations"] == []


def test_no_database_schema_changes_occur(ev_db):
    """Test 13: Database schema reflection confirms zero schema modifications."""
    inspector = inspect(ev_db.bind)

    inv_cols = {c["name"] for c in inspector.get_columns("investigations")}
    assert inv_cols == {"id", "title", "research_question", "created_at", "status"}

    ev_cols = {c["name"] for c in inspector.get_columns("evidence")}
    assert ev_cols == {"id", "evidence_id", "investigation_id", "source_id", "document_id", "excerpt", "evidence_type", "collected_at", "analyst_notes"}
