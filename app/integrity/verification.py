"""
Claim-verification taxonomy and evidence assessment (deterministic, documented).

The software never decides that a claim is true or false on its own. It
  * records which statuses exist and what each one means (``VERIFICATION_STATUSES``),
  * summarises the evidence an analyst (or a method) linked to a claim, counting INDEPENDENT corroboration only
    (links sharing an ``independence_key``, e.g. the same wire report or press release, count once), and
  * SUGGESTS a status from that evidence, with the rules spelled out in ``suggest_status``.

An analyst's decision always wins (``validate_status_change``). Key rules from the mission brief:
  * "unverified" / "insufficient evidence" are never turned into "contradicted" by the absence of support;
  * non-factual statements (opinion, prediction, question, ...) get "not_verifiable", not a truth value;
  * a model's wording is never evidence: only linked, inspectable evidence counts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional

METHOD_VERSION = "verify-rules-v1"

VERIFICATION_STATUSES = {
    "supported": "Supported by available, independent evidence.",
    "contradicted": "Contradicted by available, independent evidence.",
    "partly_supported": "Some elements supported, others not supported or contradicted.",
    "misleading_context": "Elements may be accurate but material context is missing or the framing misleads.",
    "outdated": "Was accurate for an earlier time but is presented without important temporal context.",
    "disputed": "Credible sources disagree; the evidence does not settle the question.",
    "unverified": "No adequate evidence either way has been examined yet.",
    "insufficient_evidence": "Evidence was examined but is not enough to support or contradict the claim.",
    "not_verifiable": "Not a verifiable factual claim (opinion, prediction, question, rhetoric, satire).",
    "requires_review": "Automatically extracted; no analyst has assessed it.",
}

# Statuses only a human may set: they assert something about the world that rules cannot establish.
ANALYST_ONLY = {"misleading_context", "outdated", "partly_supported"}

CONFIDENCE_LEVELS = ("insufficient", "low", "moderate", "high")

RELATIONS = ("supports", "contradicts", "context", "mentions")

NON_FACTUAL_TYPES = {"opinion", "prediction", "question", "rhetorical", "satire_marker"}


@dataclass
class EvidenceSummary:
    supporting: int = 0
    contradicting: int = 0
    independent_supporting: int = 0
    independent_contradicting: int = 0
    context: int = 0
    duplicate_groups: list = field(default_factory=list)  # [(independence_key, n_links)] where n_links > 1
    notes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def summarise_evidence(links: Iterable[dict]) -> EvidenceSummary:
    """
    ``links``: dicts with ``relation`` and optional ``independence_key`` / ``evidence_token`` / ``document_id`` /
    ``external_reference``. Links without an independence key are treated as independent of each other ONLY if they point
    to different items; two links to the same token/document count once.
    """
    s = EvidenceSummary()
    seen_support: dict = {}
    seen_contra: dict = {}
    for ln in links:
        rel = ln.get("relation")
        item_key = ln.get("independence_key") or ln.get("evidence_token") or (
            f"doc:{ln['document_id']}" if ln.get("document_id") else None) or ln.get("external_reference") or f"link:{id(ln)}"
        if rel == "supports":
            s.supporting += 1
            seen_support[item_key] = seen_support.get(item_key, 0) + 1
        elif rel == "contradicts":
            s.contradicting += 1
            seen_contra[item_key] = seen_contra.get(item_key, 0) + 1
        elif rel == "context":
            s.context += 1
    s.independent_supporting = len(seen_support)
    s.independent_contradicting = len(seen_contra)
    for k, n in list(seen_support.items()) + list(seen_contra.items()):
        if n > 1:
            s.duplicate_groups.append((k, n))
    if s.duplicate_groups:
        s.notes.append(
            f"{sum(n for _, n in s.duplicate_groups) - len(s.duplicate_groups)} link(s) share an origin with another link "
            "(same wire report, press release, post or document) and are not counted as independent corroboration")
    return s


def suggest_status(statement_type: str, summary: EvidenceSummary) -> tuple[str, str, str]:
    """
    Return (status, confidence, rationale). A SUGGESTION from linked evidence only; never from a model's wording.
    Rules:
      * non-factual statement types -> not_verifiable;
      * no linked evidence -> unverified (never "contradicted");
      * independent support AND independent contradiction -> disputed;
      * >= 2 independent supporting, no contradiction -> supported (moderate); 1 -> supported (low);
      * >= 2 independent contradicting, no support -> contradicted (moderate); 1 -> contradicted (low);
      * only context links -> insufficient_evidence.
    "high" confidence is never suggested automatically: it requires analyst judgement of source quality.
    """
    if statement_type in NON_FACTUAL_TYPES:
        return "not_verifiable", "insufficient", f"Statement type '{statement_type}' is not a verifiable factual claim."
    sup, con = summary.independent_supporting, summary.independent_contradicting
    if sup == 0 and con == 0:
        if summary.context:
            return ("insufficient_evidence", "insufficient",
                    "Only context evidence is linked; nothing supports or contradicts the claim directly.")
        return "unverified", "insufficient", "No evidence has been linked. Absence of support is not evidence of falsity."
    if sup and con:
        return ("disputed", "low",
                f"{sup} independent supporting and {con} independent contradicting item(s); an analyst must weigh source quality.")
    if sup:
        conf = "moderate" if sup >= 2 else "low"
        return "supported", conf, f"{sup} independent supporting item(s), none contradicting."
    conf = "moderate" if con >= 2 else "low"
    return "contradicted", conf, f"{con} independent contradicting item(s), none supporting."


def validate_status_change(new_status: str, confidence: str, rationale: Optional[str], by_analyst: bool) -> Optional[str]:
    """Return an error message, or None when the change is acceptable."""
    if new_status not in VERIFICATION_STATUSES:
        return f"Unknown verification status '{new_status}'."
    if confidence not in CONFIDENCE_LEVELS:
        return f"Unknown confidence level '{confidence}'."
    if new_status in ANALYST_ONLY and not by_analyst:
        return f"Status '{new_status}' can only be set by an analyst."
    if by_analyst and new_status not in ("requires_review", "unverified") and not (rationale or "").strip():
        return "A rationale is required: explain which evidence supports this assessment."
    if confidence == "high" and new_status in ("unverified", "insufficient_evidence", "requires_review", "not_verifiable"):
        return f"'high' confidence is inconsistent with status '{new_status}'."
    return None
