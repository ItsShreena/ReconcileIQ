"""Unit & structural verification tests for Phase 5D payment-state integrity and lock ordering."""
from __future__ import annotations

import ast
import pathlib
import sys
import unittest
import uuid
from decimal import Decimal

BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.reconciliation_safety import (  # noqa: E402
    LEGACY_FALLBACK_KEY,
    PAYMENT_STATUS_AFTER_KEY,
    PAYMENT_STATUS_PRESERVED_KEY,
    PREVIOUS_PAYMENT_STATUS_KEY,
    apply_reconciliation_payment_state,
    find_unseen_competing_bank_ids,
    plan_bank_lock_ids,
    restore_payment_state_on_rejection,
    sorted_uuid_list,
)


class PaymentStateIntegrityTests(unittest.TestCase):
    def test_exact_signed_amount_and_direction_transitions_open_and_partial_to_paid(self) -> None:
        for initial in ("open", "partial", "paid"):
            res = apply_reconciliation_payment_state(
                existing_evidence={"stage": "manual"},
                current_ledger_payment_status=initial,
                bank_amount=Decimal("-500.00"),
                ledger_amount=Decimal("-500.00"),
                bank_direction="debit",
                ledger_direction="debit",
                match_already_active=False,
            )
            self.assertTrue(res.exact_settlement)
            self.assertEqual(res.previous_payment_status, initial)
            self.assertEqual(res.target_payment_status, "paid")
            self.assertEqual(res.updated_evidence[PREVIOUS_PAYMENT_STATUS_KEY], initial)
            self.assertEqual(res.updated_evidence[PAYMENT_STATUS_AFTER_KEY], "paid")
            self.assertFalse(res.updated_evidence[PAYMENT_STATUS_PRESERVED_KEY])

    def test_underpayment_preserves_open_and_partial(self) -> None:
        for initial in ("open", "partial"):
            res = apply_reconciliation_payment_state(
                existing_evidence={"stage": "manual"},
                current_ledger_payment_status=initial,
                bank_amount=Decimal("-200.00"),
                ledger_amount=Decimal("-500.00"),
                bank_direction="debit",
                ledger_direction="debit",
                match_already_active=False,
            )
            self.assertFalse(res.exact_settlement)
            self.assertEqual(res.previous_payment_status, initial)
            self.assertEqual(res.target_payment_status, initial)
            self.assertEqual(res.updated_evidence[PREVIOUS_PAYMENT_STATUS_KEY], initial)
            self.assertEqual(res.updated_evidence[PAYMENT_STATUS_AFTER_KEY], initial)
            self.assertTrue(res.updated_evidence[PAYMENT_STATUS_PRESERVED_KEY])

    def test_overpayment_preserves_open_and_partial(self) -> None:
        for initial in ("open", "partial"):
            res = apply_reconciliation_payment_state(
                existing_evidence={"stage": "manual"},
                current_ledger_payment_status=initial,
                bank_amount=Decimal("-650.00"),
                ledger_amount=Decimal("-500.00"),
                bank_direction="debit",
                ledger_direction="debit",
                match_already_active=False,
            )
            self.assertFalse(res.exact_settlement)
            self.assertEqual(res.previous_payment_status, initial)
            self.assertEqual(res.target_payment_status, initial)
            self.assertTrue(res.updated_evidence[PAYMENT_STATUS_PRESERVED_KEY])

    def test_direction_mismatch_preserves_previous_status_even_when_numeric_amounts_match(self) -> None:
        for initial in ("open", "partial", "paid"):
            res = apply_reconciliation_payment_state(
                existing_evidence={"stage": "manual"},
                current_ledger_payment_status=initial,
                bank_amount=Decimal("500.00"),
                ledger_amount=Decimal("500.00"),
                bank_direction="credit",
                ledger_direction="debit",
                match_already_active=False,
            )
            self.assertFalse(res.exact_settlement)
            self.assertEqual(res.target_payment_status, initial)
            self.assertEqual(res.updated_evidence[PREVIOUS_PAYMENT_STATUS_KEY], initial)
            self.assertTrue(res.updated_evidence[PAYMENT_STATUS_PRESERVED_KEY])

    def test_signed_sign_difference_also_preserves_previous_status(self) -> None:
        res = apply_reconciliation_payment_state(
            existing_evidence={"stage": "manual"},
            current_ledger_payment_status="partial",
            bank_amount=Decimal("500.00"),
            ledger_amount=Decimal("-500.00"),
            bank_direction="credit",
            ledger_direction="credit",
            match_already_active=False,
        )
        self.assertFalse(res.exact_settlement)
        self.assertEqual(res.target_payment_status, "partial")

    def test_reject_active_match_restores_saved_open_partial_and_paid(self) -> None:
        for active_status in ("auto_matched", "confirmed"):
            for saved in ("open", "partial", "paid"):
                res = restore_payment_state_on_rejection(
                    existing_evidence={PREVIOUS_PAYMENT_STATUS_KEY: saved},
                    current_ledger_payment_status="paid",
                    previous_match_status=active_status,
                )
                self.assertTrue(res.release_ledger)
                self.assertFalse(res.fallback_used)
                self.assertEqual(res.restored_payment_status, saved)
                self.assertNotIn(LEGACY_FALLBACK_KEY, res.updated_evidence)
                self.assertEqual(res.updated_evidence["rejected_payment_status_restored"], saved)

    def test_reject_legacy_active_match_missing_previous_status_preserves_current_status(self) -> None:
        for current in ("partial", "paid", "open"):
            res = restore_payment_state_on_rejection(
                existing_evidence={"stage": "stage_1_exact"},
                current_ledger_payment_status=current,
                previous_match_status="auto_matched",
            )
            self.assertTrue(res.release_ledger)
            self.assertTrue(res.fallback_used)
            self.assertEqual(res.restored_payment_status, current)
            self.assertEqual(
                res.updated_evidence[LEGACY_FALLBACK_KEY],
                "preserved_current_missing_previous_status",
            )

    def test_reject_non_active_match_does_not_release_or_mutate_ledger_status(self) -> None:
        for candidate_status in ("needs_review", "ai_suggested", "unmatched"):
            res = restore_payment_state_on_rejection(
                existing_evidence={"stage": "stage_3_fuzzy"},
                current_ledger_payment_status="partial",
                previous_match_status=candidate_status,
            )
            self.assertFalse(res.release_ledger)
            self.assertFalse(res.fallback_used)
            self.assertEqual(res.restored_payment_status, "partial")
            self.assertNotIn(LEGACY_FALLBACK_KEY, res.updated_evidence)

    def test_repeated_confirmation_after_auto_match_does_not_overwrite_previous_status(self) -> None:
        # Step 1: auto_matched transitions ledger partial -> paid and records previous="partial"
        auto_res = apply_reconciliation_payment_state(
            existing_evidence={"stage": "stage_1_exact"},
            current_ledger_payment_status="partial",
            bank_amount=Decimal("-100.00"),
            ledger_amount=Decimal("-100.00"),
            bank_direction="debit",
            ledger_direction="debit",
            match_already_active=False,
        )
        self.assertEqual(auto_res.target_payment_status, "paid")
        self.assertEqual(auto_res.updated_evidence[PREVIOUS_PAYMENT_STATUS_KEY], "partial")

        # Step 2: confirm_match on the already auto_matched row where ledger is now "paid"
        confirm_res = apply_reconciliation_payment_state(
            existing_evidence=auto_res.updated_evidence,
            current_ledger_payment_status="paid",
            bank_amount=Decimal("-100.00"),
            ledger_amount=Decimal("-100.00"),
            bank_direction="debit",
            ledger_direction="debit",
            match_already_active=True,
        )
        self.assertEqual(confirm_res.previous_payment_status, "partial")
        self.assertEqual(confirm_res.updated_evidence[PREVIOUS_PAYMENT_STATUS_KEY], "partial")

        # Step 3: reject_match must still restore "partial", not "paid"
        reject_res = restore_payment_state_on_rejection(
            existing_evidence=confirm_res.updated_evidence,
            current_ledger_payment_status="paid",
            previous_match_status="confirmed",
        )
        self.assertEqual(reject_res.restored_payment_status, "partial")
        self.assertFalse(reject_res.fallback_used)

    def test_confirming_legacy_auto_matched_row_without_previous_key_does_not_fabricate_paid(self) -> None:
        confirm_res = apply_reconciliation_payment_state(
            existing_evidence={"stage": "stage_1_exact"},
            current_ledger_payment_status="paid",
            bank_amount=Decimal("-100.00"),
            ledger_amount=Decimal("-100.00"),
            bank_direction="debit",
            ledger_direction="debit",
            match_already_active=True,
        )
        self.assertIsNone(confirm_res.previous_payment_status)
        self.assertNotIn(PREVIOUS_PAYMENT_STATUS_KEY, confirm_res.updated_evidence)


class LockOrderingAndStructuralTests(unittest.TestCase):
    def test_plan_bank_lock_ids_deduplicates_and_sorts_ascending(self) -> None:
        id_high = uuid.UUID("ffffffff-0000-0000-0000-000000000003")
        id_mid = uuid.UUID("88888888-0000-0000-0000-000000000002")
        id_low = uuid.UUID("00000001-0000-0000-0000-000000000001")

        planned = plan_bank_lock_ids(id_high, [id_low, id_high, id_mid, id_low])
        self.assertEqual(planned, [id_low, id_mid, id_high])
        self.assertEqual(sorted_uuid_list([id_high, id_low, id_mid]), [id_low, id_mid, id_high])

    def test_find_unseen_competing_bank_ids_detects_race_discovered_banks(self) -> None:
        b1 = uuid.UUID("00000001-0000-0000-0000-000000000001")
        b2 = uuid.UUID("00000002-0000-0000-0000-000000000002")
        b3 = uuid.UUID("00000003-0000-0000-0000-000000000003")

        self.assertEqual(
            find_unseen_competing_bank_ids({b1, b2}, b1, [b1, b2]),
            [],
        )
        self.assertEqual(
            find_unseen_competing_bank_ids({b1}, b1, [b3, b2, b1]),
            [b2, b3],
        )

    def _get_function_source(self, filepath: pathlib.Path, fn_name: str) -> str:
        source = filepath.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == fn_name:
                segment = ast.get_source_segment(source, node)
                assert segment is not None
                return segment
        self.fail(f"Function {fn_name} not found in {filepath}")

    def test_reconciliation_service_eliminates_late_bank_updates_and_enforces_lock_order(self) -> None:
        svc_path = BACKEND_DIR / "app" / "services" / "reconciliation_service.py"
        full_src = svc_path.read_text(encoding="utf-8")

        # Zero bulk UPDATE bank_lines statements anywhere in reconciliation_service.py
        self.assertNotIn("update(BankLine)", full_src)

        for fn_name in (
            "execute_reconciliation_run",
            "confirm_match",
            "reject_match",
            "create_manual_match",
        ):
            fn_src = self._get_function_source(svc_path, fn_name)
            idx_bank = fn_src.find("BankLine.id.asc()")
            idx_ledger = fn_src.find("LedgerEntry.id.asc()")
            idx_match = fn_src.find("Match.id.asc()")
            self.assertNotEqual(idx_bank, -1, f"{fn_name} missing BankLine.id.asc()")
            self.assertNotEqual(idx_ledger, -1, f"{fn_name} missing LedgerEntry.id.asc()")
            self.assertNotEqual(idx_match, -1, f"{fn_name} missing Match.id.asc()")
            self.assertLess(idx_bank, idx_ledger, f"{fn_name} must lock BankLine before LedgerEntry")
            self.assertLess(idx_ledger, idx_match, f"{fn_name} must lock LedgerEntry before Match")

        for fn_name in ("confirm_match", "create_manual_match"):
            fn_src = self._get_function_source(svc_path, fn_name)
            self.assertIn("plan_bank_lock_ids(", fn_src)
            self.assertIn("find_unseen_competing_bank_ids(", fn_src)
            self.assertIn("db.rollback()", fn_src)

    def test_ai_reconciliation_service_locks_banks_upfront_without_pass2_bank_locks(self) -> None:
        ai_svc_path = BACKEND_DIR / "app" / "services" / "ai_reconciliation_service.py"
        fn_src = self._get_function_source(ai_svc_path, "execute_ai_reconciliation_run")

        idx_run = fn_src.find("select(ReconciliationRun)")
        idx_bank = fn_src.find("BankLine.id.asc()")
        idx_ledger = fn_src.find("LedgerEntry.id.asc()")
        idx_match = fn_src.find("Match.id.asc()")

        self.assertLess(idx_run, idx_bank)
        self.assertLess(idx_bank, idx_ledger)
        self.assertLess(idx_ledger, idx_match)

        # Ensure there is no second select(BankLine) after LedgerEntry lock
        after_ledger = fn_src[idx_ledger:]
        self.assertNotIn("select(BankLine)", after_ledger)
        self.assertIn("locked_banks_by_id.get(prior_match.bank_line_id)", after_ledger)


if __name__ == "__main__":
    unittest.main()
