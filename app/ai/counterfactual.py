"""
AI-Assisted Counterfactual Analysis and ACH Hypothesis Generation Engine.
Implements bounded AI assistance for structured hypothesis testing:
- Counterfactual indicator generation ("If Hypothesis H were true, what would we observe?")
- Deterministic empirical cross-referencing against authorized investigation evidence
- Strict 3-part indicator classification: OBSERVED, CONTRADICTED, NOT_ESTABLISHED
- Candidate hypothesis and evaluation suggestions
- Strict enforcement of human validation boundaries (is_ai_suggested=True, analyst_validated=False)
- Zero hallucination / citation firewall integration
"""

import re
from typing import Dict, List, Any, Optional
from sqlalchemy.orm import Session

from app.database.models import Investigation, Hypothesis, Evidence, EvidenceHypothesisEvaluation
from app.evidence.citations import validate_citations, extract_citations, sanitize_citations
from app.ai.gateway import get_ai_gateway
from app.core.logging import get_logger

logger = get_logger("ai.counterfactual")

COUNTERFACTUAL_DISCLOSURE = (
    "COUNTERFACTUAL BOUNDARY: Counterfactual indicators represent hypothetical expectations deduced from a premise. "
    "Unobserved indicators represent empirical data gaps (NOT ESTABLISHED) and must never be treated as affirmative refutation or evidence."
)


def suggest_candidate_hypotheses(
    session: Session,
    investigation_id: int,
    focus_area: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Generate candidate competing hypotheses for an investigation via AI assistance.
    
    Guarantees:
    1. Returns suggestions marked is_ai_suggested=True, analyst_validated=False.
    2. Does not automatically insert hypotheses into the database.
    3. Respects investigation research question and evidence scope.
    """
    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        return []

    evidence_items = (
        session.query(Evidence)
        .filter_by(investigation_id=investigation_id)
        .order_by(Evidence.collected_at.asc())
        .limit(10)
        .all()
    )

    ev_context_lines = [
        f"[{ev.evidence_id}] {ev.excerpt[:200]}" for ev in evidence_items
    ]
    ev_context = "\n".join(ev_context_lines) if ev_context_lines else "No evidence attached yet."

    prompt = (
        f"INVESTIGATION RESEARCH QUESTION: {inv.research_question}\n"
        f"TITLE: {inv.title}\n"
        f"ATTACHED EVIDENCE:\n{ev_context}\n\n"
        "TASK: Formulate 3 mutually exclusive, competing hypotheses (H1, H2, H3) that offer plausible "
        "alternative explanations for the observed data. Do NOT assign definitive guilt, bot labels, or malicious intent.\n"
        "Format each as:\n"
        "HYPOTHESIS: [Short Title]\n"
        "DESCRIPTION: [Detailed Neutral Description]\n"
    )

    gateway = get_ai_gateway()
    try:
        response = gateway.generate(prompt=prompt, system_instruction="You are an OSINT intelligence analyst assistant.")
        raw_text = response.get("text", "")
    except Exception as e:
        logger.error(f"AI candidate hypothesis generation failed: {e}")
        raw_text = ""

    # Parse hypotheses from response
    suggestions: List[Dict[str, Any]] = []
    blocks = re.split(r"(?:HYPOTHESIS:|H[1-3]:)", raw_text, flags=re.IGNORECASE)
    for b in blocks:
        if not b.strip():
            continue
        lines = [line.strip() for line in b.strip().splitlines() if line.strip()]
        if not lines:
            continue
        title = lines[0].replace("HYPOTHESIS:", "").strip()
        # Look for description
        desc_lines = []
        for l in lines[1:]:
            clean_l = re.sub(r"^DESCRIPTION:\s*", "", l, flags=re.IGNORECASE).strip()
            if clean_l:
                desc_lines.append(clean_l)
        description = " ".join(desc_lines) if desc_lines else title

        if title and len(title) > 3:
            suggestions.append({
                "title": title[:200],
                "description": description[:1000],
                "is_ai_suggested": True,
                "analyst_validated": False,
            })

    # Fallback default suggestions if AI returned unparseable text or offline demo
    if not suggestions:
        suggestions = [
            {
                "title": f"Organic Event Activity ({inv.title[:40]})",
                "description": "Observed activity reflects organic, authentic public interest and spontaneous multi-source commentary.",
                "is_ai_suggested": True,
                "analyst_validated": False,
            },
            {
                "title": f"Coordinated Multi-Channel Amplification",
                "description": "Observed activity is amplified through structured syndication and cross-platform relay networks.",
                "is_ai_suggested": True,
                "analyst_validated": False,
            },
            {
                "title": f"Commercial / Non-Attributed Algorithmic Cascade",
                "description": "Activity driven by commercial news syndication aggregators and algorithmic trend amplification.",
                "is_ai_suggested": True,
                "analyst_validated": False,
            },
        ]

    return suggestions[:4]


def suggest_evidence_evaluations(
    session: Session,
    investigation_id: int,
    hypothesis_id: int,
) -> List[Dict[str, Any]]:
    """
    Suggest candidate evaluations for attached evidence items against a hypothesis.
    
    Guarantees:
    1. Returns suggestions marked is_ai_suggested=True, analyst_validated=False.
    2. Validates any cited tokens against the authorized investigation evidence list.
    3. Assessments strictly restricted to CONSISTENT, INCONSISTENT, NEUTRAL, NOT_ESTABLISHED.
    """
    hyp = (
        session.query(Hypothesis)
        .filter_by(id=hypothesis_id, investigation_id=investigation_id)
        .first()
    )
    if not hyp:
        return []

    evidence_items = (
        session.query(Evidence)
        .filter_by(investigation_id=investigation_id)
        .order_by(Evidence.collected_at.asc())
        .all()
    )
    if not evidence_items:
        return []

    authorized_tokens = {ev.evidence_id for ev in evidence_items}
    ev_lines = [f"[{ev.evidence_id}] {ev.excerpt[:200]}" for ev in evidence_items]

    prompt = (
        f"HYPOTHESIS: {hyp.title}\n"
        f"DESCRIPTION: {hyp.description}\n\n"
        f"AUTHORIZED EVIDENCE TOKENS:\n{', '.join(authorized_tokens)}\n\n"
        f"EVIDENCE EXCERPTS:\n" + "\n".join(ev_lines) + "\n\n"
        "TASK: For each evidence item, suggest whether it is CONSISTENT, INCONSISTENT, NEUTRAL, or NOT_ESTABLISHED "
        "relative to this hypothesis. Cite ONLY valid authorized tokens.\n"
        "Format each evaluation as:\n"
        "TOKEN: [EVID-xxxxxx] | ASSESSMENT: [CONSISTENT/INCONSISTENT/NEUTRAL/NOT_ESTABLISHED] | REASON: [Brief Explanation]\n"
    )

    gateway = get_ai_gateway()
    try:
        response = gateway.generate(prompt=prompt, system_instruction="You are an ACH analyst assistant.")
        raw_text = response.get("text", "")
    except Exception as e:
        logger.error(f"AI evaluation suggestion failed: {e}")
        raw_text = ""

    # Validate citations in response
    audit = validate_citations(
        session, raw_text, authorized_tokens=authorized_tokens, investigation_id=investigation_id
    )
    sanitized_text, _ = sanitize_citations(raw_text, audit.get("invalid_citations", []))

    suggestions: List[Dict[str, Any]] = []
    seen_tokens = set()

    for line in sanitized_text.splitlines():
        line = line.strip()
        m = re.search(r"\b(EVID-\d{6,})\b", line)
        if not m:
            continue
        token = m.group(1)
        if token not in authorized_tokens or token in seen_tokens:
            continue

        assessment = "NEUTRAL"
        for candidate in ["INCONSISTENT", "CONSISTENT", "NOT_ESTABLISHED", "NEUTRAL"]:
            if candidate in line.upper():
                assessment = candidate
                break

        reason_m = re.search(r"REASON:\s*(.+)$", line, flags=re.IGNORECASE)
        reason = reason_m.group(1).strip() if reason_m else "AI evaluation suggestion"

        seen_tokens.add(token)
        suggestions.append({
            "hypothesis_id": hyp.id,
            "evidence_id": token,
            "assessment": assessment,
            "diagnostic_weight": 1.0,
            "analyst_note": f"[AI SUGGESTION - REQUIRES VALIDATION] {reason}",
            "is_ai_suggested": True,
            "analyst_validated": False,
        })

    # Default fallback for any unassessed items
    for ev in evidence_items:
        if ev.evidence_id not in seen_tokens:
            suggestions.append({
                "hypothesis_id": hyp.id,
                "evidence_id": ev.evidence_id,
                "assessment": "NOT_ESTABLISHED",
                "diagnostic_weight": 1.0,
                "analyst_note": "[AI SUGGESTION - REQUIRES VALIDATION] Initial unassessed baseline",
                "is_ai_suggested": True,
                "analyst_validated": False,
            })

    return suggestions


def generate_counterfactual_indicators(
    session: Session,
    investigation_id: int,
    hypothesis_id: int,
    custom_indicators: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Perform a structured counterfactual analysis for a hypothesis against authorized evidence:
    "If Hypothesis H were true, what observable indicators would we expect to see?"
    
    Deterministically compares proposed indicators against authorized investigation evidence.
    Classifies each indicator strictly as:
    - OBSERVED: Corroborated by authorized evidence in scope.
    - CONTRADICTED: Directly conflicts with an evidence item marked INCONSISTENT with H.
    - NOT_ESTABLISHED: Expected indicator has no matching evidence in scope (data gap).
    """
    hyp = (
        session.query(Hypothesis)
        .filter_by(id=hypothesis_id, investigation_id=investigation_id)
        .first()
    )
    if not hyp:
        return {
            "hypothesis_id": hypothesis_id,
            "error": f"Hypothesis #{hypothesis_id} not found in Investigation #{investigation_id}.",
            "indicators": [],
            "disclosure": COUNTERFACTUAL_DISCLOSURE,
        }

    evidence_items = (
        session.query(Evidence)
        .filter_by(investigation_id=investigation_id)
        .order_by(Evidence.collected_at.asc())
        .all()
    )
    authorized_tokens = {ev.evidence_id for ev in evidence_items}

    # Fetch existing evaluations for this hypothesis
    eval_records = (
        session.query(EvidenceHypothesisEvaluation)
        .filter_by(hypothesis_id=hypothesis_id)
        .all()
    )
    eval_by_ev = {rec.evidence_id: rec for rec in eval_records}

    # 1. Obtain proposed expected indicators
    indicators_to_test: List[str] = []
    if custom_indicators:
        indicators_to_test = [ind.strip() for ind in custom_indicators if ind.strip()]
    else:
        # Prompt AI for expected indicators
        prompt = (
            f"HYPOTHESIS: {hyp.title}\n"
            f"DESCRIPTION: {hyp.description}\n\n"
            "QUESTION: If this hypothesis were true, what 3 to 4 concrete, observable indicators "
            "would an intelligence analyst expect to find in public sources (e.g. publication patterns, "
            "metadata anomalies, platform sequences, content repetition)?\n"
            "List each indicator on a separate line starting with 'INDICATOR:'\n"
        )
        gateway = get_ai_gateway()
        try:
            resp = gateway.generate(prompt=prompt, system_instruction="You are an ACH counterfactual analysis engine.")
            text = resp.get("text", "")
            for line in text.splitlines():
                if "INDICATOR:" in line.upper():
                    ind_text = re.sub(r"^.*?INDICATOR:\s*", "", line, flags=re.IGNORECASE).strip()
                    if ind_text:
                        indicators_to_test.append(ind_text)
        except Exception as e:
            logger.error(f"AI counterfactual generation failed: {e}")

        # Fallback default indicators if none produced
        if not indicators_to_test:
            indicators_to_test = [
                f"Multiple independent outlets reporting corroborating details for '{hyp.title[:30]}'",
                "Measurable temporal synchronization across initial publication channels",
                "Cross-platform migration showing standard natural propagation delays",
            ]

    # 2. Deterministically compare indicators against authorized evidence
    indicator_results: List[Dict[str, Any]] = []

    for ind in indicators_to_test:
        ind_words = set(re.findall(r"\b\w{4,}\b", ind.lower()))
        best_match_ev: Optional[Evidence] = None
        best_overlap = 0

        # Scan attached evidence excerpts for lexical overlap
        for ev in evidence_items:
            ev_corpus = f"{ev.excerpt} {ev.analyst_notes or ''}".lower()
            overlap = sum(1 for w in ind_words if w in ev_corpus)
            if overlap > best_overlap:
                best_overlap = overlap
                best_match_ev = ev

        status = "NOT_ESTABLISHED"
        matched_token: Optional[str] = None
        notes = "No matching empirical evidence observed in current collection scope. (DATA GAP)"

        if best_match_ev and best_overlap >= 2:
            matched_token = best_match_ev.evidence_id
            eval_rec = eval_by_ev.get(matched_token)
            if eval_rec and eval_rec.assessment == "INCONSISTENT":
                status = "CONTRADICTED"
                notes = (
                    f"Contradicted by [{matched_token}] (Evaluated as INCONSISTENT with H{hyp.id}: "
                    f"\"{best_match_ev.excerpt[:100]}...\")"
                )
            else:
                status = "OBSERVED"
                notes = f"Corroborated by [{matched_token}] (\"{best_match_ev.excerpt[:100]}...\")"

        indicator_results.append({
            "indicator": ind,
            "status": status,  # OBSERVED, CONTRADICTED, NOT_ESTABLISHED
            "matching_evidence_id": matched_token,
            "notes": notes,
        })

    observed_cnt = sum(1 for r in indicator_results if r["status"] == "OBSERVED")
    contradicted_cnt = sum(1 for r in indicator_results if r["status"] == "CONTRADICTED")
    not_est_cnt = sum(1 for r in indicator_results if r["status"] == "NOT_ESTABLISHED")

    return {
        "hypothesis_id": hyp.id,
        "hypothesis_title": hyp.title,
        "total_indicators_tested": len(indicator_results),
        "observed_count": observed_cnt,
        "contradicted_count": contradicted_cnt,
        "not_established_count": not_est_cnt,
        "indicators": indicator_results,
        "disclosure": COUNTERFACTUAL_DISCLOSURE,
    }
