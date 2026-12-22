"""
Unit & Integration Tests: Investigation Workspace Reporting Integration
Covers:
1. Active investigation is correctly used by Reports
2. No active investigation produces a clear UI-safe state
3. Analyst Report uses the active investigation ID and retains the 13 canonical sections plus 6 integrity sections
4. Executive Brief uses the active investigation ID and retains 8 sections
5. Report preserves [HUMAN VALIDATED] vs [REQUIRES VALIDATION]
6. Exports use the existing serializers and match report content
7. Investigation with no evidence does not crash
8. Investigation with no findings does not crash
9. Investigation with neither evidence nor findings does not crash
10. Unvalidated AI findings remain unvalidated during and after report generation
11. Zero database migrations or schema alterations required
"""

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Source, Document, Evidence, Investigation, AnalyticFinding
from app.reporting.analyst_report import generate_analyst_report
from app.reporting.executive_summary import generate_executive_brief
from app.reporting.export import (
    export_to_markdown,
    export_to_html,
    export_to_json,
    export_findings_to_csv,
)
from app.investigations.workflow import save_synthesis_as_finding


@pytest.fixture
def reporting_db():
    """In-memory SQLite database fixture initialized with seed investigation data."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    # 1. Investigation 1: Active with mixed findings and evidence
    inv1 = Investigation(
        id=1,
        title="Operation Baltic Echo",
        research_question="What accounts amplified critical infrastructure outage narratives?",
        status="OPEN",
    )
    # 2. Investigation 2: Empty investigation (no evidence, no findings)
    inv2 = Investigation(
        id=2,
        title="Operation Empty Baseline",
        research_question="Preliminary inquiry with zero collection.",
        status="OPEN",
    )
    session.add_all([inv1, inv2])
    session.commit()

    # Evidence for Investigation 1
    ev1 = Evidence(
        evidence_id="EVID-000201",
        investigation_id=1,
        excerpt="Anomalous transmission telemetry confirmed near terminal node.",
        evidence_type="network_telemetry",
    )
    ev2 = Evidence(
        evidence_id="EVID-000202",
        investigation_id=1,
        excerpt="Synchronized message reposting across 14 dummy profiles.",
        evidence_type="text_excerpt",
    )
    session.add_all([ev1, ev2])
    session.commit()

    # Finding 1: Human-validated finding
    f_val = AnalyticFinding(
        investigation_id=1,
        finding="Observable transmission telemetry correlates with scheduled maintenance window.",
        confidence="High",
        methodology="Human analyst correlation check",
        analyst_validated=True,
    )
    f_val.set_evidence_ids(["EVID-000201"])

    # Finding 2: Unvalidated draft AI finding
    f_unval = AnalyticFinding(
        investigation_id=1,
        finding="Synchronized reposting patterns suggest automated syndication [EVID-000202].",
        confidence="Moderate",
        methodology="AI-assisted synthesis (requires human review)",
        analyst_validated=False,
    )
    f_unval.set_evidence_ids(["EVID-000202"])

    session.add_all([f_val, f_unval])
    session.commit()

    try:
        yield session
    finally:
        session.close()


def test_reports_use_active_investigation_id(reporting_db):
    """Test 1: Reports are strictly scoped to the active investigation ID."""
    active_inv_id = 1
    analyst_rep = generate_analyst_report(reporting_db, active_inv_id, system_context=True)
    assert analyst_rep["investigation_id"] == 1
    assert analyst_rep["title"] == "Operation Baltic Echo"

    exec_brief = generate_executive_brief(reporting_db, active_inv_id, system_context=True)
    assert exec_brief["investigation_id"] == 1
    assert exec_brief["title"] == "Operation Baltic Echo"


def test_no_active_investigation_produces_ui_safe_state(reporting_db):
    """Test 2: Simulating no active investigation produces a safe state without report generation."""
    session_state = {"active_investigation_id": None}
    active_inv = (
        reporting_db.query(Investigation)
        .filter_by(id=session_state["active_investigation_id"])
        .first()
        if session_state["active_investigation_id"]
        else None
    )

    assert active_inv is None
    # Report generator must raise ValueError if called with invalid/none ID
    with pytest.raises(ValueError):
        generate_analyst_report(reporting_db, -1, system_context=True)


def test_analyst_report_preserves_canonical_and_integrity_sections(reporting_db):
    """Test 3: Analyst Report preserves all 13 canonical sections plus the 6 evidence-linked integrity sections."""
    report = generate_analyst_report(reporting_db, 1, system_context=True)

    expected_sections = [
        "1. Research Question",
        "2. Scope",
        "3. Collection",
        "4. Methodology",
        "5. Key Findings",
        "6. Narrative Analysis",
        "7. Network Analysis",
        "8. Propagation Analysis",
        "9. Evidence",
        "10. Alternative Explanations",
        "11. Confidence",
        "12. Limitations",
        "13. Further Research",
        "14. Claims and Verification",
        "15. Framing Observations",
        "16. Cross-Language Relationships",
        "17. Provenance and Narrative Origin",
        "18. Attribution Assessment",
        "19. Audience, Distribution and Effects",
    ]

    assert len(report["sections"]) == 19
    for sec in expected_sections:
        assert sec in report["sections"]

    # Research question matches database
    assert "What accounts amplified critical infrastructure outage narratives?" in report["sections"]["1. Research Question"]
    # Evidence IDs preserved
    assert "EVID-000201" in report["markdown"]


def test_executive_brief_preserves_8_sections_and_active_id(reporting_db):
    """Test 4: Executive Brief preserves all 8 canonical sections and investigation data."""
    brief = generate_executive_brief(reporting_db, 1, system_context=True)

    expected_sections = [
        "Executive Summary",
        "Key Findings",
        "What Changed",
        "Why It Matters",
        "Evidence",
        "Confidence",
        "Known Limitations",
        "Questions for Further Investigation",
    ]

    assert len(brief["sections"]) == 8
    for sec in expected_sections:
        assert sec in brief["sections"]

    assert "Operation Baltic Echo" in brief["title"]
    assert "EVID-000201" in brief["markdown"]


def test_report_preserves_human_validated_vs_requires_validation(reporting_db):
    """Test 5: Analyst report strictly distinguishes [HUMAN VALIDATED] from [REQUIRES VALIDATION]."""
    report = generate_analyst_report(reporting_db, 1, system_context=True)
    key_findings_text = report["sections"]["5. Key Findings"]

    # Finding 1 is validated
    assert "[HUMAN VALIDATED]" in key_findings_text
    assert "scheduled maintenance window" in key_findings_text

    # Finding 2 is unvalidated AI draft
    assert "[REQUIRES VALIDATION]" in key_findings_text
    assert "automated syndication" in key_findings_text


def test_unvalidated_ai_findings_remain_unvalidated_during_reporting(reporting_db):
    """Test 6: Generating reports never mutates analyst_validated state or confidence."""
    # Find draft finding before reporting
    f_before = reporting_db.query(AnalyticFinding).filter_by(analyst_validated=False).first()
    assert f_before is not None
    assert f_before.analyst_validated is False
    assert f_before.confidence == "Moderate"

    # Generate both reports
    _ = generate_analyst_report(reporting_db, 1, system_context=True)
    _ = generate_executive_brief(reporting_db, 1, system_context=True)

    # Re-query finding
    reporting_db.refresh(f_before)
    assert f_before.analyst_validated is False
    assert f_before.confidence == "Moderate"


def test_exports_use_existing_serializers_with_active_report(reporting_db):
    """Test 7: Export functions serialize active report to Markdown, HTML, JSON, and CSV."""
    report = generate_analyst_report(reporting_db, 1, system_context=True)

    # 1. Markdown
    md = export_to_markdown(report)
    assert "# Intelligence Analyst Report: Operation Baltic Echo" in md
    assert "## 1. Research Question" in md
    assert "[HUMAN VALIDATED]" in md
    assert "[REQUIRES VALIDATION]" in md

    # 2. HTML
    html = export_to_html(report)
    assert "<!DOCTYPE html>" in html
    assert "Operation Baltic Echo" in html
    assert "<h2>5. Key Findings</h2>" in html

    # 3. JSON
    js = export_to_json(report)
    assert '"investigation_id": 1' in js
    assert '"title": "Operation Baltic Echo"' in js
    assert '"1. Research Question"' in js

    # 4. CSV findings
    inv = reporting_db.query(Investigation).filter_by(id=1).first()
    findings_data = [
        {
            "id": f.id,
            "investigation_id": 1,
            "finding": f.finding,
            "confidence": f.confidence,
            "evidence_ids": f.get_evidence_ids(),
            "analyst_validated": f.analyst_validated,
        }
        for f in inv.findings
    ]
    csv_str = export_findings_to_csv(findings_data)
    assert "id,investigation_id,finding,confidence,evidence_ids,analyst_validated" in csv_str
    assert "EVID-000201" in csv_str
    assert "True" in csv_str
    assert "False" in csv_str


def test_empty_investigation_no_evidence_does_not_crash(reporting_db):
    """Test 8: Investigation with findings but no evidence generates reports without crashing."""
    inv_no_ev = Investigation(
        id=3,
        title="Operation No Evidence",
        research_question="Inquiry with findings but no primary evidence items.",
        status="OPEN",
    )
    reporting_db.add(inv_no_ev)
    reporting_db.commit()

    f = AnalyticFinding(
        investigation_id=3,
        finding="Uncorroborated assertion without attached tokens.",
        confidence="Low",
        analyst_validated=False,
    )
    reporting_db.add(f)
    reporting_db.commit()

    report = generate_analyst_report(reporting_db, 3, system_context=True)
    assert report["title"] == "Operation No Evidence"
    assert "No evidence attached to investigation yet" in report["sections"]["9. Evidence"]

    brief = generate_executive_brief(reporting_db, 3, system_context=True)
    assert brief["title"] == "Operation No Evidence"


def test_empty_investigation_no_findings_does_not_crash(reporting_db):
    """Test 9: Investigation with evidence but no findings generates reports without crashing."""
    inv_no_findings = Investigation(
        id=4,
        title="Operation No Findings",
        research_question="Inquiry with raw evidence but zero findings.",
        status="OPEN",
    )
    reporting_db.add(inv_no_findings)
    reporting_db.commit()

    ev = Evidence(
        evidence_id="EVID-000205",
        investigation_id=4,
        excerpt="Raw telemetry excerpt awaiting analysis.",
        evidence_type="telemetry",
    )
    reporting_db.add(ev)
    reporting_db.commit()

    report = generate_analyst_report(reporting_db, 4, system_context=True)
    assert "preliminary findings pending analyst sign-off" in report["sections"]["5. Key Findings"]

    brief = generate_executive_brief(reporting_db, 4, system_context=True)
    assert brief["title"] == "Operation No Findings"


def test_empty_investigation_no_evidence_and_no_findings_does_not_crash(reporting_db):
    """Test 10: Investigation with neither evidence nor findings generates reports and exports safely."""
    # inv2 was seeded with 0 evidence and 0 findings
    report = generate_analyst_report(reporting_db, 2, system_context=True)
    assert report["title"] == "Operation Empty Baseline"
    assert len(report["sections"]) == 19

    brief = generate_executive_brief(reporting_db, 2, system_context=True)
    assert brief["title"] == "Operation Empty Baseline"
    assert len(brief["sections"]) == 8

    # Exports must not crash
    md = export_to_markdown(report)
    assert "Operation Empty Baseline" in md
    html = export_to_html(report)
    assert "<!DOCTYPE html>" in html
    js = export_to_json(report)
    assert '"investigation_id": 2' in js
    csv_str = export_findings_to_csv([])
    assert "id,investigation_id,finding,confidence,evidence_ids,analyst_validated" in csv_str


def test_no_database_schema_changes_occur(reporting_db):
    """Test 11: Schema remains identical to original design without any alterations or migrations."""
    inspector = inspect(reporting_db.bind)

    inv_cols = {c["name"] for c in inspector.get_columns("investigations")}
    assert inv_cols == {"id", "title", "research_question", "created_at", "status"}

    finding_cols = {c["name"] for c in inspector.get_columns("analytic_findings")}
    assert finding_cols == {"id", "investigation_id", "finding", "evidence_ids_json", "confidence", "methodology", "analyst_validated", "created_at"}

    ev_cols = {c["name"] for c in inspector.get_columns("evidence")}
    assert ev_cols == {"id", "evidence_id", "investigation_id", "source_id", "document_id", "excerpt", "evidence_type", "collected_at", "analyst_notes"}
