"""
Community detection module.
Partitions graphs into modular communities using Louvain / greedy modularity optimization.
"""

from typing import Dict, List, Set, Any
import networkx as nx
from networkx.algorithms.community import greedy_modularity_communities, modularity

from app.core.logging import get_logger

logger = get_logger("network.communities")


def detect_communities(G: nx.Graph) -> Dict[str, Any]:
    """
    Detect communities in graph G.
    Returns:
        node_to_community: map of node -> community_id
        community_sizes: map of community_id -> count of members
        modularity_score: modularity Q of the partition
        community_members: map of community_id -> list of node labels
    """
    if len(G) == 0:
        return {
            "node_to_community": {},
            "community_sizes": {},
            "modularity_score": 0.0,
            "community_members": {},
        }

    # If single node or disconnected isolates
    if len(G.edges()) == 0:
        node_to_c = {n: i for i, n in enumerate(G.nodes())}
        return {
            "node_to_community": node_to_c,
            "community_sizes": {i: 1 for i in range(len(G.nodes()))},
            "modularity_score": 0.0,
            "community_members": {i: [n] for i, n in enumerate(G.nodes())},
        }

    try:
        communities = list(greedy_modularity_communities(G, weight="weight"))
    except Exception as e:
        logger.warning(f"Greedy modularity failed ({e}), falling back to connected components")
        communities = [set(c) for c in nx.connected_components(G)]

    node_to_community = {}
    community_sizes = {}
    community_members = {}

    for c_id, comm in enumerate(communities):
        community_sizes[c_id] = len(comm)
        community_members[c_id] = list(comm)
        for node in comm:
            node_to_community[node] = c_id

    try:
        q = modularity(G, communities, weight="weight")
    except Exception:
        q = 0.0

    return {
        "node_to_community": node_to_community,
        "community_sizes": community_sizes,
        "modularity_score": round(float(q), 3),
        "community_members": community_members,
    }
