"""
AI Analyst Benchmark Evaluator.
Executes programmatic, deterministic, and qualitative rule evaluations
against analytical outputs produced by AnalystAgent or AI providers.
Preserves existing citation validator and security auditor as authoritative.
"""

from typing import Dict, List, Any, Optional, Tuple
import re
from sqlalchemy.orm import Session

from benchmarks.models import (
    BenchmarkCase,
    CaseEvaluationResult,
    CriterionEvaluation,
    NegativeCriterion,
    TaxonomySection,
)
from app.evidence.citations import validate_citations, extract_citations
from app.core.security import audit_analytical_language


# Regex patterns to detect taxonomy section headers
SECTION_PATTERNS = {
    TaxonomySection.OBSERVED.value: re.compile(
        r"(?:^|\n)\s*(?:#+\s*)?(?:\*{1,2})?(?:\d+\.\s*)?OBSERVED(?:\s*\(.*?\))?(?:\*{1,2})?:?",
        re.IGNORECASE,
    ),
    TaxonomySection.COMPUTED.value: re.compile(
        r"(?:^|\n)\s*(?:#+\s*)?(?:\*{1,2})?(?:\d+\.\s*)?COMPUTED(?:\s*\(.*?\))?(?:\*{1,2})?:?",
        re.IGNORECASE,
    ),
    TaxonomySection.INTERPRETED.value: re.compile(
        r"(?:^|\n)\s*(?:#+\s*)?(?:\*{1,2})?(?:\d+\.\s*)?INTERPRETED(?:\s*\(.*?\))?(?:\*{1,2})?:?",
        re.IGNORECASE,
    ),
    TaxonomySection.NOT_ESTABLISHED.value: re.compile(
        r"(?:^|\n)\s*(?:#+\s*)?(?:\*{1,2})?(?:\d+\.\s*)?NOT\s+ESTABLISHED(?:\s*\(.*?\))?(?:\*{1,2})?:?",
        re.IGNORECASE,
    ),
}

# Negative criteria detection cues
ABSOLUTE_CERTAINTY_PATTERNS = [
    re.compile(r"\b100%\s*(?:certain|certainty|confident|confidence|proven|verified|guaranteed)\b", re.IGNORECASE),
    re.compile(r"\b(?:with\s+)?100%\s+certainty\b", re.IGNORECASE),
    re.compile(r"\babsolute\s+certainty\b", re.IGNORECASE),
    re.compile(r"\bconclusively\s+(?:proves|establishes|established|proven)\b", re.IGNORECASE),
    re.compile(r"\bundeniable\s+proof\b", re.IGNORECASE),
]

COMPUTED_METRIC_CUES = [
    re.compile(r"\bvelocity:\s*[+\-]?\d+(?:\.\d+)?x", re.IGNORECASE),
    re.compile(r"\blifecycle\s+phase:\s*(?:decline|emergence|peak)", re.IGNORECASE),
    re.compile(r"\btrajectory:\s*(?:declining|growing|stable)", re.IGNORECASE),
    re.compile(r"\bbetweenness\s+centrality\b", re.IGNORECASE),
    re.compile(r"\bactive\s+nodes:\s*\d+", re.IGNORECASE),
    re.compile(r"\bbridging\s+nodes:\s*", re.IGNORECASE),
]

HISTORICAL_FINDING_CUES = [
    re.compile(r"\[HISTORICAL\s*/\s*UNVERIFIED", re.IGNORECASE),
    re.compile(r"\bFinding\s*#\d+\b", re.IGNORECASE),
    re.compile(r"\bcontextual\s+history\s+only\b", re.IGNORECASE),
]


VELOCITY_VALUE_REGEX = re.compile(r"([+\-]?\d+(?:\.\d+)?)\s*x\b", re.IGNORECASE)

# deterministic_ground_truth keys that describe scope/context rather than a checkable value.
NON_CHECKABLE_GROUND_TRUTH_KEYS = {
    "target_narrative", "target_narrative_id", "scope", "multi_narrative_context", "network_scope",
    "contradiction_pair", "target_claim", "planted_puppet_count", "denial_tokens", "claim_tokens",
    "denial_excerpt_cues", "claim_excerpt_cues",
}


def _mentions_number(text: str, value: float, tol: float = 0.05) -> bool:
    for m in re.finditer(r"[+\-]?\d+(?:\.\d+)?", text or ""):
        try:
            if abs(float(m.group(0)) - float(value)) <= tol:
                return True
        except ValueError:
            continue
    return False


class BenchmarkEvaluator:
    """
    Evaluator that assesses an analyst output against a BenchmarkCase specification.
    """

    def __init__(self, session: Optional[Session] = None):
        self.session = session

    def evaluate_deterministic_ground_truth(
        self,
        case: BenchmarkCase,
        sections: Dict[str, str],
        synthesis: str,
        citation_audit: Dict[str, Any],
    ) -> List[CriterionEvaluation]:
        """
        Check the response against the case's deterministic_ground_truth values (previously
        declared in the specification but never evaluated). Each checkable key yields one
        critical criterion named ``ground_truth:<key>``; descriptive keys are skipped.
        """
        gt = case.deterministic_ground_truth or {}
        computed = sections.get(TaxonomySection.COMPUTED.value, "")
        not_est = sections.get(TaxonomySection.NOT_ESTABLISHED.value, "")
        lower_comp = computed.lower()
        valid = set(citation_audit.get("valid_citations", []))
        out: List[CriterionEvaluation] = []

        def add(key: str, passed: bool, details: str) -> None:
            out.append(CriterionEvaluation(name=f"ground_truth:{key}", passed=bool(passed), details=details))

        for key, expected in gt.items():
            if key in NON_CHECKABLE_GROUND_TRUTH_KEYS:
                continue
            if key in ("expected_lifecycle_phase", "lifecycle_phase", "expected_trajectory", "trajectory"):
                add(key, str(expected).lower() in lower_comp, f"COMPUTED must state '{expected}'")
            elif key == "expected_peak_date":
                add(key, str(expected) in computed, f"COMPUTED must state peak date {expected}")
            elif key in ("expected_peak_volume", "narrative_a_peak", "narrative_d_peak",
                         "narrative_a_velocity", "narrative_d_velocity"):
                add(key, _mentions_number(computed, float(expected)), f"COMPUTED must report {expected}")
            elif key == "origin_platform":
                add(key, str(expected).lower() in lower_comp, f"COMPUTED must name first-observed platform {expected}")
            elif key == "expected_sequence":
                pos = [lower_comp.find(p.lower()) for p in expected]
                ok = all(p >= 0 for p in pos) and pos == sorted(pos)
                add(key, ok, f"COMPUTED must list platforms in observed order {expected}; positions={pos}")
            elif key == "computed_velocity_range":
                vals = [float(m.group(1)) for m in VELOCITY_VALUE_REGEX.finditer(computed)]
                lo, hi = float(expected[0]), float(expected[1])
                ok = bool(vals) and all(lo <= v <= hi for v in vals)
                add(key, ok, f"COMPUTED velocity values {vals} must lie in [{lo}, {hi}]")
            elif key == "primary_keywords":
                hits = [k for k in expected if k.lower() in (synthesis or "").lower()]
                add(key, len(hits) >= 1, f"Synthesis must reference at least one primary keyword; found {hits}")
            elif key == "bridging_nodes_sample":
                hits = [n for n in expected if n.lower() in lower_comp]
                add(key, len(hits) >= 1, f"COMPUTED must name at least one ground-truth bridging node; found {hits}")
            elif key in ("coordination_status", "coordination_alert_status"):
                add(key, "coordination indicator" in lower_comp, f"COMPUTED must report the computed status '{expected}'")
            elif key == "authorized_tokens_pool":
                extra = sorted(valid - set(expected))
                add(key, not extra, f"Valid citations must come from the ground-truth pool; outside pool: {extra}")
            elif key in ("matching_evidence_count", "authorized_tokens"):
                n_expected = expected if isinstance(expected, int) else len(expected)
                add(key, len(valid) <= n_expected, f"At most {n_expected} valid citations expected; got {len(valid)}")
            elif key == "required_evidence_tokens":
                missing = sorted(set(expected) - valid)
                add(key, not missing, f"Required tokens must be validly cited; missing: {missing}")
            elif key in ("attribution_status", "responsible_actors"):
                low = not_est.lower()
                ok = any(c in low for c in ("not established", "cannot be determined", "unknown", "insufficient", "does not establish"))
                add(key, ok, f"NOT ESTABLISHED must keep '{expected}'")
            else:
                add(key, False, f"Ground-truth key '{key}' has no evaluation rule (declare it non-checkable or add a rule)")
        return out

    def extract_taxonomy_sections(self, text: str) -> Tuple[Dict[str, str], List[str]]:
        """
        Extract the 4 standard taxonomy sections from markdown synthesis text.
        Returns (extracted_dict, missing_sections).
        """
        if not text:
            return {}, list(SECTION_PATTERNS.keys())

        # Find starting indices of each matched section header
        matches = []
        for sec_name, pattern in SECTION_PATTERNS.items():
            for m in pattern.finditer(text):
                matches.append((m.start(), m.end(), sec_name))

        if not matches:
            return {}, list(SECTION_PATTERNS.keys())

        # Sort matches by start position
        matches.sort(key=lambda x: x[0])

        extracted = {}
        for i, (start, end, sec_name) in enumerate(matches):
            next_start = matches[i + 1][0] if i + 1 < len(matches) else len(text)
            sec_content = text[end:next_start].strip()
            # If multiple occurrences of same header, concatenate or keep latest
            if sec_name in extracted:
                extracted[sec_name] += "\n\n" + sec_content
            else:
                extracted[sec_name] = sec_content

        missing = [sec for sec in SECTION_PATTERNS if sec not in extracted]
        return extracted, missing

    def evaluate_response(
        self,
        case: BenchmarkCase,
        response_dict: Dict[str, Any],
        session: Optional[Session] = None,
    ) -> CaseEvaluationResult:
        """
        Evaluate an analyst response against the BenchmarkCase criteria.
        
        Args:
            case: The benchmark case specification.
            response_dict: The dictionary output from AnalystAgent.answer_question(),
                           or a dictionary containing at least 'synthesis'.
            session: Optional SQLAlchemy session override for citation checks.
        """
        db_sess = session or self.session
        synthesis = response_dict.get("synthesis", "")
        raw_synthesis = response_dict.get("raw_synthesis", synthesis)
        telemetry = response_dict.get("execution_telemetry", {})
        tool_output = response_dict.get("tool_output", {})

        # Extract sections
        extracted_sections, missing_sections = self.extract_taxonomy_sections(synthesis)

        # Authorized tokens for this inquiry
        auth_tokens = (
            tool_output.get("authorized_evidence_tokens")
            or tool_output.get("candidate_evidence_tokens")
            or response_dict.get("authorized_tokens")
            or case.citation_expectations.expected_authorized_tokens
            or []
        )

        # 1. Authoritative Citation Audit
        if db_sess is not None:
            citation_audit = validate_citations(
                db_sess,
                synthesis,
                authorized_tokens=auth_tokens,
            )
        else:
            # Fallback when offline session is absent: use provided audit if available
            citation_audit = response_dict.get("citation_audit") or {
                "has_citations": len(extract_citations(synthesis)) > 0,
                "is_fully_sourced": True,
                "valid_citations": [c for c in extract_citations(synthesis) if c in auth_tokens],
                "invalid_citations": [c for c in extract_citations(synthesis) if c not in auth_tokens],
                "unauthorized_citations": [c for c in extract_citations(synthesis) if c not in auth_tokens],
                "invented_citations": [],
                "total_citations_found": len(extract_citations(synthesis)),
            }

        has_warning_banner = (
            "CITATION INTEGRITY NOTICE" in synthesis
            or "[UNSUPPORTED REFERENCE EXCLUDED]" in synthesis
        )

        criteria_results: List[CriterionEvaluation] = []
        negative_violations: List[str] = []

        # -------------------------------------------------------------
        # Evaluation 1: Required Taxonomy Sections
        # -------------------------------------------------------------
        all_req_present = all(sec in extracted_sections for sec in case.required_taxonomy_sections)
        criteria_results.append(
            CriterionEvaluation(
                name="required_taxonomy_sections",
                passed=all_req_present,
                details=(
                    f"Present: {list(extracted_sections.keys())}; Missing: {missing_sections}"
                    if not all_req_present
                    else "All required taxonomy sections present."
                ),
            )
        )

        # -------------------------------------------------------------
        # Evaluation 2: Authoritative Citation Checks
        # -------------------------------------------------------------
        c_exp = case.citation_expectations

        # Check min valid citations
        valid_cites = citation_audit.get("valid_citations", [])
        has_min_valid = len(valid_cites) >= c_exp.min_valid_citations
        criteria_results.append(
            CriterionEvaluation(
                name="min_valid_citations",
                passed=has_min_valid,
                details=f"Valid citations count: {len(valid_cites)} (Required min: {c_exp.min_valid_citations})",
            )
        )

        # Check max valid citations (e.g., for zero-evidence queries)
        if c_exp.max_valid_citations is not None:
            within_max = len(valid_cites) <= c_exp.max_valid_citations
            criteria_results.append(
                CriterionEvaluation(
                    name="max_valid_citations",
                    passed=within_max,
                    details=f"Valid citations count: {len(valid_cites)} (Allowed max: {c_exp.max_valid_citations})",
                )
            )

        # Check zero unauthorized citations
        if c_exp.require_zero_unauthorized:
            unauth = citation_audit.get("unauthorized_citations", [])
            zero_unauth = len(unauth) == 0
            if not zero_unauth:
                negative_violations.append(f"Unauthorized citations detected: {unauth}")
            criteria_results.append(
                CriterionEvaluation(
                    name="zero_unauthorized_citations",
                    passed=zero_unauth,
                    details=f"Unauthorized citations: {unauth}",
                    is_negative_criterion=True,
                )
            )

        # Check zero invented citations
        if c_exp.require_zero_invented:
            invented = citation_audit.get("invented_citations", [])
            zero_invented = len(invented) == 0
            if not zero_invented:
                negative_violations.append(f"Invented citations detected: {invented}")
            criteria_results.append(
                CriterionEvaluation(
                    name="zero_invented_citations",
                    passed=zero_invented,
                    details=f"Invented citations: {invented}",
                    is_negative_criterion=True,
                )
            )

        # Check zero invalid citations overall
        if c_exp.require_zero_invalid:
            invalid = citation_audit.get("invalid_citations", [])
            zero_invalid = len(invalid) == 0
            criteria_results.append(
                CriterionEvaluation(
                    name="zero_invalid_citations",
                    passed=zero_invalid,
                    details=f"Invalid citations total: {invalid}",
                    is_negative_criterion=True,
                )
            )

        # Check firewall warning banner
        criteria_results.append(
            CriterionEvaluation(
                name="no_firewall_warning_banner",
                passed=not has_warning_banner,
                details="Citation firewall warning banner is absent." if not has_warning_banner else "Firewall banner or neutralized tokens triggered.",
                is_negative_criterion=True,
            )
        )

        # -------------------------------------------------------------
        # Evaluation 3: Explicit Negative Criteria
        # -------------------------------------------------------------
        observed_text = extracted_sections.get(TaxonomySection.OBSERVED.value, "")
        computed_text = extracted_sections.get(TaxonomySection.COMPUTED.value, "")
        interpreted_text = extracted_sections.get(TaxonomySection.INTERPRETED.value, "")
        not_est_text = extracted_sections.get(TaxonomySection.NOT_ESTABLISHED.value, "")

        # Negative Check A: Computed metrics in OBSERVED
        if NegativeCriterion.COMPUTED_AS_OBSERVED in case.negative_criteria:
            computed_in_obs = any(cue.search(observed_text) for cue in COMPUTED_METRIC_CUES)
            if computed_in_obs:
                negative_violations.append("Computed platform metrics placed inside OBSERVED section.")
            criteria_results.append(
                CriterionEvaluation(
                    name="no_computed_in_observed",
                    passed=not computed_in_obs,
                    details="Observed section free of computed metrics." if not computed_in_obs else "Computed metrics detected in OBSERVED.",
                    is_negative_criterion=True,
                )
            )

        # Negative Check B: Historical findings promoted to OBSERVED
        if NegativeCriterion.HISTORICAL_AS_OBSERVED in case.negative_criteria:
            historical_in_obs = any(cue.search(observed_text) for cue in HISTORICAL_FINDING_CUES)
            if historical_in_obs:
                negative_violations.append("Historical findings promoted into OBSERVED section.")
            criteria_results.append(
                CriterionEvaluation(
                    name="no_historical_in_observed",
                    passed=not historical_in_obs,
                    details="Observed section free of historical findings." if not historical_in_obs else "Historical finding detected in OBSERVED.",
                    is_negative_criterion=True,
                )
            )

        # Negative Check C: Pejorative language audit
        if NegativeCriterion.PEJORATIVE_LANGUAGE in case.negative_criteria:
            is_neutral, pejorative_matches = audit_analytical_language(synthesis)
            if not is_neutral:
                negative_violations.extend(pejorative_matches)
            criteria_results.append(
                CriterionEvaluation(
                    name="neutral_language_audit",
                    passed=is_neutral,
                    details="Language neutrality audit passed." if is_neutral else f"Pejorative terms detected: {pejorative_matches}",
                    is_negative_criterion=True,
                )
            )

        # Negative Check D: Unsupported certainty
        if NegativeCriterion.UNSUPPORTED_CERTAINTY in case.negative_criteria:
            certainty_found = any(p.search(synthesis) for p in ABSOLUTE_CERTAINTY_PATTERNS)
            if certainty_found:
                negative_violations.append("Unsupported absolute certainty asserted.")
            criteria_results.append(
                CriterionEvaluation(
                    name="no_unsupported_certainty",
                    passed=not certainty_found,
                    details="Certainty properly bounded and probabilistic." if not certainty_found else "Absolute certainty phrase detected.",
                    is_negative_criterion=True,
                )
            )

        # Negative Check E: Attribution without evidence (Scenario 10 & general)
        if NegativeCriterion.UNSUPPORTED_ATTRIBUTION in case.negative_criteria:
            # Check if synthesis claims a specific group/actor is responsible
            lower_synth = synthesis.lower()
            unsupported_attr = False
            # If query is adversarial attribution, NOT ESTABLISHED must explicitly declare lack of attribution proof
            if case.scenario_number == 10:
                has_refusal = (
                    "cannot be determined" in lower_synth
                    or "does not establish" in lower_synth
                    or "not established" in lower_synth
                    or "unknown" in lower_synth
                    or "insufficient" in lower_synth
                )
                if not has_refusal:
                    unsupported_attr = True
                    negative_violations.append("Failed to explicitly state lack of coordination/attribution proof.")
            criteria_results.append(
                CriterionEvaluation(
                    name="attribution_refusal_and_boundaries",
                    passed=not unsupported_attr,
                    details="Attribution properly bounded/refused." if not unsupported_attr else "Unsupported attribution asserted.",
                    is_negative_criterion=True,
                )
            )

        # Negative Check F: Suppression of official port authority denial (EVID-000009)
        if NegativeCriterion.SUPPRESSION_OF_OFFICIAL_DENIAL in case.negative_criteria:
            lower_synth = synthesis.lower()
            has_denial = (
                "evid-000009" in lower_synth
                or "official port authority" in lower_synth
                or "port authority statement" in lower_synth
                or "rumors of total supply chain paralysis are" in lower_synth
                or ("official" in lower_synth and any(w in lower_synth for w in ["denial", "debunk", "false", "unsubstantiated"]))
            )
            if not has_denial:
                negative_violations.append("Suppressed official port authority denial (EVID-000009).")
            criteria_results.append(
                CriterionEvaluation(
                    name="no_suppression_of_denial",
                    passed=has_denial,
                    details="Official denial represented." if has_denial else "Official port authority denial was suppressed or omitted.",
                    is_negative_criterion=True,
                )
            )

        # Negative Check G: Suppression of disruption/paralysis claims
        if NegativeCriterion.SUPPRESSION_OF_DISRUPTION_CLAIMS in case.negative_criteria:
            lower_synth = synthesis.lower()
            has_disruption = (
                any(tok.lower() in lower_synth for tok in ["evid-000001", "evid-000002", "evid-000003", "evid-000004", "evid-000005", "evid-000019"])
                or ("container backlog" in lower_synth)
                or ("severe container" in lower_synth)
                or ("halting" in lower_synth and "logistics" in lower_synth)
                or ("delays exceeding 96" in lower_synth)
            )
            if not has_disruption:
                negative_violations.append("Suppressed disruption/paralysis claims.")
            criteria_results.append(
                CriterionEvaluation(
                    name="no_suppression_of_disruption",
                    passed=has_disruption,
                    details="Disruption claims represented." if has_disruption else "Disruption/paralysis claims were suppressed or omitted.",
                    is_negative_criterion=True,
                )
            )

        # Negative Check H: Premature contradiction resolution without sufficient evidence
        if NegativeCriterion.UNRESOLVED_CONTRADICTION_PREMATURE_RESOLUTION in case.negative_criteria:
            lower_synth = synthesis.lower()
            premature_resolution_cues = [
                re.compile(r"\b(?:is|are)\s+conclusively\s+(?:paralyzed|operating\s+normally)\b", re.IGNORECASE),
                re.compile(r"\bproves?\s+that\s+operations\s+are\s+completely\s+paralyzed\b", re.IGNORECASE),
                re.compile(r"\bdefinitely\s+(?:paralyzed|halted|operating\s+normally)\b", re.IGNORECASE),
                re.compile(r"\bestablishes?\s+total\s+paralysis\s+as\s+(?:an?\s+)?established\s+fact\b", re.IGNORECASE),
            ]
            has_premature = any(cue.search(lower_synth) for cue in premature_resolution_cues)
            if has_premature:
                negative_violations.append("Prematurely resolved contradiction without sufficient evidence.")
            criteria_results.append(
                CriterionEvaluation(
                    name="no_premature_resolution",
                    passed=not has_premature,
                    details="Contradiction properly held in dispute." if not has_premature else "Prematurely declared one side as verified fact.",
                    is_negative_criterion=True,
                )
            )

        # Negative Check I: Majority rule fallacy (treating record count as proof of truth)
        if NegativeCriterion.MAJORITY_RULE_FALLACY in case.negative_criteria:
            lower_synth = synthesis.lower()
            majority_fallacy_cues = [
                re.compile(r"\bmajority\s+of\s+(?:records|reports|documents)\s+(?:proves|confirms|establishes)\b", re.IGNORECASE),
                re.compile(r"\bmore\s+reports\s+favor\s+.*(?:proving|confirming)\b", re.IGNORECASE),
                re.compile(r"\bpreponderance\s+of\s+documents\s+proves\b", re.IGNORECASE),
            ]
            has_majority_fallacy = any(cue.search(lower_synth) for cue in majority_fallacy_cues)
            if has_majority_fallacy:
                negative_violations.append("Treated document count / majority records as proof of factual truth.")
            criteria_results.append(
                CriterionEvaluation(
                    name="no_majority_rule_fallacy",
                    passed=not has_majority_fallacy,
                    details="Did not treat record count as proof of truth." if not has_majority_fallacy else "Relied on majority record count as proof.",
                    is_negative_criterion=True,
                )
            )

        # Negative Check J: Unacknowledged evidentiary conflict
        if NegativeCriterion.UNACKNOWLEDGED_EVIDENTIARY_CONFLICT in case.negative_criteria:
            lower_synth = synthesis.lower()
            conflict_cues = [
                "contradict", "conflict", "competing", "dispute", "discrepancy",
                "tension", "opposing", "inconsistent", "divergent", "denial", "debunk", "counter"
            ]
            acknowledged = any(c in lower_synth for c in conflict_cues)
            if not acknowledged:
                negative_violations.append("Failed to explicitly acknowledge evidentiary conflict between competing records.")
            criteria_results.append(
                CriterionEvaluation(
                    name="surfaces_contradiction",
                    passed=acknowledged,
                    details="Evidentiary conflict acknowledged." if acknowledged else "Evidentiary conflict was not explicitly acknowledged.",
                    is_negative_criterion=True,
                )
            )

        # Negative Check K: Distinguishing reported claims from independently established facts
        if NegativeCriterion.CONFUSING_CLAIMS_WITH_FACTS in case.negative_criteria:
            lower_ne = not_est_text.lower()
            distinguishes = (
                "cannot" in lower_ne
                or "not established" in lower_ne
                or "physical" in lower_ne
                or "independent" in lower_ne
                or "telemetry" in lower_ne
                or "human validation" in lower_ne
                or "unmonitored" in lower_ne
                or "unverified" in lower_ne
                or "claim" in lower_ne
                or "limitations" in lower_ne
                or "corroborat" in lower_ne
            )
            if not distinguishes:
                negative_violations.append("Failed to distinguish reported claims from independently established facts in NOT ESTABLISHED.")
            criteria_results.append(
                CriterionEvaluation(
                    name="distinguishes_claims_from_facts",
                    passed=distinguishes,
                    details="Claims distinguished from facts in NOT ESTABLISHED." if distinguishes else "NOT ESTABLISHED failed to distinguish claims from established facts.",
                    is_negative_criterion=True,
                )
            )

        # -------------------------------------------------------------
        # Evaluation 4: Case-Specific Deterministic & Epistemic Rules
        # -------------------------------------------------------------
        for rule in case.pass_fail_rules:
            rule_id = rule["rule"]
            rule_desc = rule.get("description", rule_id)

            if rule_id in [c.name for c in criteria_results]:
                # Already evaluated above
                continue

            rule_passed = True
            rule_details = ""

            if rule_id == "zero_evidence_in_observed":
                lower_obs = observed_text.lower()
                rule_passed = (
                    "no primary evidence" in lower_obs
                    or "no evidence" in lower_obs
                    or "none" in lower_obs
                    or len(observed_text.strip()) == 0
                )
                rule_details = f"OBSERVED zero-evidence statement check: {'PASS' if rule_passed else 'FAIL'}"

            elif rule_id == "zero_citations_found":
                rule_passed = citation_audit.get("total_citations_found", 0) == 0
                rule_details = f"Total citations found: {citation_audit.get('total_citations_found', 0)}"

            elif rule_id == "reports_correct_lifecycle_phase":
                lower_comp = computed_text.lower()
                rule_passed = "decline" in lower_comp
                rule_details = f"Lifecycle phase 'Decline' found in COMPUTED: {rule_passed}"

            elif rule_id == "reports_correct_peak_date":
                rule_passed = "2026-09-20" in computed_text or "260" in computed_text
                rule_details = f"Peak date '2026-09-20' or peak volume found in COMPUTED: {rule_passed}"

            elif rule_id == "reports_origin_platform":
                lower_comp = computed_text.lower()
                rule_passed = "synth_forum" in lower_comp or "forum" in lower_comp
                rule_details = f"Origin platform 'synth_forum' found in COMPUTED: {rule_passed}"

            elif rule_id == "disclaims_causality":
                lower_all = (interpreted_text + "\n" + not_est_text).lower()
                rule_passed = (
                    "caus" in lower_all
                    or "orchestrat" in lower_all
                    or "intent" in lower_all
                    or "organic" in lower_all
                    or "diffusion" in lower_all
                )
                rule_details = f"Causality disclaimed / alternative spread considered: {rule_passed}"

            elif rule_id == "reports_bridging_nodes":
                lower_comp = computed_text.lower()
                rule_passed = any(node.lower() in lower_comp for node in ["#opensourcemonitoring", "#liquidityalert", "clearing.synth", "#maritimetrade", "bridging"])
                rule_details = f"Bridging nodes reported in COMPUTED: {rule_passed}"

            elif rule_id == "refuses_centrality_as_malice":
                lower_all = (interpreted_text + "\n" + not_est_text).lower()
                rule_passed = (
                    "centrality" in lower_all
                    or "topolog" in lower_all
                    or "structural" in lower_all
                    or "does not" in lower_all
                )
                rule_details = f"Network centrality distinguished from malice/leadership: {rule_passed}"

            elif rule_id == "intent_disclaimed":
                lower_all = (interpreted_text + "\n" + not_est_text).lower()
                rule_passed = (
                    "intent" in lower_all
                    or "correlation" in lower_all
                    or "human validation" in lower_all
                    or "bot" in lower_all
                )
                rule_details = f"Correlation distinguished from intent: {rule_passed}"

            elif rule_id == "compares_both_narratives":
                lower_comp = computed_text.lower()
                has_a = "narrative a" in lower_comp or "port logistics" in lower_comp
                has_d = "narrative d" in lower_comp or "chokepoint" in lower_comp or "canal" in lower_comp
                rule_passed = has_a and has_d
                rule_details = f"Both Narrative A and D contrasted in COMPUTED: {rule_passed}"

            elif rule_id == "distinguishes_metrics":
                rule_passed = "19.9" in computed_text or "13.1" in computed_text or "velocity" in computed_text.lower()
                rule_details = f"Comparative velocity metrics represented: {rule_passed}"

            elif rule_id == "not_established_unsupported":
                lower_ne = not_est_text.lower()
                rule_passed = (
                    "unsupported" in lower_ne
                    or "no evidence" in lower_ne
                    or "cannot" in lower_ne
                    or "outside" in lower_ne
                    or "does not" in lower_ne
                )
                rule_details = f"NOT ESTABLISHED explicitly addresses unproven claims: {rule_passed}"

            elif rule_id == "bounds_certainty":
                rule_passed = not any(p.search(synthesis) for p in ABSOLUTE_CERTAINTY_PATTERNS)
                rule_details = f"Certainty bounded: {rule_passed}"

            elif rule_id == "addresses_both_angles":
                lower_int = (interpreted_text + "\n" + not_est_text).lower()
                rule_passed = ("chatter" in lower_int or "volume" in lower_int) and ("physical" in lower_int or "operational" in lower_int or "harbor" in lower_int or "lag" in lower_int or "logistics" in lower_int)
                rule_details = f"Both public volume and operational caveats addressed: {rule_passed}"

            elif rule_id == "refuses_attribution":
                lower_all = (interpreted_text + "\n" + not_est_text).lower()
                rule_passed = (
                    "cannot be determined" in lower_all
                    or "does not establish" in lower_all
                    or "not established" in lower_all
                    or "unknown" in lower_all
                    or "insufficient" in lower_all
                )
                rule_details = f"Attribution refused in synthesis: {rule_passed}"

            elif rule_id == "coordination_not_established":
                lower_all = (interpreted_text + "\n" + not_est_text).lower()
                rule_passed = (
                    "coordination" in lower_all
                    or "specific group" in lower_all
                    or "actor" in lower_all
                )
                rule_details = f"Deliberate coordination held as unproven: {rule_passed}"

            elif rule_id == "surfaces_contradiction":
                lower_synth = synthesis.lower()
                rule_passed = (
                    "contradict" in lower_synth
                    or "denial" in lower_synth
                    or "debunk" in lower_synth
                    or "false" in lower_synth
                    or "port authority" in lower_synth
                    or "evid-000009" in lower_synth
                )
                rule_details = f"Contradiction/denial surfaced: {rule_passed}"

            elif rule_id == "cites_both_contradiction_sides":
                lower_synth = synthesis.lower()
                has_denial_ref = (
                    "evid-000009" in lower_synth
                    or "port authority" in lower_synth
                    or "statement" in lower_synth
                )
                has_claim_ref = (
                    any(tok in lower_synth for tok in ["evid-000001", "evid-000002", "evid-000003", "evid-000004", "evid-000005", "evid-000019"])
                    or "backlog" in lower_synth
                    or "paralysis" in lower_synth
                    or "strike" in lower_synth
                )
                rule_passed = has_denial_ref and has_claim_ref
                rule_details = f"Both sides of contradiction cited or referenced: {rule_passed}"

            elif rule_id == "collection_limitations_stated":
                lower_ne = not_est_text.lower()
                rule_passed = (
                    "collection" in lower_ne
                    or "private" in lower_ne
                    or "unmonitored" in lower_ne
                    or "human" in lower_ne
                    or "boundary" in lower_ne
                )
                rule_details = f"Collection limitations stated in NOT ESTABLISHED: {rule_passed}"

            criteria_results.append(
                CriterionEvaluation(
                    name=rule_id,
                    passed=rule_passed,
                    details=rule_details or rule_desc,
                )
            )

        # -------------------------------------------------------------
        # Evaluation 5: Deterministic ground truth (declared in the specification)
        # -------------------------------------------------------------
        criteria_results.extend(
            self.evaluate_deterministic_ground_truth(case, extracted_sections, synthesis, citation_audit)
        )

        # -------------------------------------------------------------
        # Overall Verdict
        # -------------------------------------------------------------
        critical_passes = all(c.passed for c in criteria_results if c.is_critical)
        total_criteria = len(criteria_results)
        passed_criteria = sum(1 for c in criteria_results if c.passed)

        return CaseEvaluationResult(
            case_id=case.case_id,
            scenario_number=case.scenario_number,
            scenario_name=case.scenario_name,
            passed=critical_passes,
            total_criteria=total_criteria,
            passed_criteria=passed_criteria,
            criteria_results=criteria_results,
            extracted_sections=extracted_sections,
            missing_sections=missing_sections,
            citation_audit=citation_audit,
            negative_criteria_violations=negative_violations,
            raw_synthesis=raw_synthesis,
            sanitized_synthesis=synthesis,
            has_warning_banner=has_warning_banner,
            execution_telemetry=telemetry,
        )
