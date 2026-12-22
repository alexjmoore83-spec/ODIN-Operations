"""
Comprehensive Test Suite for Milestone 3: Analytical Validation Beta.

Validates all 14 curated synthetic analytical scenarios across:
- Phase 1: Benchmark Dataset & Ground-Truth Specification
- Phase 2: Investigation Relevance & Scoping
- Phase 3: Temporal Metrics & Boundary Conditions
- Phase 4: Evidence Traceability & Citation Integrity
- Phase 5: Thematic Quality & Semantic Isolation
- Phase 6: Quantitative Evaluation Harness Execution
- Phase 7: Regression Safeguards & In-Memory Isolation
"""

import pytest
from datetime import datetime, timezone, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Document,
    DocumentAppearance,
    Evidence,
    Investigation,
    Source,
    AnalyticFinding,
)
from app.investigations.scoping import (
    get_investigation_document_ids,
    get_investigation_documents,
    is_synthetic_document,
    is_synthetic_investigation,
)
from app.nlp.themes import detect_emerging_themes
from app.nlp.keywords import extract_keywords_tfidf, clean_text_for_nlp, strip_publisher_attribution
from app.evidence.citations import validate_citations, sanitize_citations
from app.evaluation.benchmark_dataset import (
    BenchmarkScenario,
    BenchmarkDocSpec,
    build_benchmark_scenarios,
    populate_benchmark_database,
    get_benchmark_reference_time,
)
from app.evaluation.evaluator import AnalyticalEvaluator
from app.evaluation.runner import run_analytical_evaluation_beta


@pytest.fixture
def eval_session():
    """Isolated in-memory SQLite database populated with benchmark fixtures."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    scenarios = build_benchmark_scenarios()
    populate_benchmark_database(session, scenarios=scenarios)

    yield session
    session.close()


def test_phase1_benchmark_dataset_integrity():
    """Verify Phase 1 dataset includes all 14 required scenarios with documented ground truth."""
    scenarios = build_benchmark_scenarios()
    assert len(scenarios) == 14, "Must contain exactly 14 curated scenarios"

    scenario_ids = [s.scenario_id for s in scenarios]
    expected_ids = [f"SCN-{i:02d}" for i in range(1, 15)]
    assert scenario_ids == expected_ids, "Scenarios must be indexed SCN-01 through SCN-14"

    for s in scenarios:
        assert s.name, f"{s.scenario_id} must have a name"
        assert s.description, f"{s.scenario_id} must have a description"
        assert s.rationale, f"{s.scenario_id} must have an explicit methodological rationale"
        assert len(s.documents) > 0, f"{s.scenario_id} must have documents"
        assert s.expected_relevance in ["DIRECTLY_RELEVANT", "TANGENTIALLY_RELEVANT", "IRRELEVANT", "EXCLUDED"]
        assert s.expected_temporal_status in [
            "sustained", "emerging", "stable", "coverage_shift", "backfilled", "sparse", "inactive"
        ]


def test_phase2_investigation_scoping_and_isolation(eval_session):
    """
    Phase 2 scoping is scored against RELEVANCE ground truth (scenario.expected_relevance),
    not against the investigation_id the fixture loader itself wrote (that circular check is
    kept separately as 'provenance').

    Replaces a tautological test that required precision == 1.0 while the irrelevant keyword
    collision scenario (SCN-07) was labelled in-scope and counted as a true positive.
    """
    evaluator = AnalyticalEvaluator(session=eval_session)
    res = evaluator.evaluate_investigation_scoping(target_investigation_id=3)
    scenarios = {s.scenario_id: s for s in build_benchmark_scenarios()}
    scoped = {d.id for d in get_investigation_documents(eval_session, 3, include_synthetic=False)}

    rel = res["relevance"]
    # Every scoped document from an IRRELEVANT scenario must be counted as a false positive...
    irrelevant_ids = {d.doc_id for s in scenarios.values() if s.expected_relevance == "IRRELEVANT" for d in s.documents}
    expected_fp = irrelevant_ids & scoped
    assert {e["doc_id"] for e in rel["false_positive_examples"]} == expected_fp
    assert rel["false_positives"] == len(expected_fp)
    # ...and the headline numbers are the relevance numbers with consistent arithmetic.
    assert res["false_positives"] == rel["false_positives"]
    tp, fp = rel["true_positives"], rel["false_positives"]
    assert res["precision"] == (round(tp / (tp + fp), 4) if tp + fp else 0.0)
    assert res["status"] == ("PASS" if (rel["false_positives"] == 0 and rel["false_negatives"] == 0
                                        and res["cross_investigation_isolated"] and res["synthetic_fixtures_isolated"]) else "FAIL")
    # Provenance plumbing (circular, labelled as such) is still reported.
    assert "Circular" in res["provenance"]["note"]
    assert res["provenance"]["false_negatives"] == 0
    assert res["cross_investigation_isolated"] is True, "Baltic docs (inv 2) must not leak into inv 3"
    assert res["cross_investigation_leaked_count"] == 0
    assert res["synthetic_fixtures_isolated"] is True, "Synthetic docs must not leak into operational inv 3"
    assert res["synthetic_fixtures_leaked_count"] == 0
    assert res["empty_investigation_handled_safely"] is True


def test_phase3_temporal_metrics_all_scenarios(eval_session):
    """Verify Phase 3 temporal calculations: velocity, acceleration, boundaries, and timestamps."""
    evaluator = AnalyticalEvaluator(session=eval_session)
    res = evaluator.evaluate_temporal_metrics()

    assert res["status"] == "PASS"
    assert res["tests_passed"] == res["tests_total"] == 9
    assert res["pass_rate"] == 1.0


def test_phase3_acceleration_boundary_conditions():
    """Verify acceleration is strictly N/A when prior and baseline volume are zero."""
    ref_time = datetime(2026, 10, 10, 12, 0, 0, tzinfo=timezone.utc)
    docs = [
        {
            "id": 1,
            "text": "Newly discovered topic headline A",
            "platform": "news",
            "author": "Wire",
            "published_at": ref_time - timedelta(hours=5),
        },
        {
            "id": 2,
            "text": "Newly discovered topic headline B",
            "platform": "news",
            "author": "Wire",
            "published_at": ref_time - timedelta(hours=10),
        },
        # One historical doc in corpus so earliest_time <= prior_cutoff is True
        {
            "id": 99,
            "text": "Ancient unrelated historical archive record",
            "platform": "archive",
            "author": "archivist",
            "published_at": ref_time - timedelta(hours=300),
        },
    ]

    themes = detect_emerging_themes(docs, n_themes=2, time_window_hours=72, reference_time=ref_time)
    new_theme = [th for th in themes if "Newly" in th["exemplar_text"]][0]

    assert new_theme["recent_volume"] >= 1
    assert new_theme["prior_volume"] == 0
    assert new_theme["velocity_status"] == "newly_observed"
    assert new_theme["velocity_display"] == "New"
    assert new_theme["acceleration"] is None
    assert new_theme["acceleration_display"] == "N/A"
    assert new_theme["acceleration_status"] == "insufficient_history"


def test_phase3_malformed_and_missing_timestamps_robustness():
    """Verify engine handles malformed strings and missing timestamps without crashing."""
    ref_time = datetime(2026, 10, 10, 12, 0, 0, tzinfo=timezone.utc)
    docs = [
        {
            "id": 1,
            "text": "Article with garbage timestamp string",
            "platform": "news",
            "author": "AuthorA",
            "published_at": "this-is-not-a-timestamp",
        },
        {
            "id": 2,
            "text": "Article with None timestamp",
            "platform": "news",
            "author": "AuthorB",
            "published_at": None,
        },
    ]

    themes = detect_emerging_themes(docs, n_themes=1, time_window_hours=72, reference_time=ref_time)
    assert len(themes) == 1
    th = themes[0]
    assert th["velocity"] is None
    assert th["velocity_status"] == "missing_timestamps"
    assert th["velocity_display"] == "N/A"
    assert th["acceleration"] is None
    assert th["acceleration_display"] == "N/A"
    assert th["acceleration_status"] == "unavailable"


def test_phase4_evidence_traceability(eval_session):
    """
    Phase 4 checks are measured on platform outputs. The former contradiction check only
    re-read fixture stance labels, and the former validation-boundary check inserted
    analyst_validated=False and asserted False; both were replaced.
    """
    evaluator = AnalyticalEvaluator(session=eval_session)
    res = evaluator.evaluate_evidence_traceability()

    assert res["tests_total"] == 5
    contra = res["details"]["contradictory_evidence_preservation"]
    # Observed stances come from the platform classifier, ground truth from the fixture.
    assert {r["ground_truth_stance"] for r in contra["stance_rows"]} == {"allegation", "denial"}
    assert all(r["classifier_stance"] in {"supporting", "opposing", "neutral_reporting"} for r in contra["stance_rows"])
    assert contra["both_evidence_tokens_validate"] is True
    assert contra["denial_denominator"] == 2
    boundary = res["details"]["human_validation_boundary_preserved"]
    assert boundary["service"] == "app.investigations.workflow.save_synthesis_as_finding"
    # Only the in-case token survives the citation firewall; cross-case and fabricated tokens are dropped.
    assert boundary["stored_evidence_ids"] == ["EVID-000301"]
    assert res["status"] == ("PASS" if res["tests_passed"] == res["tests_total"] else "FAIL")
    # No AnalyticFinding left behind by the evaluation
    assert eval_session.query(AnalyticFinding).count() == 0


def test_stance_classifier_recognises_denial_inflections():
    """Regression: 'refuting'/'denying' were missed while 'refuted'/'denied' were recognised."""
    from app.nlp.claims import classify_document_stance

    assert classify_document_stance("Harbor authority statement refuting seizure rumors.", []) == "opposing"
    assert classify_document_stance("Ministry is denying the report.", []) == "opposing"
    assert classify_document_stance("Customs reported seizing a container of optics.", []) == "neutral_reporting"


def test_scenario_expectation_fields_are_evaluated(eval_session):
    """The previously unused expected_* fields are compared against platform outputs."""
    evaluator = AnalyticalEvaluator(session=eval_session)
    res = evaluator.evaluate_scenario_expectations()
    expected_fields = {
        "expected_platform_count", "expected_unique_story_count", "expected_acceleration_status",
        "expected_velocity_direction", "expected_temporal_status", "expected_publisher_count",
        "expected_evidence_grounded", "expected_contradiction_present", "expected_synthetic_isolated",
    }
    assert set(res["fields"]) == expected_fields
    assert all(f["total"] == 14 for f in res["fields"].values())
    assert res["comparisons"] == 14 * len(expected_fields)
    for f in res["fields"].values():
        assert f["agree"] + len(f["disagreements"]) == f["total"]
    assert res["status"] == ("PASS" if res["agreements"] == res["comparisons"] else "FAIL")


def test_phase5_thematic_quality_and_publisher_exclusion(eval_session):
    """Verify Phase 5 publisher name filtering, cross-platform spread, and keyword separation."""
    evaluator = AnalyticalEvaluator(session=eval_session)
    res = evaluator.evaluate_thematic_quality()

    assert res["status"] == "PASS"
    assert res["tests_passed"] == res["tests_total"] == 3
    assert res["pass_rate"] == 1.0


def test_phase5_strip_publisher_attribution_helper():
    """Verify headline attribution stripping function isolates titles from publisher suffixes."""
    raw_titles = [
        ("U.S. semiconductor export controls update - Reuters", "U.S. semiconductor export controls update"),
        ("Global chip manufacturing report - Bloomberg", "Global chip manufacturing report"),
        ("Customs inspection clarifies trade rules - SCMP", "Customs inspection clarifies trade rules"),
        ("Offshore transshipment investigation | Financial Times", "Offshore transshipment investigation"),
        ("Article without publisher attribution suffix", "Article without publisher attribution suffix"),
    ]
    for raw, expected in raw_titles:
        cleaned = strip_publisher_attribution(raw)
        assert cleaned == expected, f"Failed to clean '{raw}': got '{cleaned}'"


def test_phase6_full_benchmark_runner_execution():
    """
    The runner executes on an isolated in-memory DB and its overall status is the conjunction
    of phase statuses (it no longer asserts an unconditional PASS).
    """
    report = run_analytical_evaluation_beta(verbose=False)
    assert report["benchmark_scenario_count"] == 14
    assert report["database_isolation"] == "sqlite:///:memory:"
    phases = report["phases"]
    assert set(phases) == {"scoping", "temporal", "traceability", "thematic", "scenario_expectations"}
    expected_overall = "PASS" if all(p["status"] == "PASS" for p in phases.values()) else "FAIL"
    assert report["overall_status"] == expected_overall


def test_empty_investigation_state_handling(eval_session):
    """Verify non-existent or empty investigations produce safe, explicit insufficient-data responses."""
    nonexistent_id = 88888
    doc_ids = get_investigation_document_ids(eval_session, nonexistent_id)
    assert doc_ids == set()

    docs = get_investigation_documents(eval_session, nonexistent_id)
    assert docs == []

    themes = detect_emerging_themes([], n_themes=5, time_window_hours=72)
    assert themes == []
