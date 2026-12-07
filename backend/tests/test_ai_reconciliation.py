"""Unit tests for Phase 4 Gemini AI-assisted reconciliation logic and deterministic guardrails.

Uses mocked Gemini JSON outputs and injected clients so every pre-gate, schema validation rule,
independent backend confidence calculation, error classification, and advisory-only invariant
runs deterministically without external network calls or live credentials.
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.ai_reconciliation import (  # noqa: E402
    MAX_AI_CANDIDATES,
    AIBankInput,
    AILedgerCandidateInput,
    build_minimal_ai_request_payload,
    evaluate_ai_suggestion,
    prepare_ai_candidates_for_bank_line,
    resolve_competing_ai_ledger_suggestions,
    resolve_record_currency,
    validate_ai_raw_response,
)
from app.services.gemini_client import (  # noqa: E402
    GeminiClientConfig,
    GeminiPermanentApiError,
    GeminiRateLimitError,
    GeminiResponseValidationError,
    GeminiTimeoutError,
    GeminiTransientApiError,
    GeminiUnavailableError,
    GoogleGeminiDisambiguationClient,
    classify_gemini_sdk_exception,
)
from app.services.normalization import normalize_text  # noqa: E402


def _ai_bank(
    bid: str = "bank-1",
    tx_date: date = date(2026, 10, 12),
    desc: str = "SQ *BLUE BOTTLE COFFEE SFO",
    amount: str = "-145.00",
    direction: str = "debit",
    *,
    ext_id: str | None = None,
    ref: str | None = None,
    acct: str | None = "chk_001",
    has_det_candidate: bool = False,
) -> AIBankInput:
    return AIBankInput(
        id=bid,
        account_identifier=acct,
        external_tx_id=ext_id,
        tx_date=tx_date,
        description_raw=desc,
        description_normalized=normalize_text(desc),
        amount=Decimal(amount),
        direction=direction,  # type: ignore[arg-type]
        reference_number=ref,
        currency="USD",
        current_status="needs_review" if has_det_candidate else "unmatched",
        has_deterministic_candidate=has_det_candidate,
    )


def _ai_ledger(
    lid: str,
    tx_date: date = date(2026, 10, 12),
    counterparty: str = "Blue Bottle Coffee Co",
    amount: str = "-145.00",
    direction: str = "debit",
    *,
    entry_id: str | None = None,
    inv_ref: str | None = None,
    acct: str | None = "chk_001",
    is_reconciled: bool = False,
) -> AILedgerCandidateInput:
    return AILedgerCandidateInput(
        id=lid,
        account_identifier=acct,
        entry_identifier=entry_id or f"LED-{lid.upper()}",
        invoice_reference=inv_ref,
        counterparty_name=counterparty,
        counterparty_normalized=normalize_text(counterparty),
        tx_date=tx_date,
        amount=Decimal(amount),
        direction=direction,  # type: ignore[arg-type]
        currency="USD",
        description=counterparty,
        is_reconciled=is_reconciled,
    )


class Phase4PreGateAndPayloadTests(unittest.TestCase):
    def test_pre_gates_exclude_amount_direction_stream_reconciled_rejected_and_ref_conflicts(self) -> None:
        bank = _ai_bank(
            "b-1",
            date(2026, 10, 12),
            "STRIPE *ACME HOSTING",
            "-250.00",
            "debit",
            ref="INV-200",
            acct="chk_main",
        )
        candidates = [
            _ai_ledger("l-amount-mismatch", date(2026, 10, 12), "Acme Hosting", "-250.01", "debit", acct="chk_main"),
            _ai_ledger("l-dir-mismatch", date(2026, 10, 12), "Acme Hosting", "-250.00", "credit", acct="chk_main"),
            _ai_ledger("l-stream-mismatch", date(2026, 10, 12), "Acme Hosting", "-250.00", "debit", acct="cc_corp"),
            _ai_ledger("l-reconciled", date(2026, 10, 12), "Acme Hosting", "-250.00", "debit", acct="chk_main", is_reconciled=True),
            _ai_ledger("l-active", date(2026, 10, 12), "Acme Hosting", "-250.00", "debit", acct="chk_main"),
            _ai_ledger("l-rejected", date(2026, 10, 12), "Acme Hosting", "-250.00", "debit", acct="chk_main"),
            _ai_ledger("l-inv-conflict", date(2026, 10, 12), "Acme Hosting", "-250.00", "debit", acct="chk_main", inv_ref="INV-999"),
            _ai_ledger("l-date-outside", date(2026, 11, 20), "Acme Hosting", "-250.00", "debit", acct="chk_main"),
            _ai_ledger("l-valid", date(2026, 10, 13), "Acme Cloud Hosting", "-250.00", "debit", acct="chk_main", inv_ref="INV-200"),
        ]

        filtered = prepare_ai_candidates_for_bank_line(
            bank,
            candidates,
            active_ledger_ids={"l-active"},
            rejected_pairs={("b-1", "l-rejected")},
        )
        self.assertEqual([c.id for c in filtered], ["l-valid"])

    def test_pre_gates_enforce_max_5_candidates_and_reject_excess_payload(self) -> None:
        bank = _ai_bank("b-cap", date(2026, 10, 12), "VENDOR PAYMENT", "-100.00", "debit")
        pool = [
            _ai_ledger(f"l-{i}", date(2026, 10, 12), f"Vendor Option {i}", "-100.00", "debit")
            for i in range(8)
        ]

        capped = prepare_ai_candidates_for_bank_line(bank, pool)
        self.assertEqual(len(capped), MAX_AI_CANDIDATES)

        with self.assertRaises(ValueError):
            prepare_ai_candidates_for_bank_line(bank, pool, max_candidates=6)

        with self.assertRaises(GeminiResponseValidationError) as ctx:
            build_minimal_ai_request_payload(bank, pool[:6])
        self.assertEqual(ctx.exception.category, "TOO_MANY_CANDIDATES")

    def test_minimal_payload_contains_no_secrets_or_unrelated_metadata(self) -> None:
        bank = _ai_bank("b-min", date(2026, 10, 12), "AMZN MKTP US*1234", "-89.99", "debit", acct="chk_ops")
        cand = _ai_ledger("l-1", date(2026, 10, 12), "Amazon Marketplace", "-89.99", "debit", acct="chk_ops")
        prepared = prepare_ai_candidates_for_bank_line(bank, [cand])
        payload = build_minimal_ai_request_payload(bank, prepared)

        serialized = json.dumps(payload)
        self.assertNotIn("GEMINI_API_KEY", serialized)
        self.assertNotIn("password", serialized.lower())
        self.assertNotIn("email", serialized.lower())
        self.assertEqual(set(payload.keys()), {"bank_transaction", "candidates"})
        self.assertEqual(len(payload["candidates"]), 1)
        self.assertEqual(payload["candidates"][0]["ledger_entry_id"], "l-1")


class Phase4ValidationAndScoringTests(unittest.TestCase):
    def test_valid_candidate_selection_produces_ai_suggested_never_confirmed(self) -> None:
        bank = _ai_bank("b-ok", date(2026, 10, 12), "BLUE BOTTLE COFFEE", "-48.00", "debit", acct="chk_001")
        cand = _ai_ledger("l-blue", date(2026, 10, 12), "Blue Bottle Coffee", "-48.00", "debit", acct="chk_001")
        prepared = prepare_ai_candidates_for_bank_line(bank, [cand])

        raw = json.dumps(
            {
                "bank_line_id": "b-ok",
                "selected_candidate_id": "l-blue",
                "confidence_score": 94,
                "explanation": "Exact merchant name and same-day settlement align.",
                "supporting_evidence": ["Merchant matches Blue Bottle Coffee", "Same signed amount -48.00"],
                "uncertainty_flags": [],
                "model_identifier": "gemini-4-hydrogen",
            }
        )
        validated = validate_ai_raw_response(
            raw,
            expected_bank_line_id="b-ok",
            allowed_candidate_ids={"l-blue"},
            expected_model_identifier="gemini-4-hydrogen",
        )
        decision = evaluate_ai_suggestion(bank, prepared, validated)

        self.assertEqual(decision.selected_candidate_id, "l-blue")
        self.assertEqual(decision.decision_status, "ai_suggested")
        self.assertNotEqual(decision.decision_status, "confirmed")
        self.assertGreaterEqual(decision.backend_confidence_score, Decimal("85.00"))
        self.assertTrue(decision.evidence["advisory_only"])
        self.assertTrue(decision.evidence["human_confirmation_required"])

    def test_gemini_returning_null_or_none_keeps_unresolved_status(self) -> None:
        bank = _ai_bank("b-none", date(2026, 10, 12), "MISC EXPENSE", "-55.00", "debit", has_det_candidate=True)
        cand = _ai_ledger("l-misc", date(2026, 10, 12), "Unrelated Vendor", "-55.00", "debit")
        prepared = prepare_ai_candidates_for_bank_line(bank, [cand])

        for none_val in (None, "NONE", "none"):
            raw = {
                "bank_line_id": "b-none",
                "selected_candidate_id": none_val,
                "confidence_score": 15,
                "explanation": "Counterparty does not sufficiently match the bank description.",
                "supporting_evidence": ["Amount -55.00 matches, counterparty unrelated"],
                "uncertainty_flags": ["Counterparty mismatch"],
                "model_identifier": "gemini-4-hydrogen",
            }
            validated = validate_ai_raw_response(
                raw,
                expected_bank_line_id="b-none",
                allowed_candidate_ids={"l-misc"},
            )
            self.assertIsNone(validated.selected_candidate_id)
            decision = evaluate_ai_suggestion(bank, prepared, validated)
            self.assertIsNone(decision.selected_candidate_id)
            self.assertEqual(decision.decision_status, "needs_review")

    def test_unknown_candidate_id_rejected(self) -> None:
        raw = json.dumps(
            {
                "bank_line_id": "b-1",
                "selected_candidate_id": "hallucinated-uuid-999",
                "confidence_score": 95,
                "explanation": "Hallucinated ID.",
                "supporting_evidence": ["Claimed match"],
                "uncertainty_flags": [],
                "model_identifier": "gemini-4-hydrogen",
            }
        )
        with self.assertRaises(GeminiResponseValidationError) as ctx:
            validate_ai_raw_response(
                raw,
                expected_bank_line_id="b-1",
                allowed_candidate_ids={"l-real-1", "l-real-2"},
            )
        self.assertEqual(ctx.exception.category, "UNKNOWN_CANDIDATE_ID")
        self.assertFalse(ctx.exception.retryable)

    def test_invalid_json_rejected(self) -> None:
        with self.assertRaises(GeminiResponseValidationError) as ctx:
            validate_ai_raw_response(
                "{not valid json",
                expected_bank_line_id="b-1",
                allowed_candidate_ids={"l-1"},
            )
        self.assertEqual(ctx.exception.category, "INVALID_JSON")
        self.assertFalse(ctx.exception.retryable)

    def test_invalid_confidence_scores_rejected(self) -> None:
        for bad_conf in (-1, 100.5, float("nan"), float("inf"), True, "90"):
            raw = {
                "bank_line_id": "b-1",
                "selected_candidate_id": "l-1",
                "confidence_score": bad_conf,
                "explanation": "Check confidence validation.",
                "supporting_evidence": ["Amount match"],
                "uncertainty_flags": [],
                "model_identifier": "gemini-4-hydrogen",
            }
            with self.assertRaises(GeminiResponseValidationError) as ctx:
                validate_ai_raw_response(
                    raw,
                    expected_bank_line_id="b-1",
                    allowed_candidate_ids={"l-1"},
                )
            self.assertEqual(ctx.exception.category, "SCHEMA_VALIDATION_ERROR")

    def test_missing_required_fields_and_excess_allowlist_rejected(self) -> None:
        incomplete = json.dumps({"bank_line_id": "b-1", "selected_candidate_id": None})
        with self.assertRaises(GeminiResponseValidationError) as ctx:
            validate_ai_raw_response(
                incomplete,
                expected_bank_line_id="b-1",
                allowed_candidate_ids={"l-1"},
            )
        self.assertEqual(ctx.exception.category, "SCHEMA_VALIDATION_ERROR")

        with self.assertRaises(GeminiResponseValidationError) as cap_ctx:
            validate_ai_raw_response(
                "{}",
                expected_bank_line_id="b-1",
                allowed_candidate_ids={"l-1", "l-2", "l-3", "l-4", "l-5", "l-6"},
            )
        self.assertEqual(cap_ctx.exception.category, "TOO_MANY_CANDIDATES")

    def test_backend_caps_overconfident_model_when_ambiguous_or_weak_evidence(self) -> None:
        bank = _ai_bank("b-amb", date(2026, 10, 12), "SQ *COURIER DISPATCH", "-90.00", "debit", acct="chk_001")
        c1 = _ai_ledger("l-1", date(2026, 10, 12), "Alpha Logistics", "-90.00", "debit", acct="chk_001")
        c2 = _ai_ledger("l-2", date(2026, 10, 13), "Alpha Freight", "-90.00", "debit", acct="chk_001")
        prepared = prepare_ai_candidates_for_bank_line(bank, [c1, c2])

        # Model claims 100% confidence even though deterministic similarity is weak & competitors tie
        raw = {
            "bank_line_id": "b-amb",
            "selected_candidate_id": "l-1",
            "confidence_score": 100,
            "explanation": "Selected first candidate despite close competitor.",
            "supporting_evidence": ["Same amount and close date"],
            "uncertainty_flags": ["Two similar Alpha counterparties"],
            "model_identifier": "gemini-4-hydrogen",
        }
        validated = validate_ai_raw_response(
            raw,
            expected_bank_line_id="b-amb",
            allowed_candidate_ids={"l-1", "l-2"},
        )
        decision = evaluate_ai_suggestion(bank, prepared, validated)
        # Backend refuses to elevate to ai_suggested when ambiguity/uncertainty is present
        self.assertEqual(decision.decision_status, "needs_review")
        self.assertLess(decision.backend_confidence_score, Decimal("85.00"))

    def test_pre_gate_excludes_currency_mismatch_and_weak_pick_preserves_deterministic_candidate(self) -> None:
        bank_usd = _ai_bank("b-fx", date(2026, 10, 12), "CLOUD HOSTING", "-100.00", "debit")
        eur_entry = AILedgerCandidateInput(
            id="l-eur",
            account_identifier="chk_001",
            entry_identifier="LED-EUR",
            invoice_reference=None,
            counterparty_name="Cloud Hosting",
            counterparty_normalized=normalize_text("Cloud Hosting"),
            tx_date=date(2026, 10, 12),
            amount=Decimal("-100.00"),
            direction="debit",
            currency="EUR",
        )
        usd_entry = _ai_ledger("l-usd", date(2026, 10, 12), "Cloud Hosting", "-100.00", "debit")
        self.assertEqual(
            [c.id for c in prepare_ai_candidates_for_bank_line(bank_usd, [eur_entry, usd_entry])],
            ["l-usd"],
        )

        # Weak AI pick (< ai_review_threshold) with existing deterministic candidate returns None
        bank_det = _ai_bank(
            "b-det",
            date(2026, 10, 12),
            "WIRE TRANSFER ACME",
            "-100.00",
            "debit",
            acct=None,
            has_det_candidate=True,
        )
        stale_cand = _ai_ledger(
            "l-stale",
            date(2026, 10, 26),
            "Unrelated Merchant",
            "-100.00",
            "debit",
            acct=None,
        )
        prepared_det = prepare_ai_candidates_for_bank_line(bank_det, [stale_cand], max_date_window_days=14)
        weak_raw = {
            "bank_line_id": "b-det",
            "selected_candidate_id": "l-stale",
            "confidence_score": 10,
            "explanation": "Very weak tentative link.",
            "supporting_evidence": ["Amount -100.00 matches"],
            "uncertainty_flags": [],
            "model_identifier": "gemini-4-hydrogen",
        }
        validated_weak = validate_ai_raw_response(
            weak_raw,
            expected_bank_line_id="b-det",
            allowed_candidate_ids={"l-stale"},
        )
        decision_weak = evaluate_ai_suggestion(bank_det, prepared_det, validated_weak)
        self.assertLess(decision_weak.backend_confidence_score, Decimal("60.00"))
        self.assertEqual(decision_weak.decision_status, "needs_review")
        self.assertIsNone(decision_weak.selected_candidate_id)


class Phase4ErrorClassificationTests(unittest.TestCase):
    def test_missing_api_key_raises_non_retryable_unavailable_error(self) -> None:
        client = GoogleGeminiDisambiguationClient(
            GeminiClientConfig(api_key=None, model_name="gemini-4-hydrogen", timeout_seconds=20.0)
        )
        with self.assertRaises(GeminiUnavailableError) as ctx:
            client.generate_disambiguation_json({"bank_transaction": {}, "candidates": []})
        self.assertEqual(ctx.exception.category, "MISSING_CREDENTIALS")
        self.assertFalse(ctx.exception.retryable)

    def test_timeout_and_rate_limit_errors_are_retryable_while_4xx_config_errors_are_permanent(self) -> None:
        timeout_err = classify_gemini_sdk_exception(TimeoutError("Read timed out after 20s"))
        self.assertIsInstance(timeout_err, GeminiTimeoutError)
        self.assertTrue(timeout_err.retryable)
        self.assertEqual(timeout_err.category, "TIMEOUT")

        class _RateLimitSdkError(Exception):
            status_code = 429

        rate_err = classify_gemini_sdk_exception(_RateLimitSdkError("RESOURCE_EXHAUSTED"))
        self.assertIsInstance(rate_err, GeminiRateLimitError)
        self.assertTrue(rate_err.retryable)
        self.assertEqual(rate_err.category, "RATE_LIMITED")

        class _ServerSdkError(Exception):
            status_code = 503

        transient_err = classify_gemini_sdk_exception(_ServerSdkError("Service unavailable"))
        self.assertIsInstance(transient_err, GeminiTransientApiError)
        self.assertTrue(transient_err.retryable)

        class _AuthSdkError(Exception):
            status_code = 403

        perm_err = classify_gemini_sdk_exception(_AuthSdkError("PERMISSION_DENIED"))
        self.assertIsInstance(perm_err, GeminiPermanentApiError)
        self.assertFalse(perm_err.retryable)


class Phase4CompetingSuggestionsTests(unittest.TestCase):
    def _build_strong_decision(self, bank_id: str, ledger_id: str) -> object:
        bank = _ai_bank(bank_id, date(2026, 10, 12), "BLUE BOTTLE COFFEE", "-48.00", "debit", acct="chk_001")
        cand = _ai_ledger(ledger_id, date(2026, 10, 12), "Blue Bottle Coffee", "-48.00", "debit", acct="chk_001")
        prepared = prepare_ai_candidates_for_bank_line(bank, [cand])
        raw = {
            "bank_line_id": bank_id,
            "selected_candidate_id": ledger_id,
            "confidence_score": 96,
            "explanation": f"High confidence match from {bank_id} to {ledger_id}.",
            "supporting_evidence": ["Exact amount -48.00", "Exact merchant match"],
            "uncertainty_flags": [],
            "model_identifier": "gemini-4-hydrogen",
        }
        validated = validate_ai_raw_response(
            raw,
            expected_bank_line_id=bank_id,
            allowed_candidate_ids={ledger_id},
        )
        decision = evaluate_ai_suggestion(bank, prepared, validated)
        self.assertEqual(decision.decision_status, "ai_suggested")
        return decision

    def test_two_competing_bank_lines_for_same_ledger_downgrade_to_needs_review(self) -> None:
        d_a = self._build_strong_decision("bank-a", "ledger-shared")
        d_b = self._build_strong_decision("bank-b", "ledger-shared")

        resolved, conflicted_ledgers = resolve_competing_ai_ledger_suggestions([d_a, d_b])
        self.assertEqual(conflicted_ledgers, {"ledger-shared"})
        self.assertEqual(len(resolved), 2)
        self.assertEqual(sum(1 for d in resolved if d.decision_status == "ai_suggested"), 0)

        for dec, expected_other in zip(resolved, ("bank-b", "bank-a")):
            self.assertEqual(dec.decision_status, "needs_review")
            self.assertLessEqual(dec.backend_confidence_score, Decimal("80.00"))
            self.assertLess(dec.backend_confidence_score, Decimal("85.00"))
            self.assertTrue(dec.evidence["competing_ledger_conflict"])
            self.assertEqual(dec.evidence["competing_bank_line_ids"], [expected_other])
            self.assertIn("Conflict Detected:", dec.evidence["ai_explanation"])
            self.assertTrue(
                any("Competing AI suggestion:" in f for f in dec.evidence["ai_uncertainty_flags"])
            )

        # Calling conflict resolution again remains idempotent without drifting scores downward.
        resolved_again, conflicted_again = resolve_competing_ai_ledger_suggestions(resolved)
        self.assertEqual(conflicted_again, {"ledger-shared"})
        self.assertEqual(
            [d.backend_confidence_score for d in resolved_again],
            [d.backend_confidence_score for d in resolved],
        )

    def test_three_competing_bank_lines_plus_non_competing_and_prior_suggested_collision(self) -> None:
        d_1 = self._build_strong_decision("bank-1", "ledger-target")
        d_2 = self._build_strong_decision("bank-2", "ledger-target")
        d_3 = self._build_strong_decision("bank-3", "ledger-target")
        d_clean = self._build_strong_decision("bank-4", "ledger-unique")

        resolved, conflicted = resolve_competing_ai_ledger_suggestions([d_1, d_2, d_3, d_clean])
        self.assertEqual(conflicted, {"ledger-target"})
        by_bank = {d.bank_line_id: d for d in resolved}

        for bid in ("bank-1", "bank-2", "bank-3"):
            self.assertEqual(by_bank[bid].decision_status, "needs_review")
            self.assertLess(by_bank[bid].backend_confidence_score, Decimal("85.00"))
            self.assertTrue(by_bank[bid].evidence["competing_ledger_conflict"])
            self.assertEqual(len(by_bank[bid].evidence["competing_bank_line_ids"]), 2)

        self.assertEqual(by_bank["bank-4"].decision_status, "ai_suggested")
        self.assertFalse(by_bank["bank-4"].evidence.get("competing_ledger_conflict", False))

        # Cross-pass collision with an existing open ai_suggested proposal on ledger-unique
        cross_resolved, cross_conflicted = resolve_competing_ai_ledger_suggestions(
            [d_clean],
            already_suggested_ledger_map={"ledger-unique": {"bank-prior"}},
        )
        self.assertEqual(cross_conflicted, {"ledger-unique"})
        self.assertEqual(cross_resolved[0].decision_status, "needs_review")
        self.assertEqual(cross_resolved[0].evidence["competing_bank_line_ids"], ["bank-prior"])


class Phase4CurrencySafeguardTests(unittest.TestCase):
    def test_resolve_record_currency_respects_source_row_and_flags_unknown(self) -> None:
        self.assertEqual(resolve_record_currency(None, "usd"), "USD")
        self.assertEqual(resolve_record_currency({"Amount": "-10.00"}, "gbp"), "GBP")
        self.assertEqual(resolve_record_currency({"Currency": "eur"}, "USD"), "EUR")
        self.assertEqual(resolve_record_currency({"CCY": " cad "}, "USD"), "CAD")
        self.assertEqual(resolve_record_currency({"currency_code": "???"}, "USD"), "UNKNOWN")
        self.assertEqual(resolve_record_currency({"tx_currency": "EURO"}, "USD"), "UNKNOWN")
        self.assertEqual(resolve_record_currency(None, "BAD1"), "UNKNOWN")

    def test_prepare_candidates_blocks_mismatched_and_unknown_currencies(self) -> None:
        bank_usd = _ai_bank("b-usd", date(2026, 10, 12), "ACME", "-50.00", "debit")
        bank_unk = AIBankInput(
            id="b-unk",
            account_identifier="chk_001",
            external_tx_id=None,
            tx_date=date(2026, 10, 12),
            description_raw="ACME",
            description_normalized="acme",
            amount=Decimal("-50.00"),
            direction="debit",
            reference_number=None,
            currency="UNKNOWN",
        )
        cand_usd = _ai_ledger("l-usd", date(2026, 10, 12), "Acme", "-50.00", "debit")
        cand_eur = AILedgerCandidateInput(
            id="l-eur",
            account_identifier="chk_001",
            entry_identifier="LED-EUR",
            invoice_reference=None,
            counterparty_name="Acme",
            counterparty_normalized="acme",
            tx_date=date(2026, 10, 12),
            amount=Decimal("-50.00"),
            direction="debit",
            currency="EUR",
        )
        cand_unk = AILedgerCandidateInput(
            id="l-unk",
            account_identifier="chk_001",
            entry_identifier="LED-UNK",
            invoice_reference=None,
            counterparty_name="Acme",
            counterparty_normalized="acme",
            tx_date=date(2026, 10, 12),
            amount=Decimal("-50.00"),
            direction="debit",
            currency="UNK",
        )
        self.assertEqual(
            [c.id for c in prepare_ai_candidates_for_bank_line(bank_usd, [cand_usd, cand_eur, cand_unk])],
            ["l-usd"],
        )
        self.assertEqual(prepare_ai_candidates_for_bank_line(bank_unk, [cand_usd, cand_unk]), [])


class Phase4ConfidencePenaltyBoundaryTests(unittest.TestCase):
    def _candidate(
        self,
        cid: str,
        *,
        fuzzy_score: float,
        date_delta_days: int,
        account_matched: bool = True,
    ) -> AILedgerCandidateInput:
        return AILedgerCandidateInput(
            id=cid,
            account_identifier="chk_001",
            entry_identifier=f"LED-{cid.upper()}",
            invoice_reference=None,
            counterparty_name=f"Vendor {cid}",
            counterparty_normalized=f"vendor {cid}",
            tx_date=date(2026, 10, 12),
            amount=Decimal("-100.00"),
            direction="debit",
            currency="USD",
            description=f"Vendor {cid}",
            is_reconciled=False,
            deterministic_fuzzy_score=fuzzy_score,
            date_delta_days=date_delta_days,
            account_stream_matched=account_matched,
        )

    def _evaluate(
        self,
        candidates: list[AILedgerCandidateInput],
        *,
        selected_id: str = "sel",
        model_confidence: float = 100,
        uncertainty_flags: list[str] | None = None,
    ):
        bank = _ai_bank("b-bound", date(2026, 10, 12), "ACME CLOUD INC", "-100.00", "debit", acct="chk_001")
        raw = {
            "bank_line_id": "b-bound",
            "selected_candidate_id": selected_id,
            "confidence_score": model_confidence,
            "explanation": "Boundary evaluation test case.",
            "supporting_evidence": ["Exact -100.00 debit parity"],
            "uncertainty_flags": [] if uncertainty_flags is None else uncertainty_flags,
            "model_identifier": "gemini-4-hydrogen",
        }
        validated = validate_ai_raw_response(
            raw,
            expected_bank_line_id="b-bound",
            allowed_candidate_ids={c.id for c in candidates},
        )
        return evaluate_ai_suggestion(bank, candidates, validated)

    def test_exact_10_point_fuzzy_difference_does_not_trigger_close_competitor_penalty(self) -> None:
        sel = self._candidate("sel", fuzzy_score=95.0, date_delta_days=0)
        comp = self._candidate("comp", fuzzy_score=85.0, date_delta_days=0)
        decision = self._evaluate([sel, comp])

        self.assertEqual(decision.decision_status, "ai_suggested")
        self.assertEqual(decision.backend_confidence_score, Decimal("99.00"))
        self.assertFalse(decision.evidence["backend_score_breakdown"]["ambiguity_or_uncertainty_capped"])

    def test_just_below_10_point_fuzzy_difference_triggers_penalty_and_needs_review(self) -> None:
        sel = self._candidate("sel", fuzzy_score=95.0, date_delta_days=0)
        comp = self._candidate("comp", fuzzy_score=85.01, date_delta_days=0)
        decision = self._evaluate([sel, comp])

        # base = 99.00 -> min(99.00 - 12.00, 85.00 - 5.00) = 80.00
        self.assertEqual(decision.decision_status, "needs_review")
        self.assertEqual(decision.backend_confidence_score, Decimal("80.00"))
        self.assertLess(decision.backend_confidence_score, Decimal("85.00"))
        self.assertTrue(decision.evidence["backend_score_breakdown"]["ambiguity_or_uncertainty_capped"])

    def test_exact_2_days_difference_triggers_close_competitor_penalty(self) -> None:
        sel = self._candidate("sel", fuzzy_score=95.0, date_delta_days=0)
        comp = self._candidate("comp", fuzzy_score=90.0, date_delta_days=2)
        decision = self._evaluate([sel, comp])

        self.assertEqual(decision.decision_status, "needs_review")
        self.assertEqual(decision.backend_confidence_score, Decimal("80.00"))
        self.assertLess(decision.backend_confidence_score, Decimal("85.00"))
        self.assertTrue(decision.evidence["backend_score_breakdown"]["ambiguity_or_uncertainty_capped"])

    def test_just_above_2_days_difference_3_days_does_not_trigger_penalty(self) -> None:
        sel = self._candidate("sel", fuzzy_score=95.0, date_delta_days=0)
        comp = self._candidate("comp", fuzzy_score=90.0, date_delta_days=3)
        decision = self._evaluate([sel, comp])

        self.assertEqual(decision.decision_status, "ai_suggested")
        self.assertEqual(decision.backend_confidence_score, Decimal("99.00"))
        self.assertFalse(decision.evidence["backend_score_breakdown"]["ambiguity_or_uncertainty_capped"])

    def test_empty_uncertainty_flags_applies_no_penalty(self) -> None:
        sel = self._candidate("sel", fuzzy_score=95.0, date_delta_days=0)
        for flags in ([], ["   "]):
            decision = self._evaluate([sel], uncertainty_flags=flags)
            self.assertEqual(decision.decision_status, "ai_suggested")
            self.assertEqual(decision.backend_confidence_score, Decimal("99.00"))
            self.assertFalse(decision.evidence["backend_score_breakdown"]["ambiguity_or_uncertainty_capped"])

    def test_single_uncertainty_flag_applies_penalty_and_never_promotes(self) -> None:
        sel = self._candidate("sel", fuzzy_score=95.0, date_delta_days=0)
        decision = self._evaluate([sel], uncertainty_flags=["Abbreviated merchant descriptor"])

        self.assertEqual(decision.decision_status, "needs_review")
        self.assertEqual(decision.backend_confidence_score, Decimal("80.00"))
        self.assertLess(decision.backend_confidence_score, Decimal("85.00"))
        self.assertTrue(decision.evidence["backend_score_breakdown"]["ambiguity_or_uncertainty_capped"])

    def test_multiple_uncertainty_flags_and_combined_competitor_penalty_match_non_stacking_rule(self) -> None:
        sel = self._candidate("sel", fuzzy_score=95.0, date_delta_days=0)
        comp = self._candidate("comp", fuzzy_score=91.0, date_delta_days=1)

        multi_only = self._evaluate(
            [sel],
            uncertainty_flags=["Flag 1", "Flag 2", "Flag 3"],
        )
        both_conditions = self._evaluate(
            [sel, comp],
            uncertainty_flags=["Flag 1", "Flag 2", "Flag 3"],
        )

        # Also check a mid-score case (below 80 cap) where -12.0 subtraction is directly visible
        # sel_mid: 35 + 25*(1 - 5/15) + 20*0.6 + 5 + 15*0.8 = 35 + 16.6667 + 12 + 5 + 12 = 80.6667 -> -12 = 68.67
        sel_mid = self._candidate("sel", fuzzy_score=60.0, date_delta_days=5)
        comp_mid = self._candidate("comp", fuzzy_score=58.0, date_delta_days=6)
        mid_both = self._evaluate(
            [sel_mid, comp_mid],
            model_confidence=80,
            uncertainty_flags=["Flag 1", "Flag 2"],
        )

        for d in (multi_only, both_conditions, mid_both):
            self.assertEqual(d.decision_status, "needs_review")
            self.assertLess(d.backend_confidence_score, Decimal("85.00"))
            self.assertTrue(d.evidence["backend_score_breakdown"]["ambiguity_or_uncertainty_capped"])

        self.assertEqual(multi_only.backend_confidence_score, Decimal("80.00"))
        self.assertEqual(both_conditions.backend_confidence_score, Decimal("80.00"))
        self.assertEqual(mid_both.backend_confidence_score, Decimal("68.67"))


if __name__ == "__main__":
    unittest.main()
