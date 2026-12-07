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
    MatchingEngineTelemetry,
    run_deterministic_matching,
)
from tests.benchmark.datasets import (  # noqa: E402
    DIFFICULTY_PRESETS,
    build_benchmark_config,
    generate_synthetic_dataset,
)
from tests.benchmark.scale import (  # noqa: E402
    compare_rapidfuzz_vs_fallback,
    generate_common_amount_stress_dataset,
    run_common_amount_stress_suite,
    run_scale_benchmark_point,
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
            )
            res_obs = run_deterministic_matching(
                ds.banks,
                ds.ledgers,
                rejected_pairs=ds.rejected_pairs,
                include_evaluation_observability=True,
            )

            self.assertIsNone(res_default.evaluation_observability)
            self.assertIsNone(res_default.evaluation_telemetry)
            self.assertIsNotNone(res_obs.evaluation_observability)
            self.assertIsInstance(res_obs.evaluation_telemetry, MatchingEngineTelemetry)

            self.assertEqual(res_default.decisions, res_obs.decisions)
            self.assertEqual(res_default.auto_matched_count, res_obs.auto_matched_count)
            self.assertEqual(res_default.review_count, res_obs.review_count)
            self.assertEqual(res_default.unmatched_count, res_obs.unmatched_count)

            tel = res_obs.evaluation_telemetry
            assert tel is not None
            self.assertEqual(tel.bank_count, len(ds.banks))
            self.assertEqual(tel.ledger_count, len(ds.ledgers))
            self.assertGreaterEqual(tel.bucket_pair_product_total, tel.pair_evaluations)
            self.assertGreaterEqual(
                tel.fuzzy_similarity_calls,
                tel.stage_1_evaluations + tel.stage_2_evaluations + tel.stage_3_evaluations,
            )
            self.assertLessEqual(tel.fuzzy_similarity_calls, tel.pair_evaluations * 2)
            self.assertGreaterEqual(tel.stage_1_ms, 0.0)
            self.assertGreaterEqual(tel.stage_2_ms, 0.0)
            self.assertGreaterEqual(tel.stage_3_ms, 0.0)


class ScaleAndStressHarnessTests(unittest.TestCase):
    def test_scale_point_tracks_stage_timings_memory_and_candidate_pools(self) -> None:
        cfg = build_benchmark_config(seed=42, preset="realistic_noisy", size="small")
        report = run_scale_benchmark_point(cfg, warmup_runs=1, measured_runs=2, trace_memory=True)

        self.assertEqual(report["dataset_size"], 100)
        self.assertEqual(report["preset"], "realistic_noisy")
        self.assertEqual(report["warmup_runs"], 1)
        self.assertEqual(report["measured_runs"], 2)
        self.assertEqual(report["safety_violations_total"], 0)

        timings = report["timings_ms"]
        for key in (
            "dataset_generation_ms",
            "deterministic_total_ms",
            "stage_1_ms",
            "stage_2_ms",
            "stage_3_ms",
            "det_candidate_retrieval_ms",
            "stage_4_candidate_prep_ms",
            "mock_ai_evaluation_ms",
            "competing_suggestion_resolution_ms",
            "metric_calculation_ms",
            "total_evaluation_ms",
        ):
            self.assertIn(key, timings)
            self.assertLessEqual(timings[key]["min"], timings[key]["median"])
            self.assertLessEqual(timings[key]["median"], timings[key]["max"])

        mem = report["peak_traced_memory"]["bytes"]
        self.assertGreater(mem["median"], 0.0)
        card = report["cardinality_and_complexity"]
        self.assertGreaterEqual(card["stage4_max_pre_truncation_pool_size"], card["stage4_max_bounded_pool_size"])
        self.assertLessEqual(card["stage4_max_bounded_pool_size"], 5)
        self.assertGreaterEqual(card["ai_calls_per_unresolved_eligible"], 0.0)
        self.assertLessEqual(card["ai_calls_per_unresolved_eligible"], 1.0)

    def test_common_amount_stress_confirms_exact_quadratic_bucket_growth(self) -> None:
        ds_small = generate_common_amount_stress_dataset(rows_per_bucket=5)
        ds_double = generate_common_amount_stress_dataset(rows_per_bucket=10)
        self.assertEqual(ds_small["total_bank_rows"], 30)
        self.assertEqual(ds_double["total_bank_rows"], 60)

        stress = run_common_amount_stress_suite(
            rows_per_bucket_levels=(5, 10),
            warmup_runs=0,
            measured_runs=1,
            sample_stage4_rows=5,
        )
        levels = stress["levels"]
        self.assertEqual(len(levels), 2)
        lv5, lv10 = levels[0], levels[1]

        # Doubling both B_bucket (5->10) and L_bucket (5->10) yields exact 4x bucket pairs & comparisons
        self.assertEqual(lv5["bucket_pair_product_total"] * 4, lv10["bucket_pair_product_total"])
        self.assertEqual(lv5["pair_evaluations"] * 4, lv10["pair_evaluations"])
        self.assertEqual(lv5["fuzzy_similarity_calls"] * 4, lv10["fuzzy_similarity_calls"])
        self.assertEqual(lv10["max_ledger_bucket_size"], 10)
        self.assertEqual(lv10["max_det_candidate_pool_size"], 10)

    def test_rapidfuzz_comparison_reports_honestly_without_fabrication(self) -> None:
        comp = compare_rapidfuzz_vs_fallback(pair_count=25)
        self.assertEqual(comp["rapidfuzz_available"], RAPIDFUZZ_AVAILABLE)
        self.assertEqual(comp["comparison_executed"], RAPIDFUZZ_AVAILABLE)
        self.assertGreaterEqual(comp["stdlib_fallback_ms"], 0.0)
        if not RAPIDFUZZ_AVAILABLE:
            self.assertIsNone(comp["rapidfuzz_ms"])
            self.assertIsNone(comp["speedup_factor"])
            self.assertIn("NOT installed", comp["note"])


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
