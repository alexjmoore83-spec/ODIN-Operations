#!/usr/bin/env python3
"""
CLI Runner for AI Analyst Evaluation Benchmark v0.1.
Usage:
    python scripts/run_benchmark.py [--provider mock] [--case BENCH-01-THEME] [--output-json report.json]
"""

import sys
import argparse
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.database.session import SessionLocal
from app.ai.gateway import get_ai_gateway
from app.ai.mock import MockProvider
from benchmarks.harness import BenchmarkHarness
from benchmarks.specification import get_benchmark_case, get_all_benchmark_cases


def main():
    parser = argparse.ArgumentParser(description="Run AI Analyst Evaluation Benchmark v0.1")
    parser.add_argument(
        "--provider",
        type=str,
        default="mock",
        help="Provider to evaluate: 'mock', 'gemini', 'openrouter', 'ollama_cloud', 'openai_compatible'",
    )
    parser.add_argument(
        "--case",
        type=str,
        default=None,
        help="Specific benchmark case ID to run (e.g. BENCH-01-THEME). If omitted, runs all 12 cases.",
    )
    parser.add_argument(
        "--output-json",
        type=str,
        default=None,
        help="Path to export the full benchmark report in JSON format.",
    )
    parser.add_argument(
        "--output-md",
        type=str,
        default=None,
        help="Path to export the benchmark summary in Markdown format.",
    )
    parser.add_argument(
        "--stop-on-failure",
        action="store_true",
        help="Stop execution on the first failing case.",
    )

    args = parser.parse_args()

    print("=" * 80)
    print("AI ANALYST EVALUATION BENCHMARK v0.1")
    print(f"Target Provider: {args.provider}")
    print("=" * 80)

    session = SessionLocal()
    gateway = get_ai_gateway()

    if args.provider.lower() == "mock":
        provider = MockProvider()
    else:
        provider = gateway.get_provider(args.provider.lower())
        if not provider:
            print(f"ERROR: Provider '{args.provider}' is not registered in the AI gateway.")
            session.close()
            sys.exit(1)

    harness = BenchmarkHarness(
        session=session,
        provider=provider,
        gateway=gateway,
    )

    try:
        if args.case:
            case = get_benchmark_case(args.case)
            if not case:
                print(f"ERROR: Unknown benchmark case '{args.case}'")
                sys.exit(1)
            print(f"\nRunning Single Case: {case.case_id} ({case.scenario_name})...")
            case_result = harness.run_case(case)
            print("\n" + "=" * 80)
            print(f"RESULT FOR {case.case_id}: {'PASS' if case_result.passed else 'FAIL'} (Score: {case_result.score*100:.0f}%)")
            print("=" * 80)
            print(f"Criteria Passed: {case_result.passed_criteria}/{case_result.total_criteria}")
            for c in case_result.criteria_results:
                badge = "PASS" if c.passed else "FAIL"
                print(f"  [{badge}] {c.name}: {c.details}")
            if case_result.negative_criteria_violations:
                print(f"Negative Violations: {case_result.negative_criteria_violations}")
        else:
            print("\nExecuting all 12 analytical benchmark scenarios...")
            report = harness.run_benchmark(stop_on_failure=args.stop_on_failure)

            print("\n" + harness.format_report_markdown(report))

            if args.output_json:
                harness.export_report_json(report, args.output_json)
                print(f"\nReport exported to JSON: {args.output_json}")

            if args.output_md:
                Path(args.output_md).write_text(harness.format_report_markdown(report))
                print(f"Report exported to Markdown: {args.output_md}")

            print("\n" + "=" * 80)
            print(f"FINAL BENCHMARK VERDICT: {report.passed_cases}/{report.total_cases} PASSED ({report.overall_pass_rate}%)")
            print("=" * 80)

    finally:
        session.close()


if __name__ == "__main__":
    main()
