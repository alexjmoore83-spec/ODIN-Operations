"""
Source validation and provenance evaluation.
Evaluates source reliability notes, domain categorization, and collection caveats.
"""

from typing import Dict, Any, Optional
from app.normalization.entity_normalizer import extract_domain

KNOWN_DOMAIN_CATEGORIES = {
    "reuters.com": {"category": "Wire Agency", "default_reliability": "Standard Commercial Press"},
    "apnews.com": {"category": "Wire Agency", "default_reliability": "Standard Commercial Press"},
    "bbc.com": {"category": "Public Broadcaster", "default_reliability": "Standard Commercial Press"},
    "gov": {"category": "Government Portal", "default_reliability": "Official Government Statement"},
    "org": {"category": "Institutional / NGO", "default_reliability": "Independent Organization"},
}


def evaluate_source_reliability(
    source_name: str,
    url: Optional[str] = None,
    platform: str = "web",
    analyst_note: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Evaluate source characteristics and suggest neutral analyst reliability flags.
    """
    domain = extract_domain(url or "")
    category = "Public Source"
    reliability_assessment = "Requires analyst verification of editorial standards"

    if domain:
        for known_d, info in KNOWN_DOMAIN_CATEGORIES.items():
            if known_d in domain:
                category = info["category"]
                reliability_assessment = info["default_reliability"]
                break

    if "synthetic" in platform.lower():
        category = "Synthetic / Demonstration Dataset"
        reliability_assessment = "Controlled demonstration simulation; not real-world telemetry."

    return {
        "source_name": source_name,
        "domain": domain,
        "platform": platform,
        "source_category": category,
        "suggested_reliability_note": analyst_note or reliability_assessment,
        "human_review_required": True,
    }
