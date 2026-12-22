#!/usr/bin/env python3
"""
Analytical Validation Beta v2 - offline CLI.

Runs the seeded synthetic ground-truth evaluation (development + held-out splits), the
reproducibility re-run, and the legacy Milestone 3 curated-scenario checks, entirely in
in-memory SQLite databases. Writes docs/analytical_validation/results_<UTC date>.json and
prints a summary table.

Usage:
    python3 scripts/run_analytical_evaluation.py                 # full run, writes JSON
    python3 scripts/run_analytical_evaluation.py --strict        # exit 1 if any declared threshold fails
    python3 scripts/run_analytical_evaluation.py --splits development --no-write --no-repro
    python3 scripts/run_analytical_evaluation.py --json          # print full JSON to stdout

Exit code: 0 unless --strict is given and a declared held-out threshold FAILS. This is a
validation report, not a CI gate.
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# --- Offline / isolation hardening (must run before any `app` import) -------------------
# Point any incidental settings-driven database at a throwaway file (the evaluation itself
# only uses sqlite:///:memory:), force the mock AI provider and blank provider credentials.
_tmp = Path(tempfile.mkdtemp(prefix="odin_eval_"))
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp / 'unused.db'}"
os.environ["DATABASE_PATH"] = str(_tmp / "unused.db")
os.environ["DATA_DIR"] = str(_tmp)
os.environ["AI_PROVIDER"] = "mock"
os.environ["ODIN_ALLOW_EXTERNAL_CREDENTIAL_DISCOVERY"] = "false"
for _k in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_CLOUD_API_KEY", "OPENAI_COMPAT_API_KEY", "NVIDIA_API_KEY", "NV_API_KEY"):
    os.environ[_k] = ""

from app.evaluation.runner import (  # noqa: E402
    _json_default,
    format_v2_summary,
    run_analytical_validation_v2,
    write_v2_report,
)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--splits", nargs="+", default=["development", "heldout"], choices=["development", "heldout"])
    ap.add_argument("--output-dir", default=str(PROJECT_ROOT / "docs" / "analytical_validation"))
    ap.add_argument("--no-write", action="store_true", help="do not write the results JSON")
    ap.add_argument("--no-repro", action="store_true", help="skip the reproducibility re-run")
    ap.add_argument("--no-legacy", action="store_true", help="skip legacy M3 curated-scenario checks")
    ap.add_argument("--json", action="store_true", help="print full JSON report to stdout")
    ap.add_argument("--strict", action="store_true", help="exit 1 if any declared held-out threshold fails")
    args = ap.parse_args()

    report = run_analytical_validation_v2(
        splits=tuple(args.splits),
        check_reproducibility=not args.no_repro,
        include_legacy_m3=not args.no_legacy,
    )
    if args.json:
        import json

        print(json.dumps(report, indent=2, default=_json_default))
    else:
        print(format_v2_summary(report))
    if not args.no_write:
        path = write_v2_report(report, args.output_dir)
        print(f"Results written to: {path}")
    if args.strict and report.get("failed_metrics"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
