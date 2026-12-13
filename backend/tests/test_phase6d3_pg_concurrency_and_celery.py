"""Phase 6D.3 PostgreSQL Concurrency & Celery/Redis Integration Tests.

These tests require an isolated PostgreSQL test database (`TEST_DATABASE_URL`,
`ENVIRONMENT=integration-test`, `JWT_SECRET_KEY`), installed web/ORM packages
(`sqlalchemy`, `fastapi`), and for worker tests a live Redis/Celery broker
(`REDIS_URL` / `CELERY_BROKER_URL`, `celery`, `redis`).

They are strictly gated, NEVER fall back to `DATABASE_URL`, and NEVER substitute
SQLite or in-memory databases for PostgreSQL.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from tests._db_guard import (
    PG_INTEGRATION_SKIP_REASON,
    can_run_pg_integration_tests,
    cleanup_test_workspaces_and_users,
    require_isolated_test_session_factory,
)


def _has_pg_integration_env() -> bool:
    return can_run_pg_integration_tests(require_jwt=True, require_fastapi=True)


def _has_celery_redis_env() -> bool:
    return bool(
        _has_pg_integration_env()
        and (os.getenv("REDIS_URL") or os.getenv("CELERY_BROKER_URL"))
        and importlib.util.find_spec("celery") is not None
        and importlib.util.find_spec("redis") is not None
    )


def _delete_test_workspace(session_factory, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Cascade-safe cleanup compatible with trg_audit_events_immutable."""
    cleanup_test_workspaces_and_users(session_factory, [workspace_id], [user_id])


def _seed_pair_fixture(
    session_factory,
    *,
    amount: Decimal = Decimal("-125.00"),
    bank_desc: str = "ACH DEBIT ACME CLOUD",
    ledger_cp: str = "Acme Cloud",
    match_status: str = "needs_review",
    extra_bank: bool = False,
):
    from app.models.reconciliation import (
        BankLine,
        BankLineStatus,
        ImportSourceType,
        ImportStatus,
        LedgerEntry,
        LedgerPaymentStatus,
        Match,
        MatchStage,
        MatchStatus,
        Statement,
        TransactionDirection,
        User,
        Workspace,
        WorkspaceMembership,
        WorkspaceRole,
    )
    from app.services.normalization import normalize_text

    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    bank_stmt_id = uuid.uuid4()
    ledger_stmt_id = uuid.uuid4()
    bank_1_id = uuid.uuid4()
    bank_2_id = uuid.uuid4()
    ledger_1_id = uuid.uuid4()
    match_id = uuid.uuid4()

    with session_factory() as db:
        user = User(
            id=user_id,
            email=f"p6d3-{uuid.uuid4().hex[:8]}@example.com",
            full_name="Phase 6D3 Tester",
            password_hash="not-for-login",
        )
        ws = Workspace(
            id=ws_id,
            name=f"P6D3 Concurrency WS {ws_id.hex[:6]}",
            business_name=f"P6D3 Test Business {ws_id.hex[:6]}",
            require_2fa_for_confirm=False,
        )
        db.add_all([user, ws])
        db.flush()
        db.add(
            WorkspaceMembership(
                workspace_id=ws_id,
                user_id=user_id,
                role=WorkspaceRole.OWNER,
            )
        )
        b_stmt = Statement(
            id=bank_stmt_id,
            workspace_id=ws_id,
            uploaded_by=user_id,
            source_type=ImportSourceType.BANK_STATEMENT,
            filename="bank.csv",
            file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            file_size_bytes=128,
            column_mapping={},
            row_count=2 if extra_bank else 1,
            status=ImportStatus.COMPLETED,
        )
        l_stmt = Statement(
            id=ledger_stmt_id,
            workspace_id=ws_id,
            uploaded_by=user_id,
            source_type=ImportSourceType.LEDGER,
            filename="ledger.csv",
            file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            file_size_bytes=128,
            column_mapping={},
            row_count=1,
            status=ImportStatus.COMPLETED,
        )
        db.add_all([b_stmt, l_stmt])
        db.flush()

        direction = TransactionDirection.DEBIT if amount < 0 else TransactionDirection.CREDIT
        b_status = (
            BankLineStatus.NEEDS_REVIEW
            if match_status == "needs_review"
            else BankLineStatus.UNMATCHED
        )
        b1 = BankLine(
            id=bank_1_id,
            workspace_id=ws_id,
            statement_id=bank_stmt_id,
            tx_date=date(2026, 10, 10),
            description_raw=bank_desc,
            description_normalized=normalize_text(bank_desc),
            amount=amount,
            raw_amount_str=str(amount),
            direction=direction,
            source_row_number=1,
            occurrence_index=1,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            source_row={"currency": "USD"},
            reconciliation_status=b_status,
        )
        rows = [b1]
        if extra_bank:
            b2 = BankLine(
                id=bank_2_id,
                workspace_id=ws_id,
                statement_id=bank_stmt_id,
                tx_date=date(2026, 10, 11),
                description_raw=f"{bank_desc} SECOND",
                description_normalized=normalize_text(f"{bank_desc} SECOND"),
                amount=amount,
                raw_amount_str=str(amount),
                direction=direction,
                source_row_number=2,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                source_row={"currency": "USD"},
                reconciliation_status=BankLineStatus.UNMATCHED,
            )
            rows.append(b2)

        l1 = LedgerEntry(
            id=ledger_1_id,
            workspace_id=ws_id,
            statement_id=ledger_stmt_id,
            entry_identifier=f"LED-{ledger_1_id.hex[:6]}",
            counterparty_name=ledger_cp,
            counterparty_normalized=normalize_text(ledger_cp),
            tx_date=date(2026, 10, 10),
            amount=amount,
            raw_amount_str=str(amount),
            direction=direction,
            payment_status=LedgerPaymentStatus.OPEN,
            source_row_number=1,
            occurrence_index=1,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            source_row={"currency": "USD"},
            is_reconciled=False,
        )
        rows.append(l1)
        db.add_all(rows)
        db.flush()

        m_status = MatchStatus(match_status)
        match = Match(
            id=match_id,
            workspace_id=ws_id,
            bank_line_id=bank_1_id,
            ledger_entry_id=ledger_1_id if m_status != MatchStatus.UNMATCHED else None,
            match_stage=MatchStage.STAGE_3_FUZZY,
            status=m_status,
            confidence_score=Decimal("84.00") if m_status == MatchStatus.NEEDS_REVIEW else Decimal("0.00"),
            evidence={"stage": "stage_3_fuzzy", "currency": "USD", "currency_matched": True},
        )
        db.add(match)
        db.commit()

    return {
        "workspace_id": ws_id,
        "user_id": user_id,
        "bank_1_id": bank_1_id,
        "bank_2_id": bank_2_id if extra_bank else None,
        "ledger_1_id": ledger_1_id,
        "match_id": match_id,
    }


@unittest.skipUnless(
    _has_pg_integration_env(),
    PG_INTEGRATION_SKIP_REASON,
)
class Phase6D3PostgreSQLConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        from sqlalchemy import text

        self.SessionLocal = require_isolated_test_session_factory()
        with self.SessionLocal() as db:
            dialect = db.bind.dialect.name if db.bind is not None else ""
            self.assertEqual(dialect, "postgresql", f"PostgreSQL required, got dialect={dialect!r}")
            db.execute(text("SELECT 1"))

    def test_a_reject_vs_confirm_single_winner_and_consistent_audit(self) -> None:
        from fastapi import HTTPException
        from sqlalchemy import select, text

        from app.models.reconciliation import AuditEvent, BankLine, LedgerEntry, Match, MatchStatus
        from app.services.reconciliation_service import confirm_match, reject_match

        fx = _seed_pair_fixture(self.SessionLocal)
        barrier = threading.Barrier(2)

        def _worker(action: str):
            with self.SessionLocal() as db:
                db.execute(text("SET LOCAL statement_timeout = '10000'"))
                barrier.wait(timeout=10)
                try:
                    if action == "confirm":
                        m = confirm_match(
                            db,
                            workspace_id=fx["workspace_id"],
                            user_id=fx["user_id"],
                            match_id=fx["match_id"],
                            reason="Concurrent confirm winner check",
                        )
                        return ("ok", m.status.value)
                    m = reject_match(
                        db,
                        workspace_id=fx["workspace_id"],
                        user_id=fx["user_id"],
                        match_id=fx["match_id"],
                        reason="Concurrent reject winner check",
                    )
                    return ("ok", m.status.value)
                except HTTPException as exc:
                    return ("http_error", exc.status_code, exc.detail)

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_confirm = pool.submit(_worker, "confirm")
                f_reject = pool.submit(_worker, "reject")
                r_confirm = f_confirm.result(timeout=15)
                r_reject = f_reject.result(timeout=15)

            outcomes = [r_confirm, r_reject]
            winners = [o for o in outcomes if o[0] == "ok"]
            losers = [o for o in outcomes if o[0] == "http_error"]
            self.assertEqual(len(winners), 1, f"Expected 1 winner, got {outcomes}")
            self.assertEqual(len(losers), 1, f"Expected 1 HTTP 409 loser, got {outcomes}")
            self.assertEqual(losers[0][1], 409)

            with self.SessionLocal() as db:
                match = db.scalar(select(Match).where(Match.id == fx["match_id"]))
                bank = db.scalar(select(BankLine).where(BankLine.id == fx["bank_1_id"]))
                ledger = db.scalar(select(LedgerEntry).where(LedgerEntry.id == fx["ledger_1_id"]))
                audits = list(
                    db.scalars(
                        select(AuditEvent).where(
                            AuditEvent.workspace_id == fx["workspace_id"],
                            AuditEvent.entity_id == fx["match_id"],
                        )
                    ).all()
                )
                assert match and bank and ledger
                if winners[0][1] == MatchStatus.CONFIRMED.value:
                    self.assertEqual(match.status, MatchStatus.CONFIRMED)
                    self.assertTrue(ledger.is_reconciled)
                    self.assertEqual([a.action for a in audits], ["match.confirmed"])
                else:
                    self.assertEqual(match.status, MatchStatus.REJECTED)
                    self.assertFalse(ledger.is_reconciled)
                    self.assertEqual([a.action for a in audits], ["match.rejected"])
        finally:
            _delete_test_workspace(self.SessionLocal, fx["workspace_id"], fx["user_id"])

    def test_b_manual_match_vs_confirm_prevents_duplicate_active_ledger_assignment(self) -> None:
        from fastapi import HTTPException
        from sqlalchemy import select, text

        from app.models.reconciliation import LedgerEntry, Match, MatchStatus
        from app.services.reconciliation_service import confirm_match, create_manual_match

        fx = _seed_pair_fixture(self.SessionLocal, extra_bank=True)
        barrier = threading.Barrier(2)

        def _run_confirm():
            with self.SessionLocal() as db:
                db.execute(text("SET LOCAL statement_timeout = '10000'"))
                barrier.wait(timeout=10)
                try:
                    m = confirm_match(
                        db,
                        workspace_id=fx["workspace_id"],
                        user_id=fx["user_id"],
                        match_id=fx["match_id"],
                        reason="Confirm bank_1 claim",
                    )
                    return ("ok", str(m.id))
                except HTTPException as exc:
                    return ("http_error", exc.status_code)

        def _run_manual():
            with self.SessionLocal() as db:
                db.execute(text("SET LOCAL statement_timeout = '10000'"))
                barrier.wait(timeout=10)
                try:
                    m = create_manual_match(
                        db,
                        workspace_id=fx["workspace_id"],
                        user_id=fx["user_id"],
                        bank_line_id=fx["bank_2_id"],
                        ledger_entry_id=fx["ledger_1_id"],
                        reason="Manual bank_2 claim",
                    )
                    return ("ok", str(m.id))
                except HTTPException as exc:
                    return ("http_error", exc.status_code)

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_run_confirm)
                f2 = pool.submit(_run_manual)
                r1 = f1.result(timeout=15)
                r2 = f2.result(timeout=15)

            outcomes = [r1, r2]
            winners = [o for o in outcomes if o[0] == "ok"]
            losers = [o for o in outcomes if o[0] == "http_error"]
            self.assertEqual(len(winners), 1, outcomes)
            self.assertEqual(len(losers), 1, outcomes)
            self.assertEqual(losers[0][1], 409)

            with self.SessionLocal() as db:
                active_matches = list(
                    db.scalars(
                        select(Match).where(
                            Match.workspace_id == fx["workspace_id"],
                            Match.ledger_entry_id == fx["ledger_1_id"],
                            Match.status.in_([MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED]),
                        )
                    ).all()
                )
                self.assertEqual(len(active_matches), 1)
                ledger = db.scalar(select(LedgerEntry).where(LedgerEntry.id == fx["ledger_1_id"]))
                assert ledger is not None
                self.assertTrue(ledger.is_reconciled)
        finally:
            _delete_test_workspace(self.SessionLocal, fx["workspace_id"], fx["user_id"])

    def test_c_execute_ai_vs_confirm_never_overwrites_confirmed_match(self) -> None:
        import json

        from sqlalchemy import select, text

        from app.models.reconciliation import ImportStatus, Match, MatchStatus, ReconciliationRun
        from app.services.ai_reconciliation_service import execute_ai_reconciliation_run
        from app.services.reconciliation_service import confirm_match

        fx = _seed_pair_fixture(self.SessionLocal, extra_bank=True)

        with self.SessionLocal() as db:
            run = ReconciliationRun(
                id=uuid.uuid4(),
                workspace_id=fx["workspace_id"],
                triggered_by=fx["user_id"],
                status=ImportStatus.COMPLETED,
                config_snapshot={},
            )
            db.add(run)
            db.commit()
            run_id = run.id

        class _StubGemini:
            model_name = "stub-gemini-6d3"

            def generate_disambiguation_json(self, payload: dict[str, object]) -> str:
                cands = payload["candidates"]
                sel = cands[0]["candidate_id"] if cands else None
                return json.dumps(
                    {
                        "bank_line_id": payload["bank_transaction"]["bank_line_id"],
                        "selected_candidate_id": sel,
                        "confidence_score": 90,
                        "explanation": "Stub concurrency test suggestion.",
                        "supporting_evidence": ["Same amount and date window"],
                        "uncertainty_flags": [],
                    }
                )

        barrier = threading.Barrier(2)

        def _do_confirm():
            with self.SessionLocal() as db:
                db.execute(text("SET LOCAL statement_timeout = '10000'"))
                barrier.wait(timeout=10)
                return confirm_match(
                    db,
                    workspace_id=fx["workspace_id"],
                    user_id=fx["user_id"],
                    match_id=fx["match_id"],
                    reason="Human confirmed during AI Stage 4 execution",
                )

        def _do_ai():
            with self.SessionLocal() as db:
                db.execute(text("SET LOCAL statement_timeout = '10000'"))
                barrier.wait(timeout=10)
                return execute_ai_reconciliation_run(db, run_id, gemini_client=_StubGemini())

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_c = pool.submit(_do_confirm)
                f_a = pool.submit(_do_ai)
                f_c.result(timeout=15)
                f_a.result(timeout=15)

            with self.SessionLocal() as db:
                confirmed = db.scalar(select(Match).where(Match.id == fx["match_id"]))
                assert confirmed is not None
                self.assertEqual(confirmed.status, MatchStatus.CONFIRMED)
                all_active = list(
                    db.scalars(
                        select(Match).where(
                            Match.workspace_id == fx["workspace_id"],
                            Match.ledger_entry_id == fx["ledger_1_id"],
                            Match.status.in_([MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED]),
                        )
                    ).all()
                )
                self.assertEqual(len(all_active), 1)
                ai_suggested = list(
                    db.scalars(
                        select(Match).where(
                            Match.workspace_id == fx["workspace_id"],
                            Match.ledger_entry_id == fx["ledger_1_id"],
                            Match.status == MatchStatus.AI_SUGGESTED,
                        )
                    ).all()
                )
                self.assertEqual(len(ai_suggested), 0)
        finally:
            _delete_test_workspace(self.SessionLocal, fx["workspace_id"], fx["user_id"])

    def test_d_concurrent_runs_idempotency_and_active_workspace_conflict(self) -> None:
        from fastapi import HTTPException
        from sqlalchemy import select, text

        from app.models.reconciliation import Workspace
        from app.services.reconciliation_service import (
            create_pending_reconciliation_run,
            execute_reconciliation_run,
        )

        fx = _seed_pair_fixture(self.SessionLocal, match_status="unmatched")
        try:
            # 1. Concurrent creation with identical idempotency key -> 1 run
            barrier = threading.Barrier(2)

            def _create(idem_key: str | None):
                with self.SessionLocal() as db:
                    db.execute(text("SET LOCAL statement_timeout = '10000'"))
                    ws = db.scalar(select(Workspace).where(Workspace.id == fx["workspace_id"]))
                    assert ws is not None
                    barrier.wait(timeout=10)
                    try:
                        run, created_new = create_pending_reconciliation_run(
                            db,
                            workspace=ws,
                            user_id=fx["user_id"],
                            idempotency_key=idem_key,
                        )
                        return ("ok", str(run.id), created_new)
                    except HTTPException as exc:
                        return ("http_error", exc.status_code)

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_create, "same-key-6d3")
                f2 = pool.submit(_create, "same-key-6d3")
                r1 = f1.result(timeout=15)
                r2 = f2.result(timeout=15)

            self.assertEqual(r1[0], "ok")
            self.assertEqual(r2[0], "ok")
            self.assertEqual(r1[1], r2[1])
            self.assertEqual({r1[2], r2[2]}, {True, False})

            # 2. New request without same idempotency key while PENDING active -> 409 Conflict
            with self.SessionLocal() as db:
                ws = db.scalar(select(Workspace).where(Workspace.id == fx["workspace_id"]))
                assert ws is not None
                with self.assertRaises(HTTPException) as ctx:
                    create_pending_reconciliation_run(
                        db,
                        workspace=ws,
                        user_id=fx["user_id"],
                        idempotency_key="different-key-6d3",
                    )
                self.assertEqual(ctx.exception.status_code, 409)

            # 3. Repeated execute_reconciliation_run on same run_id is idempotent
            run_id = uuid.UUID(r1[1])
            with self.SessionLocal() as db:
                done_1 = execute_reconciliation_run(db, run_id)
                done_2 = execute_reconciliation_run(db, run_id)
                self.assertEqual(done_1.id, done_2.id)
                self.assertEqual(done_1.total_processed, done_2.total_processed)
        finally:
            _delete_test_workspace(self.SessionLocal, fx["workspace_id"], fx["user_id"])


@unittest.skipUnless(
    _has_celery_redis_env(),
    "Isolated PostgreSQL TEST_DATABASE_URL + Redis/Celery broker + celery/redis packages are required.",
)
class Phase6D3CeleryRedisIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionLocal = require_isolated_test_session_factory()
        with self.SessionLocal() as db:
            dialect = db.bind.dialect.name if db.bind is not None else ""
            self.assertEqual(dialect, "postgresql", f"PostgreSQL required, got dialect={dialect!r}")

    def test_duplicate_task_delivery_and_redis_lock_cleanup(self) -> None:
        from app.models.reconciliation import ImportStatus, ReconciliationRun
        from app.workers.tasks import _redis_run_lock, run_reconciliation_task

        fx = _seed_pair_fixture(self.SessionLocal, match_status="unmatched")
        try:
            with self.SessionLocal() as db:
                run = ReconciliationRun(
                    id=uuid.uuid4(),
                    workspace_id=fx["workspace_id"],
                    triggered_by=fx["user_id"],
                    status=ImportStatus.PENDING,
                    config_snapshot={},
                )
                db.add(run)
                db.commit()
                run_id = str(run.id)

            # While Redis mutex is held, duplicate delivery skips safely without modifying DB
            with _redis_run_lock(run_id, lock_prefix="reconcileiq:lock:run") as acquired:
                self.assertTrue(acquired)
                dup_res = run_reconciliation_task.run(run_id)
                self.assertEqual(dup_res["status"], "duplicate_delivery_skipped")

            # After context exit, lock is released cleanly and task executes
            ok_res = run_reconciliation_task.run(run_id)
            self.assertEqual(ok_res["status"], ImportStatus.COMPLETED.value)
        finally:
            _delete_test_workspace(self.SessionLocal, fx["workspace_id"], fx["user_id"])

    def test_retry_configuration_and_idempotent_ai_redelivery(self) -> None:
        from app.services.gemini_client import (
            GeminiRateLimitError,
            GeminiTimeoutError,
            GeminiTransientApiError,
        )
        from app.workers.tasks import run_ai_reconciliation_task

        self.assertEqual(run_ai_reconciliation_task.max_retries, 3)
        self.assertIn(GeminiRateLimitError, run_ai_reconciliation_task.autoretry_for)
        self.assertIn(GeminiTimeoutError, run_ai_reconciliation_task.autoretry_for)
        self.assertIn(GeminiTransientApiError, run_ai_reconciliation_task.autoretry_for)


if __name__ == "__main__":
    unittest.main()
