"""
Analytical Validation Beta v2 - Declared Specification (written BEFORE any held-out run).

This module is the single source of truth for:

1. Dataset splits: seeds and generator parameter ranges for the DEVELOPMENT split (the only
   split on which outputs may be inspected while developing the harness) and the HELD-OUT
   split (different seeds AND different parameter ranges; evaluated once, never used to tune).
2. Declared pass/fail thresholds for every reported metric.

Rules (enforced by process, documented in docs/ANALYTICAL_VALIDATION_REPORT.md):
- Thresholds are fixed here before the first held-out run and must not be edited in response
  to held-out results. ``SPEC_VERSION``/``THRESHOLDS_DECLARED_AT`` record the declaration.
- No detector parameter (time windows, similarity thresholds, cluster counts) is tuned on
  either split. The generator does NOT import or read any detector parameter; its ranges
  deliberately straddle the detectors' defaults (e.g. coordination jitter beyond 300 s,
  near-duplicate Jaccard below 0.8) so that the evaluation probes failure regions.
- Thresholds describe what an analyst would need for the metric to be operationally
  trustworthy on this synthetic task. Failing a threshold is a reportable result, not a bug
  in the harness.

Thresholds are "min" (value must be >= threshold) or "max" (value must be <= threshold).
``report_only`` metrics are measured and reported without a pass/fail verdict because the
platform does not claim the property (e.g. true-origin inference from first observation).
"""

from __future__ import annotations

from typing import Any, Dict

SPEC_VERSION = "analytical-validation-beta-v2.0"
THRESHOLDS_DECLARED_AT = "2026-10-10 (before first held-out execution)"

# ---------------------------------------------------------------------------
# Dataset splits
# ---------------------------------------------------------------------------
# Each split has an independent master seed. Per-suite seeds are derived deterministically
# as master_seed * 1000 + SUITE_OFFSETS[suite] so suites do not share random streams.
SUITE_OFFSETS: Dict[str, int] = {
    "coordination": 1,
    "syndication": 2,
    "scoping": 3,
    "citations": 4,
    "temporal": 5,
    "lifecycle": 6,
    "themes": 7,
    "network": 8,
    "propagation": 9,
    "robustness": 10,
}

SPLITS: Dict[str, Dict[str, Any]] = {
    "development": {
        "master_seed": 20261010,
        "purpose": "Harness development and output inspection only. Never used for pass/fail.",
        "coordination": {
            "n_worlds": 12,
            "p_world_has_positive": 0.75,
            "background_accounts": (30, 50),
            "background_posts_per_account": (1, 3),
            "world_span_hours": (24, 36),
            # positive groups
            "group_size": (4, 9),
            "posts_per_member": (1, 3),
            "tight_jitter_s": (5, 120),          # coordinated, tight timing
            "loose_jitter_s": (400, 1500),       # coordinated, jitter beyond 300 s
            "light_edit_rate": (0.03, 0.10),     # per-token substitution prob
            "heavy_edit_rate": (0.25, 0.40),
            "p_share_campaign_url": 0.7,
            # negative controls
            "wire_outlets": (3, 6),
            "wire_stagger_min": (2, 240),         # minutes after the wire release
            "burst_accounts": (8, 15),
            "burst_window_s": (300, 1200),
            "quote_accounts": (4, 8),
            "quote_commentary_words": (6, 12),
        },
        "syndication": {
            "n_worlds": 4, "stories": (15, 25), "wire_copies": (2, 5),
            "format_variant_prob": 0.4, "near_dup_prob": 0.4, "near_dup_edit_rate": (0.03, 0.12),
            "replay_prob": 0.2, "independent_same_topic": (5, 10),
        },
        "scoping": {"n_worlds": 3, "docs_per_investigation": (15, 30), "collision_docs": (4, 8),
                     "shared_docs": (2, 4), "synthetic_docs": (2, 5)},
        "citations": {"n_worlds": 3, "evidence_per_investigation": (8, 15), "syntheses": (15, 25)},
        "temporal": {"n_cases": 30, "window_hours": (24, 96), "max_count": 12,
                      "p_missing_ts": 0.1, "p_boundary_docs": 0.3},
        "lifecycle": {"n_cases": 20, "days": (12, 25), "peak_volume": (12, 40)},
        "themes": {"n_worlds": 6, "families": ["chip", "port", "virus"], "families_per_world": 2,
                    "docs_per_narrative": (8, 20), "domain_word_fraction": (0.45, 0.70)},
        "network": {"n_graphs": 6, "components": (3, 5), "component_size": (4, 10),
                     "intra_edge_prob": (0.35, 0.6), "isolates": (0, 3), "max_mentions": 3},
        "propagation": {"n_cascades": 30, "platforms": (2, 5), "lag_hours": (0.5, 24.0),
                         "p_origin_missed": 0.2, "posts_per_platform": (1, 6)},
    },
    "heldout": {
        "master_seed": 7340021,
        "purpose": "Single-pass evaluation with declared thresholds. Not inspected for tuning.",
        "coordination": {
            "n_worlds": 40,
            "p_world_has_positive": 0.7,
            "background_accounts": (40, 80),
            "background_posts_per_account": (1, 4),
            "world_span_hours": (30, 48),
            "group_size": (3, 12),
            "posts_per_member": (1, 4),
            "tight_jitter_s": (1, 200),
            "loose_jitter_s": (350, 3600),
            "light_edit_rate": (0.05, 0.15),
            "heavy_edit_rate": (0.20, 0.45),
            "p_share_campaign_url": 0.5,
            "wire_outlets": (3, 8),
            "wire_stagger_min": (1, 480),
            "burst_accounts": (10, 25),
            "burst_window_s": (180, 900),
            "quote_accounts": (5, 12),
            "quote_commentary_words": (4, 10),
        },
        "syndication": {
            "n_worlds": 15, "stories": (20, 35), "wire_copies": (2, 7),
            "format_variant_prob": 0.5, "near_dup_prob": 0.5, "near_dup_edit_rate": (0.05, 0.18),
            "replay_prob": 0.25, "independent_same_topic": (6, 14),
        },
        "scoping": {"n_worlds": 10, "docs_per_investigation": (20, 45), "collision_docs": (5, 12),
                     "shared_docs": (2, 6), "synthetic_docs": (3, 8)},
        "citations": {"n_worlds": 10, "evidence_per_investigation": (10, 25), "syntheses": (25, 40)},
        "temporal": {"n_cases": 120, "window_hours": (12, 168), "max_count": 20,
                      "p_missing_ts": 0.15, "p_boundary_docs": 0.4},
        "lifecycle": {"n_cases": 80, "days": (10, 40), "peak_volume": (10, 80)},
        "themes": {"n_worlds": 20, "families": ["bank", "strike", "crane", "chip"], "families_per_world": 2,
                    "docs_per_narrative": (6, 30), "domain_word_fraction": (0.30, 0.65)},
        "network": {"n_graphs": 25, "components": (2, 7), "component_size": (3, 15),
                     "intra_edge_prob": (0.25, 0.7), "isolates": (0, 5), "max_mentions": 4},
        "propagation": {"n_cascades": 150, "platforms": (2, 6), "lag_hours": (0.1, 48.0),
                         "p_origin_missed": 0.25, "posts_per_platform": (1, 8)},
    },
}

# Group-level detection rule (declared): a planted group (positive or negative control)
# counts as "flagged" when at least this fraction of its member accounts appear in the
# detector's participating_accounts.
GROUP_FLAG_MIN_MEMBER_FRACTION = 0.5

# World-level alarm rule (declared): the detector's overall_status is treated as an alarm when
# it is one of these strings.
ALARM_STATUSES = ("Coordination indicators detected", "Potential coordination pattern")

# ---------------------------------------------------------------------------
# Declared thresholds (held-out split)
# ---------------------------------------------------------------------------
THRESHOLDS: Dict[str, Dict[str, Any]] = {
    # --- Coordination ------------------------------------------------------
    "coordination.account.precision": {"min": 0.80},
    "coordination.account.recall": {"min": 0.80},
    "coordination.account.f1": {"min": 0.80},
    "coordination.account.fpr": {"max": 0.05},
    "coordination.group.positive_recall": {"min": 0.80},
    "coordination.group.recall.loose_jitter": {"min": 0.70},
    "coordination.group.recall.light_edit": {"min": 0.70},
    "coordination.group.recall.heavy_edit": {"report_only": True},
    "coordination.group.negative_control_fpr": {"max": 0.10},
    "coordination.group.fpr.wire_syndication": {"max": 0.10},
    "coordination.group.fpr.organic_burst": {"max": 0.10},
    "coordination.group.fpr.organic_quote": {"max": 0.10},
    "coordination.world.alarm_fpr": {"max": 0.20},
    "coordination.world.alarm_recall": {"min": 0.90},
    # --- Duplicate / syndication -------------------------------------------
    "syndication.ingest_hash.pairwise_precision": {"min": 0.999},
    "syndication.ingest_hash.exact_copy_recall": {"min": 0.999},
    "syndication.ingest_hash.format_variant_recall": {"report_only": True},
    "syndication.cluster.pairwise_precision": {"min": 0.90},
    "syndication.cluster.pairwise_recall": {"min": 0.85},
    "syndication.cluster.pairwise_f1": {"min": 0.85},
    "syndication.category.accuracy": {"min": 0.85},
    "syndication.corroboration.mean_abs_relative_error": {"max": 0.10},
    # --- Investigation scoping ---------------------------------------------
    "scoping.provenance.precision": {"min": 0.999},
    "scoping.provenance.recall": {"min": 0.999},
    "scoping.cross_investigation_leaks": {"max": 0},
    "scoping.synthetic_leaks": {"max": 0},
    "scoping.relevance.precision": {"min": 0.90},
    # --- Citations / grounding ---------------------------------------------
    "citations.invalid_rejection_recall": {"min": 0.999},
    "citations.valid_acceptance_rate": {"min": 0.99},
    "citations.sanitization_correct_rate": {"min": 0.999},
    # --- Temporal ------------------------------------------------------------
    "temporal.window_counts.exact_match_rate": {"min": 0.999},
    "temporal.velocity.exact_match_rate": {"min": 0.999},
    "temporal.acceleration.exact_match_rate": {"min": 0.999},
    "temporal.status.exact_match_rate": {"min": 0.999},
    "temporal.publication_not_ingestion.rate": {"min": 0.999},
    "lifecycle.peak_day.accuracy": {"min": 0.999},
    "lifecycle.peak_volume.accuracy": {"min": 0.999},
    "lifecycle.formula_fields.accuracy": {"min": 0.999},
    "lifecycle.phase_vs_generative.accuracy": {"min": 0.80},
    # --- Themes / narratives -------------------------------------------------
    "themes.oracle_k.nmi": {"min": 0.60},
    "themes.oracle_k.purity": {"min": 0.75},
    "themes.oracle_k.collision_merge_rate": {"max": 0.20},
    "themes.default_k.nmi": {"report_only": True},
    # --- Network ---------------------------------------------------------------
    "network.degree.max_abs_error": {"max": 1e-3},
    "network.closeness.max_abs_error": {"max": 1e-3},
    "network.pagerank.max_abs_error": {"max": 1e-3},
    "network.betweenness.max_abs_error_vs_strength_semantics": {"max": 1e-3},
    "network.eigenvector.max_abs_error_vs_numpy_reference": {"max": 1e-3},
    "network.communities.component_purity": {"min": 0.999},
    "network.communities.nmi_vs_planted": {"min": 0.80},
    # --- Propagation -------------------------------------------------------------
    "propagation.observed_first_platform.accuracy": {"min": 0.999},
    "propagation.observed_sequence.accuracy": {"min": 0.999},
    "propagation.observed_lag.max_abs_error_hours": {"max": 0.051},
    "propagation.inferred_true_origin.accuracy": {"report_only": True},
    "propagation.epistemic_caveat_present.rate": {"min": 0.999},
    # --- Robustness & reproducibility ----------------------------------------------
    "robustness.graceful_rate": {"min": 0.95},
    "robustness.timestamp_cases.graceful_rate": {"min": 0.999},
    "reproducibility.identical_metrics": {"min": 1},
}


def evaluate_threshold(metric: str, value: Any) -> Dict[str, Any]:
    """Return a verdict dict for a metric value against its declared threshold."""
    spec = THRESHOLDS.get(metric)
    if spec is None:
        return {"metric": metric, "value": value, "verdict": "UNDECLARED"}
    if spec.get("report_only"):
        return {"metric": metric, "value": value, "threshold": "report_only", "verdict": "REPORT_ONLY"}
    if value is None:
        return {"metric": metric, "value": None, "threshold": spec, "verdict": "NOT_COMPUTABLE"}
    if "min" in spec:
        ok = float(value) >= float(spec["min"])
        return {"metric": metric, "value": value, "threshold": f">= {spec['min']}", "verdict": "PASS" if ok else "FAIL"}
    ok = float(value) <= float(spec["max"])
    return {"metric": metric, "value": value, "threshold": f"<= {spec['max']}", "verdict": "PASS" if ok else "FAIL"}


def suite_seed(split: str, suite: str) -> int:
    """Deterministic per-suite seed derived from the split master seed."""
    return int(SPLITS[split]["master_seed"]) * 1000 + SUITE_OFFSETS[suite]
