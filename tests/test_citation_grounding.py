"""
Unit & Integration Tests: AI Evidence Grounding and Citation Enforcement
Covers:
- Valid citation in authorized context & DB
- Invented citation (not in DB)
- Mixture of valid and invalid citations
- No citations
- Duplicate citations
- Token in DB but not in authorized context
- Rogue model output neutralization via AnalystAgent
"""

import pytest
from app.database.session import SessionLocal
from app.database.models import Evidence, Document
from app.evidence.citations import (
    extract_citations,
    validate_citations,
    sanitize_citations,
)
from app.ai.context_builder import AnalyticalContextBuilder
from app.ai.prompts import ANALYST_SYSTEM_PROMPT
from app.ai.analyst_agent import AnalystAgent
from app.ai.mock import MockProvider


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


def test_valid_citation_authorized(db_session):
    ev = db_session.query(Evidence).first()
    assert ev is not None, "Evidence table should not be empty"
    token = ev.evidence_id

    text = f"OBSERVED: Factual statement verified by [{token}]."
    res = validate_citations(db_session, text, authorized_tokens=[token])

    assert res["has_citations"] is True
    assert res["is_fully_sourced"] is True
    assert res["valid_citations"] == [token]
    assert res["invalid_citations"] == []


def test_invented_citation_rejected_and_sanitized(db_session):
    ev = db_session.query(Evidence).first()
    auth_token = ev.evidence_id
    invented = "EVID-999999"

    text = f"OBSERVED: Fabricated assertion cited as [{invented}]."
    res = validate_citations(db_session, text, authorized_tokens=[auth_token])

    assert res["is_fully_sourced"] is False
    assert res["valid_citations"] == []
    assert invented in res["invalid_citations"]
    assert invented in res["invented_citations"]

    sanitized, was_sanitized = sanitize_citations(text, res["invalid_citations"])
    assert was_sanitized is True
    assert invented not in sanitized
    assert "[UNSUPPORTED REFERENCE EXCLUDED]" in sanitized
    assert "CITATION INTEGRITY NOTICE" in sanitized


def test_mixture_valid_and_invalid(db_session):
    ev = db_session.query(Evidence).first()
    auth_token = ev.evidence_id
    invented = "EVID-888888"

    text = f"OBSERVED: Sourced fact from [{auth_token}] while unverified from [{invented}]."
    res = validate_citations(db_session, text, authorized_tokens=[auth_token])

    assert res["is_fully_sourced"] is False
    assert res["valid_citations"] == [auth_token]
    assert res["invalid_citations"] == [invented]

    sanitized, was_sanitized = sanitize_citations(text, res["invalid_citations"])
    assert was_sanitized is True
    assert f"[{auth_token}]" in sanitized
    assert invented not in sanitized
    assert "[UNSUPPORTED REFERENCE EXCLUDED]" in sanitized


def test_no_citations(db_session):
    text = "OBSERVED: Abstract statement without any tokens."
    res = validate_citations(db_session, text, authorized_tokens=["EVID-000001"])

    assert res["has_citations"] is False
    assert res["is_fully_sourced"] is False
    assert res["valid_citations"] == []
    assert res["invalid_citations"] == []


def test_duplicate_citations(db_session):
    ev = db_session.query(Evidence).first()
    token = ev.evidence_id

    text = f"Fact 1 [{token}]. Fact 2 [{token}]."
    extracted = extract_citations(text)
    assert len(extracted) == 1

    res = validate_citations(db_session, text, authorized_tokens=[token])
    assert res["valid_citations"] == [token]


def test_token_in_db_but_unauthorized(db_session):
    evs = db_session.query(Evidence).all()
    assert len(evs) >= 2, "Need at least 2 Evidence records"
    token_1 = evs[0].evidence_id
    token_2 = evs[1].evidence_id

    text = f"OBSERVED: Citing unrelated evidence [{token_2}]."
    # Only authorize token_1
    res = validate_citations(db_session, text, authorized_tokens=[token_1])

    assert res["is_fully_sourced"] is False
    assert res["valid_citations"] == []
    assert token_2 in res["invalid_citations"]
    assert token_2 in res["unauthorized_citations"]
    assert res["invented_citations"] == []


def test_agent_workflow_neutralizes_unauthorized(db_session):
    class RogueProvider(MockProvider):
        def analyze(self, query_or_context, context_or_prompt=None):
            return "OBSERVED: Sourced from [EVID-999999].\nCOMPUTED: None.\nINTERPRETED: None.\nNOT ESTABLISHED: None."

    agent = AnalystAgent(session=db_session, provider=RogueProvider())
    result = agent.answer_question("Check narrative status")

    assert "EVID-999999" not in result["synthesis"]
    assert "[UNSUPPORTED REFERENCE EXCLUDED]" in result["synthesis"]
    assert "CITATION INTEGRITY NOTICE" in result["synthesis"]
    assert "EVID-999999" in result["citation_audit"]["invalid_citations"]


def test_context_builder_authorized_tokens_section(db_session):
    builder = AnalyticalContextBuilder(session=db_session)
    ctx = builder.build_context("port bottleneck claims")
    prompt = builder.format_prompt(ctx)

    assert "AUTHORIZED EVIDENCE TOKENS" in prompt
    assert "CITE ONLY AUTHORIZED TOKENS" in prompt
    assert "NEVER INVENT CITATIONS" in prompt
    assert "NO INFERENCE OF CITATIONS" in prompt
    assert "NOT ESTABLISHED REQUIREMENT" in prompt
    assert "authorized_evidence_tokens" in ctx


def test_taxonomy_preservation():
    for heading in ["OBSERVED", "COMPUTED", "INTERPRETED", "NOT ESTABLISHED"]:
        assert heading in ANALYST_SYSTEM_PROMPT
