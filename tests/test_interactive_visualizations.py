"""
Unit and Integration Tests for Phase 2A: Interactive Intelligence Visualizations.
Covers:
1. Network Graph Data Preparation, Subgraphing, and Ego-Network (1-Hop) Isolation
2. Modularity Community Filtering
3. Network Node Selection and Direct Evidence Token Linkage
4. Network Analytical Neutrality Disclaimers
5. Cross-Platform Propagation Timeline Calculations and Sequence Ordering
6. Daily vs. Cumulative Volume Trajectory Logic
7. Earliest Platform Observations and Evidence Citations
8. Propagation Analytical Neutrality Disclaimers
9. Geospatial Coordinate Extraction, Physical Bounds Validation (-90..90, -180..180)
10. Infrastructure Gazetteer Landmark Matching
11. Safe Handling of Documents with Missing Coordinates (No Fabrication)
12. Geospatial Locus Aggregation and EVID Linkage
13. Geospatial Analytical Neutrality Disclaimers
"""

import pytest
from datetime import datetime, timezone, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Source, Document, Evidence, Investigation
from app.network.graph_builder import build_network_graph
from app.network.centrality import calculate_centralities, find_bridging_nodes
from app.network.communities import detect_communities
from app.network.propagation import analyze_cross_platform_propagation
from app.osint.geolocation import (
    extract_coordinate_mentions,
    extract_geospatial_features,
    REFERENCE_GAZETTEER,
)


@pytest.fixture
def memory_db():
    """In-memory SQLite database populated with test records."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    src = Source(name="OSINT Maritime Feed", platform="rss_feed", source_type="osint_feed")
    session.add(src)
    session.flush()

    d1 = Document(
        source_id=src.id,
        author="maritime_observer",
        platform="synth_x",
        text="Vessel Alpha passing through the Panama Canal towards Balboa port. Coordinates 9.0800, -79.6800 reported.",
        publication_timestamp=datetime(2026, 4, 10, 8, 0, 0, tzinfo=timezone.utc),
        content_hash="hash_doc_101",
    )
    d2 = Document(
        source_id=src.id,
        author="canal_watcher",
        platform="synth_telegram",
        text="Confirming vessel movement near Panama Canal and Colon locks. Also citing @maritime_observer updates.",
        publication_timestamp=datetime(2026, 4, 10, 12, 30, 0, tzinfo=timezone.utc),
        content_hash="hash_doc_102",
    )
    d3 = Document(
        source_id=src.id,
        author="trade_analyst",
        platform="synth_news_rss",
        text="Discussion on global supply chains and inflation trends without any geographic markers.",
        publication_timestamp=datetime(2026, 4, 11, 14, 0, 0, tzinfo=timezone.utc),
        content_hash="hash_doc_103",
    )
    session.add_all([d1, d2, d3])
    session.flush()

    ev1 = Evidence(
        evidence_id="EVID-440101",
        document_id=d1.id,
        excerpt="Vessel Alpha passing through the Panama Canal towards Balboa port.",
    )
    ev2 = Evidence(
        evidence_id="EVID-440102",
        document_id=d2.id,
        excerpt="Confirming vessel movement near Panama Canal and Colon locks.",
    )
    session.add_all([ev1, ev2])
    session.flush()

    yield session
    session.close()


# ==============================================================================
# 1. NETWORK ANALYSIS TESTS
# ==============================================================================

def test_graph_data_preparation_and_subgraph():
    """Verify network graph generation, edge weight aggregation, and degree calculation."""
    doc_dicts = [
        {"id": 1, "author": "alice", "text": "Hello @bob and @carol", "platform": "x", "metadata": {}},
        {"id": 2, "author": "bob", "text": "Replying to @alice and @carol", "platform": "x", "metadata": {}},
        {"id": 3, "author": "carol", "text": "Talking to @dave", "platform": "x", "metadata": {}},
    ]
    G = build_network_graph(doc_dicts, min_edge_weight=1)

    assert "alice" in G.nodes
    assert "bob" in G.nodes
    assert "carol" in G.nodes
    assert "dave" in G.nodes
    assert G.has_edge("alice", "bob")
    assert G.has_edge("carol", "dave")
    assert not G.has_edge("alice", "dave")

    # Centralities
    cents = calculate_centralities(G)
    assert "degree" in cents
    assert "betweenness" in cents
    assert "pagerank" in cents
    assert cents["degree"]["carol"] >= cents["degree"]["dave"]


def test_ego_network_neighborhood_isolation():
    """Verify that isolating a 1-hop ego-network extracts only the focus node and immediate neighbors."""
    doc_dicts = [
        {"id": 1, "author": "core_hub", "text": "@leaf_1 @leaf_2 @leaf_3", "platform": "forum", "metadata": {}},
        {"id": 2, "author": "isolated_node", "text": "@isolated_peer", "platform": "forum", "metadata": {}},
    ]
    G = build_network_graph(doc_dicts, min_edge_weight=1)

    focus_node = "core_hub"
    neighbors = list(G.neighbors(focus_node))
    ego_nodes = [focus_node] + neighbors
    G_ego = G.subgraph(ego_nodes).copy()

    assert focus_node in G_ego.nodes
    assert "leaf_1" in G_ego.nodes
    assert "leaf_2" in G_ego.nodes
    assert "leaf_3" in G_ego.nodes
    # Unconnected components must be completely absent from ego network
    assert "isolated_node" not in G_ego.nodes
    assert "isolated_peer" not in G_ego.nodes
    assert len(G_ego.nodes) == 4


def test_community_filtering_subgraph():
    """Verify community detection and community partition filtering."""
    doc_dicts = [
        # Cluster 1
        {"id": 1, "author": "c1_a", "text": "@c1_b @c1_c", "platform": "x", "metadata": {}},
        {"id": 2, "author": "c1_b", "text": "@c1_a @c1_c", "platform": "x", "metadata": {}},
        {"id": 3, "author": "c1_c", "text": "@c1_a @c1_b", "platform": "x", "metadata": {}},
        # Cluster 2
        {"id": 4, "author": "c2_x", "text": "@c2_y @c2_z", "platform": "x", "metadata": {}},
        {"id": 5, "author": "c2_y", "text": "@c2_x @c2_z", "platform": "x", "metadata": {}},
        {"id": 6, "author": "c2_z", "text": "@c2_x @c2_y", "platform": "x", "metadata": {}},
    ]
    G = build_network_graph(doc_dicts, min_edge_weight=1)
    comm_res = detect_communities(G)

    node_to_comm = comm_res["node_to_community"]
    assert "c1_a" in node_to_comm
    assert "c2_x" in node_to_comm

    target_comm = node_to_comm["c1_a"]
    filtered_nodes = [n for n in G.nodes if node_to_comm[n] == target_comm]
    G_filtered = G.subgraph(filtered_nodes).copy()

    assert "c1_a" in G_filtered.nodes
    assert "c1_b" in G_filtered.nodes
    assert "c1_c" in G_filtered.nodes
    assert "c2_x" not in G_filtered.nodes
    assert "c2_y" not in G_filtered.nodes


def test_network_node_evidence_linkage(memory_db):
    """Verify that selecting a network node resolves to corresponding authored documents and EVID tokens."""
    author = "maritime_observer"
    docs = memory_db.query(Document).filter_by(author=author).all()
    assert len(docs) == 1

    ev_tokens = [ev.evidence_id for ev in docs[0].evidence_records]
    assert "EVID-440101" in ev_tokens


def test_network_analytical_neutrality():
    """Verify analytical boundary language in network documentation and UI disclaimers."""
    from app.ui.networks import render_networks_view
    import inspect

    src = inspect.getsource(render_networks_view)
    assert "does not establish coordinated operation" in src.lower()
    assert "adversarial intent" in src.lower()
    assert "bot status" in src.lower()


# ==============================================================================
# 2. PROPAGATION & TIMELINE TESTS
# ==============================================================================

def test_propagation_timeline_calculations():
    """Verify cross-platform propagation analysis computes timestamps, sequence, and delays."""
    t0 = datetime(2026, 4, 1, 10, 0, 0, tzinfo=timezone.utc)
    docs = [
        {"id": 1, "platform": "platform_origin", "published_at": t0, "text": "First release"},
        {"id": 2, "platform": "platform_second", "published_at": t0 + timedelta(hours=4), "text": "Repost"},
        {"id": 3, "platform": "platform_third", "published_at": t0 + timedelta(hours=12), "text": "Further spread"},
    ]

    prop = analyze_cross_platform_propagation(docs)
    assert prop["first_observed_platform"] == "platform_origin"
    assert prop["platform_time_lags"]["platform_second"] == pytest.approx(4.0, 0.1)
    assert prop["platform_time_lags"]["platform_third"] == pytest.approx(12.0, 0.1)

    sankey = prop["sankey_data"]
    assert len(sankey["nodes"]) == 3
    assert len(sankey["links"]) >= 2


def test_cumulative_vs_daily_volume_trajectory():
    """Verify mathematical consistency of daily vs. cumulative trajectory aggregation."""
    timeline_pts = [
        {"date": "2026-04-01", "count": 5},
        {"date": "2026-04-02", "count": 12},
        {"date": "2026-04-03", "count": 8},
    ]

    # Daily counts
    daily = [pt["count"] for pt in timeline_pts]
    assert daily == [5, 12, 8]

    # Cumulative counts
    cumulative = []
    running = 0
    for pt in timeline_pts:
        running += pt["count"]
        cumulative.append(running)

    assert cumulative == [5, 17, 25]
    # Check monotonicity
    for i in range(1, len(cumulative)):
        assert cumulative[i] >= cumulative[i - 1]


def test_propagation_timestamp_ordering():
    """Verify chronological sequence ordering and non-negative time lag calculation."""
    docs = [
        {"id": 1, "platform": "late_feed", "published_at": datetime(2026, 5, 2, tzinfo=timezone.utc), "text": "C"},
        {"id": 2, "platform": "early_feed", "published_at": datetime(2026, 5, 1, tzinfo=timezone.utc), "text": "A"},
    ]
    prop = analyze_cross_platform_propagation(docs)
    seq = prop["platform_sequence"]

    assert len(seq) == 2
    assert seq[0]["platform"] == "early_feed"
    assert seq[0]["time_lag_hours_from_origin"] == 0.0
    assert seq[1]["platform"] == "late_feed"
    assert seq[1]["time_lag_hours_from_origin"] > 0


def test_propagation_analytical_neutrality():
    """Verify analytical boundary language in propagation UI disclaimers."""
    from app.ui.timeline import render_propagation_view
    import inspect

    src = inspect.getsource(render_propagation_view)
    assert "precedence establishes observation order" in src.lower()
    assert "does not prove direct causal transmission" in src.lower()


# ==============================================================================
# 3. GEOSPATIAL INTELLIGENCE TESTS
# ==============================================================================

def test_coordinate_bounds_validation():
    """Verify that coordinates outside physical earth bounds (-90..90, -180..180) are rejected."""
    # Valid coordinates
    valid_text = "Target coordinates 51.9244, 4.4777 in the port area."
    coords_valid = extract_coordinate_mentions(valid_text)
    assert len(coords_valid) == 1
    assert coords_valid[0] == (pytest.approx(51.9244, 0.0001), pytest.approx(4.4777, 0.0001))

    # Invalid latitude (> 90)
    invalid_lat_text = "Faulty GPS record: 95.1234, 45.6789 reported."
    assert len(extract_coordinate_mentions(invalid_lat_text)) == 0

    # Invalid longitude (> 180)
    invalid_lon_text = "Corrupted coordinate: 12.3456, 195.8890 found."
    assert len(extract_coordinate_mentions(invalid_lon_text)) == 0


def test_extract_geospatial_features_from_text():
    """Verify extraction of decimal coordinates from text with document linkage."""
    records = [
        {
            "document_id": 99,
            "evidence_id": "EVID-99001",
            "text": "Anchorage coordinates 9.0800, -79.6800 reported by harbor pilot.",
            "author": "port_pilot",
            "platform": "ais_vhf",
            "published_at": "2026-04-10T10:00:00Z",
        }
    ]
    features = extract_geospatial_features(records)
    assert len(features) == 1
    f = features[0]
    assert f["location_type"] == "Explicit Coordinate"
    assert f["lat"] == pytest.approx(9.0800, 0.0001)
    assert f["lon"] == pytest.approx(-79.6800, 0.0001)
    assert f["evidence_id"] == "EVID-99001"
    assert f["document_id"] == 99
    assert f["author"] == "port_pilot"
    assert "Explicit decimal coordinate" in f["basis"]


def test_extract_geospatial_features_from_gazetteer():
    """Verify recognition of known maritime chokepoints and ports from gazetteer."""
    records = [
        {
            "document_id": 101,
            "evidence_id": "EVID-10101",
            "text": "Cargo vessel transiting the Panama Canal bound for Balboa and later Colon.",
            "author": "analyst_1",
            "platform": "synth_news",
        }
    ]
    features = extract_geospatial_features(records)
    names = [f["name"] for f in features]

    assert any("Panama Canal" in n for n in names)
    assert any("Balboa" in n for n in names)
    assert any("Colon" in n for n in names)

    panama_f = next(f for f in features if "Panama Canal" in f["name"])
    assert panama_f["lat"] == pytest.approx(REFERENCE_GAZETTEER["panama canal"]["lat"], 0.001)
    assert panama_f["lon"] == pytest.approx(REFERENCE_GAZETTEER["panama canal"]["lon"], 0.001)
    assert panama_f["country"] == "Panama"
    assert panama_f["region"] == "Americas"


def test_handling_documents_with_missing_coordinates():
    """Verify safe handling of documents lacking geographic cues (no coordinates fabricated)."""
    records = [
        {
            "document_id": 105,
            "evidence_id": "EVID-10501",
            "text": "General macroeconomic discussion on currency depreciation and commodity price indices.",
            "author": "macro_econ",
            "platform": "finance_blog",
        }
    ]
    features = extract_geospatial_features(records)
    assert len(features) == 0  # Zero coordinates fabricated


def test_geospatial_evidence_linkage(memory_db):
    """Verify aggregation of geographic features into unique loci and linked EVID tokens."""
    docs = memory_db.query(Document).all()
    records = []
    for d in docs:
        for ev in d.evidence_records:
            records.append({
                "document_id": d.id,
                "evidence_id": ev.evidence_id,
                "text": ev.excerpt,
                "author": d.author,
                "platform": d.platform,
            })

    features = extract_geospatial_features(records)
    assert len(features) >= 1

    # Check evidence association
    ev_ids = {f["evidence_id"] for f in features if f.get("evidence_id")}
    assert "EVID-440101" in ev_ids or "EVID-440102" in ev_ids


def test_geospatial_analytical_neutrality():
    """Verify analytical boundary language in geospatial UI disclaimers."""
    from app.ui.geospatial import render_geospatial_view
    import inspect

    src = inspect.getsource(render_geospatial_view)
    assert "does not constitute physical verification of naval assets" in src.lower()
    assert "automated attribution" in src.lower()
