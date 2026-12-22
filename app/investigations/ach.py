"""
Analysis of Competing Hypotheses (ACH) / Structured Hypothesis Testing Engine.
Implements deterministic, provider-independent Heuer ACH methodology:
- Primary evaluation by inconsistency minimization (Richards Heuer, 1999)
- Distinction between CONSISTENT, INCONSISTENT, NEUTRAL, and NOT_ESTABLISHED
- Diagnostic evidence discrimination (HIGHLY DIAGNOSTIC, MODERATELY DIAGNOSTIC, NON-DIAGNOSTIC)
- Human-validation gating (unvalidated AI suggestions excluded from authoritative scoring)
- Protection against syndication multi-weighting (evaluates at Evidence entity level)
- Mandatory analytical governance disclosures
"""

from typing import Dict, List, Any, Optional, Set, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.database.models import Investigation, Hypothesis, EvidenceHypothesisEvaluation, Evidence
from app.core.logging import get_logger

logger = get_logger("investigations.ach")

VALID_ASSESSMENTS = {"CONSISTENT", "INCONSISTENT", "NEUTRAL", "NOT_ESTABLISHED"}

ACH_DISCLOSURE = (
    "ACH ranking reflects mathematical consistency with logged evidence items "
    "and does NOT represent statistical probability or objective ground truth."
)


def classify_evidence_diagnosticity(assessments: List[str]) -> str:
    """
    Classify the diagnostic value of an evidence item across competing hypotheses.
    
    Rules:
    - HIGHLY DIAGNOSTIC: contains both CONSISTENT and INCONSISTENT.
    - MODERATELY DIAGNOSTIC: contains a mixture of (CONSISTENT or INCONSISTENT) and NEUTRAL.
    - NON-DIAGNOSTIC: all evaluated hypotheses receive the same assessment, or only NOT_ESTABLISHED/UNASSESSED.
    
    NOT_ESTABLISHED is never treated as affirmative support or contradiction.
    """
    valid_assessed = [a for a in assessments if a in {"CONSISTENT", "INCONSISTENT", "NEUTRAL"}]
    if not valid_assessed:
        return "NON-DIAGNOSTIC"

    unique_substantive = set(valid_assessed)
    has_consistent = "CONSISTENT" in unique_substantive
    has_inconsistent = "INCONSISTENT" in unique_substantive
    has_neutral = "NEUTRAL" in unique_substantive

    if has_consistent and has_inconsistent:
        return "HIGHLY DIAGNOSTIC"
    elif (has_consistent or has_inconsistent) and has_neutral:
        return "MODERATELY DIAGNOSTIC"
    elif len(unique_substantive) == 1:
        return "NON-DIAGNOSTIC"
    else:
        return "NON-DIAGNOSTIC"


def compute_ach_matrix(
    session: Session,
    investigation_id: int,
    include_unvalidated: bool = False,
) -> Dict[str, Any]:
    """
    Compute full deterministic Heuer ACH evaluation matrix and hypothesis rankings.
    
    Guarantees:
    1. Deterministic and provider-independent calculations.
    2. Primary ranking: lowest inconsistency sum, secondary: highest diagnostic balance.
    3. Unassessed cells are explicitly marked as UNASSESSED (never silently NEUTRAL).
    4. By default, unvalidated AI evaluations (analyst_validated=False) are excluded from scoring.
    5. Operates at Evidence entity level; syndication appearances do not multiply weight.
    6. Always returns the mandatory ACH analytical disclosure.
    """
    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        return {
            "investigation_id": investigation_id,
            "error": f"Investigation #{investigation_id} not found.",
            "hypotheses": [],
            "evidence_items": [],
            "matrix": {},
            "rankings": [],
            "diagnostic_summary": {},
            "disclosure": ACH_DISCLOSURE,
        }

    # 1. Fetch active hypotheses for this investigation
    hypotheses = (
        session.query(Hypothesis)
        .filter_by(investigation_id=investigation_id)
        .order_by(Hypothesis.id.asc())
        .all()
    )

    # 2. Fetch evidence items attached to this investigation
    evidence_items = (
        session.query(Evidence)
        .filter_by(investigation_id=investigation_id)
        .order_by(Evidence.collected_at.asc(), Evidence.id.asc())
        .all()
    )

    if not hypotheses:
        return {
            "investigation_id": investigation_id,
            "investigation_title": inv.title,
            "hypotheses": [],
            "evidence_items": [ev.evidence_id for ev in evidence_items],
            "matrix": {},
            "rankings": [],
            "diagnostic_summary": {
                "highly_diagnostic": [],
                "moderately_diagnostic": [],
                "non_diagnostic": [],
            },
            "contradictory_evidence": {},
            "disclosure": ACH_DISCLOSURE,
        }

    hyp_ids = [h.id for h in hypotheses]
    ev_ids = [ev.evidence_id for ev in evidence_items]

    # 3. Fetch evaluations scoped to these hypotheses
    eval_query = session.query(EvidenceHypothesisEvaluation).filter(
        EvidenceHypothesisEvaluation.hypothesis_id.in_(hyp_ids)
    )
    if not include_unvalidated:
        eval_query = eval_query.filter(EvidenceHypothesisEvaluation.analyst_validated.is_(True))

    eval_records = eval_query.all()

    # Map evaluations: (hyp_id, ev_id) -> record
    eval_map: Dict[Tuple[int, str], EvidenceHypothesisEvaluation] = {
        (rec.hypothesis_id, rec.evidence_id): rec for rec in eval_records
    }

    # 4. Build per-hypothesis statistics and matrix rows
    matrix: Dict[str, Dict[str, Any]] = {}
    contradictory_by_hyp: Dict[int, List[Dict[str, Any]]] = {h.id: [] for h in hypotheses}
    hyp_scores: Dict[int, Dict[str, Any]] = {}

    for hyp in hypotheses:
        c_sum = 0.0
        i_sum = 0.0
        neutral_cnt = 0
        not_est_cnt = 0
        unassessed_cnt = 0
        eval_counts: Dict[str, int] = {
            "CONSISTENT": 0,
            "INCONSISTENT": 0,
            "NEUTRAL": 0,
            "NOT_ESTABLISHED": 0,
            "UNASSESSED": 0,
        }

        for ev in evidence_items:
            rec = eval_map.get((hyp.id, ev.evidence_id))
            if rec:
                assessment = rec.assessment
                # Only a missing weight defaults to 1.0; an explicit 0.0 must stay 0.0.
                weight = 1.0 if rec.diagnostic_weight is None else float(rec.diagnostic_weight)
                eval_counts[assessment] = eval_counts.get(assessment, 0) + 1

                if assessment == "CONSISTENT":
                    c_sum += weight
                elif assessment == "INCONSISTENT":
                    i_sum += weight
                    contradictory_by_hyp[hyp.id].append({
                        "evidence_id": ev.evidence_id,
                        "excerpt": ev.excerpt,
                        "diagnostic_weight": weight,
                        "analyst_note": rec.analyst_note,
                        "is_ai_suggested": rec.is_ai_suggested,
                        "analyst_validated": rec.analyst_validated,
                    })
                elif assessment == "NEUTRAL":
                    neutral_cnt += 1
                elif assessment == "NOT_ESTABLISHED":
                    not_est_cnt += 1
            else:
                unassessed_cnt += 1
                eval_counts["UNASSESSED"] += 1

        diag_balance = round(c_sum - i_sum, 3)
        hyp_scores[hyp.id] = {
            "hypothesis_id": hyp.id,
            "title": hyp.title,
            "description": hyp.description,
            "status": hyp.status,
            "consistency_sum": round(c_sum, 3),
            "inconsistency_sum": round(i_sum, 3),
            "neutral_count": neutral_cnt,
            "not_established_count": not_est_cnt,
            "unassessed_count": unassessed_cnt,
            "diagnostic_balance": diag_balance,
            "evaluation_counts": eval_counts,
        }

    # 5. Determine Heuer Ranking
    # Rule: 1. lowest inconsistency_sum, 2. highest diagnostic_balance, 3. hyp.id asc
    sorted_hyp_scores = sorted(
        hyp_scores.values(),
        key=lambda s: (s["inconsistency_sum"], -s["diagnostic_balance"], s["hypothesis_id"]),
    )

    rankings = []
    for rank_idx, s in enumerate(sorted_hyp_scores, start=1):
        s_copy = dict(s)
        s_copy["rank"] = rank_idx
        rankings.append(s_copy)

    # 6. Evaluate Evidence Diagnosticity
    highly_diagnostic: List[str] = []
    moderately_diagnostic: List[str] = []
    non_diagnostic: List[str] = []
    evidence_diagnosticity: Dict[str, Dict[str, Any]] = {}

    for ev in evidence_items:
        ev_assessments = []
        cells = {}
        for hyp in hypotheses:
            rec = eval_map.get((hyp.id, ev.evidence_id))
            if rec:
                ev_assessments.append(rec.assessment)
                cells[str(hyp.id)] = {
                    "assessment": rec.assessment,
                    "diagnostic_weight": 1.0 if rec.diagnostic_weight is None else float(rec.diagnostic_weight),
                    "analyst_note": rec.analyst_note,
                    "is_ai_suggested": rec.is_ai_suggested,
                    "analyst_validated": rec.analyst_validated,
                }
            else:
                cells[str(hyp.id)] = {
                    "assessment": "UNASSESSED",
                    "diagnostic_weight": 1.0,
                    "analyst_note": None,
                    "is_ai_suggested": False,
                    "analyst_validated": False,
                }

        diag_class = classify_evidence_diagnosticity(ev_assessments)
        if diag_class == "HIGHLY DIAGNOSTIC":
            highly_diagnostic.append(ev.evidence_id)
        elif diag_class == "MODERATELY DIAGNOSTIC":
            moderately_diagnostic.append(ev.evidence_id)
        else:
            non_diagnostic.append(ev.evidence_id)

        evidence_diagnosticity[ev.evidence_id] = {
            "evidence_id": ev.evidence_id,
            "classification": diag_class,
            "assessments_observed": ev_assessments,
            "excerpt": ev.excerpt,
        }

        matrix[ev.evidence_id] = {
            "evidence_id": ev.evidence_id,
            "excerpt": ev.excerpt,
            "diagnosticity": diag_class,
            "cells": cells,
        }

    return {
        "investigation_id": investigation_id,
        "investigation_title": inv.title,
        "hypotheses": [
            {
                "id": h.id,
                "title": h.title,
                "description": h.description,
                "status": h.status,
            }
            for h in hypotheses
        ],
        "evidence_items": [ev.evidence_id for ev in evidence_items],
        "matrix": matrix,
        "rankings": rankings,
        "diagnostic_summary": {
            "highly_diagnostic": highly_diagnostic,
            "moderately_diagnostic": moderately_diagnostic,
            "non_diagnostic": non_diagnostic,
            "evidence_diagnosticity": evidence_diagnosticity,
        },
        "contradictory_evidence": {
            str(hyp_id): items for hyp_id, items in contradictory_by_hyp.items()
        },
        "include_unvalidated": include_unvalidated,
        "disclosure": ACH_DISCLOSURE,
    }


def format_ach_summary_markdown(ach_data: Dict[str, Any]) -> str:
    """
    Format the ACH analysis into structured, professional Markdown for intelligence reporting.
    """
    if not ach_data or not ach_data.get("hypotheses"):
        return "_No structured hypotheses evaluated for this investigation._"

    lines = [
        "### Analysis of Competing Hypotheses (ACH) Matrix & Evaluation",
        "",
        f"> ℹ️ **ANALYTICAL GOVERNANCE NOTICE:** {ach_data.get('disclosure', ACH_DISCLOSURE)}",
        "",
        "#### Hypothesis Credibility Ranking (Heuer Inconsistency Minimization)",
        "",
        "| Rank | Hypothesis | Status | Inconsistency (Weighted) | Consistency (Weighted) | Diagnostic Balance | Unassessed |",
        "|:---:|:---|:---:|:---:|:---:|:---:|:---:|",
    ]

    for r in ach_data.get("rankings", []):
        lines.append(
            f"| **#{r['rank']}** | **{r['title']}** (H{r['hypothesis_id']}) | `{r['status']}` | "
            f"**{r['inconsistency_sum']:.1f}** | {r['consistency_sum']:.1f} | {r['diagnostic_balance']:+.1f} | {r['unassessed_count']} |"
        )

    lines.append("")
    lines.append("#### Diagnostic Evidence Analysis (Discriminatory Value)")
    lines.append("")

    diag_summary = ach_data.get("diagnostic_summary", {})
    high_diag = diag_summary.get("highly_diagnostic", [])
    mod_diag = diag_summary.get("moderately_diagnostic", [])

    if high_diag:
        lines.append(f"- **Highly Diagnostic Evidence (Direct Conflict):** {', '.join(high_diag)}")
        lines.append("  _These items distinguish between competing hypotheses because they support at least one hypothesis while contradicting another._")
    else:
        lines.append("- **Highly Diagnostic Evidence:** None identified. No evidence items directly contradict one hypothesis while supporting another.")

    if mod_diag:
        lines.append(f"- **Moderately Diagnostic Evidence (Partial Discriminators):** {', '.join(mod_diag)}")

    lines.append("")
    lines.append("#### Key Contradictory Evidence Surfaced")
    lines.append("")

    contradictory_map = ach_data.get("contradictory_evidence", {})
    has_any_contradictions = False

    for hyp in ach_data.get("hypotheses", []):
        h_id_str = str(hyp["id"])
        c_items = contradictory_map.get(h_id_str, [])
        if c_items:
            has_any_contradictions = True
            lines.append(f"**Contradictions to H{hyp['id']}: {hyp['title']}**")
            for item in c_items:
                note_str = f" — _Analyst note: {item['analyst_note']}_" if item.get("analyst_note") else ""
                lines.append(f"- `[{item['evidence_id']}]` (Weight {item['diagnostic_weight']:.1f}): \"{item['excerpt'][:120]}...\"{note_str}")
            lines.append("")

    if not has_any_contradictions:
        lines.append("_No contradictory evidence items recorded across active hypotheses._")
        lines.append("")

    return "\n".join(lines)
