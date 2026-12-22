"""Tests for Stage 4: NLP, Themes, and Narrative Lifecycle modules."""

import pytest
import numpy as np
from datetime import datetime, timezone, timedelta

from app.nlp.embeddings import get_embedder, LocalSemanticEmbedder
from app.nlp.keywords import extract_keywords_tfidf, extract_document_keywords
from app.nlp.entities import extract_entities_from_text
from app.nlp.clustering import cluster_embeddings
from app.nlp.themes import detect_emerging_themes
from app.nlp.claims import classify_document_stance
from app.nlp.narratives import calculate_narrative_lifecycle, analyze_narrative_profile


def test_local_embeddings():
    embedder = LocalSemanticEmbedder(dimension=64)
    texts = [
        "Critical maritime port infrastructure security incident.",
        "Harbor and maritime port logistics security update.",
        "A recipe for chocolate chip cookies with organic butter.",
    ]
    vecs = embedder.embed_documents(texts)
    assert vecs.shape[0] == 3
    assert vecs.shape[1] > 0

    # L2 normalized
    norm = np.linalg.norm(vecs[0])
    assert norm == pytest.approx(1.0, abs=0.01)

    # Semantic similarity: text 0 and 1 (both about maritime/port disruptions) should be closer than text 0 and 2 (cookies)
    sim_01 = embedder.compute_similarity(vecs[0], vecs[1])
    sim_02 = embedder.compute_similarity(vecs[0], vecs[2])
    assert sim_01 > sim_02


def test_keyword_extraction():
    docs = [
        "Satellite telemetry indicates anomalous positioning over Baltic Sea region.",
        "Baltic Sea communication cable experiences unexpected signal degradation.",
        "Regional maritime telemetry stations monitor Baltic Sea telemetry signals.",
    ]
    keywords = extract_keywords_tfidf(docs, top_k=5)
    kw_names = [k[0] for k in keywords]
    assert any("baltic" in k or "telemetry" in k for k in kw_names)


def test_entity_extraction():
    text = "Report by @intel_officer: #CyberAlert concerning alliance operations in Berlin via https://portal.example.org."
    entities = extract_entities_from_text(text)
    types = {e["type"] for e in entities}
    assert "ACCOUNT" in types
    assert "HASHTAG" in types
    assert "DOMAIN" in types
    assert "ORG" in types or "GPE" in types


def test_clustering_and_exemplars():
    texts = [
        "Port logistics delay in Rotterdam",
        "Rotterdam harbor cargo backlog",
        "Satellite orbital maneuvering",
        "Orbital trajectory telemetry analysis",
    ]
    embedder = get_embedder()
    vecs = embedder.embed_documents(texts)
    labels, exemplars = cluster_embeddings(vecs, n_clusters=2)
    assert len(labels) == 4
    assert len(exemplars) == 2


def test_theme_detection_metrics():
    now = datetime.now(timezone.utc)
    docs = [
        {
            "id": 1,
            "text": "Cyber disruption reported on maritime communication satellite channel.",
            "platform": "telegram_synth",
            "author": "analyst_1",
            "published_at": now - timedelta(hours=5),
        },
        {
            "id": 2,
            "text": "Satellite channel communication alert at port terminal.",
            "platform": "x_synth",
            "author": "analyst_2",
            "published_at": now - timedelta(hours=2),
        },
        {
            "id": 3,
            "text": "Routine weather forecasting for agricultural harvest in southern valley.",
            "platform": "rss_synth",
            "author": "weather_desk",
            "published_at": now - timedelta(days=10),
        },
    ]

    themes = detect_emerging_themes(docs, n_themes=2, time_window_hours=24)
    assert len(themes) == 2
    # Verify measurable fields exist
    for th in themes:
        assert "velocity" in th
        assert "acceleration" in th
        assert "cross_platform_count" in th
        assert "novelty_ratio" in th
        assert "emerging_score" in th


def test_narrative_lifecycle():
    now = datetime.now(timezone.utc)
    # Generate 10-day ramp up and decline
    docs = []
    for day in range(10):
        # Peak at day 5
        count = 10 - abs(day - 5)
        for i in range(count):
            docs.append({
                "id": len(docs) + 1,
                "text": "Claims regarding power grid vulnerability.",
                "platform": "forum_synth",
                "published_at": (now - timedelta(days=10 - day)).isoformat(),
            })

    lifecycle = calculate_narrative_lifecycle(docs)
    assert lifecycle["total_volume"] == len(docs)
    assert lifecycle["peak_volume"] >= 9
    assert lifecycle["duration_days"] >= 8
    assert lifecycle["lifecycle_phase"] in ["Peak", "Decline", "Amplification"]
