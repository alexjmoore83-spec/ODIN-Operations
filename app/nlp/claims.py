"""
Claim extraction and stance / contradiction detection.
Distinguishes supporting assertions from opposing / counter-claims.
"""

import re
from typing import Dict, List, Any

# Stance markers indicating contradiction, debunking, or opposition
# Verb families are matched across inflections (refute/refutes/refuted/refuting, deny/denies/
# denied/denying, reject..., debunk...). Previously only some inflections were listed, so e.g.
# "refuting seizure rumors" was not recognised while "refuted" was.
CONTRADICTION_PATTERNS = [
    re.compile(r"\b(false|debunk(?:s|ed|ing)?|unverified|disproven|refut(?:e|es|ed|ing)|unsubstantiated|misleading|fabricated)\b", re.I),
    re.compile(r"\b(contrary to|no evidence|fact[ -]check|den(?:y|ies|ied|ying)|reject(?:s|ed|ing)?)\b", re.I),
    re.compile(r"\b(incorrect|inaccurate|distortion|hoax)\b", re.I),
]


def classify_document_stance(text: str, narrative_keywords: List[str]) -> str:
    """
    Classify stance toward a narrative as 'supporting', 'opposing', or 'neutral_reporting'.
    """
    if not text:
        return "neutral_reporting"

    # Check for contradiction markers
    contradiction_hits = sum(1 for pat in CONTRADICTION_PATTERNS if pat.search(text))

    if contradiction_hits >= 1:
        return "opposing"

    # Check if text strongly asserts narrative keywords
    if narrative_keywords:
        kw_matches = sum(1 for kw in narrative_keywords if kw.lower() in text.lower())
        if kw_matches >= 2:
            return "supporting"

    return "neutral_reporting"


def partition_narrative_claims(
    documents: List[Dict[str, Any]],
    narrative_keywords: List[str],
) -> Dict[str, List[Dict[str, Any]]]:
    """Partition documents into supporting, opposing, and neutral groups."""
    supporting = []
    opposing = []
    neutral = []

    for doc in documents:
        stance = classify_document_stance(doc.get("text", ""), narrative_keywords)
        doc_entry = {**doc, "stance": stance}
        if stance == "supporting":
            supporting.append(doc_entry)
        elif stance == "opposing":
            opposing.append(doc_entry)
        else:
            neutral.append(doc_entry)

    return {
        "supporting": supporting,
        "opposing": opposing,
        "neutral": neutral,
    }
