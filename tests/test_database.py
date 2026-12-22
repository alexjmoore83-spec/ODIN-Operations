"""Tests for app.database models and session management."""

import pytest
from datetime import datetime, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.database.models import (
    Base,
    Source,
    Document,
    Entity,
    EntityMention,
    Narrative,
    NarrativeDocument,
    Relationship,
    Investigation,
    Evidence,
    AnalyticFinding,
)
from app.core.security import compute_sha256


@pytest.fixture
def db_session():
    """In-memory SQLite database for fast isolated testing."""
    test_engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(test_engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


def test_create_source_and_document(db_session):
    src = Source(
        name="NewsWire Alpha",
        platform="rss",
        url="https://example.com/rss",
        source_type="open_news",
        language="en",
    )
    src.set_metadata({"tier": 1, "region": "Global"})
    db_session.add(src)
    db_session.commit()

    assert src.id is not None
    assert src.get_metadata()["tier"] == 1

    doc_text = "Breaking report on critical energy infrastructure development."
    doc_hash = compute_sha256(doc_text)
    doc = Document(
        source_id=src.id,
        title="Energy Report",
        text=doc_text,
        author="Analyst_42",
        platform="rss",
        url="https://example.com/article1",
        content_hash=doc_hash,
    )
    db_session.add(doc)
    db_session.commit()

    assert doc.id is not None
    assert len(src.documents) == 1
    assert src.documents[0].title == "Energy Report"


def test_narrative_and_evidence_traceability(db_session):
    # Create doc
    doc = Document(
        text="Report discussing supply chain disruptions in sector 4.",
        author="Reporter_9",
        platform="web",
        content_hash=compute_sha256("Report discussing supply chain disruptions in sector 4."),
    )
    db_session.add(doc)
    db_session.commit()

    # Create narrative
    narrative = Narrative(
        name="Supply Chain Vulnerability",
        description="Claims attributing port delays to systemic supply network failure.",
        status="ACTIVE",
        confidence=0.88,
    )
    db_session.add(narrative)
    db_session.commit()

    # Associate doc to narrative
    assoc = NarrativeDocument(narrative_id=narrative.id, document_id=doc.id, similarity_score=0.92)
    db_session.add(assoc)
    db_session.commit()

    # Create investigation
    inv = Investigation(
        title="Port Logistics Narrative Tracking",
        research_question="How did the port delay narrative propagate across open channels?",
    )
    db_session.add(inv)
    db_session.commit()

    # Create evidence token
    evid = Evidence(
        evidence_id=Evidence.format_evidence_id(1),
        investigation_id=inv.id,
        document_id=doc.id,
        excerpt="supply chain disruptions in sector 4",
        evidence_type="text_excerpt",
        analyst_notes="Primary statement initiating discussion thread.",
    )
    db_session.add(evid)
    db_session.commit()

    # Create finding referencing evidence
    finding = AnalyticFinding(
        investigation_id=inv.id,
        finding="Narrative emerged primarily in localized logistics forums prior to cross-platform amplification.",
        confidence="Moderate",
        methodology="Temporal clustering and cross-platform sequence analysis",
        analyst_validated=True,
    )
    finding.set_evidence_ids([evid.evidence_id])
    db_session.add(finding)
    db_session.commit()

    assert evid.evidence_id == "EVID-000001"
    assert finding.get_evidence_ids() == ["EVID-000001"]
    assert len(inv.findings) == 1
    assert len(inv.evidence_items) == 1


def test_entity_relationships(db_session):
    e1 = Entity(entity_type="ACCOUNT", canonical_name="handle_one")
    e2 = Entity(entity_type="HASHTAG", canonical_name="#GridSecurity")
    db_session.add_all([e1, e2])
    db_session.commit()

    rel = Relationship(
        source_entity_id=e1.id,
        target_entity_id=e2.id,
        relationship_type="shares_hashtag",
        confidence=0.95,
    )
    db_session.add(rel)
    db_session.commit()

    assert rel.id is not None
    assert rel.source_entity.canonical_name == "handle_one"
    assert rel.target_entity.canonical_name == "#GridSecurity"
