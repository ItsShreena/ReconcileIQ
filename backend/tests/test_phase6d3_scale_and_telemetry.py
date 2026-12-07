"""Pure-Python tests for Phase 6D.3 telemetry hook, scale/stress benchmarks, RapidFuzz gating, and lock-ordering audit."""
from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.ai_reconciliation import MAX_AI_CANDIDATES  # noqa: E402
from app.services.currency_policy import check_currency_compatibility  # noqa: E402
from app.services.matching_engine import (  # noqa: E402
    RAPIDFUZZ_AVAILABLE,
    run_deterministic_matching,
)
from tests.benchmark import scale as scale_mod  # noqa: E402
from tests.benchmark.datasets import build_benchmark_config, generate_synthetic_dataset  # noqa: E402
from tests.benchmark.scale import (  # noqa: E402
    MEMORY_MEASUREMENT_SEMANTICS,
    STRESS_COMMON_AMOUNTS,
    build_arg_parser,
    generate_common_amount_stress_dataset,
    run_common_amount_stress_benchmark,
    run_rapidfuzz_comparison,
    run_scale_benchmark,
)


class Phase6D3TelemetryHookTests(unittest.TestCase):
    def test_telemetry_disabled_by_default_and_zero_decision_drift_when_enabled(self) -> None:
        cfg = build_benchmark_config(seed=42, preset="realistic_noisy", size="small")
        ds = generate_synthetic_dataset(cfg)

        baseline = run_deterministic_matching(
            ds.banks,
            ds.ledgers,
            rejected_pairs=ds.rejected_pairs,
            include_evaluation_observability=True,
        )
        self.assertIsNone(baseline.performance_telemetry)

        with_telemetry = run_deterministic_matching(
            ds.banks,
            ds.ledgers,
            rejected_pairs=ds.rejected_pairs,
            include_evaluation_observability=True,
            include_performance_telemetry=True,
        )
        self.assertIsNotNone(with_telemetry.performance_telemetry)
        assert with_telemetry.performance_telemetry is not None

        # Exact zero change to production matching decisions, scores, evidence, and observability
        self.assertEqual(baseline.decisions, with_telemetry.decisions)
        self.assertEqual(baseline.auto_matched_count, with_telemetry.auto_matched_count)
        self.assertEqual(baseline.review_count, with_telemetry.review_count)
        self.assertEqual(baseline.unmatched_count, with_telemetry.unmatched_count)
        self.assertEqual(baseline.evaluation_observability, with_telemetry.evaluation_observability)

        tel = with_telemetry.performance_telemetry
        self.assertEqual(tel.bucket_lookups, len(ds.banks))
        self.assertGreater(tel.bucket_pairs_scanned, 0)
        self.assertGreaterEqual(tel.pair_evaluations, 0)
        self.assertGreaterEqual(tel.fuzzy_similarity_calls, tel.fuzzy_non_trivial_kernel_calls)
        self.assertEqual(
            tel.fuzzy_backend,
            "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
        )
        self.assertGreater(tel.total_engine_ms, 0.0)


class Phase6D3ScaleAndStressBenchmarkTests(unittest.TestCase):
    def test_scale_benchmark_schema_warmup_memory_and_safety(self) -> None:
        report = run_scale_benchmark(
            sizes=(100,),
            presets=("clean", "skewed_scale"),
            seed=42,
            warmup_runs=1,
            measured_runs=2,
            include_memory_profile=True,
        )
        self.assertEqual(report["benchmark_type"], "scale_matrix")
        self.assertEqual(report["warmup_runs"], 1)
        self.assertEqual(report["measured_runs"], 2)
        self.assertEqual(len(report["entries"]), 2)

        required_timing_keys = {
            "dataset_generation_ms",
            "deterministic_matching_total_ms",
            "candidate_retrieval_ms",
            "stage_1_ms",
            "stage_2_ms",
            "stage_3_ms",
            "waterfall_selection_ms",
            "stage_4_candidate_preparation_ms",
            "mock_ai_evaluation_ms",
            "competing_suggestion_resolution_ms",
            "metric_calculation_ms",
            "total_evaluation_ms",
            "total_including_generation_ms",
        }

        for entry in report["entries"]:
            self.assertEqual(set(entry["timings_ms"].keys()), required_timing_keys)
            for t_stats in entry["timings_ms"].values():
                self.assertLessEqual(t_stats["min"], t_stats["median"])
                self.assertLessEqual(t_stats["median"], t_stats["max"])

            mem = entry["peak_memory"]
            self.assertTrue(mem["profiled_in_separate_tracemalloc_pass"])
            self.assertGreater(mem["evaluation_peak_bytes"], 0)
            self.assertGreater(mem["dataset_generation_peak_bytes"], 0)

            self.assertGreater(entry["throughput_rows_per_sec"]["deterministic_rows_per_sec"]["median"], 0.0)
            self.assertGreater(entry["throughput_rows_per_sec"]["end_to_end_rows_per_sec"]["median"], 0.0)
            self.assertLessEqual(
                entry["candidate_pool_stats"]["stage4_max_bounded_pool_size"],
                MAX_AI_CANDIDATES,
            )
            self.assertEqual(
                entry["safety"],
                {
                    "one_to_one_violations": 0,
                    "currency_safety_violations": 0,
                    "sign_direction_violations": 0,
                    "rejected_pair_reproposal_violations": 0,
                    "ai_auto_confirmation_violations": 0,
                },
            )

    def test_common_amount_stress_covers_all_required_amounts_and_quadratic_bucket_scaling(self) -> None:
        required_magnitudes = {
            Decimal("18.50"),
            Decimal("25.00"),
            Decimal("50.00"),
            Decimal("100.00"),
            Decimal("250.00"),
            Decimal("500.00"),
        }
        self.assertEqual({abs(a) for a, _ in STRESS_COMMON_AMOUNTS}, required_magnitudes)

        ds = generate_common_amount_stress_dataset(per_bucket_size=12, seed=42)
        self.assertEqual({abs(b.amount) for b in ds.banks}, required_magnitudes)
        self.assertEqual(len(ds.banks), 6 * 12)

        stress_report = run_common_amount_stress_benchmark(
            per_bucket_sizes=(8, 24),
            seed=42,
            warmup_runs=1,
            measured_runs=2,
            include_memory_profile=True,
        )
        rows = stress_report["rows"]
        self.assertEqual(len(rows), 2)
        r_small, r_large = rows

        # Verify theoretical sum(B_bucket * L_bucket) == exact bucket_pairs_scanned when buckets equal per_bucket_size
        self.assertEqual(r_small["bucket_pairs_scanned"], r_small["theoretical_sum_b_times_l"])
        self.assertEqual(r_large["bucket_pairs_scanned"], r_large["theoretical_sum_b_times_l"])
        # 3x per-bucket size -> 9x B_bucket * L_bucket scanned pairs
        self.assertEqual(r_large["growth_vs_baseline"]["pair_scan_ratio"], 9.0)

        for r in rows:
            self.assertLessEqual(
                r["candidate_pool_stats"]["stage4_max_bounded_pool_size"],
                MAX_AI_CANDIDATES,
            )
            for inv_val in r["safety"].values():
                self.assertEqual(inv_val, 0)

        # Explicitly verify Stage 1 currency safety inside dense common-amount buckets
        det = run_deterministic_matching(ds.banks, ds.ledgers, rejected_pairs=ds.rejected_pairs)
        ledgers_by_id = {l.id: l for l in ds.ledgers}
        banks_by_id = {b.id: b for b in ds.banks}
        for dec in det.decisions:
            if dec.ledger_entry_id is not None:
                self.assertTrue(
                    check_currency_compatibility(
                        banks_by_id[dec.bank_line_id].currency,
                        ledgers_by_id[dec.ledger_entry_id].currency,
                    ).compatible
                )

    def test_rapidfuzz_comparison_reports_honest_environment_status(self) -> None:
        comp = run_rapidfuzz_comparison(preset="realistic_noisy", size=100, seed=42)
        if RAPIDFUZZ_AVAILABLE:
            self.assertTrue(comp["executed"])
            self.assertIn("rapidfuzz_total_ms", comp)
            self.assertIn("stdlib_total_ms", comp)
        else:
            self.assertFalse(comp["executed"])
            self.assertFalse(comp["rapidfuzz_available"])
            self.assertEqual(comp["active_backend"], "stdlib_fallback")
            self.assertIn("not installed", comp["reason"])


class Phase6D3MemoryProfilingSeparationTests(unittest.TestCase):
    def test_cli_flags_parse_memory_profile_modes_explicitly(self) -> None:
        parser = build_arg_parser()

        args_default = parser.parse_args(["--mode", "scale"])
        self.assertIsNone(args_default.memory_profile)
        self.assertFalse(args_default.memory_only)

        args_no_mem = parser.parse_args(["--mode", "scale", "--no-memory-profile"])
        self.assertIs(args_no_mem.memory_profile, False)

        args_mem = parser.parse_args(["--mode", "scale", "--memory-profile"])
        self.assertIs(args_mem.memory_profile, True)

        args_mem_only = parser.parse_args(["--mode", "scale", "--memory-profile", "--memory-only"])
        self.assertIs(args_mem_only.memory_profile, True)
        self.assertTrue(args_mem_only.memory_only)

        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["--memory-profile", "--no-memory-profile"])

        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                scale_mod.main(["--no-memory-profile", "--memory-only"])

    def test_no_memory_profile_cli_never_invokes_tracemalloc_and_preserves_metrics(self) -> None:
        stdout_no_mem = io.StringIO()
        with mock.patch.object(scale_mod, "tracemalloc") as mock_tm:
            mock_tm.start.side_effect = AssertionError("tracemalloc.start must not be called")
            mock_tm.reset_peak.side_effect = AssertionError("tracemalloc.reset_peak must not be called")
            mock_tm.get_traced_memory.side_effect = AssertionError(
                "tracemalloc.get_traced_memory must not be called"
            )
            mock_tm.stop.side_effect = AssertionError("tracemalloc.stop must not be called")
            mock_tm.is_tracing.side_effect = AssertionError("tracemalloc.is_tracing must not be called")

            with contextlib.redirect_stdout(stdout_no_mem):
                scale_mod.main(
                    [
                        "--mode",
                        "scale",
                        "--sizes",
                        "100",
                        "--presets",
                        "clean",
                        "--warmup-runs",
                        "1",
                        "--measured-runs",
                        "1",
                        "--seed",
                        "42",
                        "--no-memory-profile",
                    ]
                )

        no_mem_report = json.loads(stdout_no_mem.getvalue())["scale_matrix"]
        self.assertTrue(no_mem_report["timing_runs_executed"])
        self.assertFalse(no_mem_report["memory_profile_enabled"])
        self.assertIn("process_rss_memory", no_mem_report["memory_measurement_semantics"])
        self.assertEqual(no_mem_report["memory_measurement_semantics"], MEMORY_MEASUREMENT_SEMANTICS)

        entry_no_mem = no_mem_report["entries"][0]
        self.assertTrue(entry_no_mem["timing_runs_executed"])
        self.assertFalse(entry_no_mem["memory_profile_enabled"])
        self.assertFalse(entry_no_mem["peak_memory"]["memory_profile_executed"])
        self.assertFalse(entry_no_mem["peak_memory"]["profiled_in_separate_tracemalloc_pass"])
        self.assertIsNone(entry_no_mem["peak_memory"]["evaluation_peak_bytes"])
        self.assertIsNone(entry_no_mem["peak_memory"]["dataset_generation_peak_bytes"])
        self.assertGreater(entry_no_mem["timings_ms"]["total_evaluation_ms"]["median"], 0.0)

        # Also verify stress mode with --no-memory-profile never invokes tracemalloc
        stdout_stress_no_mem = io.StringIO()
        with mock.patch.object(scale_mod, "tracemalloc") as mock_tm_stress:
            mock_tm_stress.start.side_effect = AssertionError("tracemalloc.start must not be called")
            mock_tm_stress.is_tracing.side_effect = AssertionError("tracemalloc.is_tracing must not be called")
            with contextlib.redirect_stdout(stdout_stress_no_mem):
                scale_mod.main(
                    [
                        "--mode",
                        "stress",
                        "--stress-buckets",
                        "6",
                        "--warmup-runs",
                        "0",
                        "--measured-runs",
                        "1",
                        "--seed",
                        "42",
                        "--no-memory-profile",
                    ]
                )

        stress_no_mem = json.loads(stdout_stress_no_mem.getvalue())["common_amount_stress"]
        self.assertTrue(stress_no_mem["timing_runs_executed"])
        self.assertFalse(stress_no_mem["memory_profile_enabled"])
        self.assertFalse(stress_no_mem["rows"][0]["peak_memory"]["memory_profile_executed"])
        self.assertIsNone(stress_no_mem["rows"][0]["peak_memory"]["evaluation_peak_bytes"])

    def test_memory_profile_cli_runs_tracemalloc_only_after_timing_passes_with_identical_results(
        self,
    ) -> None:
        # First get timing-only baseline for exact result equivalence check
        baseline_entry = run_scale_benchmark(
            sizes=(100,),
            presets=("clean",),
            seed=42,
            warmup_runs=1,
            measured_runs=1,
            include_memory_profile=False,
        )["entries"][0]

        call_events: list[tuple[str, bool]] = []
        orig_measure = scale_mod.measure_single_evaluation

        def tracked_measure(*args, **kwargs):
            call_events.append(("measure", scale_mod.tracemalloc.is_tracing()))
            return orig_measure(*args, **kwargs)

        stdout_mem = io.StringIO()
        with mock.patch.object(scale_mod, "measure_single_evaluation", side_effect=tracked_measure):
            with contextlib.redirect_stdout(stdout_mem):
                scale_mod.main(
                    [
                        "--mode",
                        "scale",
                        "--sizes",
                        "100",
                        "--presets",
                        "clean",
                        "--warmup-runs",
                        "1",
                        "--measured-runs",
                        "1",
                        "--seed",
                        "42",
                        "--memory-profile",
                    ]
                )

        # Warmup (1) + measured (1) must run with tracemalloc OFF; final separate pass (1) has it ON
        self.assertEqual(
            call_events,
            [
                ("measure", False),
                ("measure", False),
                ("measure", True),
            ],
        )

        mem_report = json.loads(stdout_mem.getvalue())["scale_matrix"]
        self.assertTrue(mem_report["timing_runs_executed"])
        self.assertTrue(mem_report["memory_profile_enabled"])

        mem_entry = mem_report["entries"][0]
        self.assertTrue(mem_entry["peak_memory"]["memory_profile_executed"])
        self.assertTrue(mem_entry["peak_memory"]["profiled_in_separate_tracemalloc_pass"])
        self.assertGreater(mem_entry["peak_memory"]["evaluation_peak_bytes"], 0)
        self.assertGreater(mem_entry["peak_memory"]["dataset_generation_peak_bytes"], 0)
        self.assertIn("process_rss_memory", mem_entry["peak_memory"]["memory_measurement_semantics"])

        # Exact matching / safety / dataset equivalence across both modes
        for key in (
            "dataset_hash",
            "deterministic_counters",
            "candidate_pool_stats",
            "ai_stats",
            "status_counts",
            "safety",
            "fuzzy_backend",
        ):
            self.assertEqual(baseline_entry[key], mem_entry[key])

    def test_memory_only_cli_runs_single_tracemalloc_pass_without_timing_loops(self) -> None:
        stdout_mem_only = io.StringIO()
        with contextlib.redirect_stdout(stdout_mem_only):
            scale_mod.main(
                [
                    "--mode",
                    "scale",
                    "--sizes",
                    "100",
                    "--presets",
                    "clean",
                    "--seed",
                    "42",
                    "--memory-profile",
                    "--memory-only",
                ]
            )

        mem_only_report = json.loads(stdout_mem_only.getvalue())["scale_matrix"]
        self.assertFalse(mem_only_report["timing_runs_executed"])
        self.assertTrue(mem_only_report["memory_profile_enabled"])
        self.assertEqual(mem_only_report["warmup_runs"], 0)
        self.assertEqual(mem_only_report["measured_runs"], 0)

        entry = mem_only_report["entries"][0]
        self.assertFalse(entry["timing_runs_executed"])
        self.assertEqual(entry["timings_ms"], {})
        self.assertEqual(entry["throughput_rows_per_sec"], {})
        self.assertTrue(entry["peak_memory"]["memory_profile_executed"])
        self.assertGreater(entry["peak_memory"]["evaluation_peak_bytes"], 0)
        self.assertEqual(sum(entry["safety"].values()), 0)


class Phase6D3LockOrderingAuditTests(unittest.TestCase):
    """AST-based verification that all critical DB mutation paths obey global lock ordering."""

    LOCK_RANK = {
        "ReconciliationRun": 0,
        "BankLine": 1,
        "LedgerEntry": 2,
        "Match": 3,
    }

    @staticmethod
    def _extract_transaction_lock_sequences(
        func_node: ast.FunctionDef,
    ) -> list[list[tuple[int, str, bool, int]]]:
        """Extract lock acquisition sequences per transaction boundary (`db.commit()` / `db.rollback()`)."""
        events: list[tuple[int, str, str, bool, int]] = []
        for node in ast.walk(func_node):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("commit", "rollback")
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "db"
            ):
                events.append((node.lineno, "TX_BOUNDARY", node.func.attr, True, -1))
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "with_for_update"
            ):
                src_seg = ast.unparse(node)
                model_found = None
                for model_name in Phase6D3LockOrderingAuditTests.LOCK_RANK:
                    if f"select({model_name})" in src_seg or f"select({model_name}." in src_seg:
                        model_found = model_name
                        break
                if model_found is None:
                    continue
                has_asc = f"order_by({model_found}.id.asc())" in src_seg
                events.append(
                    (
                        node.lineno,
                        "LOCK",
                        model_found,
                        has_asc,
                        Phase6D3LockOrderingAuditTests.LOCK_RANK[model_found],
                    )
                )

        events.sort(key=lambda item: item[0])
        tx_sequences: list[list[tuple[int, str, bool, int]]] = [[]]
        for lineno, kind, label, has_asc, rank in events:
            if kind == "TX_BOUNDARY":
                if tx_sequences[-1]:
                    tx_sequences.append([])
            else:
                tx_sequences[-1].append((lineno, label, has_asc, rank))
        return [seq for seq in tx_sequences if seq]

    def test_critical_service_functions_preserve_global_lock_hierarchy(self) -> None:
        backend_root = Path(__file__).resolve().parents[1]
        targets = [
            (
                backend_root / "app" / "services" / "reconciliation_service.py",
                [
                    "execute_reconciliation_run",
                    "confirm_match",
                    "reject_match",
                    "create_manual_match",
                ],
            ),
            (
                backend_root / "app" / "services" / "ai_reconciliation_service.py",
                [
                    "execute_ai_reconciliation_run",
                ],
            ),
        ]

        for file_path, expected_funcs in targets:
            tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
            funcs = {
                node.name: node
                for node in tree.body
                if isinstance(node, ast.FunctionDef)
            }
            for fname in expected_funcs:
                self.assertIn(fname, funcs, f"Missing expected service function {fname}")
                tx_sequences = self._extract_transaction_lock_sequences(funcs[fname])
                self.assertGreaterEqual(len(tx_sequences), 1)
                primary_locks = tx_sequences[0]
                self.assertGreaterEqual(
                    len(primary_locks),
                    3,
                    f"Expected >=3 locks in primary tx of {fname}, got {primary_locks}",
                )

                for seq in tx_sequences:
                    ranks = [item[3] for item in seq]
                    self.assertEqual(
                        ranks,
                        sorted(ranks),
                        f"Global lock hierarchy violated in {fname}: {seq}",
                    )
                    for lineno, model_name, has_asc, _rank in seq:
                        if model_name in ("BankLine", "LedgerEntry", "Match"):
                            self.assertTrue(
                                has_asc,
                                f"{fname}:{lineno} locks {model_name} without order_by({model_name}.id.asc())",
                            )


if __name__ == "__main__":
    unittest.main()
