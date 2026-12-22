"""
Narrative analysis and lifecycle engine.
Computes narrative metrics, lifecycle stages (Emergence -> Growth -> Amplification -> Peak -> Decline),
trajectory, platform breakdown, and claim partitions.
"""

from datetime import datetime, timezone, timedelta
from typing import Dict, List, Any, Optional, Tuple
import pandas as pd
import numpy as np

from app.nlp.keywords import extract_keywords_tfidf
from app.nlp.claims import partition_narrative_claims
from app.nlp.entities import extract_entities_from_text
from app.core.logging import get_logger

logger = get_logger("nlp.narratives")


def calculate_narrative_lifecycle(
    documents: List[Dict[str, Any]],
    time_bin: str = "D",  # Daily bins
) -> Dict[str, Any]:
    """
    Calculate time-series metrics and lifecycle state for a narrative's documents:
    - first observation
    - growth rate
    - acceleration
    - peak timestamp & peak volume
    - duration
    - decline rate
    - current trajectory
    - lifecycle phase
    """
    if not documents:
        return {
            "first_observed": None,
            "latest_observed": None,
            "duration_days": 0,
            "total_volume": 0,
            "peak_timestamp": None,
            "peak_volume": 0,
            "growth_rate": 0.0,
            "acceleration": 0.0,
            "decline_rate": 0.0,
            "current_trajectory": "Dormant",
            "lifecycle_phase": "Emergence",
            "timeline": [],
        }

    df = pd.DataFrame(documents)
    if "published_at" not in df.columns:
        df["published_at"] = pd.NaT
    # Unparseable timestamps are excluded (reported) instead of aborting the whole lifecycle.
    df["published_at"] = pd.to_datetime(df["published_at"], utc=True, errors="coerce")
    invalid_timestamp_count = int(df["published_at"].isna().sum())
    df = df.dropna(subset=["published_at"])
    if df.empty:
        return {
            "first_observed": None,
            "latest_observed": None,
            "duration_days": 0,
            "total_volume": 0,
            "peak_timestamp": None,
            "peak_volume": 0,
            "growth_rate": 0.0,
            "acceleration": 0.0,
            "decline_rate": 0.0,
            "current_trajectory": "Dormant",
            "lifecycle_phase": "Emergence",
            "timeline": [],
            "records_without_valid_timestamp": invalid_timestamp_count,
        }
    df = df.sort_values("published_at")

    first_obs = df["published_at"].min()
    latest_obs = df["published_at"].max()
    duration_days = round((latest_obs - first_obs).total_seconds() / 86400.0, 1)

    # Time series bucketing
    df.set_index("published_at", inplace=True)
    ts_series = df.resample(time_bin).size()
    timeline = [
        {"date": ts.strftime("%Y-%m-%d"), "count": int(count)}
        for ts, count in ts_series.items()
    ]

    total_volume = len(df)
    counts = ts_series.values
    if len(counts) == 0:
        counts = np.array([total_volume])

    peak_idx = int(np.argmax(counts))
    peak_date = ts_series.index[peak_idx].strftime("%Y-%m-%d")
    peak_volume = int(counts[peak_idx])

    # Growth and acceleration
    # Compare first half vs second half or pre-peak vs post-peak
    if peak_idx > 0:
        pre_peak = counts[:peak_idx]
        growth_rate = round(float((peak_volume - pre_peak[0]) / max(len(pre_peak), 1)), 2)
    else:
        growth_rate = 0.0

    if peak_idx < len(counts) - 1:
        post_peak = counts[peak_idx:]
        decline_rate = round(float((peak_volume - post_peak[-1]) / max(len(post_peak), 1)), 2)
    else:
        decline_rate = 0.0

    # Acceleration: difference between recent rate of change and previous rate of change
    if len(counts) >= 3:
        diffs = np.diff(counts)
        acceleration = round(float(diffs[-1] - diffs[-2]), 2)
    else:
        acceleration = 0.0

    # Current trajectory & Lifecycle phase
    # Phases: Emergence -> Growth -> Amplification -> Peak -> Decline
    recent_window = counts[-min(3, len(counts)):]
    recent_trend = np.mean(np.diff(recent_window)) if len(recent_window) > 1 else 0

    if total_volume < 10 or duration_days <= 2:
        lifecycle_phase = "Emergence"
        current_trajectory = "Emerging"
    elif peak_idx == len(counts) - 1:
        if recent_trend > 5:
            lifecycle_phase = "Amplification"
            current_trajectory = "Accelerating"
        else:
            lifecycle_phase = "Growth"
            current_trajectory = "Growing"
    elif peak_idx >= len(counts) - 3:
        lifecycle_phase = "Peak"
        current_trajectory = "Peaking"
    else:
        lifecycle_phase = "Decline"
        current_trajectory = "Declining" if decline_rate > 0 else "Dormant"

    return {
        "first_observed": first_obs.isoformat(),
        "latest_observed": latest_obs.isoformat(),
        "duration_days": duration_days,
        "total_volume": int(total_volume),
        "peak_timestamp": peak_date,
        "peak_volume": peak_volume,
        "growth_rate": growth_rate,
        "acceleration": acceleration,
        "decline_rate": decline_rate,
        "current_trajectory": current_trajectory,
        "lifecycle_phase": lifecycle_phase,
        "timeline": timeline,
        "records_without_valid_timestamp": invalid_timestamp_count,
    }


def analyze_narrative_profile(
    narrative_id: int,
    name: str,
    description: str,
    documents: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Generate complete analytical profile for a narrative, including lifecycle,
    associated entities, platforms, keywords, and supporting vs opposing claims.
    """
    texts = [d.get("text", "") for d in documents]
    keywords = [k for k, _ in extract_keywords_tfidf(texts, top_k=8)]

    # Lifecycle metrics
    lifecycle = calculate_narrative_lifecycle(documents)

    # Platforms distribution
    plat_counts: Dict[str, int] = {}
    for d in documents:
        p = d.get("platform", "unknown")
        plat_counts[p] = plat_counts.get(p, 0) + 1

    # Extract associated entities
    entity_counts: Dict[str, int] = {}
    for d in documents:
        ents = extract_entities_from_text(d.get("text", ""))
        for e in ents:
            k = f"{e['type']}:{e['canonical_name']}"
            entity_counts[k] = entity_counts.get(k, 0) + 1

    top_entities = sorted(entity_counts.items(), key=lambda x: x[1], reverse=True)[:10]

    # Stance partitioning
    claims = partition_narrative_claims(documents, keywords)

    return {
        "narrative_id": narrative_id,
        "name": name,
        "description": description,
        "keywords": keywords,
        "lifecycle": lifecycle,
        "platform_distribution": plat_counts,
        "top_entities": [{"entity": k, "count": v} for k, v in top_entities],
        "supporting_count": len(claims["supporting"]),
        "opposing_count": len(claims["opposing"]),
        "neutral_count": len(claims["neutral"]),
        "representative_supporting": claims["supporting"][:3],
        "representative_opposing": claims["opposing"][:3],
        "total_documents": len(documents),
        "confidence": 0.85,
        "limitations": "Analysis based on collected open sources; non-exhaustive sample across unmonitored channels.",
    }
