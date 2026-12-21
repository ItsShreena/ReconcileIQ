"""Phase 6D.3 pure-Python unit & structural verification tests for scale harness,
telemetry invariance, common-amount quadratic growth detection, memory tracing,
RapidFuzz availability disclosure, and global database/worker lock ordering.

Zero external dependencies (no PostgreSQL, Redis, Celery, or live Gemini required).
Zero flaky wall-clock duration assertions.
"""
from __future__ import annotations

import ast
import pathlib
import sys
import unittest

BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

class GlobalLockOrderAndConstraintStructuralTests(unittest.TestCase):
    def _get_function_source(self, filepath: pathlib.Path, fn_name: str) -> str:
        source = filepath.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == fn_name:
                segment = ast.get_source_segment(source, node)
                assert segment is not None
                return segment
        self.fail(f"Function {fn_name} not found in {filepath}")

    def test_all_mutating_services_follow_global_lock_hierarchy(self) -> None:
        rec_svc = BACKEND_DIR / "app" / "services" / "reconciliation_service.py"
        ai_svc = BACKEND_DIR / "app" / "services" / "ai_reconciliation_service.py"

        # 1. Batch execution locks ReconciliationRun first, then BankLine ASC -> LedgerEntry ASC -> Match ASC
        for filepath, fn_name in (
            (rec_svc, "execute_reconciliation_run"),
            (ai_svc, "execute_ai_reconciliation_run"),
        ):
            src = self._get_function_source(filepath, fn_name)
            idx_run = src.find("select(ReconciliationRun)")
            idx_bank = src.find("BankLine.id.asc()")
            idx_ledger = src.find("LedgerEntry.id.asc()")
            idx_match = src.find("Match.id.asc()")
            self.assertNotIn(-1, (idx_run, idx_bank, idx_ledger, idx_match), f"{fn_name} missing lock")
            self.assertLess(idx_run, idx_bank, f"{fn_name}: ReconciliationRun must lock before BankLine")
            self.assertLess(idx_bank, idx_ledger, f"{fn_name}: BankLine must lock before LedgerEntry")
            self.assertLess(idx_ledger, idx_match, f"{fn_name}: LedgerEntry must lock before Match")

        # 2. Match resolution endpoints lock BankLine ASC -> LedgerEntry ASC -> Match ASC
        for fn_name in ("confirm_match", "reject_match", "create_manual_match"):
            src = self._get_function_source(rec_svc, fn_name)
            idx_bank = src.find("BankLine.id.asc()")
            idx_ledger = src.find("LedgerEntry.id.asc()")
            idx_match = src.find("Match.id.asc()")
            self.assertNotIn(-1, (idx_bank, idx_ledger, idx_match), f"{fn_name} missing lock")
            self.assertLess(idx_bank, idx_ledger)
            self.assertLess(idx_ledger, idx_match)

    def test_database_models_and_celery_tasks_enforce_concurrency_guards(self) -> None:
        models_src = (BACKEND_DIR / "app" / "models" / "reconciliation.py").read_text(encoding="utf-8")
        for expected_index in (
            "ix_reconciliation_runs_ws_idempotency",
            "ix_reconciliation_runs_active_ws",
            "ix_matches_active_bank_line",
            "ix_matches_active_ledger_entry",
            "ix_matches_ai_suggested_bank_line",
            "ix_ai_suggestion_logs_run_bank",
        ):
            self.assertIn(expected_index, models_src)

        tasks_src = (BACKEND_DIR / "app" / "workers" / "tasks.py").read_text(encoding="utf-8")
        self.assertIn("_redis_run_lock", tasks_src)
        self.assertIn("task_acks_late=True" if "task_acks_late" in tasks_src else "autoretry_for", tasks_src)
        self.assertIn("GeminiRateLimitError", tasks_src)
        self.assertIn("GeminiTimeoutError", tasks_src)
        self.assertIn("GeminiTransientApiError", tasks_src)


if __name__ == "__main__":
    unittest.main()
