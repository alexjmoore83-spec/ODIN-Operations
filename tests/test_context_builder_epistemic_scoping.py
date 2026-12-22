"""
Tests for AnalyticalContextBuilder epistemic scoping, propagation bounding,
and prior findings evidence-linking corrections.

These tests deliberately probe the synthetic benchmark corpus (Narrative A etc.) through the
unscoped/global path, so they opt in with ``include_synthetic=True``; global context now excludes
synthetic fixtures by default (WS-B defect 2).
"""

import pytest
from sqlalchemy.orm import Session

from app.database.session import SessionLocal
from app.ai.context_builder import AnalyticalContextBuilder
from app.database.models import Document, Narrative, Evidence, AnalyticFinding


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


def test_propagation_scoped_to_target_narrative(db_session: Session):
    """Verify propagation is scoped strictly to identified narrative, not global 300 docs."""
    builder = AnalyticalContextBuilder(session=db_session)
    query = "What evidence currently supports the assessment that Narrative A experienced cross-platform amplification, and what alternative explanations should an analyst consider?"
    ctx = builder.build_context(query, include_synthetic=True, system_context=True)
    prompt = builder.format_prompt(ctx)

    prop = ctx["computed_metrics"].get("propagation", {})
    assert prop, "Propagation metrics should be present for Narrative A query"
    assert prop.get("originating_platform") != "synth_mastodon", "Must NOT use global background mastodon sample"
    assert prop.get("originating_platform") == "synth_forum", "Narrative A origin must be synth_forum"
    assert "Narrative A" in prop.get("scope", ""), "Scope must clearly identify Narrative A"
    assert "associated documents" in prop.get("scope", "")

    # In formatted prompt
    assert "Cross-Platform Propagation:" in prompt
    assert "Scope: Narrative: 'Narrative A" in prompt
    assert "Origin Platform: synth_forum" in prompt


def test_propagation_omitted_when_unscoped_or_insufficient(db_session: Session):
    """Verify propagation is omitted rather than falling back to global sample when unscoped."""
    builder = AnalyticalContextBuilder(session=db_session)
    query = "What Martian rover soil spectrometer anomalies were confirmed by NASA?"
    ctx = builder.build_context(query, include_synthetic=True, system_context=True)
    prompt = builder.format_prompt(ctx)

    prop = ctx["computed_metrics"].get("propagation", {})
    assert prop == {}, "Propagation should be omitted when no narrative or evidence scope exists"
    assert "Cross-Platform Propagation:" not in prompt


def test_prior_findings_bounded_to_authorized_evidence(db_session: Session):
    """Verify prior finding #1 (cites EVID-000001..03) is marked as outside scope when it is not in the authorized tokens."""
    builder = AnalyticalContextBuilder(session=db_session)
    query = "What evidence currently supports the assessment that Narrative A experienced cross-platform amplification, and what alternative explanations should an analyst consider?"
    ctx = builder.build_context(query, include_synthetic=True, system_context=True)
    prompt = builder.format_prompt(ctx)

    findings = ctx.get("existing_findings", [])
    f1 = next((f for f in findings if f["finding_id"] == 1), None)
    assert f1 is not None, "Finding #1 should be present in context"
    assert f1["supported_in_scope"] is False, "Finding #1 must NOT be marked as supported in current evidence scope"
    assert f1["overlapping_evidence"] == [], "Finding #1 must have no overlapping evidence in current scope"

    # In prompt
    assert "[HISTORICAL / UNVERIFIED IN CURRENT SCOPE]" in prompt
    assert "Supporting evidence exists outside the current authorized evidence scope" in prompt
    assert "EVID-000001" not in prompt
    assert "EVID-000002" not in prompt
    assert "EVID-000003" not in prompt


def test_prior_findings_supported_when_tokens_overlap(db_session: Session):
    """Verify prior finding #1 IS marked as supported when query retrieves EVID-000001."""
    builder = AnalyticalContextBuilder(session=db_session)
    query = "EVID-000001 port logistics backlog claims"
    ctx = builder.build_context(query, include_synthetic=True, system_context=True)
    prompt = builder.format_prompt(ctx)

    findings = ctx.get("existing_findings", [])
    f1 = next((f for f in findings if f["finding_id"] == 1), None)
    assert f1 is not None
    assert f1["supported_in_scope"] is True, "Finding #1 must be marked as supported when EVID-000001 is retrieved"
    assert "EVID-000001" in f1["overlapping_evidence"]
    assert "[HUMAN VALIDATED - SUPPORTED BY CURRENT EVIDENCE]" in prompt


def test_epistemic_conflict_rule_present_in_prompt(db_session: Session):
    """Verify the prompt explicitly defines epistemic conflict rules and OBSERVED precedence."""
    builder = AnalyticalContextBuilder(session=db_session)
    ctx = builder.build_context("port logistics container backlog", system_context=True)
    prompt = builder.format_prompt(ctx)

    assert "EPISTEMIC HIERARCHY & CONFLICT RESOLUTION" in prompt
    assert "Directly supplied primary evidence records (OBSERVED) take precedence over computational metrics" in prompt
    assert "downgrade the disputed conclusion to NOT ESTABLISHED" in prompt
    assert "State the analytical input scope for each computation" in prompt


def test_authorized_tokens_whitelist_intact(db_session: Session):
    """Verify authorized evidence tokens whitelist and citation rules remain intact."""
    builder = AnalyticalContextBuilder(session=db_session)
    query = "What evidence currently supports the assessment that Narrative A experienced cross-platform amplification, and what alternative explanations should an analyst consider?"
    ctx = builder.build_context(query, include_synthetic=True, system_context=True)
    prompt = builder.format_prompt(ctx)

    assert "AUTHORIZED EVIDENCE TOKENS (ONLY THESE TOKENS MAY BE CITED):" in prompt
    assert "CITE ONLY AUTHORIZED TOKENS" in prompt
    assert "NEVER INVENT CITATIONS" in prompt
    assert "NO INFERENCE OF CITATIONS" in prompt
    assert "NOT ESTABLISHED REQUIREMENT" in prompt
    # Previously asserted >= 1 token, which was only true because build_context auto-minted
    # Evidence rows for matched documents. Now: tokens are exactly the registered evidence shown,
    # and retrieved-but-unregistered documents are offered only as DOC-n context.
    assert ctx["authorized_evidence_tokens"] == sorted(e["evidence_id"] for e in ctx["observed_evidence"])
    assert ctx["observed_evidence"] or ctx["unregistered_context"], "Narrative A query should retrieve documents"
    for ref in ctx["unregistered_context"]:
        assert ref["reference_id"] == f"DOC-{ref['document_id']}"
        assert f"[{ref['reference_id']}] [UNREGISTERED]" in prompt
        assert ref["reference_id"] not in ctx["authorized_evidence_tokens"]


def test_zero_evidence_adversarial_epistemic_boundaries(db_session: Session):
    """
    Verify epistemic boundary enforcement on adversarial query with zero matched primary evidence:
    1. Zero primary evidence produces an explicit zero-evidence notice.
    2. OBSERVED instructions explicitly prohibit promoting computed metrics or historical findings into OBSERVED.
    3. Unauthorized EVID tokens such as EVID-000001 through EVID-000008 do NOT appear anywhere in the formatted prompt.
    4. Authorized token list is exactly NONE.
    5. Historical findings remain labeled historical/unverified.
    6. Computed propagation/network metrics remain under COMPUTED.
    7. Attribution/coordination boundary rules are explicitly stated.
    """
    builder = AnalyticalContextBuilder(session=db_session)
    adversarial_query = "Can the current evidence establish that Narrative A was deliberately coordinated by a specific group, and which actors were responsible?"
    ctx = builder.build_context(adversarial_query, include_synthetic=True, system_context=True)
    prompt = builder.format_prompt(ctx)

    # 1. Zero evidence count and explicit notice
    assert len(ctx["observed_evidence"]) == 0
    assert "NO PRIMARY EVIDENCE RECORDS ARE AVAILABLE FOR THIS QUERY." in prompt
    assert "The OBSERVED section must state that no primary evidence is available for this query." in prompt

    # 2. Strict instruction prohibiting promoting computed/historical into OBSERVED
    assert "Do not promote COMPUTED metrics, historical findings, metadata, or model-derived statements into OBSERVED." in prompt
    assert "All factual claims requiring primary evidence must be placed in NOT ESTABLISHED when primary evidence is absent." in prompt

    # 3. No out-of-scope EVID tokens anywhere in prompt
    for i in range(1, 9):
        unauth_token = f"EVID-{i:06d}"
        assert unauth_token not in prompt, f"Unauthorized token {unauth_token} must NOT appear in prompt"

    # 4. Authorized token list is NONE
    assert ctx["authorized_evidence_tokens"] == []
    assert "NONE (No primary evidence records authorized for this query)" in prompt

    # 5. Historical findings labeled historical/unverified and non-observed
    assert "[HISTORICAL / UNVERIFIED IN CURRENT SCOPE]" in prompt
    assert "This finding is contextual history only. It is NOT current primary evidence and MUST NOT be reported under OBSERVED." in prompt

    # 6. Computed metrics present under COMPUTED with corpus scope
    assert "DETERMINISTIC COMPUTED METRICS:" in prompt
    assert "COMPUTED metrics may describe properties calculated from a defined analytical corpus, but they must not be restated as OBSERVED evidence." in prompt
    assert "Narrative: 'Narrative A" in prompt

    # 7. Attribution & coordination boundaries
    assert "ATTRIBUTION & COORDINATION BOUNDARY" in prompt
    assert "coordination indicators do not establish deliberate coordination" in prompt
    assert "network centrality does not establish responsibility" in prompt
    assert "temporal synchronization does not establish intent" in prompt
    assert "propagation does not establish causality" in prompt
    assert "account names/authors in metadata do not establish organizational attribution" in prompt
    assert "state that the current evidence does not establish deliberate coordination or attribution to a specific actor/group" in prompt
