"""
Standalone analysis script.
Executes the analytical pipeline: theme detection, narrative lifecycles,
network topology, coordination detection, and prints a comprehensive intelligence summary.
"""

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.database.session import SessionLocal
from app.database.models import Document, Narrative, Evidence
from app.nlp.themes import detect_emerging_themes
from app.nlp.narratives import calculate_narrative_lifecycle
from app.network.graph_builder import build_network_graph
from app.network.centrality import calculate_centralities, find_bridging_nodes
from app.network.communities import detect_communities
from app.network.coordination import detect_coordination_patterns
from app.network.propagation import analyze_cross_platform_propagation
from app.core.logging import get_logger

logger = get_logger("scripts.run_analysis")


def run_full_pipeline():
    session = SessionLocal()
    logger.info("Executing analytical pipeline on platform database...")

    total_docs = session.query(Document).count()
    if total_docs == 0:
        logger.error("No documents found! Run 'python scripts/seed_demo_data.py' first.")
        return

    logger.info(f"Loaded {total_docs} documents from SQLite database.")

    # 1. Emerging Theme Detection
    logger.info("--- 1. Emerging Theme Detection ---")
    sample_docs = session.query(Document).order_by(Document.publication_timestamp.desc()).limit(1500).all()
    doc_dicts = [
        {"id": d.id, "text": d.text, "platform": d.platform, "author": d.author, "published_at": d.publication_timestamp}
        for d in sample_docs
    ]
    themes = detect_emerging_themes(doc_dicts, n_themes=5, time_window_hours=72)
    for th in themes:
        logger.info(
            f"Theme: {th['title']} | Score: {th['emerging_score']} | Vol: {th['total_volume']} | "
            f"Vel: {th['velocity']} | Platforms: {th['cross_platform_count']}"
        )

    # 2. Narrative Lifecycles
    logger.info("--- 2. Active Narratives & Lifecycle Trajectories ---")
    narratives = session.query(Narrative).all()
    for n in narratives:
        n_docs = [
            {"published_at": a.document.publication_timestamp}
            for a in n.document_associations if a.document
        ]
        lc = calculate_narrative_lifecycle(n_docs)
        logger.info(
            f"[{n.name}] Phase: {lc['lifecycle_phase']} | Trajectory: {lc['current_trajectory']} | "
            f"Peak: {lc['peak_timestamp']} ({lc['peak_volume']} posts) | Total: {lc['total_volume']}"
        )

    # 3. Network Analysis
    logger.info("--- 3. Network Analysis & Bridging Nodes ---")
    G = build_network_graph(doc_dicts[:600])
    centrality = calculate_centralities(G)
    bridging = find_bridging_nodes(G, top_k=5)
    comm = detect_communities(G)
    logger.info(f"Graph Topology: {G.number_of_nodes()} Nodes, {G.number_of_edges()} Edges | Modularity: {comm['modularity_score']}")
    for b in bridging[:3]:
        logger.info(f"Bridging Node: @{b['node']} | Betweenness: {b['betweenness']} | Degree: {b['degree']}")

    # 4. Coordination Detection
    logger.info("--- 4. Coordination Indicator Evaluation ---")
    coord = detect_coordination_patterns(doc_dicts[:1000])
    logger.info(f"Status: {coord['overall_status']} (Confidence: {coord['confidence']})")
    logger.info(f"Indicator Ratings: {coord['indicator_ratings']}")
    logger.info(f"Flagged Participating Accounts: {len(coord['participating_accounts'])}")

    # 5. Cross-Platform Propagation
    logger.info("--- 5. Cross-Platform Propagation Modeling ---")
    prop = analyze_cross_platform_propagation(doc_dicts[:1000])
    logger.info(f"First Observed Platform: {prop['first_observed_platform']}")
    logger.info(f"Fastest Growing Platform: {prop['fastest_growing_platform']}")
    logger.info(f"Platform Time Lags: {prop['platform_time_lags']}")

    session.close()
    logger.info("Analytical pipeline execution completed successfully!")


if __name__ == "__main__":
    run_full_pipeline()
