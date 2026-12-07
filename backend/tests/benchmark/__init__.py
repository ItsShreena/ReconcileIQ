"""ReconcileIQ Phase 6D.2 pure-Python synthetic benchmark and Stage 4 evaluation package.

Evaluates deterministic Stages 1-3 (`matching_engine.py`) and mocked Gemini-assisted Stage 4
(`ai_reconciliation.py`) end-to-end without requiring PostgreSQL, Redis, Celery, or live Gemini.

NOTE: Synthetic benchmark results validate rule correctness, candidate retrieval, safety
invariants, and failure handling on controlled datasets. They do NOT equate to real-world
production accuracy.
"""
from __future__ import annotations

from tests.benchmark.ai_mock import (
    DeterministicMockGeminiClient,
    MockAIScenario,
    MockAIScenarioDirective,
)
from tests.benchmark.datasets import (
    DIFFICULTY_PRESETS,
    GENERATOR_VERSION,
    SIZE_PRESETS,
    BenchmarkConfig,
    DifficultyPresetLiteral,
    SizePresetLiteral,
    SyntheticBenchmarkDataset,
    build_benchmark_config,
    generate_synthetic_dataset,
)
from tests.benchmark.metrics import evaluate_end_to_end_benchmark
from tests.benchmark.runner import (
    BenchmarkRunReport,
    format_human_summary,
    run_end_to_end_benchmark,
    to_deterministic_json,
)

_SCALE_EXPORTS = frozenset(
    {
        "STRESS_COMMON_AMOUNTS",
        "generate_common_amount_stress_dataset",
        "measure_single_evaluation",
        "run_common_amount_stress_benchmark",
        "run_rapidfuzz_comparison",
        "run_scale_benchmark",
        "run_scale_matrix_entry",
    }
)


def __getattr__(name: str):
    if name in _SCALE_EXPORTS:
        from tests.benchmark import scale

        return getattr(scale, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "BenchmarkConfig",
    "BenchmarkRunReport",
    "DIFFICULTY_PRESETS",
    "DeterministicMockGeminiClient",
    "DifficultyPresetLiteral",
    "GENERATOR_VERSION",
    "MockAIScenario",
    "MockAIScenarioDirective",
    "SIZE_PRESETS",
    "STRESS_COMMON_AMOUNTS",
    "SizePresetLiteral",
    "SyntheticBenchmarkDataset",
    "build_benchmark_config",
    "evaluate_end_to_end_benchmark",
    "format_human_summary",
    "generate_common_amount_stress_dataset",
    "generate_synthetic_dataset",
    "measure_single_evaluation",
    "run_common_amount_stress_benchmark",
    "run_end_to_end_benchmark",
    "run_rapidfuzz_comparison",
    "run_scale_benchmark",
    "run_scale_matrix_entry",
    "to_deterministic_json",
]
