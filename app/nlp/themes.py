"""
Theme detection and emerging topic engine.
Calculates measurable factors: volume, velocity, acceleration, novelty, cross-platform spread,
and computes transparent emerging theme scores.
"""

from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Optional
import numpy as np
import pandas as pd
from collections import Counter

from app.nlp.keywords import extract_keywords_tfidf, clean_text_for_nlp
from app.nlp.clustering import cluster_embeddings
from app.nlp.embeddings import get_embedder, LocalSemanticEmbedder  # noqa: F401 (get_embedder kept for back-compat imports)
from app.core.logging import get_logger

logger = get_logger("nlp.themes")


def detect_emerging_themes(
    documents: List[Dict[str, Any]],
    n_themes: int = 5,
    time_window_hours: int = 72,
    reference_time: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """
    Detect emerging themes from a collection of documents using statistically sound metrics.
    Documents must have: 'id', 'text', 'platform', 'author', 'published_at'.
    
    Statistical guarantees:
    1. Zero-volume prior period does not substitute raw count for a rate-of-change multiplier.
    2. Acceleration represents the true second difference across equal-length time intervals
       (or is explicitly marked N/A when temporal horizon is insufficient).
    3. Small-sample penalty dampens scores for clusters with fewer than 5 documents.
    4. Text is cleaned of synthetic transparency markers prior to embedding and keyword extraction.
    5. Emerging score is a relative volume/velocity activity index (0.0–1.0) and does not imply
       factual truth, coordination, or foreign influence attribution.
    """
    if not documents:
        return []

    df = pd.DataFrame(documents)
    if "published_at" not in df.columns or df["published_at"].isnull().all():
        df["published_at"] = pd.NaT
        has_valid_timestamps = False
    else:
        df["published_at"] = pd.to_datetime(df["published_at"], utc=True, errors="coerce")
        has_valid_timestamps = not df["published_at"].dropna().empty

    # Clean transparency/fixture markers and publisher suffixes before semantic embedding
    cleaned_texts = [clean_text_for_nlp(str(t)) for t in df["text"].tolist()]
    # A fresh embedder is fitted on *this* corpus. The process-wide singleton returned by
    # get_embedder() is fitted only once (on whichever corpus is embedded first, e.g. the RAG
    # index), so reusing it here projected unrelated corpora into a stale vocabulary, often
    # yielding all-zero vectors and making theme clusters depend on call order.
    embedder = LocalSemanticEmbedder()
    embeddings = embedder.embed_documents(cleaned_texts)

    actual_themes = min(n_themes, len(df))
    labels, exemplars = cluster_embeddings(embeddings, n_clusters=actual_themes)
    df["theme_cluster"] = labels

    if has_valid_timestamps:
        now = reference_time or df["published_at"].dropna().max()
        recent_cutoff = now - timedelta(hours=time_window_hours)
        prior_cutoff = recent_cutoff - timedelta(hours=time_window_hours)
        baseline_cutoff = prior_cutoff - timedelta(hours=time_window_hours)
        earliest_time = df["published_at"].dropna().min()
        has_baseline_window = (earliest_time <= baseline_cutoff)
    else:
        now = datetime.now(timezone.utc)
        recent_cutoff = now
        prior_cutoff = now
        baseline_cutoff = now
        has_baseline_window = False

    theme_profiles = []

    for cluster_id in range(actual_themes):
        cluster_docs = df[df["theme_cluster"] == cluster_id]
        if cluster_docs.empty:
            continue

        total_volume = len(cluster_docs)
        if has_valid_timestamps:
            recent_volume = len(cluster_docs[cluster_docs["published_at"].notna() & (cluster_docs["published_at"] >= recent_cutoff)])
            prior_volume = len(cluster_docs[cluster_docs["published_at"].notna() & (cluster_docs["published_at"] >= prior_cutoff) & (cluster_docs["published_at"] < recent_cutoff)])
            baseline_volume = (
                len(cluster_docs[cluster_docs["published_at"].notna() & (cluster_docs["published_at"] >= baseline_cutoff) & (cluster_docs["published_at"] < prior_cutoff)])
                if has_baseline_window
                else 0
            )
        else:
            recent_volume = 0
            prior_volume = 0
            baseline_volume = 0

        volume_delta = recent_volume - prior_volume

        # 1. Statistically sound velocity (rate of change between prior and recent windows)
        if not has_valid_timestamps:
            velocity = None
            velocity_status = "missing_timestamps"
            velocity_display = "N/A"
        elif prior_volume > 0:
            velocity = round((recent_volume - prior_volume) / float(prior_volume), 2)
            velocity_status = "measured"
            velocity_display = f"{velocity:+.1f}x"
        elif recent_volume > 0:
            # Undefined rate from zero baseline; explicitly represented as newly observed
            velocity = None
            velocity_status = "newly_observed"
            velocity_display = "New"
        else:
            velocity = None
            velocity_status = "inactive"
            velocity_display = "N/A"

        # 2. Statistically sound acceleration (second difference across comparable windows)
        # Acceleration is only presented when comparable temporal history exists.
        # If cluster has zero prior and zero baseline, acceleration is undefined (insufficient history).
        if not has_valid_timestamps:
            acceleration = None
            acceleration_status = "unavailable"
            acceleration_display = "N/A"
        elif has_baseline_window and (prior_volume > 0 or baseline_volume > 0):
            # Delta_2 - Delta_1 = (recent - prior) - (prior - baseline)
            acceleration = float(recent_volume - 2 * prior_volume + baseline_volume)
            acceleration_status = "measured"
            acceleration_display = f"{acceleration:+.0f}"
        elif has_baseline_window:
            acceleration = None
            acceleration_status = "insufficient_history"
            acceleration_display = "N/A"
        else:
            acceleration = None
            acceleration_status = "unavailable"
            acceleration_display = "N/A"

        # Cross-platform presence
        platforms = cluster_docs["platform"].unique().tolist()
        cross_platform_count = len(platforms)

        # Novelty: proportion of documents published in the recent window
        novelty_ratio = recent_volume / float(total_volume) if total_volume > 0 else 0.0

        # 3. Transparent composite Emerging Theme Score:
        # Rate factor: measured relative growth if available, else smoothed rate for newly emergent topics
        if velocity is not None and prior_volume > 0:
            norm_velocity = min(max(velocity, 0.0) / 4.0, 1.0)
        else:
            smoothed_growth = recent_volume / 2.0  # pseudocount smoothing
            norm_velocity = min(smoothed_growth / 4.0, 1.0)

        norm_cross = min(cross_platform_count / 3.0, 1.0)
        norm_novelty = novelty_ratio
        norm_volume = min(total_volume / 50.0, 1.0)

        # Sample size uncertainty dampener for very small samples (< 5 docs)
        sample_penalty = max(total_volume / 5.0, 0.2) if total_volume < 5 else 1.0
        sample_size_status = "sparse" if total_volume < 5 else "adequate"
        data_sufficiency = "sufficient" if total_volume >= 2 else "insufficient"

        raw_score = (
            0.35 * norm_velocity + 0.25 * norm_novelty + 0.25 * norm_cross + 0.15 * norm_volume
        ) * sample_penalty

        emerging_score = round(min(max(raw_score, 0.0), 1.0), 3)

        # Syndicated story tracking
        if "content_hash" in cluster_docs.columns:
            unique_stories = int(cluster_docs["content_hash"].nunique())
            syndication_ratio = round(float(total_volume) / float(unique_stories), 2) if unique_stories > 0 else 1.0
        else:
            unique_stories = int(total_volume)
            syndication_ratio = 1.0

        # Extract top keywords from pre-cleaned cluster texts
        cluster_texts = [clean_text_for_nlp(str(t)) for t in cluster_docs["text"].tolist()]
        keywords = [k for k, _ in extract_keywords_tfidf(cluster_texts, top_k=6)]
        exemplar_idx = exemplars[cluster_id] if cluster_id < len(exemplars) else 0
        exemplar_doc = df.iloc[exemplar_idx].to_dict()

        # Generate descriptive theme title from top keywords
        title = " / ".join(keywords[:3]).title() if keywords else f"Theme Cluster {cluster_id + 1}"

        theme_profiles.append({
            "cluster_id": cluster_id,
            "title": title,
            "total_volume": int(total_volume),
            "recent_volume": int(recent_volume),
            "prior_volume": int(prior_volume),
            "volume_delta": int(volume_delta),
            "velocity": velocity,
            "velocity_display": velocity_display,
            "velocity_status": velocity_status,
            "acceleration": acceleration,
            "acceleration_display": acceleration_display,
            "acceleration_status": acceleration_status,
            "cross_platform_count": int(cross_platform_count),
            "platforms": platforms,
            "novelty_ratio": round(float(novelty_ratio), 3),
            "emerging_score": float(emerging_score),
            "keywords": keywords,
            "exemplar_text": clean_text_for_nlp(str(exemplar_doc.get("text", ""))),
            "exemplar_id": exemplar_doc.get("id"),
            "unique_stories": unique_stories,
            "syndication_ratio": syndication_ratio,
            "sample_size_status": sample_size_status,
            "data_sufficiency": data_sufficiency,
            # Additive (v2 validation): member document ids so cluster assignments are auditable.
            "document_ids": (
                [v.item() if hasattr(v, "item") else v for v in cluster_docs["id"].tolist()]
                if "id" in cluster_docs.columns
                else []
            ),
        })

    # Sort descending by emerging score
    theme_profiles.sort(key=lambda x: x["emerging_score"], reverse=True)
    return theme_profiles
