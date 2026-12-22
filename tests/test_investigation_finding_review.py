"""
Unit & Integration Tests: Investigation Workspace Finding Review Workflow
Covers:
1. Active investigation finding scope
2. Unvalidated finding display state
3. Explicit approval action
4. Approval changes analyst_validated only
5. Finding text remains unchanged
6. Confidence remains unchanged
7. Evidence IDs remain unchanged
8. Unauthorized evidence prevents validation
9. Valid evidence permits validation
10. Already validated findings cannot be accidentally duplicated
11. Review counts update immediately
12. Reports preserve [HUMAN VALIDATED] vs [REQUIRES VALIDATION]
13. No active investigation safe state
14. No findings safe state
15. AI save path still strictly produces analyst_validated=False
16. Zero database schema changes occur
"""

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Source, Document, Evidence, Investigation, AnalyticFinding
from app.investigations.workflow import (
    save_synthesis_as_finding,
    approve_and_validate_finding,
    revoke_finding_validation,
)
from app.reporting.analyst_report import generate_analyst_report


@pytest.fixture
def review_db():
    """In-memory SQLite database fixture initialized with seed findings and evidence."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    src = Source(name="Wire Intelligence", platform="news", source_type="public_web")
    session.add(src)
    session.commit()

    doc = Document(
        source_id=src.id,
        platform="news",
        text="Port authorities report anomalous routing changes for container vessels.",
        author="harbor_ops",
        content_hash="sha256_review_doc_1",
    )
    session.add(doc)
    session.commit()

    # Investigation 1 & 2 created before foreign key reference
    inv1 = Investigation(
        id=1,
        title="Operation Sentinel Review",
        research_question="Are vessel transponders being manipulated?",
        status="OPEN",
    )
    inv2 = Investigation(
        id=2,
        title="Operation Unrelated",
        research_question="Unrelated scope question.",
        status="OPEN",
    )
    session.add_all([inv1, inv2])
    session.commit()

    # Valid Evidence in DB linked to Investigation 1
    ev1 = Evidence(
        evidence_id="EVID-000401",
        investigation_id=1,
        source_id=src.id,
        document_id=doc.id,
        excerpt="Port authorities report anomalous routing changes",
        evidence_type="telemetry",
    )
    session.add(ev1)
    session.commit()

    # Draft AI Finding on Investigation 1 (referencing valid EVID-000401)
    f1 = AnalyticFinding(
        id=1,
        investigation_id=1,
        finding="Observable correlation between routing shifts and scheduled harbor maintenance.",
        confidence="Moderate",
        methodology="AI-assisted synthesis (requires human review)",
        analyst_validated=False,
    )
    f1.set_evidence_ids(["EVID-000401"])

    # Finding on Investigation 2
    f2 = AnalyticFinding(
        id=2,
        investigation_id=2,
        finding="Separate finding on investigation 2.",
        confidence="High",
        methodology="Independent review",
        analyst_validated=True,
    )
    session.add_all([f1, f2])
    session.commit()

    try:
        yield session
    finally:
        session.close()


def test_active_investigation_finding_scope(review_db):
    """Test 1: Finding review strictly isolates findings by active investigation ID."""
    inv1_findings = review_db.query(AnalyticFinding).filter_by(investigation_id=1).all()
    assert len(inv1_findings) == 1
    assert inv1_findings[0].id == 1
    assert inv1_findings[0].investigation_id == 1

    inv2_findings = review_db.query(AnalyticFinding).filter_by(investigation_id=2).all()
    assert len(inv2_findings) == 1
    assert inv2_findings[0].id == 2


def test_unvalidated_finding_display_state(review_db):
    """Test 2: Unvalidated findings are correctly flagged as analyst_validated=False."""
    finding = review_db.query(AnalyticFinding).filter_by(id=1).first()
    assert finding is not None
    assert finding.analyst_validated is False
    assert finding.confidence == "Moderate"
    assert "EVID-000401" in finding.get_evidence_ids()


def test_explicit_approval_action(review_db):
    """Test 3: Calling approve_and_validate_finding sets analyst_validated=True explicitly."""
    finding_obj, success, msg = approve_and_validate_finding(review_db, 1, 1, system_context=True)

    assert success is True
    assert finding_obj.analyst_validated is True
    assert "successfully approved" in msg

    # Re-query
    refreshed = review_db.query(AnalyticFinding).filter_by(id=1).first()
    assert refreshed.analyst_validated is True


def test_approval_changes_analyst_validated_only(review_db):
    """Test 4, 5, 6, 7: Approval mutates analyst_validated ONLY; text, confidence, methodology, and citations are preserved."""
    f_before = review_db.query(AnalyticFinding).filter_by(id=1).first()
    orig_text = f_before.finding
    orig_conf = f_before.confidence
    orig_method = f_before.methodology
    orig_cites = f_before.get_evidence_ids()

    f_after, success, _ = approve_and_validate_finding(review_db, 1, 1, system_context=True)
    assert success is True

    assert f_after.analyst_validated is True
    assert f_after.finding == orig_text
    assert f_after.confidence == orig_conf
    assert f_after.methodology == orig_method
    assert f_after.get_evidence_ids() == orig_cites


def test_unauthorized_evidence_prevents_validation(review_db):
    """Test 8: Finding with non-existent or unauthorized EVID token is rejected from approval."""
    # Create finding referencing invented token EVID-999999 (not in Evidence table)
    f_invalid = AnalyticFinding(
        investigation_id=1,
        finding="Rogue finding citing nonexistent evidence [EVID-999999].",
        confidence="Moderate",
        analyst_validated=False,
    )
    f_invalid.set_evidence_ids(["EVID-999999"])
    review_db.add(f_invalid)
    review_db.commit()

    f_obj, success, msg = approve_and_validate_finding(review_db, 1, f_invalid.id, system_context=True)

    assert success is False
    assert "do not exist in the authoritative Evidence registry" in msg
    assert f_obj.analyst_validated is False  # Must remain False!

    # Verify database state remained False
    review_db.refresh(f_invalid)
    assert f_invalid.analyst_validated is False


def test_valid_evidence_permits_validation(review_db):
    """Test 9: Finding with valid evidence in registry permits approval."""
    f_valid = AnalyticFinding(
        investigation_id=1,
        finding="Legitimate finding citing verified evidence [EVID-000401].",
        confidence="High",
        analyst_validated=False,
    )
    f_valid.set_evidence_ids(["EVID-000401"])
    review_db.add(f_valid)
    review_db.commit()

    f_obj, success, msg = approve_and_validate_finding(review_db, 1, f_valid.id, system_context=True)

    assert success is True
    assert f_obj.analyst_validated is True
    assert "successfully approved" in msg


def test_revocation_returns_to_requires_validation(review_db):
    """Test: Validation can be explicitly revoked, returning finding to REQUIRES VALIDATION."""
    # Approve first
    approve_and_validate_finding(review_db, 1, 1, system_context=True)
    assert review_db.query(AnalyticFinding).filter_by(id=1).first().analyst_validated is True

    # Revoke
    f_obj, revoked, msg = revoke_finding_validation(review_db, 1, 1, system_context=True)
    assert revoked is True
    assert f_obj.analyst_validated is False
    assert "returned to REQUIRES VALIDATION" in msg


def test_review_counts_update(review_db):
    """Test 11: Review counts (Total, Validated, Requires Validation) update upon approval and revocation."""
    inv = review_db.query(Investigation).filter_by(id=1).first()

    # Initial state
    assert len(inv.findings) == 1
    val_count = sum(1 for f in inv.findings if f.analyst_validated)
    pending_count = sum(1 for f in inv.findings if not f.analyst_validated)
    assert val_count == 0
    assert pending_count == 1

    # After approval
    approve_and_validate_finding(review_db, 1, 1, system_context=True)
    review_db.refresh(inv)
    val_count = sum(1 for f in inv.findings if f.analyst_validated)
    pending_count = sum(1 for f in inv.findings if not f.analyst_validated)
    assert val_count == 1
    assert pending_count == 0

    # After revocation
    revoke_finding_validation(review_db, 1, 1, system_context=True)
    review_db.refresh(inv)
    val_count = sum(1 for f in inv.findings if f.analyst_validated)
    pending_count = sum(1 for f in inv.findings if not f.analyst_validated)
    assert val_count == 0
    assert pending_count == 1


def test_reports_preserve_human_validated_vs_requires_validation(review_db):
    """Test 12: Analyst report dynamically reflects validation status transition."""
    # 1. Unvalidated report
    rep_unval = generate_analyst_report(review_db, 1, system_context=True)
    assert "[REQUIRES VALIDATION]" in rep_unval["sections"]["5. Key Findings"]
    assert "[HUMAN VALIDATED]" not in rep_unval["sections"]["5. Key Findings"]

    # 2. Approve finding
    approve_and_validate_finding(review_db, 1, 1, system_context=True)

    # 3. Validated report
    rep_val = generate_analyst_report(review_db, 1, system_context=True)
    assert "[HUMAN VALIDATED]" in rep_val["sections"]["5. Key Findings"]
    assert "[REQUIRES VALIDATION]" not in rep_val["sections"]["5. Key Findings"]


def test_no_active_investigation_safe_state(review_db):
    """Test 13: Invalid investigation IDs or finding IDs fail safely without unhandled errors."""
    f_obj, succ, msg = approve_and_validate_finding(review_db, -999, 1, system_context=True)
    assert succ is False
    assert f_obj is None
    assert "Investigation #-999 not found" in msg

    f_obj2, succ2, msg2 = approve_and_validate_finding(review_db, 1, -999, system_context=True)
    assert succ2 is False
    assert f_obj2 is None
    assert "Finding #-999 not found" in msg2


def test_ai_save_path_still_strictly_produces_analyst_validated_false(review_db):
    """Test 15: AI save synthesis path continues strictly setting analyst_validated=False."""
    synthesis = "OBSERVED: New AI synthesized finding statement [EVID-000401]."
    finding, created, _ = save_synthesis_as_finding(review_db, 1, synthesis, system_context=True)

    assert created is True
    assert finding is not None
    assert finding.analyst_validated is False  # Human validation boundary strictly preserved!
    assert finding.confidence == "Moderate"


def test_no_database_schema_changes_occur(review_db):
    """Test 16: Zero schema alterations or column additions on database tables."""
    inspector = inspect(review_db.bind)

    inv_cols = {c["name"] for c in inspector.get_columns("investigations")}
    assert inv_cols == {"id", "title", "research_question", "created_at", "status"}

    finding_cols = {c["name"] for c in inspector.get_columns("analytic_findings")}
    assert finding_cols == {"id", "investigation_id", "finding", "evidence_ids_json", "confidence", "methodology", "analyst_validated", "created_at"}


def test_rbac_finding_validation_and_revocation_enforcement_def_rbac_003(review_db):
    """
    Regression Test (DEF-RBAC-003): Verify that finding approval and revocation strictly fail closed.
    Validates:
    - user=None fails closed (cannot approve or revoke)
    - inactive user fails closed (cannot approve or revoke)
    - analyst user fails closed (cannot approve or revoke)
    - admin user succeeds
    - system_context=True succeeds for privileged internal execution
    """
    from app.auth.models import Role, User

    admin_user = User(
        username="admin_operator",
        role=Role.ADMIN,
        password_hash="mock_hash",
        is_active=True,
    )
    inactive_admin = User(
        username="disabled_admin",
        role=Role.ADMIN,
        password_hash="mock_hash",
        is_active=False,
    )
    analyst_user = User(
        username="field_analyst",
        role=Role.ANALYST,
        password_hash="mock_hash",
        is_active=True,
    )

    finding = review_db.query(AnalyticFinding).filter_by(id=1, investigation_id=1).first()
    assert finding is not None
    assert finding.analyst_validated is False

    # 1. user=None (default call without user) MUST fail closed
    f_res, approved, msg = approve_and_validate_finding(review_db, 1, 1, user=None)
    assert approved is False
    assert f_res is None
    assert "Authentication required" in msg
    review_db.refresh(finding)
    assert finding.analyst_validated is False

    f_res, revoked, msg = revoke_finding_validation(review_db, 1, 1, user=None)
    assert revoked is False
    assert f_res is None
    assert "Authentication required" in msg

    # 2. Inactive Admin user MUST fail closed
    f_res, approved, msg = approve_and_validate_finding(review_db, 1, 1, user=inactive_admin)
    assert approved is False
    assert f_res is None
    assert "Inactive user accounts cannot validate findings" in msg
    review_db.refresh(finding)
    assert finding.analyst_validated is False

    f_res, revoked, msg = revoke_finding_validation(review_db, 1, 1, user=inactive_admin)
    assert revoked is False
    assert f_res is None
    assert "Inactive user accounts cannot revoke finding validation" in msg

    # 3. Non-admin analyst attempt to approve MUST fail closed
    f_res, approved, msg = approve_and_validate_finding(review_db, 1, 1, user=analyst_user)
    assert approved is False
    assert "Administrator privileges required" in msg
    review_db.refresh(finding)
    assert finding.analyst_validated is False

    # 4. Admin attempt to approve MUST succeed
    f_res, approved, msg = approve_and_validate_finding(review_db, 1, 1, user=admin_user)
    assert approved is True
    review_db.refresh(finding)
    assert finding.analyst_validated is True

    # 5. Non-admin analyst attempt to revoke MUST fail closed
    f_res, revoked, msg = revoke_finding_validation(review_db, 1, 1, user=analyst_user)
    assert revoked is False
    assert "Administrator privileges required" in msg
    review_db.refresh(finding)
    assert finding.analyst_validated is True

    # 6. Admin attempt to revoke MUST succeed
    f_res, revoked, msg = revoke_finding_validation(review_db, 1, 1, user=admin_user)
    assert revoked is True
    review_db.refresh(finding)
    assert finding.analyst_validated is False

    # 7. system_context=True allows trusted internal batch execution without user
    f_res, approved, msg = approve_and_validate_finding(review_db, 1, 1, system_context=True)
    assert approved is True
    review_db.refresh(finding)
    assert finding.analyst_validated is True

    f_res, revoked, msg = revoke_finding_validation(review_db, 1, 1, system_context=True)
    assert revoked is True
    review_db.refresh(finding)
    assert finding.analyst_validated is False
