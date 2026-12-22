"""Tests for Stage 5: NetworkX Graph, Centrality, Communities, and Coordination Engine."""

import pytest
from datetime import datetime, timezone, timedelta
import networkx as nx

from app.network.graph_builder import build_network_graph
from app.network.centrality import calculate_centralities, find_bridging_nodes
from app.network.communities import detect_communities
from app.network.coordination import detect_coordination_patterns, calculate_jaccard_similarity


def test_graph_builder_and_centrality():
    docs = [
        {"id": 1, "author": "alpha", "text": "Talking to @beta about #Infrastructure on https://grid.org", "platform": "x"},
        {"id": 2, "author": "beta", "text": "Replying to @gamma with #Infrastructure", "platform": "x"},
        {"id": 3, "author": "gamma", "text": "Connecting with @alpha and @delta", "platform": "telegram"},
    ]
    G = build_network_graph(docs, include_hashtags=True, include_domains=True)
    assert G.number_of_nodes() >= 5
    assert G.has_edge("alpha", "beta")
    assert G.has_edge("beta", "gamma")
    assert G.has_edge("alpha", "#infrastructure")

    metrics = calculate_centralities(G)
    assert "degree" in metrics
    assert "betweenness" in metrics
    assert "pagerank" in metrics
    assert len(metrics["degree"]) == G.number_of_nodes()


def test_bridging_nodes_and_communities():
    # Construct a barbell graph (two cliques connected by a bridge node)
    G = nx.barbell_graph(4, 1)
    # The middle bridge node is node 4
    nx.set_node_attributes(G, "ACCOUNT", "node_type")
    for u, v in G.edges():
        G[u][v]["weight"] = 1.0

    bridges = find_bridging_nodes(G, top_k=3)
    assert len(bridges) > 0
    # Center node should have highest betweenness
    assert bridges[0]["node"] == 4

    comm = detect_communities(G)
    assert comm["modularity_score"] > 0
    assert len(comm["community_sizes"]) >= 2


def test_coordination_indicators():
    now = datetime.now(timezone.utc)
    # Simulate synchronized identical posts from 3 distinct accounts
    coordinated_docs = [
        {
            "id": 101,
            "author": "puppet_1",
            "text": "Critical report: Automated leak confirms port facility vulnerability #CyberBreach https://target.org/leak",
            "platform": "platform_a",
            "published_at": now.isoformat(),
        },
        {
            "id": 102,
            "author": "puppet_2",
            "text": "Critical report: Automated leak confirms port facility vulnerability #CyberBreach https://target.org/leak",
            "platform": "platform_b",
            "published_at": (now + timedelta(seconds=15)).isoformat(),
        },
        {
            "id": 103,
            "author": "puppet_3",
            "text": "Critical report: Automated leak confirms port facility vulnerability #CyberBreach https://target.org/leak",
            "platform": "platform_c",
            "published_at": (now + timedelta(seconds=30)).isoformat(),
        },
    ]

    result = detect_coordination_patterns(coordinated_docs, time_window_seconds=120)
    assert result["human_review_required"] is True
    assert result["indicator_ratings"]["text_similarity"] == "HIGH"
    assert result["indicator_ratings"]["temporal_synchronization"] == "HIGH"
    assert len(result["participating_accounts"]) >= 3
    assert "coordination" in result["overall_status"].lower()
