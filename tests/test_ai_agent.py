"""Tests for Stage 8: Pluggable AI Provider and Analyst Agent."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Document, Evidence, Source, Narrative, NarrativeDocument
from app.core.security import compute_sha256
from app.ai.mock import MockProvider
from app.ai.gemini import GeminiProvider
from app.ai.analyst_agent import AnalystAgent


@pytest.fixture
def agent_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    # Seed test documents and narrative
    doc1 = Document(
        text="Port authorities report delayed container departures due to system maintenance.",
        author="harbor_logistics",
        platform="forum_synth",
        content_hash=compute_sha256("agent_doc1"),
    )
    doc2 = Document(
        text="Regional logistics channels reiterate claims of severe cargo bottlenecks.",
        author="freight_watcher",
        platform="telegram_synth",
        content_hash=compute_sha256("agent_doc2"),
    )
    session.add_all([doc1, doc2])
    session.commit()

    narrative = Narrative(
        name="Port Cargo Bottleneck Claims",
        description="Public claims surrounding maritime shipping disruptions.",
        status="ACTIVE",
    )
    session.add(narrative)
    session.commit()

    session.add(NarrativeDocument(narrative_id=narrative.id, document_id=doc1.id, similarity_score=0.9))
    session.commit()

    try:
        yield session
    finally:
        session.close()


def test_mock_provider():
    provider = MockProvider()
    response = provider.generate("Show me emerging narratives")
    assert "Emerging Thematic Patterns" in response
    assert "Alternative Explanations" in response
    assert "Limitations" in response

    # Test evidence-grounded analyze
    context = [
        {"evidence_id": "EVID-000101", "text": "Maritime infrastructure delay reported.", "platform": "web", "author": "reporter1"}
    ]
    synthesis = provider.analyze("What infrastructure delays are reported?", context)
    assert "[EVID-000101]" in synthesis
    assert "Alternative Explanations" in synthesis


def test_gemini_fallback():
    # Gemini without key should cleanly fall back to MockProvider
    provider = GeminiProvider(api_key="")
    resp = provider.generate("test prompt")
    assert resp is not None
    assert len(resp) > 20


def test_analyst_agent_tool_calling(agent_db):
    agent = AnalystAgent(session=agent_db)

    # Tool 1: search_narratives
    narratives = agent.search_narratives()
    assert len(narratives) == 1
    assert narratives[0]["name"] == "Port Cargo Bottleneck Claims"

    # Tool 2: search_documents
    docs = agent.search_documents("cargo", limit=2, system_context=True)
    assert len(docs) >= 1
    # The seeded documents have no Evidence records: they are returned as unregistered DOC-n refs.
    assert all(d["evidence_id"] is None and d["reference_id"].startswith("DOC-") for d in docs)

    # End-to-end agent query
    result = agent.answer_question("What narratives are developing around cargo bottlenecks?", system_context=True)
    assert result["tool_used"] in ["search_narratives", "search_documents"]
    assert len(result["synthesis"]) > 50
    # Previously asserted "EVID-" in synthesis, which only held because building context minted
    # Evidence rows as a side effect. Unregistered documents must be referenced as DOC-n instead,
    # and no evidence may be created by asking a question.
    assert "DOC-" in result["synthesis"]
    assert "EVID-" not in result["synthesis"]
    assert result["unregistered_context"]
    assert agent_db.query(Evidence).count() == 0
