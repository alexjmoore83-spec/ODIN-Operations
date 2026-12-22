"""
Analytical Validation Beta v2 tests.

Covers: generator determinism and independence from detectors, split separation, statistics
helpers, declared-threshold logic, suite bookkeeping (denominators), regression tests for the
detector defects found by the validation, and integrity of the committed results JSON.
"""

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import networkx as nx
import pytest

from app.evaluation import ground_truth_generator as gen
from app.evaluation.runner import _canonical
from app.evaluation.stats import confusion_metrics, pairwise_cluster_scores, purity, wilson_interval
from app.evaluation.validation_spec import SPLITS, THRESHOLDS, evaluate_threshold, suite_seed

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REF = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Generator: determinism, split separation, independence
# ---------------------------------------------------------------------------
def test_generator_is_deterministic_per_seed():
    cfg = SPLITS["development"]["coordination"]
    a = gen.generate_coordination_worlds(cfg, 123)
    b = gen.generate_coordination_worlds(cfg, 123)
    c = gen.generate_coordination_worlds(cfg, 124)
    assert _canonical(a) == _canonical(b)
    assert _canonical(a) != _canonical(c)


def test_development_and_heldout_differ_in_seeds_and_parameter_ranges():
    dev, held = SPLITS["development"], SPLITS["heldout"]
    assert dev["master_seed"] != held["master_seed"]
    for suite in ("coordination", "syndication", "temporal", "lifecycle", "themes", "network", "propagation"):
        assert suite_seed("development", suite) != suite_seed("heldout", suite)
        assert dev[suite] != held[suite], f"{suite}: held-out must use different generator parameters"
    # held-out jitter range explicitly extends beyond the development range
    assert held["coordination"]["loose_jitter_s"][1] > dev["coordination"]["loose_jitter_s"][1]


def test_generator_does_not_import_detectors():
    """Labels must come from the generative process, never from detector code or parameters."""
    src = (PROJECT_ROOT / "app" / "evaluation" / "ground_truth_generator.py").read_text()
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    forbidden = ("app.nlp", "app.network", "app.investigations", "app.evidence", "app.ingestion")
    assert not [m for m in imported if m.startswith(forbidden)], imported


def test_coordination_world_labels_are_consistent():
    worlds = gen.generate_coordination_worlds(SPLITS["development"]["coordination"], suite_seed("development", "coordination"))
    for w in worlds:
        authors = {d["author"] for d in w["docs"]}
        assert authors <= set(w["accounts"])
        for g in w["groups"]:
            for m in g["members"]:
                assert w["accounts"][m]["coordinated"] == g["coordinated"]
                assert w["accounts"][m]["group_id"] == g["group_id"]
        # negative-control wire stories are byte-identical across distinct outlets
        for g in w["groups"]:
            if g["kind"] == "wire_syndication":
                texts = {d["text"] for d in w["docs"] if d["author"] in g["members"]}
                assert len(texts) <= g["params"]["stories"]


def test_temporal_cases_place_documents_in_declared_windows():
    from app.evaluation.validation_v2 import _to_utc

    for c in gen.generate_temporal_cases(SPLITS["development"]["temporal"], 99):
        now, w = c["reference_time"], timedelta(hours=c["window_hours"])
        for d in c["docs"]:
            ts = _to_utc(d["published_at"])
            if d["_window"] == "recent":
                assert now - w <= ts <= now
            elif d["_window"] == "prior":
                assert now - 2 * w <= ts < now - w
            elif d["_window"] == "baseline":
                assert now - 3 * w <= ts < now - 2 * w
            elif d["_window"] == "missing":
                assert ts is None


# ---------------------------------------------------------------------------
# Statistics and threshold logic
# ---------------------------------------------------------------------------
def test_wilson_interval_known_values():
    assert wilson_interval(0, 0) is None
    lo, hi = wilson_interval(0, 10)
    assert lo == 0.0 and abs(hi - 0.2775) < 1e-3
    lo, hi = wilson_interval(10, 10)
    assert hi == 1.0 and abs(lo - 0.7225) < 1e-3
    lo, hi = wilson_interval(50, 100)
    assert abs(lo - 0.4038) < 1e-3 and abs(hi - 0.5962) < 1e-3


def test_confusion_metrics_denominators():
    m = confusion_metrics(tp=8, fp=2, tn=85, fn=5)
    assert m["precision"]["denominator"] == 10 and m["precision"]["value"] == 0.8
    assert m["recall"]["denominator"] == 13
    assert m["fpr"]["denominator"] == 87
    assert abs(m["f1"]["value"] - round(2 * 0.8 * (8 / 13) / (0.8 + 8 / 13), 4)) < 1e-9


def test_pairwise_cluster_scores_and_purity():
    pw = pairwise_cluster_scores(["a", "a", "b", "b"], [1, 1, 1, 2])
    assert (pw["tp"], pw["fp"], pw["fn"], pw["tn"]) == (1, 2, 1, 2)
    assert purity(["a", "a", "b", "b"], [1, 1, 1, 2]) == 0.75


def test_threshold_evaluation():
    assert evaluate_threshold("coordination.account.precision", 0.81)["verdict"] == "PASS"
    assert evaluate_threshold("coordination.account.precision", 0.79)["verdict"] == "FAIL"
    assert evaluate_threshold("coordination.account.fpr", 0.06)["verdict"] == "FAIL"
    assert evaluate_threshold("propagation.inferred_true_origin.accuracy", 0.1)["verdict"] == "REPORT_ONLY"
    assert evaluate_threshold("network.eigenvector.max_abs_error_vs_numpy_reference", None)["verdict"] == "NOT_COMPUTABLE"
    assert evaluate_threshold("not.declared", 1)["verdict"] == "UNDECLARED"


# ---------------------------------------------------------------------------
# Suite bookkeeping
# ---------------------------------------------------------------------------
def _tiny(split: str, suite: str, **over):
    cfg = dict(SPLITS[split][suite])
    cfg.update(over)
    return cfg


def test_coordination_suite_denominators_are_consistent():
    from app.evaluation.validation_v2 import run_coordination_suite

    res = run_coordination_suite(_tiny("development", "coordination", n_worlds=3), 5)
    cm = res["account_confusion"]
    assert cm["tp"] + cm["fp"] + cm["tn"] + cm["fn"] == res["units"]["accounts"]
    h = res["headline"]
    assert h["coordination.account.precision"]["denominator"] == cm["tp"] + cm["fp"]
    assert h["coordination.account.recall"]["denominator"] == cm["tp"] + cm["fn"]
    assert h["coordination.account.fpr"]["denominator"] == cm["fp"] + cm["tn"]


def test_suite_runs_are_reproducible():
    from app.evaluation.validation_v2 import run_syndication_suite, run_theme_suite

    a = run_theme_suite(_tiny("development", "themes", n_worlds=2), 11)
    b = run_theme_suite(_tiny("development", "themes", n_worlds=2), 11)
    assert _canonical(a) == _canonical(b)
    s1 = run_syndication_suite(_tiny("development", "syndication", n_worlds=1), 3)
    s2 = run_syndication_suite(_tiny("development", "syndication", n_worlds=1), 3)
    assert _canonical(s1) == _canonical(s2)


def test_citation_suite_uses_real_validator_on_mixed_token_types():
    from app.evaluation.validation_v2 import run_citation_suite

    res = run_citation_suite(_tiny("development", "citations", n_worlds=1), 8)
    cm = res["confusion_matrix"]
    assert cm["tp_rejected_invalid"] + cm["fn_accepted_or_missed_invalid"] > 0
    assert cm["tn_accepted_valid"] + cm["fp_rejected_valid"] > 0
    assert set(res["per_type_correct"]) <= set(gen.CITATION_TYPES)


# ---------------------------------------------------------------------------
# Regression tests for defects found by the validation
# ---------------------------------------------------------------------------
def _docs(texts):
    return [{"id": i + 1, "text": t, "platform": "p", "author": "a", "published_at": REF - timedelta(hours=i)} for i, t in enumerate(texts)]


A_TEXTS = ["maritime port cargo backlog delay", "harbor container cargo delay port", "port congestion container backlog",
           "orbital satellite telemetry loss", "satellite orbit telemetry anomaly", "telemetry satellite orbital drift"]
B_TEXTS = ["vaccine trial efficacy results", "clinical vaccine efficacy data trial", "trial results vaccine clinical",
           "football league championship final", "league football final match", "championship match football league"]


def test_themes_do_not_depend_on_previously_embedded_corpora():
    """Regression: a process-wide embedder fitted once made clusters depend on call order."""
    from app.nlp.embeddings import get_embedder
    from app.nlp.themes import detect_emerging_themes

    get_embedder().fit(A_TEXTS)  # simulate an earlier, unrelated corpus (e.g. the RAG index)
    first = detect_emerging_themes(_docs(B_TEXTS), n_themes=2, reference_time=REF)
    detect_emerging_themes(_docs(A_TEXTS), n_themes=2, reference_time=REF)
    second = detect_emerging_themes(_docs(B_TEXTS), n_themes=2, reference_time=REF)
    groups = lambda th: sorted(sorted(t["document_ids"]) for t in th)
    assert groups(first) == groups(second) == [[1, 2, 3], [4, 5, 6]]


def test_theme_document_ids_cover_every_document_once():
    from app.nlp.themes import detect_emerging_themes

    themes = detect_emerging_themes(_docs(A_TEXTS + B_TEXTS), n_themes=3, reference_time=REF)
    ids = [i for t in themes for i in t["document_ids"]]
    assert sorted(ids) == list(range(1, 13))
    assert all(len(t["document_ids"]) == t["total_volume"] for t in themes)


def test_betweenness_treats_edge_weight_as_tie_strength():
    """Regression: interaction counts were passed to NetworkX as distances."""
    from app.network.centrality import calculate_centralities

    G = nx.Graph()
    G.add_edge("a", "b", weight=5)  # strong direct tie
    G.add_edge("a", "c", weight=1)
    G.add_edge("c", "b", weight=1)
    G.add_edge("b", "d", weight=1)
    btw = calculate_centralities(G)["betweenness"]
    H = G.copy()
    for _, _, d in H.edges(data=True):
        d["dist"] = 1.0 / d["weight"]
    ref = nx.betweenness_centrality(H, weight="dist")
    assert btw["c"] == round(ref["c"], 4) == 0.0  # weak detour is not a bridge
    assert btw["b"] == round(ref["b"], 4) > 0


def test_coordination_survives_malformed_records():
    from app.network.coordination import detect_coordination_patterns

    text = "Synchronized identical message about the grid outage at the northern substation #gridalert"
    docs = [
        {"id": 1, "author": "acc_a", "text": text, "published_at": REF},
        {"id": 2, "author": "acc_b", "text": text, "published_at": (REF + timedelta(seconds=20)).isoformat()},
        {"id": 3, "author": "acc_c", "text": text, "published_at": "31/02/2026 25:61"},
        {"id": 4, "author": None, "text": None, "published_at": None},
        {"id": 5, "text": 12345, "published_at": REF},
    ]
    res = detect_coordination_patterns(docs)
    assert res["records_without_valid_timestamp"] == 2
    assert {"acc_a", "acc_b"} <= set(res["participating_accounts"])
    assert res["raw_counts"]["near_identical_events"] >= 1


def test_lifecycle_survives_malformed_timestamps():
    from app.nlp.narratives import calculate_narrative_lifecycle

    lc = calculate_narrative_lifecycle([{"published_at": REF}, {"published_at": "garbage"}, {"published_at": REF + timedelta(days=1)}])
    assert lc["total_volume"] == 2 and lc["records_without_valid_timestamp"] == 1
    allbad = calculate_narrative_lifecycle([{"published_at": "garbage"}])
    assert allbad["total_volume"] == 0 and allbad["records_without_valid_timestamp"] == 1


def test_syndication_survives_non_string_text():
    from app.nlp.syndication import analyze_cross_source_syndication

    res = analyze_cross_source_syndication([{"text": None, "source_name": "a"}, {"text": 42, "source_name": "b"},
                                            {"text": "wire copy", "source_name": "c"}])
    assert res["total_records"] == 3


def test_robustness_suite_reports_failures_explicitly():
    from app.evaluation.validation_v2 import run_robustness_suite

    res = run_robustness_suite(1)
    h = res["headline"]
    assert h["robustness.graceful_rate"]["denominator"] == res["units"]["checks"]
    assert len(res["failures"]) == h["robustness.graceful_rate"]["denominator"] - h["robustness.graceful_rate"]["numerator"]
    assert h["robustness.timestamp_cases.graceful_rate"]["value"] == 1.0


# ---------------------------------------------------------------------------
# Integrity of the committed results file
# ---------------------------------------------------------------------------
def test_committed_results_json_verdicts_follow_declared_thresholds():
    files = sorted((PROJECT_ROOT / "docs" / "analytical_validation").glob("results_*.json"))
    if not files:
        pytest.skip("no results JSON generated yet (run scripts/run_analytical_evaluation.py)")
    report = json.loads(files[-1].read_text())
    assert "NOT estimates of real-world operational performance" in report["disclaimer"]
    assert report["thresholds"] == json.loads(json.dumps(THRESHOLDS)), "results were produced under different thresholds"
    for v in report["heldout_verdicts"]:
        if v["verdict"] in ("PASS", "FAIL", "REPORT_ONLY", "NOT_COMPUTABLE"):
            assert evaluate_threshold(v["metric"], v["value"])["verdict"] == v["verdict"], v["metric"]
    assert report["reproducibility"]["identical"] is True
    assert set(report["failed_metrics"]) == {v["metric"] for v in report["heldout_verdicts"] if v["verdict"] == "FAIL"}
