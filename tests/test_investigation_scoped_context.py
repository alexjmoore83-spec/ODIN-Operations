"""
Tests for Investigation-Scoped Context Injection in AnalyticalContextBuilder.
Covers:
1. Generic investigation-level question (meta-query) retrieves attached evidence.
2. Specific lexical question prioritizes keyword-matching attached evidence.
3. Unrelated investigation evidence is excluded.
4. Global historical documents cannot silently replace primary investigation evidence.
5. Evidence context remains bounded by max_documents.
6. Authorized EVID tokens remain strictly authoritative.
7. Empty investigation explicitly reports lack of evidence without falling back to global corpus.
"""

import pytest
from datetime import datetime, timezone, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Source, Document, Evidence, Investigation, AnalyticFinding
from app.ai.context_builder import AnalyticalContextBuilder
from app.core.security import compute_sha256


@pytest.fixture
def inv_scope_db():
    """In-memory SQLite database seeded with two distinct investigations and global background documents."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    now = datetime.now(timezone.utc)

    # 1. Sources
    src_maritime = Source(name="Panama Canal Dispatch", platform="rss_maritime", source_type="trade_press")
    src_tech = Source(name="Cyber Incident Monitor", platform="rss_tech", source_type="security_blog")
    src_global = Source(name="Global Historical Archives", platform="rss_general", source_type="general_news")
    session.add_all([src_maritime, src_tech, src_global])
    session.commit()

    # 2. Documents
    # Inv 1 Docs (Maritime Chokepoint)
    doc_m1 = Document(
        source_id=src_maritime.id,
        text="Panama Canal Authority implements 44-foot maximum draft restrictions on Neopanamax locks due to reservoir drought.",
        author="canal_admin",
        platform="rss_maritime",
        publication_timestamp=now - timedelta(days=2),
        content_hash=compute_sha256("m1_draft_restrictions"),
    )
    doc_m2 = Document(
        source_id=src_maritime.id,
        text="Daily transit booking slots auction reaches unprecedented $4 million surcharge for container carriers skipping wait times.",
        author="trade_reporter",
        platform="rss_maritime",
        publication_timestamp=now - timedelta(days=1),
        content_hash=compute_sha256("m2_slot_auction"),
    )
    doc_m3 = Document(
        source_id=src_maritime.id,
        text="Containership queues at Balboa anchorage extend to 12 days as water conservation measures continue.",
        author="port_ops",
        platform="rss_maritime",
        publication_timestamp=now,
        content_hash=compute_sha256("m3_queue_times"),
    )

    # Inv 2 Docs (Cyber Probe)
    doc_c1 = Document(
        source_id=src_tech.id,
        text="Port operational technology SCADA telemetry logs reveal unauthorized credential stuffing against terminal management APIs.",
        author="sec_team",
        platform="rss_tech",
        publication_timestamp=now - timedelta(days=3),
        content_hash=compute_sha256("c1_scada_logs"),
    )

    # Global Background Doc (NOT attached to any investigation)
    doc_g1 = Document(
        source_id=src_global.id,
        text="General economic report discussing principal themes and macro inflation indicators across global supply lines.",
        author="macro_analyst",
        platform="rss_general",
        publication_timestamp=now - timedelta(days=30),
        content_hash=compute_sha256("g1_macro_report"),
    )

    session.add_all([doc_m1, doc_m2, doc_m3, doc_c1, doc_g1])
    session.commit()

    # 3. Investigations
    inv1 = Investigation(
        id=1,
        title="Operation Isthmus: Panama Canal Draft Crisis",
        research_question="What are the operational impacts of drought-related transit restrictions?",
        status="IN_PROGRESS",
    )
    inv2 = Investigation(
        id=2,
        title="Port OT Intrusion Assessment",
        research_question="Were logistics networks compromised by credential stuffing?",
        status="OPEN",
    )
    inv3_empty = Investigation(
        id=3,
        title="Empty Investigation",
        research_question="Placeholder inquiry with zero attached evidence.",
        status="OPEN",
    )
    session.add_all([inv1, inv2, inv3_empty])
    session.commit()

    # 4. Evidence records attached to Investigation 1
    ev_m1 = Evidence(
        evidence_id="EVID-000010",
        investigation_id=1,
        document_id=doc_m1.id,
        source_id=src_maritime.id,
        excerpt="Panama Canal Authority implements 44-foot maximum draft restrictions on Neopanamax locks",
        evidence_type="text_excerpt",
        collected_at=now - timedelta(hours=5),
    )
    ev_m2 = Evidence(
        evidence_id="EVID-000011",
        investigation_id=1,
        document_id=doc_m2.id,
        source_id=src_maritime.id,
        excerpt="Daily transit booking slots auction reaches unprecedented $4 million surcharge",
        evidence_type="text_excerpt",
        collected_at=now - timedelta(hours=3),
    )
    ev_m3 = Evidence(
        evidence_id="EVID-000012",
        investigation_id=1,
        document_id=doc_m3.id,
        source_id=src_maritime.id,
        excerpt="Containership queues at Balboa anchorage extend to 12 days",
        evidence_type="text_excerpt",
        collected_at=now - timedelta(hours=1),
    )

    # Evidence attached to Investigation 2
    ev_c1 = Evidence(
        evidence_id="EVID-000020",
        investigation_id=2,
        document_id=doc_c1.id,
        source_id=src_tech.id,
        excerpt="Port operational technology SCADA telemetry logs reveal unauthorized credential stuffing",
        evidence_type="text_excerpt",
        collected_at=now - timedelta(hours=2),
    )

    session.add_all([ev_m1, ev_m2, ev_m3, ev_c1])
    session.commit()

    try:
        yield session
    finally:
        session.close()


def test_generic_meta_query_retrieves_attached_evidence(inv_scope_db):
    """
    Test 1: Generic high-level question ("What are the principal themes in this investigation?")
    must retrieve attached evidence for Investigation 1 despite zero lexical overlap.
    """
    builder = AnalyticalContextBuilder(session=inv_scope_db)
    query = "What are the principal themes in this investigation?"

    ctx = builder.build_context(query, investigation_id=1, max_documents=5)

    # Verified: primary evidence is retrieved from investigation 1
    assert len(ctx["observed_evidence"]) == 3
    retrieved_evids = {e["evidence_id"] for e in ctx["observed_evidence"]}
    assert retrieved_evids == {"EVID-000010", "EVID-000011", "EVID-000012"}

    # Verified: candidate tokens match retrieved evidence
    assert set(ctx["candidate_evidence_tokens"]) == {"EVID-000010", "EVID-000011", "EVID-000012"}

    # Verified: tagged with primary_investigation scope
    for item in ctx["observed_evidence"]:
        assert item["evidence_scope"] == "primary_investigation"

    # Formatted prompt includes evidence records and scope
    prompt = builder.format_prompt(ctx)
    assert "[EVID-000010]" in prompt
    assert "[EVID-000011]" in prompt
    assert "[EVID-000012]" in prompt
    assert "[Scope: primary_investigation]" in prompt
    assert "NO PRIMARY EVIDENCE RECORDS" not in prompt


def test_specific_lexical_question_prioritizes_matching_evidence(inv_scope_db):
    """
    Test 2: A query with specific domain keywords ("draft restrictions")
    scores and ranks the matching attached record ahead of others.
    """
    builder = AnalyticalContextBuilder(session=inv_scope_db)
    query = "What do draft restrictions show for vessel transits?"

    ctx = builder.build_context(query, investigation_id=1, max_documents=3)

    assert len(ctx["observed_evidence"]) == 3
    # EVID-000010 specifically contains "draft restrictions" -> highest rank
    assert ctx["observed_evidence"][0]["evidence_id"] == "EVID-000010"
    assert ctx["observed_evidence"][0]["lexical_score"] > ctx["observed_evidence"][1]["lexical_score"]


def test_unrelated_investigation_evidence_excluded(inv_scope_db):
    """
    Test 3: Investigation 1 context must strictly exclude Evidence from Investigation 2
    and vice-versa, even if the query mentions keywords from the other investigation.
    """
    builder = AnalyticalContextBuilder(session=inv_scope_db)

    # Query mentions SCADA / credential stuffing (from Investigation 2), but scoped to Investigation 1
    ctx = builder.build_context("Did SCADA telemetry show credential stuffing?", investigation_id=1)

    ev_ids = [e["evidence_id"] for e in ctx["observed_evidence"]]
    assert "EVID-000020" not in ev_ids, "Investigation 2 evidence must NEVER appear in Investigation 1"
    # Still backfills from Investigation 1 attached evidence
    assert any(ev_id in ev_ids for ev_id in ["EVID-000010", "EVID-000011", "EVID-000012"])


def test_global_historical_documents_cannot_silently_replace_primary_evidence(inv_scope_db):
    """
    Test 4: Global background doc containing query words ('principal themes')
    cannot replace or contaminate the active investigation's primary evidence scope.
    """
    builder = AnalyticalContextBuilder(session=inv_scope_db)
    query = "What are the principal themes in this investigation?"

    ctx = builder.build_context(query, investigation_id=1)

    doc_ids = [e["document_id"] for e in ctx["observed_evidence"]]
    # doc_g1 has text "principal themes", but is NOT attached to Investigation 1
    # Check doc_g1 is not in doc_ids
    assert not any(e["source_name"] == "Global Historical Archives" for e in ctx["observed_evidence"])
    for e in ctx["observed_evidence"]:
        assert e["evidence_scope"] == "primary_investigation"


def test_evidence_context_remains_bounded(inv_scope_db):
    """
    Test 5: Context builder honors max_documents bounding even when more attached records exist.
    """
    builder = AnalyticalContextBuilder(session=inv_scope_db)
    ctx = builder.build_context("What does the evidence show?", investigation_id=1, max_documents=2)

    assert len(ctx["observed_evidence"]) == 2
    assert len(ctx["candidate_evidence_tokens"]) == 2


def test_authorized_tokens_remain_authoritative(inv_scope_db):
    """
    Test 6: Authorized tokens section in prompt lists only attached in-scope tokens.
    """
    builder = AnalyticalContextBuilder(session=inv_scope_db)
    ctx = builder.build_context("What does the evidence show?", investigation_id=1, max_documents=2)
    prompt = builder.format_prompt(ctx)

    assert "AUTHORIZED EVIDENCE TOKENS (ONLY THESE TOKENS MAY BE CITED):" in prompt
    for token in ctx["authorized_evidence_tokens"]:
        assert token in prompt
    assert "EVID-000020" not in prompt


def test_empty_investigation_reports_zero_evidence_without_global_leak(inv_scope_db):
    """
    Test 7: An investigation with 0 attached evidence explicitly reports lack of evidence
    and does NOT pull unrelated global documents into the workspace context.
    """
    builder = AnalyticalContextBuilder(session=inv_scope_db)
    # Investigation 3 has no attached evidence
    ctx = builder.build_context("What are the principal themes?", investigation_id=3)

    assert len(ctx["observed_evidence"]) == 0
    assert len(ctx["candidate_evidence_tokens"]) == 0
    assert any("Active investigation (ID: 3) currently has no attached evidence records" in n for n in ctx["governance_notices"])

    prompt = builder.format_prompt(ctx)
    assert "NO PRIMARY EVIDENCE RECORDS ARE ATTACHED TO THIS INVESTIGATION." in prompt
    assert "NONE (No primary evidence records authorized for this query)" in prompt
