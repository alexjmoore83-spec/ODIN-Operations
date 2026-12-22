"""
Cross-Platform Propagation Verification (Analytical Validation Beta v2).

Distinguishes two different claims:
- OBSERVED ordering: the platform order of the earliest *collected* record per platform.
  This is what analyze_cross_platform_propagation computes and can be verified exactly.
- INFERRED propagation: whether the first observed platform is the TRUE origin. Collection
  gaps make this unknowable from the data; it is reported, not asserted.

The previous version compared against origins planted in the live seeded database through
seeded NarrativeDocument links. This version uses the independent generator with
collection gaps and runs on in-memory data only.

Usage:
    python3 scripts/verify_propagation_all.py [--split heldout|development]
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

_tmp = Path(tempfile.mkdtemp(prefix="odin_prop_"))
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp / 'unused.db'}"
os.environ["AI_PROVIDER"] = "mock"

from app.evaluation.validation_spec import SPLITS, suite_seed  # noqa: E402
from app.evaluation.validation_v2 import run_propagation_suite  # noqa: E402


def verify_propagation_all_narratives(split: str = "heldout") -> dict:
    import logging

    logging.disable(logging.INFO)
    print("=" * 70)
    print(f"CROSS-PLATFORM PROPAGATION VERIFICATION (split={split}, synthetic cascades)")
    print("=" * 70)
    res = run_propagation_suite(SPLITS[split]["propagation"], suite_seed(split, "propagation"))
    for k, m in res["headline"].items():
        print(f"  {k:<50} value={m.get('value')} n={m.get('denominator')} ci95={m.get('ci95')}")
    print(f"  inferred origin | origin collected: {res['inferred_true_origin_when_origin_collected']}")
    print(f"  inferred origin | origin missed:    {res['inferred_true_origin_when_origin_missed']}")
    for ex in res["examples"]["ordering_mismatches"]:
        print(f"  ordering mismatch: {ex}")
    print("Temporal precedence of observation does not establish propagation or causation.")
    print("=" * 70)
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="heldout", choices=["heldout", "development"])
    verify_propagation_all_narratives(ap.parse_args().split)
