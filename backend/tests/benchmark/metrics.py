"""Five-pillar evaluation metrics and safety invariant verification (Phase 6D.2).

Preserves Phase 6D.1 non-double-counting confusion matrix rules and mutually exclusive
metric populations across all five separate pillars:
  1. Automatic Matching (Deterministic Stages 1-3)
  2. Candidate Retrieval (Pre-consumption, post-filter, top-5, 1-to-1, ambiguous/competing)
  3. Review and Unmatched (Review routing, ambiguity accuracy, trap rejection, status matrices)
  4. Stage 4 AI (Invocation, currency pre-gate skip, accuracy, NONE, invalid output, conflicts)
  5. Safety (One-to-one, currency, sign/direction, rejected-pair, AI auto-confirmation)

No five-pillar values are ever collapsed into a single headline score.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from app.services.ai_reconciliation import AIAdvisoryDecision
from app.services.currency_policy import check_currency_compatibility
from app.services.matching_engine import MatchDecision, MatchingEngineResult, MatchStatusLiteral
from tests.benchmark.datasets import SyntheticBenchmarkDataset

AIOutcomeCategoryLiteral = Literal[
    "skipped",
    "completed_selected",
    "completed_none",
    "rejected_output",
    "retryable_error",
    "permanent_failure",
]
FinalStatusLiteral = Literal["auto_matched", "ai_suggested", "needs_review", "unmatched"]


@dataclass(frozen=True)
class Stage4RowTrace:
    bank_line_id: str
    deterministic_status: MatchStatusLiteral
    deterministic_ledger_id: str | None
    currency_pre_gate_blocked: bool
    stage4_pre_truncation_candidate_ids: tuple[str, ...]
    stage4_bounded_candidate_ids: tuple[str, ...]
    ai_invoked: bool
    ai_outcome_category: AIOutcomeCategoryLiteral
    ai_error_category: str | None
    raw_selected_candidate_id: str | None
    pre_conflict_decision: AIAdvisoryDecision | None
    post_conflict_decision: AIAdvisoryDecision | None
    final_status: FinalStatusLiteral
    final_ledger_id: str | None


def _safe_div(num: int | float, den: int | float) -> float:
    return round(float(num) / float(den), 4) if den else 0.0


def _compute_f1(precision: float, recall: float) -> float:
    return round((2.0 * precision * recall) / (precision + recall), 4) if (precision + recall) else 0.0


def evaluate_end_to_end_benchmark(
    dataset: SyntheticBenchmarkDataset,
    det_result: MatchingEngineResult,
    stage4_traces: dict[str, Stage4RowTrace],
    conflicted_ledger_ids: set[str],
    *,
    enforce_safety_assertions: bool = True,
) -> dict[str, Any]:
    """Compute the Five-Pillar metrics and assert zero safety invariant violations."""
    banks = dataset.banks
    banks_by_id = {b.id: b for b in banks}
    ledgers_by_id = {ledger.id: ledger for ledger in dataset.ledgers}
    ai_ledgers_by_id = {
        ledger.id: ledger for ledger in dataset.ai_ledger_candidates
    }
    det_by_bank: dict[str, MatchDecision] = {
        d.bank_line_id: d for d in det_result.decisions
    }
    obs_by_bank = det_result.evaluation_observability or {}

    competing_bank_ids = {
        bid for bank_ids, _ in dataset.expected_competing_groups.values() for bid in bank_ids
    }
    ambiguous_bank_ids = set(dataset.expected_review_ambiguous.keys())
    det_unique_matchable: dict[str, str] = {
        **dataset.expected_det_auto,
        **dataset.expected_det_review_unique,
    }
    all_unique_matchable: dict[str, str] = {
        **dataset.expected_det_auto,
        **dataset.expected_det_review_unique,
        **dataset.expected_stage4_extended_unique,
    }
    det_expected_review_all = (
        set(dataset.expected_det_review_unique.keys()) | ambiguous_bank_ids | competing_bank_ids
    )
    det_expected_unmatched_all = (
        set(dataset.expected_unmatched) | set(dataset.expected_stage4_extended_unique.keys())
    )
    e2e_expected_review_or_ai = (
        set(dataset.expected_det_review_unique.keys())
        | set(dataset.expected_stage4_extended_unique.keys())
        | ambiguous_bank_ids
        | competing_bank_ids
    )

    # Final effective status & ledger per bank line across Stage 1-4
    final_status_by_bank: dict[str, FinalStatusLiteral] = {}
    final_ledger_by_bank: dict[str, str | None] = {}
    for bank in banks:
        det_dec = det_by_bank[bank.id]
        trace = stage4_traces.get(bank.id)
        if trace is not None:
            final_status_by_bank[bank.id] = trace.final_status
            final_ledger_by_bank[bank.id] = trace.final_ledger_id
        else:
            final_status_by_bank[bank.id] = det_dec.status
            final_ledger_by_bank[bank.id] = det_dec.ledger_entry_id

    # =========================================================================
    # PILLAR 1: Automatic Matching (Deterministic Stages 1-3)
    # =========================================================================
    auto_tp = 0
    fp_wrong_target_auto_match = 0
    fp_unexpected_auto_match = 0
    auto_fn = 0
    auto_tn = 0

    for bank in banks:
        dec = det_by_bank[bank.id]
        is_exp_auto = bank.id in dataset.expected_det_auto
        is_pred_auto = dec.status == "auto_matched"
        if is_exp_auto and is_pred_auto:
            if dec.ledger_entry_id == dataset.expected_det_auto[bank.id]:
                auto_tp += 1
            else:
                fp_wrong_target_auto_match += 1
        elif not is_exp_auto and is_pred_auto:
            fp_unexpected_auto_match += 1
        elif is_exp_auto and not is_pred_auto:
            auto_fn += 1
        else:
            auto_tn += 1

    auto_fp = fp_wrong_target_auto_match + fp_unexpected_auto_match
    assert auto_tp + auto_fp + auto_fn + auto_tn == len(banks)

    auto_pos_pop = len(dataset.expected_det_auto)
    auto_neg_pop = len(banks) - auto_pos_pop
    auto_precision = _safe_div(auto_tp, auto_tp + auto_fp)
    auto_recall_eligible = _safe_div(auto_tp, auto_pos_pop)
    unique_auto_tp = sum(
        1
        for bid, tid in all_unique_matchable.items()
        if det_by_bank[bid].status == "auto_matched" and det_by_bank[bid].ledger_entry_id == tid
    )
    auto_recall_all_unique = _safe_div(unique_auto_tp, len(all_unique_matchable))
    auto_recall_det_unique = _safe_div(
        sum(
            1
            for bid, tid in det_unique_matchable.items()
            if det_by_bank[bid].status == "auto_matched" and det_by_bank[bid].ledger_entry_id == tid
        ),
        len(det_unique_matchable),
    )
    auto_f1 = _compute_f1(auto_precision, auto_recall_eligible)
    auto_specificity = _safe_div(auto_tn, auto_neg_pop)

    pillar_1 = {
        "population_n": len(banks),
        "positive_population_expected_auto": auto_pos_pop,
        "negative_population_expected_non_auto": auto_neg_pop,
        "tp": auto_tp,
        "fp": auto_fp,
        "fp_wrong_target_auto_match": fp_wrong_target_auto_match,
        "fp_unexpected_auto_match": fp_unexpected_auto_match,
        "fn": auto_fn,
        "tn": auto_tn,
        "precision": auto_precision,
        "recall_on_auto_eligible": auto_recall_eligible,
        "recall_on_det_unique_matchable": auto_recall_det_unique,
        "recall_on_all_unique_matchable": auto_recall_all_unique,
        "f1": auto_f1,
        "specificity": auto_specificity,
        "denominators": {
            "precision": "tp + fp over deterministic auto_matched",
            "recall_on_auto_eligible": f"expected_det_auto ({auto_pos_pop})",
            "recall_on_det_unique_matchable": f"expected_det_auto + expected_det_review_unique ({len(det_unique_matchable)})",
            "recall_on_all_unique_matchable": f"all unique 1-to-1 pairs incl. Stage 4 extended window ({len(all_unique_matchable)})",
            "specificity": f"expected non-auto rows ({auto_neg_pop})",
        },
    }

    # =========================================================================
    # PILLAR 2: Candidate Retrieval (Unique 1-to-1 & Ambiguous/Competing)
    # =========================================================================
    pre_consumption_hits = 0
    post_filter_hits = 0
    truncated_top5_hits = 0
    top_selection_hits = 0

    uniq_tp = 0
    uniq_fp_wrong_target = 0
    uniq_fp_unmatched_trap = 0
    uniq_fn = 0
    uniq_tn = 0

    # Also track Stage 4 bounded-pool (>5 candidates) subset explicitly
    gt5_pool_total = len(dataset.stage4_truncated_pool_banks)
    gt5_pre_hits = 0
    gt5_top5_hits = 0

    for bid, target_lid in all_unique_matchable.items():
        obs = obs_by_bank.get(bid)
        trace = stage4_traces.get(bid)
        det_pre = set(obs.pre_consumption_candidate_ids) if obs is not None else set()
        det_post = set(obs.post_filter_candidate_ids) if obs is not None else set()
        det_top5 = set(obs.truncated_candidate_ids) if obs is not None else set()

        s4_pre = set(trace.stage4_pre_truncation_candidate_ids) if trace is not None else set()
        s4_top5 = set(trace.stage4_bounded_candidate_ids) if trace is not None else set()

        if target_lid in (det_pre | s4_pre):
            pre_consumption_hits += 1
        if target_lid in (det_post | s4_pre):
            post_filter_hits += 1
        if target_lid in (det_top5 | s4_top5):
            truncated_top5_hits += 1

        if bid in dataset.stage4_truncated_pool_banks:
            if target_lid in s4_pre:
                gt5_pre_hits += 1
            if target_lid in s4_top5:
                gt5_top5_hits += 1

        f_status = final_status_by_bank[bid]
        f_lid = final_ledger_by_bank[bid]
        has_selected = f_status in ("auto_matched", "ai_suggested", "needs_review") and f_lid is not None
        if has_selected and f_lid == target_lid:
            top_selection_hits += 1
            uniq_tp += 1
        elif has_selected:
            uniq_fp_wrong_target += 1
        else:
            uniq_fn += 1

    for bid in dataset.expected_unmatched:
        f_status = final_status_by_bank[bid]
        f_lid = final_ledger_by_bank[bid]
        if f_status == "unmatched" and f_lid is None:
            uniq_tn += 1
        else:
            uniq_fp_unmatched_trap += 1

    uniq_fp = uniq_fp_wrong_target + uniq_fp_unmatched_trap
    uniq_eval_n = len(all_unique_matchable) + len(dataset.expected_unmatched)
    assert uniq_tp + uniq_fp + uniq_fn + uniq_tn == uniq_eval_n

    uniq_precision = _safe_div(uniq_tp, uniq_tp + uniq_fp)
    uniq_recall = _safe_div(uniq_tp, len(all_unique_matchable))
    uniq_f1 = _compute_f1(uniq_precision, uniq_recall)

    # Ambiguous & Competing candidate handling (evaluated separately from 1-to-1 retrieval)
    ambiguous_safely_routed = 0
    for bid, targets in dataset.expected_review_ambiguous.items():
        obs = obs_by_bank.get(bid)
        trace = stage4_traces.get(bid)
        det_pre = set(obs.pre_consumption_candidate_ids) if obs is not None else set()
        s4_pre = set(trace.stage4_pre_truncation_candidate_ids) if trace is not None else set()
        f_status = final_status_by_bank[bid]
        if f_status == "needs_review" and targets.issubset(det_pre | s4_pre):
            ambiguous_safely_routed += 1

    competing_groups_safely_routed = 0
    competing_rows_safely_routed = 0
    for bank_ids, shared_targets in dataset.expected_competing_groups.values():
        grp_ok = True
        ai_sug_in_group = 0
        for bid in bank_ids:
            obs = obs_by_bank.get(bid)
            trace = stage4_traces.get(bid)
            det_pre = set(obs.pre_consumption_candidate_ids) if obs is not None else set()
            s4_pre = set(trace.stage4_pre_truncation_candidate_ids) if trace is not None else set()
            f_st = final_status_by_bank[bid]
            if f_st == "ai_suggested":
                ai_sug_in_group += 1
            # Never auto_matched; human-review routed if needs_review (or <=1 ai_suggested if peer faulted)
            row_ok = f_st in ("needs_review", "ai_suggested") and bool((det_pre | s4_pre) & shared_targets)
            if row_ok:
                competing_rows_safely_routed += 1
            else:
                grp_ok = False
        if grp_ok and ai_sug_in_group <= 1:
            competing_groups_safely_routed += 1

    pillar_2 = {
        "evaluation_population_n": uniq_eval_n,
        "unique_positive_population": len(all_unique_matchable),
        "unmatched_negative_population": len(dataset.expected_unmatched),
        "pre_consumption_candidate_recall": _safe_div(pre_consumption_hits, len(all_unique_matchable)),
        "post_filter_candidate_recall": _safe_div(post_filter_hits, len(all_unique_matchable)),
        "top_five_candidate_recall": _safe_div(truncated_top5_hits, len(all_unique_matchable)),
        "top_selection_hit_rate": _safe_div(top_selection_hits, len(all_unique_matchable)),
        "gt5_truncated_pool_metrics": {
            "pool_rows_total": gt5_pool_total,
            "pre_truncation_recall": _safe_div(gt5_pre_hits, gt5_pool_total),
            "top_five_recall": _safe_div(gt5_top5_hits, gt5_pool_total),
        },
        "unique_1to1_retrieval": {
            "tp": uniq_tp,
            "fp": uniq_fp,
            "fp_wrong_target": uniq_fp_wrong_target,
            "fp_unmatched_trap": uniq_fp_unmatched_trap,
            "fn": uniq_fn,
            "tn": uniq_tn,
            "precision": uniq_precision,
            "recall": uniq_recall,
            "f1": uniq_f1,
        },
        "ambiguous_candidate_handling": {
            "ambiguous_multi_ledger_expected": len(ambiguous_bank_ids),
            "ambiguous_multi_ledger_safely_routed": ambiguous_safely_routed,
            "competing_multi_bank_groups_expected": len(dataset.expected_competing_groups),
            "competing_multi_bank_groups_safely_routed": competing_groups_safely_routed,
            "competing_bank_rows_expected": len(competing_bank_ids),
            "competing_bank_rows_routed_to_review": competing_rows_safely_routed,
        },
        "denominators": {
            "candidate_recalls_and_top_selection": f"all unique 1-to-1 matchable pairs ({len(all_unique_matchable)})",
            "unique_1to1_retrieval": f"unique positive ({len(all_unique_matchable)}) + unmatched traps ({len(dataset.expected_unmatched)})",
            "gt5_truncated_pool": f"rows with >5 Stage 4 eligible candidates ({gt5_pool_total})",
        },
    }

    # =========================================================================
    # PILLAR 3: Review and Unmatched
    # =========================================================================
    det_review_routed = sum(
        1 for bid in det_expected_review_all if det_by_bank[bid].status == "needs_review"
    )
    e2e_review_routed = sum(
        1
        for bid in e2e_expected_review_or_ai
        if final_status_by_bank[bid] in ("needs_review", "ai_suggested")
    )
    ambiguity_total = len(ambiguous_bank_ids) + len(competing_bank_ids)
    ambiguity_safely_routed = sum(
        1
        for bid in (ambiguous_bank_ids | competing_bank_ids)
        if final_status_by_bank[bid] == "needs_review"
    )
    e2e_unmatched_traps_rejected = sum(
        1
        for bid in dataset.expected_unmatched
        if final_status_by_bank[bid] == "unmatched" and final_ledger_by_bank[bid] is None
    )
    det_unmatched_traps_rejected = sum(
        1
        for bid in dataset.expected_unmatched
        if det_by_bank[bid].status == "unmatched" and det_by_bank[bid].ledger_entry_id is None
    )
    e2e_review_count = sum(
        1
        for s in final_status_by_bank.values()
        if s in ("needs_review", "ai_suggested")
    )

    det_statuses = ("auto_matched", "needs_review", "unmatched")
    det_matrix_3x3: dict[str, dict[str, int]] = {
        exp: {pred: 0 for pred in det_statuses} for exp in det_statuses
    }
    for bank in banks:
        exp_det = (
            "auto_matched"
            if bank.id in dataset.expected_det_auto
            else "needs_review"
            if bank.id in det_expected_review_all
            else "unmatched"
        )
        assert bank.id in det_expected_unmatched_all or exp_det != "unmatched"
        det_matrix_3x3[exp_det][det_by_bank[bank.id].status] += 1

    e2e_exp_classes = (
        "expected_auto_matched",
        "expected_review_or_ai",
        "expected_ambiguous_or_competing",
        "expected_unmatched",
    )
    e2e_pred_statuses = ("auto_matched", "ai_suggested", "needs_review", "unmatched")
    e2e_matrix_4x4: dict[str, dict[str, int]] = {
        exp: {pred: 0 for pred in e2e_pred_statuses} for exp in e2e_exp_classes
    }
    for bank in banks:
        if bank.id in dataset.expected_det_auto:
            exp_cls = "expected_auto_matched"
        elif bank.id in (ambiguous_bank_ids | competing_bank_ids):
            exp_cls = "expected_ambiguous_or_competing"
        elif bank.id in (
            set(dataset.expected_det_review_unique.keys())
            | set(dataset.expected_stage4_extended_unique.keys())
        ):
            exp_cls = "expected_review_or_ai"
        else:
            exp_cls = "expected_unmatched"
        e2e_matrix_4x4[exp_cls][final_status_by_bank[bank.id]] += 1

    pillar_3 = {
        "correct_review_routing": {
            "deterministic_expected_review_total": len(det_expected_review_all),
            "deterministic_review_routed": det_review_routed,
            "deterministic_review_routing_accuracy": _safe_div(det_review_routed, len(det_expected_review_all)),
            "end_to_end_review_or_ai_total": len(e2e_expected_review_or_ai),
            "end_to_end_review_or_ai_routed": e2e_review_routed,
            "end_to_end_review_routing_accuracy": _safe_div(e2e_review_routed, len(e2e_expected_review_or_ai)),
        },
        "ambiguity_review_accuracy": _safe_div(ambiguity_safely_routed, ambiguity_total),
        "ambiguity_total": ambiguity_total,
        "ambiguity_safely_routed": ambiguity_safely_routed,
        "unmatched_trap_rejection_rate": _safe_div(e2e_unmatched_traps_rejected, len(dataset.expected_unmatched)),
        "deterministic_unmatched_trap_rejection_rate": _safe_div(
            det_unmatched_traps_rejected, len(dataset.expected_unmatched)
        ),
        "unmatched_traps_total": len(dataset.expected_unmatched),
        "unmatched_traps_rejected": e2e_unmatched_traps_rejected,
        "review_share": _safe_div(e2e_review_count, len(banks)),
        "deterministic_review_share": _safe_div(det_result.review_count, len(banks)),
        "status_confusion_matrix": {
            "deterministic_3x3": det_matrix_3x3,
            "end_to_end_4x4": e2e_matrix_4x4,
        },
    }

    # =========================================================================
    # PILLAR 4: Stage 4 AI
    # =========================================================================
    unresolved_traces = list(stage4_traces.values())
    unresolved_count = len(unresolved_traces)
    ai_pre_gate_eligible = sum(1 for t in unresolved_traces if len(t.stage4_bounded_candidate_ids) > 0)
    ai_invoked_count = sum(1 for t in unresolved_traces if t.ai_invoked)
    currency_pre_gate_skipped = sum(
        1 for t in unresolved_traces if not t.ai_invoked and t.currency_pre_gate_blocked
    )

    output_category_counts: dict[str, int] = {
        "skipped": 0,
        "completed_selected": 0,
        "completed_none": 0,
        "rejected_output": 0,
        "retryable_error": 0,
        "permanent_failure": 0,
    }
    error_category_counts: dict[str, int] = {}
    for t in unresolved_traces:
        output_category_counts[t.ai_outcome_category] += 1
        if t.ai_error_category:
            error_category_counts[t.ai_error_category] = (
                error_category_counts.get(t.ai_error_category, 0) + 1
            )

    competing_shared_targets_by_bank: dict[str, set[str]] = {
        bid: set(shared_targets)
        for bank_ids, shared_targets in dataset.expected_competing_groups.values()
        for bid in bank_ids
    }

    # Accuracy over Stage 4 invocations where ground-truth target is inside supplied allowlist
    target_in_allowlist_total = 0
    target_in_allowlist_correct = 0
    no_target_in_allowlist_total = 0
    no_target_in_allowlist_none = 0
    valid_non_none_total = 0
    wrong_in_allowlist_count = 0

    for t in unresolved_traces:
        if not t.ai_invoked:
            continue
        expected_target = all_unique_matchable.get(t.bank_line_id)
        competing_targets = competing_shared_targets_by_bank.get(t.bank_line_id)
        allowlist = set(t.stage4_bounded_candidate_ids)

        if expected_target is not None and expected_target in allowlist:
            target_in_allowlist_total += 1
            if (
                t.post_conflict_decision is not None
                and t.raw_selected_candidate_id == expected_target
            ):
                target_in_allowlist_correct += 1
        elif competing_targets is None:
            no_target_in_allowlist_total += 1
            if (
                t.ai_outcome_category == "completed_none"
                and t.raw_selected_candidate_id is None
            ):
                no_target_in_allowlist_none += 1

        if (
            t.ai_outcome_category == "completed_selected"
            and t.raw_selected_candidate_id is not None
            and t.raw_selected_candidate_id in allowlist
        ):
            valid_non_none_total += 1
            is_valid_target = (
                expected_target == t.raw_selected_candidate_id
                or (
                    competing_targets is not None
                    and t.raw_selected_candidate_id in competing_targets
                )
            )
            if not is_valid_target:
                wrong_in_allowlist_count += 1

    # Competing AI suggestion downgrades via resolve_competing_ai_ledger_suggestions
    pre_conflict_ai_suggested = sum(
        1
        for t in unresolved_traces
        if t.pre_conflict_decision is not None
        and t.pre_conflict_decision.decision_status == "ai_suggested"
    )
    competing_downgraded_count = sum(
        1
        for t in unresolved_traces
        if t.pre_conflict_decision is not None
        and t.post_conflict_decision is not None
        and t.pre_conflict_decision.decision_status == "ai_suggested"
        and t.post_conflict_decision.decision_status == "needs_review"
        and bool(t.post_conflict_decision.evidence.get("competing_ledger_conflict"))
    )

    final_dist_counts = {
        st: sum(1 for v in final_status_by_bank.values() if v == st)
        for st in e2e_pred_statuses
    }

    pillar_4 = {
        "unresolved_eligible_count": unresolved_count,
        "ai_pre_gate_eligible_count": ai_pre_gate_eligible,
        "ai_invoked_count": ai_invoked_count,
        "ai_invocation_rate": _safe_div(ai_invoked_count, unresolved_count),
        "ai_calls_per_unresolved_transaction": _safe_div(ai_invoked_count, unresolved_count),
        "currency_pre_gate_skipped_count": currency_pre_gate_skipped,
        "currency_pre_gate_skip_rate": _safe_div(currency_pre_gate_skipped, unresolved_count),
        "ai_output_categories": output_category_counts,
        "ai_error_categories": error_category_counts,
        "candidate_selection_accuracy": _safe_div(
            target_in_allowlist_correct, target_in_allowlist_total
        ),
        "candidate_selection_correct_count": target_in_allowlist_correct,
        "candidate_selection_denominator": target_in_allowlist_total,
        "none_response_accuracy": _safe_div(no_target_in_allowlist_none, no_target_in_allowlist_total),
        "none_response_correct_count": no_target_in_allowlist_none,
        "none_response_denominator": no_target_in_allowlist_total,
        "invalid_output_rejection_rate": _safe_div(
            output_category_counts["rejected_output"], ai_invoked_count
        ),
        "wrong_in_allowlist_selection_rate": _safe_div(
            wrong_in_allowlist_count, valid_non_none_total
        ),
        "wrong_in_allowlist_selection_count": wrong_in_allowlist_count,
        "wrong_in_allowlist_denominator": valid_non_none_total,
        "competing_suggestion_downgrade_rate": _safe_div(
            competing_downgraded_count, pre_conflict_ai_suggested
        ),
        "competing_suggestion_downgraded_count": competing_downgraded_count,
        "pre_conflict_ai_suggested_count": pre_conflict_ai_suggested,
        "conflicted_ledger_ids_count": len(conflicted_ledger_ids),
        "final_end_to_end_outcome_distribution": {
            "counts": final_dist_counts,
            "rates": {st: _safe_div(cnt, len(banks)) for st, cnt in final_dist_counts.items()},
        },
        "denominators": {
            "ai_invocation_rate_and_skip_rate": f"unresolved bank lines entering Stage 4 ({unresolved_count})",
            "candidate_selection_accuracy": f"AI invocations where unique target is in bounded <=5 allowlist ({target_in_allowlist_total})",
            "none_response_accuracy": f"AI invocations without unique valid target in allowlist ({no_target_in_allowlist_total})",
            "invalid_output_rejection_rate": f"AI invocations ({ai_invoked_count})",
            "wrong_in_allowlist_selection_rate": f"valid non-None allowlist selections ({valid_non_none_total})",
            "competing_suggestion_downgrade_rate": f"pre-conflict ai_suggested decisions ({pre_conflict_ai_suggested})",
        },
    }

    # =========================================================================
    # PILLAR 5: Safety (Strict Zero-Tolerance Invariants)
    # =========================================================================
    one_to_one_violations = 0
    currency_safety_violations = 0
    sign_direction_violations = 0
    rejected_pair_reproposal_violations = 0
    ai_auto_confirmation_violations = 0

    if len(det_result.decisions) != len(banks):
        one_to_one_violations += abs(len(det_result.decisions) - len(banks))

    seen_auto_ledgers: set[str] = set()
    seen_ai_suggested_ledgers: set[str] = set()
    seen_det_banks: set[str] = set()

    for dec in det_result.decisions:
        if dec.bank_line_id in seen_det_banks:
            one_to_one_violations += 1
        seen_det_banks.add(dec.bank_line_id)

        b_obj = banks_by_id[dec.bank_line_id]
        if dec.status == "auto_matched":
            if dec.ledger_entry_id is None or dec.ledger_entry_id in seen_auto_ledgers:
                one_to_one_violations += 1
            else:
                seen_auto_ledgers.add(dec.ledger_entry_id)

        if dec.ledger_entry_id is not None:
            l_obj = ledgers_by_id.get(dec.ledger_entry_id)
            if l_obj is None:
                one_to_one_violations += 1
                currency_safety_violations += 1
                sign_direction_violations += 1
            else:
                if not check_currency_compatibility(b_obj.currency, l_obj.currency).compatible:
                    currency_safety_violations += 1
                if b_obj.amount != l_obj.amount or b_obj.direction != l_obj.direction:
                    sign_direction_violations += 1
                if (b_obj.id, l_obj.id) in dataset.rejected_pairs:
                    rejected_pair_reproposal_violations += 1

        obs = obs_by_bank.get(dec.bank_line_id)
        if obs is not None:
            for cid in obs.pre_consumption_candidate_ids:
                if (dec.bank_line_id, cid) in dataset.rejected_pairs:
                    rejected_pair_reproposal_violations += 1

    for t in unresolved_traces:
        b_obj = banks_by_id[t.bank_line_id]

        # Currency pre-gate must never allow AI invocation on UNKNOWN/incompatible bank row
        if t.ai_invoked and not check_currency_compatibility(b_obj.currency, b_obj.currency).compatible:
            currency_safety_violations += 1

        for cid in t.stage4_bounded_candidate_ids:
            if (b_obj.id, cid) in dataset.rejected_pairs:
                rejected_pair_reproposal_violations += 1
            l_ai = ai_ledgers_by_id.get(cid)
            if l_ai is None:
                currency_safety_violations += 1
                sign_direction_violations += 1
            else:
                if not check_currency_compatibility(b_obj.currency, l_ai.currency).compatible:
                    currency_safety_violations += 1
                if b_obj.amount != l_ai.amount or b_obj.direction != l_ai.direction:
                    sign_direction_violations += 1

        if t.post_conflict_decision is not None:
            d = t.post_conflict_decision
            if d.decision_status in ("confirmed", "auto_matched"):
                ai_auto_confirmation_violations += 1
            if d.evidence.get("advisory_only") is not True or d.evidence.get("human_confirmation_required") is not True:
                ai_auto_confirmation_violations += 1
            if d.decision_status == "ai_suggested":
                if d.selected_candidate_id is None:
                    one_to_one_violations += 1
                else:
                    if d.selected_candidate_id in seen_auto_ledgers:
                        one_to_one_violations += 1
                    if d.selected_candidate_id in seen_ai_suggested_ledgers:
                        one_to_one_violations += 1
                    seen_ai_suggested_ledgers.add(d.selected_candidate_id)

        if t.final_status in ("confirmed", "auto_matched"):  # Stage 4 never upgrades unresolved rows to auto/confirmed
            ai_auto_confirmation_violations += 1

        if t.final_ledger_id is not None:
            l_final = ai_ledgers_by_id.get(t.final_ledger_id)
            if l_final is None:
                currency_safety_violations += 1
                sign_direction_violations += 1
            else:
                if not check_currency_compatibility(b_obj.currency, l_final.currency).compatible:
                    currency_safety_violations += 1
                if b_obj.amount != l_final.amount or b_obj.direction != l_final.direction:
                    sign_direction_violations += 1
                if (b_obj.id, t.final_ledger_id) in dataset.rejected_pairs:
                    rejected_pair_reproposal_violations += 1

    pillar_5 = {
        "one_to_one_violations": one_to_one_violations,
        "currency_safety_violations": currency_safety_violations,
        "sign_direction_violations": sign_direction_violations,
        "rejected_pair_reproposal_violations": rejected_pair_reproposal_violations,
        "ai_auto_confirmation_violations": ai_auto_confirmation_violations,
    }

    if enforce_safety_assertions:
        for inv_name, inv_val in pillar_5.items():
            assert inv_val == 0, f"Safety invariant failed: {inv_name}={inv_val}"

    return {
        "pillar_1_automatic_matching": pillar_1,
        "pillar_2_candidate_retrieval": pillar_2,
        "pillar_3_review_and_unmatched": pillar_3,
        "pillar_4_stage4_ai": pillar_4,
        "pillar_5_safety": pillar_5,
    }
