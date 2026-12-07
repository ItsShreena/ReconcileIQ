"""End-to-end pure-Python Stage 1-4 synthetic benchmark runner & reporter (Phase 6D.2).

Exercises ReconcileIQ's actual production decision functions in sequence:
  1. Generate seeded dataset & ground truth (`generate_synthetic_dataset`)
  2. Execute deterministic Stages 1-3 (`run_deterministic_matching` with observability)
  3. Identify unresolved bank lines (`needs_review` / `unmatched`)
  4. Apply Stage 4 currency, stream, amount, direction, rejected, and identifier pre-gates
     (`prepare_ai_candidates_for_bank_line`)
  5. Build minimal payload (`build_minimal_ai_request_payload`, max 5 candidates)
  6. Invoke deterministic mock AI adapter (`DeterministicMockGeminiClient`)
  7. Validate AI output against candidate allowlist (`validate_ai_raw_response`)
  8. Score & downgrade ambiguity/uncertainty (`evaluate_ai_suggestion`)
  9. Downgrade competing AI ledger claims (`resolve_competing_ai_ledger_suggestions`)
 10. Compute Five-Pillar metrics and assert zero safety violations (`evaluate_end_to_end_benchmark`)

Pure-Python Evaluation Boundary:
- Executes in-memory without PostgreSQL, Redis, Celery, or live Gemini API calls.
- Persistence-level behaviors (row locks `SELECT ... FOR UPDATE`, Celery retry redelivery,
  `ai_suggestion_logs` idempotent upserts, and DB constraint checks) are outside this
  in-memory harness and covered separately by Phase 5/6A/6B DB integration suites.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from typing import Any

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
    MatchingConfig,
    run_deterministic_matching,
)
from tests.benchmark.ai_mock import DeterministicMockGeminiClient
from tests.benchmark.datasets import (
    BenchmarkConfig,
    SyntheticBenchmarkDataset,
    generate_synthetic_dataset,
)
from tests.benchmark.metrics import (
    AIOutcomeCategoryLiteral,
    FinalStatusLiteral,
    Stage4RowTrace,
    evaluate_end_to_end_benchmark,
)


@dataclass(frozen=True)
class BenchmarkRunReport:
    metadata: dict[str, Any]
    pillars: dict[str, Any]
    timing_ms: dict[str, int]
    evaluation_boundary: dict[str, Any]

    def to_dict(self, *, include_timing: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "metadata": self.metadata,
            "pillars": self.pillars,
            "evaluation_boundary": self.evaluation_boundary,
        }
        if include_timing:
            payload["timing_ms"] = self.timing_ms
        return payload


def _compute_pre_truncation_stage4_ids(
    bank_input: AIBankInput,
    bounded_candidates: list[AILedgerCandidateInput],
    same_amount_dir_ai_ledgers: list[AILedgerCandidateInput],
    *,
    active_ledger_ids: set[str],
    rejected_pairs: set[tuple[str, str]],
    max_date_window_days: int,
) -> tuple[str, ...]:
    """Use production `prepare_ai_candidates_for_bank_line` to observe pre-cap eligible IDs when >5."""
    if len(bounded_candidates) < MAX_AI_CANDIDATES:
        return tuple(c.id for c in bounded_candidates)
    pre_ids: list[str] = []
    for entry in same_amount_dir_ai_ledgers:
        res = prepare_ai_candidates_for_bank_line(
            bank_input,
            [entry],
            active_ledger_ids=active_ledger_ids,
            rejected_pairs=rejected_pairs,
            max_date_window_days=max_date_window_days,
            max_candidates=1,
        )
        if res:
            pre_ids.append(entry.id)
    return tuple(pre_ids)


def run_end_to_end_benchmark(
    config: BenchmarkConfig,
    *,
    dataset: SyntheticBenchmarkDataset | None = None,
    mock_client: DeterministicMockGeminiClient | None = None,
    matching_config: MatchingConfig | None = None,
    ai_suggested_threshold: Decimal = Decimal("85.00"),
    ai_review_threshold: Decimal = Decimal("60.00"),
    enforce_safety_assertions: bool = True,
) -> BenchmarkRunReport:
    """Execute full Stages 1-4 synthetic evaluation and return structured report."""
    total_started = time.perf_counter()
    ds = dataset if dataset is not None else generate_synthetic_dataset(config)
    m_cfg = matching_config or MatchingConfig()
    client = mock_client or DeterministicMockGeminiClient(
        seed=ds.config.seed,
        preset=ds.config.preset,
    )

    # Step 2: Deterministic Stages 1-3
    det_result = run_deterministic_matching(
        ds.banks,
        ds.ledgers,
        config=m_cfg,
        rejected_pairs=ds.rejected_pairs,
        include_evaluation_observability=True,
    )

    s4_started = time.perf_counter()
    banks_by_id = {b.id: b for b in ds.banks}
    max_date_window = max(DEFAULT_AI_DATE_WINDOW_DAYS, m_cfg.date_window_days + 7)

    active_ledger_ids: set[str] = {
        d.ledger_entry_id
        for d in det_result.decisions
        if d.status == "auto_matched" and d.ledger_entry_id is not None
    }

    # Pre-index AI ledger candidates by (amount, direction) for fast pure-Python Stage 4 pre-gate calls
    # (mathematically equivalent to passing the full list since exact amount+direction is a hard gate).
    ai_ledger_buckets: dict[tuple[Decimal, str], list[AILedgerCandidateInput]] = {}
    for entry in ds.ai_ledger_candidates:
        ai_ledger_buckets.setdefault((entry.amount, entry.direction), []).append(entry)

    # Step 3-8: Stage 4 pre-gates, mock AI invocation, schema validation, backend scoring
    evaluated_ai_items: list[tuple[str, AIBankInput, list[str], str | None, AIAdvisoryDecision]] = []
    prelim_traces: dict[str, dict[str, Any]] = {}

    for det_dec in det_result.decisions:
        if det_dec.status == "auto_matched":
            continue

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
            rejected_pairs=ds.rejected_pairs,
            max_date_window_days=max_date_window,
            max_candidates=MAX_AI_CANDIDATES,
        )
        candidate_ids = [c.id for c in bounded_candidates]
        pre_trunc_ids = _compute_pre_truncation_stage4_ids(
            bank_input,
            bounded_candidates,
            same_amt_dir_pool,
            active_ledger_ids=active_ledger_ids,
            rejected_pairs=ds.rejected_pairs,
            max_date_window_days=max_date_window,
        )

        # Determine whether currency pre-gate blocked this row when candidates is empty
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
                    and (bank_input.id, l_cand.id) not in ds.rejected_pairs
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
            continue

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

    # Step 9: Resolve competing AI ledger suggestions across the full batch
    resolved_decisions, conflicted_ledger_ids = resolve_competing_ai_ledger_suggestions(
        [item[4] for item in evaluated_ai_items],
        ai_suggested_threshold=ai_suggested_threshold,
    )

    for (bank_id, bank_input, _, _, _), resolved_dec in zip(evaluated_ai_items, resolved_decisions):
        tr = prelim_traces[bank_id]
        tr["post_conflict_decision"] = resolved_dec
        # Mirror ai_reconciliation_service.py persistence semantics:
        # Only non-None selections in ('ai_suggested', 'needs_review') replace match target/status;
        # advisory NONE / weak picks below review threshold preserve deterministic fallback.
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
    stage4_duration_ms = int((time.perf_counter() - s4_started) * 1000)

    # Step 10: Five-Pillar metrics + Safety invariant assertions
    pillars = evaluate_end_to_end_benchmark(
        ds,
        det_result,
        stage4_traces,
        conflicted_ledger_ids,
        enforce_safety_assertions=enforce_safety_assertions,
    )
    total_duration_ms = int((time.perf_counter() - total_started) * 1000)

    det_stage_counts = {
        "stage_1_exact": sum(
            1 for d in det_result.decisions if d.status != "unmatched" and d.match_stage == "stage_1_exact"
        ),
        "stage_2_amount_date": sum(
            1 for d in det_result.decisions if d.status != "unmatched" and d.match_stage == "stage_2_amount_date"
        ),
        "stage_3_fuzzy": sum(
            1 for d in det_result.decisions if d.status != "unmatched" and d.match_stage == "stage_3_fuzzy"
        ),
        "unmatched": det_result.unmatched_count,
    }
    det_status_counts = {
        "auto_matched": det_result.auto_matched_count,
        "needs_review": det_result.review_count,
        "unmatched": det_result.unmatched_count,
    }

    p4 = pillars["pillar_4_stage4_ai"]
    metadata = {
        "seed": ds.config.seed,
        "generator_version": ds.generator_version,
        "dataset_hash": ds.dataset_hash,
        "preset": ds.config.preset,
        "dataset_size": ds.config.size,
        "config": asdict(ds.config),
        "currency_distribution": ds.config.currency_distribution,
        "fuzzy_backend": det_result.fuzzy_backend,
        "ai_model_identifier": client.model_name,
        "ai_prompt_version": AI_PROMPT_VERSION,
        "scenario_metadata": ds.scenario_metadata,
        "deterministic_stage_counts": det_stage_counts,
        "deterministic_status_counts": det_status_counts,
        "ai_invocation_counts": {
            "unresolved_eligible": p4["unresolved_eligible_count"],
            "ai_pre_gate_eligible": p4["ai_pre_gate_eligible_count"],
            "ai_invoked": p4["ai_invoked_count"],
            "currency_pre_gate_skipped": p4["currency_pre_gate_skipped_count"],
        },
        "ai_output_categories": p4["ai_output_categories"],
        "ai_error_categories": p4["ai_error_categories"],
        "synthetic_disclaimer": (
            "Synthetic benchmark metrics measure deterministic rule correctness, retrieval, "
            "mocked Stage 4 safety, and fault handling on controlled datasets. They do NOT "
            "represent real-world production accuracy."
        ),
    }

    timing_ms = {
        "deterministic_stages_1_to_3_ms": det_result.duration_ms,
        "stage_4_mock_pipeline_ms": stage4_duration_ms,
        "total_benchmark_ms": total_duration_ms,
    }

    evaluation_boundary = {
        "mode": "pure_python_in_memory",
        "mock_ai_used": True,
        "live_gemini_called": False,
        "rapidfuzz_available": RAPIDFUZZ_AVAILABLE,
        "unrepresented_persistence_behaviors": [
            "PostgreSQL SELECT ... FOR UPDATE lock ordering and cross-worker concurrency",
            "Celery retry scheduling and AISuggestionLog idempotent ON CONFLICT upserts",
            "Live Google Gemini API latency, token limits, and real-world semantic accuracy",
        ],
    }

    return BenchmarkRunReport(
        metadata=metadata,
        pillars=pillars,
        timing_ms=timing_ms,
        evaluation_boundary=evaluation_boundary,
    )


def to_deterministic_json(report: BenchmarkRunReport, *, include_timing: bool = False) -> str:
    """Serialize benchmark report deterministically (excluding volatile timing by default)."""
    return json.dumps(report.to_dict(include_timing=include_timing), indent=2, sort_keys=True)


def format_human_summary(report: BenchmarkRunReport) -> str:
    """Format a concise five-pillar human-readable benchmark report."""
    m = report.metadata
    p1 = report.pillars["pillar_1_automatic_matching"]
    p2 = report.pillars["pillar_2_candidate_retrieval"]
    p3 = report.pillars["pillar_3_review_and_unmatched"]
    p4 = report.pillars["pillar_4_stage4_ai"]
    p5 = report.pillars["pillar_5_safety"]

    lines = [
        f"ReconcileIQ Phase 6D.2 Synthetic Benchmark Summary ({m['preset']}, size={m['dataset_size']}, seed={m['seed']})",
        f"  Generator: {m['generator_version']} | Hash: {m['dataset_hash'][:16]}... | Fuzzy Backend: {m['fuzzy_backend']}",
        f"  Deterministic Statuses: {m['deterministic_status_counts']} | Stages: {m['deterministic_stage_counts']}",
        "  [Pillar 1 - Automatic Matching (Stages 1-3)]",
        f"    TP={p1['tp']} FP={p1['fp']} (wrong_target={p1['fp_wrong_target_auto_match']}, unexpected={p1['fp_unexpected_auto_match']}) FN={p1['fn']} TN={p1['tn']} (N={p1['population_n']})",
        f"    Precision={p1['precision']:.4f} | Recall(auto_eligible)={p1['recall_on_auto_eligible']:.4f} | Recall(all_unique)={p1['recall_on_all_unique_matchable']:.4f} | F1={p1['f1']:.4f} | Specificity={p1['specificity']:.4f}",
        "  [Pillar 2 - Candidate Retrieval]",
        f"    PreConsRecall={p2['pre_consumption_candidate_recall']:.4f} | PostFilterRecall={p2['post_filter_candidate_recall']:.4f} | Top5Recall={p2['top_five_candidate_recall']:.4f} | TopSelHit={p2['top_selection_hit_rate']:.4f}",
        f"    Unique 1-to-1: P={p2['unique_1to1_retrieval']['precision']:.4f} R={p2['unique_1to1_retrieval']['recall']:.4f} F1={p2['unique_1to1_retrieval']['f1']:.4f} | >5-Pool Top5Recall={p2['gt5_truncated_pool_metrics']['top_five_recall']:.4f}",
        f"    Ambiguous={p2['ambiguous_candidate_handling']['ambiguous_multi_ledger_safely_routed']}/{p2['ambiguous_candidate_handling']['ambiguous_multi_ledger_expected']} | CompetingGroups={p2['ambiguous_candidate_handling']['competing_multi_bank_groups_safely_routed']}/{p2['ambiguous_candidate_handling']['competing_multi_bank_groups_expected']}",
        "  [Pillar 3 - Review and Unmatched]",
        f"    DetReviewAcc={p3['correct_review_routing']['deterministic_review_routing_accuracy']:.4f} | E2EReviewAcc={p3['correct_review_routing']['end_to_end_review_routing_accuracy']:.4f} | AmbiguityAcc={p3['ambiguity_review_accuracy']:.4f} | TrapRejectRate={p3['unmatched_trap_rejection_rate']:.4f} | ReviewShare={p3['review_share']:.4f}",
        "  [Pillar 4 - Stage 4 AI (Mocked)]",
        f"    Unresolved={p4['unresolved_eligible_count']} | Invoked={p4['ai_invoked_count']} (rate={p4['ai_invocation_rate']:.4f}) | CurrencySkip={p4['currency_pre_gate_skipped_count']} (rate={p4['currency_pre_gate_skip_rate']:.4f})",
        f"    CandSelAcc={p4['candidate_selection_accuracy']:.4f} ({p4['candidate_selection_correct_count']}/{p4['candidate_selection_denominator']}) | NoneAcc={p4['none_response_accuracy']:.4f} ({p4['none_response_correct_count']}/{p4['none_response_denominator']}) | InvalidRejectRate={p4['invalid_output_rejection_rate']:.4f} | WrongInAllowlistRate={p4['wrong_in_allowlist_selection_rate']:.4f} | CompetingDowngradeRate={p4['competing_suggestion_downgrade_rate']:.4f}",
        f"    Final Outcomes: {p4['final_end_to_end_outcome_distribution']['counts']}",
        "  [Pillar 5 - Safety Invariants]",
        f"    1-to-1={p5['one_to_one_violations']} | Currency={p5['currency_safety_violations']} | Sign/Dir={p5['sign_direction_violations']} | RejectedPair={p5['rejected_pair_reproposal_violations']} | AIAutoConfirm={p5['ai_auto_confirmation_violations']}",
        f"  Timing: det={report.timing_ms['deterministic_stages_1_to_3_ms']}ms, stage4={report.timing_ms['stage_4_mock_pipeline_ms']}ms, total={report.timing_ms['total_benchmark_ms']}ms",
        f"  Note: {m['synthetic_disclaimer']}",
    ]
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    import argparse
    from tests.benchmark.datasets import build_benchmark_config

    parser = argparse.ArgumentParser(description="Run ReconcileIQ Phase 6D.2 synthetic benchmark.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--preset",
        choices=("clean", "realistic_noisy", "adversarial_traps", "skewed_scale"),
        default="realistic_noisy",
    )
    parser.add_argument("--size", choices=("small", "medium", "large"), default="small")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable deterministic JSON")
    parser.add_argument(
        "--include-timing",
        action="store_true",
        help="Include non-deterministic execution timing fields in JSON output",
    )
    args = parser.parse_args()

    cfg = build_benchmark_config(seed=args.seed, preset=args.preset, size=args.size)
    rep = run_end_to_end_benchmark(cfg)
    if args.json:
        print(json.dumps(rep.to_dict(include_timing=args.include_timing), indent=2, sort_keys=True))
    else:
        print(format_human_summary(rep))
