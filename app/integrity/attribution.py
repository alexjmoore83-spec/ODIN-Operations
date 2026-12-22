"""
Evidence-based attribution: typed relationship claims and a documented qualitative confidence framework.

An attribution hypothesis states ONE specific relationship between a subject (account, website, outlet, activity) and an
actor. The relationship types are distinct claims and are never inferred from one another (e.g. reusing a state outlet's
content does not establish operation or control; shared hosting does not establish common ownership).

Confidence is qualitative and rule-bounded (no numeric probability is produced):
  insufficient  no supporting evidence, or support comes from a single category that cannot establish the relationship;
  low           some supporting evidence, but from one category or not independent, or contradicting evidence exists;
  moderate      independent support from >= 2 evidence categories, no unaddressed contradicting evidence, unproven links listed;
  high          analyst-only: requires documentary/organizational/financial evidence directly establishing the relationship,
                >= 3 independent items across >= 2 categories, no contradicting evidence, and a methodology statement.
``assess_confidence`` returns the MAXIMUM level the evidence permits; an analyst may choose a lower level, and only an
analyst may record "high".
"""

from __future__ import annotations

from typing import Iterable, Optional

METHOD_VERSION = "attrib-rules-v1"

RELATIONSHIP_TYPES = {
    "content_origin": "The content originated with the actor (first creation), not merely that it was published by them.",
    "publisher": "The actor published or republished the content.",
    "operator": "The actor operates the account, site or asset.",
    "operational_relationship": "The actor and subject coordinate operationally (shared tasking or timing), short of control.",
    "affiliation": "The subject is organizationally affiliated with the actor.",
    "ownership": "The actor owns the subject (legal or beneficial ownership).",
    "funding": "The actor funds the subject.",
    "sponsorship": "The actor sponsors the activity (commissions or pays for it).",
    "direction": "The actor directs the activity.",
    "authorization": "The actor authorised the activity.",
    "state_control": "A state controls the subject or activity.",
}

EVIDENCE_CATEGORIES = ("technical", "behavioral", "content", "contextual", "organizational", "documentary", "financial")

# Categories that can DIRECTLY establish each relationship (others can only corroborate).
DIRECT_CATEGORIES = {
    "content_origin": {"documentary", "technical"},
    "publisher": {"documentary", "content"},
    "operator": {"technical", "documentary", "organizational"},
    "operational_relationship": {"behavioral", "documentary", "technical"},
    "affiliation": {"organizational", "documentary"},
    "ownership": {"documentary", "financial", "organizational"},
    "funding": {"financial", "documentary"},
    "sponsorship": {"financial", "documentary"},
    "direction": {"documentary", "organizational"},
    "authorization": {"documentary"},
    "state_control": {"documentary", "organizational", "financial"},
}

WARNINGS = {
    "content": "Content or narrative similarity can show alignment or reuse; it does not by itself establish who operates, "
               "funds or directs a source.",
    "behavioral": "Behavioral signals (timing, repetition) can indicate coordination; they do not identify the coordinator.",
    "technical": "Shared technical infrastructure (hosting, analytics IDs) is a lead; shared providers are common and do not "
                 "by themselves prove common ownership or control.",
    "contextual": "Context (geopolitical interest, timing with events) can motivate a hypothesis but cannot confirm one.",
}

CONFIDENCE_ORDER = ("insufficient", "low", "moderate", "high")


def _independent(items: list[dict]) -> int:
    keys = set()
    for i, it in enumerate(items):
        keys.add(it.get("independence_key") or it.get("evidence_token") or it.get("external_reference")
                 or (f"doc:{it['document_id']}" if it.get("document_id") else f"item:{i}"))
    return len(keys)


def assess_confidence(relationship_type: str, evidence: Iterable[dict], methodology: Optional[str] = None) -> dict:
    """Return {"max_confidence", "reasons", "warnings", "direct_support", "supporting_categories", ...}."""
    if relationship_type not in RELATIONSHIP_TYPES:
        raise ValueError(f"Unknown relationship type '{relationship_type}'.")
    ev = list(evidence)
    sup = [e for e in ev if e.get("stance") == "supports"]
    con = [e for e in ev if e.get("stance") == "contradicts"]
    cats = sorted({e.get("category") for e in sup if e.get("category")})
    direct = sorted(set(cats) & DIRECT_CATEGORIES[relationship_type])
    n_ind = _independent(sup)
    reasons, warnings = [], []
    for c in cats:
        if c in WARNINGS and c not in DIRECT_CATEGORIES[relationship_type]:
            warnings.append(WARNINGS[c])

    if not sup:
        level = "insufficient"
        reasons.append("No supporting evidence is recorded.")
    elif not direct:
        level = "low" if n_ind >= 2 else "insufficient"
        reasons.append(f"No evidence from a category that can directly establish '{relationship_type}' "
                       f"({', '.join(sorted(DIRECT_CATEGORIES[relationship_type]))}).")
    elif len(cats) >= 2 and n_ind >= 2 and not con:
        level = "moderate"
        reasons.append(f"{n_ind} independent supporting item(s) across {len(cats)} categories including direct evidence "
                       f"({', '.join(direct)}); no contradicting evidence recorded.")
        if (n_ind >= 3 and set(direct) & {"documentary", "financial", "organizational"} and (methodology or "").strip()):
            reasons.append("Evidence would permit 'high' if an analyst judges source quality sufficient (analyst-only).")
    else:
        level = "low"
        reasons.append(f"Direct evidence present ({', '.join(direct)}) but support is from {len(cats)} category(ies) "
                       f"with {n_ind} independent item(s).")
    if con:
        if level == "moderate":
            level = "low"
        reasons.append(f"{len(con)} contradicting item(s) recorded; these must be addressed before confidence can rise.")
    return {
        "relationship_type": relationship_type,
        "max_confidence": level,
        "high_permitted_for_analyst": any("permit 'high'" in r for r in reasons),
        "supporting_categories": cats,
        "direct_categories_present": direct,
        "independent_supporting_items": n_ind,
        "contradicting_items": len(con),
        "reasons": reasons,
        "warnings": warnings,
        "method_version": METHOD_VERSION,
    }


def validate_confidence_choice(chosen: str, assessment: dict, by_analyst: bool) -> Optional[str]:
    if chosen not in CONFIDENCE_ORDER:
        return f"Unknown confidence '{chosen}'."
    if chosen == "high":
        if not by_analyst:
            return "Only an analyst may record 'high' confidence."
        if not assessment.get("high_permitted_for_analyst"):
            return ("'high' requires direct documentary, organizational or financial evidence, >= 3 independent items across "
                    ">= 2 categories, no contradicting evidence, and a methodology statement.")
        return None
    if CONFIDENCE_ORDER.index(chosen) > CONFIDENCE_ORDER.index(assessment["max_confidence"]):
        return (f"The recorded evidence supports at most '{assessment['max_confidence']}' confidence; "
                "add evidence or choose a lower level.")
    return None
