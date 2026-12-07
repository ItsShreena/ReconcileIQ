"""Scale, performance telemetry, and common-amount stress benchmark suite (Phase 6D.3).

Measures ReconcileIQ deterministic Stages 1-3 and mocked Stage 4 across:
  - Dataset sizes (100, 1,000, 10,000 bank rows) and presets
  - Warm-up vs measured repeated runs (median, min, max)
  - Per-stage timing breakdown + Stage 4 sub-phase timings + metric calc time
  - Peak Python traced memory (`tracemalloc` in a dedicated uncontended pass)
  - High-skew common-amount bucket stress ($18.50, $25.00, $50.00, $100.00, $250.00, $500.00)
  - Honest RapidFuzz vs stdlib comparison gating
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import time
import tracemalloc
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Iterable, Literal, Sequence

from app.services.ai_reconciliation import (
    AI_PROMPT_VERSION,
    AIAdvisoryDecision,
    AIBankInput,
    AILedgerCandidateInput,
    DEFAULT_AI_DATE_WINDOW_DAYS,
    MAX_AI_CANDIDATES,
    build_minimal_ai_request_payload,
    evaluate_ai_suggestion,
    prepare_ai_candidates_for_bank_line,
    resolve_competing_ai_ledger_suggestions,
    validate_ai_raw_response,
)
from app.services.currency_policy import check_currency_compatibility
from app.services.gemini_client import GeminiError, GeminiResponseValidationError
from app.services.matching_engine import (
    RAPIDFUZZ_AVAILABLE,
    BankCandidateInput,
    LedgerCandidateInput,
    MatchingConfig,
    MatchingEngineResult,
    run_deterministic_matching,
)
from app.services.normalization import normalize_text
from tests.benchmark.ai_mock import DeterministicMockGeminiClient
from tests.benchmark.datasets import (
    GENERATOR_VERSION,
    BenchmarkConfig,
    DifficultyPresetLiteral,
    SyntheticBenchmarkDataset,
    build_benchmark_config,
    generate_synthetic_dataset,
)
from tests.benchmark.metrics import (
    AIOutcomeCategoryLiteral,
    Stage4RowTrace,
    evaluate_end_to_end_benchmark,
)
from tests.benchmark.runner import _compute_pre_truncation_stage4_ids

STRESS_COMMON_AMOUNTS: tuple[tuple[Decimal, Literal["credit", "debit"]], ...] = (
    (Decimal("-18.50"), "debit"),
    (Decimal("-25.00"), "debit"),
    (Decimal("-50.00"), "debit"),
    (Decimal("-100.00"), "debit"),
    (Decimal("-250.00"), "debit"),
    (Decimal("500.00"), "credit"),
)

_STRESS_MERCHANTS: tuple[tuple[str, str], ...] = (
    ("Amazon Web Services", "ACH DEBIT AMAZON WEB SERVICES"),
    ("Northwind Logistics", "WIRE NORTHWIND LOGISTICS"),
    ("Blue Bottle Coffee", "POS BLUE BOTTLE COFFEE"),
    ("Cloudflare Inc", "ACH CLOUDFLARE INC"),
    ("DigitalOcean", "ACH DIGITALOCEAN"),
    ("Figma Subscription", "FIGMA *SUBSCRIPTION"),
    ("Slack Technologies", "SLACK TECH WORKSPACE"),
    ("Datadog Monitoring", "DATADOG INC METRICS"),
    ("Linear Orbit", "LINEAR APP WORKSPACE"),
    ("Acme Industries", "ACH CREDIT ACME INDUSTRIES"),
    ("Globex Corp", "ACH CREDIT GLOBEX CORP"),
    ("Apex Cloud Services", "APEX CLD SVCS INC"),
)

MEMORY_MEASUREMENT_SEMANTICS: dict[str, str] = {
    "tracemalloc_peak_memory": (
        "Measures only live CPython-traced heap allocations (PyMem_*/PyObject_*) "
        "within the isolated tracemalloc window (dataset generation vs single-pass "
        "evaluation). Excludes interpreter binaries, pre-loaded modules/globals, "
        "untracked native/C buffers, pymalloc arena retention/fragmentation, and "
        "tracemalloc's own internal trace-table overhead."
    ),
    "process_rss_memory": (
        "OS resident set size (VmRSS) counts all physical RAM pages mapped to the "
        "process: Python runtime, imported libraries, C buffers, retained allocator "
        "arenas, live heap objects, and tracemalloc trace tables while active. "
        "Process VmRSS is therefore materially higher than tracemalloc peak memory "
        "(e.g., on 10,000 clean rows under stdlib_fallback, tracemalloc evaluation "
        "peak was ~41.35 MiB while OS VmRSS reached ~116-130 MiB)."
    ),
    "profiling_overhead_note": (
        "tracemalloc intercepts every CPython heap allocation, adding ~5x-6x "
        "wall-clock overhead on heavy pure-Python stdlib_fallback runs. Use "
        "--no-memory-profile for ordinary timing benchmarks and --memory-profile "
        "for dedicated peak-memory measurements."
    ),
}


@dataclass(frozen=True)
class SingleEvaluationMeasurement:
    timings_ms: dict[str, float]
    throughput_rows_per_sec: dict[str, float]
    deterministic_counters: dict[str, Any]
    candidate_pool_stats: dict[str, Any]
    ai_stats: dict[str, Any]
    status_counts: dict[str, int]
    safety: dict[str, int]
    fuzzy_backend: str


def _aggregate_series(values: list[float]) -> dict[str, float]:
    if not values:
        return {"median": 0.0, "min": 0.0, "max": 0.0}
    return {
        "median": round(float(statistics.median(values)), 3),
        "min": round(float(min(values)), 3),
        "max": round(float(max(values)), 3),
    }


def measure_single_evaluation(
    dataset: SyntheticBenchmarkDataset,
    *,
    matching_config: MatchingConfig | None = None,
    ai_suggested_threshold: Decimal = Decimal("85.00"),
    ai_review_threshold: Decimal = Decimal("60.00"),
    enforce_safety_assertions: bool = True,
) -> SingleEvaluationMeasurement:
    """Run deterministic matching + Stage 4 + metric computation with nanosecond phase timing."""
    m_cfg = matching_config or MatchingConfig()
    client = DeterministicMockGeminiClient(seed=dataset.config.seed, preset=dataset.config.preset)

    t_eval_start = time.perf_counter_ns()
    det_result: MatchingEngineResult = run_deterministic_matching(
        dataset.banks,
        dataset.ledgers,
        config=m_cfg,
        rejected_pairs=dataset.rejected_pairs,
        include_evaluation_observability=True,
        include_performance_telemetry=True,
    )
    perf = det_result.performance_telemetry
    assert perf is not None

    banks_by_id = {b.id: b for b in dataset.banks}
    max_date_window = max(DEFAULT_AI_DATE_WINDOW_DAYS, m_cfg.date_window_days + 7)
    active_ledger_ids: set[str] = {
        d.ledger_entry_id
        for d in det_result.decisions
        if d.status == "auto_matched" and d.ledger_entry_id is not None
    }

    t_prep_ns = 0
    t_ai_eval_ns = 0
    t_conflict_ns = 0

    t_prep_block_start = time.perf_counter_ns()
    ai_ledger_buckets: dict[tuple[Decimal, str], list[AILedgerCandidateInput]] = {}
    for entry in dataset.ai_ledger_candidates:
        ai_ledger_buckets.setdefault((entry.amount, entry.direction), []).append(entry)
    t_prep_ns += time.perf_counter_ns() - t_prep_block_start

    evaluated_ai_items: list[tuple[str, AIBankInput, list[str], str | None, AIAdvisoryDecision]] = []
    prelim_traces: dict[str, dict[str, Any]] = {}

    for det_dec in det_result.decisions:
        if det_dec.status == "auto_matched":
            continue

        t_p0 = time.perf_counter_ns()
        bank = banks_by_id[det_dec.bank_line_id]
        has_det_cand = det_dec.status == "needs_review" and det_dec.ledger_entry_id is not None
        bank_input = AIBankInput(
            id=bank.id,
            account_identifier=bank.account_identifier,
            external_tx_id=bank.external_tx_id,
            tx_date=bank.tx_date,
            description_raw=bank.description_raw,
            description_normalized=bank.description_normalized,
            amount=bank.amount,
            direction=bank.direction,
            reference_number=bank.reference_number,
            currency=bank.currency or "UNKNOWN",
            current_status=det_dec.status,
            has_deterministic_candidate=has_det_cand,
        )
        same_amt_dir_pool = ai_ledger_buckets.get((bank.amount, bank.direction), [])
        bounded_candidates = prepare_ai_candidates_for_bank_line(
            bank_input,
            same_amt_dir_pool,
            active_ledger_ids=active_ledger_ids,
            rejected_pairs=dataset.rejected_pairs,
            max_date_window_days=max_date_window,
            max_candidates=MAX_AI_CANDIDATES,
        )
        candidate_ids = [c.id for c in bounded_candidates]
        pre_trunc_ids = _compute_pre_truncation_stage4_ids(
            bank_input,
            bounded_candidates,
            same_amt_dir_pool,
            active_ledger_ids=active_ledger_ids,
            rejected_pairs=dataset.rejected_pairs,
            max_date_window_days=max_date_window,
        )

        currency_blocked = False
        if not bounded_candidates:
            if not check_currency_compatibility(bank_input.currency, bank_input.currency).compatible:
                currency_blocked = True
            elif same_amt_dir_pool:
                any_curr_ok = any(
                    check_currency_compatibility(bank_input.currency, l_cand.currency).compatible
                    for l_cand in same_amt_dir_pool
                    if not l_cand.is_reconciled
                    and l_cand.id not in active_ledger_ids
                    and (bank_input.id, l_cand.id) not in dataset.rejected_pairs
                    and abs((bank_input.tx_date - l_cand.tx_date).days) <= max_date_window
                )
                if not any_curr_ok:
                    currency_blocked = True

            prelim_traces[bank.id] = {
                "bank_line_id": bank.id,
                "deterministic_status": det_dec.status,
                "deterministic_ledger_id": det_dec.ledger_entry_id,
                "currency_pre_gate_blocked": currency_blocked,
                "stage4_pre_truncation_candidate_ids": pre_trunc_ids,
                "stage4_bounded_candidate_ids": (),
                "ai_invoked": False,
                "ai_outcome_category": "skipped",
                "ai_error_category": None,
                "raw_selected_candidate_id": None,
                "pre_conflict_decision": None,
                "post_conflict_decision": None,
                "final_status": det_dec.status,
                "final_ledger_id": det_dec.ledger_entry_id,
            }
            t_prep_ns += time.perf_counter_ns() - t_p0
            continue

        t_prep_ns += time.perf_counter_ns() - t_p0

        t_ai0 = time.perf_counter_ns()
        payload = build_minimal_ai_request_payload(bank_input, bounded_candidates)
        try:
            raw_json = client.generate_disambiguation_json(payload)
            validated = validate_ai_raw_response(
                raw_json,
                expected_bank_line_id=bank_input.id,
                allowed_candidate_ids=set(candidate_ids),
                expected_model_identifier=client.model_name,
            )
        except GeminiError as exc:
            outcome_cat: AIOutcomeCategoryLiteral
            if exc.retryable:
                outcome_cat = "retryable_error"
            elif isinstance(exc, GeminiResponseValidationError):
                outcome_cat = "rejected_output"
            else:
                outcome_cat = "permanent_failure"
            prelim_traces[bank.id] = {
                "bank_line_id": bank.id,
                "deterministic_status": det_dec.status,
                "deterministic_ledger_id": det_dec.ledger_entry_id,
                "currency_pre_gate_blocked": False,
                "stage4_pre_truncation_candidate_ids": pre_trunc_ids,
                "stage4_bounded_candidate_ids": tuple(candidate_ids),
                "ai_invoked": True,
                "ai_outcome_category": outcome_cat,
                "ai_error_category": exc.category,
                "raw_selected_candidate_id": None,
                "pre_conflict_decision": None,
                "post_conflict_decision": None,
                "final_status": det_dec.status,
                "final_ledger_id": det_dec.ledger_entry_id,
            }
            t_ai_eval_ns += time.perf_counter_ns() - t_ai0
            continue

        ai_decision = evaluate_ai_suggestion(
            bank_input,
            bounded_candidates,
            validated,
            ai_suggested_threshold=ai_suggested_threshold,
            ai_review_threshold=ai_review_threshold,
            max_date_window_days=max_date_window,
            prompt_version=AI_PROMPT_VERSION,
        )
        evaluated_ai_items.append(
            (bank.id, bank_input, candidate_ids, validated.selected_candidate_id, ai_decision)
        )
        prelim_traces[bank.id] = {
            "bank_line_id": bank.id,
            "deterministic_status": det_dec.status,
            "deterministic_ledger_id": det_dec.ledger_entry_id,
            "currency_pre_gate_blocked": False,
            "stage4_pre_truncation_candidate_ids": pre_trunc_ids,
            "stage4_bounded_candidate_ids": tuple(candidate_ids),
            "ai_invoked": True,
            "ai_outcome_category": (
                "completed_none" if validated.selected_candidate_id is None else "completed_selected"
            ),
            "ai_error_category": None,
            "raw_selected_candidate_id": validated.selected_candidate_id,
            "pre_conflict_decision": ai_decision,
            "post_conflict_decision": None,
            "final_status": det_dec.status,
            "final_ledger_id": det_dec.ledger_entry_id,
        }
        t_ai_eval_ns += time.perf_counter_ns() - t_ai0

    t_c0 = time.perf_counter_ns()
    resolved_decisions, conflicted_ledger_ids = resolve_competing_ai_ledger_suggestions(
        [item[4] for item in evaluated_ai_items],
        ai_suggested_threshold=ai_suggested_threshold,
    )
    for (bank_id, _bank_input, _, _, _), resolved_dec in zip(evaluated_ai_items, resolved_decisions):
        tr = prelim_traces[bank_id]
        tr["post_conflict_decision"] = resolved_dec
        if resolved_dec.selected_candidate_id is not None and resolved_dec.decision_status in (
            "ai_suggested",
            "needs_review",
        ):
            tr["final_status"] = resolved_dec.decision_status
            tr["final_ledger_id"] = resolved_dec.selected_candidate_id
        else:
            tr["final_status"] = tr["deterministic_status"]
            tr["final_ledger_id"] = tr["deterministic_ledger_id"]

    stage4_traces: dict[str, Stage4RowTrace] = {
        bid: Stage4RowTrace(**vals) for bid, vals in prelim_traces.items()
    }
    t_conflict_ns = time.perf_counter_ns() - t_c0

    t_met0 = time.perf_counter_ns()
    pillars = evaluate_end_to_end_benchmark(
        dataset,
        det_result,
        stage4_traces,
        conflicted_ledger_ids,
        enforce_safety_assertions=enforce_safety_assertions,
    )
    t_metrics_ns = time.perf_counter_ns() - t_met0
    t_eval_ns = time.perf_counter_ns() - t_eval_start

    det_total_ms = perf.total_engine_ms
    total_eval_ms = round(t_eval_ns / 1_000_000.0, 3)
    n_rows = len(dataset.banks)

    obs = det_result.evaluation_observability or {}
    det_pool_sizes = [len(o.pre_consumption_candidate_ids) for o in obs.values()]
    s4_pre_sizes = [len(t.stage4_pre_truncation_candidate_ids) for t in stage4_traces.values()]
    s4_bounded_sizes = [len(t.stage4_bounded_candidate_ids) for t in stage4_traces.values()]
    p4 = pillars["pillar_4_stage4_ai"]

    return SingleEvaluationMeasurement(
        timings_ms={
            "deterministic_matching_total_ms": det_total_ms,
            "candidate_retrieval_ms": perf.candidate_retrieval_ms,
            "stage_1_ms": perf.stage_1_ms,
            "stage_2_ms": perf.stage_2_ms,
            "stage_3_ms": perf.stage_3_ms,
            "waterfall_selection_ms": perf.waterfall_selection_ms,
            "stage_4_candidate_preparation_ms": round(t_prep_ns / 1_000_000.0, 3),
            "mock_ai_evaluation_ms": round(t_ai_eval_ns / 1_000_000.0, 3),
            "competing_suggestion_resolution_ms": round(t_conflict_ns / 1_000_000.0, 3),
            "metric_calculation_ms": round(t_metrics_ns / 1_000_000.0, 3),
            "total_evaluation_ms": total_eval_ms,
        },
        throughput_rows_per_sec={
            "deterministic_rows_per_sec": round(n_rows / (det_total_ms / 1000.0), 2)
            if det_total_ms > 0
            else 0.0,
            "end_to_end_rows_per_sec": round(n_rows / (total_eval_ms / 1000.0), 2)
            if total_eval_ms > 0
            else 0.0,
        },
        deterministic_counters={
            "bucket_lookups": perf.bucket_lookups,
            "total_ledger_buckets": perf.total_ledger_buckets,
            "max_bucket_size": perf.max_bucket_size,
            "avg_bucket_size": perf.avg_bucket_size,
            "bucket_pairs_scanned": perf.bucket_pairs_scanned,
            "pair_evaluations": perf.pair_evaluations,
            "fuzzy_similarity_calls": perf.fuzzy_similarity_calls,
            "fuzzy_non_trivial_kernel_calls": perf.fuzzy_non_trivial_kernel_calls,
            "fuzzy_calls_beyond_date_window": perf.fuzzy_calls_beyond_date_window,
            "rejected_pair_skips": perf.rejected_pair_skips,
            "currency_gate_rejections": perf.currency_gate_rejections,
            "financial_stream_rejections": perf.financial_stream_rejections,
            "identifier_conflict_rejections": perf.identifier_conflict_rejections,
            "date_gate_rejections": perf.date_gate_rejections,
            "stage_1_evaluations": perf.stage_1_evaluations,
            "stage_2_evaluations": perf.stage_2_evaluations,
            "stage_3_evaluations": perf.stage_3_evaluations,
        },
        candidate_pool_stats={
            "det_avg_candidates_per_row": round(
                sum(det_pool_sizes) / len(det_pool_sizes), 3
            )
            if det_pool_sizes
            else 0.0,
            "det_max_candidate_pool_size": max(det_pool_sizes) if det_pool_sizes else 0,
            "stage4_avg_pre_truncation_candidates_per_unresolved": round(
                sum(s4_pre_sizes) / len(s4_pre_sizes), 3
            )
            if s4_pre_sizes
            else 0.0,
            "stage4_avg_bounded_candidates_per_unresolved": round(
                sum(s4_bounded_sizes) / len(s4_bounded_sizes), 3
            )
            if s4_bounded_sizes
            else 0.0,
            "stage4_max_pre_truncation_pool_size": max(s4_pre_sizes) if s4_pre_sizes else 0,
            "stage4_max_bounded_pool_size": max(s4_bounded_sizes) if s4_bounded_sizes else 0,
        },
        ai_stats={
            "unresolved_eligible_count": p4["unresolved_eligible_count"],
            "ai_pre_gate_eligible_count": p4["ai_pre_gate_eligible_count"],
            "ai_invoked_count": p4["ai_invoked_count"],
            "ai_calls_per_unresolved_tx": p4["ai_calls_per_unresolved_transaction"],
            "currency_pre_gate_skipped_count": p4["currency_pre_gate_skipped_count"],
        },
        status_counts={
            "det_auto_matched": det_result.auto_matched_count,
            "det_needs_review": det_result.review_count,
            "det_unmatched": det_result.unmatched_count,
        },
        safety=pillars["pillar_5_safety"],
        fuzzy_backend=perf.fuzzy_backend,
    )


def _disabled_memory_profile() -> dict[str, Any]:
    """Return an explicit non-executed peak_memory payload without touching tracemalloc."""
    return {
        "memory_profile_executed": False,
        "profiled_in_separate_tracemalloc_pass": False,
        "dataset_generation_peak_bytes": None,
        "dataset_generation_peak_kib": None,
        "evaluation_peak_bytes": None,
        "evaluation_peak_kib": None,
        "evaluation_peak_mib": None,
        "memory_measurement_semantics": MEMORY_MEASUREMENT_SEMANTICS,
    }


def _profile_peak_memory_detailed(
    config: BenchmarkConfig,
    *,
    dataset_builder=generate_synthetic_dataset,
) -> tuple[dict[str, Any], SingleEvaluationMeasurement, SyntheticBenchmarkDataset]:
    """Run one dedicated tracemalloc pass so memory profiling never distorts timing medians."""
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    else:
        tracemalloc.reset_peak()

    try:
        ds = dataset_builder(config)
        _, gen_peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        measurement = measure_single_evaluation(ds, enforce_safety_assertions=True)
        _, eval_peak = tracemalloc.get_traced_memory()
    finally:
        if not was_tracing:
            tracemalloc.stop()

    memory_stats = {
        "memory_profile_executed": True,
        "profiled_in_separate_tracemalloc_pass": True,
        "dataset_generation_peak_bytes": int(gen_peak),
        "dataset_generation_peak_kib": round(gen_peak / 1024.0, 2),
        "evaluation_peak_bytes": int(eval_peak),
        "evaluation_peak_kib": round(eval_peak / 1024.0, 2),
        "evaluation_peak_mib": round(eval_peak / (1024.0 * 1024.0), 3),
        "memory_measurement_semantics": MEMORY_MEASUREMENT_SEMANTICS,
    }
    return memory_stats, measurement, ds


def _profile_peak_memory(
    config: BenchmarkConfig,
    *,
    dataset_builder=generate_synthetic_dataset,
) -> dict[str, Any]:
    """Run one dedicated tracemalloc pass and return memory peak statistics."""
    memory_stats, _measurement, _ds = _profile_peak_memory_detailed(
        config,
        dataset_builder=dataset_builder,
    )
    return memory_stats


def run_scale_matrix_entry(
    config: BenchmarkConfig,
    *,
    warmup_runs: int = 1,
    measured_runs: int = 3,
    include_memory_profile: bool = True,
    include_timing_runs: bool = True,
) -> dict[str, Any]:
    """Measure one (size, preset) cell with timing passes separated from tracemalloc profiling."""
    if not include_timing_runs and not include_memory_profile:
        raise ValueError("At least one of include_timing_runs or include_memory_profile must be True")
    if include_timing_runs and measured_runs < 1:
        raise ValueError("measured_runs must be >= 1 when include_timing_runs is True")

    gen_times_ms: list[float] = []
    measurements: list[SingleEvaluationMeasurement] = []
    dataset_hash = ""
    scenario_meta: dict[str, Any] = {}

    if include_timing_runs:
        # Warm-up and measured timing runs execute without tracemalloc active.
        for _ in range(warmup_runs):
            ds_warm = generate_synthetic_dataset(config)
            measure_single_evaluation(ds_warm, enforce_safety_assertions=True)

        for _ in range(measured_runs):
            t0 = time.perf_counter_ns()
            ds = generate_synthetic_dataset(config)
            gen_times_ms.append(round((time.perf_counter_ns() - t0) / 1_000_000.0, 3))
            dataset_hash = ds.dataset_hash
            scenario_meta = ds.scenario_metadata
            measurements.append(measure_single_evaluation(ds, enforce_safety_assertions=True))

        timing_keys = list(measurements[0].timings_ms.keys())
        timings_summary: dict[str, dict[str, float]] = {
            "dataset_generation_ms": _aggregate_series(gen_times_ms),
        }
        for k in timing_keys:
            timings_summary[k] = _aggregate_series([m.timings_ms[k] for m in measurements])

        total_incl_gen = [
            round(g + m.timings_ms["total_evaluation_ms"], 3)
            for g, m in zip(gen_times_ms, measurements)
        ]
        timings_summary["total_including_generation_ms"] = _aggregate_series(total_incl_gen)

        throughput_summary: dict[str, dict[str, float]] = {
            k: _aggregate_series([m.throughput_rows_per_sec[k] for m in measurements])
            for k in measurements[0].throughput_rows_per_sec
        }
        last = measurements[-1]
    else:
        timings_summary = {}
        throughput_summary = {}

    if include_memory_profile:
        memory_stats, mem_measurement, mem_ds = _profile_peak_memory_detailed(config)
        if not include_timing_runs:
            last = mem_measurement
            dataset_hash = mem_ds.dataset_hash
            scenario_meta = mem_ds.scenario_metadata
    else:
        memory_stats = _disabled_memory_profile()

    return {
        "preset": config.preset,
        "size": config.size,
        "seed": config.seed,
        "dataset_hash": dataset_hash,
        "generator_version": GENERATOR_VERSION,
        "config": asdict(config),
        "fuzzy_backend": last.fuzzy_backend,
        "timing_runs_executed": include_timing_runs,
        "memory_profile_enabled": include_memory_profile,
        "warmup_runs": warmup_runs if include_timing_runs else 0,
        "measured_runs": measured_runs if include_timing_runs else 0,
        "timings_ms": timings_summary,
        "throughput_rows_per_sec": throughput_summary,
        "peak_memory": memory_stats,
        "deterministic_counters": last.deterministic_counters,
        "candidate_pool_stats": last.candidate_pool_stats,
        "ai_stats": last.ai_stats,
        "status_counts": last.status_counts,
        "scenario_metadata": scenario_meta,
        "safety": last.safety,
    }


def run_scale_benchmark(
    *,
    sizes: Iterable[int] = (100, 1000, 10000),
    presets: Iterable[DifficultyPresetLiteral] = (
        "clean",
        "realistic_noisy",
        "adversarial_traps",
        "skewed_scale",
    ),
    seed: int = 42,
    warmup_runs: int = 1,
    measured_runs: int = 3,
    include_memory_profile: bool = True,
    include_timing_runs: bool = True,
) -> dict[str, Any]:
    """Execute the Phase 6D.3 scale matrix across dataset sizes and presets."""
    if not include_timing_runs and not include_memory_profile:
        raise ValueError("At least one of include_timing_runs or include_memory_profile must be True")

    results: list[dict[str, Any]] = []
    for size in sizes:
        for preset in presets:
            cfg = build_benchmark_config(seed=seed, preset=preset, size=int(size))
            entry = run_scale_matrix_entry(
                cfg,
                warmup_runs=warmup_runs,
                measured_runs=measured_runs,
                include_memory_profile=include_memory_profile,
                include_timing_runs=include_timing_runs,
            )
            results.append(entry)

    return {
        "benchmark_type": "scale_matrix",
        "seed": seed,
        "fuzzy_backend": "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
        "rapidfuzz_available": RAPIDFUZZ_AVAILABLE,
        "timing_runs_executed": include_timing_runs,
        "memory_profile_enabled": include_memory_profile,
        "warmup_runs": warmup_runs if include_timing_runs else 0,
        "measured_runs": measured_runs if include_timing_runs else 0,
        "memory_measurement_semantics": MEMORY_MEASUREMENT_SEMANTICS,
        "entries": results,
    }


def generate_common_amount_stress_dataset(
    *,
    per_bucket_size: int = 50,
    seed: int = 42,
    currency: str = "USD",
) -> SyntheticBenchmarkDataset:
    """Build a dedicated high-skew stress dataset across $18.50, $25, $50, $100, $250, $500.

    Every transaction within each `(amount, direction)` bucket sits inside an overlapping
    3-day date window (`2025-06-10` .. `2025-06-12`), forcing full O(B_bucket * L_bucket)
    pair comparisons within each common-amount bucket.
    """
    if per_bucket_size < 4:
        raise ValueError("per_bucket_size must be >= 4")

    rng = random.Random(seed)
    base_date = date(2025, 6, 12)
    banks: list[BankCandidateInput] = []
    ledgers: list[LedgerCandidateInput] = []
    ai_ledgers: list[AILedgerCandidateInput] = []
    rejected_pairs: set[tuple[str, str]] = set()

    expected_det_auto: dict[str, str] = {}
    expected_det_review_unique: dict[str, str] = {}
    expected_stage4_extended_unique: dict[str, str] = {}
    expected_review_ambiguous: dict[str, set[str]] = {}
    expected_competing_groups: dict[str, tuple[set[str], set[str]]] = {}
    expected_unmatched: set[str] = set()
    row_archetypes: dict[str, str] = {}
    currency_blocked_banks: set[str] = set()

    b_seq = 0
    l_seq = 0
    acct = "Chase ****1001"

    for bucket_idx, (amt, direction) in enumerate(STRESS_COMMON_AMOUNTS):
        for i in range(per_bucket_size):
            b_seq += 1
            l_seq += 1
            bid = f"sb_{b_seq:05d}"
            lid = f"sl_{l_seq:05d}"
            day_offset = i % 3
            tx_date = base_date - timedelta(days=day_offset)

            if i == per_bucket_size - 1:
                # 1 currency-mismatch trap per common-amount bucket
                inv = f"STR-FX-{bucket_idx}-{i}"
                banks.append(
                    BankCandidateInput(
                        id=bid,
                        account_identifier=acct,
                        external_tx_id=None,
                        tx_date=tx_date,
                        description_raw=f"FX TRAP {inv}",
                        description_normalized=normalize_text(f"FX TRAP {inv}"),
                        amount=amt,
                        direction=direction,
                        reference_number=inv,
                        currency=currency,
                    )
                )
                ledgers.append(
                    LedgerCandidateInput(
                        id=lid,
                        account_identifier=acct,
                        entry_identifier=f"LED-{lid}",
                        invoice_reference=inv,
                        counterparty_name="FX Trap Vendor",
                        counterparty_normalized=normalize_text("FX Trap Vendor"),
                        tx_date=tx_date,
                        amount=amt,
                        direction=direction,
                        currency="EUR" if currency != "EUR" else "INR",
                    )
                )
                ai_ledgers.append(
                    AILedgerCandidateInput(
                        id=lid,
                        account_identifier=acct,
                        entry_identifier=f"LED-{lid}",
                        invoice_reference=inv,
                        counterparty_name="FX Trap Vendor",
                        counterparty_normalized=normalize_text("FX Trap Vendor"),
                        tx_date=tx_date,
                        amount=amt,
                        direction=direction,
                        currency="EUR" if currency != "EUR" else "INR",
                        description="FX Trap Vendor",
                        is_reconciled=False,
                    )
                )
                row_archetypes[bid] = "stress_currency_trap"
                currency_blocked_banks.add(bid)
                expected_unmatched.add(bid)
            elif i < max(1, per_bucket_size // 3):
                # Stage 1 exact reference + distinct invoice token inside dense common bucket
                cp, bdesc = _STRESS_MERCHANTS[i % len(_STRESS_MERCHANTS)]
                inv = f"STRINV-{bucket_idx}-{i:04d}"
                banks.append(
                    BankCandidateInput(
                        id=bid,
                        account_identifier=acct,
                        external_tx_id=f"STX-{bucket_idx}-{i:04d}",
                        tx_date=tx_date,
                        description_raw=f"{bdesc} {inv}",
                        description_normalized=normalize_text(f"{bdesc} {inv}"),
                        amount=amt,
                        direction=direction,
                        reference_number=inv,
                        currency=currency,
                    )
                )
                ledgers.append(
                    LedgerCandidateInput(
                        id=lid,
                        account_identifier=acct,
                        entry_identifier=f"STX-{bucket_idx}-{i:04d}",
                        invoice_reference=inv,
                        counterparty_name=cp,
                        counterparty_normalized=normalize_text(cp),
                        tx_date=tx_date,
                        amount=amt,
                        direction=direction,
                        currency=currency,
                    )
                )
                ai_ledgers.append(
                    AILedgerCandidateInput(
                        id=lid,
                        account_identifier=acct,
                        entry_identifier=f"STX-{bucket_idx}-{i:04d}",
                        invoice_reference=inv,
                        counterparty_name=cp,
                        counterparty_normalized=normalize_text(cp),
                        tx_date=tx_date,
                        amount=amt,
                        direction=direction,
                        currency=currency,
                        description=cp,
                        is_reconciled=False,
                    )
                )
                row_archetypes[bid] = "stress_stage1_exact"
                expected_det_auto[bid] = lid
            else:
                # Overlapping-date generic common-amount collisions with NO refs (unresolved review candidates)
                cp_variant = f"Common Vendor Group {i % 5}"
                banks.append(
                    BankCandidateInput(
                        id=bid,
                        account_identifier=acct,
                        external_tx_id=None,
                        tx_date=tx_date,
                        description_raw=f"POS COMMON CHARGE {cp_variant.upper()}",
                        description_normalized=normalize_text(
                            f"POS COMMON CHARGE {cp_variant.upper()}"
                        ),
                        amount=amt,
                        direction=direction,
                        reference_number=None,
                        currency=currency,
                    )
                )
                ledgers.append(
                    LedgerCandidateInput(
                        id=lid,
                        account_identifier=acct,
                        entry_identifier=f"LED-{lid}",
                        invoice_reference=None,
                        counterparty_name=cp_variant,
                        counterparty_normalized=normalize_text(cp_variant),
                        tx_date=tx_date,
                        amount=amt,
                        direction=direction,
                        currency=currency,
                    )
                )
                ai_ledgers.append(
                    AILedgerCandidateInput(
                        id=lid,
                        account_identifier=acct,
                        entry_identifier=f"LED-{lid}",
                        invoice_reference=None,
                        counterparty_name=cp_variant,
                        counterparty_normalized=normalize_text(cp_variant),
                        tx_date=tx_date,
                        amount=amt,
                        direction=direction,
                        currency=currency,
                        description=cp_variant,
                        is_reconciled=False,
                    )
                )
                row_archetypes[bid] = "stress_overlapping_collision"
                # Group collisions under ambiguous review so candidate retrieval checks overlapping matches
                expected_review_ambiguous[bid] = {lid}

    total_banks = len(banks)
    cfg = BenchmarkConfig(
        seed=seed,
        size=max(20, total_banks),
        preset="skewed_scale",
    )
    payload_bytes = json.dumps(
        {
            "per_bucket_size": per_bucket_size,
            "seed": seed,
            "banks": len(banks),
            "ledgers": len(ledgers),
        },
        sort_keys=True,
    ).encode("utf-8")
    ds_hash = hashlib.sha256(payload_bytes).hexdigest()

    return SyntheticBenchmarkDataset(
        generator_version=f"{GENERATOR_VERSION}-common-stress",
        config=cfg,
        dataset_hash=ds_hash,
        banks=banks,
        ledgers=ledgers,
        ai_ledger_candidates=ai_ledgers,
        rejected_pairs=rejected_pairs,
        expected_det_auto=expected_det_auto,
        expected_det_review_unique=expected_det_review_unique,
        expected_stage4_extended_unique=expected_stage4_extended_unique,
        expected_review_ambiguous=expected_review_ambiguous,
        expected_competing_groups=expected_competing_groups,
        expected_unmatched=expected_unmatched,
        row_archetypes=row_archetypes,
        stage4_truncated_pool_banks=set(),
        currency_blocked_banks=currency_blocked_banks,
        duplicate_import_banks=set(),
        overlapping_export_banks=set(),
        partial_payment_banks=set(),
        split_settlement_trap_banks=set(),
        scenario_metadata={
            "per_bucket_size": per_bucket_size,
            "bucket_count": len(STRESS_COMMON_AMOUNTS),
            "common_amounts": [str(a) for a, _ in STRESS_COMMON_AMOUNTS],
            "bank_rows_total": len(banks),
            "ledger_rows_total": len(ledgers),
        },
    )


def run_common_amount_stress_benchmark(
    *,
    per_bucket_sizes: Iterable[int] = (10, 25, 50, 100, 150),
    seed: int = 42,
    warmup_runs: int = 1,
    measured_runs: int = 3,
    include_memory_profile: bool = True,
    include_timing_runs: bool = True,
) -> dict[str, Any]:
    """Measure O(B_bucket * L_bucket) growth across dense common-amount buckets."""
    if not include_timing_runs and not include_memory_profile:
        raise ValueError("At least one of include_timing_runs or include_memory_profile must be True")
    if include_timing_runs and measured_runs < 1:
        raise ValueError("measured_runs must be >= 1 when include_timing_runs is True")

    sweep_rows: list[dict[str, Any]] = []
    for b_size in per_bucket_sizes:
        b_int = int(b_size)
        if include_timing_runs:
            ds = generate_common_amount_stress_dataset(per_bucket_size=b_int, seed=seed)
            for _ in range(warmup_runs):
                measure_single_evaluation(ds, enforce_safety_assertions=True)

            runs = [
                measure_single_evaluation(ds, enforce_safety_assertions=True)
                for _ in range(measured_runs)
            ]
            timings_summary = {
                k: _aggregate_series([r.timings_ms[k] for r in runs])
                for k in runs[0].timings_ms
            }
            last = runs[-1]
            placeholder_cfg = ds.config
        else:
            timings_summary = {}
            placeholder_cfg = BenchmarkConfig(
                seed=seed,
                size=max(20, len(STRESS_COMMON_AMOUNTS) * b_int),
                preset="skewed_scale",
            )

        if include_memory_profile:
            mem, mem_last, mem_ds = _profile_peak_memory_detailed(
                placeholder_cfg,
                dataset_builder=lambda _c, s=b_int: generate_common_amount_stress_dataset(
                    per_bucket_size=s, seed=seed
                ),
            )
            if not include_timing_runs:
                ds = mem_ds
                last = mem_last
        else:
            mem = _disabled_memory_profile()

        theoretical_b_l = len(STRESS_COMMON_AMOUNTS) * b_int * b_int
        sweep_rows.append(
            {
                "per_bucket_size": b_int,
                "total_bank_rows": len(ds.banks),
                "total_ledger_rows": len(ds.ledgers),
                "bucket_count": len(STRESS_COMMON_AMOUNTS),
                "theoretical_sum_b_times_l": theoretical_b_l,
                "bucket_pairs_scanned": last.deterministic_counters["bucket_pairs_scanned"],
                "fuzzy_similarity_calls": last.deterministic_counters["fuzzy_similarity_calls"],
                "fuzzy_non_trivial_kernel_calls": last.deterministic_counters[
                    "fuzzy_non_trivial_kernel_calls"
                ],
                "max_bucket_size": last.deterministic_counters["max_bucket_size"],
                "timing_runs_executed": include_timing_runs,
                "memory_profile_enabled": include_memory_profile,
                "timings_ms": timings_summary,
                "candidate_pool_stats": last.candidate_pool_stats,
                "ai_stats": last.ai_stats,
                "status_counts": last.status_counts,
                "peak_memory": mem,
                "safety": last.safety,
            }
        )

    # Compute empirical growth ratios relative to first sweep step
    if len(sweep_rows) >= 2:
        base = sweep_rows[0]
        base_pairs = max(1, base["bucket_pairs_scanned"])
        base_det_ms = (
            max(0.001, base["timings_ms"]["deterministic_matching_total_ms"]["median"])
            if include_timing_runs
            else None
        )
        for row in sweep_rows:
            pair_ratio = round(row["bucket_pairs_scanned"] / base_pairs, 3)
            if include_timing_runs and base_det_ms is not None:
                det_med = row["timings_ms"]["deterministic_matching_total_ms"]["median"]
                time_ratio: float | None = round(det_med / base_det_ms, 3)
                per_pair_us: float | None = round(
                    (det_med * 1000.0) / max(1, row["bucket_pairs_scanned"]),
                    4,
                )
            else:
                time_ratio = None
                per_pair_us = None

            row["growth_vs_baseline"] = {
                "bucket_size_ratio": round(row["per_bucket_size"] / base["per_bucket_size"], 3),
                "pair_scan_ratio": pair_ratio,
                "det_time_ratio": time_ratio,
                "time_per_scanned_pair_us": per_pair_us,
            }

    return {
        "benchmark_type": "common_amount_stress",
        "common_amounts": [str(a) for a, _ in STRESS_COMMON_AMOUNTS],
        "seed": seed,
        "fuzzy_backend": "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
        "timing_runs_executed": include_timing_runs,
        "memory_profile_enabled": include_memory_profile,
        "warmup_runs": warmup_runs if include_timing_runs else 0,
        "measured_runs": measured_runs if include_timing_runs else 0,
        "memory_measurement_semantics": MEMORY_MEASUREMENT_SEMANTICS,
        "rows": sweep_rows,
    }


def run_rapidfuzz_comparison(
    *,
    preset: DifficultyPresetLiteral = "realistic_noisy",
    size: int = 100,
    seed: int = 42,
) -> dict[str, Any]:
    """Compare RapidFuzz C-extension backend vs stdlib_fallback if rapidfuzz is installed.

    Never fabricates RapidFuzz scores or timings when `rapidfuzz` is unavailable.
    """
    if not RAPIDFUZZ_AVAILABLE:
        return {
            "executed": False,
            "rapidfuzz_available": False,
            "active_backend": "stdlib_fallback",
            "reason": (
                "rapidfuzz package is not installed in this environment; "
                "RapidFuzz vs stdlib comparison cannot be executed without fabricating results."
            ),
        }

    from app.services import matching_engine as me  # local import for eval-only backend toggle

    cfg = build_benchmark_config(seed=seed, preset=preset, size=size)
    ds = generate_synthetic_dataset(cfg)

    rapidfuzz_res = run_deterministic_matching(
        ds.banks,
        ds.ledgers,
        rejected_pairs=ds.rejected_pairs,
        include_performance_telemetry=True,
    )

    orig_fuzz = me._rapidfuzz_fuzz
    orig_avail = me.RAPIDFUZZ_AVAILABLE
    try:
        me._rapidfuzz_fuzz = None
        me.RAPIDFUZZ_AVAILABLE = False
        stdlib_res = run_deterministic_matching(
            ds.banks,
            ds.ledgers,
            rejected_pairs=ds.rejected_pairs,
            include_performance_telemetry=True,
        )
    finally:
        me._rapidfuzz_fuzz = orig_fuzz
        me.RAPIDFUZZ_AVAILABLE = orig_avail

    rf_by_bank = {d.bank_line_id: d for d in rapidfuzz_res.decisions}
    st_by_bank = {d.bank_line_id: d for d in stdlib_res.decisions}

    status_diffs = 0
    ledger_diffs = 0
    score_deltas: list[float] = []
    for bid, rf_dec in rf_by_bank.items():
        st_dec = st_by_bank[bid]
        if rf_dec.status != st_dec.status:
            status_diffs += 1
        if rf_dec.ledger_entry_id != st_dec.ledger_entry_id:
            ledger_diffs += 1
        score_deltas.append(abs(float(rf_dec.confidence_score) - float(st_dec.confidence_score)))

    assert rapidfuzz_res.performance_telemetry is not None
    assert stdlib_res.performance_telemetry is not None
    rf_ms = rapidfuzz_res.performance_telemetry.total_engine_ms
    st_ms = stdlib_res.performance_telemetry.total_engine_ms

    return {
        "executed": True,
        "rapidfuzz_available": True,
        "preset": preset,
        "size": size,
        "seed": seed,
        "rapidfuzz_total_ms": rf_ms,
        "stdlib_total_ms": st_ms,
        "speedup_ratio": round(st_ms / rf_ms, 2) if rf_ms > 0 else None,
        "status_differences": status_diffs,
        "selected_ledger_differences": ledger_diffs,
        "max_confidence_score_delta": round(max(score_deltas), 2) if score_deltas else 0.0,
        "rapidfuzz_status_counts": {
            "auto_matched": rapidfuzz_res.auto_matched_count,
            "needs_review": rapidfuzz_res.review_count,
            "unmatched": rapidfuzz_res.unmatched_count,
        },
        "stdlib_status_counts": {
            "auto_matched": stdlib_res.auto_matched_count,
            "needs_review": stdlib_res.review_count,
            "unmatched": stdlib_res.unmatched_count,
        },
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run ReconcileIQ Phase 6D.3 scale & stress suite.")
    parser.add_argument(
        "--mode",
        choices=("scale", "stress", "rapidfuzz", "all"),
        default="all",
    )
    parser.add_argument(
        "--sizes",
        default="100,1000,10000",
        help="Comma-separated bank row counts for scale matrix",
    )
    parser.add_argument(
        "--presets",
        default="clean,realistic_noisy,adversarial_traps,skewed_scale",
        help="Comma-separated presets for scale matrix",
    )
    parser.add_argument(
        "--stress-buckets",
        default="10,25,50,100,150",
        help="Comma-separated per-bucket counts for common-amount stress",
    )
    parser.add_argument("--warmup-runs", type=int, default=1)
    parser.add_argument("--measured-runs", type=int, default=3)
    parser.add_argument("--seed", type=int, default=42)

    mem_group = parser.add_mutually_exclusive_group()
    mem_group.add_argument(
        "--memory-profile",
        dest="memory_profile",
        action="store_true",
        help=(
            "Run a dedicated tracemalloc peak-memory pass separately from ordinary "
            "timing runs (~5x-6x runtime overhead on large stdlib_fallback runs)."
        ),
    )
    mem_group.add_argument(
        "--no-memory-profile",
        dest="memory_profile",
        action="store_false",
        help=(
            "Timing-only mode (default): do not invoke tracemalloc so ordinary "
            "timing runs incur zero allocation-tracing overhead."
        ),
    )
    parser.add_argument(
        "--memory-only",
        action="store_true",
        help=(
            "Run only the separate tracemalloc peak-memory pass without warmup or "
            "measured timing runs (cannot be combined with --no-memory-profile)."
        ),
    )
    parser.set_defaults(memory_profile=None)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.memory_only and args.memory_profile is False:
        parser.error("--memory-only cannot be combined with --no-memory-profile")

    include_memory_profile = True if args.memory_only else bool(args.memory_profile)
    include_timing_runs = not args.memory_only

    out: dict[str, Any] = {}
    if args.mode in ("scale", "all"):
        sizes = [int(x.strip()) for x in args.sizes.split(",") if x.strip()]
        presets: list[DifficultyPresetLiteral] = [
            p.strip()  # type: ignore[misc]
            for p in args.presets.split(",")
            if p.strip()
        ]
        out["scale_matrix"] = run_scale_benchmark(
            sizes=sizes,
            presets=presets,
            seed=args.seed,
            warmup_runs=args.warmup_runs,
            measured_runs=args.measured_runs,
            include_memory_profile=include_memory_profile,
            include_timing_runs=include_timing_runs,
        )
    if args.mode in ("stress", "all"):
        buckets = [int(x.strip()) for x in args.stress_buckets.split(",") if x.strip()]
        out["common_amount_stress"] = run_common_amount_stress_benchmark(
            per_bucket_sizes=buckets,
            seed=args.seed,
            warmup_runs=args.warmup_runs,
            measured_runs=args.measured_runs,
            include_memory_profile=include_memory_profile,
            include_timing_runs=include_timing_runs,
        )
    if args.mode in ("rapidfuzz", "all"):
        out["rapidfuzz_comparison"] = run_rapidfuzz_comparison(seed=args.seed)

    print(json.dumps(out, indent=2, sort_keys=True))


if __name__ == "__main__":  # pragma: no cover
    main()
