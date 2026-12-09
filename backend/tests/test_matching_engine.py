from __future__ import annotations

import os
import sys
import unittest
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.ai_reconciliation import (  # noqa: E402
    AIBankInput,
    AILedgerCandidateInput,
    prepare_ai_candidates_for_bank_line,
)
from app.services.currency_policy import (  # noqa: E402
    check_currency_compatibility,
    resolve_record_currency,
)
from app.services.matching_engine import (  # noqa: E402
    RAPIDFUZZ_AVAILABLE,
    BankCandidateInput,
    LedgerCandidateInput,
    MatchDecision,
    MatchingConfig,
    MatchingEngineResult,
    compute_fuzzy_similarity,
    run_deterministic_matching,
)
from app.services.normalization import normalize_text  # noqa: E402


def _bank(
    bid: str,
    tx_date: date,
    desc: str,
    amount: str,
    direction: str = "debit",
    *,
    ext_id: str | None = None,
    ref: str | None = None,
    acct: str | None = None,
    currency: str | None = "USD",
) -> BankCandidateInput:
    return BankCandidateInput(
        id=bid,
        account_identifier=acct,
        external_tx_id=ext_id,
        tx_date=tx_date,
        description_raw=desc,
        description_normalized=normalize_text(desc),
        amount=Decimal(amount),
        direction=direction,  # type: ignore[arg-type]
        reference_number=ref,
        currency=currency,
    )


def _ledger(
    lid: str,
    tx_date: date,
    counterparty: str,
    amount: str,
    direction: str = "debit",
    *,
    entry_id: str | None = None,
    inv_ref: str | None = None,
    acct: str | None = None,
    currency: str | None = "USD",
) -> LedgerCandidateInput:
    return LedgerCandidateInput(
        id=lid,
        account_identifier=acct,
        entry_identifier=entry_id or f"LED-{lid.upper()}",
        invoice_reference=inv_ref,
        counterparty_name=counterparty,
        counterparty_normalized=normalize_text(counterparty),
        tx_date=tx_date,
        amount=Decimal(amount),
        direction=direction,  # type: ignore[arg-type]
        currency=currency,
    )


@dataclass(frozen=True)
class SyntheticBenchmarkDataset:
    """Controlled synthetic benchmark dataset with mutually exclusive ground-truth classes."""

    banks: list[BankCandidateInput]
    ledgers: list[LedgerCandidateInput]
    rejected_pairs: set[tuple[str, str]]
    expected_auto: dict[str, str]
    expected_review_unique: dict[str, str]
    expected_review_ambiguous: dict[str, set[str]]
    expected_competing_groups: dict[str, tuple[set[str], set[str]]]
    expected_unmatched: set[str]


def build_synthetic_benchmark_dataset() -> SyntheticBenchmarkDataset:
    """Build a synthetic benchmark dataset partitioning all 25 bank rows cleanly.

    Ground-truth populations (mutually exclusive across all 25 bank rows):
    - `expected_auto` (10): deterministic Stage 1 & Stage 2 auto-matchable 1-to-1 pairs (9 USD + 1 INR).
    - `expected_review_unique` (4): unique 1-to-1 matchable pairs deferred to human review (b8, b9, b10, b14).
    - `expected_review_ambiguous` (1): single bank row with competing identical ledger candidates (b15).
    - `expected_competing_groups` (1 group covering 2 bank rows -> 1 ledger): competing bank rows (b16, b17 -> l16).
    - `expected_unmatched` (8): non-matchable traps (opposite sign, ref conflict, other account, bank fee,
      USD-vs-EUR mismatch, unknown currency, conflicting currency aliases, and human-rejected pair).
    """
    inr_code = resolve_record_currency({"Currency": "inr"}, "USD")
    unknown_blank_code = resolve_record_currency({"Currency": ""}, "USD")
    conflict_alias_code = resolve_record_currency({"currency": "USD", "ccy": "EUR"}, "USD")

    banks = [
        # Stage 1: Exact identifier matches (4) -> expected auto_matched
        _bank("b1", date(2026, 10, 1), "ACH DEBIT AWS CLOUD", "-420.00", "debit", ext_id="TX-AWS-1", ref="INV-1001"),
        _bank("b2", date(2026, 10, 2), "WIRE TRANSFER NORTHWIND", "-1250.00", "debit", ref="INV-1002"),
        _bank("b3", date(2026, 10, 3), "CLIENT PAYMENT INV-1003 ACME", "3400.00", "credit"),
        _bank("b4", date(2026, 10, 4), "STRIPE PAYOUT REF-1004", "890.50", "credit", ref="REF-1004"),
        # Stage 2: Exact amount + date window + exact normalized counterparty, no ref (3) -> expected auto_matched
        _bank("b5", date(2026, 10, 6), "ACH DEBIT DIGITALOCEAN", "-180.00", "debit"),
        _bank("b6", date(2026, 10, 8), "POS PURCHASE **1122 STAPLES", "-74.25", "debit"),
        _bank("b7", date(2026, 10, 9), "ACH CREDIT GLOBEX CORP", "2100.00", "credit"),
        # Stage 3: Fuzzy merchant/typo variations without ref (3) -> unique 1-to-1, expected needs_review
        _bank("b8", date(2026, 10, 11), "NORTHWND LOGISTCS FREIGHT", "-640.00", "debit"),
        _bank("b9", date(2026, 10, 12), "SQ *BLUEBOTTLE COFFEE SF", "-18.75", "debit"),
        _bank("b10", date(2026, 10, 13), "CLOUDFLARE DNS PRO", "-89.00", "debit"),
        # Signed negative credit reversal (refund) & credit return (2) -> expected auto_matched
        _bank("b11", date(2026, 10, 14), "CUSTOMER REFUND REVERSAL", "-50.00", "credit", ref="REV-50"),
        _bank("b12", date(2026, 10, 14), "HARDWARE RETURN CREDIT", "125.00", "credit", ref="CR-125"),
        # Opposite-sign trap: bank is +500.00 credit, ledger only has -500.00 debit -> expected unmatched
        _bank("b13", date(2026, 10, 15), "ACME CORP", "500.00", "credit"),
        # Missing reference + generic description -> unique 1-to-1 (l14), expected needs_review
        _bank("b14", date(2026, 10, 16), "WIRE PAYMENT", "-310.00", "debit"),
        # Ambiguous multi-ledger bank row (identical amount & date) -> expected needs_review
        _bank("b15", date(2026, 10, 17), "OFFICE DEPOT SUPPLIES", "-45.00", "debit"),
        # Competing bank rows targeting 1 shared ledger entry -> expected needs_review (group-evaluated)
        _bank("b16", date(2026, 10, 18), "UBER TRIP", "-22.50", "debit"),
        _bank("b17", date(2026, 10, 18), "UBER TRIP", "-22.50", "debit"),
        # Conflicting identifier trap (identical amount/date/vendor, wrong INV number) -> expected unmatched
        _bank("b18", date(2026, 10, 19), "ZETA SOFTWARE", "-999.00", "debit", ref="INV-7777"),
        # Account stream isolation: same date/amount/vendor as l19, different account -> expected unmatched
        _bank("b19", date(2026, 10, 20), "METRO PARKING", "-30.00", "debit", acct="Amex ****4002"),
        # Pure unmatched bank fee -> expected unmatched
        _bank("b20", date(2026, 10, 21), "MONTHLY MAINTENANCE FEE", "-15.00", "debit"),
        # Currency benchmark cases (resolved via currency_policy.resolve_record_currency):
        # 1. INR vs INR exact match -> expected auto_matched
        _bank("b_curr_inr", date(2026, 10, 22), "RAZORPAY SETTLEMENT", "15000.00", "credit", ref="INV-INR-1", currency=inr_code),
        # 2. USD bank vs EUR ledger (identical amount/date/ref) -> expected unmatched (currency_mismatch)
        _bank("b_curr_usd_eur", date(2026, 10, 22), "EU CLOUD HOSTING", "-250.00", "debit", ref="INV-FX-1", currency="USD"),
        # 3. Unknown bank currency (blank explicit cell) vs USD ledger -> expected unmatched (currency_unknown)
        _bank("b_curr_unknown", date(2026, 10, 22), "BLANK CCY VENDOR", "-260.00", "debit", ref="INV-UNK-1", currency=unknown_blank_code),
        # 4. Conflicting currency aliases (USD vs EUR on same row) -> expected unmatched (currency_unknown)
        _bank("b_curr_conflict", date(2026, 10, 22), "CONFLICT CCY VENDOR", "-270.00", "debit", ref="INV-CONF-1", currency=conflict_alias_code),
        # Previously human-rejected pair -> must never be re-proposed or matched -> expected unmatched
        _bank("b_rej", date(2026, 10, 23), "PREVIOUSLY REJECTED VENDOR", "-333.00", "debit", ref="INV-REJ-1"),
    ]

    ledgers = [
        _ledger("l1", date(2026, 10, 1), "Amazon Web Services", "-420.00", "debit", entry_id="TX-AWS-1", inv_ref="INV-1001"),
        _ledger("l2", date(2026, 10, 1), "Northwind Logistics", "-1250.00", "debit", inv_ref="INV-1002"),
        _ledger("l3", date(2026, 10, 2), "Acme Industries", "3400.00", "credit", inv_ref="INV-1003"),
        _ledger("l4", date(2026, 10, 4), "Stripe Settlements", "890.50", "credit", inv_ref="REF-1004"),
        _ledger("l5", date(2026, 10, 5), "DigitalOcean", "-180.00", "debit"),
        _ledger("l6", date(2026, 10, 8), "Staples", "-74.25", "debit"),
        _ledger("l7", date(2026, 10, 7), "Globex Corp", "2100.00", "credit"),
        _ledger("l8", date(2026, 10, 10), "Northwind Logistics", "-640.00", "debit"),
        _ledger("l9", date(2026, 10, 12), "Blue Bottle Coffee", "-18.75", "debit"),
        _ledger("l10", date(2026, 10, 13), "Cloudflare Inc", "-89.00", "debit"),
        _ledger("l11", date(2026, 10, 14), "Customer Reversal", "-50.00", "credit", inv_ref="REV-50"),
        # Extra trap: -50.00 DEBIT must NEVER match b11 (-50.00 CREDIT)
        _ledger("l11_trap", date(2026, 10, 14), "Customer Reversal", "-50.00", "debit"),
        _ledger("l12", date(2026, 10, 14), "Vendor Return Credit", "125.00", "credit", inv_ref="CR-125"),
        # Opposite sign trap for b13
        _ledger("l13_trap", date(2026, 10, 15), "Acme Corp", "-500.00", "debit"),
        # Generic amount+date match for b14 (missing ref & non-matching description)
        _ledger("l14", date(2026, 10, 16), "Vendor Alpha", "-310.00", "debit"),
        # Two competing ledger entries for b15
        _ledger("l15a", date(2026, 10, 17), "Office Depot", "-45.00", "debit"),
        _ledger("l15b", date(2026, 10, 17), "Office Depot", "-45.00", "debit"),
        # Single ledger entry contested by duplicate bank records b16 & b17
        _ledger("l16", date(2026, 10, 18), "Uber", "-22.50", "debit"),
        # Conflicting invoice ref trap for b18
        _ledger("l18_trap", date(2026, 10, 19), "Zeta Software", "-999.00", "debit", inv_ref="INV-8888"),
        # Different account stream trap for b19
        _ledger("l19_trap", date(2026, 10, 20), "Metro Parking", "-30.00", "debit", acct="Chase ****1001"),
        # Currency benchmark ledger entries
        _ledger("l_curr_inr", date(2026, 10, 22), "Razorpay Settlement", "15000.00", "credit", inv_ref="INV-INR-1", currency="INR"),
        _ledger("l_curr_eur_trap", date(2026, 10, 22), "EU Cloud Hosting", "-250.00", "debit", inv_ref="INV-FX-1", currency="EUR"),
        _ledger("l_curr_unknown_trap", date(2026, 10, 22), "Blank CCY Vendor", "-260.00", "debit", inv_ref="INV-UNK-1", currency="USD"),
        _ledger("l_curr_conflict_trap", date(2026, 10, 22), "Conflict CCY Vendor", "-270.00", "debit", inv_ref="INV-CONF-1", currency="USD"),
        # Previously human-rejected ledger candidate
        _ledger("l_rej", date(2026, 10, 23), "Previously Rejected Vendor", "-333.00", "debit", inv_ref="INV-REJ-1"),
    ]

    expected_auto = {
        "b1": "l1",
        "b2": "l2",
        "b3": "l3",
        "b4": "l4",
        "b5": "l5",
        "b6": "l6",
        "b7": "l7",
        "b11": "l11",
        "b12": "l12",
        "b_curr_inr": "l_curr_inr",
    }
    expected_review_unique = {
        "b8": "l8",
        "b9": "l9",
        "b10": "l10",
        "b14": "l14",
    }
    expected_review_ambiguous: dict[str, set[str]] = {
        "b15": {"l15a", "l15b"},
    }
    expected_competing_groups: dict[str, tuple[set[str], set[str]]] = {
        "uber_duplicate_group": ({"b16", "b17"}, {"l16"}),
    }
    expected_unmatched = {
        "b13",
        "b18",
        "b19",
        "b20",
        "b_curr_usd_eur",
        "b_curr_unknown",
        "b_curr_conflict",
        "b_rej",
    }
    return SyntheticBenchmarkDataset(
        banks=banks,
        ledgers=ledgers,
        rejected_pairs={("b_rej", "l_rej")},
        expected_auto=expected_auto,
        expected_review_unique=expected_review_unique,
        expected_review_ambiguous=expected_review_ambiguous,
        expected_competing_groups=expected_competing_groups,
        expected_unmatched=expected_unmatched,
    )


def _compute_f1(precision: float, recall: float) -> float:
    return (2.0 * precision * recall / (precision + recall)) if (precision + recall) else 0.0


def evaluate_synthetic_benchmark_decisions(
    dataset: SyntheticBenchmarkDataset,
    result: MatchingEngineResult,
) -> dict[str, object]:
    """Compute non-double-counting confusion matrices, retrieval metrics, and strict invariants."""
    banks = dataset.banks
    banks_by_id = {bank.id: bank for bank in banks}
    ledgers_by_id = {ledger.id: ledger for ledger in dataset.ledgers}
    by_bank = {decision.bank_line_id: decision for decision in result.decisions}
    obs_by_bank = result.evaluation_observability or {}

    competing_bank_ids = {
        bid
        for bank_ids, _ in dataset.expected_competing_groups.values()
        for bid in bank_ids
    }
    unique_matchable_pairs: dict[str, str] = {
        **dataset.expected_auto,
        **dataset.expected_review_unique,
    }
    expected_review_all_ids = (
        set(dataset.expected_review_unique.keys())
        | set(dataset.expected_review_ambiguous.keys())
        | competing_bank_ids
    )

    # 1. Mutually Exclusive Automatic-Matching Confusion Matrix (TP + FP + FN + TN == N)
    auto_tp = 0
    fp_wrong_target_auto_match = 0
    fp_unexpected_auto_match = 0
    auto_fn = 0
    auto_tn = 0

    for bank in banks:
        dec = by_bank[bank.id]
        is_expected_auto = bank.id in dataset.expected_auto
        is_pred_auto = dec.status == "auto_matched"

        if is_expected_auto and is_pred_auto:
            if dec.ledger_entry_id == dataset.expected_auto[bank.id]:
                auto_tp += 1
            else:
                # Wrong-target automatic match is counted once as FP (never double-counted as FN).
                fp_wrong_target_auto_match += 1
        elif not is_expected_auto and is_pred_auto:
            fp_unexpected_auto_match += 1
        elif is_expected_auto and not is_pred_auto:
            auto_fn += 1
        else:
            auto_tn += 1

    auto_fp = fp_wrong_target_auto_match + fp_unexpected_auto_match
    assert auto_tp + auto_fp + auto_fn + auto_tn == len(banks)

    strict_unique_matchable_auto_tp = sum(
        1
        for bid, target_lid in unique_matchable_pairs.items()
        if by_bank[bid].status == "auto_matched" and by_bank[bid].ledger_entry_id == target_lid
    )
    matchable_withheld_to_review = sum(
        1
        for bid in dataset.expected_review_unique
        if by_bank[bid].status == "needs_review"
    )

    auto_positive_pop = len(dataset.expected_auto)
    auto_negative_pop = len(banks) - auto_positive_pop
    auto_precision = auto_tp / (auto_tp + auto_fp) if (auto_tp + auto_fp) else 0.0
    auto_recall_eligible = auto_tp / auto_positive_pop if auto_positive_pop else 0.0
    auto_recall_all_unique_matchable = (
        strict_unique_matchable_auto_tp / len(unique_matchable_pairs)
        if unique_matchable_pairs
        else 0.0
    )
    auto_specificity = auto_tn / auto_negative_pop if auto_negative_pop else 0.0
    auto_f1 = _compute_f1(auto_precision, auto_recall_eligible)

    # 2. Unique 1-to-1 Candidate Retrieval Evaluation (excludes ambiguous & competing rows)
    #    Population: unique_matchable_pairs (positive) + expected_unmatched (negative).
    pre_consumption_hits = 0
    post_filter_hits = 0
    truncated_top5_hits = 0
    top_selection_hits = 0

    uniq_tp = 0
    uniq_fp_wrong_target = 0
    uniq_fp_unmatched_trap = 0
    uniq_fn = 0
    uniq_tn = 0

    for bid, target_lid in unique_matchable_pairs.items():
        dec = by_bank[bid]
        obs = obs_by_bank.get(bid)
        if obs is not None:
            if target_lid in obs.pre_consumption_candidate_ids:
                pre_consumption_hits += 1
            if target_lid in obs.post_filter_candidate_ids:
                post_filter_hits += 1
            if target_lid in obs.truncated_candidate_ids:
                truncated_top5_hits += 1

        pred_has_candidate = dec.status in ("auto_matched", "needs_review") and dec.ledger_entry_id is not None
        if pred_has_candidate and dec.ledger_entry_id == target_lid:
            top_selection_hits += 1
            uniq_tp += 1
        elif pred_has_candidate:
            uniq_fp_wrong_target += 1
        else:
            uniq_fn += 1

    for bid in dataset.expected_unmatched:
        dec = by_bank[bid]
        if dec.status == "unmatched" and dec.ledger_entry_id is None:
            uniq_tn += 1
        else:
            uniq_fp_unmatched_trap += 1

    uniq_fp = uniq_fp_wrong_target + uniq_fp_unmatched_trap
    uniq_total_eval = len(unique_matchable_pairs) + len(dataset.expected_unmatched)
    assert uniq_tp + uniq_fp + uniq_fn + uniq_tn == uniq_total_eval

    uniq_precision = uniq_tp / (uniq_tp + uniq_fp) if (uniq_tp + uniq_fp) else 0.0
    uniq_recall = uniq_tp / len(unique_matchable_pairs) if unique_matchable_pairs else 0.0
    uniq_f1 = _compute_f1(uniq_precision, uniq_recall)
    unmatched_trap_rejection_rate = (
        uniq_tn / len(dataset.expected_unmatched) if dataset.expected_unmatched else 0.0
    )

    # 3. Ambiguous & Competing Candidate Routing (tracked independently from 1-to-1 retrieval)
    ambiguous_multi_ledger_routed = 0
    for bid, expected_targets in dataset.expected_review_ambiguous.items():
        dec = by_bank[bid]
        obs = obs_by_bank.get(bid)
        pre_ids = set(obs.pre_consumption_candidate_ids) if obs is not None else set()
        if (
            dec.status == "needs_review"
            and dec.evidence.get("ambiguity_blocked") is True
            and expected_targets.issubset(pre_ids)
        ):
            ambiguous_multi_ledger_routed += 1

    competing_groups_routed = 0
    competing_rows_routed = 0
    for bank_ids, shared_targets in dataset.expected_competing_groups.values():
        group_ok = True
        for bid in bank_ids:
            dec = by_bank[bid]
            obs = obs_by_bank.get(bid)
            pre_ids = set(obs.pre_consumption_candidate_ids) if obs is not None else set()
            row_routed = (
                dec.status == "needs_review"
                and dec.evidence.get("ambiguity_blocked") is True
                and bool(pre_ids & shared_targets)
            )
            if row_routed:
                competing_rows_routed += 1
            else:
                group_ok = False
        if group_ok:
            competing_groups_routed += 1

    expected_non_auto = len(banks) - len(dataset.expected_auto)
    withheld_non_auto_count = sum(
        1 for b in banks if b.id not in dataset.expected_auto and by_bank[b.id].status != "auto_matched"
    )

    # 4. Full 3x3 Status Confusion Matrix
    statuses = ("auto_matched", "needs_review", "unmatched")
    matrix_3x3: dict[str, dict[str, int]] = {
        exp: {pred: 0 for pred in statuses} for exp in statuses
    }
    for bank in banks:
        exp_status = (
            "auto_matched"
            if bank.id in dataset.expected_auto
            else "needs_review"
            if bank.id in expected_review_all_ids
            else "unmatched"
        )
        matrix_3x3[exp_status][by_bank[bank.id].status] += 1

    # 5. Strict Safety Invariant Checks
    seen_decision_banks: set[str] = set()
    seen_auto_banks: set[str] = set()
    seen_auto_ledgers: set[str] = set()
    one_to_one_violations = 0
    currency_safety_violations = 0
    rejected_pair_reproposal_violations = 0

    if len(result.decisions) != len(banks):
        one_to_one_violations += abs(len(result.decisions) - len(banks))

    for dec in result.decisions:
        if dec.bank_line_id in seen_decision_banks:
            one_to_one_violations += 1
        seen_decision_banks.add(dec.bank_line_id)

        if dec.status == "auto_matched":
            if dec.bank_line_id in seen_auto_banks:
                one_to_one_violations += 1
            seen_auto_banks.add(dec.bank_line_id)
            if dec.ledger_entry_id is None:
                one_to_one_violations += 1
            else:
                if dec.ledger_entry_id in seen_auto_ledgers:
                    one_to_one_violations += 1
                seen_auto_ledgers.add(dec.ledger_entry_id)

        if dec.ledger_entry_id is not None:
            b_obj = banks_by_id[dec.bank_line_id]
            l_obj = ledgers_by_id.get(dec.ledger_entry_id)
            if l_obj is None or not check_currency_compatibility(b_obj.currency, l_obj.currency).compatible:
                currency_safety_violations += 1
            if (dec.bank_line_id, dec.ledger_entry_id) in dataset.rejected_pairs:
                rejected_pair_reproposal_violations += 1

        obs = obs_by_bank.get(dec.bank_line_id)
        if obs is not None:
            for cand_id in obs.pre_consumption_candidate_ids:
                if (dec.bank_line_id, cand_id) in dataset.rejected_pairs:
                    rejected_pair_reproposal_violations += 1

    return {
        "dataset_summary": {
            "bank_rows_total": len(banks),
            "ledger_rows_total": len(dataset.ledgers),
            "expected_auto_eligible": len(dataset.expected_auto),
            "expected_review_unique": len(dataset.expected_review_unique),
            "expected_review_ambiguous": len(dataset.expected_review_ambiguous),
            "expected_competing_groups": len(dataset.expected_competing_groups),
            "expected_competing_bank_rows": len(competing_bank_ids),
            "expected_unmatched": len(dataset.expected_unmatched),
            "unique_1to1_matchable_pairs": len(unique_matchable_pairs),
            "rejected_pairs_seeded": len(dataset.rejected_pairs),
        },
        "auto_matched_count": result.auto_matched_count,
        "needs_review_count": result.review_count,
        "unmatched_count": result.unmatched_count,
        "auto_match_confusion_matrix": {
            "population_n": len(banks),
            "positive_population_expected_auto": auto_positive_pop,
            "negative_population_expected_non_auto": auto_negative_pop,
            "tp": auto_tp,
            "fp": auto_fp,
            "fp_wrong_target_auto_match": fp_wrong_target_auto_match,
            "fp_unexpected_auto_match": fp_unexpected_auto_match,
            "fn_missed_auto_eligible": auto_fn,
            "tn": auto_tn,
            "withheld_unique_matchable_to_review": matchable_withheld_to_review,
            "precision": round(auto_precision, 4),
            "recall_on_auto_eligible": round(auto_recall_eligible, 4),
            "recall_on_all_unique_matchable": round(auto_recall_all_unique_matchable, 4),
            "f1_on_auto_eligible": round(auto_f1, 4),
            "specificity": round(auto_specificity, 4),
        },
        "candidate_retrieval_evaluation": {
            "unique_pair_retrieval": {
                "evaluation_population_n": uniq_total_eval,
                "unique_positive_population": len(unique_matchable_pairs),
                "unmatched_negative_population": len(dataset.expected_unmatched),
                "tp_valid_unique_target": uniq_tp,
                "fp": uniq_fp,
                "fp_wrong_target": uniq_fp_wrong_target,
                "fp_unmatched_trap": uniq_fp_unmatched_trap,
                "fn_missed_unique_matchable": uniq_fn,
                "tn_trap_rows_unmatched": uniq_tn,
                "pre_consumption_candidate_set_recall": round(
                    pre_consumption_hits / len(unique_matchable_pairs), 4
                )
                if unique_matchable_pairs
                else 0.0,
                "post_filter_candidate_set_recall": round(
                    post_filter_hits / len(unique_matchable_pairs), 4
                )
                if unique_matchable_pairs
                else 0.0,
                "truncated_top5_candidate_set_recall": round(
                    truncated_top5_hits / len(unique_matchable_pairs), 4
                )
                if unique_matchable_pairs
                else 0.0,
                "top_selection_hit_rate": round(
                    top_selection_hits / len(unique_matchable_pairs), 4
                )
                if unique_matchable_pairs
                else 0.0,
                "precision": round(uniq_precision, 4),
                "recall": round(uniq_recall, 4),
                "f1": round(uniq_f1, 4),
                "unmatched_trap_rejection_rate": round(unmatched_trap_rejection_rate, 4),
            },
            "ambiguous_and_competing_routing": {
                "ambiguous_multi_ledger_expected": len(dataset.expected_review_ambiguous),
                "ambiguous_multi_ledger_safely_routed": ambiguous_multi_ledger_routed,
                "competing_multi_bank_groups_expected": len(dataset.expected_competing_groups),
                "competing_multi_bank_groups_safely_routed": competing_groups_routed,
                "competing_bank_rows_expected": len(competing_bank_ids),
                "competing_bank_rows_routed_to_review": competing_rows_routed,
                "auto_match_withheld_rate": round(withheld_non_auto_count / expected_non_auto, 4)
                if expected_non_auto
                else 0.0,
            },
        },
        "status_confusion_matrix_3x3": matrix_3x3,
        "safety_invariants": {
            "one_to_one_violations": one_to_one_violations,
            "currency_safety_violations": currency_safety_violations,
            "rejected_pair_reproposal_violations": rejected_pair_reproposal_violations,
        },
        "metric_definitions": {
            "auto_match_precision": "TP / (TP + FP) over predicted auto_matched rows",
            "auto_match_recall_on_auto_eligible": "TP / expected_auto_eligible (10); wrong-target auto matches count once as FP, not FN",
            "auto_match_specificity": "TN / expected_non_auto (15)",
            "unique_pair_retrieval_population": "14 unique 1-to-1 matchable pairs + 8 explicit unmatched rows (excludes ambiguous/competing rows)",
            "ambiguous_and_competing_routing": "Evaluated separately by ambiguity block & competing group so duplicate claims never inflate 1-to-1 recall",
        },
        "duration_ms": result.duration_ms,
        "fuzzy_backend": result.fuzzy_backend,
        "observability_enabled": result.evaluation_observability is not None,
    }


def run_synthetic_benchmark() -> dict[str, object]:
    dataset = build_synthetic_benchmark_dataset()
    result = run_deterministic_matching(
        dataset.banks,
        dataset.ledgers,
        config=MatchingConfig(),
        rejected_pairs=dataset.rejected_pairs,
        include_evaluation_observability=True,
    )
    return evaluate_synthetic_benchmark_decisions(dataset, result)


class TestDeterministicReconciliationEngine(unittest.TestCase):
    def test_debit_vs_debit_and_credit_vs_credit(self) -> None:
        banks = [
            _bank("b_deb", date(2026, 10, 1), "VENDOR PAYMENT", "-150.00", "debit", ref="INV-10"),
            _bank("b_crd", date(2026, 10, 1), "CUSTOMER RECEIPT", "450.00", "credit", ref="INV-11"),
        ]
        ledgers = [
            _ledger("l_deb", date(2026, 10, 1), "Vendor Co", "-150.00", "debit", inv_ref="INV-10"),
            _ledger("l_crd", date(2026, 10, 1), "Customer Co", "450.00", "credit", inv_ref="INV-11"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        by_bank = {d.bank_line_id: d for d in res.decisions}
        self.assertEqual(by_bank["b_deb"].ledger_entry_id, "l_deb")
        self.assertEqual(by_bank["b_deb"].status, "auto_matched")
        self.assertEqual(by_bank["b_crd"].ledger_entry_id, "l_crd")
        self.assertEqual(by_bank["b_crd"].status, "auto_matched")

    def test_negative_refund_reversal_and_opposite_sign_or_direction_conflicts(self) -> None:
        banks = [
            # Negative credit reversal must match negative credit ledger entry ONLY
            _bank("b_rev", date(2026, 10, 14), "STRIPE REVERSAL", "-50.00", "credit", ref="REV-1"),
            # Opposite signed amounts despite 100% identical text and matching ref
            _bank("b_opp", date(2026, 10, 14), "ACME CORP", "500.00", "credit", ref="INV-500"),
            # Direction conflict with identical negative amount, text, and matching ref
            _bank("b_dir", date(2026, 10, 14), "BETA VENDORS", "-75.00", "debit", ref="INV-75"),
        ]
        ledgers = [
            _ledger("l_rev_wrong_dir", date(2026, 10, 14), "Stripe Reversal", "-50.00", "debit", inv_ref="REV-1"),
            _ledger("l_rev_right", date(2026, 10, 14), "Stripe Reversal", "-50.00", "credit", inv_ref="REV-1"),
            _ledger("l_opp", date(2026, 10, 14), "Acme Corp", "-500.00", "debit", inv_ref="INV-500"),
            _ledger("l_dir", date(2026, 10, 14), "Beta Vendors", "-75.00", "credit", inv_ref="INV-75"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        by_bank = {d.bank_line_id: d for d in res.decisions}

        self.assertEqual(by_bank["b_rev"].ledger_entry_id, "l_rev_right")
        self.assertEqual(by_bank["b_rev"].status, "auto_matched")
        self.assertEqual(by_bank["b_opp"].status, "unmatched")
        self.assertIsNone(by_bank["b_opp"].ledger_entry_id)
        self.assertEqual(by_bank["b_dir"].status, "unmatched")
        self.assertIsNone(by_bank["b_dir"].ledger_entry_id)

    def test_conflicting_external_ids_and_invoice_refs_cannot_be_overridden_by_fuzzy(self) -> None:
        banks = [
            # Conflicting external transaction IDs within same external scheme (TX-101 vs TX-102)
            _bank("b_ext", date(2026, 10, 5), "ACME CORP", "-500.00", "debit", ext_id="TX-101"),
            # Distinct external vs ledger prefixes or unrelated numeric IDs must NOT falsely conflict
            _bank("b_num", date(2026, 10, 5), "NORTHWIND", "-600.00", "debit", ext_id="1001"),
            # Conflicting explicit invoice references (numeric & alphanumeric sub-code)
            _bank("b_inv1", date(2026, 10, 5), "ACME CORP", "-700.00", "debit", ref="INV-1001"),
            _bank("b_inv2", date(2026, 10, 5), "CLOUDFLARE INC", "-89.00", "debit", ref="INV-200A"),
            # Conflicting invoice token embedded in bank description vs ledger invoice_reference
            _bank("b_inv3", date(2026, 10, 5), "PAYMENT INV-1001 ZETA CORP", "-999.00", "debit"),
            # Independent system namespaces (Bank TX-2 vs Ledger LED-2) are NOT a conflict
            _bank("b_diff_ns", date(2026, 10, 5), "DIGITALOCEAN", "-180.00", "debit", ext_id="TX-2"),
        ]
        ledgers = [
            _ledger("l_ext", date(2026, 10, 5), "Acme Corp", "-500.00", "debit", entry_id="TX-102"),
            _ledger("l_num", date(2026, 10, 5), "Northwind", "-600.00", "debit", entry_id="5002"),
            _ledger("l_inv1", date(2026, 10, 5), "Acme Corp", "-700.00", "debit", inv_ref="INV-9999"),
            _ledger("l_inv2", date(2026, 10, 5), "Cloudflare Inc", "-89.00", "debit", inv_ref="INV-200B"),
            _ledger("l_inv3", date(2026, 10, 5), "Zeta Corp", "-999.00", "debit", inv_ref="INV-8888"),
            _ledger("l_diff_ns", date(2026, 10, 5), "DigitalOcean", "-180.00", "debit", entry_id="LED-2"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        by_bank = {d.bank_line_id: d for d in res.decisions}

        for conflict_bid in ("b_ext", "b_inv1", "b_inv2", "b_inv3"):
            self.assertEqual(by_bank[conflict_bid].status, "unmatched", conflict_bid)
            self.assertIsNone(by_bank[conflict_bid].ledger_entry_id, conflict_bid)

        self.assertEqual(by_bank["b_num"].status, "auto_matched")
        self.assertEqual(by_bank["b_num"].ledger_entry_id, "l_num")
        self.assertEqual(by_bank["b_diff_ns"].status, "auto_matched")
        self.assertEqual(by_bank["b_diff_ns"].ledger_entry_id, "l_diff_ns")

    def test_stage_1_exact_identifiers_and_date_anomaly(self) -> None:
        banks = [
            _bank("b1", date(2026, 10, 1), "ACH CLOUD", "-250.00", "debit", ext_id="EXT-101"),
            _bank("b2", date(2026, 10, 2), "WIRE PAYMENT INV-2002", "-600.00", "debit"),
            # Date anomaly: 24 days apart despite matching invoice reference
            _bank("b3", date(2026, 10, 25), "LATE WIRE", "-900.00", "debit", ref="INV-3003"),
        ]
        ledgers = [
            _ledger("l1", date(2026, 10, 1), "Cloud Co", "-250.00", "debit", entry_id="EXT-101"),
            _ledger("l2", date(2026, 10, 1), "Vendor B", "-600.00", "debit", inv_ref="INV-2002"),
            _ledger("l3", date(2026, 10, 1), "Vendor C", "-900.00", "debit", inv_ref="INV-3003"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        by_bank = {d.bank_line_id: d for d in res.decisions}

        self.assertEqual(by_bank["b1"].match_stage, "stage_1_exact")
        self.assertEqual(by_bank["b1"].status, "auto_matched")
        self.assertEqual(by_bank["b1"].ledger_entry_id, "l1")

        self.assertEqual(by_bank["b2"].match_stage, "stage_1_exact")
        self.assertEqual(by_bank["b2"].status, "auto_matched")
        self.assertEqual(by_bank["b2"].ledger_entry_id, "l2")

        self.assertEqual(by_bank["b3"].match_stage, "stage_1_exact")
        self.assertEqual(by_bank["b3"].status, "needs_review")
        self.assertTrue(by_bank["b3"].evidence["date_anomaly"])

    def test_stage_1_cannot_be_displaced_by_lower_stage_fuzzy_candidate(self) -> None:
        # b_fuzzy shares identical normalized counterparty text with l1, while b_exact
        # has a different description ("WIRE SETTLEMENT") but carries l1's exact INV-5555!
        # Stage 1 waterfall must award l1 to b_exact, leaving b_fuzzy unmatched.
        banks = [
            _bank("b_fuzzy", date(2026, 10, 5), "ACME LOGISTICS", "-400.00", "debit"),
            _bank("b_exact", date(2026, 10, 5), "WIRE SETTLEMENT", "-400.00", "debit", ref="INV-5555"),
        ]
        ledgers = [
            _ledger("l1", date(2026, 10, 5), "Acme Logistics", "-400.00", "debit", inv_ref="INV-5555"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        by_bank = {d.bank_line_id: d for d in res.decisions}

        self.assertEqual(by_bank["b_exact"].status, "auto_matched")
        self.assertEqual(by_bank["b_exact"].match_stage, "stage_1_exact")
        self.assertEqual(by_bank["b_exact"].ledger_entry_id, "l1")
        self.assertEqual(by_bank["b_fuzzy"].status, "unmatched")
        self.assertIsNone(by_bank["b_fuzzy"].ledger_entry_id)

    def test_stage_2_amount_date_window_and_missing_reference(self) -> None:
        banks = [
            _bank("b1", date(2026, 10, 6), "ACH DEBIT ACME SUPPLIES", "-120.00", "debit"),
            _bank("b2", date(2026, 10, 6), "GENERIC WIRE", "-350.00", "debit"),
        ]
        ledgers = [
            _ledger("l1", date(2026, 10, 5), "Acme Supplies", "-120.00", "debit"),
            _ledger("l2", date(2026, 10, 6), "Northwind Freight", "-350.00", "debit"),
        ]
        res = run_deterministic_matching(banks, ledgers, config=MatchingConfig(date_window_days=5))
        by_bank = {d.bank_line_id: d for d in res.decisions}

        self.assertEqual(by_bank["b1"].match_stage, "stage_2_amount_date")
        self.assertEqual(by_bank["b1"].status, "auto_matched")
        self.assertEqual(by_bank["b2"].match_stage, "stage_2_amount_date")
        self.assertEqual(by_bank["b2"].status, "needs_review")

    def test_stage_3_fuzzy_description_and_financial_conflict_override_guard(self) -> None:
        banks = [
            _bank("b1", date(2026, 10, 10), "NORTHWND LOGISTCS", "-640.00", "debit"),
            _bank("b2", date(2026, 10, 10), "ACME CORP", "-100.00", "debit"),
            _bank("b3", date(2026, 10, 10), "BETA VENDORS", "300.00", "credit"),
        ]
        ledgers = [
            _ledger("l1", date(2026, 10, 10), "Northwind Logistics", "-640.00", "debit"),
            _ledger("l2", date(2026, 10, 10), "Acme Corp", "-200.00", "debit"),
            _ledger("l3", date(2026, 10, 10), "Beta Vendors", "-300.00", "debit"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        by_bank = {d.bank_line_id: d for d in res.decisions}

        self.assertEqual(by_bank["b1"].match_stage, "stage_3_fuzzy")
        self.assertEqual(by_bank["b1"].ledger_entry_id, "l1")
        self.assertGreaterEqual(float(by_bank["b1"].confidence_score), 82.0)

        self.assertEqual(by_bank["b2"].status, "unmatched")
        self.assertEqual(by_bank["b3"].status, "unmatched")

    def test_competing_and_duplicate_candidates_enforce_one_to_one_and_ambiguity_review(self) -> None:
        banks = [
            _bank("b1", date(2026, 10, 18), "UBER TRIP", "-18.50", "debit"),
            _bank("b2", date(2026, 10, 18), "UBER TRIP", "-18.50", "debit"),
        ]
        ledgers = [
            _ledger("l1", date(2026, 10, 18), "Uber", "-18.50", "debit"),
            _ledger("l2", date(2026, 10, 18), "Uber", "-18.50", "debit"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        self.assertEqual(res.auto_matched_count, 0)
        self.assertEqual(res.review_count, 2)
        self.assertTrue(all(d.evidence["ambiguity_blocked"] for d in res.decisions))

    def test_rejected_pairs_excluded_repeated_runs_idempotent_and_account_stream_isolated(self) -> None:
        banks = [
            _bank("b1", date(2026, 10, 20), "ACME", "-75.00", "debit", acct="Chase ****1001"),
            _bank("b2", date(2026, 10, 20), "GENERIC WIRE", "-210.00", "debit", acct="Chase ****1001"),
        ]
        ledgers = [
            _ledger("l_other_acct", date(2026, 10, 20), "Acme", "-75.00", "debit", acct="Amex ****4002"),
            _ledger("l_same_acct", date(2026, 10, 20), "Acme", "-75.00", "debit", acct="Chase ****1001"),
            _ledger("l_review", date(2026, 10, 20), "Unknown Vendor", "-210.00", "debit", acct="Chase ****1001"),
        ]
        res1 = run_deterministic_matching(banks, ledgers)
        res1_repeat = run_deterministic_matching(banks, ledgers)
        self.assertEqual(
            [(d.bank_line_id, d.ledger_entry_id, d.status) for d in res1.decisions],
            [(d.bank_line_id, d.ledger_entry_id, d.status) for d in res1_repeat.decisions],
        )

        by_bank = {d.bank_line_id: d for d in res1.decisions}
        self.assertEqual(by_bank["b1"].ledger_entry_id, "l_same_acct")
        self.assertEqual(by_bank["b1"].status, "auto_matched")
        self.assertEqual(by_bank["b2"].status, "needs_review")

        # Once (b1, l_same_acct) is rejected, repeated runs exclude it and never re-propose it.
        res2 = run_deterministic_matching(
            banks, ledgers, rejected_pairs={("b1", "l_same_acct")}
        )
        by_bank_after = {d.bank_line_id: d for d in res2.decisions}
        self.assertEqual(by_bank_after["b1"].status, "unmatched")
        self.assertIsNone(by_bank_after["b1"].ledger_entry_id)

    def test_fuzzy_similarity_normalization_and_backend_disclosure(self) -> None:
        score_same, parts_same = compute_fuzzy_similarity("Northwind Logistics", "northwind logistics")
        score_empty, _ = compute_fuzzy_similarity("", "Northwind")
        score_var, parts_var = compute_fuzzy_similarity("northwnd logistcs freight", "northwind logistics")

        self.assertEqual(score_same, 100.0)
        self.assertEqual(score_empty, 0.0)
        self.assertGreaterEqual(score_var, 0.0)
        self.assertLessEqual(score_var, 100.0)
        for metric_val in parts_same.values():
            self.assertEqual(metric_val, 100.0)
        for metric_val in parts_var.values():
            self.assertGreaterEqual(metric_val, 0.0)
            self.assertLessEqual(metric_val, 100.0)

        res = run_deterministic_matching(
            [_bank("b1", date(2026, 10, 1), "ACME", "-10.00", "debit")],
            [_ledger("l1", date(2026, 10, 1), "Acme", "-10.00", "debit")],
        )
        expected_backend = "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback"
        self.assertEqual(res.fuzzy_backend, expected_backend)
        self.assertEqual(res.decisions[0].evidence["fuzzy_backend"], expected_backend)

    def test_matching_preserves_original_financial_data_and_score_bounds(self) -> None:
        dataset = build_synthetic_benchmark_dataset()
        banks, ledgers = dataset.banks, dataset.ledgers
        bank_snapshot = [
            (b.id, b.amount, b.direction, b.tx_date, b.description_raw, b.external_tx_id, b.reference_number)
            for b in banks
        ]
        ledger_snapshot = [
            (
                ledger.id,
                ledger.amount,
                ledger.direction,
                ledger.tx_date,
                ledger.counterparty_name,
                ledger.entry_identifier,
                ledger.invoice_reference,
            )
            for ledger in ledgers
        ]
        res = run_deterministic_matching(banks, ledgers)

        # Confidence scores must strictly stay in [0, 100], and 1 bank row = 1 decision.
        self.assertEqual(len(res.decisions), len(banks))
        for dec in res.decisions:
            self.assertGreaterEqual(dec.confidence_score, Decimal("0.00"))
            self.assertLessEqual(dec.confidence_score, Decimal("100.00"))

        # Original bank and ledger financial payloads remain completely unmodified.
        self.assertEqual(
            [
                (b.id, b.amount, b.direction, b.tx_date, b.description_raw, b.external_tx_id, b.reference_number)
                for b in banks
            ],
            bank_snapshot,
        )
        self.assertEqual(
            [
                (
                    ledger.id,
                    ledger.amount,
                    ledger.direction,
                    ledger.tx_date,
                    ledger.counterparty_name,
                    ledger.entry_identifier,
                    ledger.invoice_reference,
                )
                for ledger in ledgers
            ],
            ledger_snapshot,
        )

    def test_synthetic_benchmark_confusion_matrices_and_one_to_one_invariant(self) -> None:
        dataset = build_synthetic_benchmark_dataset()
        metrics = run_synthetic_benchmark()

        auto_cm = metrics["auto_match_confusion_matrix"]
        cand_eval = metrics["candidate_retrieval_evaluation"]
        invariants = metrics["safety_invariants"]
        assert isinstance(auto_cm, dict)
        assert isinstance(cand_eval, dict)
        assert isinstance(invariants, dict)

        uniq_eval = cand_eval["unique_pair_retrieval"]
        ambig_eval = cand_eval["ambiguous_and_competing_routing"]
        assert isinstance(uniq_eval, dict)
        assert isinstance(ambig_eval, dict)

        # Mutual exclusivity invariant: TP + FP + FN + TN == N
        self.assertEqual(
            auto_cm["tp"] + auto_cm["fp"] + auto_cm["fn_missed_auto_eligible"] + auto_cm["tn"],
            len(dataset.banks),
        )
        self.assertEqual(auto_cm["tp"], 10)
        self.assertEqual(auto_cm["fp"], 0)
        self.assertEqual(auto_cm["fp_wrong_target_auto_match"], 0)
        self.assertEqual(auto_cm["fp_unexpected_auto_match"], 0)
        self.assertEqual(auto_cm["fn_missed_auto_eligible"], 0)
        self.assertEqual(auto_cm["tn"], 15)
        self.assertEqual(auto_cm["withheld_unique_matchable_to_review"], 4)
        self.assertEqual(auto_cm["precision"], 1.0)
        self.assertEqual(auto_cm["recall_on_auto_eligible"], 1.0)
        self.assertEqual(auto_cm["f1_on_auto_eligible"], 1.0)
        self.assertLess(auto_cm["recall_on_all_unique_matchable"], 1.0)
        self.assertEqual(auto_cm["specificity"], 1.0)

        # Unique 1-to-1 retrieval separated from competing/ambiguous groups
        self.assertEqual(
            uniq_eval["tp_valid_unique_target"]
            + uniq_eval["fp"]
            + uniq_eval["fn_missed_unique_matchable"]
            + uniq_eval["tn_trap_rows_unmatched"],
            len(dataset.expected_auto) + len(dataset.expected_review_unique) + len(dataset.expected_unmatched),
        )
        self.assertEqual(uniq_eval["tp_valid_unique_target"], 14)
        self.assertEqual(uniq_eval["fp"], 0)
        self.assertEqual(uniq_eval["fn_missed_unique_matchable"], 0)
        self.assertEqual(uniq_eval["tn_trap_rows_unmatched"], 8)
        self.assertEqual(uniq_eval["pre_consumption_candidate_set_recall"], 1.0)
        self.assertEqual(uniq_eval["post_filter_candidate_set_recall"], 1.0)
        self.assertEqual(uniq_eval["truncated_top5_candidate_set_recall"], 1.0)
        self.assertEqual(uniq_eval["top_selection_hit_rate"], 1.0)
        self.assertEqual(uniq_eval["precision"], 1.0)
        self.assertEqual(uniq_eval["recall"], 1.0)
        self.assertEqual(uniq_eval["f1"], 1.0)
        self.assertEqual(uniq_eval["unmatched_trap_rejection_rate"], 1.0)

        # Ambiguous & competing routing evaluated cleanly by group
        self.assertEqual(ambig_eval["ambiguous_multi_ledger_expected"], 1)
        self.assertEqual(ambig_eval["ambiguous_multi_ledger_safely_routed"], 1)
        self.assertEqual(ambig_eval["competing_multi_bank_groups_expected"], 1)
        self.assertEqual(ambig_eval["competing_multi_bank_groups_safely_routed"], 1)
        self.assertEqual(ambig_eval["competing_bank_rows_expected"], 2)
        self.assertEqual(ambig_eval["competing_bank_rows_routed_to_review"], 2)
        self.assertEqual(ambig_eval["auto_match_withheld_rate"], 1.0)

        # Strict safety invariants must all be zero
        self.assertEqual(invariants["one_to_one_violations"], 0)
        self.assertEqual(invariants["currency_safety_violations"], 0)
        self.assertEqual(invariants["rejected_pair_reproposal_violations"], 0)

        self.assertEqual(
            metrics["auto_matched_count"] + metrics["needs_review_count"] + metrics["unmatched_count"],
            len(dataset.banks),
        )

        # Verify mismatched/unknown currency rows from benchmark cannot be sent to Gemini either
        ai_ledgers = [
            AILedgerCandidateInput(
                id=ledger.id,
                account_identifier=ledger.account_identifier,
                entry_identifier=ledger.entry_identifier,
                invoice_reference=ledger.invoice_reference,
                counterparty_name=ledger.counterparty_name,
                counterparty_normalized=ledger.counterparty_normalized,
                tx_date=ledger.tx_date,
                amount=ledger.amount,
                direction=ledger.direction,
                currency=ledger.currency or "UNKNOWN",
            )
            for ledger in dataset.ledgers
        ]
        for blocked_bid in ("b_curr_usd_eur", "b_curr_unknown", "b_curr_conflict"):
            b_obj = next(b for b in dataset.banks if b.id == blocked_bid)
            ai_bank = AIBankInput(
                id=b_obj.id,
                account_identifier=b_obj.account_identifier,
                external_tx_id=b_obj.external_tx_id,
                tx_date=b_obj.tx_date,
                description_raw=b_obj.description_raw,
                description_normalized=b_obj.description_normalized,
                amount=b_obj.amount,
                direction=b_obj.direction,
                reference_number=b_obj.reference_number,
                currency=b_obj.currency or "UNKNOWN",
            )
            self.assertEqual(prepare_ai_candidates_for_bank_line(ai_bank, ai_ledgers), [], blocked_bid)

    def test_confusion_matrix_never_double_counts_wrong_target_and_detects_violations(self) -> None:
        banks = [
            _bank("b_ok", date(2026, 10, 1), "VENDOR A", "-10.00", "debit", currency="USD"),
            _bank("b_wrong_id", date(2026, 10, 2), "VENDOR B", "-20.00", "debit", currency="USD"),
            _bank("b_missed", date(2026, 10, 3), "VENDOR C", "-30.00", "debit", currency="USD"),
            _bank("b_non_auto_fp", date(2026, 10, 4), "VENDOR D", "-40.00", "debit", currency="USD"),
            _bank("b_tn", date(2026, 10, 5), "VENDOR E", "-50.00", "debit", currency="USD"),
        ]
        ledgers = [
            _ledger("l_ok", date(2026, 10, 1), "Vendor A", "-10.00", "debit", currency="USD"),
            _ledger("l_b_true", date(2026, 10, 2), "Vendor B", "-20.00", "debit", currency="USD"),
            _ledger("l_b_wrong", date(2026, 10, 2), "Other B", "-20.00", "debit", currency="EUR"),
            _ledger("l_c", date(2026, 10, 3), "Vendor C", "-30.00", "debit", currency="USD"),
            _ledger("l_d", date(2026, 10, 4), "Vendor D", "-40.00", "debit", currency="USD"),
        ]
        dataset = SyntheticBenchmarkDataset(
            banks=banks,
            ledgers=ledgers,
            rejected_pairs={("b_non_auto_fp", "l_d")},
            expected_auto={"b_ok": "l_ok", "b_wrong_id": "l_b_true", "b_missed": "l_c"},
            expected_review_unique={},
            expected_review_ambiguous={},
            expected_competing_groups={},
            expected_unmatched={"b_non_auto_fp", "b_tn"},
        )
        # Injected decisions with: 1 TP, 1 wrong-target FP (claiming EUR l_b_wrong),
        # 1 missed FN, 1 non-auto FP (re-proposing rejected l_d & duplicating l_ok? Let's duplicate l_ok), 1 TN
        injected = MatchingEngineResult(
            decisions=[
                MatchDecision("b_ok", "l_ok", "stage_1_exact", "auto_matched", Decimal("99.00"), {}),
                MatchDecision("b_wrong_id", "l_b_wrong", "stage_2_amount_date", "auto_matched", Decimal("93.00"), {}),
                MatchDecision("b_missed", "l_c", "stage_3_fuzzy", "needs_review", Decimal("85.00"), {}),
                MatchDecision("b_non_auto_fp", "l_d", "stage_1_exact", "auto_matched", Decimal("95.00"), {}),
                MatchDecision("b_tn", None, "stage_3_fuzzy", "unmatched", Decimal("0.00"), {}),
            ],
            total_processed=5,
            auto_matched_count=3,
            review_count=1,
            unmatched_count=1,
            duration_ms=1,
        )
        metrics = evaluate_synthetic_benchmark_decisions(dataset, injected)
        auto_cm = metrics["auto_match_confusion_matrix"]
        invariants = metrics["safety_invariants"]
        assert isinstance(auto_cm, dict)
        assert isinstance(invariants, dict)

        # Exactly 5 rows partitioned: TP=1, FP=2 (1 wrong_target + 1 unexpected), FN=1, TN=1 -> sum == 5
        self.assertEqual(auto_cm["tp"], 1)
        self.assertEqual(auto_cm["fp"], 2)
        self.assertEqual(auto_cm["fp_wrong_target_auto_match"], 1)
        self.assertEqual(auto_cm["fp_unexpected_auto_match"], 1)
        self.assertEqual(auto_cm["fn_missed_auto_eligible"], 1)
        self.assertEqual(auto_cm["tn"], 1)
        self.assertEqual(
            auto_cm["tp"] + auto_cm["fp"] + auto_cm["fn_missed_auto_eligible"] + auto_cm["tn"],
            5,
        )
        self.assertEqual(invariants["currency_safety_violations"], 1)
        self.assertEqual(invariants["rejected_pair_reproposal_violations"], 1)

        # Duplicate ledger_entry_id across two auto_matched decisions must flag one_to_one_violations
        dup_injected = MatchingEngineResult(
            decisions=[
                MatchDecision("b_ok", "l_ok", "stage_1_exact", "auto_matched", Decimal("99.00"), {}),
                MatchDecision("b_wrong_id", "l_ok", "stage_2_amount_date", "auto_matched", Decimal("93.00"), {}),
                MatchDecision("b_missed", "l_c", "stage_3_fuzzy", "needs_review", Decimal("85.00"), {}),
                MatchDecision("b_non_auto_fp", None, "stage_3_fuzzy", "unmatched", Decimal("0.00"), {}),
                MatchDecision("b_tn", None, "stage_3_fuzzy", "unmatched", Decimal("0.00"), {}),
            ],
            total_processed=5,
            auto_matched_count=2,
            review_count=1,
            unmatched_count=2,
            duration_ms=1,
        )
        dup_metrics = evaluate_synthetic_benchmark_decisions(dataset, dup_injected)
        dup_invariants = dup_metrics["safety_invariants"]
        assert isinstance(dup_invariants, dict)
        self.assertEqual(dup_invariants["one_to_one_violations"], 1)

    def test_evaluation_observability_off_by_default_and_identical_decisions(self) -> None:
        dataset = build_synthetic_benchmark_dataset()
        res_off = run_deterministic_matching(
            dataset.banks,
            dataset.ledgers,
            config=MatchingConfig(),
            rejected_pairs=dataset.rejected_pairs,
        )
        res_on = run_deterministic_matching(
            dataset.banks,
            dataset.ledgers,
            config=MatchingConfig(),
            rejected_pairs=dataset.rejected_pairs,
            include_evaluation_observability=True,
        )

        self.assertIsNone(res_off.evaluation_observability)
        self.assertIsNotNone(res_on.evaluation_observability)
        self.assertEqual(res_off.auto_matched_count, res_on.auto_matched_count)
        self.assertEqual(res_off.review_count, res_on.review_count)
        self.assertEqual(res_off.unmatched_count, res_on.unmatched_count)
        self.assertEqual(res_off.fuzzy_backend, res_on.fuzzy_backend)
        self.assertEqual(
            [
                (d.bank_line_id, d.ledger_entry_id, d.status, d.confidence_score, d.match_stage, d.evidence)
                for d in res_off.decisions
            ],
            [
                (d.bank_line_id, d.ledger_entry_id, d.status, d.confidence_score, d.match_stage, d.evidence)
                for d in res_on.decisions
            ],
        )

        # Verify pre-consumption vs post-filter vs >5 truncation observability on competing pool
        banks_trunc = [
            _bank("b_exact", date(2026, 10, 1), "WIRE EXACT", "-100.00", "debit", ref="INV-WIN"),
            _bank("b_pool", date(2026, 10, 1), "NORTHWIND VENDOR", "-100.00", "debit"),
        ]
        ledgers_trunc = [
            _ledger("l_win", date(2026, 10, 1), "Northwind Vendor", "-100.00", "debit", inv_ref="INV-WIN"),
        ] + [
            _ledger(f"l_cand_{i}", date(2026, 10, 1), f"Northwind Vendor {i}", "-100.00", "debit")
            for i in range(7)
        ]
        trunc_off = run_deterministic_matching(banks_trunc, ledgers_trunc)
        trunc_on = run_deterministic_matching(
            banks_trunc, ledgers_trunc, include_evaluation_observability=True
        )
        self.assertEqual(
            [(d.bank_line_id, d.ledger_entry_id, d.status, d.confidence_score, d.match_stage) for d in trunc_off.decisions],
            [(d.bank_line_id, d.ledger_entry_id, d.status, d.confidence_score, d.match_stage) for d in trunc_on.decisions],
        )
        assert trunc_on.evaluation_observability is not None
        pool_obs = trunc_on.evaluation_observability["b_pool"]
        # l_win was eligible before Stage 1 consumed it, filtered out post-consumption, and remaining 7 truncated to 5
        self.assertIn("l_win", pool_obs.pre_consumption_candidate_ids)
        self.assertEqual(len(pool_obs.pre_consumption_candidate_ids), 8)
        self.assertNotIn("l_win", pool_obs.post_filter_candidate_ids)
        self.assertEqual(len(pool_obs.post_filter_candidate_ids), 7)
        self.assertEqual(len(pool_obs.truncated_candidate_ids), 5)
        self.assertEqual(
            pool_obs.truncated_candidate_ids,
            pool_obs.post_filter_candidate_ids[:5],
        )

    def test_stage1_date_anomaly_boundary_7_vs_8_days(self) -> None:
        banks = [
            _bank("b_7d", date(2026, 10, 8), "WIRE VENDOR", "-200.00", "debit", ref="INV-D7"),
            _bank("b_8d", date(2026, 10, 19), "WIRE VENDOR", "-210.00", "debit", ref="INV-D8"),
        ]
        ledgers = [
            _ledger("l_7d", date(2026, 10, 1), "Vendor 7D", "-200.00", "debit", inv_ref="INV-D7"),
            _ledger("l_8d", date(2026, 10, 11), "Vendor 8D", "-210.00", "debit", inv_ref="INV-D8"),
        ]
        res = run_deterministic_matching(banks, ledgers, config=MatchingConfig())
        by_bank = {d.bank_line_id: d for d in res.decisions}

        self.assertEqual(by_bank["b_7d"].match_stage, "stage_1_exact")
        self.assertEqual(by_bank["b_7d"].status, "auto_matched")
        self.assertFalse(by_bank["b_7d"].evidence["date_anomaly"])

        self.assertEqual(by_bank["b_8d"].match_stage, "stage_1_exact")
        self.assertEqual(by_bank["b_8d"].status, "needs_review")
        self.assertTrue(by_bank["b_8d"].evidence["date_anomaly"])

    def test_stage2_and_stage3_date_window_boundaries(self) -> None:
        banks = [
            # Exact counterparty at 5 days -> Stage 2; at 6 days -> Stage 3
            _bank("b_s2_5d", date(2026, 10, 6), "ACME SUPPLIES", "-120.00", "debit"),
            _bank("b_s2_6d", date(2026, 10, 17), "BETA SUPPLIES", "-130.00", "debit"),
            # Generic unreferenced wire at 5 days -> Stage 2 review; at 6 days -> unmatched
            _bank("b_gen_5d", date(2026, 10, 6), "GENERIC WIRE", "-140.00", "debit"),
            _bank("b_gen_6d", date(2026, 10, 17), "GENERIC WIRE", "-150.00", "debit"),
            # Stage 3 fuzzy at 7 days (5 + 2 extra) -> Stage 3 review; at 8 days -> unmatched
            _bank("b_s3_7d", date(2026, 10, 8), "NORTHWND LOGISTCS", "-160.00", "debit"),
            _bank("b_s3_8d", date(2026, 10, 19), "NORTHWND LOGISTCS", "-170.00", "debit"),
        ]
        ledgers = [
            _ledger("l_s2_5d", date(2026, 10, 1), "Acme Supplies", "-120.00", "debit"),
            _ledger("l_s2_6d", date(2026, 10, 11), "Beta Supplies", "-130.00", "debit"),
            _ledger("l_gen_5d", date(2026, 10, 1), "Unrelated Vendor", "-140.00", "debit"),
            _ledger("l_gen_6d", date(2026, 10, 11), "Unrelated Vendor", "-150.00", "debit"),
            _ledger("l_s3_7d", date(2026, 10, 1), "Northwind Logistics", "-160.00", "debit"),
            _ledger("l_s3_8d", date(2026, 10, 11), "Northwind Logistics", "-170.00", "debit"),
        ]
        res = run_deterministic_matching(banks, ledgers, config=MatchingConfig())
        by_bank = {d.bank_line_id: d for d in res.decisions}

        self.assertEqual(by_bank["b_s2_5d"].match_stage, "stage_2_amount_date")
        self.assertEqual(by_bank["b_s2_6d"].match_stage, "stage_3_fuzzy")
        self.assertEqual(by_bank["b_s2_6d"].status, "needs_review")

        self.assertEqual(by_bank["b_gen_5d"].match_stage, "stage_2_amount_date")
        self.assertEqual(by_bank["b_gen_5d"].status, "needs_review")
        self.assertEqual(by_bank["b_gen_6d"].status, "unmatched")
        self.assertIsNone(by_bank["b_gen_6d"].ledger_entry_id)

        self.assertEqual(by_bank["b_s3_7d"].match_stage, "stage_3_fuzzy")
        self.assertEqual(by_bank["b_s3_7d"].status, "needs_review")
        self.assertEqual(by_bank["b_s3_8d"].status, "unmatched")
        self.assertIsNone(by_bank["b_s3_8d"].ledger_entry_id)

    def test_duplicate_invoice_references_across_distinct_ledger_entries(self) -> None:
        banks = [
            _bank("b_dup_inv", date(2026, 10, 5), "ACME WIRE", "-400.00", "debit", ref="INV-DUP-9"),
        ]
        ledgers = [
            _ledger("l_dup_a", date(2026, 10, 5), "Acme Entity A", "-400.00", "debit", inv_ref="INV-DUP-9"),
            _ledger("l_dup_b", date(2026, 10, 5), "Acme Entity B", "-400.00", "debit", inv_ref="INV-DUP-9"),
        ]
        res = run_deterministic_matching(
            banks, ledgers, config=MatchingConfig(), include_evaluation_observability=True
        )
        dec = res.decisions[0]
        self.assertEqual(dec.match_stage, "stage_1_exact")
        self.assertEqual(dec.status, "needs_review")
        self.assertTrue(dec.evidence["ambiguity_blocked"])
        assert res.evaluation_observability is not None
        self.assertEqual(
            set(res.evaluation_observability["b_dup_inv"].pre_consumption_candidate_ids),
            {"l_dup_a", "l_dup_b"},
        )

    def test_adversarial_word_order_abbreviations_unrelated_overlap_and_close_fuzzy_ties(self) -> None:
        banks = [
            # Word-order change (outside 5-day Stage 2 window -> isolated to Stage 3)
            _bank("b_order", date(2026, 10, 7), "CORP ACME LOGISTICS", "-100.00", "debit"),
            # Merchant abbreviation clearing fuzzy threshold
            _bank("b_abbr_ok", date(2026, 10, 7), "NORTHWIND TECH SVCS", "-200.00", "debit"),
            # Heavy abbreviation falling below 82.00 fuzzy threshold outside Stage 2 window
            _bank("b_abbr_low", date(2026, 10, 7), "AMZN WEB SVCS", "-300.00", "debit"),
            # High-token-overlap unrelated vendors: never auto_matched
            _bank("b_overlap_0d", date(2026, 10, 1), "ACME GLOBAL SUPPLIES", "-400.00", "debit"),
            _bank("b_overlap_6d", date(2026, 10, 7), "ACME GLOBAL SUPPLIES", "-410.00", "debit"),
            # Close fuzzy confidence tie (< 10.00 gap) -> ambiguity blocked in needs_review
            _bank("b_tie", date(2026, 10, 7), "NORTHWND LOGISTCS", "-500.00", "debit"),
        ]
        ledgers = [
            _ledger("l_order", date(2026, 10, 1), "Logistics Acme Corp", "-100.00", "debit"),
            _ledger("l_abbr_ok", date(2026, 10, 1), "Northwind Tech Services", "-200.00", "debit"),
            _ledger("l_abbr_low", date(2026, 10, 1), "Amazon Web Services", "-300.00", "debit"),
            _ledger("l_overlap_0d", date(2026, 10, 1), "Acme Global Logistics", "-400.00", "debit"),
            _ledger("l_overlap_6d", date(2026, 10, 1), "Acme Global Logistics", "-410.00", "debit"),
            _ledger("l_tie_a", date(2026, 10, 1), "Northwind Logistics", "-500.00", "debit"),
            _ledger("l_tie_b", date(2026, 10, 1), "Northwind Logistic", "-500.00", "debit"),
        ]
        res = run_deterministic_matching(banks, ledgers, config=MatchingConfig())
        by_bank = {d.bank_line_id: d for d in res.decisions}

        self.assertEqual(by_bank["b_order"].match_stage, "stage_3_fuzzy")
        self.assertEqual(by_bank["b_order"].ledger_entry_id, "l_order")
        self.assertEqual(by_bank["b_order"].status, "needs_review")

        self.assertEqual(by_bank["b_abbr_ok"].match_stage, "stage_3_fuzzy")
        self.assertEqual(by_bank["b_abbr_ok"].ledger_entry_id, "l_abbr_ok")
        self.assertEqual(by_bank["b_abbr_ok"].status, "needs_review")

        self.assertEqual(by_bank["b_abbr_low"].status, "unmatched")
        self.assertIsNone(by_bank["b_abbr_low"].ledger_entry_id)

        self.assertNotEqual(by_bank["b_overlap_0d"].status, "auto_matched")
        self.assertEqual(by_bank["b_overlap_6d"].status, "unmatched")

        self.assertEqual(by_bank["b_tie"].match_stage, "stage_3_fuzzy")
        self.assertEqual(by_bank["b_tie"].status, "needs_review")
        self.assertTrue(by_bank["b_tie"].evidence["ambiguity_blocked"])

    def test_multiple_bank_rows_competing_for_one_ledger_entry(self) -> None:
        banks = [
            _bank("b_c1", date(2026, 10, 18), "UBER TRIP", "-22.50", "debit"),
            _bank("b_c2", date(2026, 10, 18), "UBER TRIP", "-22.50", "debit"),
            _bank("b_c3", date(2026, 10, 18), "UBER TRIP", "-22.50", "debit"),
        ]
        ledgers = [
            _ledger("l_single", date(2026, 10, 18), "Uber", "-22.50", "debit"),
        ]
        res = run_deterministic_matching(banks, ledgers, config=MatchingConfig())
        self.assertEqual(res.auto_matched_count, 0)
        self.assertEqual(res.review_count, 3)
        for dec in res.decisions:
            self.assertEqual(dec.status, "needs_review")
            self.assertEqual(dec.ledger_entry_id, "l_single")
            self.assertTrue(dec.evidence["ambiguity_blocked"])
            self.assertEqual(len(dec.evidence["competing_bank_candidates"]), 2)


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        import json

        print(json.dumps(run_synthetic_benchmark(), indent=2))
    else:
        unittest.main()
