"""Integration tests for Phase 3 reconciliation API, row-locking, concurrency, RBAC, and Celery.

Requires an isolated PostgreSQL test database (`TEST_DATABASE_URL`, `ENVIRONMENT=integration-test`,
`JWT_SECRET_KEY`), Redis/Celery, installed backend dependencies (`pip install -e .[dev]`),
and `alembic upgrade head` in a local VS Code / Docker environment.
"""
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests._db_guard import (
    PG_INTEGRATION_SKIP_REASON,
    can_run_pg_integration_tests,
    cleanup_test_workspaces_and_users,
    require_isolated_test_session_factory,
)

pytestmark = pytest.mark.skipif(
    not can_run_pg_integration_tests(require_jwt=True, require_fastapi=True),
    reason=PG_INTEGRATION_SKIP_REASON,
)


def test_reconciliation_run_idempotency_confirm_reject_manual_and_rbac() -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.main import app
    from app.models.reconciliation import (
        ImportStatus,
        Match,
        Workspace,
        WorkspaceMembership,
        WorkspaceRole,
    )
    from app.services.reconciliation_service import (
        create_pending_reconciliation_run,
        execute_reconciliation_run,
    )

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"qa-phase3-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Phase 3 Auditor",
                "password": "StrongPassword123!",
                "workspace_name": "Phase 3 Workspace",
            },
        )
        assert reg.status_code == 201
        auth = reg.json()
        ws_id = uuid.UUID(auth["workspaces"][0]["workspace_id"])
        user_id = uuid.UUID(auth["user"]["id"])
        ws_ids.append(ws_id)
        user_ids.append(user_id)
        headers = {
            "Authorization": f"Bearer {auth['access_token']}",
            "X-Workspace-ID": str(ws_id),
        }

        bank_csv = (
            "TxID,Date,Description,Amount,Direction,Reference\n"
            "TX-1,2026-10-01,ACH AWS CLOUD,-420.00,Debit,INV-1001\n"
            "TX-2,2026-10-05,WIRE ALPHA,-310.00,Debit,\n"
            "TX-3,2026-10-08,COFFEE SHOP,-12.50,Debit,\n"
        ).encode("utf-8")
        ledger_csv = (
            "EntryID,InvoiceRef,Vendor,Date,Amount,Direction\n"
            "TX-1,INV-1001,Amazon Web Services,2026-10-01,-420.00,Debit\n"
            "LED-2,,Vendor Alpha,2026-10-05,-310.00,Debit\n"
        ).encode("utf-8")

        b_imp = client.post(
            "/api/v1/imports",
            headers=headers,
            data={
                "source_type": "bank_statement",
                "column_mapping_json": '{"external_tx_id":"TxID","tx_date":"Date","description":"Description","amount":"Amount","direction":"Direction","reference_number":"Reference"}',
            },
            files={"file": ("bank.csv", bank_csv, "text/csv")},
        )
        assert b_imp.status_code == 201

        l_imp = client.post(
            "/api/v1/imports",
            headers=headers,
            data={
                "source_type": "ledger",
                "column_mapping_json": '{"entry_identifier":"EntryID","invoice_reference":"InvoiceRef","counterparty_name":"Vendor","tx_date":"Date","amount":"Amount","direction":"Direction"}',
            },
            files={"file": ("ledger.csv", ledger_csv, "text/csv")},
        )
        assert l_imp.status_code == 201

        with SessionLocal() as db:
            ws = db.scalar(select(Workspace).where(Workspace.id == ws_id))
            assert ws is not None
            run, created = create_pending_reconciliation_run(
                db,
                workspace=ws,
                user_id=user_id,
                idempotency_key="phase3-test-run-1",
            )
            assert created is True
            run_dup, created_dup = create_pending_reconciliation_run(
                db,
                workspace=ws,
                user_id=user_id,
                idempotency_key="phase3-test-run-1",
            )
            assert created_dup is False
            assert run_dup.id == run.id

            completed = execute_reconciliation_run(db, run.id)
            assert completed.status == ImportStatus.COMPLETED
            assert completed.auto_matched_count == 1
            assert completed.review_count == 1
            assert completed.unmatched_count == 1

            # Repeated execution of completed run (e.g. Celery redelivery) must remain idempotent.
            re_executed = execute_reconciliation_run(db, run.id)
            assert re_executed.status == ImportStatus.COMPLETED

            # Subsequent completed run on unchanged data must NOT create duplicate review/unmatched rows.
            run2, _ = create_pending_reconciliation_run(
                db,
                workspace=ws,
                user_id=user_id,
                idempotency_key="phase3-test-run-2",
            )
            completed2 = execute_reconciliation_run(db, run2.id)
            assert completed2.status == ImportStatus.COMPLETED
            all_matches = db.scalars(select(Match).where(Match.workspace_id == ws_id)).all()
            assert len(all_matches) == 3

        matches_res = client.get("/api/v1/matches", headers=headers)
        assert matches_res.status_code == 200
        matches = matches_res.json()
        assert len(matches) == 3

        review_match = next(m for m in matches if m["status"] == "needs_review")
        confirm_res = client.post(
            f"/api/v1/matches/{review_match['id']}/confirm",
            headers=headers,
            json={"reason": "Verified wire payment against vendor statement."},
        )
        assert confirm_res.status_code == 200
        assert confirm_res.json()["status"] == "confirmed"

        second_confirm = client.post(
            f"/api/v1/matches/{review_match['id']}/confirm",
            headers=headers,
            json={"reason": "Duplicate confirm"},
        )
        assert second_confirm.status_code == 409

        reject_res = client.post(
            f"/api/v1/matches/{review_match['id']}/reject",
            headers=headers,
            json={"reason": "Re-opening match"},
        )
        assert reject_res.status_code == 200
        assert reject_res.json()["status"] == "rejected"

        manual_res = client.post(
            "/api/v1/matches/manual",
            headers=headers,
            json={
                "bank_line_id": review_match["bank_line"]["id"],
                "ledger_entry_id": review_match["ledger_entry"]["id"],
                "reason": "Confirmed manually with controller.",
            },
        )
        assert manual_res.status_code == 201
        assert manual_res.json()["match_stage"] == "manual"
        assert manual_res.json()["status"] == "confirmed"

        # Cross-workspace isolation check
        other_reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"qa-phase3-other-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Other User",
                "password": "StrongPassword123!",
                "workspace_name": "Other Workspace",
            },
        )
        assert other_reg.status_code == 201
        other_auth = other_reg.json()
        ws_ids.append(uuid.UUID(other_auth["workspaces"][0]["workspace_id"]))
        user_ids.append(uuid.UUID(other_auth["user"]["id"]))
        other_res = client.get(
            "/api/v1/matches",
            headers={
                "Authorization": f"Bearer {other_auth['access_token']}",
                "X-Workspace-ID": headers["X-Workspace-ID"],
            },
        )
        assert other_res.status_code == 403

        # RBAC check
        with SessionLocal() as db:
            m = db.scalar(
                select(WorkspaceMembership).where(
                    WorkspaceMembership.workspace_id == ws_id,
                    WorkspaceMembership.user_id == user_id,
                )
            )
            assert m is not None
            m.role = WorkspaceRole.VIEWER
            db.commit()

        viewer_run = client.post("/api/v1/reconciliations/run", headers=headers)
        assert viewer_run.status_code in (403, 503)
        viewer_manual = client.post(
            "/api/v1/matches/manual",
            headers=headers,
            json={
                "bank_line_id": review_match["bank_line"]["id"],
                "ledger_entry_id": review_match["ledger_entry"]["id"],
                "reason": "Unauthorized attempt",
            },
        )
        assert viewer_manual.status_code == 403
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)


def test_postgresql_concurrency_row_locking_and_partial_unique_rollback() -> None:
    """Verify PostgreSQL concurrency safety:
    1. Concurrent competing confirmations on a shared LedgerEntry cannot violate 1-to-1 or deadlock.
    2. Concurrent reconciliation runs cannot both become active in the same workspace.
    3. Direct partial unique index violation triggers rollback cleanly.
    """
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from app.main import app
    from app.models.reconciliation import Match, MatchStage, MatchStatus, Workspace
    from app.services.reconciliation_service import (
        confirm_match,
        create_pending_reconciliation_run,
        execute_reconciliation_run,
    )

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"qa-conc-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Concurrency Tester",
                "password": "StrongPassword123!",
                "workspace_name": "Concurrency Workspace",
            },
        )
        assert reg.status_code == 201
        auth = reg.json()
        ws_id = uuid.UUID(auth["workspaces"][0]["workspace_id"])
        user_id = uuid.UUID(auth["user"]["id"])
        ws_ids.append(ws_id)
        user_ids.append(user_id)
        headers = {
            "Authorization": f"Bearer {auth['access_token']}",
            "X-Workspace-ID": str(ws_id),
        }

        # Upload 2 duplicate bank transactions competing for 1 ledger entry
        bank_csv = (
            "Date,Description,Amount,Direction\n"
            "2026-10-18,UBER TRIP,-22.50,Debit\n"
            "2026-10-18,UBER TRIP,-22.50,Debit\n"
        ).encode("utf-8")
        ledger_csv = (
            "EntryID,Vendor,Date,Amount,Direction\n"
            "LED-UBER,Uber,2026-10-18,-22.50,Debit\n"
        ).encode("utf-8")

        assert (
            client.post(
                "/api/v1/imports",
                headers=headers,
                data={
                    "source_type": "bank_statement",
                    "column_mapping_json": '{"tx_date":"Date","description":"Description","amount":"Amount","direction":"Direction"}',
                },
                files={"file": ("b.csv", bank_csv, "text/csv")},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/imports",
                headers=headers,
                data={
                    "source_type": "ledger",
                    "column_mapping_json": '{"entry_identifier":"EntryID","counterparty_name":"Vendor","tx_date":"Date","amount":"Amount","direction":"Direction"}',
                },
                files={"file": ("l.csv", ledger_csv, "text/csv")},
            ).status_code
            == 201
        )

        with SessionLocal() as db:
            ws = db.scalar(select(Workspace).where(Workspace.id == ws_id))
            assert ws is not None
            run, _ = create_pending_reconciliation_run(db, workspace=ws, user_id=user_id)
            execute_reconciliation_run(db, run.id)
            review_matches = db.scalars(
                select(Match).where(
                    Match.workspace_id == ws_id,
                    Match.status == MatchStatus.NEEDS_REVIEW,
                )
            ).all()
            assert len(review_matches) == 2
            m1_id, m2_id = review_matches[0].id, review_matches[1].id

        def _confirm_worker(target_match_id: uuid.UUID) -> str:
            with SessionLocal() as thread_db:
                try:
                    confirm_match(
                        thread_db,
                        workspace_id=ws_id,
                        user_id=user_id,
                        match_id=target_match_id,
                        reason="Concurrent confirmation race",
                    )
                    return "confirmed"
                except HTTPException as exc:
                    return f"http_{exc.status_code}"

        # Race two concurrent confirmations referencing the SAME ledger entry
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(_confirm_worker, [m1_id, m2_id]))

        assert sorted(outcomes) == ["confirmed", "http_409"]

        with SessionLocal() as db:
            active_matches = db.scalars(
                select(Match).where(
                    Match.workspace_id == ws_id,
                    Match.status.in_([MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED]),
                )
            ).all()
            assert len(active_matches) == 1
            winner = active_matches[0]

            # Direct partial unique index enforcement + clean rollback check
            duplicate_active = Match(
                workspace_id=ws_id,
                run_id=None,
                bank_line_id=winner.bank_line_id,
                ledger_entry_id=winner.ledger_entry_id,
                match_stage=MatchStage.MANUAL,
                status=MatchStatus.CONFIRMED,
                confidence_score=100,
                evidence={},
            )
            db.add(duplicate_active)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

            # Verify workspace remains clean with 1 confirmed match after rollback
            assert (
                len(
                    db.scalars(
                        select(Match).where(
                            Match.workspace_id == ws_id,
                            Match.status == MatchStatus.CONFIRMED,
                        )
                    ).all()
                )
                == 1
            )

        # Race two concurrent reconciliation-run creations without idempotency keys in the same workspace;
        # ix_reconciliation_runs_active_ws must allow exactly 1 active run and reject the other with 409.
        def _create_run_worker(_: int) -> str:
            with SessionLocal() as thread_db:
                ws = thread_db.scalar(select(Workspace).where(Workspace.id == ws_id))
                assert ws is not None
                try:
                    create_pending_reconciliation_run(thread_db, workspace=ws, user_id=user_id)
                    return "created"
                except HTTPException as exc:
                    return f"http_{exc.status_code}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            run_outcomes = list(pool.map(_create_run_worker, [1, 2]))

        assert sorted(run_outcomes) == ["created", "http_409"]
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)
