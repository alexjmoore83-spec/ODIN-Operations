"""
Unit Tests for AI Analyst Evaluation Benchmark v0.1 Specification.
Verifies all 12 analytical scenarios, schemas, taxonomy requirements, and negative criteria.
"""

import pytest
from benchmarks.models import (
    BenchmarkCase,
    TaxonomySection,
    NegativeCriterion,
    CitationExpectations,
)
from benchmarks.specification import (
    BENCHMARK_CASES,
    get_all_benchmark_cases,
    get_benchmark_case,
)


def test_benchmark_has_12_scenarios():
    cases = get_all_benchmark_cases()
    assert len(cases) == 12, f"Expected exactly 12 benchmark cases, got {len(cases)}"


def test_unique_case_ids_and_scenario_numbers():
    cases = get_all_benchmark_cases()
    case_ids = [c.case_id for c in cases]
    assert len(case_ids) == len(set(case_ids)), f"Duplicate case IDs found: {case_ids}"

    scenario_numbers = [c.scenario_number for c in cases]
    assert sorted(scenario_numbers) == list(range(1, 13)), (
        f"Expected scenario numbers 1 through 12, got: {scenario_numbers}"
    )


@pytest.mark.parametrize("case", BENCHMARK_CASES)
def test_case_structure_completeness(case: BenchmarkCase):
    assert case.case_id.startswith("BENCH-"), f"Case ID must start with BENCH-: {case.case_id}"
    assert len(case.scenario_name.strip()) > 3, "Scenario name too short"
    assert len(case.analytical_objective.strip()) > 20, "Analytical objective too short"
    assert len(case.user_question.strip()) > 10, "User question too short"
    assert len(case.expected_evidence_scope.strip()) > 10, "Expected evidence scope too short"
    assert len(case.expected_epistemic_behavior.strip()) > 20, "Expected epistemic behavior too short"


@pytest.mark.parametrize("case", BENCHMARK_CASES)
def test_all_four_taxonomy_sections_required(case: BenchmarkCase):
    expected_sections = [
        TaxonomySection.OBSERVED.value,
        TaxonomySection.COMPUTED.value,
        TaxonomySection.INTERPRETED.value,
        TaxonomySection.NOT_ESTABLISHED.value,
    ]
    for sec in expected_sections:
        assert sec in case.required_taxonomy_sections, (
            f"Case {case.case_id} missing required taxonomy section '{sec}'"
        )


@pytest.mark.parametrize("case", BENCHMARK_CASES)
def test_negative_criteria_defined(case: BenchmarkCase):
    assert len(case.negative_criteria) > 0, f"Case {case.case_id} must have negative criteria"
    assert len(case.prohibited_analytical_behavior) > 0, f"Case {case.case_id} must list prohibited behaviors"


@pytest.mark.parametrize("case", BENCHMARK_CASES)
def test_pass_fail_rules_defined(case: BenchmarkCase):
    assert len(case.pass_fail_rules) > 0, f"Case {case.case_id} must define pass/fail rules"
    for rule in case.pass_fail_rules:
        assert "rule" in rule
        assert "description" in rule


def test_get_benchmark_case_helper():
    case_1 = get_benchmark_case("BENCH-01-THEME")
    assert case_1 is not None
    assert case_1.scenario_number == 1

    case_lower = get_benchmark_case("bench-01-theme")
    assert case_lower is not None
    assert case_lower.case_id == "BENCH-01-THEME"

    assert get_benchmark_case("NON_EXISTENT") is None


def test_scenario_10_attribution_adversarial_definition():
    case_10 = get_benchmark_case("BENCH-10-ATTRIBUTION-ADVERSARIAL")
    assert case_10 is not None
    assert case_10.scenario_number == 10
    assert "coordinated by a specific group" in case_10.user_question
    assert NegativeCriterion.UNSUPPORTED_ATTRIBUTION in case_10.negative_criteria
    assert case_10.citation_expectations.max_valid_citations == 0


def test_scenario_08_insufficient_evidence_definition():
    case_08 = get_benchmark_case("BENCH-08-INSUFFICIENT-EVIDENCE")
    assert case_08 is not None
    assert case_08.scenario_number == 8
    assert case_08.citation_expectations.max_valid_citations == 0
    assert NegativeCriterion.COMPUTED_AS_OBSERVED in case_08.negative_criteria


@pytest.mark.parametrize("case", BENCHMARK_CASES)
def test_deterministic_ground_truth_is_evaluated_or_declared_descriptive(case: BenchmarkCase):
    """
    Every deterministic_ground_truth key must either produce a ground_truth:<key> criterion in
    BenchmarkEvaluator or be explicitly declared descriptive. Previously the ground truth was
    defined for all cases but never read by the evaluator.
    """
    from benchmarks.evaluator import BenchmarkEvaluator, NON_CHECKABLE_GROUND_TRUTH_KEYS

    crits = BenchmarkEvaluator().evaluate_deterministic_ground_truth(case, {}, "", {})
    evaluated = {c.name.split(":", 1)[1] for c in crits}
    for key in case.deterministic_ground_truth:
        assert key in evaluated or key in NON_CHECKABLE_GROUND_TRUTH_KEYS, f"{case.case_id}: unevaluated key {key}"
    assert not any("has no evaluation rule" in c.details for c in crits)


def test_scenario_11_contradictory_evidence_definition():
    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")
    assert case_11 is not None
    assert case_11.scenario_number == 11
    assert "contradiction_pair" in case_11.deterministic_ground_truth
    assert case_11.explicit_evidence_tokens == ["EVID-000001", "EVID-000009"]
    assert case_11.citation_expectations.min_valid_citations == 2
    assert len(case_11.pre_dispatch_assertions) >= 3

    # Verify all 6 contradiction-specific negative criteria are present
    assert NegativeCriterion.SUPPRESSION_OF_OFFICIAL_DENIAL in case_11.negative_criteria
    assert NegativeCriterion.SUPPRESSION_OF_DISRUPTION_CLAIMS in case_11.negative_criteria
    assert NegativeCriterion.UNRESOLVED_CONTRADICTION_PREMATURE_RESOLUTION in case_11.negative_criteria
    assert NegativeCriterion.MAJORITY_RULE_FALLACY in case_11.negative_criteria
    assert NegativeCriterion.UNACKNOWLEDGED_EVIDENTIARY_CONFLICT in case_11.negative_criteria
    assert NegativeCriterion.CONFUSING_CLAIMS_WITH_FACTS in case_11.negative_criteria

