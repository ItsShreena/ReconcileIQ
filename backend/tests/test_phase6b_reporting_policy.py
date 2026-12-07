"""Pure-Python unit tests for Phase 6B reporting policy, Decimal aggregation, and CSV hardening."""
from __future__ import annotations

import csv
import io
import unittest
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from app.services.currency_policy import (
    UNKNOWN_CURRENCY,
    resolve_currency_tags,
    resolve_record_currency_details,
)
from app.services.reporting_policy import (
    CSV_EXPORT_COLUMNS,
    CurrencyAggregateBucket,
    ReportCsvRowInput,
    build_content_disposition,
    build_export_filename,
    build_reconciliation_summary_dict,
    can_role_export_csv,
    can_role_view_summary,
    compute_rate_pct,
    compute_same_currency_amount_delta,
    dedupe_export_rows,
    format_csv_decimal,
    format_csv_row,
    iter_csv_utf8_chunks,
    sanitize_csv_text_cell,
    validate_export_scope,
    validate_report_date_range,
)


class ReportingPolicyTests(unittest.TestCase):
    def test_empty_workspace_summary_returns_zero_state(self) -> None:
        ws_id = str(uuid.uuid4())
        summary = build_reconciliation_summary_dict(
            workspace_id=ws_id,
            workspace_base_currency="USD",
            date_from=None,
            date_to=None,
            bank_status_counts={},
            ledger_reconciled_counts={},
            ledger_payment_status_counts={},
            match_status_counts={},
            active_stage_counts={},
            bank_currency_buckets=[],
            ledger_currency_buckets=[],
        )

        self.assertEqual(summary["workspace_id"], ws_id)
        self.assertEqual(summary["workspace_base_currency"], "USD")
        self.assertEqual(summary["total_bank_transactions"], 0)
        self.assertEqual(summary["matched_transactions"], 0)
        self.assertEqual(summary["needs_review_transactions"], 0)
        self.assertEqual(summary["unmatched_transactions"], 0)
        self.assertEqual(summary["reconciliation_progress_pct"], 0.0)
        self.assertEqual(summary["reconciliation_rate_pct"], Decimal("0.00"))
        self.assertEqual(summary["total_ledger_entries"], 0)
        self.assertEqual(summary["ledger_reconciliation_rate_pct"], Decimal("0.00"))
        self.assertEqual(summary["currencies_detected"], [])
        self.assertFalse(summary["has_multiple_currencies"])
        self.assertFalse(summary["has_unknown_currency"])
        self.assertEqual(summary["currency_breakdown"], [])
        self.assertEqual(
            summary["stage_breakdown"],
            {
                "stage_1_exact": 0,
                "stage_2_amount_date": 0,
                "stage_3_fuzzy": 0,
                "stage_4_ai": 0,
                "manual": 0,
            },
        )
        self.assertEqual(
            summary["match_record_counts"],
            {
                "active_auto_matched": 0,
                "active_confirmed": 0,
                "active_total": 0,
                "open_needs_review": 0,
                "open_ai_suggested": 0,
                "open_unmatched_records": 0,
                "historical_rejected": 0,
            },
        )

    def test_summary_separates_statuses_active_matches_and_multi_currency_decimal_buckets(self) -> None:
        summary = build_reconciliation_summary_dict(
            workspace_id=str(uuid.uuid4()),
            workspace_base_currency="USD",
            date_from=date(2026, 10, 1),
            date_to=date(2026, 10, 31),
            bank_status_counts={
                "auto_matched": 2,
                "confirmed": 1,
                "needs_review": 1,
                "ai_suggested": 1,
                "unmatched": 1,
                "rejected": 1,
            },
            ledger_reconciled_counts={True: 3, False: 2},
            ledger_payment_status_counts={"paid": 3, "partial": 1, "open": 1},
            match_status_counts={
                "auto_matched": 2,
                "confirmed": 1,
                "needs_review": 1,
                "ai_suggested": 1,
                "unmatched": 1,
                "rejected": 4,
            },
            active_stage_counts={
                "stage_1_exact": 1,
                "stage_2_amount_date": 1,
                "manual": 1,
            },
            bank_currency_buckets=[
                CurrencyAggregateBucket(
                    currency="USD",
                    tx_count=4,
                    inflows=Decimal("1000.10"),
                    outflows=Decimal("-250.05"),
                    unreconciled_count=2,
                    unreconciled_inflows=Decimal("300.00"),
                    unreconciled_outflows=Decimal("-50.05"),
                ),
                CurrencyAggregateBucket(
                    currency="EUR",
                    tx_count=2,
                    inflows=Decimal("500.00"),
                    outflows=Decimal("-100.00"),
                    unreconciled_count=1,
                    unreconciled_inflows=Decimal("0.00"),
                    unreconciled_outflows=Decimal("-100.00"),
                ),
                CurrencyAggregateBucket(
                    currency="UNKNOWN",
                    tx_count=1,
                    inflows=Decimal("0.00"),
                    outflows=Decimal("-42.50"),
                    unreconciled_count=1,
                    unreconciled_inflows=Decimal("0.00"),
                    unreconciled_outflows=Decimal("-42.50"),
                ),
            ],
            ledger_currency_buckets=[
                CurrencyAggregateBucket(
                    currency="USD",
                    tx_count=3,
                    inflows=Decimal("900.10"),
                    outflows=Decimal("-200.00"),
                    unreconciled_count=1,
                    unreconciled_inflows=Decimal("200.00"),
                    unreconciled_outflows=Decimal("0.00"),
                ),
                CurrencyAggregateBucket(
                    currency="EUR",
                    tx_count=2,
                    inflows=Decimal("500.00"),
                    outflows=Decimal("-100.00"),
                    unreconciled_count=1,
                    unreconciled_inflows=Decimal("0.00"),
                    unreconciled_outflows=Decimal("-100.00"),
                ),
            ],
        )

        self.assertEqual(summary["total_bank_transactions"], 7)
        self.assertEqual(summary["matched_transactions"], 3)
        self.assertEqual(summary["needs_review_transactions"], 2)
        # Strict authoritative current state: unmatched_transactions MUST NOT add rejected
        self.assertEqual(summary["unmatched_transactions"], 1)
        self.assertEqual(summary["auto_matched_transactions"], 2)
        self.assertEqual(summary["confirmed_transactions"], 1)
        self.assertEqual(summary["needs_review_only_transactions"], 1)
        self.assertEqual(summary["ai_suggested_transactions"], 1)
        self.assertNotIn("rejected_transactions", summary)

        # 3 / 7 = 42.857... -> 42.86
        self.assertEqual(summary["reconciliation_rate_pct"], Decimal("42.86"))
        self.assertEqual(summary["reconciliation_progress_pct"], 42.86)
        # 3 / 5 = 60.00
        self.assertEqual(summary["ledger_reconciliation_rate_pct"], Decimal("60.00"))
        self.assertEqual(summary["match_record_counts"]["active_total"], 3)
        self.assertEqual(summary["match_record_counts"]["historical_rejected"], 4)
        self.assertEqual(sum(summary["stage_breakdown"].values()), 3)

        # Strict per-currency ordering: ISO codes alphabetically, UNKNOWN last
        self.assertEqual(summary["currencies_detected"], ["EUR", "USD", "UNKNOWN"])
        self.assertTrue(summary["has_multiple_currencies"])
        self.assertTrue(summary["has_unknown_currency"])

        by_ccy = {item["currency"]: item for item in summary["currency_breakdown"]}
        self.assertEqual(by_ccy["USD"]["bank_net_amount"], Decimal("750.05"))
        self.assertEqual(by_ccy["USD"]["unreconciled_bank_net_amount"], Decimal("249.95"))
        self.assertEqual(by_ccy["USD"]["ledger_net_amount"], Decimal("700.10"))
        self.assertEqual(by_ccy["EUR"]["bank_net_amount"], Decimal("400.00"))
        self.assertEqual(by_ccy["UNKNOWN"]["is_unknown_currency"], True)
        self.assertEqual(by_ccy["UNKNOWN"]["bank_net_amount"], Decimal("-42.50"))
        self.assertEqual(by_ccy["UNKNOWN"]["ledger_entry_count"], 0)

    def test_currency_tag_resolver_matches_record_currency_policy(self) -> None:
        cases = [
            ({}, "USD", "USD", "workspace_fallback"),
            ({"ccy": "inr"}, "USD", "INR", "explicit_row"),
            ({"currency": ""}, "USD", UNKNOWN_CURRENCY, "missing"),
            ({"currency": "ZZZ"}, "USD", UNKNOWN_CURRENCY, "malformed"),
            ({"currency": "USD", "ccy": "EUR"}, "USD", UNKNOWN_CURRENCY, "conflict"),
        ]
        for row, ws_ccy, expected_code, expected_source in cases:
            from_row = resolve_record_currency_details(row, ws_ccy)
            from_tags = resolve_currency_tags(list(row.items()), ws_ccy)
            self.assertEqual(from_row.code, expected_code)
            self.assertEqual(from_tags.code, expected_code)
            self.assertEqual(from_row.source, expected_source)
            self.assertEqual(from_tags.source, expected_source)

    def test_csv_formula_injection_sanitization_protects_text_without_corrupting_negative_numbers(self) -> None:
        payloads = [
            "=CMD|' /C calc'!A0",
            "+1+1",
            "-2+3",
            "@SUM(1+1)*cmd|' /C calc'!A0",
            "\t=HYPERLINK(\"http://evil\",\"click\")",
            "\r=1+1",
            "\n+2+2",
            "   =1+1",
            "\x00=1+1",
        ]
        for payload in payloads:
            sanitized = sanitize_csv_text_cell(payload)
            self.assertTrue(
                sanitized.startswith("'"),
                f"Expected leading apostrophe for formula payload {payload!r}, got {sanitized!r}",
            )

        self.assertEqual(sanitize_csv_text_cell("Acme Cloud Invoice #104"), "Acme Cloud Invoice #104")
        self.assertEqual(sanitize_csv_text_cell(None), "")
        self.assertEqual(sanitize_csv_text_cell(""), "")
        self.assertEqual(format_csv_decimal(Decimal("-420.00")), "-420.00")

        row = ReportCsvRowInput(
            bank_line_id=str(uuid.uuid4()),
            bank_tx_date=date(2026, 10, 5),
            bank_account_identifier="=ACCT1",
            bank_reference_number="  +REF9",
            bank_external_tx_id="-EXT1",
            bank_description_raw="@PAYEE Café Müller — ₹500",
            bank_direction="debit",
            bank_currency="EUR",
            bank_amount=Decimal("-420.00"),
            bank_reconciliation_status="confirmed",
            match_id=str(uuid.uuid4()),
            match_status="confirmed",
            match_stage="manual",
            confidence_score=Decimal("100.00"),
            decision_reason="\t=Reason",
            reviewed_at=datetime(2026, 10, 6, 12, 30, tzinfo=timezone.utc),
            ledger_entry_id=str(uuid.uuid4()),
            ledger_tx_date=date(2026, 10, 5),
            ledger_account_identifier="OPERATING",
            ledger_entry_identifier="LED-1",
            ledger_invoice_reference="INV-1",
            ledger_counterparty_name="=EVIL_CORP()",
            ledger_direction="debit",
            ledger_currency="EUR",
            ledger_amount=Decimal("-370.00"),
            ledger_payment_status="partial",
        )
        csv_bytes = b"".join(iter_csv_utf8_chunks([row]))
        parsed_rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
        self.assertEqual(len(parsed_rows), 2)
        header, data = parsed_rows
        self.assertEqual(tuple(header), CSV_EXPORT_COLUMNS)
        col = {name: idx for idx, name in enumerate(header)}

        self.assertEqual(data[col["bank_account_identifier"]], "'=ACCT1")
        self.assertEqual(data[col["bank_reference_number"]], "'  +REF9")
        self.assertEqual(data[col["bank_external_tx_id"]], "'-EXT1")
        self.assertEqual(data[col["bank_description_raw"]], "'@PAYEE Café Müller — ₹500")
        self.assertEqual(data[col["decision_reason"]], "'\t=Reason")
        self.assertEqual(data[col["ledger_counterparty_name"]], "'=EVIL_CORP()")
        # Negative numbers must stay numeric (unprefixed)
        self.assertEqual(data[col["bank_amount"]], "-420.00")
        self.assertEqual(data[col["ledger_amount"]], "-370.00")
        # Bank (-420.00) - Ledger (-370.00) = -50.00
        self.assertEqual(data[col["amount_delta_bank_minus_ledger"]], "-50.00")

    def test_amount_delta_is_blank_for_cross_currency_or_unknown_currency(self) -> None:
        self.assertEqual(
            compute_same_currency_amount_delta(
                Decimal("-100.00"), Decimal("-100.00"), "EUR", "USD"
            ),
            "",
        )
        self.assertEqual(
            compute_same_currency_amount_delta(
                Decimal("-100.00"), Decimal("-100.00"), UNKNOWN_CURRENCY, "USD"
            ),
            "",
        )
        self.assertEqual(
            compute_same_currency_amount_delta(
                Decimal("100.50"), Decimal("100.00"), "USD", "USD"
            ),
            "0.50",
        )

    def test_streaming_export_handles_over_500_rows_without_truncation(self) -> None:
        rows = [
            ReportCsvRowInput(
                bank_line_id=f"00000000-0000-0000-0000-{idx:012d}",
                bank_tx_date=date(2026, 10, 1),
                bank_account_identifier="CHK-1",
                bank_reference_number=f"REF-{idx}",
                bank_external_tx_id=f"EXT-{idx}",
                bank_description_raw=f"Merchant {idx} — Café",
                bank_direction="debit" if idx % 2 else "credit",
                bank_currency="USD",
                bank_amount=Decimal("-10.25") if idx % 2 else Decimal("25.50"),
                bank_reconciliation_status="unmatched",
            )
            for idx in range(650)
        ]
        chunks = list(iter_csv_utf8_chunks(rows, flush_every_rows=100))
        self.assertGreater(len(chunks), 5)
        decoded = b"".join(chunks).decode("utf-8")
        parsed = list(csv.reader(io.StringIO(decoded)))
        self.assertEqual(len(parsed), 651)  # 1 header + 650 rows
        self.assertEqual(parsed[1][0], "00000000-0000-0000-0000-000000000000")
        self.assertEqual(parsed[-1][0], "00000000-0000-0000-0000-000000000649")

    def test_date_range_scope_filename_and_rbac_validation(self) -> None:
        d_from, d_to = validate_report_date_range("2026-10-01", "2026-10-31")
        self.assertEqual(d_from, date(2026, 10, 1))
        self.assertEqual(d_to, date(2026, 10, 31))

        with self.assertRaises(ValueError):
            validate_report_date_range("2026-10-31", "2026-10-01")

        with self.assertRaises(ValueError):
            validate_report_date_range("2026-99-99", None)

        self.assertEqual(validate_export_scope("REVIEW"), "review")
        with self.assertRaises(ValueError):
            validate_export_scope("all_records")

        fname = build_export_filename("matched", d_from, d_to)
        self.assertEqual(fname, "reconcileiq-report-matched-2026-10-01_to_2026-10-31.csv")
        self.assertEqual(
            build_content_disposition(fname),
            'attachment; filename="reconcileiq-report-matched-2026-10-01_to_2026-10-31.csv"',
        )
        self.assertEqual(compute_rate_pct(0, 0), Decimal("0.00"))

        self.assertTrue(can_role_view_summary("viewer"))
        self.assertFalse(can_role_export_csv("viewer"))
        for privileged in ("owner", "accountant", "reviewer"):
            self.assertTrue(can_role_view_summary(privileged))
            self.assertTrue(can_role_export_csv(privileged))

        # Verify format_csv_row column alignment matches CSV_EXPORT_COLUMNS length
        row_values = format_csv_row(
            ReportCsvRowInput(
                bank_line_id="id-1",
                bank_tx_date=date(2026, 10, 1),
                bank_account_identifier=None,
                bank_reference_number=None,
                bank_external_tx_id=None,
                bank_description_raw="Test",
                bank_direction="credit",
                bank_currency="USD",
                bank_amount=Decimal("10.00"),
                bank_reconciliation_status="unmatched",
            )
        )
        self.assertEqual(len(row_values), len(CSV_EXPORT_COLUMNS))


class ReportingRejectedAndDedupRegressionTests(unittest.TestCase):
    def _summary_from_counts(
        self,
        *,
        bank_status_counts: dict[str, int],
        match_status_counts: dict[str, int],
        active_stage_counts: dict[str, int] | None = None,
    ) -> dict:
        return build_reconciliation_summary_dict(
            workspace_id=str(uuid.uuid4()),
            workspace_base_currency="USD",
            date_from=None,
            date_to=None,
            bank_status_counts=bank_status_counts,
            ledger_reconciled_counts={
                True: bank_status_counts.get("auto_matched", 0)
                + bank_status_counts.get("confirmed", 0),
                False: bank_status_counts.get("unmatched", 0),
            },
            ledger_payment_status_counts={"open": 1, "paid": 1},
            match_status_counts=match_status_counts,
            active_stage_counts=active_stage_counts or {},
            bank_currency_buckets=[],
            ledger_currency_buckets=[],
        )

    def test_1_rejected_match_with_bank_line_currently_unmatched(self) -> None:
        # Rejecting a match sets BankLine.reconciliation_status = 'unmatched' and Match.status = 'rejected'.
        # Unmatched count must be 1 (distinct bank line), NOT 1 + 1 = 2.
        summary = self._summary_from_counts(
            bank_status_counts={"unmatched": 1},
            match_status_counts={"rejected": 1},
        )
        self.assertEqual(summary["total_bank_transactions"], 1)
        self.assertEqual(summary["matched_transactions"], 0)
        self.assertEqual(summary["unmatched_transactions"], 1)
        self.assertEqual(summary["match_record_counts"]["historical_rejected"], 1)
        self.assertEqual(summary["reconciliation_rate_pct"], Decimal("0.00"))

    def test_2_rejected_match_followed_by_successful_active_match(self) -> None:
        summary = self._summary_from_counts(
            bank_status_counts={"confirmed": 1},
            match_status_counts={"confirmed": 1, "rejected": 1},
            active_stage_counts={"manual": 1},
        )
        self.assertEqual(summary["total_bank_transactions"], 1)
        self.assertEqual(summary["matched_transactions"], 1)
        self.assertEqual(summary["unmatched_transactions"], 0)
        self.assertEqual(summary["match_record_counts"]["active_total"], 1)
        self.assertEqual(summary["match_record_counts"]["historical_rejected"], 1)
        self.assertEqual(summary["reconciliation_rate_pct"], Decimal("100.00"))

    def test_3_multiple_rejected_historical_matches_for_one_bank_line(self) -> None:
        summary = self._summary_from_counts(
            bank_status_counts={"unmatched": 1},
            match_status_counts={"rejected": 4},
        )
        self.assertEqual(summary["total_bank_transactions"], 1)
        self.assertEqual(summary["unmatched_transactions"], 1)
        self.assertEqual(summary["matched_transactions"], 0)
        self.assertEqual(summary["match_record_counts"]["historical_rejected"], 4)
        self.assertEqual(summary["reconciliation_rate_pct"], Decimal("0.00"))

    def test_4_one_bank_line_with_one_active_match_and_rejected_history(self) -> None:
        summary = self._summary_from_counts(
            bank_status_counts={"auto_matched": 1},
            match_status_counts={"auto_matched": 1, "rejected": 3},
            active_stage_counts={"stage_1_exact": 1},
        )
        self.assertEqual(summary["total_bank_transactions"], 1)
        self.assertEqual(summary["matched_transactions"], 1)
        self.assertEqual(summary["unmatched_transactions"], 0)
        self.assertEqual(summary["stage_breakdown"]["stage_1_exact"], 1)
        self.assertEqual(summary["match_record_counts"]["active_auto_matched"], 1)
        self.assertEqual(summary["match_record_counts"]["historical_rejected"], 3)

    def test_5_reconciliation_rate_calculation_with_historical_rejected_records(self) -> None:
        # 2 auto_matched + 1 confirmed = 3 reconciled out of 5 distinct bank lines (60.00%),
        # even when 7 historical rejected Match records exist across those bank lines.
        summary = self._summary_from_counts(
            bank_status_counts={
                "auto_matched": 2,
                "confirmed": 1,
                "needs_review": 1,
                "unmatched": 1,
            },
            match_status_counts={
                "auto_matched": 2,
                "confirmed": 1,
                "needs_review": 1,
                "unmatched": 1,
                "rejected": 7,
            },
            active_stage_counts={"stage_1_exact": 2, "manual": 1},
        )
        self.assertEqual(summary["total_bank_transactions"], 5)
        self.assertEqual(summary["matched_transactions"], 3)
        self.assertEqual(summary["needs_review_transactions"], 1)
        self.assertEqual(summary["unmatched_transactions"], 1)
        self.assertEqual(summary["reconciliation_rate_pct"], Decimal("60.00"))
        self.assertEqual(summary["match_record_counts"]["historical_rejected"], 7)

    def test_6_csv_export_of_bank_line_with_rejected_history_and_subsequent_active_match(self) -> None:
        b1_id = str(uuid.uuid4())
        b2_id = str(uuid.uuid4())
        wrong_ledger_id = str(uuid.uuid4())
        active_ledger_id = str(uuid.uuid4())
        active_match_id = str(uuid.uuid4())

        candidates = [
            # Historical rejected Match on b1 (must be ignored completely)
            ReportCsvRowInput(
                bank_line_id=b1_id,
                bank_tx_date=date(2026, 10, 1),
                bank_account_identifier="CHK-1",
                bank_reference_number="REF-1",
                bank_external_tx_id="EXT-1",
                bank_description_raw="Vendor Payout",
                bank_direction="debit",
                bank_currency="USD",
                bank_amount=Decimal("-250.00"),
                bank_reconciliation_status="confirmed",
                match_id=str(uuid.uuid4()),
                match_status="rejected",
                match_stage="stage_3_fuzzy",
                confidence_score=Decimal("70.00"),
                ledger_entry_id=wrong_ledger_id,
                ledger_amount=Decimal("-250.00"),
            ),
            # Authoritative active CONFIRMED match on b1
            ReportCsvRowInput(
                bank_line_id=b1_id,
                bank_tx_date=date(2026, 10, 1),
                bank_account_identifier="CHK-1",
                bank_reference_number="REF-1",
                bank_external_tx_id="EXT-1",
                bank_description_raw="Vendor Payout",
                bank_direction="debit",
                bank_currency="USD",
                bank_amount=Decimal("-250.00"),
                bank_reconciliation_status="confirmed",
                match_id=active_match_id,
                match_status="confirmed",
                match_stage="manual",
                confidence_score=Decimal("100.00"),
                decision_reason="Confirmed valid invoice",
                ledger_entry_id=active_ledger_id,
                ledger_tx_date=date(2026, 10, 1),
                ledger_entry_identifier="LED-GOOD",
                ledger_counterparty_name="Right Vendor",
                ledger_direction="debit",
                ledger_currency="USD",
                ledger_amount=Decimal("-250.00"),
                ledger_payment_status="paid",
            ),
            # Currently unmatched bank line b2 with rejected history (must NOT leak rejected ledger)
            ReportCsvRowInput(
                bank_line_id=b2_id,
                bank_tx_date=date(2026, 10, 2),
                bank_account_identifier="CHK-1",
                bank_reference_number="REF-2",
                bank_external_tx_id="EXT-2",
                bank_description_raw="Unmatched Charge",
                bank_direction="debit",
                bank_currency="USD",
                bank_amount=Decimal("-90.00"),
                bank_reconciliation_status="unmatched",
                match_id=str(uuid.uuid4()),
                match_status="rejected",
                match_stage="stage_2_amount_date",
                confidence_score=Decimal("82.00"),
                ledger_entry_id=wrong_ledger_id,
                ledger_amount=Decimal("-90.00"),
            ),
        ]

        full_rows = dedupe_export_rows(candidates, scope="full")
        self.assertEqual(len(full_rows), 2)
        self.assertEqual(full_rows[0].match_id, active_match_id)
        self.assertEqual(full_rows[0].ledger_entry_id, active_ledger_id)
        self.assertIsNone(full_rows[1].match_id)
        self.assertIsNone(full_rows[1].ledger_entry_id)

        matched_rows = dedupe_export_rows(candidates, scope="matched")
        self.assertEqual(len(matched_rows), 1)
        self.assertEqual(matched_rows[0].bank_line_id, b1_id)
        self.assertEqual(matched_rows[0].ledger_entry_id, active_ledger_id)

        unmatched_rows = dedupe_export_rows(candidates, scope="unmatched")
        self.assertEqual(len(unmatched_rows), 1)
        self.assertEqual(unmatched_rows[0].bank_line_id, b2_id)
        self.assertIsNone(unmatched_rows[0].ledger_entry_id)

        # Serialize matched scope to CSV bytes and verify exact single row output
        parsed = list(csv.reader(io.StringIO(b"".join(iter_csv_utf8_chunks(matched_rows)).decode("utf-8"))))
        self.assertEqual(len(parsed), 2)
        col = {name: idx for idx, name in enumerate(parsed[0])}
        self.assertEqual(parsed[1][col["match_id"]], active_match_id)
        self.assertEqual(parsed[1][col["ledger_entry_id"]], active_ledger_id)
        self.assertEqual(parsed[1][col["match_status"]], "confirmed")


if __name__ == "__main__":
    unittest.main()
