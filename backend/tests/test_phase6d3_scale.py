"""Phase 6D.3 pure-Python unit & structural verification tests for scale harness,
telemetry invariance, common-amount quadratic growth detection, memory tracing,
RapidFuzz availability disclosure, and global database/worker lock ordering.

Zero external dependencies (no PostgreSQL, Redis, Celery, or live Gemini required).
Zero flaky wall-clock duration assertions.
"""
from __future__ import annotations

import ast
import pathlib
import sys
import unittest

BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.matching_engine import (  # noqa: E402
    RAPIDFUZZ_AVAILABLE,
    run_deterministic_matching,
)
from tests.benchmark.datasets import (  # noqa: E402
    DIFFICULTY_PRESETS,
    build_benchmark_config,
    generate_synthetic_dataset,
)
from tests.benchmark.scale import (  # noqa: E402
    generate_common_amount_stress_dataset,
    run_common_amount_stress_benchmark,
    run_rapidfuzz_comparison,
    run_scale_matrix_entry,
)


class TelemetryInvarianceTests(unittest.TestCase):
    def test_evaluation_telemetry_is_opt_in_and_produces_identical_decisions(self) -> None:
        for idx, preset in enumerate(DIFFICULTY_PRESETS):
            cfg = build_benchmark_config(seed=100 + idx, preset=preset, size="small")
            ds = generate_synthetic_dataset(cfg)

            res_default = run_deterministic_matching(
                ds.banks,
                ds.ledgers,
                rejected_pairs=ds.rejected_pairs,
                include_evaluation_observability=True,
            )
            res_obs = run_deterministic_matching(
                ds.banks,
                ds.ledgers,
                rejected_pairs=ds.rejected_pairs,
                include_evaluation_observability=True,
                include_performance_telemetry=True,
            )

            self.assertIsNone(res_default.performance_telemetry)
            self.assertIsNotNone(res_obs.performance_telemetry)

            self.assertEqual(res_default.decisions, res_obs.decisions)
            self.assertEqual(res_default.auto_matched_count, res_obs.auto_matched_count)
            self.assertEqual(res_default.review_count, res_obs.review_count)
            self.assertEqual(res_default.unmatched_count, res_obs.unmatched_count)
            self.assertEqual(
                res_default.evaluation_observability,
                res_obs.evaluation_observability,
            )

            tel = res_obs.performance_telemetry
            assert tel is not None
            self.assertEqual(tel.bucket_lookups, len(ds.banks))
            self.assertGreaterEqual(tel.pair_evaluations, 0)
            self.assertGreaterEqual(
                tel.fuzzy_similarity_calls,
                tel.fuzzy_non_trivial_kernel_calls,
            )
            self.assertEqual(
                tel.fuzzy_backend,
                "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
            )
            self.assertGreater(tel.total_engine_ms, 0.0)


class ScaleAndStressHarnessTests(unittest.TestCase):
    def test_scale_point_tracks_stage_timings_memory_and_candidate_pools(self) -> None:
        cfg = build_benchmark_config(seed=42, preset="realistic_noisy", size="small")
        report = run_scale_matrix_entry(
            cfg,
            warmup_runs=1,
            measured_runs=2,
            include_memory_profile=True,
        )

        self.assertEqual(report["config"]["size"], 100)
        self.assertEqual(report["preset"], "realistic_noisy")
        self.assertEqual(report["warmup_runs"], 1)
        self.assertEqual(report["measured_runs"], 2)
        for violation_count in report["safety"].values():
            self.assertEqual(violation_count, 0)

        timings = report["timings_ms"]
        self.assertIn("dataset_generation_ms", timings)
        self.assertIn("deterministic_matching_total_ms", timings)

        for summary in timings.values():
            self.assertLessEqual(summary["min"], summary["median"])
            self.assertLessEqual(summary["median"], summary["max"])

        self.assertTrue(report["peak_memory"]["memory_profile_executed"])
        self.assertGreater(report["peak_memory"]["evaluation_peak_bytes"], 0)
        self.assertIn("stage4_max_bounded_pool_size", report["candidate_pool_stats"])

    def test_common_amount_stress_confirms_exact_quadratic_bucket_growth(self) -> None:
        ds_small = generate_common_amount_stress_dataset(per_bucket_size=5)
        ds_double = generate_common_amount_stress_dataset(per_bucket_size=10)

        self.assertEqual(len(ds_small.banks), 30)
        self.assertEqual(len(ds_double.banks), 60)

        stress = run_common_amount_stress_benchmark(
            per_bucket_sizes=(5, 10),
            warmup_runs=0,
            measured_runs=1,
            include_memory_profile=False,
        )
        rows = stress["rows"]
        self.assertEqual(len(rows), 2)
        small, doubled = rows

        self.assertEqual(small["total_bank_rows"], 30)
        self.assertEqual(doubled["total_bank_rows"], 60)
        self.assertEqual(
            small["theoretical_sum_b_times_l"] * 4,
            doubled["theoretical_sum_b_times_l"],
        )
        self.assertEqual(
            small["bucket_pairs_scanned"] * 4,
            doubled["bucket_pairs_scanned"],
        )
        self.assertGreater(
            doubled["fuzzy_similarity_calls"],
            small["fuzzy_similarity_calls"],
        )

    def test_rapidfuzz_comparison_reports_honestly_without_fabrication(self) -> None:
        comp = run_rapidfuzz_comparison(size=25)

        self.assertEqual(comp["rapidfuzz_available"], RAPIDFUZZ_AVAILABLE)
        self.assertEqual(comp["executed"], RAPIDFUZZ_AVAILABLE)

        if not RAPIDFUZZ_AVAILABLE:
            self.assertEqual(comp["active_backend"], "stdlib_fallback")
            self.assertIn("not installed", comp["reason"])
        else:
            self.assertGreaterEqual(comp["rapidfuzz_total_ms"], 0.0)
            self.assertGreaterEqual(comp["stdlib_total_ms"], 0.0)
            self.assertIn("speedup_ratio", comp)
class GlobalLockOrderAndConstraintStructuralTests(unittest.TestCase):
    def _get_function_source(self, filepath: pathlib.Path, fn_name: str) -> str:
        source = filepath.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == fn_name:
                segment = ast.get_source_segment(source, node)
                assert segment is not None
                return segment
        self.fail(f"Function {fn_name} not found in {filepath}")

    def test_all_mutating_services_follow_global_lock_hierarchy(self) -> None:
        rec_svc = BACKEND_DIR / "app" / "services" / "reconciliation_service.py"
        ai_svc = BACKEND_DIR / "app" / "services" / "ai_reconciliation_service.py"

        # 1. Batch execution locks ReconciliationRun first, then BankLine ASC -> LedgerEntry ASC -> Match ASC
        for filepath, fn_name in (
            (rec_svc, "execute_reconciliation_run"),
            (ai_svc, "execute_ai_reconciliation_run"),
        ):
            src = self._get_function_source(filepath, fn_name)
            idx_run = src.find("select(ReconciliationRun)")
            idx_bank = src.find("BankLine.id.asc()")
            idx_ledger = src.find("LedgerEntry.id.asc()")
            idx_match = src.find("Match.id.asc()")
            self.assertNotIn(-1, (idx_run, idx_bank, idx_ledger, idx_match), f"{fn_name} missing lock")
            self.assertLess(idx_run, idx_bank, f"{fn_name}: ReconciliationRun must lock before BankLine")
            self.assertLess(idx_bank, idx_ledger, f"{fn_name}: BankLine must lock before LedgerEntry")
            self.assertLess(idx_ledger, idx_match, f"{fn_name}: LedgerEntry must lock before Match")

        # 2. Match resolution endpoints lock BankLine ASC -> LedgerEntry ASC -> Match ASC
        for fn_name in ("confirm_match", "reject_match", "create_manual_match"):
            src = self._get_function_source(rec_svc, fn_name)
            idx_bank = src.find("BankLine.id.asc()")
            idx_ledger = src.find("LedgerEntry.id.asc()")
            idx_match = src.find("Match.id.asc()")
            self.assertNotIn(-1, (idx_bank, idx_ledger, idx_match), f"{fn_name} missing lock")
            self.assertLess(idx_bank, idx_ledger)
            self.assertLess(idx_ledger, idx_match)

    def test_database_models_and_celery_tasks_enforce_concurrency_guards(self) -> None:
        models_src = (BACKEND_DIR / "app" / "models" / "reconciliation.py").read_text(encoding="utf-8")
        for expected_index in (
            "ix_reconciliation_runs_ws_idempotency",
            "ix_reconciliation_runs_active_ws",
            "ix_matches_active_bank_line",
            "ix_matches_active_ledger_entry",
            "ix_matches_ai_suggested_bank_line",
            "ix_ai_suggestion_logs_run_bank",
        ):
            self.assertIn(expected_index, models_src)

        tasks_src = (BACKEND_DIR / "app" / "workers" / "tasks.py").read_text(encoding="utf-8")
        self.assertIn("_redis_run_lock", tasks_src)
        self.assertIn("task_acks_late=True" if "task_acks_late" in tasks_src else "autoretry_for", tasks_src)
        self.assertIn("GeminiRateLimitError", tasks_src)
        self.assertIn("GeminiTimeoutError", tasks_src)
        self.assertIn("GeminiTransientApiError", tasks_src)


if __name__ == "__main__":
    unittest.main()
