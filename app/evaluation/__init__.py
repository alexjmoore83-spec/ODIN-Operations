"""
Evaluation and Benchmarking Module for Analytical Validation Beta (Milestone 3).
"""

from app.evaluation.benchmark_dataset import (
    BenchmarkDocSpec,
    BenchmarkScenario,
    build_benchmark_scenarios,
    populate_benchmark_database,
    get_benchmark_reference_time,
)

__all__ = [
    "BenchmarkDocSpec",
    "BenchmarkScenario",
    "build_benchmark_scenarios",
    "populate_benchmark_database",
    "get_benchmark_reference_time",
]
