"""
Aggregate audience analysis: five kinds that must never be conflated.

  intended_audience       a QUALIFIED hypothesis from observable features (language, localisation, references, channels);
  observed_distribution   where the material actually appeared (sources, platforms, dates) in the collected data;
  measured_exposure       a lawful, defined metric (views, impressions, ...) with its source, definition and period;
  demonstrated_effect     a change in belief or behaviour shown by an appropriate research method;
  (availability is not exposure; engagement is not effect; follower counts, impressions, views, shares and likes are
  different measures and are stored under their own names.)

Analysis is aggregate only: no individual profiles, no inference of sensitive political attributes about identifiable people,
no ranking of individuals by presumed susceptibility.
"""

from __future__ import annotations

from collections import Counter
from typing import Iterable, Optional

METHOD_VERSION = "audience-rules-v1"

KINDS = ("intended_audience", "observed_distribution", "measured_exposure", "demonstrated_effect")
METRICS = {
    "followers": "Accounts following the source at a point in time. Not exposure to any specific item.",
    "impressions": "Times an item was displayed, as reported by the platform. One person may count many times.",
    "views": "Platform-defined views (definitions differ by platform and change over time).",
    "shares": "Reposts/shares. Engagement, not exposure or effect.",
    "likes": "Reactions. Engagement, not exposure or effect.",
    "comments": "Replies/comments. Engagement, not exposure or effect.",
    "reach_estimate": "A modelled estimate of unique people reached; record the model and its assumptions.",
}

PROHIBITED_SUBJECT_TYPES = {"person", "user", "individual"}


def validate_assessment(kind: str, *, subject_type: str, statement: str, confidence: str = "insufficient",
                        metric_name: Optional[str] = None, metric_value: Optional[float] = None,
                        metric_definition: Optional[str] = None, metric_source: Optional[str] = None,
                        research_method: Optional[str] = None) -> Optional[str]:
    """Return an error message or None."""
    if kind not in KINDS:
        return f"Unknown audience assessment kind '{kind}'."
    if subject_type in PROHIBITED_SUBJECT_TYPES:
        return "Audience analysis is aggregate only: individual people cannot be the subject of an audience assessment."
    if not (statement or "").strip():
        return "A statement is required."
    if kind == "measured_exposure":
        if metric_name not in METRICS:
            return f"Measured exposure needs a named metric: one of {', '.join(METRICS)}."
        if metric_value is None or not (metric_source or "").strip() or not (metric_definition or "").strip():
            return "Measured exposure needs a value, the metric's source and its definition."
    elif metric_name or metric_value is not None:
        return f"Metrics belong to 'measured_exposure' assessments, not '{kind}'."
    if kind == "demonstrated_effect" and confidence != "insufficient" and not (research_method or "").strip():
        return ("Effects on belief or behaviour need a research method (e.g. survey, experiment, panel study). "
                "High engagement or wide distribution does not demonstrate an effect.")
    if kind == "intended_audience" and confidence == "high":
        return "Intended audience is a hypothesis from observable features; 'high' confidence is not available for it."
    return None


def observed_distribution(rows: Iterable[dict]) -> dict:
    """
    ``rows``: dicts with ``platform``, ``source``, ``language``, ``published_at`` (datetime or None). Returns aggregate
    counts only. This describes AVAILABILITY in the collected data; it says nothing about who saw it.
    """
    rows = list(rows)
    dates = sorted(r["published_at"] for r in rows if r.get("published_at") is not None)
    return {
        "items": len(rows),
        "platforms": dict(Counter(r.get("platform") or "unknown" for r in rows).most_common()),
        "sources": dict(Counter(r.get("source") or "unknown" for r in rows).most_common(20)),
        "languages": dict(Counter(r.get("language") or "und" for r in rows).most_common()),
        "first_seen": dates[0].isoformat() if dates else None,
        "last_seen": dates[-1].isoformat() if dates else None,
        "undated_items": sum(1 for r in rows if r.get("published_at") is None),
        "caveat": "Observed in the collected data only. Availability is not exposure; collection coverage is incomplete.",
        "method_version": METHOD_VERSION,
    }


def intended_audience_signals(rows: Iterable[dict]) -> dict:
    """
    Observable features that can inform an intended-audience HYPOTHESIS: languages used, scripts, platforms. Produces
    signals, never a conclusion. Alternatives are always listed.
    """
    rows = list(rows)
    langs = Counter(r.get("language") or "und" for r in rows)
    plats = Counter(r.get("platform") or "unknown" for r in rows)
    signals = []
    if langs:
        top, n = langs.most_common(1)[0]
        signals.append(f"{n}/{len(rows)} items are in '{top}'.")
        if len(langs) > 1:
            signals.append("Multiple languages: " + ", ".join(f"{k} ({v})" for k, v in langs.most_common()))
    if plats:
        signals.append("Platforms: " + ", ".join(f"{k} ({v})" for k, v in plats.most_common()))
    return {
        "signals": signals,
        "alternatives": [
            "Language reflects the publisher's own language, not a chosen target audience.",
            "Content was translated or republished by third parties for their own audiences.",
            "Collection coverage over-represents some languages or platforms.",
        ],
        "status": "hypothesis_inputs_only",
        "method_version": METHOD_VERSION,
    }
