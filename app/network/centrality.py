"""
Centrality calculation module.
Computes degree, betweenness, closeness, eigenvector centrality, and PageRank.
Identifies bridging and highly connected nodes without pejorative labeling.
"""

from typing import Dict, List, Any, Optional
import networkx as nx

from app.core.logging import get_logger

logger = get_logger("network.centrality")


def calculate_centralities(G: nx.Graph) -> Dict[str, Dict[str, float]]:
    """
    Calculate full suite of network centrality metrics for graph G.
    Returns:
        dict with keys: 'degree', 'betweenness', 'closeness', 'eigenvector', 'pagerank'
    """
    if len(G) == 0:
        return {
            "degree": {},
            "betweenness": {},
            "closeness": {},
            "eigenvector": {},
            "pagerank": {},
        }

    # Degree centrality
    deg = nx.degree_centrality(G)

    # Betweenness centrality
    # Edge "weight" produced by graph_builder is an interaction COUNT (tie strength), but
    # NetworkX interprets shortest-path weights as DISTANCES. Passing weight="weight" directly
    # made strong ties look long and routed shortest paths through weak ties. Shortest paths
    # are therefore computed on distance = 1 / strength (Brandes/Opsahl convention).
    # For large graphs, NetworkX k-approximation can be used if n > 1000
    k_sample = min(200, len(G)) if len(G) > 500 else None
    H = G.copy()
    for _u, _v, data in H.edges(data=True):
        try:
            strength = float(data.get("weight", 1.0))
        except (TypeError, ValueError):
            strength = 1.0
        data["_strength_distance"] = 1.0 / strength if strength > 0 else 1.0
    btw = nx.betweenness_centrality(H, weight="_strength_distance", k=k_sample, seed=42)

    # Closeness centrality
    close = nx.closeness_centrality(G)

    # PageRank
    try:
        pr = nx.pagerank(G, weight="weight", max_iter=200)
    except Exception:
        pr = {n: 1.0 / len(G) for n in G.nodes()}

    # Eigenvector centrality with safety fallback
    try:
        eig = nx.eigenvector_centrality(G, max_iter=300, weight="weight")
    except Exception:
        # Fallback to degree centrality if graph is disconnected or fails convergence
        eig = deg.copy()

    return {
        "degree": {n: round(float(v), 4) for n, v in deg.items()},
        "betweenness": {n: round(float(v), 4) for n, v in btw.items()},
        "closeness": {n: round(float(v), 4) for n, v in close.items()},
        "eigenvector": {n: round(float(v), 4) for n, v in eig.items()},
        "pagerank": {n: round(float(v), 4) for n, v in pr.items()},
    }


def find_bridging_nodes(G: nx.Graph, top_k: int = 10) -> List[Dict[str, Any]]:
    """
    Identify potential bridging nodes (high betweenness relative to degree,
    connecting distinct clusters or communities).
    """
    if len(G) < 3:
        return []

    metrics = calculate_centralities(G)
    btw = metrics["betweenness"]
    deg = metrics["degree"]

    bridging_scores = []
    for node in G.nodes():
        b = btw.get(node, 0.0)
        d = deg.get(node, 0.0001)
        # Bridging index: high betweenness with moderate or lower degree indicates a bridge
        bridge_index = round(b / (d + 0.01), 3)
        bridging_scores.append({
            "node": node,
            "node_type": G.nodes[node].get("node_type", "UNKNOWN"),
            "betweenness": b,
            "degree": d,
            "bridging_index": bridge_index,
            "pagerank": metrics["pagerank"].get(node, 0.0),
        })

    bridging_scores.sort(key=lambda x: x["betweenness"], reverse=True)
    return bridging_scores[:top_k]
