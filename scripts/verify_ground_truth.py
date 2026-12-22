"""
Label-blind ground-truth verification (Analytical Validation Beta v2).

The previous version of this script centred its coordination window on
``Document.author.like("coord_actor%")`` and computed lifecycles over seeded
NarrativeDocument links, i.e. it used the very labels it claimed not to use, against the
live working database.

This version:
- never opens a persistent database (in-memory SQLite only, via the v2 suites);
- runs every detector over the WHOLE generated corpus with default parameters (no window
  selection or subsetting informed by labels);
- uses ground-truth labels ONLY after detection, for scoring.

Usage:
    python3 scripts/verify_ground_truth.py [--split heldout|development]
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

_tmp = Path(tempfile.mkdtemp(prefix="odin_gt_"))
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp / 'unused.db'}"
os.environ["AI_PROVIDER"] = "mock"

from app.evaluation.validation_spec import SPLITS, suite_seed  # noqa: E402
from app.evaluation.validation_v2 import (  # noqa: E402
    run_coordination_suite,
    run_lifecycle_suite,
    run_propagation_suite,
)


def _fmt(m):
    ci = m.get("ci95")
    return f"{m.get('value')} (n={m.get('denominator')}, 95% CI={ci})"


def run_ground_truth_test(split: str = "heldout") -> None:
    import logging

    logging.disable(logging.INFO)
    print("=" * 70)
    print(f"LABEL-BLIND GROUND-TRUTH VERIFICATION (split={split}, synthetic data)")
    print("=" * 70)

    coord = run_coordination_suite(SPLITS[split]["coordination"], suite_seed(split, "coordination"))
    h = coord["headline"]
    print("\n--- Coordination (detector run on full corpora; labels used only for scoring) ---")
    for k in ("coordination.account.precision", "coordination.account.recall", "coordination.account.fpr",
              "coordination.group.positive_recall", "coordination.group.fpr.wire_syndication",
              "coordination.group.fpr.organic_burst", "coordination.world.alarm_fpr"):
        print(f"  {k:<45} {_fmt(h[k])}")

    lc = run_lifecycle_suite(SPLITS[split]["lifecycle"], suite_seed(split, "lifecycle"))
    print("\n--- Lifecycle (peak day / phase vs generative trajectory) ---")
    for k, m in lc["headline"].items():
        print(f"  {k:<45} {_fmt(m)}")
    print(f"  phase confusion: {lc['phase_confusion']}")

    prop = run_propagation_suite(SPLITS[split]["propagation"], suite_seed(split, "propagation"))
    print("\n--- Propagation (observed ordering vs inferred true origin) ---")
    for k, m in prop["headline"].items():
        print(f"  {k:<45} {_fmt(m)}")
    print(f"  inferred origin accuracy when origin collected: {_fmt(prop['inferred_true_origin_when_origin_collected'])}")
    print(f"  inferred origin accuracy when origin missed:    {_fmt(prop['inferred_true_origin_when_origin_missed'])}")
    print("\nSynthetic results are NOT real-world operational performance.")
    print("=" * 70)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="heldout", choices=["heldout", "development"])
    run_ground_truth_test(ap.parse_args().split)
