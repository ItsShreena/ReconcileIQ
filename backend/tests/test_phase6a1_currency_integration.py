"""PostgreSQL + FastAPI integration tests for Phase 6A.1 deterministic & AI currency gates.

Requires an isolated PostgreSQL test database (`TEST_DATABASE_URL`, `ENVIRONMENT=integration-test`,
`JWT_SECRET_KEY`), installed backend dependencies (`pip install -e .[dev]`), and migrated schema.
Automatically skipped when `TEST_DATABASE_URL` or `JWT_SECRET_KEY` is absent (never falls back to `DATABASE_URL`).
"""
from __future__ import annotations

import uuid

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


class _SpyGeminiClient:
    def __init__(self) -> None:
        self.model_name = "gemini-4-hydrogen"
        self.calls = 0

    def generate_disambiguation_json(self, request_payload: dict[str, object]) -> str:
        self.calls += 1
        raise AssertionError("Gemini must never be invoked when all candidates fail currency gates.")


def test_deterministic_and_stage4_currency_gates_block_fx_mismatch_and_skip_gemini() -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.main import app
    from app.models.reconciliation import (
        AISuggestionLog,
        AISuggestionStatus,
        ImportStatus,
        Match,
        MatchStatus,
        Workspace,
    )
    from app.services.ai_reconciliation_service import execute_ai_reconciliation_run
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
                "email": f"qa-p6a1-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Currency Safety Auditor",
                "password": "StrongPassword123!",
                "workspace_name": "Currency Safety Workspace",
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

        # Row 1: INR vs INR exact ref -> auto_matched
        # Row 2: EUR vs USD with identical amount/date/ref -> unmatched & Gemini SKIPPED (0 calls)
        bank_csv = (
            "TxID,Date,Description,Amount,Direction,Reference,Currency\n"
            "TX-INR,2026-10-01,RAZORPAY PAYOUT,-500.00,Debit,INV-INR-1,inr\n"
            "TX-EUR,2026-10-02,EU CLOUD HOSTING,-250.00,Debit,INV-FX-1,EUR\n"
        ).encode("utf-8")
        ledger_csv = (
            "EntryID,InvoiceRef,Vendor,Date,Amount,Direction,Currency\n"
            "TX-INR,INV-INR-1,Razorpay Payout,2026-10-01,-500.00,Debit,INR\n"
            "TX-EUR,INV-FX-1,EU Cloud Hosting,2026-10-02,-250.00,Debit,USD\n"
        ).encode("utf-8")

        assert (
            client.post(
                "/api/v1/imports",
                headers=headers,
                data={
                    "source_type": "bank_statement",
                    "column_mapping_json": '{"external_tx_id":"TxID","tx_date":"Date","description":"Description","amount":"Amount","direction":"Direction","reference_number":"Reference"}',
                },
                files={"file": ("bank_curr.csv", bank_csv, "text/csv")},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/imports",
                headers=headers,
                data={
                    "source_type": "ledger",
                    "column_mapping_json": '{"entry_identifier":"EntryID","invoice_reference":"InvoiceRef","counterparty_name":"Vendor","tx_date":"Date","amount":"Amount","direction":"Direction"}',
                },
                files={"file": ("ledger_curr.csv", ledger_csv, "text/csv")},
            ).status_code
            == 201
        )

        with SessionLocal() as db:
            ws = db.scalar(select(Workspace).where(Workspace.id == ws_id))
            assert ws is not None
            run, _ = create_pending_reconciliation_run(
                db, workspace=ws, user_id=user_id, idempotency_key="p6a1-currency-run"
            )
            completed = execute_reconciliation_run(db, run.id)
            assert completed.status == ImportStatus.COMPLETED
            assert completed.auto_matched_count == 1
            assert completed.review_count == 0
            assert completed.unmatched_count == 1

            matches = db.scalars(select(Match).where(Match.workspace_id == ws_id)).all()
            by_status = {m.status: m for m in matches}
            assert MatchStatus.AUTO_MATCHED in by_status
            assert MatchStatus.UNMATCHED in by_status
            assert by_status[MatchStatus.AUTO_MATCHED].evidence.get("currency") == "INR"
            assert by_status[MatchStatus.UNMATCHED].evidence.get("currency_blocked") is True
            assert by_status[MatchStatus.UNMATCHED].evidence.get("currency_exclusion_reasons") == ["currency_mismatch"]

            spy_gemini = _SpyGeminiClient()
            execute_ai_reconciliation_run(db, completed.id, gemini_client=spy_gemini)
            assert spy_gemini.calls == 0

            logs = db.scalars(
                select(AISuggestionLog).where(AISuggestionLog.run_id == completed.id)
            ).all()
            assert len(logs) == 1
            assert logs[0].status == AISuggestionStatus.SKIPPED
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)
