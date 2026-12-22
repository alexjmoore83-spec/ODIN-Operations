"""Tests for Stage 9: Reporting and Export Modules."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Investigation, AnalyticFinding, Evidence
from app.reporting.analyst_report import generate_analyst_report
from app.reporting.executive_summary import generate_executive_brief
from app.reporting.export import export_to_markdown, export_to_html, export_to_json, export_findings_to_csv


@pytest.fixture
def report_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    inv = Investigation(
        title="Operation Baltic Drift",
        research_question="What entities and narratives emerged around the underwater cable incident?",
        status="OPEN",
    )
    session.add(inv)
    session.commit()

    ev = Evidence(
        evidence_id="EVID-000101",
        investigation_id=inv.id,
        excerpt="Anomalous anchor dragging pattern detected at point X.",
        evidence_type="telemetry",
    )
    session.add(ev)
    session.commit()

    finding = AnalyticFinding(
        investigation_id=inv.id,
        finding="Observable correlation between maritime route deviation and cable disruption.",
        confidence="Moderate",
        analyst_validated=True,
    )
    finding.set_evidence_ids(["EVID-000101"])
    session.add(finding)
    session.commit()

    try:
        yield session, inv.id
    finally:
        session.close()


def test_analyst_report_19_sections(report_db):
    session, inv_id = report_db
    report = generate_analyst_report(session, inv_id, system_context=True)

    assert report["title"] == "Operation Baltic Drift"
    assert len(report["sections"]) == 19
    assert "1. Research Question" in report["sections"]
    assert "13. Further Research" in report["sections"]
    assert "14. Claims and Verification" in report["sections"]
    assert "19. Audience, Distribution and Effects" in report["sections"]
    assert "EVID-000101" in report["markdown"]


def test_executive_brief_8_sections(report_db):
    session, inv_id = report_db
    brief = generate_executive_brief(session, inv_id, system_context=True)

    assert brief["title"] == "Operation Baltic Drift"
    assert len(brief["sections"]) == 8
    assert "Executive Summary" in brief["sections"]
    assert "Questions for Further Investigation" in brief["sections"]
    assert "EVID-000101" in brief["markdown"]


def test_exports(report_db):
    session, inv_id = report_db
    report = generate_analyst_report(session, inv_id, system_context=True)

    # Markdown
    md = export_to_markdown(report)
    assert "# Intelligence Analyst Report" in md

    # JSON
    js = export_to_json(report)
    assert "Operation Baltic Drift" in js

    # HTML
    html = export_to_html(report)
    assert "<!DOCTYPE html>" in html
    assert "<h2>1. Research Question</h2>" in html

    # CSV findings
    csv_str = export_findings_to_csv([
        {"id": 1, "investigation_id": inv_id, "finding": "Test Finding", "confidence": "High", "evidence_ids": ["EVID-000101"], "analyst_validated": True}
    ])
    assert "EVID-000101" in csv_str
