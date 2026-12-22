"""Tests for Stage 7: Evidence Provenance, Citations, and Local RAG Retrieval."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Document, Source, Evidence
from app.core.security import compute_sha256
from app.evidence.provenance import create_evidence_item, get_evidence_provenance
from app.evidence.citations import extract_citations, validate_citations, format_citation_markdown
from app.evidence.retrieval import LocalVectorIndex


@pytest.fixture
def mem_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def test_evidence_provenance_lifecycle(mem_db):
    src = Source(name="OSINT Stream", platform="telegram", url="https://t.me/news")
    mem_db.add(src)
    mem_db.commit()

    text = "Detailed briefing on satellite communications degradation over the Baltic."
    doc = Document(
        source_id=src.id,
        title="Satellite Alert",
        text=text,
        author="sat_monitor",
        platform="telegram",
        url="https://t.me/news/101",
        content_hash=compute_sha256(text),
    )
    mem_db.add(doc)
    mem_db.commit()

    evid = create_evidence_item(
        session=mem_db,
        document_id=doc.id,
        excerpt="satellite communications degradation",
        analyst_notes="Key finding regarding RF signal interference.",
    )

    assert evid.evidence_id == "EVID-000001"

    prov = get_evidence_provenance(mem_db, evid.evidence_id)
    assert prov is not None
    assert prov["document_id"] == doc.id
    assert prov["content_hash_sha256"] == doc.content_hash
    assert prov["author"] == "sat_monitor"
    assert prov["platform"] == "telegram"
    assert prov["source_name"] == "OSINT Stream"


def test_citations_extraction_and_verification(mem_db):
    # Add dummy evidence
    ev = Evidence(
        evidence_id="EVID-000042",
        excerpt="Infrastructure disruption event noted.",
    )
    mem_db.add(ev)
    mem_db.commit()

    analyst_text = (
        "Based on technical signals [EVID-000042], potential coordinated activity was observed. "
        "Conversely, citation [EVID-999999] was not recorded."
    )

    extracted = extract_citations(analyst_text)
    assert "EVID-000042" in extracted
    assert "EVID-999999" in extracted

    audit = validate_citations(mem_db, analyst_text)
    assert audit["has_citations"] is True
    assert audit["is_fully_sourced"] is False
    assert "EVID-000042" in audit["valid_citations"]
    assert "EVID-999999" in audit["unverified_citations"]


def test_local_rag_vector_search(mem_db):
    docs = [
        Document(
            text="Underwater fiber optic cables severed in Baltic international waters.",
            author="cable_intel",
            platform="rss_news",
            content_hash=compute_sha256("doc1"),
        ),
        Document(
            text="Wheat harvest yield predictions for European agricultural exports.",
            author="agri_desk",
            platform="trade_web",
            content_hash=compute_sha256("doc2"),
        ),
    ]
    mem_db.add_all(docs)
    mem_db.commit()

    index = LocalVectorIndex(dimension=32)
    indexed_count = index.build_from_database(mem_db)
    assert indexed_count == 2

    results = index.search("cables severed in Baltic waters", top_k=1)
    assert len(results) == 1
    assert "cables" in results[0]["text"]
    assert results[0]["author"] == "cable_intel"
