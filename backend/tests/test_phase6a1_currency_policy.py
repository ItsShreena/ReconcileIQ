"""Pure-Python unit tests for Phase 6A.1 deterministic & AI currency safety."""
from __future__ import annotations

import ast
import os
import pathlib
import sys
import unittest
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.ai_reconciliation import (  # noqa: E402
    AIBankInput,
    AILedgerCandidateInput,
    build_minimal_ai_request_payload,
    prepare_ai_candidates_for_bank_line,
)
from app.services.ai_reconciliation import (
    resolve_record_currency as ai_resolve_record_currency,
)
from app.services.currency_policy import (  # noqa: E402
    CURRENCY_FIELD_KEYS,
    UNKNOWN_CURRENCY,
    check_currency_compatibility,
    is_valid_iso4217_currency,
    normalize_currency_code,
    resolve_record_currency,
    resolve_record_currency_details,
)
from app.services.matching_engine import (  # noqa: E402
    BankCandidateInput,
    LedgerCandidateInput,
    MatchingConfig,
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
    currency: str | None = "USD",
    ext_id: str | None = None,
    ref: str | None = None,
    acct: str | None = None,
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
    currency: str | None = "USD",
    entry_id: str | None = None,
    inv_ref: str | None = None,
    acct: str | None = None,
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


class SharedCurrencyResolutionTests(unittest.TestCase):
    def test_supported_aliases_and_lowercase_normalization(self) -> None:
        self.assertEqual(
            CURRENCY_FIELD_KEYS,
            frozenset({"currency", "ccy", "currency_code", "iso_currency", "tx_currency"}),
        )
        # Re-export from ai_reconciliation must match shared policy identically.
        self.assertIs(ai_resolve_record_currency, resolve_record_currency)

        for key in ("currency", "CCY", "Currency Code", "iso_currency", "tx_currency"):
            resolved = resolve_record_currency({key: "  inr  "}, "USD")
            self.assertEqual(resolved, "INR")

        self.assertEqual(normalize_currency_code(" usd "), "USD")
        self.assertEqual(normalize_currency_code("eur"), "EUR")
        self.assertTrue(is_valid_iso4217_currency("INR"))

    def test_invalid_three_char_and_malformed_codes_blocked_as_unknown(self) -> None:
        bad_values = ("ZZZ", "UNK", "XXX", "XTS", "BAD", "FOO", "12A", "U$D", "???", "EURO", "US", "USDX", "")
        for bad in bad_values:
            self.assertEqual(normalize_currency_code(bad), UNKNOWN_CURRENCY, bad)
            self.assertEqual(resolve_record_currency({"currency": bad}, "USD"), UNKNOWN_CURRENCY, bad)
            res = check_currency_compatibility(bad, "USD")
            self.assertFalse(res.compatible)
            self.assertEqual(res.exclusion_reason, "currency_unknown")

    def test_conflicting_aliases_in_same_source_row_resolve_to_unknown_and_flag_conflict(self) -> None:
        details = resolve_record_currency_details(
            {"currency": "USD", "tx_currency": "EUR", "Amount": "-100.00"},
            "USD",
        )
        self.assertEqual(details.code, UNKNOWN_CURRENCY)
        self.assertEqual(details.source, "conflict")
        self.assertTrue(details.conflict_detected)

        # Mixed valid + malformed alias must also conservatively return UNKNOWN without fallback.
        mixed_malformed = resolve_record_currency_details(
            {"currency": "USD", "ccy": "???"},
            "USD",
        )
        self.assertEqual(mixed_malformed.code, UNKNOWN_CURRENCY)
        self.assertEqual(mixed_malformed.source, "malformed")

    def test_workspace_base_currency_fallback_rules_and_no_symbol_or_description_inference(self) -> None:
        # Valid fallback only when source_row lacks any currency column or is None.
        fb_none = resolve_record_currency_details(None, "inr")
        self.assertEqual(fb_none.code, "INR")
        self.assertEqual(fb_none.source, "workspace_fallback")

        # Must NEVER infer EUR from description or euro symbol when workspace currency is USD.
        no_col_row = {"Description": "EUR WIRE PAYMENT €100.00", "Amount": "€100.00"}
        fb_row = resolve_record_currency_details(no_col_row, "usd")
        self.assertEqual(fb_row.code, "USD")
        self.assertEqual(fb_row.source, "workspace_fallback")

        # When CSV declares a currency column whose cell is blank on this row, do NOT fall back!
        blank_cell = resolve_record_currency_details({"Currency": "", "Amount": "-100.00"}, "USD")
        self.assertEqual(blank_cell.code, UNKNOWN_CURRENCY)
        self.assertEqual(blank_cell.source, "missing")

        # Malformed workspace_currency never fabricates certainty.
        bad_ws = resolve_record_currency_details({"Amount": "-100.00"}, "BAD1")
        self.assertEqual(bad_ws.code, UNKNOWN_CURRENCY)
        self.assertEqual(bad_ws.source, "missing")


class DeterministicCurrencyGateTests(unittest.TestCase):
    def test_usd_and_inr_same_currency_eligible(self) -> None:
        banks = [
            _bank("b_usd", date(2026, 10, 1), "AWS CLOUD", "-420.00", "debit", ref="INV-1", currency="usd"),
            _bank("b_inr", date(2026, 10, 2), "RAZORPAY PAYOUT", "15000.00", "credit", ref="INV-2", currency="inr"),
        ]
        ledgers = [
            _ledger("l_usd", date(2026, 10, 1), "AWS", "-420.00", "debit", inv_ref="INV-1", currency="USD"),
            _ledger("l_inr", date(2026, 10, 2), "Razorpay", "15000.00", "credit", inv_ref="INV-2", currency="INR"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        by_bank = {d.bank_line_id: d for d in res.decisions}

        self.assertEqual(by_bank["b_usd"].status, "auto_matched")
        self.assertEqual(by_bank["b_usd"].ledger_entry_id, "l_usd")
        self.assertEqual(by_bank["b_usd"].evidence["currency"], "USD")
        self.assertTrue(by_bank["b_usd"].evidence["currency_matched"])

        self.assertEqual(by_bank["b_inr"].status, "auto_matched")
        self.assertEqual(by_bank["b_inr"].ledger_entry_id, "l_inr")
        self.assertEqual(by_bank["b_inr"].evidence["currency"], "INR")
        self.assertTrue(by_bank["b_inr"].evidence["currency_matched"])

    def test_eur_vs_usd_blocked_across_exact_ref_amount_date_and_fuzzy_stages(self) -> None:
        banks = [
            # Stage 1 trap: identical ext_id, ref, amount, direction, date, description — ONLY currency differs.
            _bank(
                "b_stage1_fx",
                date(2026, 10, 1),
                "ACME CLOUD INV-1001",
                "-420.00",
                "debit",
                ext_id="TX-1001",
                ref="INV-1001",
                currency="EUR",
            ),
            # Stage 2 trap: exact amount + date + counterparty name — ONLY currency differs.
            _bank(
                "b_stage2_fx",
                date(2026, 10, 5),
                "DIGITALOCEAN",
                "-180.00",
                "debit",
                currency="GBP",
            ),
            # Stage 3 trap: strong fuzzy match — ONLY currency differs.
            _bank(
                "b_stage3_fx",
                date(2026, 10, 10),
                "NORTHWND LOGISTCS",
                "-640.00",
                "debit",
                currency="EUR",
            ),
        ]
        ledgers = [
            _ledger(
                "l_stage1_usd",
                date(2026, 10, 1),
                "Acme Cloud",
                "-420.00",
                "debit",
                entry_id="TX-1001",
                inv_ref="INV-1001",
                currency="USD",
            ),
            _ledger(
                "l_stage2_usd",
                date(2026, 10, 5),
                "DigitalOcean",
                "-180.00",
                "debit",
                currency="USD",
            ),
            _ledger(
                "l_stage3_usd",
                date(2026, 10, 10),
                "Northwind Logistics",
                "-640.00",
                "debit",
                currency="USD",
            ),
        ]
        res = run_deterministic_matching(banks, ledgers)
        by_bank = {d.bank_line_id: d for d in res.decisions}

        for bid in ("b_stage1_fx", "b_stage2_fx", "b_stage3_fx"):
            dec = by_bank[bid]
            self.assertEqual(dec.status, "unmatched", bid)
            self.assertIsNone(dec.ledger_entry_id, bid)
            self.assertEqual(dec.confidence_score, Decimal("0.00"), bid)
            self.assertTrue(dec.evidence.get("currency_blocked"), bid)
            self.assertEqual(dec.evidence.get("currency_exclusion_reasons"), ["currency_mismatch"], bid)

    def test_missing_or_invalid_three_char_currency_conservatively_blocked(self) -> None:
        banks = [
            # Both missing currency (None vs None) -> never matches!
            _bank("b_both_missing", date(2026, 10, 1), "ACME CORP", "-100.00", "debit", ref="INV-10", currency=None),
            # Only bank missing currency -> blocked
            _bank("b_one_missing", date(2026, 10, 2), "ACME CORP", "-200.00", "debit", ref="INV-20", currency=None),
            # Only ledger missing currency -> blocked
            _bank("b_ledger_missing", date(2026, 10, 3), "ACME CORP", "-300.00", "debit", ref="INV-30", currency="USD"),
            # Invalid 3-char code -> blocked
            _bank("b_bad_3char", date(2026, 10, 4), "ACME CORP", "-400.00", "debit", ref="INV-40", currency="ZZZ"),
        ]
        ledgers = [
            _ledger("l_both_missing", date(2026, 10, 1), "Acme Corp", "-100.00", "debit", inv_ref="INV-10", currency=None),
            _ledger("l_one_missing", date(2026, 10, 2), "Acme Corp", "-200.00", "debit", inv_ref="INV-20", currency="USD"),
            _ledger("l_ledger_missing", date(2026, 10, 3), "Acme Corp", "-300.00", "debit", inv_ref="INV-30", currency=None),
            _ledger("l_bad_3char", date(2026, 10, 4), "Acme Corp", "-400.00", "debit", inv_ref="INV-40", currency="ZZZ"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        by_bank = {d.bank_line_id: d for d in res.decisions}

        for bid in ("b_both_missing", "b_one_missing", "b_ledger_missing", "b_bad_3char"):
            dec = by_bank[bid]
            self.assertEqual(dec.status, "unmatched", bid)
            self.assertIsNone(dec.ledger_entry_id, bid)
            self.assertTrue(dec.evidence.get("currency_blocked"), bid)
            self.assertEqual(dec.evidence.get("currency_exclusion_reasons"), ["currency_unknown"], bid)

    def test_mismatched_currency_competitor_never_causes_false_ambiguity_or_downgrade(self) -> None:
        banks = [
            _bank("b_usd", date(2026, 10, 6), "ACME SUPPLIES", "-120.00", "debit", ref="INV-50", currency="USD"),
        ]
        ledgers = [
            _ledger("l_usd", date(2026, 10, 6), "Acme Supplies", "-120.00", "debit", inv_ref="INV-50", currency="USD"),
            # Identical everything except EUR: must be filtered before ambiguity check!
            _ledger("l_eur", date(2026, 10, 6), "Acme Supplies", "-120.00", "debit", inv_ref="INV-50", currency="EUR"),
        ]
        res = run_deterministic_matching(banks, ledgers)
        self.assertEqual(res.auto_matched_count, 1)
        self.assertEqual(res.decisions[0].ledger_entry_id, "l_usd")
        self.assertEqual(res.decisions[0].status, "auto_matched")

    def test_stage_thresholds_and_confidence_scores_unchanged_for_compatible_currencies(self) -> None:
        bank_usd = _bank("b1", date(2026, 10, 6), "ACME SUPPLIES", "-120.00", "debit", currency="USD")
        ledger_usd = _ledger("l1", date(2026, 10, 5), "Acme Supplies", "-120.00", "debit", currency="USD")
        bank_inr = _bank("b1", date(2026, 10, 6), "ACME SUPPLIES", "-120.00", "debit", currency="INR")
        ledger_inr = _ledger("l1", date(2026, 10, 5), "Acme Supplies", "-120.00", "debit", currency="INR")

        res_usd = run_deterministic_matching([bank_usd], [ledger_usd], config=MatchingConfig())
        res_inr = run_deterministic_matching([bank_inr], [ledger_inr], config=MatchingConfig())
        self.assertEqual(res_usd.decisions[0].confidence_score, res_inr.decisions[0].confidence_score)
        self.assertEqual(res_usd.decisions[0].match_stage, "stage_2_amount_date")
        self.assertEqual(res_usd.decisions[0].status, "auto_matched")


class Stage4AICurrencyCompatibilityTests(unittest.TestCase):
    def _ai_bank(self, currency: str) -> AIBankInput:
        return AIBankInput(
            id="b-ai",
            account_identifier="chk_01",
            external_tx_id=None,
            tx_date=date(2026, 10, 12),
            description_raw="BLUE BOTTLE COFFEE SFO",
            description_normalized=normalize_text("BLUE BOTTLE COFFEE SFO"),
            amount=Decimal("-48.00"),
            direction="debit",
            reference_number=None,
            currency=currency,
        )

    def _ai_ledger(self, lid: str, currency: str) -> AILedgerCandidateInput:
        return AILedgerCandidateInput(
            id=lid,
            account_identifier="chk_01",
            entry_identifier=f"LED-{lid}",
            invoice_reference=None,
            counterparty_name="Blue Bottle Coffee",
            counterparty_normalized=normalize_text("Blue Bottle Coffee"),
            tx_date=date(2026, 10, 12),
            amount=Decimal("-48.00"),
            direction="debit",
            currency=currency,
            description="Blue Bottle Coffee",
        )

    def test_prepare_ai_candidates_uses_shared_iso_validation_and_normalizes_lowercase(self) -> None:
        bank_inr = self._ai_bank("inr")
        candidates = [
            self._ai_ledger("l-eur", "EUR"),
            self._ai_ledger("l-bad-3", "ZZZ"),
            self._ai_ledger("l-unk", "UNKNOWN"),
            self._ai_ledger("l-inr", "INR"),
        ]
        prepared = prepare_ai_candidates_for_bank_line(bank_inr, candidates)
        self.assertEqual([c.id for c in prepared], ["l-inr"])
        self.assertEqual(prepared[0].currency, "INR")

        payload = build_minimal_ai_request_payload(bank_inr, prepared)
        self.assertEqual(payload["bank_transaction"]["currency"], "INR")
        self.assertEqual(payload["candidates"][0]["currency"], "INR")

    def test_prepare_ai_candidates_blocks_invalid_three_char_bank_currency(self) -> None:
        bank_zzz = self._ai_bank("ZZZ")
        self.assertEqual(
            prepare_ai_candidates_for_bank_line(bank_zzz, [self._ai_ledger("l-zzz", "ZZZ")]),
            [],
        )

    def test_ai_service_never_calls_gemini_when_all_candidates_excluded_by_currency(self) -> None:
        # Structural check on execute_ai_reconciliation_run verifying `continue` before Gemini call
        # when prepare_ai_candidates_for_bank_line returns empty list, plus functional pre-gate check.
        bank_eur = self._ai_bank("EUR")
        prepared = prepare_ai_candidates_for_bank_line(bank_eur, [self._ai_ledger("l-usd", "USD")])
        self.assertEqual(prepared, [])

        svc_path = (
            pathlib.Path(__file__).resolve().parents[1]
            / "app"
            / "services"
            / "ai_reconciliation_service.py"
        )
        source = svc_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        # Locate `if not candidates:` guard preceding `client.generate_disambiguation_json`
        self.assertLess(
            source.index("if not candidates:"),
            source.index("client.generate_disambiguation_json"),
        )
        # Ensure AST confirms `continue` inside `if not candidates:`
        found_guard = False
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.If)
                and isinstance(node.test, ast.UnaryOp)
                and isinstance(node.test.op, ast.Not)
                and isinstance(node.test.operand, ast.Name)
                and node.test.operand.id == "candidates"
            ):
                if any(isinstance(stmt, ast.Continue) for stmt in node.body):
                    found_guard = True
                    break
        self.assertTrue(found_guard)


if __name__ == "__main__":
    unittest.main()
