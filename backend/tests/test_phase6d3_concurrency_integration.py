"""Phase 6D.3 PostgreSQL & Celery/Redis concurrency integration tests.

Strictly gated on real external infrastructure (isolated PostgreSQL `TEST_DATABASE_URL` +
`ENVIRONMENT=integration-test` + `JWT_SECRET_KEY`, and Redis/Celery `REDIS_URL` + installed
dependencies). Never falls back to `DATABASE_URL` and never uses SQLite or mocked DB locks.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from tests._db_guard import (
    PG_INTEGRATION_SKIP_REASON,
    can_run_pg_integration_tests,
    cleanup_test_workspaces_and_users,
    require_isolated_test_session_factory,
)


def _has_postgres_env() -> bool:
    return can_run_pg_integration_tests(require_jwt=True, require_fastapi=True)


def _has_celery_redis_env() -> bool:
    if not _has_postgres_env():
        return False
    redis_url = os.getenv("REDIS_URL") or os.getenv("CELERY_BROKER_URL")
    if not redis_url:
        return False
    if importlib.util.find_spec("celery") is None or importlib.util.find_spec("redis") is None:
        return False
    try:
        import redis

        client = redis.Redis.from_url(redis_url, socket_connect_timeout=1.5)
        return bool(client.ping())
    except Exception:
        return False


_PG_SKIP_REASON = PG_INTEGRATION_SKIP_REASON
_CELERY_SKIP_REASON = (
    "Live Redis (REDIS_URL/CELERY_BROKER_URL), Celery, and isolated PostgreSQL TEST_DATABASE_URL "
    "are required for Celery/Redis worker reliability integration tests."
)


def _require_pg_session_factory() -> Any:
    session_factory = require_isolated_test_session_factory()
    with session_factory() as db:
        dialect = db.bind.dialect.name if db.bind is not None else ""
        assert dialect == "postgresql", f"PostgreSQL required, got dialect={dialect!r}"
    return session_factory


def _configure_bounded_pg_session(db: Any, timeout_ms: int = 8000) -> None:
    from sqlalchemy import text

    db.execute(text(f"SET LOCAL statement_timeout = '{int(timeout_ms)}'"))
    db.execute(text(f"SET LOCAL lock_timeout = '{int(timeout_ms)}'"))


def _seed_workspace_and_user(db: Any) -> tuple[Any, Any]:
    from app.models.reconciliation import User, Workspace, WorkspaceMembership, WorkspaceRole

    user = User(
        email=f"conc-{uuid.uuid4().hex[:8]}@example.com",
        password_hash="not-used-in-service-race",
        full_name="Concurrency Tester",
    )
    ws = Workspace(
        name=f"Conc WS {uuid.uuid4().hex[:6]}",
        business_name="Concurrency Test Biz",
        base_currency="USD",
        require_2fa_for_confirm=True,
    )
    db.add_all([user, ws])
    db.flush()
    db.add(
        WorkspaceMembership(
            workspace_id=ws.id,
            user_id=user.id,
            role=WorkspaceRole.OWNER,
        )
    )
    db.flush()
    return ws, user


def _seed_statements(db: Any, ws_id: uuid.UUID, user_id: uuid.UUID) -> tuple[Any, Any]:
    from app.models.reconciliation import ImportSourceType, ImportStatus, Statement

    b_stmt = Statement(
        workspace_id=ws_id,
        uploaded_by=user_id,
        source_type=ImportSourceType.BANK_STATEMENT,
        filename=f"bank_{uuid.uuid4().hex[:6]}.csv",
        file_sha256=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        file_size_bytes=128,
        column_mapping={"tx_date": "Date", "description": "Description", "amount": "Amount"},
        row_count=2,
        status=ImportStatus.COMPLETED,
    )
    l_stmt = Statement(
        workspace_id=ws_id,
        uploaded_by=user_id,
        source_type=ImportSourceType.LEDGER,
        filename=f"ledger_{uuid.uuid4().hex[:6]}.csv",
        file_sha256=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        file_size_bytes=128,
        column_mapping={
            "entry_identifier": "ID",
            "counterparty_name": "Vendor",
            "tx_date": "Date",
            "amount": "Amount",
        },
        row_count=2,
        status=ImportStatus.COMPLETED,
    )
    db.add_all([b_stmt, l_stmt])
    db.flush()
    return b_stmt, l_stmt


def _make_bank_line(
    db: Any,
    ws_id: uuid.UUID,
    stmt_id: uuid.UUID,
    *,
    tag: str,
    amount: Decimal = Decimal("-50.00"),
    desc: str = "BLUE BOTTLE COFFEE",
    bank_id: uuid.UUID | None = None,
    status_val: Any = None,
) -> Any:
    from app.models.reconciliation import BankLine, BankLineStatus, TransactionDirection

    direction = TransactionDirection.CREDIT if amount > 0 else TransactionDirection.DEBIT
    b = BankLine(
        id=bank_id or uuid.uuid4(),
        workspace_id=ws_id,
        statement_id=stmt_id,
        tx_date=date(2026, 10, 12),
        description_raw=f"{desc} {tag}",
        description_normalized=f"{desc.lower()} {tag.lower()}",
        amount=amount,
        raw_amount_str=str(amount),
        direction=direction,
        source_row_number=1,
        occurrence_index=1,
        content_hash=hashlib.sha256(f"b-{tag}-{uuid.uuid4()}".encode()).hexdigest(),
        row_hash=hashlib.sha256(f"br-{tag}-{uuid.uuid4()}".encode()).hexdigest(),
        reconciliation_status=status_val or BankLineStatus.UNMATCHED,
    )
    db.add(b)
    db.flush()
    return b


def _make_ledger_entry(
    db: Any,
    ws_id: uuid.UUID,
    stmt_id: uuid.UUID,
    *,
    tag: str,
    amount: Decimal = Decimal("-50.00"),
    counterparty: str = "Blue Bottle Coffee",
    ledger_id: uuid.UUID | None = None,
    payment_status: Any = None,
) -> Any:
    from app.models.reconciliation import LedgerEntry, LedgerPaymentStatus, TransactionDirection

    direction = TransactionDirection.CREDIT if amount > 0 else TransactionDirection.DEBIT
    ledger = LedgerEntry(
        id=ledger_id or uuid.uuid4(),
        workspace_id=ws_id,
        statement_id=stmt_id,
        entry_identifier=f"LED-{tag}-{uuid.uuid4().hex[:4]}",
        counterparty_name=counterparty,
        counterparty_normalized=counterparty.lower(),
        tx_date=date(2026, 10, 12),
        amount=amount,
        raw_amount_str=str(amount),
        direction=direction,
        payment_status=payment_status or LedgerPaymentStatus.OPEN,
        source_row_number=1,
        occurrence_index=1,
        content_hash=hashlib.sha256(f"l-{tag}-{uuid.uuid4()}".encode()).hexdigest(),
        row_hash=hashlib.sha256(f"lr-{tag}-{uuid.uuid4()}".encode()).hexdigest(),
    )
    db.add(ledger)
    db.flush()
    return ledger


@pytest.mark.skipif(not _has_postgres_env(), reason=_PG_SKIP_REASON)
def test_concurrency_a_reject_vs_confirm_match_postgresql() -> None:
    """Scenario A: Concurrent confirm_match vs reject_match yields exactly 1 winner & consistent state."""
    from fastapi import HTTPException
    from sqlalchemy import select

    from app.models.reconciliation import (
        BankLine,
        BankLineStatus,
        LedgerEntry,
        LedgerPaymentStatus,
        Match,
        MatchStage,
        MatchStatus,
    )
    from app.services.reconciliation_service import confirm_match, reject_match

    SessionLocal = _require_pg_session_factory()
    ws_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    try:
        with SessionLocal() as db:
            ws, user = _seed_workspace_and_user(db)
            b_stmt, l_stmt = _seed_statements(db, ws.id, user.id)
            bank = _make_bank_line(db, ws.id, b_stmt.id, tag="A1", status_val=BankLineStatus.NEEDS_REVIEW)
            ledger = _make_ledger_entry(
                db, ws.id, l_stmt.id, tag="A1", payment_status=LedgerPaymentStatus.PARTIAL
            )
            match = Match(
                workspace_id=ws.id,
                bank_line_id=bank.id,
                ledger_entry_id=ledger.id,
                match_stage=MatchStage.STAGE_3_FUZZY,
                status=MatchStatus.NEEDS_REVIEW,
                confidence_score=Decimal("87.00"),
                evidence={"stage": "stage_3_fuzzy"},
            )
            db.add(match)
            db.commit()
            ws_id, user_id, match_id, bank_id, ledger_id = (
                ws.id,
                user.id,
                match.id,
                bank.id,
                ledger.id,
            )

        barrier = threading.Barrier(2)

        def _run_confirm() -> str:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s)
                barrier.wait(timeout=5)
                try:
                    m = confirm_match(
                        s,
                        workspace_id=ws_id,
                        user_id=user_id,
                        match_id=match_id,
                        reason="Verified receipt",
                    )
                    return f"ok:{m.status.value}"
                except HTTPException as exc:
                    return f"http:{exc.status_code}"

        def _run_reject() -> str:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s)
                barrier.wait(timeout=5)
                try:
                    m = reject_match(
                        s,
                        workspace_id=ws_id,
                        user_id=user_id,
                        match_id=match_id,
                        reason="Mismatch noted",
                    )
                    return f"ok:{m.status.value}"
                except HTTPException as exc:
                    return f"http:{exc.status_code}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_confirm = pool.submit(_run_confirm)
            f_reject = pool.submit(_run_reject)
            r_confirm = f_confirm.result(timeout=15)
            r_reject = f_reject.result(timeout=15)

        outcomes = sorted([r_confirm, r_reject])
        assert (
            outcomes in (["http:409", "ok:confirmed"], ["http:409", "ok:rejected"])
        ), f"Unexpected race outcomes: {outcomes}"

        with SessionLocal() as check_db:
            final_match = check_db.scalar(select(Match).where(Match.id == match_id))
            final_bank = check_db.scalar(select(BankLine).where(BankLine.id == bank_id))
            final_ledger = check_db.scalar(select(LedgerEntry).where(LedgerEntry.id == ledger_id))
            assert final_match is not None and final_bank is not None and final_ledger is not None
            if final_match.status == MatchStatus.CONFIRMED:
                assert final_bank.reconciliation_status == BankLineStatus.CONFIRMED
                assert final_ledger.is_reconciled is True
                assert final_ledger.payment_status == LedgerPaymentStatus.PAID
            else:
                assert final_match.status == MatchStatus.REJECTED
                assert final_bank.reconciliation_status == BankLineStatus.UNMATCHED
                assert final_ledger.is_reconciled is False
                assert final_ledger.payment_status == LedgerPaymentStatus.PARTIAL
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, [ws_id], [user_id])


@pytest.mark.skipif(not _has_postgres_env(), reason=_PG_SKIP_REASON)
def test_concurrency_b_create_manual_match_vs_confirm_match_postgresql() -> None:
    """Scenario B: Concurrent create_manual_match vs confirm_match targeting the same LedgerEntry."""
    from fastapi import HTTPException
    from sqlalchemy import select

    from app.models.reconciliation import (
        BankLine,
        BankLineStatus,
        LedgerEntry,
        Match,
        MatchStage,
        MatchStatus,
    )
    from app.services.reconciliation_service import confirm_match, create_manual_match

    SessionLocal = _require_pg_session_factory()
    ws_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    try:
        with SessionLocal() as db:
            ws, user = _seed_workspace_and_user(db)
            b_stmt, l_stmt = _seed_statements(db, ws.id, user.id)
            b1 = _make_bank_line(db, ws.id, b_stmt.id, tag="B1", status_val=BankLineStatus.NEEDS_REVIEW)
            b2 = _make_bank_line(db, ws.id, b_stmt.id, tag="B2", status_val=BankLineStatus.NEEDS_REVIEW)
            shared_ledger = _make_ledger_entry(db, ws.id, l_stmt.id, tag="B-SHARED")
            m1 = Match(
                workspace_id=ws.id,
                bank_line_id=b1.id,
                ledger_entry_id=shared_ledger.id,
                match_stage=MatchStage.STAGE_2_AMOUNT_DATE,
                status=MatchStatus.NEEDS_REVIEW,
                confidence_score=Decimal("84.00"),
                evidence={"stage": "stage_2_amount_date"},
            )
            m2 = Match(
                workspace_id=ws.id,
                bank_line_id=b2.id,
                ledger_entry_id=shared_ledger.id,
                match_stage=MatchStage.STAGE_2_AMOUNT_DATE,
                status=MatchStatus.NEEDS_REVIEW,
                confidence_score=Decimal("83.00"),
                evidence={"stage": "stage_2_amount_date"},
            )
            db.add_all([m1, m2])
            db.commit()
            ws_id, user_id, m1_id, b1_id, b2_id, l_id = (
                ws.id,
                user.id,
                m1.id,
                b1.id,
                b2.id,
                shared_ledger.id,
            )

        barrier = threading.Barrier(2)

        def _run_confirm_b1() -> str:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s)
                barrier.wait(timeout=5)
                try:
                    m = confirm_match(s, workspace_id=ws_id, user_id=user_id, match_id=m1_id)
                    return f"confirm:{m.bank_line_id}"
                except HTTPException as exc:
                    return f"http:{exc.status_code}"

        def _run_manual_b2() -> str:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s)
                barrier.wait(timeout=5)
                try:
                    m = create_manual_match(
                        s,
                        workspace_id=ws_id,
                        user_id=user_id,
                        bank_line_id=b2_id,
                        ledger_entry_id=l_id,
                        reason="Manual operator override",
                    )
                    return f"manual:{m.bank_line_id}"
                except HTTPException as exc:
                    return f"http:{exc.status_code}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            r_confirm = pool.submit(_run_confirm_b1)
            r_manual = pool.submit(_run_manual_b2)
            out1 = r_confirm.result(timeout=15)
            out2 = r_manual.result(timeout=15)

        winners = [x for x in (out1, out2) if not x.startswith("http:")]
        losers = [x for x in (out1, out2) if x.startswith("http:")]
        assert len(winners) == 1 and losers == ["http:409"], f"Unexpected outcomes: {(out1, out2)}"

        with SessionLocal() as check_db:
            active_matches = list(
                check_db.scalars(
                    select(Match).where(
                        Match.workspace_id == ws_id,
                        Match.ledger_entry_id == l_id,
                        Match.status.in_([MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED]),
                    )
                ).all()
            )
            assert len(active_matches) == 1
            db_b1 = check_db.scalar(select(BankLine).where(BankLine.id == b1_id))
            db_b2 = check_db.scalar(select(BankLine).where(BankLine.id == b2_id))
            db_l = check_db.scalar(select(LedgerEntry).where(LedgerEntry.id == l_id))
            assert db_b1 is not None and db_b2 is not None and db_l is not None
            assert db_l.is_reconciled is True
            statuses = {db_b1.reconciliation_status, db_b2.reconciliation_status}
            assert statuses == {BankLineStatus.CONFIRMED, BankLineStatus.UNMATCHED}
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, [ws_id], [user_id])


@pytest.mark.skipif(not _has_postgres_env(), reason=_PG_SKIP_REASON)
def test_concurrency_c_execute_ai_run_vs_confirm_match_postgresql() -> None:
    """Scenario C: Concurrent execute_ai_reconciliation_run vs confirm_match never overwrites CONFIRMED."""
    from fastapi import HTTPException
    from sqlalchemy import select

    from app.models.reconciliation import (
        BankLine,
        BankLineStatus,
        ImportStatus,
        LedgerEntry,
        Match,
        MatchStage,
        MatchStatus,
        ReconciliationRun,
    )
    from app.services.ai_reconciliation_service import execute_ai_reconciliation_run
    from app.services.reconciliation_service import confirm_match

    class _SlowAllowlistStub:
        model_name = "gemini-4-hydrogen"

        def __init__(self, delay_s: float = 0.08) -> None:
            self.delay_s = delay_s

        def generate_disambiguation_json(self, request_payload: dict[str, Any]) -> str:
            time.sleep(self.delay_s)
            bank_id = request_payload["bank_transaction"]["bank_line_id"]
            cand_id = request_payload["candidates"][0]["ledger_entry_id"]
            return json.dumps(
                {
                    "bank_line_id": bank_id,
                    "selected_candidate_id": cand_id,
                    "confidence_score": 94,
                    "explanation": "Concurrent test AI match.",
                    "supporting_evidence": ["Exact amount/direction"],
                    "uncertainty_flags": [],
                    "model_identifier": self.model_name,
                }
            )

    SessionLocal = _require_pg_session_factory()
    ws_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    try:
        with SessionLocal() as db:
            ws, user = _seed_workspace_and_user(db)
            b_stmt, l_stmt = _seed_statements(db, ws.id, user.id)
            bank = _make_bank_line(
                db,
                ws.id,
                b_stmt.id,
                tag="C1",
                desc="SQ *BLUE BOTTLE SFO",
                status_val=BankLineStatus.NEEDS_REVIEW,
            )
            ledger = _make_ledger_entry(
                db, ws.id, l_stmt.id, tag="C1", counterparty="Blue Bottle Coffee"
            )
            match = Match(
                workspace_id=ws.id,
                bank_line_id=bank.id,
                ledger_entry_id=ledger.id,
                match_stage=MatchStage.STAGE_3_FUZZY,
                status=MatchStatus.NEEDS_REVIEW,
                confidence_score=Decimal("88.00"),
                evidence={"stage": "stage_3_fuzzy"},
            )
            run = ReconciliationRun(
                workspace_id=ws.id,
                triggered_by=user.id,
                status=ImportStatus.COMPLETED,
            )
            db.add_all([match, run])
            db.commit()
            ws_id, user_id, run_id, match_id, bank_id, ledger_id = (
                ws.id,
                user.id,
                run.id,
                match.id,
                bank.id,
                ledger.id,
            )

        barrier = threading.Barrier(2)

        def _run_stage4() -> str:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s)
                barrier.wait(timeout=5)
                r = execute_ai_reconciliation_run(s, run_id, gemini_client=_SlowAllowlistStub())
                return f"ai:{r.status.value}"

        def _run_confirm() -> str:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s)
                barrier.wait(timeout=5)
                try:
                    m = confirm_match(
                        s,
                        workspace_id=ws_id,
                        user_id=user_id,
                        match_id=match_id,
                        reason="Human confirmation during Stage 4 run",
                    )
                    return f"confirm:{m.status.value}"
                except HTTPException as exc:
                    return f"http:{exc.status_code}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_ai = pool.submit(_run_stage4)
            f_c = pool.submit(_run_confirm)
            res_ai = f_ai.result(timeout=15)
            res_c = f_c.result(timeout=15)

        assert res_ai == "ai:completed"
        assert res_c in ("confirm:confirmed", "http:409")

        with SessionLocal() as check_db:
            m_row = check_db.scalar(select(Match).where(Match.id == match_id))
            b_row = check_db.scalar(select(BankLine).where(BankLine.id == bank_id))
            l_row = check_db.scalar(select(LedgerEntry).where(LedgerEntry.id == ledger_id))
            assert m_row is not None and b_row is not None and l_row is not None
            if res_c == "confirm:confirmed":
                assert m_row.status == MatchStatus.CONFIRMED
                assert b_row.reconciliation_status == BankLineStatus.CONFIRMED
                assert l_row.is_reconciled is True
            else:
                assert m_row.status == MatchStatus.AI_SUGGESTED
                assert b_row.reconciliation_status == BankLineStatus.AI_SUGGESTED
                assert l_row.is_reconciled is False
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, [ws_id], [user_id])


@pytest.mark.skipif(not _has_postgres_env(), reason=_PG_SKIP_REASON)
def test_concurrency_d_repeated_and_concurrent_runs_idempotency_postgresql() -> None:
    """Scenario D: Concurrent run creation (same/distinct keys) & concurrent execute_reconciliation_run."""
    from fastapi import HTTPException
    from sqlalchemy import select

    from app.models.reconciliation import ImportStatus, Match, ReconciliationRun, Workspace
    from app.services.reconciliation_service import (
        create_pending_reconciliation_run,
        execute_reconciliation_run,
    )

    SessionLocal = _require_pg_session_factory()
    ws_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    try:
        with SessionLocal() as db:
            ws, user = _seed_workspace_and_user(db)
            b_stmt, l_stmt = _seed_statements(db, ws.id, user.id)
            _make_bank_line(db, ws.id, b_stmt.id, tag="D1", desc="BLUE BOTTLE COFFEE")
            _make_ledger_entry(db, ws.id, l_stmt.id, tag="D1", counterparty="Blue Bottle Coffee")
            db.commit()
            ws_id, user_id = ws.id, user.id

        # 1. Same idempotency_key raced concurrently -> returns same run_id, exactly 1 created_new=True
        b1 = threading.Barrier(2)

        def _create_with_key(key: str | None) -> tuple[str, str, bool]:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s)
                ws_obj = s.scalar(select(Workspace).where(Workspace.id == ws_id))
                assert ws_obj is not None
                b1.wait(timeout=5)
                try:
                    run, created_new = create_pending_reconciliation_run(
                        s, workspace=ws_obj, user_id=user_id, idempotency_key=key
                    )
                    return ("ok", str(run.id), created_new)
                except HTTPException as exc:
                    return (f"http:{exc.status_code}", "", False)

        with ThreadPoolExecutor(max_workers=2) as pool:
            r1 = pool.submit(_create_with_key, "same-key-d")
            r2 = pool.submit(_create_with_key, "same-key-d")
            out1, out2 = r1.result(timeout=15), r2.result(timeout=15)

        assert out1[0] == "ok" and out2[0] == "ok"
        assert out1[1] == out2[1]
        assert sorted([out1[2], out2[2]]) == [False, True]
        pending_run_id = uuid.UUID(out1[1])

        # 2. Attempt to create a second run with a DIFFERENT key while PENDING run exists -> 409 Conflict
        with SessionLocal() as s:
            ws_obj = s.scalar(select(Workspace).where(Workspace.id == ws_id))
            assert ws_obj is not None
            with pytest.raises(HTTPException) as exc_info:
                create_pending_reconciliation_run(
                    s, workspace=ws_obj, user_id=user_id, idempotency_key="different-key-while-active"
                )
            assert exc_info.value.status_code == 409

        # 3. Race two execute_reconciliation_run calls on the same pending_run_id -> zero duplicate matches
        b2 = threading.Barrier(2)

        def _exec_run() -> str:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s)
                b2.wait(timeout=5)
                r = execute_reconciliation_run(s, pending_run_id)
                return f"{r.status.value}:{r.total_processed}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            e1 = pool.submit(_exec_run)
            e2 = pool.submit(_exec_run)
            eo1, eo2 = e1.result(timeout=15), e2.result(timeout=15)

        assert eo1 == "completed:1" and eo2 == "completed:1"

        with SessionLocal() as check_db:
            matches = list(check_db.scalars(select(Match).where(Match.workspace_id == ws_id)).all())
            assert len(matches) == 1
            runs = list(
                check_db.scalars(
                    select(ReconciliationRun).where(ReconciliationRun.workspace_id == ws_id)
                ).all()
            )
            assert len(runs) == 1 and runs[0].status == ImportStatus.COMPLETED
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, [ws_id], [user_id])


@pytest.mark.skipif(not _has_postgres_env(), reason=_PG_SKIP_REASON)
def test_concurrency_e_reverse_uuid_lock_ordering_no_deadlocks_postgresql() -> None:
    """Scenario E: Opposite-UUID lock contenders never deadlock under BankLine ASC -> LedgerEntry ASC -> Match ASC."""
    from fastapi import HTTPException
    from sqlalchemy import select

    from app.models.reconciliation import BankLineStatus, Match, MatchStage, MatchStatus
    from app.services.reconciliation_service import confirm_match, create_manual_match

    SessionLocal = _require_pg_session_factory()
    # Explicitly deterministic low/high bank UUIDs in reverse match order
    bank_low_id = uuid.UUID("00000001-0000-4000-8000-000000000001")
    bank_high_id = uuid.UUID("ffffffff-0000-4000-8000-ffffffffffff")
    ws_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    try:
        with SessionLocal() as db:
            ws, user = _seed_workspace_and_user(db)
            b_stmt, l_stmt = _seed_statements(db, ws.id, user.id)
            b_low = _make_bank_line(
                db, ws.id, b_stmt.id, tag="E-LOW", bank_id=bank_low_id, status_val=BankLineStatus.NEEDS_REVIEW
            )
            b_high = _make_bank_line(
                db, ws.id, b_stmt.id, tag="E-HIGH", bank_id=bank_high_id, status_val=BankLineStatus.NEEDS_REVIEW
            )
            shared_ledger = _make_ledger_entry(db, ws.id, l_stmt.id, tag="E-LED")
            m_high = Match(
                workspace_id=ws.id,
                bank_line_id=b_high.id,
                ledger_entry_id=shared_ledger.id,
                match_stage=MatchStage.STAGE_2_AMOUNT_DATE,
                status=MatchStatus.NEEDS_REVIEW,
                confidence_score=Decimal("84.00"),
                evidence={"stage": "stage_2_amount_date"},
            )
            m_low = Match(
                workspace_id=ws.id,
                bank_line_id=b_low.id,
                ledger_entry_id=shared_ledger.id,
                match_stage=MatchStage.STAGE_2_AMOUNT_DATE,
                status=MatchStatus.NEEDS_REVIEW,
                confidence_score=Decimal("84.00"),
                evidence={"stage": "stage_2_amount_date"},
            )
            db.add_all([m_high, m_low])
            db.commit()
            ws_id, user_id, m_high_id, ledger_id = ws.id, user.id, m_high.id, shared_ledger.id

        barrier = threading.Barrier(2)

        def _confirm_high_first() -> str:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s, timeout_ms=5000)
                barrier.wait(timeout=5)
                try:
                    m = confirm_match(s, workspace_id=ws_id, user_id=user_id, match_id=m_high_id)
                    return f"ok:{m.id}"
                except HTTPException as exc:
                    return f"http:{exc.status_code}"

        def _manual_low_first() -> str:
            with SessionLocal() as s:
                _configure_bounded_pg_session(s, timeout_ms=5000)
                barrier.wait(timeout=5)
                try:
                    m = create_manual_match(
                        s,
                        workspace_id=ws_id,
                        user_id=user_id,
                        bank_line_id=bank_low_id,
                        ledger_entry_id=ledger_id,
                        reason="Reverse UUID lock ordering check",
                    )
                    return f"ok:{m.id}"
                except HTTPException as exc:
                    return f"http:{exc.status_code}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_confirm_high_first)
            f2 = pool.submit(_manual_low_first)
            o1, o2 = f1.result(timeout=15), f2.result(timeout=15)

        assert sorted([1 if o1.startswith("ok:") else 0, 1 if o2.startswith("ok:") else 0]) == [0, 1]
        assert any(x == "http:409" for x in (o1, o2))

        with SessionLocal() as check_db:
            confirmed = list(
                check_db.scalars(
                    select(Match).where(
                        Match.workspace_id == ws_id, Match.status == MatchStatus.CONFIRMED
                    )
                ).all()
            )
            assert len(confirmed) == 1
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, [ws_id], [user_id])


@pytest.mark.skipif(not _has_celery_redis_env(), reason=_CELERY_SKIP_REASON)
def test_celery_redis_worker_locks_redelivery_retries_and_idempotent_ai_logs() -> None:
    """Celery/Redis reliability: distributed run lock, duplicate delivery skip, transient retry & idempotency."""
    from celery.exceptions import Retry
    from sqlalchemy import select

    from app.models.reconciliation import (
        AISuggestionLog,
        AISuggestionStatus,
        BankLineStatus,
        ImportStatus,
        Match,
        MatchStage,
        MatchStatus,
        ReconciliationRun,
    )
    from app.services.ai_reconciliation_service import execute_ai_reconciliation_run
    from app.services.gemini_client import GeminiTimeoutError
    from app.workers.tasks import _redis_run_lock, run_reconciliation_task

    run_key = f"test-lock-{uuid.uuid4()}"
    with _redis_run_lock(run_key, lock_prefix="reconcileiq:testlock", timeout_seconds=30) as acquired_1:
        assert acquired_1 is True
        with _redis_run_lock(run_key, lock_prefix="reconcileiq:testlock", timeout_seconds=30) as acquired_2:
            assert acquired_2 is False
    with _redis_run_lock(run_key, lock_prefix="reconcileiq:testlock", timeout_seconds=30) as reacquired:
        assert reacquired is True

    SessionLocal = _require_pg_session_factory()
    ws_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    try:
        with SessionLocal() as db:
            ws, user = _seed_workspace_and_user(db)
            b_stmt, l_stmt = _seed_statements(db, ws.id, user.id)
            bank = _make_bank_line(
                db, ws.id, b_stmt.id, tag="W1", desc="SQ *BLUE BOTTLE SFO", status_val=BankLineStatus.UNMATCHED
            )
            ledger = _make_ledger_entry(
                db, ws.id, l_stmt.id, tag="W1", counterparty="Blue Bottle Coffee"
            )
            run = ReconciliationRun(
                workspace_id=ws.id,
                triggered_by=user.id,
                status=ImportStatus.PENDING,
            )
            db.add(run)
            db.commit()
            ws_id, user_id, run_id, bank_id, ledger_id = ws.id, user.id, run.id, bank.id, ledger.id

        # Duplicate delivery skip when Redis lock already held
        with _redis_run_lock(str(run_id), lock_prefix="reconcileiq:lock:run", timeout_seconds=30) as held:
            assert held is True
            dup_res = run_reconciliation_task.apply(args=[str(run_id)]).get(timeout=10)
            assert dup_res["status"] == "duplicate_delivery_skipped"

        # Real deterministic task run & redelivery idempotency
        res1 = run_reconciliation_task.apply(args=[str(run_id)]).get(timeout=10)
        assert res1["status"] == "completed"
        res2 = run_reconciliation_task.apply(args=[str(run_id)]).get(timeout=10)
        assert res2["status"] == "completed"

        # Transient Gemini timeout preserves deterministic records & allows safe retry
        class _FlakyThenSuccessClient:
            model_name = "gemini-4-hydrogen"

            def __init__(self) -> None:
                self.calls = 0

            def generate_disambiguation_json(self, payload: dict[str, Any]) -> str:
                self.calls += 1
                if self.calls == 1:
                    raise GeminiTimeoutError("TIMEOUT", "Simulated transient Gemini timeout.")
                return json.dumps(
                    {
                        "bank_line_id": payload["bank_transaction"]["bank_line_id"],
                        "selected_candidate_id": payload["candidates"][0]["ledger_entry_id"],
                        "confidence_score": 92,
                        "explanation": "Recovered on retry.",
                        "supporting_evidence": ["Amount and merchant match"],
                        "uncertainty_flags": [],
                        "model_identifier": self.model_name,
                    }
                )

        flaky = _FlakyThenSuccessClient()
        with SessionLocal() as db:
            with pytest.raises((GeminiTimeoutError, Retry)):
                execute_ai_reconciliation_run(db, run_id, gemini_client=flaky)
            # Retry succeeds and records idempotent AISuggestionLog
            run_after = execute_ai_reconciliation_run(db, run_id, gemini_client=flaky)
            assert run_after.status == ImportStatus.COMPLETED
            # Third delivery skips already COMPLETED log rows without invoking Gemini again
            calls_before = flaky.calls
            execute_ai_reconciliation_run(db, run_id, gemini_client=flaky)
            assert flaky.calls == calls_before

            logs = list(
                db.scalars(
                    select(AISuggestionLog).where(
                        AISuggestionLog.workspace_id == ws_id,
                        AISuggestionLog.run_id == run_id,
                        AISuggestionLog.bank_line_id == bank_id,
                    )
                ).all()
            )
            assert len(logs) == 1
            assert logs[0].status == AISuggestionStatus.COMPLETED
            assert logs[0].selected_candidate_id == ledger_id
            matches = list(
                db.scalars(
                    select(Match).where(Match.bank_line_id == bank_id)
                ).all()
            )
            assert len(matches) == 1
            assert matches[0].match_stage in (MatchStage.STAGE_4_AI, MatchStage.STAGE_3_FUZZY, MatchStage.STAGE_2_AMOUNT_DATE)
            assert matches[0].status != MatchStatus.CONFIRMED
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, [ws_id], [user_id])

