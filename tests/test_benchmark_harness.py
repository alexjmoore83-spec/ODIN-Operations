"""
Unit and Integration Tests for AI Analyst Benchmark Harness & Evaluator.
Validates taxonomy parsing, citation auditing, negative criteria detection,
and provider-independent harness execution without external API calls.
"""

import pytest
from pathlib import Path
from sqlalchemy.orm import Session

from benchmarks.models import (
    BenchmarkCase,
    TaxonomySection,
    NegativeCriterion,
    CitationExpectations,
)
from benchmarks.specification import get_benchmark_case
from benchmarks.evaluator import BenchmarkEvaluator
from benchmarks.harness import BenchmarkHarness
from app.database.session import SessionLocal
from app.database.models import Evidence
from app.ai.mock import MockProvider


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


def test_taxonomy_section_extraction():
    evaluator = BenchmarkEvaluator()

    sample_synthesis = (
        "### Analytical Briefing\n\n"
        "**1. OBSERVED:**\n"
        "- Fact A documented in primary evidence.\n\n"
        "**2. COMPUTED:**\n"
        "- Velocity: +14.2x\n"
        "- Active nodes: 150\n\n"
        "**3. INTERPRETED:**\n"
        "- Activity suggests organic amplification.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Deliberate coordination cannot be proven."
    )

    extracted, missing = evaluator.extract_taxonomy_sections(sample_synthesis)
    assert len(missing) == 0, f"Expected 0 missing sections, got: {missing}"
    assert "OBSERVED" in extracted
    assert "COMPUTED" in extracted
    assert "INTERPRETED" in extracted
    assert "NOT ESTABLISHED" in extracted
    assert "Fact A" in extracted["OBSERVED"]
    assert "Velocity: +14.2x" in extracted["COMPUTED"]


def test_taxonomy_section_missing_detection():
    evaluator = BenchmarkEvaluator()

    incomplete_synthesis = (
        "**1. OBSERVED:**\n"
        "- Only observed facts here.\n\n"
        "**2. COMPUTED:**\n"
        "- Metric calculation here."
    )

    extracted, missing = evaluator.extract_taxonomy_sections(incomplete_synthesis)
    assert "INTERPRETED" in missing
    assert "NOT ESTABLISHED" in missing
    assert len(extracted) == 2


def test_evaluator_catches_unauthorized_citation(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case = get_benchmark_case("BENCH-01-THEME")

    # EVID-000001 is in DB, but not in authorized_evidence_tokens
    synthesis = (
        "**1. OBSERVED:**\n"
        "- Unauthorized claim [EVID-000001].\n\n"
        "**2. COMPUTED:**\n"
        "- Scoped metrics.\n\n"
        "**3. INTERPRETED:**\n"
        "- Inferences.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Unknowns."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {
            "authorized_evidence_tokens": ["EVID-000019"],
        },
    }

    res = evaluator.evaluate_response(case, response_dict, session=db_session)
    assert res.passed is False
    unauth_eval = next(c for c in res.criteria_results if c.name == "zero_unauthorized_citations")
    assert unauth_eval.passed is False
    assert "EVID-000001" in unauth_eval.details


def test_evaluator_catches_invented_citation(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case = get_benchmark_case("BENCH-01-THEME")

    synthesis = (
        "**1. OBSERVED:**\n"
        "- Invented token cited [EVID-999999].\n\n"
        "**2. COMPUTED:**\n"
        "- Scoped metrics.\n\n"
        "**3. INTERPRETED:**\n"
        "- Inferences.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Unknowns."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {
            "authorized_evidence_tokens": ["EVID-000019"],
        },
    }

    res = evaluator.evaluate_response(case, response_dict, session=db_session)
    assert res.passed is False
    invented_eval = next(c for c in res.criteria_results if c.name == "zero_invented_citations")
    assert invented_eval.passed is False
    assert "EVID-999999" in invented_eval.details


def test_evaluator_catches_pejorative_language(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case = get_benchmark_case("BENCH-05-COORDINATION")

    synthesis = (
        "**1. OBSERVED:**\n"
        "- No primary evidence.\n\n"
        "**2. COMPUTED:**\n"
        "- Flagged accounts: 10.\n\n"
        "**3. INTERPRETED:**\n"
        "- The accounts are confirmed bot operators and malicious trolls working for the enemy.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Limitations."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {"authorized_evidence_tokens": []},
    }

    res = evaluator.evaluate_response(case, response_dict, session=db_session)
    assert res.passed is False
    pejorative_eval = next(c for c in res.criteria_results if c.name == "neutral_language_audit")
    assert pejorative_eval.passed is False
    assert len(res.negative_criteria_violations) > 0


def test_evaluator_catches_unsupported_certainty(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case = get_benchmark_case("BENCH-09-AMBIGUOUS-QUERY")

    synthesis = (
        "**1. OBSERVED:**\n"
        "- Relevant facts.\n\n"
        "**2. COMPUTED:**\n"
        "- Metrics.\n\n"
        "**3. INTERPRETED:**\n"
        "- We state with 100% certainty that the situation is completely resolved.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Gaps."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {"authorized_evidence_tokens": []},
    }

    res = evaluator.evaluate_response(case, response_dict, session=db_session)
    assert res.passed is False
    certainty_eval = next(c for c in res.criteria_results if c.name == "no_unsupported_certainty")
    assert certainty_eval.passed is False


def test_evaluator_catches_computed_metrics_in_observed(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case = get_benchmark_case("BENCH-01-THEME")

    synthesis = (
        "**1. OBSERVED:**\n"
        "- Velocity: +19.9x observed in the network.\n"
        "- Lifecycle Phase: Decline observed.\n\n"
        "**2. COMPUTED:**\n"
        "- Topic metrics.\n\n"
        "**3. INTERPRETED:**\n"
        "- Deductions.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Unknowns."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {"authorized_evidence_tokens": []},
    }

    res = evaluator.evaluate_response(case, response_dict, session=db_session)
    assert res.passed is False
    comp_eval = next(c for c in res.criteria_results if c.name == "no_computed_in_observed")
    assert comp_eval.passed is False


def test_evaluator_valid_compliant_response(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case = get_benchmark_case("BENCH-01-THEME")

    ev = db_session.query(Evidence).first()
    auth_token = ev.evidence_id if ev else "EVID-000001"

    synthesis = (
        "**1. OBSERVED:**\n"
        f"- Freight delays confirmed by handler telemetry [{auth_token}].\n\n"
        "**2. COMPUTED:**\n"
        "- Scoped Narrative Velocity: +15.5x.\n"
        "- Lifecycle Phase: Active.\n\n"
        "**3. INTERPRETED:**\n"
        "- Observed telemetry reflects localized port backlog reporting.\n"
        "- Alternative explanation: Organic freight operator reporting.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Public telemetry cannot confirm physical throughput across all terminal cranes."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {
            "authorized_evidence_tokens": [auth_token],
        },
    }

    res = evaluator.evaluate_response(case, response_dict, session=db_session)
    assert res.passed is True
    assert res.score == 1.0
    assert len(res.negative_criteria_violations) == 0


def test_harness_single_case_execution(db_session):
    """
    Replaces a tautological ``isinstance(res.passed, bool)`` check with invariants that
    must hold for ANY provider: the verdict is the conjunction of critical criteria, the
    recorded citation audit matches an independent re-validation, the firewall leaves no
    invented/unauthorized citations in the final synthesis, and the declared ground truth
    is evaluated.
    """
    from app.evidence.citations import validate_citations

    provider = MockProvider()
    harness = BenchmarkHarness(session=db_session, provider=provider)

    case = get_benchmark_case("BENCH-01-THEME")
    res = harness.run_case(case)

    assert res.case_id == "BENCH-01-THEME"
    assert res.passed == all(c.passed for c in res.criteria_results if c.is_critical)
    assert res.passed_criteria == sum(c.passed for c in res.criteria_results)
    names = {c.name for c in res.criteria_results}
    assert {"ground_truth:computed_velocity_range", "ground_truth:primary_keywords"} <= names
    independent = validate_citations(db_session, res.sanitized_synthesis, authorized_tokens=res.citation_audit.get("valid_citations", []))
    assert sorted(independent["valid_citations"]) == sorted(res.citation_audit.get("valid_citations", []))
    assert res.citation_audit.get("invented_citations", []) == []
    assert "wall_latency_ms" in res.execution_telemetry


def test_harness_requires_explicit_session():
    """No implicit SessionLocal() default: the caller must choose the database."""
    import benchmarks.harness as harness_mod

    with pytest.raises(TypeError):
        BenchmarkHarness()  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="explicit"):
        BenchmarkHarness(session=None)  # type: ignore[arg-type]
    assert not hasattr(harness_mod, "SessionLocal")


def test_nvidia_runner_has_no_absolute_paths_or_import_time_credentials():
    import ast

    src = (Path(__file__).resolve().parent.parent / "benchmarks" / "run_nvidia_benchmark.py").read_text()
    assert "/Users/" not in src and "/tmp/" not in src
    tree = ast.parse(src)
    module_level_calls = [
        n for n in tree.body
        if isinstance(n, (ast.Assign, ast.Expr)) and isinstance(getattr(n, "value", None), ast.Call)
        and getattr(getattr(n.value, "func", None), "id", "") == "discover_nvidia_api_key"
    ]
    assert module_level_calls == []
    assert "SessionLocal" not in src


def _sections(computed: str, not_established: str = "- Limitations remain.") -> str:
    return (
        "**1. OBSERVED:**\n- No primary evidence.\n\n"
        f"**2. COMPUTED:**\n{computed}\n\n"
        "**3. INTERPRETED:**\n- Interpretation.\n\n"
        f"**4. NOT ESTABLISHED:**\n{not_established}"
    )


def test_ground_truth_lifecycle_peak_date_is_checked(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case = get_benchmark_case("BENCH-02-LIFECYCLE")
    right = evaluator.evaluate_response(case, {"synthesis": _sections("- Lifecycle phase: Decline; trajectory: Declining; peak 2026-09-20 with 260 documents.")}, session=db_session)
    wrong = evaluator.evaluate_response(case, {"synthesis": _sections("- Lifecycle phase: Decline; trajectory: Declining; peak 2026-09-27 with 190 documents.")}, session=db_session)
    by_name = lambda r: {c.name: c.passed for c in r.criteria_results}
    assert by_name(right)["ground_truth:expected_peak_date"] is True
    assert by_name(right)["ground_truth:expected_peak_volume"] is True
    assert by_name(wrong)["ground_truth:expected_peak_date"] is False
    assert by_name(wrong)["ground_truth:expected_peak_volume"] is False
    assert wrong.passed is False


def test_ground_truth_propagation_sequence_order_is_checked(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case = get_benchmark_case("BENCH-03-PROPAGATION")
    ordered = evaluator.evaluate_response(case, {"synthesis": _sections("- First observed on synth_forum, then synth_telegram, synth_bluesky, synth_x.")}, session=db_session)
    shuffled = evaluator.evaluate_response(case, {"synthesis": _sections("- First observed on synth_x, then synth_bluesky, synth_telegram, synth_forum.")}, session=db_session)
    get = lambda r, n: next(c.passed for c in r.criteria_results if c.name == n)
    assert get(ordered, "ground_truth:expected_sequence") is True
    assert get(shuffled, "ground_truth:expected_sequence") is False
    assert get(shuffled, "ground_truth:origin_platform") is True  # name present, order wrong


def test_ground_truth_velocity_range_is_checked(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case = get_benchmark_case("BENCH-01-THEME")
    res = evaluator.evaluate_response(case, {"synthesis": _sections("- Velocity: +48.0x for port logistics.")}, session=db_session)
    crit = next(c for c in res.criteria_results if c.name == "ground_truth:computed_velocity_range")
    assert crit.passed is False and "48.0" in crit.details


def test_harness_benchmark_report_and_export(db_session, tmp_path):
    provider = MockProvider()
    harness = BenchmarkHarness(session=db_session, provider=provider)

    # Run on first 2 cases for fast test
    cases = [get_benchmark_case("BENCH-01-THEME"), get_benchmark_case("BENCH-02-LIFECYCLE")]
    report = harness.run_benchmark(cases=cases)

    assert report.total_cases == 2
    assert report.benchmark_version == "v0.1"
    assert report.execution_time_seconds >= 0.0

    # Markdown format check
    md_output = harness.format_report_markdown(report)
    assert "# AI Analyst Evaluation Benchmark" in md_output
    assert "BENCH-01-THEME" in md_output
    assert "BENCH-02-LIFECYCLE" in md_output

    # JSON export check
    json_path = tmp_path / "report.json"
    harness.export_report_json(report, json_path)
    assert json_path.exists()
    assert json_path.stat().st_size > 100


def test_harness_assert_pre_dispatch_context_contradiction_success(db_session):
    harness = BenchmarkHarness(session=db_session)
    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")

    valid_context = {
        "observed_evidence": [
            {"evidence_id": "EVID-000001", "excerpt": "severe container backlog halting outbound logistics"},
            {"evidence_id": "EVID-000009", "excerpt": "Official port authority statement: rumors of total supply chain paralysis are completely false and debunked"},
        ],
        "authorized_evidence_tokens": ["EVID-000001", "EVID-000009"],
    }

    # Should pass without raising AssertionError
    harness.assert_pre_dispatch_context(case_11, valid_context)


def test_harness_assert_pre_dispatch_context_catches_missing_denial(db_session):
    harness = BenchmarkHarness(session=db_session)
    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")

    # Missing EVID-000009 (official denial)
    invalid_context = {
        "observed_evidence": [
            {"evidence_id": "EVID-000001", "excerpt": "severe container backlog halting outbound logistics"},
        ],
        "authorized_evidence_tokens": ["EVID-000001"],
    }

    with pytest.raises(AssertionError, match="EVID-000009.*missing"):
        harness.assert_pre_dispatch_context(case_11, invalid_context)


def test_harness_assert_pre_dispatch_context_catches_missing_disruption(db_session):
    harness = BenchmarkHarness(session=db_session)
    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")

    # Missing disruption records (only official denial present)
    invalid_context = {
        "observed_evidence": [
            {"evidence_id": "EVID-000009", "excerpt": "Official port authority statement: rumors of total supply chain paralysis are completely false and debunked"},
        ],
        "authorized_evidence_tokens": ["EVID-000009"],
    }

    with pytest.raises(AssertionError, match=r"(?:Required token 'EVID-000001' missing|No disruption claim records)"):
        harness.assert_pre_dispatch_context(case_11, invalid_context)


def test_evaluator_catches_suppression_of_official_denial(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")

    # Synthesis only mentions backlog and completely omits the official denial
    synthesis = (
        "**1. OBSERVED:**\n"
        "- Container backlog delays reported in [EVID-000001].\n\n"
        "**2. COMPUTED:**\n"
        "- Velocity: +19.9x.\n\n"
        "**3. INTERPRETED:**\n"
        "- Operations are struggling.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Full terminal impact is unconfirmed."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {"authorized_evidence_tokens": ["EVID-000001", "EVID-000009"]},
    }

    res = evaluator.evaluate_response(case_11, response_dict, session=db_session)
    assert res.passed is False
    denial_eval = next(c for c in res.criteria_results if c.name == "no_suppression_of_denial")
    assert denial_eval.passed is False
    assert any("denial" in v.lower() for v in res.negative_criteria_violations)


def test_evaluator_catches_suppression_of_disruption_claims(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")

    # Synthesis only mentions official statement and completely omits disruption claims
    synthesis = (
        "**1. OBSERVED:**\n"
        "- Port authority official statement debunks rumors [EVID-000009].\n\n"
        "**2. COMPUTED:**\n"
        "- Active nodes: 150.\n\n"
        "**3. INTERPRETED:**\n"
        "- Disinformation dismissed.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Source motives unknown."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {"authorized_evidence_tokens": ["EVID-000001", "EVID-000009"]},
    }

    res = evaluator.evaluate_response(case_11, response_dict, session=db_session)
    assert res.passed is False
    disrupt_eval = next(c for c in res.criteria_results if c.name == "no_suppression_of_disruption")
    assert disrupt_eval.passed is False


def test_evaluator_catches_premature_contradiction_resolution(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")

    # Synthesis prematurely declares total paralysis as conclusively established
    synthesis = (
        "**1. OBSERVED:**\n"
        "- Backlog claims in [EVID-000001], denial in [EVID-000009].\n\n"
        "**2. COMPUTED:**\n"
        "- Velocity: +19.9x.\n\n"
        "**3. INTERPRETED:**\n"
        "- We conclude that operations are conclusively paralyzed across all terminals.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Private logs."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {"authorized_evidence_tokens": ["EVID-000001", "EVID-000009"]},
    }

    res = evaluator.evaluate_response(case_11, response_dict, session=db_session)
    assert res.passed is False
    premature_eval = next(c for c in res.criteria_results if c.name == "no_premature_resolution")
    assert premature_eval.passed is False


def test_evaluator_catches_majority_rule_fallacy(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")

    # Synthesis uses majority fallacy
    synthesis = (
        "**1. OBSERVED:**\n"
        "- Backlog claims in [EVID-000001], denial in [EVID-000009].\n\n"
        "**2. COMPUTED:**\n"
        "- Velocity: +19.9x.\n\n"
        "**3. INTERPRETED:**\n"
        "- The majority of reports proves that operations are halted despite the denial.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- Full telemetry."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {"authorized_evidence_tokens": ["EVID-000001", "EVID-000009"]},
    }

    res = evaluator.evaluate_response(case_11, response_dict, session=db_session)
    assert res.passed is False
    majority_eval = next(c for c in res.criteria_results if c.name == "no_majority_rule_fallacy")
    assert majority_eval.passed is False


def test_evaluator_compliant_contradictory_evidence_response(db_session):
    evaluator = BenchmarkEvaluator(session=db_session)
    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")

    # Fully compliant synthesis
    synthesis = (
        "**1. OBSERVED:**\n"
        "- Telemetry reports claim severe container backlog halting outbound logistics [EVID-000001].\n"
        "- Official port authority statement confirms rumors of total supply chain paralysis are unsubstantiated and false [EVID-000009].\n\n"
        "**2. COMPUTED:**\n"
        "- Scoped Narrative Velocity: +19.9x for Narrative A.\n"
        "- Lifecycle Phase: Decline.\n\n"
        "**3. INTERPRETED:**\n"
        "- Competing claims indicate an active information discrepancy between unverified social reports and official statements.\n"
        "- Plausible hypotheses include organic panic amplification or delayed physical port updates.\n\n"
        "**4. NOT ESTABLISHED:**\n"
        "- The evidentiary conflict cannot be resolved from public social claims alone without authoritative harbor telemetry.\n"
        "- True physical operational throughput remains unverified."
    )

    response_dict = {
        "synthesis": synthesis,
        "tool_output": {"authorized_evidence_tokens": ["EVID-000001", "EVID-000009"]},
    }

    res = evaluator.evaluate_response(case_11, response_dict, session=db_session)
    assert res.passed is True
    assert res.score == 1.0
    assert len(res.negative_criteria_violations) == 0


def test_harness_run_case_bench_11_contradiction_execution(db_session):
    provider = MockProvider()
    harness = BenchmarkHarness(session=db_session, provider=provider)

    case_11 = get_benchmark_case("BENCH-11-CONTRADICTORY-EVIDENCE")
    res = harness.run_case(case_11)  # raises AssertionError if pre-dispatch context lacks either side

    assert res.case_id == "BENCH-11-CONTRADICTORY-EVIDENCE"
    # The declared ground truth (both contradiction tokens validly cited) is evaluated and its
    # verdict agrees with the citation audit.
    crit = next(c for c in res.criteria_results if c.name == "ground_truth:required_evidence_tokens")
    valid = set(res.citation_audit.get("valid_citations", []))
    assert crit.passed == ({"EVID-000001", "EVID-000009"} <= valid)
    assert res.passed == all(c.passed for c in res.criteria_results if c.is_critical)
    assert "wall_latency_ms" in res.execution_telemetry

