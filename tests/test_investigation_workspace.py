"""
Unit & Integration Tests: Analyst Investigation Workspace Increment
Covers:
1. Active investigation state selection and clearing.
2. Investigation-scoped context building.
3. AI Analyst receiving investigation_id vs None.
4. Saving AI synthesis as draft finding.
5. Citations correctly extracted and linked to the finding.
6. Unverified/invented citations rejected from finding evidence list.
7. analyst_validated=False strictly enforced.
8. Conservative confidence rating set.
9. Duplicate finding protection.
10. Investigation view reflects active investigation.
11. Finding appears in investigation findings list.
12. Zero database migrations or schema alterations required.
"""

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Source, Document, Evidence, Investigation, AnalyticFinding
from app.investigations.workflow import save_synthesis_as_finding
from app.ai.context_builder import AnalyticalContextBuilder
from app.ai.analyst_agent import AnalystAgent
from app.ai.mock import MockProvider
from app.core.security import compute_sha256


@pytest.fixture
def ws_db():
    """In-memory SQLite database fixture initialized with schema and seed investigation data."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    # Seed Source & Document
    src = Source(name="Maritime Wire", platform="news_synth", source_type="news")
    session.add(src)
    session.commit()

    doc = Document(
        source_id=src.id,
        text="Port of Rotterdam experiencing container congestion and labor disputes.",
        author="maritime_desk",
        platform="news_synth",
        content_hash=compute_sha256("ws_doc_1"),
    )
    session.add(doc)
    session.commit()

    # Seed verified Evidence tokens
    ev1 = Evidence(
        evidence_id="EVID-000101",
        document_id=doc.id,
        source_id=src.id,
        excerpt="Port of Rotterdam experiencing container congestion",
        evidence_type="text_excerpt",
    )
    ev2 = Evidence(
        evidence_id="EVID-000102",
        document_id=doc.id,
        source_id=src.id,
        excerpt="labor disputes in logistics sector",
        evidence_type="text_excerpt",
    )
    session.add_all([ev1, ev2])
    session.commit()

    # Seed Investigations
    inv1 = Investigation(
        id=1,
        title="Operation Maritime Echo",
        research_question="Are regional channels amplifying port congestion rumors?",
        status="OPEN",
    )
    inv2 = Investigation(
        id=2,
        title="Supply Chain Cyber Probe",
        research_question="Were logistics IT systems compromised during disruption?",
        status="IN_PROGRESS",
    )
    session.add_all([inv1, inv2])
    session.commit()

    # Seed an existing finding in Investigation 2
    f_other = AnalyticFinding(
        investigation_id=2,
        finding="Preliminary log inspection shows no unauthorized network intrusion.",
        confidence="Moderate",
        methodology="Automated log parser",
        analyst_validated=True,
    )
    f_other.set_evidence_ids(["EVID-000102"])
    session.add(f_other)
    session.commit()

    try:
        yield session
    finally:
        session.close()


def test_active_investigation_state_selection_and_clearing(ws_db):
    """Test 1: Active investigation state selection, retrieval, and clearing."""
    mock_session_state = {"active_investigation_id": None}

    # Selection
    mock_session_state["active_investigation_id"] = 1
    assert mock_session_state["active_investigation_id"] == 1

    inv = ws_db.query(Investigation).filter_by(id=mock_session_state["active_investigation_id"]).first()
    assert inv is not None
    assert inv.title == "Operation Maritime Echo"

    # Switching
    mock_session_state["active_investigation_id"] = 2
    assert mock_session_state["active_investigation_id"] == 2
    inv2 = ws_db.query(Investigation).filter_by(id=mock_session_state["active_investigation_id"]).first()
    assert inv2.title == "Supply Chain Cyber Probe"

    # Clearing
    mock_session_state["active_investigation_id"] = None
    assert mock_session_state["active_investigation_id"] is None


def test_investigation_scoped_context_building(ws_db):
    """Test 2: Analytical context builder filters existing findings by active investigation_id."""
    builder = AnalyticalContextBuilder(session=ws_db)

    # Scoped to Investigation 1 (which currently has 0 findings)
    ctx_scoped_1 = builder.build_context("port congestion", investigation_id=1)
    assert len(ctx_scoped_1["existing_findings"]) == 0

    # Scoped to Investigation 2 (which has 1 finding)
    ctx_scoped_2 = builder.build_context("network intrusion", investigation_id=2)
    assert len(ctx_scoped_2["existing_findings"]) == 1
    assert "log inspection" in ctx_scoped_2["existing_findings"][0]["finding"]

    # Unscoped query (investigation_id=None) returns findings across investigations
    ctx_unscoped = builder.build_context("log inspection", investigation_id=None)
    assert len(ctx_unscoped["existing_findings"]) >= 1


def test_ai_analyst_receives_investigation_id_vs_none(ws_db, monkeypatch):
    """Test 3: AnalystAgent.answer_question propagates investigation_id to context builder."""
    agent = AnalystAgent(session=ws_db, provider=MockProvider())

    captured_inv_ids = []
    original_build_context = agent.context_builder.build_context

    def spy_build_context(query, investigation_id=None, **kwargs):
        captured_inv_ids.append(investigation_id)
        return original_build_context(query, investigation_id=investigation_id, **kwargs)

    monkeypatch.setattr(agent.context_builder, "build_context", spy_build_context)

    # Call with active investigation ID
    res_scoped = agent.answer_question("Evaluate port disruption", investigation_id=1)
    assert res_scoped["success"] is True
    assert captured_inv_ids[-1] == 1

    # Call unscoped (investigation_id=None)
    res_unscoped = agent.answer_question("Evaluate port disruption", investigation_id=None)
    assert res_unscoped["success"] is True
    assert captured_inv_ids[-1] is None


def test_saving_ai_synthesis_as_draft_finding(ws_db):
    """Test 4: Save AI synthesis as draft finding creates record linked to investigation."""
    synthesis = "OBSERVED: Container throughput dropped 40% across terminal sectors [EVID-000101]."

    finding, created, msg = save_synthesis_as_finding(
        session=ws_db,
        investigation_id=1,
        synthesis=synthesis, system_context=True,
    )

    assert created is True
    assert finding is not None
    assert finding.id is not None
    assert finding.investigation_id == 1
    assert finding.finding == synthesis
    assert "Finding saved for analyst review" in msg


def test_citations_extracted_and_linked_to_finding(ws_db):
    """Test 5: Verified citations in synthesis are extracted and linked via set_evidence_ids."""
    synthesis = "OBSERVED: Congestion confirmed at port [EVID-000101] and labor unrest noted [EVID-000102]."

    finding, created, _ = save_synthesis_as_finding(
        session=ws_db,
        investigation_id=1,
        synthesis=synthesis, system_context=True,
    )

    assert created is True
    linked_tokens = finding.get_evidence_ids()
    assert "EVID-000101" in linked_tokens
    assert "EVID-000102" in linked_tokens
    assert len(linked_tokens) == 2


def test_unverified_invented_citations_rejected_from_finding(ws_db):
    """Test 6: Authoritative citation firewall rejects unverified/invented citations from finding."""
    # EVID-000101 is valid in DB, EVID-999999 is fabricated/invented
    synthesis = "OBSERVED: Valid fact [EVID-000101]. INTERPRETED: Rogue statement [EVID-999999]."

    finding, created, _ = save_synthesis_as_finding(
        session=ws_db,
        investigation_id=1,
        synthesis=synthesis, system_context=True,
    )

    assert created is True
    linked_tokens = finding.get_evidence_ids()
    assert "EVID-000101" in linked_tokens
    assert "EVID-999999" not in linked_tokens  # Must be strictly rejected
    assert len(linked_tokens) == 1

    # Entirely invented tokens
    fake_synthesis = "INTERPRETED: Unsubstantiated claims [EVID-777777] and [EVID-888888]."
    f_fake, created_fake, _ = save_synthesis_as_finding(
        session=ws_db,
        investigation_id=1,
        synthesis=fake_synthesis, system_context=True,
    )
    assert created_fake is True
    assert f_fake.get_evidence_ids() == []


def test_analyst_validated_false_strictly_enforced(ws_db):
    """Test 7: Draft findings strictly enforce analyst_validated=False human boundary."""
    synthesis = "OBSERVED: Highly confident synthesis [EVID-000101]."

    finding, created, _ = save_synthesis_as_finding(
        session=ws_db,
        investigation_id=1,
        synthesis=synthesis, system_context=True,
    )

    assert finding.analyst_validated is False

    # Simulate human analyst explicit review & approval in Investigation View
    finding.analyst_validated = True
    ws_db.commit()
    ws_db.refresh(finding)
    assert finding.analyst_validated is True


def test_conservative_confidence_rating_set(ws_db):
    """Test 8: Default confidence is conservative ('Moderate') and methodology discloses AI review."""
    synthesis = "OBSERVED: Normal cargo traffic patterns resumed."

    finding, _, _ = save_synthesis_as_finding(
        session=ws_db,
        investigation_id=1,
        synthesis=synthesis, system_context=True,
    )

    assert finding.confidence == "Moderate"
    assert "AI-assisted synthesis (requires human review)" in finding.methodology


def test_duplicate_finding_protection(ws_db):
    """Test 9: Prevent duplicate finding creation when identical synthesis is submitted."""
    synthesis = "OBSERVED: Repeated analysis of vessel congestion [EVID-000101]."

    # First save
    finding1, created1, msg1 = save_synthesis_as_finding(
        session=ws_db,
        investigation_id=1,
        synthesis=synthesis, system_context=True,
    )
    assert created1 is True
    assert finding1 is not None

    # Duplicate save attempt on same investigation
    finding2, created2, msg2 = save_synthesis_as_finding(
        session=ws_db,
        investigation_id=1,
        synthesis=synthesis, system_context=True,
    )
    assert created2 is False
    assert finding2.id == finding1.id
    assert "already recorded" in msg2

    # Verify database count in investigation 1
    findings_count = ws_db.query(AnalyticFinding).filter_by(investigation_id=1).count()
    assert findings_count == 1


def test_investigation_view_reflects_active_investigation(ws_db):
    """Test 10: Investigation selector accurately synchronizes with active investigation."""
    all_invs = ws_db.query(Investigation).order_by(Investigation.id.asc()).all()
    id_list = [inv.id for inv in all_invs]
    assert 1 in id_list
    assert 2 in id_list

    # Simulated Streamlit state sync logic
    active_id = 2
    default_idx = id_list.index(active_id) if active_id in id_list else 0
    assert default_idx == 1

    selected_inv = ws_db.query(Investigation).filter_by(id=id_list[default_idx]).first()
    assert selected_inv.id == 2
    assert selected_inv.title == "Supply Chain Cyber Probe"


def test_finding_appears_in_investigation_findings_list(ws_db):
    """Test 11: Saved finding immediately populates in target investigation relationship."""
    inv = ws_db.query(Investigation).filter_by(id=1).first()
    initial_findings_count = len(inv.findings)

    synthesis = "OBSERVED: Verified freight backlog [EVID-000101]."
    new_finding, created, _ = save_synthesis_as_finding(
        session=ws_db,
        investigation_id=1,
        synthesis=synthesis, system_context=True,
    )
    assert created is True

    # Refresh investigation
    ws_db.refresh(inv)
    assert len(inv.findings) == initial_findings_count + 1
    assert any(f.id == new_finding.id for f in inv.findings)
    assert any(f.finding == synthesis for f in inv.findings)


def test_zero_database_migrations_or_schema_alterations_required(ws_db):
    """Test 12: Verify all required workspace fields exist on existing models with zero migrations."""
    inspector = inspect(ws_db.bind)

    # 1. Investigations table
    inv_cols = {c["name"]: c for c in inspector.get_columns("investigations")}
    assert "id" in inv_cols
    assert "title" in inv_cols
    assert "research_question" in inv_cols
    assert "status" in inv_cols
    assert "created_at" in inv_cols

    # 2. Analytic findings table
    finding_cols = {c["name"]: c for c in inspector.get_columns("analytic_findings")}
    assert "id" in finding_cols
    assert "investigation_id" in finding_cols
    assert "finding" in finding_cols
    assert "evidence_ids_json" in finding_cols
    assert "confidence" in finding_cols
    assert "methodology" in finding_cols
    assert "analyst_validated" in finding_cols
    assert "created_at" in finding_cols

    # 3. Evidence table
    ev_cols = {c["name"]: c for c in inspector.get_columns("evidence")}
    assert "id" in ev_cols
    assert "evidence_id" in ev_cols
    assert "investigation_id" in ev_cols
    assert "document_id" in ev_cols
    assert "excerpt" in ev_cols
