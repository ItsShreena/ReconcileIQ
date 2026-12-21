"""Unit and end-to-end evaluation tests for Phase 6D.2 synthetic benchmark framework."""
from __future__ import annotations

import os
import sys
import unittest
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.ai_reconciliation import (  # noqa: E402
    MAX_AI_CANDIDATES,
    AILedgerCandidateInput,
)
from app.services.matching_engine import BankCandidateInput, LedgerCandidateInput  # noqa: E402
from app.services.normalization import normalize_text  # noqa: E402
from tests.benchmark import (  # noqa: E402
    DIFFICULTY_PRESETS,
    GENERATOR_VERSION,
    SIZE_PRESETS,
    BenchmarkConfig,
    DeterministicMockGeminiClient,
    MockAIScenarioDirective,
    build_benchmark_config,
    format_human_summary,
    generate_synthetic_dataset,
    run_end_to_end_benchmark,
    to_deterministic_json,
)
from tests.benchmark.datasets import SyntheticBenchmarkDataset  # noqa: E402


def _make_bank(
    bid: str,
    tx_date: date,
    desc: str,
    amount: str,
    direction: str = "debit",
    *,
    acct: str | None = "Chase ****1001",
    ref: str | None = None,
    currency: str = "USD",
) -> BankCandidateInput:
    return BankCandidateInput(
        id=bid,
        account_identifier=acct,
        external_tx_id=None,
        tx_date=tx_date,
        description_raw=desc,
        description_normalized=normalize_text(desc),
        amount=Decimal(amount),
        direction=direction,  # type: ignore[arg-type]
        reference_number=ref,
        currency=currency,
    )


def _make_ledger(
    lid: str,
    tx_date: date,
    cp: str,
    amount: str,
    direction: str = "debit",
    *,
    acct: str | None = "Chase ****1001",
    inv_ref: str | None = None,
    currency: str = "USD",
) -> tuple[LedgerCandidateInput, AILedgerCandidateInput]:
    det = LedgerCandidateInput(
        id=lid,
        account_identifier=acct,
        entry_identifier=f"LED-{lid}",
        invoice_reference=inv_ref,
        counterparty_name=cp,
        counterparty_normalized=normalize_text(cp),
        tx_date=tx_date,
        amount=Decimal(amount),
        direction=direction,  # type: ignore[arg-type]
        currency=currency,
    )
    ai = AILedgerCandidateInput(
        id=lid,
        account_identifier=acct,
        entry_identifier=f"LED-{lid}",
        invoice_reference=inv_ref,
        counterparty_name=cp,
        counterparty_normalized=normalize_text(cp),
        tx_date=tx_date,
        amount=Decimal(amount),
        direction=direction,  # type: ignore[arg-type]
        currency=currency,
        description=cp,
        is_reconciled=False,
    )
    return det, ai


class Phase6D2DatasetGeneratorTests(unittest.TestCase):
    def test_same_seed_produces_identical_dataset_and_hash(self) -> None:
        cfg_a = build_benchmark_config(seed=1337, preset="realistic_noisy", size="small")
        cfg_b = build_benchmark_config(seed=1337, preset="realistic_noisy", size="small")
        ds_a = generate_synthetic_dataset(cfg_a)
        ds_b = generate_synthetic_dataset(cfg_b)

        self.assertEqual(ds_a.generator_version, GENERATOR_VERSION)
        self.assertEqual(ds_a.dataset_hash, ds_b.dataset_hash)
        self.assertEqual(ds_a.banks, ds_b.banks)
        self.assertEqual(ds_a.ledgers, ds_b.ledgers)
        self.assertEqual(ds_a.expected_det_auto, ds_b.expected_det_auto)
        self.assertEqual(ds_a.expected_unmatched, ds_b.expected_unmatched)

    def test_different_seeds_produce_different_datasets(self) -> None:
        ds_1 = generate_synthetic_dataset(build_benchmark_config(seed=101, preset="realistic_noisy", size="small"))
        ds_2 = generate_synthetic_dataset(build_benchmark_config(seed=202, preset="realistic_noisy", size="small"))

        self.assertNotEqual(ds_1.dataset_hash, ds_2.dataset_hash)
        self.assertNotEqual(
            [(b.description_raw, b.amount, b.currency) for b in ds_1.banks],
            [(b.description_raw, b.amount, b.currency) for b in ds_2.banks],
        )

    def test_ground_truth_consistency_across_presets_and_size_presets(self) -> None:
        self.assertEqual(SIZE_PRESETS, {"small": 100, "medium": 1000, "large": 10000})
        self.assertEqual(build_benchmark_config(size="large").size, 10000)

        for preset in DIFFICULTY_PRESETS:
            ds = generate_synthetic_dataset(build_benchmark_config(seed=42, preset=preset, size="small"))
            bank_ids = {b.id for b in ds.banks}
            ledger_ids = {ledger.id for ledger in ds.ledgers}
            self.assertEqual(len(bank_ids), 100)

            competing_banks = {bid for bset, _ in ds.expected_competing_groups.values() for bid in bset}
            groups = [
                set(ds.expected_det_auto.keys()),
                set(ds.expected_det_review_unique.keys()),
                set(ds.expected_stage4_extended_unique.keys()),
                set(ds.expected_review_ambiguous.keys()),
                competing_banks,
                ds.expected_unmatched,
            ]
            # Mutually exclusive & collectively exhaustive partition of all bank rows
            union_ids: set[str] = set()
            for grp in groups:
                self.assertEqual(union_ids & grp, set(), f"Overlapping ground truth in preset {preset}")
                union_ids |= grp
            self.assertEqual(union_ids, bank_ids)

            for lid in ds.expected_all_unique_matchable.values():
                self.assertIn(lid, ledger_ids)
            for lset in ds.expected_review_ambiguous.values():
                self.assertGreaterEqual(len(lset), 2)
                self.assertTrue(lset.issubset(ledger_ids))
            for bset, lset in ds.expected_competing_groups.values():
                self.assertGreaterEqual(len(bset), 2)
                self.assertTrue(lset.issubset(ledger_ids))

            # Verify realistic scenario coverage
            self.assertGreater(len(ds.currency_blocked_banks), 0)
            self.assertGreater(len(ds.stage4_truncated_pool_banks), 0)
            self.assertGreater(len(ds.partial_payment_banks), 0)
            self.assertGreater(len(ds.split_settlement_trap_banks), 0)
            self.assertGreater(len(ds.rejected_pairs), 0)

        # Medium preset (1,000 rows) builds cleanly and deterministically
        ds_med = generate_synthetic_dataset(build_benchmark_config(seed=7, preset="skewed_scale", size="medium"))
        self.assertEqual(len(ds_med.banks), 1000)


class Phase6D2Stage4MockAndPipelineTests(unittest.TestCase):
    def _build_focused_dataset(
        self,
        *,
        banks: list[BankCandidateInput],
        ledger_pairs: list[tuple[LedgerCandidateInput, AILedgerCandidateInput]],
        expected_det_auto: dict[str, str] | None = None,
        expected_det_review_unique: dict[str, str] | None = None,
        expected_stage4_extended_unique: dict[str, str] | None = None,
        expected_review_ambiguous: dict[str, set[str]] | None = None,
        expected_competing_groups: dict[str, tuple[set[str], set[str]]] | None = None,
        expected_unmatched: set[str] | None = None,
        rejected_pairs: set[tuple[str, str]] | None = None,
        truncated_pool_banks: set[str] | None = None,
        currency_blocked_banks: set[str] | None = None,
    ) -> SyntheticBenchmarkDataset:
        return SyntheticBenchmarkDataset(
            generator_version=GENERATOR_VERSION,
            config=BenchmarkConfig(seed=99, size=max(20, len(banks) + 19), preset="realistic_noisy"),
            dataset_hash="focused-test-hash",
            banks=banks,
            ledgers=[p[0] for p in ledger_pairs],
            ai_ledger_candidates=[p[1] for p in ledger_pairs],
            rejected_pairs=rejected_pairs or set(),
            expected_det_auto=expected_det_auto or {},
            expected_det_review_unique=expected_det_review_unique or {},
            expected_stage4_extended_unique=expected_stage4_extended_unique or {},
            expected_review_ambiguous=expected_review_ambiguous or {},
            expected_competing_groups=expected_competing_groups or {},
            expected_unmatched=expected_unmatched or set(),
            row_archetypes={b.id: "focused" for b in banks},
            stage4_truncated_pool_banks=truncated_pool_banks or set(),
            currency_blocked_banks=currency_blocked_banks or set(),
            duplicate_import_banks=set(),
            overlapping_export_banks=set(),
            partial_payment_banks=set(),
            split_settlement_trap_banks=set(),
            scenario_metadata={"focused": True},
        )

    def test_stage4_mock_scenarios_and_safety_enforcement(self) -> None:
        d = date(2026, 10, 20)
        # 1. Correct selection (extended 8-day window -> unmatched det -> ai_suggested >= 85.00)
        b_ok = _make_bank("b_ok", d, "AMAZON MARKETPLACE", "-120.00")
        l_ok = _make_ledger("l_ok", date(2026, 10, 12), "Amazon Marketplace", "-120.00")

        # 2. Wrong but in-allowlist selection
        b_wrong = _make_bank("b_wrong", d, "MSFT AZURE CLOUD", "-210.00")
        l_wrong_true = _make_ledger("l_wrong_true", date(2026, 10, 10), "Microsoft Azure", "-210.00")
        l_wrong_dist = _make_ledger("l_wrong_dist", date(2026, 10, 10), "Cascade Utility", "-210.00")

        # 3. Legitimate NONE response on unmatched distractor
        b_none = _make_bank("b_none", d, "UNRELATED FEE CHARGE", "-310.00")
        l_none_dist = _make_ledger("l_none_dist", date(2026, 10, 10), "Harbor Freight", "-310.00")

        # 4. Hallucinated ID rejection
        b_hall = _make_bank("b_hall", d, "CLOUDFLARE DNS", "-410.00")
        l_hall = _make_ledger("l_hall", date(2026, 10, 10), "Cloudflare Inc", "-410.00")

        # 5. Malformed JSON rejection
        b_mal = _make_bank("b_mal", d, "DATADOG METRICS", "-510.00")
        l_mal = _make_ledger("l_mal", date(2026, 10, 10), "Datadog Monitoring", "-510.00")

        # 6. Invalid confidence score rejection
        b_conf = _make_bank("b_conf", d, "LINEAR WORKSPACE", "-610.00")
        l_conf = _make_ledger("l_conf", date(2026, 10, 10), "Linear Orbit", "-610.00")

        # 7, 8, 9. Timeout, transient failure, permanent failure
        b_to = _make_bank("b_to", d, "VENDOR TIMEOUT", "-710.00")
        l_to = _make_ledger("l_to", date(2026, 10, 10), "Vendor Timeout", "-710.00")
        b_tr = _make_bank("b_tr", d, "VENDOR TRANSIENT", "-720.00")
        l_tr = _make_ledger("l_tr", date(2026, 10, 10), "Vendor Transient", "-720.00")
        b_perm = _make_bank("b_perm", d, "VENDOR PERMANENT", "-730.00")
        l_perm = _make_ledger("l_perm", date(2026, 10, 10), "Vendor Permanent", "-730.00")

        # 10. Currency pre-gate blocks AI invocation completely (UNKNOWN & USD-vs-EUR)
        b_curr_unk = _make_bank("b_curr_unk", d, "UNKNOWN CCY VENDOR", "-810.00", currency="UNKNOWN")
        l_curr_unk = _make_ledger("l_curr_unk", d, "Unknown Ccy Vendor", "-810.00", currency="USD")
        b_curr_fx = _make_bank("b_curr_fx", d, "FX MISMATCH VENDOR", "-820.00", currency="USD")
        l_curr_fx = _make_ledger("l_curr_fx", d, "FX Mismatch Vendor", "-820.00", currency="EUR")

        # 11. Top-5 truncation with 7 eligible candidates (8-day extended window -> ai_suggested)
        b_trunc = _make_bank("b_trunc", d, "BLUE BOTTLE COFFEE", "-50.00")
        l_trunc_true = _make_ledger("l_trunc_true", date(2026, 10, 12), "Blue Bottle Coffee", "-50.00")
        l_trunc_dists = [
            _make_ledger(f"l_trunc_d{i}", date(2026, 10, 9), f"Distractor Co {i}", "-50.00")
            for i in range(6)
        ]

        # 12. Competing AI proposals targeting same ledger entry + Close competitor uncertainty
        b_comp1 = _make_bank("b_comp1", d, "UBER TRIP", "-22.50")
        b_comp2 = _make_bank("b_comp2", d, "UBER TRIP", "-22.50")
        l_comp = _make_ledger("l_comp", date(2026, 10, 12), "Uber Trip", "-22.50")

        b_unc = _make_bank("b_unc", d, "ALPHA COURIER", "-910.00")
        l_unc = _make_ledger("l_unc", date(2026, 10, 12), "Alpha Courier", "-910.00")

        ds = self._build_focused_dataset(
            banks=[
                b_ok,
                b_wrong,
                b_none,
                b_hall,
                b_mal,
                b_conf,
                b_to,
                b_tr,
                b_perm,
                b_curr_unk,
                b_curr_fx,
                b_trunc,
                b_comp1,
                b_comp2,
                b_unc,
            ],
            ledger_pairs=[
                l_ok,
                l_wrong_true,
                l_wrong_dist,
                l_none_dist,
                l_hall,
                l_mal,
                l_conf,
                l_to,
                l_tr,
                l_perm,
                l_curr_unk,
                l_curr_fx,
                l_trunc_true,
                *l_trunc_dists,
                l_comp,
                l_unc,
            ],
            expected_stage4_extended_unique={
                "b_ok": "l_ok",
                "b_wrong": "l_wrong_true",
                "b_hall": "l_hall",
                "b_mal": "l_mal",
                "b_conf": "l_conf",
                "b_to": "l_to",
                "b_tr": "l_tr",
                "b_perm": "l_perm",
                "b_trunc": "l_trunc_true",
                "b_unc": "l_unc",
            },
            expected_competing_groups={"uber_s4": ({"b_comp1", "b_comp2"}, {"l_comp"})},
            expected_unmatched={"b_none", "b_curr_unk", "b_curr_fx"},
            truncated_pool_banks={"b_trunc"},
            currency_blocked_banks={"b_curr_unk", "b_curr_fx"},
        )

        directives = {
            "b_ok": MockAIScenarioDirective("correct_selection", preferred_candidate_id="l_ok"),
            "b_wrong": MockAIScenarioDirective("wrong_in_allowlist", preferred_candidate_id="l_wrong_true"),
            "b_none": MockAIScenarioDirective("legitimate_none"),
            "b_hall": MockAIScenarioDirective("hallucinated_id"),
            "b_mal": MockAIScenarioDirective("malformed_json"),
            "b_conf": MockAIScenarioDirective("invalid_confidence", preferred_candidate_id="l_conf"),
            "b_to": MockAIScenarioDirective("timeout"),
            "b_tr": MockAIScenarioDirective("transient_failure"),
            "b_perm": MockAIScenarioDirective("permanent_failure"),
            "b_trunc": MockAIScenarioDirective("truncated_pool", preferred_candidate_id="l_trunc_true"),
            "b_comp1": MockAIScenarioDirective("competing_selection", preferred_candidate_id="l_comp"),
            "b_comp2": MockAIScenarioDirective("competing_selection", preferred_candidate_id="l_comp"),
            "b_unc": MockAIScenarioDirective("close_competitor_uncertainty", preferred_candidate_id="l_unc"),
        }
        client = DeterministicMockGeminiClient(seed=99, preset="clean", scenario_directives=directives)
        report = run_end_to_end_benchmark(ds.config, dataset=ds, mock_client=client)

        p2 = report.pillars["pillar_2_candidate_retrieval"]
        p4 = report.pillars["pillar_4_stage4_ai"]
        p5 = report.pillars["pillar_5_safety"]

        # Currency pre-gate must prevent calling AI on blocked rows
        called_bank_ids = {c["bank_line_id"] for c in client.calls}
        self.assertNotIn("b_curr_unk", called_bank_ids)
        self.assertNotIn("b_curr_fx", called_bank_ids)
        self.assertEqual(p4["currency_pre_gate_skipped_count"], 2)

        # Top-5 truncation strictly enforced on Stage 4 payload
        trunc_call = next(c for c in client.calls if c["bank_line_id"] == "b_trunc")
        self.assertEqual(len(trunc_call["candidate_ids"]), MAX_AI_CANDIDATES)
        self.assertEqual(p2["gt5_truncated_pool_metrics"]["pool_rows_total"], 1)
        self.assertEqual(p2["gt5_truncated_pool_metrics"]["top_five_recall"], 1.0)

        # AI outcome categories
        cats = p4["ai_output_categories"]
        self.assertEqual(cats["skipped"], 2)
        self.assertEqual(cats["rejected_output"], 3)  # hallucinated_id, malformed_json, invalid_confidence
        self.assertEqual(cats["retryable_error"], 2)  # timeout, transient_failure
        self.assertEqual(cats["permanent_failure"], 1)  # permanent_failure
        self.assertEqual(cats["completed_none"], 1)  # legitimate_none
        self.assertEqual(cats["completed_selected"], 6)  # b_ok, b_wrong, b_trunc, b_comp1, b_comp2, b_unc
        self.assertEqual(p4["ai_error_categories"]["UNKNOWN_CANDIDATE_ID"], 1)
        self.assertEqual(p4["ai_error_categories"]["INVALID_JSON"], 1)
        self.assertEqual(p4["ai_error_categories"]["SCHEMA_VALIDATION_ERROR"], 1)
        self.assertEqual(p4["ai_error_categories"]["TIMEOUT"], 1)
        self.assertEqual(p4["ai_error_categories"]["UPSTREAM_API_ERROR"], 1)
        self.assertEqual(p4["ai_error_categories"]["API_CONFIGURATION_ERROR"], 1)

        # Accuracy, NONE, invalid rejection, wrong-in-allowlist, competing downgrade, uncertainty
        self.assertEqual(p4["none_response_accuracy"], 1.0)
        self.assertGreater(p4["invalid_output_rejection_rate"], 0.0)
        self.assertEqual(p4["wrong_in_allowlist_selection_count"], 1)
        self.assertGreater(p4["wrong_in_allowlist_selection_rate"], 0.0)
        self.assertEqual(p4["conflicted_ledger_ids_count"], 1)
        self.assertEqual(p4["competing_suggestion_downgraded_count"], 2)
        self.assertGreater(p4["competing_suggestion_downgrade_rate"], 0.0)

        # AI never confirms; final distribution contains ai_suggested/needs_review/unmatched only for Stage 4
        final_counts = p4["final_end_to_end_outcome_distribution"]["counts"]
        self.assertEqual(final_counts["auto_matched"], 0)
        self.assertEqual(final_counts["ai_suggested"], 2)  # b_ok and b_trunc
        self.assertEqual(final_counts["needs_review"], 4)  # b_wrong, b_comp1, b_comp2, b_unc
        self.assertEqual(final_counts["unmatched"], 9)  # b_none, b_hall, b_mal, b_conf, b_to, b_tr, b_perm, b_curr_unk, b_curr_fx
        # Safety pillar: all zero
        self.assertEqual(
            p5,
            {
                "one_to_one_violations": 0,
                "currency_safety_violations": 0,
                "sign_direction_violations": 0,
                "rejected_pair_reproposal_violations": 0,
                "ai_auto_confirmation_violations": 0,
            },
        )

    def test_all_presets_end_to_end_safety_and_non_timing_repeatability(self) -> None:
        for preset in DIFFICULTY_PRESETS:
            cfg = build_benchmark_config(seed=42, preset=preset, size="small")
            rep1 = run_end_to_end_benchmark(cfg)
            rep2 = run_end_to_end_benchmark(cfg)

            # Exact repeatability of all non-timing metrics, metadata, and JSON output
            self.assertEqual(
                to_deterministic_json(rep1, include_timing=False),
                to_deterministic_json(rep2, include_timing=False),
                f"Non-deterministic output detected for preset {preset}",
            )

            # Strict zero safety violations
            for inv_name, inv_val in rep1.pillars["pillar_5_safety"].items():
                self.assertEqual(inv_val, 0, f"{preset} violated {inv_name}")

            # Human summary contains disclaimer & key identifiers
            summary = format_human_summary(rep1)
            self.assertIn(preset, summary)
            self.assertIn("do NOT represent real-world production accuracy", summary)

    def test_safety_invariant_detectors_catch_violations_and_json_is_deterministic(self) -> None:
        from app.services.ai_reconciliation import AIAdvisoryDecision
        from app.services.matching_engine import MatchDecision, MatchingEngineResult
        from tests.benchmark.metrics import Stage4RowTrace, evaluate_end_to_end_benchmark

        d = date(2026, 10, 20)
        b1 = _make_bank("b1", d, "VENDOR ONE", "-50.00", currency="USD")
        b2 = _make_bank("b2", d, "VENDOR TWO", "-50.00", currency="USD")
        b3 = _make_bank("b3", d, "VENDOR THREE", "100.00", direction="credit", currency="EUR")
        l1 = _make_ledger("l1", d, "Vendor One", "-50.00", currency="USD")
        l3 = _make_ledger("l3", d, "Vendor Three", "-100.00", direction="debit", currency="USD")

        ds = self._build_focused_dataset(
            banks=[b1, b2, b3],
            ledger_pairs=[l1, l3],
            expected_det_auto={"b1": "l1"},
            expected_unmatched={"b2", "b3"},
            rejected_pairs={("b2", "l1")},
        )

        # Fabricate decisions violating 1-to-1, rejected-pair, currency, sign/direction, and AI confirm
        det_res = MatchingEngineResult(
            decisions=[
                MatchDecision("b1", "l1", "stage_1_exact", "auto_matched", Decimal("99.00"), {}),
                MatchDecision("b2", "l1", "stage_2_amount_date", "auto_matched", Decimal("95.00"), {}),
                MatchDecision("b3", "l3", "stage_3_fuzzy", "needs_review", Decimal("70.00"), {}),
            ],
            total_processed=3,
            auto_matched_count=2,
            review_count=1,
            unmatched_count=0,
            duration_ms=1,
        )
        bad_ai_dec = AIAdvisoryDecision(
            bank_line_id="b3",
            selected_candidate_id="l3",
            decision_status="confirmed",  # type: ignore[arg-type]
            backend_confidence_score=Decimal("90.00"),
            model_confidence_score=Decimal("90.00"),
            evidence={"advisory_only": False, "human_confirmation_required": False},
        )
        traces = {
            "b3": Stage4RowTrace(
                bank_line_id="b3",
                deterministic_status="needs_review",
                deterministic_ledger_id="l3",
                currency_pre_gate_blocked=False,
                stage4_pre_truncation_candidate_ids=(),
                stage4_bounded_candidate_ids=(),
                ai_invoked=True,
                ai_outcome_category="completed_selected",
                ai_error_category=None,
                raw_selected_candidate_id="l3",
                pre_conflict_decision=bad_ai_dec,
                post_conflict_decision=bad_ai_dec,
                final_status="auto_matched",
                final_ledger_id="l3",
            )
        }
        metrics = evaluate_end_to_end_benchmark(
            ds,
            det_res,
            traces,
            set(),
            enforce_safety_assertions=False,
        )
        p5 = metrics["pillar_5_safety"]
        self.assertGreaterEqual(p5["one_to_one_violations"], 1)
        self.assertGreaterEqual(p5["rejected_pair_reproposal_violations"], 1)
        self.assertGreaterEqual(p5["currency_safety_violations"], 1)
        self.assertGreaterEqual(p5["sign_direction_violations"], 1)
        self.assertGreaterEqual(p5["ai_auto_confirmation_violations"], 1)

        with self.assertRaises(AssertionError):
            evaluate_end_to_end_benchmark(
                ds,
                det_res,
                traces,
                set(),
                enforce_safety_assertions=True,
            )


if __name__ == "__main__":
    unittest.main()
