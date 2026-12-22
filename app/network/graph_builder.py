"""
Graph builder module for OSINT and link analysis.
Constructs multi-relational NetworkX graphs from documents, accounts, mentions,
reposts, replies, shared hashtags, and shared domains.
"""

from typing import Dict, List, Any, Optional, Set, Tuple
import networkx as nx
from datetime import datetime

from app.normalization.entity_normalizer import normalize_account_handle, normalize_hashtag, extract_domain
from app.normalization.text_cleaner import extract_hashtags, extract_mentions, extract_urls
from app.core.logging import get_logger

logger = get_logger("network.graph_builder")


def build_network_graph(
    documents: List[Dict[str, Any]],
    include_hashtags: bool = True,
    include_domains: bool = True,
    min_edge_weight: int = 1,
) -> nx.Graph:
    """
    Build an undirected, weighted multi-type graph from document records.
    Nodes represent accounts, hashtags, domains.
    Edges represent mentions, co-occurrences, and shared usage.
    """
    G = nx.Graph()

    for doc in documents:
        author = normalize_account_handle(doc.get("author", "unknown"))
        platform = doc.get("platform", "unknown")
        text = doc.get("text") or ""
        if not isinstance(text, str):
            text = str(text)  # malformed record: coerce instead of aborting graph construction
        doc_id = doc.get("id")

        if author and author != "unknown":
            if not G.has_node(author):
                G.add_node(author, node_type="ACCOUNT", label=author, platform=platform, doc_count=0)
            G.nodes[author]["doc_count"] += 1

        # Mentions / Interactions
        mentions = [normalize_account_handle(m) for m in extract_mentions(text)]
        for m in mentions:
            if m == author or m == "unknown":
                continue
            if not G.has_node(m):
                G.add_node(m, node_type="ACCOUNT", label=m, platform=platform, doc_count=0)

            # Edge between author and mentioned account
            if G.has_edge(author, m):
                G[author][m]["weight"] += 1
                G[author][m]["relationships"].add("mentions")
                if doc_id:
                    G[author][m]["doc_ids"].add(doc_id)
            else:
                G.add_edge(
                    author,
                    m,
                    weight=1,
                    relationships={"mentions"},
                    doc_ids={doc_id} if doc_id else set(),
                    rel_type="mentions",
                )

        # Repost / Reply metadata if present
        metadata = doc.get("metadata") or {}
        repost_of = metadata.get("repost_of") or metadata.get("reply_to")
        if repost_of:
            target = normalize_account_handle(repost_of)
            if target and target != author:
                if not G.has_node(target):
                    G.add_node(target, node_type="ACCOUNT", label=target, platform=platform, doc_count=0)
                rel_kind = "reposts" if "repost" in str(metadata) else "replies"
                if G.has_edge(author, target):
                    G[author][target]["weight"] += 2
                    G[author][target]["relationships"].add(rel_kind)
                else:
                    G.add_edge(
                        author,
                        target,
                        weight=2,
                        relationships={rel_kind},
                        doc_ids={doc_id} if doc_id else set(),
                        rel_type=rel_kind,
                    )

        # Shared Hashtags
        if include_hashtags:
            hashtags = [normalize_hashtag(h) for h in extract_hashtags(text)]
            for h in hashtags:
                if not G.has_node(h):
                    G.add_node(h, node_type="HASHTAG", label=h, platform=platform, doc_count=0)
                G.nodes[h]["doc_count"] += 1

                if author and author != "unknown":
                    if G.has_edge(author, h):
                        G[author][h]["weight"] += 1
                    else:
                        G.add_edge(author, h, weight=1, relationships={"shares_hashtag"}, doc_ids={doc_id} if doc_id else set(), rel_type="shares_hashtag")

        # Shared Domains
        if include_domains:
            urls = extract_urls(text)
            for u in urls:
                dom = extract_domain(u)
                if dom and len(dom) > 3:
                    if not G.has_node(dom):
                        G.add_node(dom, node_type="DOMAIN", label=dom, platform=platform, doc_count=0)
                    G.nodes[dom]["doc_count"] += 1

                    if author and author != "unknown":
                        if G.has_edge(author, dom):
                            G[author][dom]["weight"] += 1
                        else:
                            G.add_edge(author, dom, weight=1, relationships={"shares_domain"}, doc_ids={doc_id} if doc_id else set(), rel_type="shares_domain")

    # Filter edges by minimum weight if desired
    if min_edge_weight > 1:
        edges_to_remove = [(u, v) for u, v, d in G.edges(data=True) if d.get("weight", 1) < min_edge_weight]
        G.remove_edges_from(edges_to_remove)
        # Remove isolated nodes resulting from edge filtering
        isolates = list(nx.isolates(G))
        G.remove_nodes_from(isolates)

    return G
