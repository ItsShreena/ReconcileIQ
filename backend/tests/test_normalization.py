from __future__ import annotations

import os
import sys
import unittest
from decimal import Decimal

# Ensure backend/ is on sys.path for standalone unittest execution without pip install -e .
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.normalization import (  # noqa: E402
    CrossFileExplicitIdConflictError,
    CsvValidationError,
    NormalizedBankRow,
    NormalizedLedgerRow,
    compute_sha256_bytes,
    normalize_account_stream,
    plan_cross_file_deduplication,
    preview_csv,
    validate_and_normalize_csv,
)


class TestCsvNormalizationAndValidation(unittest.TestCase):
    WORKSPACE_ID = "11111111-1111-1111-1111-111111111111"
    MAX_BYTES = 1024 * 1024

    @staticmethod
    def _persisted_state(
        rows: list[NormalizedBankRow] | list[NormalizedLedgerRow],
    ) -> tuple[set[str], dict[tuple[str, str], set[str]]]:
        row_hashes = {r.row_hash for r in rows}
        explicit_map: dict[tuple[str, str], set[str]] = {}
        for r in rows:
            explicit_id = r.external_tx_id if isinstance(r, NormalizedBankRow) else r.entry_identifier
            if explicit_id:
                key = (explicit_id, normalize_account_stream(r.account_identifier))
                explicit_map.setdefault(key, set()).add(r.row_hash)
        return row_hashes, explicit_map

    def test_preview_and_mapping_suggestions_avoid_false_positives(self) -> None:
        raw = (
            b"Posted Date,Description,Amount,Type,Reference\n"
            b"2026-10-01,ACH DEBIT ACME CLOUD,-1250.50,Debit,INV-1001\n"
            b"2026-10-02,STRIPE * PAYOUT,3400.00,Credit,STR-992\n"
        )
        preview = preview_csv(raw, max_bytes=self.MAX_BYTES, source_type="bank_statement")
        self.assertEqual(preview.detected_row_count, 2)
        self.assertEqual(preview.suggested_mapping["tx_date"], "Posted Date")
        self.assertEqual(preview.suggested_mapping["description"], "Description")
        self.assertEqual(preview.suggested_mapping["amount"], "Amount")
        # Ensure 'cr' inside 'Description' does NOT falsely map to credit_amount
        self.assertNotIn("credit_amount", preview.suggested_mapping)

    def test_signed_positive_and_negative_bank_amounts_preserved(self) -> None:
        raw = (
            b"Date,Description,Amount,Direction,Reference\n"
            b"2026-10-03,\"POS PURCHASE **4821  ACME  SUPPLIES\",\"($1,240.75)\",,REF-44\n"
            b"2026-10-04,CLIENT WIRE INFLOW,+500.00,,REF-45\n"
            b"2026-10-05,BANK SERVICE FEE,-125.50,,REF-46\n"
        )
        rows = validate_and_normalize_csv(
            raw_bytes=raw,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping={
                "tx_date": "Date",
                "description": "Description",
                "amount": "Amount",
                "direction": "Direction",
                "reference_number": "Reference",
            },
            max_bytes=self.MAX_BYTES,
        )
        self.assertEqual(len(rows), 3)
        r0, r1, r2 = rows
        assert isinstance(r0, NormalizedBankRow)
        assert isinstance(r1, NormalizedBankRow)
        assert isinstance(r2, NormalizedBankRow)

        self.assertEqual(r0.description_raw, "POS PURCHASE **4821  ACME  SUPPLIES")
        self.assertEqual(r0.description_normalized, "acme supplies")
        self.assertEqual(r0.amount, Decimal("-1240.75"))
        self.assertEqual(r0.raw_amount_str, "($1,240.75)")
        self.assertEqual(r0.direction, "debit")
        self.assertEqual(r0.reference_number, "REF-44")

        self.assertEqual(r1.amount, Decimal("500.00"))
        self.assertEqual(r1.raw_amount_str, "+500.00")
        self.assertEqual(r1.direction, "credit")

        self.assertEqual(r2.amount, Decimal("-125.50"))
        self.assertEqual(r2.raw_amount_str, "-125.50")
        self.assertEqual(r2.direction, "debit")

    def test_credit_reversal_never_flipped_to_positive(self) -> None:
        raw = (
            b"Date,Description,Amount,Direction\n"
            b"2026-10-06,REFUND REVERSAL,-50.00,Credit\n"
        )
        rows = validate_and_normalize_csv(
            raw_bytes=raw,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping={
                "tx_date": "Date",
                "description": "Description",
                "amount": "Amount",
                "direction": "Direction",
            },
            max_bytes=self.MAX_BYTES,
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        assert isinstance(row, NormalizedBankRow)
        self.assertEqual(row.amount, Decimal("-50.00"))
        self.assertEqual(row.raw_amount_str, "-50.00")
        self.assertEqual(row.direction, "credit")
        self.assertEqual(row.raw_direction_str, "Credit")

    def test_separate_debit_and_credit_columns_and_ambiguous_row_rejection(self) -> None:
        raw = (
            b"Date,Description,Debit,Credit\n"
            b"2026-10-07,OFFICE RENT,250.00,\n"
            b"2026-10-08,CUSTOMER DEPOSIT,,800.00\n"
            b"2026-10-09,CREDIT CHARGEBACK,,-40.00\n"
        )
        rows = validate_and_normalize_csv(
            raw_bytes=raw,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping={
                "tx_date": "Date",
                "description": "Description",
                "debit_amount": "Debit",
                "credit_amount": "Credit",
            },
            max_bytes=self.MAX_BYTES,
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0].amount, Decimal("-250.00"))
        self.assertEqual(rows[0].direction, "debit")
        self.assertEqual(rows[0].raw_amount_str, "250.00")

        self.assertEqual(rows[1].amount, Decimal("800.00"))
        self.assertEqual(rows[1].direction, "credit")

        self.assertEqual(rows[2].amount, Decimal("-40.00"))
        self.assertEqual(rows[2].direction, "credit")

        ambiguous_raw = (
            b"Date,Description,Debit,Credit\n"
            b"2026-10-10,BOTH POPULATED,100.00,200.00\n"
        )
        with self.assertRaises(CsvValidationError) as ctx:
            validate_and_normalize_csv(
                raw_bytes=ambiguous_raw,
                workspace_id=self.WORKSPACE_ID,
                source_type="bank_statement",
                column_mapping={
                    "tx_date": "Date",
                    "description": "Description",
                    "debit_amount": "Debit",
                    "credit_amount": "Credit",
                },
                max_bytes=self.MAX_BYTES,
            )
        self.assertEqual(ctx.exception.row_errors[0]["row"], 2)

    def test_subcent_precision_rejected_without_silent_rounding(self) -> None:
        raw = (
            b"Date,Description,Amount\n"
            b"2026-10-10,FX PRECISION TEST,10.129\n"
        )
        with self.assertRaises(CsvValidationError) as ctx:
            validate_and_normalize_csv(
                raw_bytes=raw,
                workspace_id=self.WORKSPACE_ID,
                source_type="bank_statement",
                column_mapping={
                    "tx_date": "Date",
                    "description": "Description",
                    "amount": "Amount",
                },
                max_bytes=self.MAX_BYTES,
            )
        self.assertEqual(ctx.exception.row_errors[0]["row"], 2)

    def test_legitimate_repeated_identical_transactions_are_preserved(self) -> None:
        raw = (
            b"Date,Description,Amount\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
        )
        rows = validate_and_normalize_csv(
            raw_bytes=raw,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping={
                "tx_date": "Date",
                "description": "Description",
                "amount": "Amount",
            },
            max_bytes=self.MAX_BYTES,
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual([r.occurrence_index for r in rows], [1, 2, 3])
        self.assertEqual([r.source_row_number for r in rows], [2, 3, 4])
        # Same content_hash, distinct occurrence-indexed row_hash
        self.assertEqual(len({r.content_hash for r in rows}), 1)
        self.assertEqual(len({r.row_hash for r in rows}), 3)

    def test_cross_file_reordered_repeated_transactions_do_not_reinsert(self) -> None:
        mapping = {"tx_date": "Date", "description": "Description", "amount": "Amount"}
        export_1 = (
            b"Date,Description,Amount\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-12,COFFEE COUNTER,-5.00\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
        )
        export_2_reordered = (
            b"Date,Description,Amount\n"
            b"2026-10-12,COFFEE COUNTER,-5.00\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
        )
        rows_1 = validate_and_normalize_csv(
            raw_bytes=export_1,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
        )
        existing_hashes, existing_explicit = self._persisted_state(rows_1)

        rows_2 = validate_and_normalize_csv(
            raw_bytes=export_2_reordered,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
        )
        plan = plan_cross_file_deduplication(
            rows_2,
            existing_row_hashes=existing_hashes,
            existing_explicit_hashes=existing_explicit,
        )
        self.assertEqual(len(plan.rows_to_insert), 0)
        self.assertEqual(plan.duplicate_rows_skipped, 3)

    def test_cross_file_increased_occurrence_count_inserts_only_additional_row(self) -> None:
        mapping = {"tx_date": "Date", "description": "Description", "amount": "Amount"}
        export_1 = (
            b"Date,Description,Amount\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
        )
        export_2_complete = (
            b"Date,Description,Amount\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
        )
        rows_1 = validate_and_normalize_csv(
            raw_bytes=export_1,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
        )
        existing_hashes, existing_explicit = self._persisted_state(rows_1)

        rows_2 = validate_and_normalize_csv(
            raw_bytes=export_2_complete,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
        )
        plan = plan_cross_file_deduplication(
            rows_2,
            existing_row_hashes=existing_hashes,
            existing_explicit_hashes=existing_explicit,
        )
        self.assertEqual(plan.duplicate_rows_skipped, 2)
        self.assertEqual(len(plan.rows_to_insert), 1)
        self.assertEqual(plan.rows_to_insert[0].occurrence_index, 3)

    def test_cross_file_partial_overlapping_date_range_export(self) -> None:
        mapping = {"tx_date": "Date", "description": "Description", "amount": "Amount"}
        oct_10_to_12 = (
            b"Date,Description,Amount\n"
            b"2026-10-10,OFFICE RENT,-1200.00\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
        )
        oct_12_to_14 = (
            b"Date,Description,Amount\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
            b"2026-10-14,CLOUD HOSTING,-299.00\n"
        )
        rows_1 = validate_and_normalize_csv(
            raw_bytes=oct_10_to_12,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
        )
        existing_hashes, existing_explicit = self._persisted_state(rows_1)

        rows_2 = validate_and_normalize_csv(
            raw_bytes=oct_12_to_14,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
        )
        plan = plan_cross_file_deduplication(
            rows_2,
            existing_row_hashes=existing_hashes,
            existing_explicit_hashes=existing_explicit,
        )
        self.assertEqual(plan.duplicate_rows_skipped, 2)
        self.assertEqual(len(plan.rows_to_insert), 1)
        assert isinstance(plan.rows_to_insert[0], NormalizedBankRow)
        self.assertEqual(plan.rows_to_insert[0].description_raw, "CLOUD HOSTING")

    def test_different_external_ids_preserved_and_mutated_explicit_id_raises_conflict(self) -> None:
        mapping = {
            "external_tx_id": "TxID",
            "tx_date": "Date",
            "description": "Description",
            "amount": "Amount",
        }
        export_1 = (
            b"TxID,Date,Description,Amount\n"
            b"TX-101,2026-10-12,UBER TRIP,-18.50\n"
            b"TX-102,2026-10-12,UBER TRIP,-18.50\n"
        )
        rows_1 = validate_and_normalize_csv(
            raw_bytes=export_1,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
        )
        self.assertEqual(len(rows_1), 2)
        self.assertNotEqual(rows_1[0].content_hash, rows_1[1].content_hash)
        self.assertNotEqual(rows_1[0].row_hash, rows_1[1].row_hash)

        existing_hashes, existing_explicit = self._persisted_state(rows_1)

        # Re-export with TX-101 identical + new TX-103 -> TX-101 skipped, TX-103 inserted
        export_2 = (
            b"TxID,Date,Description,Amount\n"
            b"TX-101,2026-10-12,UBER TRIP,-18.50\n"
            b"TX-103,2026-10-12,UBER TRIP,-18.50\n"
        )
        rows_2 = validate_and_normalize_csv(
            raw_bytes=export_2,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
        )
        plan = plan_cross_file_deduplication(
            rows_2,
            existing_row_hashes=existing_hashes,
            existing_explicit_hashes=existing_explicit,
        )
        self.assertEqual(plan.duplicate_rows_skipped, 1)
        self.assertEqual(len(plan.rows_to_insert), 1)
        assert isinstance(plan.rows_to_insert[0], NormalizedBankRow)
        self.assertEqual(plan.rows_to_insert[0].external_tx_id, "TX-103")

        # Mutated amount for existing TX-101 must raise conflict rather than silent skip/dup
        export_3_mutated = (
            b"TxID,Date,Description,Amount\n"
            b"TX-101,2026-10-12,UBER TRIP,-20.00\n"
        )
        rows_3 = validate_and_normalize_csv(
            raw_bytes=export_3_mutated,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
        )
        with self.assertRaises(CrossFileExplicitIdConflictError):
            plan_cross_file_deduplication(
                rows_3,
                existing_row_hashes=existing_hashes,
                existing_explicit_hashes=existing_explicit,
            )

    def test_identical_transactions_across_separate_accounts_or_streams_not_merged(self) -> None:
        mapping = {"tx_date": "Date", "description": "Description", "amount": "Amount"}
        identical_csv = (
            b"Date,Description,Amount\n"
            b"2026-10-12,UBER TRIP,-18.50\n"
        )
        chase_rows = validate_and_normalize_csv(
            raw_bytes=identical_csv,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
            default_source_stream="Chase Checking ****1001",
        )
        existing_hashes, existing_explicit = self._persisted_state(chase_rows)

        amex_rows = validate_and_normalize_csv(
            raw_bytes=identical_csv,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping=mapping,
            max_bytes=self.MAX_BYTES,
            default_source_stream="Amex Corporate ****4002",
        )
        self.assertNotEqual(chase_rows[0].content_hash, amex_rows[0].content_hash)
        plan = plan_cross_file_deduplication(
            amex_rows,
            existing_row_hashes=existing_hashes,
            existing_explicit_hashes=existing_explicit,
        )
        self.assertEqual(len(plan.rows_to_insert), 1)
        self.assertEqual(plan.duplicate_rows_skipped, 0)
        self.assertEqual(plan.rows_to_insert[0].account_identifier, "Amex Corporate ****4002")

        # Also verify multi-account consolidated CSV using mapped Account column
        consolidated_csv = (
            b"Account,TxID,Date,Description,Amount\n"
            b"Chase ****1001,TX-1,2026-10-12,UBER TRIP,-18.50\n"
            b"Amex ****4002,TX-1,2026-10-12,UBER TRIP,-18.50\n"
        )
        consolidated_rows = validate_and_normalize_csv(
            raw_bytes=consolidated_csv,
            workspace_id=self.WORKSPACE_ID,
            source_type="bank_statement",
            column_mapping={
                "account_identifier": "Account",
                "external_tx_id": "TxID",
                "tx_date": "Date",
                "description": "Description",
                "amount": "Amount",
            },
            max_bytes=self.MAX_BYTES,
        )
        self.assertEqual(len(consolidated_rows), 2)
        self.assertNotEqual(consolidated_rows[0].row_hash, consolidated_rows[1].row_hash)

    def test_duplicate_explicit_id_within_csv_is_rejected(self) -> None:
        raw = (
            b"TxID,Date,Description,Amount\n"
            b"TX-900,2026-10-12,COFFEE SHOP,-5.25\n"
            b"TX-900,2026-10-12,COFFEE SHOP,-5.25\n"
        )
        with self.assertRaises(CsvValidationError) as ctx:
            validate_and_normalize_csv(
                raw_bytes=raw,
                workspace_id=self.WORKSPACE_ID,
                source_type="bank_statement",
                column_mapping={
                    "external_tx_id": "TxID",
                    "tx_date": "Date",
                    "description": "Description",
                    "amount": "Amount",
                },
                max_bytes=self.MAX_BYTES,
            )
        self.assertEqual(ctx.exception.row_errors[0]["row"], 3)

    def test_column_count_mismatch_reports_row_error(self) -> None:
        raw = (
            b"Date,Description,Amount\n"
            b"2026-10-03,Unquoted,Extra,100.00\n"
        )
        with self.assertRaises(CsvValidationError) as ctx:
            validate_and_normalize_csv(
                raw_bytes=raw,
                workspace_id=self.WORKSPACE_ID,
                source_type="bank_statement",
                column_mapping={
                    "tx_date": "Date",
                    "description": "Description",
                    "amount": "Amount",
                },
                max_bytes=self.MAX_BYTES,
            )
        self.assertEqual(ctx.exception.row_errors[0]["row"], 2)

    def test_ledger_normalization_and_row_hash_determinism(self) -> None:
        raw = (
            b"Entry ID,Invoice Ref,Vendor,Date,Total,Status\n"
            b"LED-10,INV-2026-09,Northwind Logistics,10/14/2026,450.00,Open\n"
        )
        rows = validate_and_normalize_csv(
            raw_bytes=raw,
            workspace_id=self.WORKSPACE_ID,
            source_type="ledger",
            column_mapping={
                "entry_identifier": "Entry ID",
                "invoice_reference": "Invoice Ref",
                "counterparty_name": "Vendor",
                "tx_date": "Date",
                "amount": "Total",
                "payment_status": "Status",
            },
            max_bytes=self.MAX_BYTES,
            preferred_date_format="MM/DD/YYYY",
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        assert isinstance(row, NormalizedLedgerRow)
        self.assertEqual(row.amount, Decimal("450.00"))
        self.assertEqual(row.raw_amount_str, "450.00")
        self.assertEqual(row.occurrence_index, 1)
        self.assertEqual(row.payment_status, "open")
        self.assertEqual(len(row.row_hash), 64)

    def test_malformed_amount_and_bad_date_fail_with_row_errors(self) -> None:
        raw = (
            b"Date,Description,Amount\n"
            b"not-a-date,Vendor A,100.00\n"
            b"2026-10-05,Vendor B,NaN\n"
        )
        with self.assertRaises(CsvValidationError) as ctx:
            validate_and_normalize_csv(
                raw_bytes=raw,
                workspace_id=self.WORKSPACE_ID,
                source_type="bank_statement",
                column_mapping={
                    "tx_date": "Date",
                    "description": "Description",
                    "amount": "Amount",
                },
                max_bytes=self.MAX_BYTES,
            )
        self.assertEqual(len(ctx.exception.row_errors), 2)
        self.assertEqual(ctx.exception.row_errors[0]["row"], 2)
        self.assertEqual(ctx.exception.row_errors[1]["row"], 3)

    def test_rejects_null_bytes_oversized_and_sha256_consistency(self) -> None:
        with self.assertRaises(CsvValidationError):
            preview_csv(b"a,b\n1,\x00", max_bytes=self.MAX_BYTES)
        with self.assertRaises(CsvValidationError):
            preview_csv(b"a,b\n1,2\n", max_bytes=4)
        self.assertEqual(
            compute_sha256_bytes(b"reconcileiq"),
            compute_sha256_bytes(b"reconcileiq"),
        )


if __name__ == "__main__":
    unittest.main()
