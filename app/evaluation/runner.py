"""
Analytical Validation Beta: Quantitative Evaluation Runner (Milestone 3 Phase 6).

Executes the benchmark evaluation in an isolated in-memory database and generates
a structured quantitative evaluation report.
"""

from typing import Dict, Any, List, Optional, Tuple
import json
from datetime import datetime, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base
from app.evaluation.benchmark_dataset import (
    build_benchmark_scenarios,
    populate_benchmark_database,
    get_benchmark_reference_time,
)
from app.evaluation.evaluator import AnalyticalEvaluator


def run_analytical_evaluation_beta(verbose: bool = True) -> Dict[str, Any]:
    """
    Execute the Milestone 3 Analytical Validation Beta benchmark suite.
    Uses an isolated in-memory SQLite database to ensure persistent databases are untouched.
    """
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    try:
        scenarios = build_benchmark_scenarios()
        load_summary = populate_benchmark_database(session, scenarios=scenarios)

        evaluator = AnalyticalEvaluator(session=session, scenarios=scenarios)
        report = evaluator.run_full_evaluation()
        report["database_isolation"] = "sqlite:///:memory:"
        report["fixtures_loaded"] = load_summary

        if verbose:
            print_text_report(report)

        return report
    finally:
        session.close()


# =============================================================================
# Analytical Validation Beta v2
# =============================================================================
V2_DISCLAIMER = (
    "Synthetic-benchmark results. They characterise detector behaviour on generated data with "
    "known ground truth and are NOT estimates of real-world operational performance."
)


def _json_default(o: Any) -> Any:
    import numpy as np

    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    return str(o)


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=_json_default)


def _run_split(split: str) -> Dict[str, Any]:
    import time

    from app.evaluation.validation_spec import SPLITS, suite_seed
    from app.evaluation.validation_v2 import SUITE_FUNCS, SUITES, run_robustness_suite

    results: Dict[str, Any] = {}
    timings: Dict[str, float] = {}
    for suite in SUITES:
        t0 = time.perf_counter()
        results[suite] = SUITE_FUNCS[suite](SPLITS[split][suite], suite_seed(split, suite))
        timings[suite] = round(time.perf_counter() - t0, 2)
    t0 = time.perf_counter()
    results["robustness"] = run_robustness_suite(suite_seed(split, "robustness"))
    timings["robustness"] = round(time.perf_counter() - t0, 2)
    return {"results": json.loads(_canonical(results)), "timings_seconds": timings}


def _verdicts(split_results: Dict[str, Any], exclude: Tuple[str, ...] = ("reproducibility.identical_metrics",)) -> List[Dict[str, Any]]:
    """Verdicts for headline metrics; ``exclude`` lists metrics produced outside the suites."""
    from app.evaluation.validation_spec import THRESHOLDS, evaluate_threshold

    out = []
    for suite, res in split_results.items():
        for metric, obj in res.get("headline", {}).items():
            v = evaluate_threshold(metric, obj.get("value"))
            v.update({"suite": suite, "numerator": obj.get("numerator"), "denominator": obj.get("denominator"),
                      "ci95": obj.get("ci95"), "ci_method": obj.get("ci_method")})
            out.append(v)
    declared = set(THRESHOLDS)
    measured = {v["metric"] for v in out}
    for missing in sorted(declared - measured - set(exclude)):
        out.append({"metric": missing, "value": None, "verdict": "NOT_MEASURED"})
    return out


def run_analytical_validation_v2(
    splits: Tuple[str, ...] = ("development", "heldout"),
    check_reproducibility: bool = True,
    include_legacy_m3: bool = True,
) -> Dict[str, Any]:
    """
    Run Analytical Validation Beta v2 entirely offline (in-memory SQLite per world).
    Held-out verdicts use thresholds declared in app.evaluation.validation_spec.
    """
    import logging
    import platform as _platform

    import networkx
    import numpy
    import pandas
    import scipy
    import sklearn

    from app.evaluation.validation_spec import SPEC_VERSION, SPLITS, SUITE_OFFSETS, THRESHOLDS, THRESHOLDS_DECLARED_AT, suite_seed

    previous_disable = logging.root.manager.disable
    logging.disable(logging.INFO)
    try:
        report: Dict[str, Any] = {
            "spec_version": SPEC_VERSION,
            "thresholds_declared_at": THRESHOLDS_DECLARED_AT,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "disclaimer": V2_DISCLAIMER,
            "database_isolation": "fresh sqlite:///:memory: engine per synthetic world; no persistent database is opened",
            "environment": {"python": _platform.python_version(), "numpy": numpy.__version__, "pandas": pandas.__version__,
                            "scikit_learn": sklearn.__version__, "networkx": networkx.__version__, "scipy": scipy.__version__},
            "splits": {},
            "results": {},
            "timings_seconds": {},
            "thresholds": THRESHOLDS,
        }
        for split in splits:
            report["splits"][split] = {
                "master_seed": SPLITS[split]["master_seed"],
                "purpose": SPLITS[split]["purpose"],
                "suite_seeds": {s: suite_seed(split, s) for s in SUITE_OFFSETS},
                "generator_parameters": {k: v for k, v in SPLITS[split].items() if k not in ("master_seed", "purpose")},
            }
            run = _run_split(split)
            report["results"][split] = run["results"]
            report["timings_seconds"][split] = run["timings_seconds"]

        if "heldout" in report["results"]:
            verdicts = _verdicts(report["results"]["heldout"])
            report["heldout_verdicts"] = verdicts
            report["summary"] = {
                k: sum(1 for v in verdicts if v["verdict"] == k)
                for k in ("PASS", "FAIL", "REPORT_ONLY", "NOT_MEASURED", "NOT_COMPUTABLE", "UNDECLARED")
            }
            report["failed_metrics"] = [v["metric"] for v in verdicts if v["verdict"] == "FAIL"]
        if "development" in report["results"]:
            report["development_verdicts_informational_only"] = _verdicts(report["results"]["development"])

        if check_reproducibility and "heldout" in report["results"]:
            rerun = _run_split("heldout")["results"]
            first = report["results"]["heldout"]
            differing = [s for s in first if _canonical(first[s]) != _canonical(rerun.get(s))]
            identical = 1 if not differing else 0
            report["reproducibility"] = {
                "method": "held-out split executed twice in the same process with fresh in-memory databases; canonical JSON of all suite results compared (timings excluded)",
                "identical": bool(identical), "differing_suites": differing,
            }
            from app.evaluation.validation_spec import evaluate_threshold

            rv = evaluate_threshold("reproducibility.identical_metrics", identical)
            rv.update({"suite": "reproducibility", "numerator": len(first) - len(differing), "denominator": len(first)})
            report["heldout_verdicts"].append(rv)
            report["summary"][rv["verdict"]] = report["summary"].get(rv["verdict"], 0) + 1
            if rv["verdict"] == "FAIL":
                report["failed_metrics"].append("reproducibility.identical_metrics")

        if include_legacy_m3:
            legacy = run_analytical_evaluation_beta(verbose=False)
            report["legacy_m3_curated_scenarios"] = json.loads(_canonical(legacy))
        return report
    finally:
        logging.disable(previous_disable)


def write_v2_report(report: Dict[str, Any], output_dir: Any) -> str:
    """Write results_<UTC date>.json to output_dir and return its path."""
    from pathlib import Path

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    date = report["generated_at_utc"][:10]
    path = out / f"results_{date}.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=False, default=_json_default))
    return str(path)


def format_v2_summary(report: Dict[str, Any]) -> str:
    lines = ["=" * 78, f"ANALYTICAL VALIDATION BETA v2 ({report['spec_version']})", "=" * 78, report["disclaimer"], ""]
    for split, seeds in report["splits"].items():
        lines.append(f"split={split:<12} master_seed={seeds['master_seed']}")
    if "heldout_verdicts" in report:
        lines.append("")
        lines.append(f"{'HELD-OUT METRIC':<62} {'VALUE':>9} {'DENOM':>7} {'THRESHOLD':>11}  VERDICT")
        for v in report["heldout_verdicts"]:
            val = v.get("value")
            vs = f"{val:.4f}" if isinstance(val, float) else str(val)
            thr = v.get("threshold", "")
            lines.append(f"{v['metric']:<62} {vs:>9} {str(v.get('denominator') or ''):>7} {str(thr):>11}  {v['verdict']}")
        lines.append("")
        lines.append(f"SUMMARY: {report['summary']}")
        if report.get("failed_metrics"):
            lines.append("FAILED (declared thresholds): " + ", ".join(report["failed_metrics"]))
    if "reproducibility" in report:
        lines.append(f"REPRODUCIBILITY: identical={report['reproducibility']['identical']} differing={report['reproducibility']['differing_suites']}")
    lines.append("=" * 78)
    return "\n".join(lines)


def print_text_report(report: Dict[str, Any]) -> None:
    """Print human-readable evaluation summary to stdout."""
    p_scoping = report["phases"]["scoping"]
    p_temporal = report["phases"]["temporal"]
    p_traceability = report["phases"]["traceability"]
    p_thematic = report["phases"]["thematic"]

    print("=" * 72)
    print("ANALYTICAL VALIDATION BETA: QUANTITATIVE BENCHMARK REPORT (MILESTONE 3)")
    print("=" * 72)
    print(f"Timestamp:          {report['timestamp']}")
    print(f"Overall Status:     {report['overall_status']}")
    print(f"Benchmark Cases:    {report['benchmark_scenario_count']} curated scenarios")
    print(f"Database Isolation: {report['database_isolation']}")
    print("-" * 72)

    print("\n1. INVESTIGATION RELEVANCE & SCOPING (Phase 2):")
    print(f"   Target Investigation: #{p_scoping['target_investigation_id']}")
    print(f"   Total Benchmark Docs: {p_scoping['total_benchmark_documents']}")
    print(f"   Ground-Truth Scope:   {p_scoping['expected_included_count']} in-scope, {p_scoping['expected_excluded_count']} excluded")
    print(f"   Classifications:      TP={p_scoping['true_positives']} | FP={p_scoping['false_positives']} | TN={p_scoping['true_negatives']} | FN={p_scoping['false_negatives']}")
    print(f"   Precision:            {p_scoping['precision']:.4f} (TP / [TP + FP])")
    print(f"   Recall:               {p_scoping['recall']:.4f} (TP / [TP + FN])")
    print(f"   Accuracy:             {p_scoping['accuracy']:.4f}")
    print(f"   Cross-Case Isolated:  {p_scoping['cross_investigation_isolated']} (leaked: {p_scoping['cross_investigation_leaked_count']})")
    print(f"   Synthetic Isolated:   {p_scoping['synthetic_fixtures_isolated']} (leaked: {p_scoping['synthetic_fixtures_leaked_count']})")
    print(f"   Status:               {p_scoping['status']}")

    print("\n2. TEMPORAL METRICS & BOUNDARIES (Phase 3):")
    print(f"   Tests Executed:       {p_temporal['tests_total']}")
    print(f"   Tests Passed:         {p_temporal['tests_passed']} ({p_temporal['pass_rate'] * 100:.1f}%)")
    for test_name, det in p_temporal["details"].items():
        res = "PASS" if det["passed"] else "FAIL"
        print(f"   - {test_name:<38}: [{res}]")
    print(f"   Status:               {p_temporal['status']}")

    print("\n3. EVIDENCE TRACEABILITY & CITATIONS (Phase 4):")
    print(f"   Tests Executed:       {p_traceability['tests_total']}")
    print(f"   Tests Passed:         {p_traceability['tests_passed']} ({p_traceability['pass_rate'] * 100:.1f}%)")
    for test_name, det in p_traceability["details"].items():
        res = "PASS" if det["passed"] else "FAIL"
        print(f"   - {test_name:<38}: [{res}]")
    print(f"   Status:               {p_traceability['status']}")

    print("\n4. THEMATIC QUALITY & SEMANTIC ISOLATION (Phase 5):")
    print(f"   Tests Executed:       {p_thematic['tests_total']}")
    print(f"   Tests Passed:         {p_thematic['tests_passed']} ({p_thematic['pass_rate'] * 100:.1f}%)")
    for test_name, det in p_thematic["details"].items():
        res = "PASS" if det["passed"] else "FAIL"
        print(f"   - {test_name:<38}: [{res}]")
    print(f"   Status:               {p_thematic['status']}")

    print("\n" + "=" * 72)
    print(f">>> MILESTONE 3 VALIDATION SUMMARY: {report['overall_status']} <<<")
    print("=" * 72 + "\n")
