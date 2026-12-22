"""
Cross-platform information propagation engine.
Models temporal appearance, sequence, cross-platform migration, time lag,
and Sankey flows using neutral analytical phrasing.
"""

from datetime import datetime, timezone
from typing import Dict, List, Any, Optional, Tuple
from collections import defaultdict
import pandas as pd
import numpy as np

from app.core.logging import get_logger

logger = get_logger("network.propagation")


def unpack_propagation_records(records: List[Any]) -> List[Dict[str, Any]]:
    """
    Unpack Document models (with appearances), DocumentAppearance models,
    or dictionaries into a unified list of propagation telemetry dictionaries.
    """
    unpacked = []
    for item in records or []:
        # 1. Document model with appearances
        if hasattr(item, "appearances") and item.appearances:
            for app in item.appearances:
                unpacked.append({
                    "id": item.id,
                    "appearance_id": app.id,
                    "platform": app.platform,
                    "published_at": app.publication_timestamp,
                    "author": app.author,
                    "source_name": app.source.name if app.source else app.platform,
                    "url": app.url,
                    "text": getattr(item, "text", ""),
                })
        # 2. DocumentAppearance model directly
        elif hasattr(item, "publication_timestamp") and hasattr(item, "platform") and hasattr(item, "document_id"):
            unpacked.append({
                "id": item.document_id,
                "appearance_id": item.id,
                "platform": item.platform,
                "published_at": item.publication_timestamp,
                "author": item.author,
                "source_name": item.source.name if getattr(item, "source", None) else item.platform,
                "url": item.url,
                "text": getattr(item.document, "text", "") if getattr(item, "document", None) else "",
            })
        # 3. Document model without appearances
        elif hasattr(item, "publication_timestamp") and hasattr(item, "platform"):
            unpacked.append({
                "id": getattr(item, "id", None),
                "appearance_id": None,
                "platform": item.platform,
                "published_at": item.publication_timestamp,
                "author": getattr(item, "author", "unknown"),
                "source_name": item.source.name if getattr(item, "source", None) else item.platform,
                "url": getattr(item, "url", ""),
                "text": getattr(item, "text", ""),
            })
        # 4. Standard dictionary
        elif isinstance(item, dict):
            unpacked.append(dict(item))
    return unpacked


def analyze_cross_platform_propagation(
    documents: List[Any],
    time_bin: str = "12h",
) -> Dict[str, Any]:
    """
    Analyze how content and narratives propagate across platforms over time.
    Calculates:
    - First appearance platform and timestamp
    - Subsequent platforms and observed time lag (in hours)
    - Platform-to-platform transition matrix / Sankey flows
    - Growth velocity per platform
    """
    normalized_records = unpack_propagation_records(documents)
    if not normalized_records:
        return {
            "first_observed_platform": None,
            "first_observed_timestamp": None,
            "platform_sequence": [],
            "platform_time_lags": {},
            "sankey_data": {"nodes": [], "links": []},
            "timeline_by_platform": {},
            "fastest_growing_platform": None,
            "analytical_note": "No document telemetry available in current collection scope.",
        }

    df = pd.DataFrame(normalized_records)
    if "published_at" not in df.columns or "platform" not in df.columns:
        return {
            "first_observed_platform": None,
            "first_observed_timestamp": None,
            "platform_sequence": [],
            "platform_time_lags": {},
            "sankey_data": {"nodes": [], "links": []},
            "timeline_by_platform": {},
            "fastest_growing_platform": None,
            "analytical_note": "Required telemetry fields ('platform', 'published_at') not present in documents.",
        }

    df["published_at"] = pd.to_datetime(df["published_at"], utc=True, errors="coerce")
    df = df.dropna(subset=["published_at", "platform"])
    if df.empty:
        return {
            "first_observed_platform": None,
            "first_observed_timestamp": None,
            "platform_sequence": [],
            "platform_time_lags": {},
            "sankey_data": {"nodes": [], "links": []},
            "timeline_by_platform": {},
            "fastest_growing_platform": None,
            "analytical_note": "No valid publication timestamps found in documents for propagation analysis.",
        }

    df = df.sort_values("published_at")

    # Platform first appearance
    first_obs_by_platform = df.groupby("platform")["published_at"].min().sort_values()
    first_platform = first_obs_by_platform.index[0]
    first_timestamp = first_obs_by_platform.iloc[0]

    platform_sequence = []
    platform_time_lags = {}

    for plat, ts in first_obs_by_platform.items():
        lag_hours = round((ts - first_timestamp).total_seconds() / 3600.0, 1)
        platform_time_lags[plat] = lag_hours
        platform_sequence.append({
            "platform": plat,
            "first_seen": ts.isoformat(),
            "time_lag_hours_from_origin": lag_hours,
            "relationship_to_origin": "Originating platform" if lag_hours == 0 else f"Temporally preceded by {first_platform} (+{lag_hours}h)",
        })

    # Timeline by platform
    df.set_index("published_at", inplace=True)
    timeline_by_platform = {}
    growth_rates = {}

    for plat, group in df.groupby("platform"):
        resampled = group.resample("1D").size()
        timeline_by_platform[plat] = [
            {"date": ts.strftime("%Y-%m-%d"), "count": int(c)} for ts, c in resampled.items()
        ]
        counts = resampled.values
        if len(counts) > 1:
            growth_rates[plat] = float(np.max(counts) - counts[0])
        else:
            growth_rates[plat] = float(len(group))

    fastest_growing = max(growth_rates.items(), key=lambda x: x[1])[0] if growth_rates else first_platform

    # Generate Sankey transition flows between sequential platform adoptions
    platforms_list = list(first_obs_by_platform.index)
    nodes = [{"name": p} for p in platforms_list]
    links = []

    # Map sequential flow: from earlier platform to each subsequently appearing platform
    if len(platforms_list) > 1:
        origin = platforms_list[0]
        origin_idx = 0
        for i in range(1, len(platforms_list)):
            target = platforms_list[i]
            target_idx = i
            target_vol = len(df[df["platform"] == target])
            links.append({
                "source": origin_idx,
                "target": target_idx,
                "source_name": origin,
                "target_name": target,
                "value": int(target_vol),
                "lag_hours": platform_time_lags[target],
            })

    return {
        "first_observed_platform": first_platform,
        "first_observed_timestamp": first_timestamp.isoformat(),
        "platform_sequence": platform_sequence,
        "platform_time_lags": platform_time_lags,
        "sankey_data": {"nodes": nodes, "links": links},
        "timeline_by_platform": timeline_by_platform,
        "fastest_growing_platform": fastest_growing,
        "analytical_note": (
            f"Content was first observed on {first_platform}, followed by subsequent appearance on "
            f"{', '.join(platforms_list[1:]) if len(platforms_list) > 1 else 'no other monitored platforms'}. "
            "Temporal precedence does not establish technical causation."
        ),
    }


def analyze_canonical_document_propagation(
    document: Any,
) -> Dict[str, Any]:
    """
    Analyze cross-platform propagation of a single canonical Document across its multiple appearances.
    Represents chronological sequence: Appearance A -> Appearance B -> Appearance C.
    Enforces epistemic boundary: propagation sequence != causality or intent.
    """
    appearances = []
    if hasattr(document, "appearances") and document.appearances:
        appearances = list(document.appearances)
    elif isinstance(document, dict) and "appearances" in document:
        appearances = document["appearances"]
    elif hasattr(document, "id"):
        appearances = [document]

    records = unpack_propagation_records(appearances if appearances else [document])
    result = analyze_cross_platform_propagation(records)
    result["canonical_document_id"] = getattr(document, "id", None) if not isinstance(document, dict) else document.get("id")
    result["total_appearances_observed"] = len(records)
    result["epistemic_boundary"] = (
        "EPISTEMIC NOTICE: Chronological appearance sequencing identifies observation order "
        "across monitored feeds. It does NOT establish direct technical causation or intent."
    )
    return result

