"""
Full 15-step End-to-End Integration Test for ODIN Operations.
Validates the complete workflow specified in Section 43 of the master build prompt.
"""

import pytest
from datetime import datetime, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base, Document, Narrative, NarrativeDocument, Investigation, Evidence, AnalyticFinding
)
from app.core.security import compute_sha256
from app.nlp.themes import detect_emerging_themes
from app.nlp.narratives import calculate_narrative_lifecycle, analyze_narrative_profile
from app.network.graph_builder import build_network_graph
from app.network.centrality import calculate_centralities, find_bridging_nodes
from app.network.coordination import detect_coordination_patterns
from app.network.propagation import analyze_cross_platform_propagation
from app.evidence.provenance import create_evidence_item, get_evidence_provenance
from app.evidence.retrieval import LocalVectorIndex
from app.ai.mock import MockProvider
from app.ai.analyst_agent import AnalystAgent
from app.reporting.analyst_report import generate_analyst_report
from app.reporting.executive_summary import generate_executive_brief
from app.reporting.export import export_to_markdown, export_to_html, export_to_json, export_findings_to_csv


def test_full_15_step_workflow():
    # Step 1: Database and synthetic session setup
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    # Step 2 & 3: Ingest synthetic dataset
    docs_data = [
        {"id": 1, "text": "Critical container backlog at Rotterdam port facility.", "author": "dock_worker", "platform": "synth_forum", "published_at": "2026-05-01T10:00:00Z"},
        {"id": 2, "text": "Rotterdam port authority confirms severe container backlog.", "author": "maritime_news", "platform": "synth_x", "published_at": "2026-05-02T12:00:00Z"},
        {"id": 3, "text": "Subsea fiber optic cables reported severed in Baltic corridor.", "author": "comms_intel", "platform": "synth_telegram", "published_at": "2026-05-03T15:00:00Z"},
        {"id": 4, "text": "Subsea fiber optic cables telemetry loss confirmed in Baltic.", "author": "nordic_tech", "platform": "synth_bluesky", "published_at": "2026-05-04T18:00:00Z"},
        # Coordinated behavior pair
        {"id": 5, "text": "ALERT: Complete grid failure incoming #Emergency", "author": "bot_a", "platform": "synth_x", "published_at": "2026-05-05T20:00:00Z"},
        {"id": 6, "text": "ALERT: Complete grid failure incoming #Emergency", "author": "bot_b", "platform": "synth_telegram", "published_at": "2026-05-05T20:00:30Z"},
    ]

    for d in docs_data:
        doc = Document(
            id=d["id"],
            text=d["text"],
            author=d["author"],
            platform=d["platform"],
            publication_timestamp=datetime.fromisoformat(d["published_at"].replace("Z", "+00:00")),
            content_hash=compute_sha256(f"{d['author']}_{d['platform']}_{d['text']}"),
        )
        session.add(doc)
    session.commit()
    assert session.query(Document).count() == 6

    # Step 4: Detect themes
    themes = detect_emerging_themes(docs_data, n_themes=2)
    assert len(themes) >= 1
    assert "emerging_score" in themes[0]

    # Step 5: Cluster narratives
    narrative_a = Narrative(name="Rotterdam Port Crisis", description="Container backlog claims", status="ACTIVE")
    session.add(narrative_a)
    session.commit()
    session.add(NarrativeDocument(narrative_id=narrative_a.id, document_id=1, similarity_score=0.95))
    session.add(NarrativeDocument(narrative_id=narrative_a.id, document_id=2, similarity_score=0.92))
    session.commit()

    # Step 6: Calculate narrative lifecycle
    n_docs = [{"published_at": d.publication_timestamp} for d in [session.query(Document).get(1), session.query(Document).get(2)]]
    lifecycle = calculate_narrative_lifecycle(n_docs)
    assert lifecycle["total_volume"] == 2
    assert "lifecycle_phase" in lifecycle

    # Step 7: Build network
    G = build_network_graph(docs_data)
    assert G.number_of_nodes() >= 4

    # Step 8: Calculate centrality
    centrality = calculate_centralities(G)
    assert "degree" in centrality

    # Step 9: Detect coordination indicators
    coord = detect_coordination_patterns(docs_data, time_window_seconds=120)
    assert coord["raw_counts"]["identical_text_clusters"] >= 1
    assert coord["indicator_ratings"]["text_similarity"] == "HIGH"
    assert "bot_a" in coord["participating_accounts"]

    # Step 10: Generate propagation graph
    prop = analyze_cross_platform_propagation(docs_data)
    assert prop["first_observed_platform"] is not None
    assert len(prop["sankey_data"]["nodes"]) >= 2

    # Step 11: Retrieve evidence & mint token
    ev = create_evidence_item(session, document_id=1, excerpt="container backlog at Rotterdam port", analyst_notes="Primary excerpt")
    assert ev.evidence_id == "EVID-000001"
    prov = get_evidence_provenance(session, ev.evidence_id)
    assert prov["author"] == "dock_worker"

    # Step 12: Ask AI analyst a question
    agent = AnalystAgent(session=session)
    ai_res = agent.answer_question("What evidence exists regarding Rotterdam port?")
    assert len(ai_res["synthesis"]) > 50

    # Step 13: Generate analyst report
    inv = Investigation(title="Port Operational Investigation", research_question="What caused the backlog?")
    session.add(inv)
    session.flush()
    ev.investigation_id = inv.id
    finding = AnalyticFinding(investigation_id=inv.id, finding="Confirmed container delays", confidence="Moderate", analyst_validated=True)
    finding.set_evidence_ids([ev.evidence_id])
    session.add(finding)
    session.commit()

    rep = generate_analyst_report(session, inv.id, system_context=True)
    assert len(rep["sections"]) == 19

    # Step 14: Generate executive brief
    brief = generate_executive_brief(session, inv.id, system_context=True)
    assert len(brief["sections"]) == 8

    # Step 15: Export results
    md = export_to_markdown(rep)
    html = export_to_html(rep)
    js = export_to_json(rep)
    csv_str = export_findings_to_csv([{"id": 1, "finding": finding.finding, "evidence_ids": [ev.evidence_id]}])

    assert len(md) > 100
    assert "<html>" in html
    assert len(js) > 100
    assert "EVID-000001" in csv_str
