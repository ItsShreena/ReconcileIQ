"""Integration tests for Phase 4 Gemini AI-assisted reconciliation pipeline.

Requires an isolated PostgreSQL test database (`TEST_DATABASE_URL`, `ENVIRONMENT=integration-test`,
`JWT_SECRET_KEY`), Redis/Celery config, installed backend dependencies (`pip install -e .[dev]`),
and `alembic upgrade head` (including 20261125_0005) in a local VS Code / Docker environment.
"""
from __future__ import annotations

import json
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


class _StubGeminiClient:
    def __init__(self, handler) -> None:
        self.model_name = "gemini-4-hydrogen"
        self.calls = 0
        self._handler = handler

    def generate_disambiguation_json(self, request_payload: dict[str, object]) -> str:
        self.calls += 1
        return self._handler(request_payload, self.calls)


def test_phase4_ai_pipeline_advisory_only_idempotency_fallback_and_workspace_isolation() -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.main import app
    from app.models.reconciliation import (
        AISuggestionLog,
        AISuggestionStatus,
        BankLine,
        BankLineStatus,
        ImportStatus,
        LedgerEntry,
        Match,
        MatchStage,
        MatchStatus,
        Workspace,
    )
    from app.services.ai_reconciliation_service import execute_ai_reconciliation_run
    from app.services.gemini_client import GeminiUnavailableError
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
                "email": f"qa-phase4-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Phase 4 Reviewer",
                "password": "StrongPassword123!",
                "workspace_name": "Phase 4 Workspace",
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
            "TX-EXACT,2026-10-01,ACH AWS CLOUD,-420.00,Debit,INV-1001\n"
            "TX-AI,2026-10-12,SQ *BLUE BOTTLE SFO,-48.00,Debit,\n"
        ).encode("utf-8")
        ledger_csv = (
            "EntryID,InvoiceRef,Vendor,Date,Amount,Direction\n"
            "TX-EXACT,INV-1001,Amazon Web Services,2026-10-01,-420.00,Debit\n"
            "LED-AI,,Blue Bottle Coffee,2026-10-12,-48.00,Debit\n"
        ).encode("utf-8")

        assert (
            client.post(
                "/api/v1/imports",
                headers=headers,
                data={
                    "source_type": "bank_statement",
                    "column_mapping_json": '{"external_tx_id":"TxID","tx_date":"Date","description":"Description","amount":"Amount","direction":"Direction","reference_number":"Reference"}',
                },
                files={"file": ("bank_p4.csv", bank_csv, "text/csv")},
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
                files={"file": ("ledger_p4.csv", ledger_csv, "text/csv")},
            ).status_code
            == 201
        )

        with SessionLocal() as db:
            ws = db.scalar(select(Workspace).where(Workspace.id == ws_id))
            assert ws is not None
            run, _ = create_pending_reconciliation_run(
                db, workspace=ws, user_id=user_id, idempotency_key="p4-run-1"
            )
            completed = execute_reconciliation_run(db, run.id)
            assert completed.status == ImportStatus.COMPLETED
            assert completed.auto_matched_count == 1

            # 1. Missing-credential fallback preserves deterministic Stage 1 match cleanly
            def _missing_creds(_payload, _call):
                raise GeminiUnavailableError("MISSING_CREDENTIALS", "No GEMINI_API_KEY configured.")

            run_after_fail = execute_ai_reconciliation_run(
                db,
                completed.id,
                gemini_client=_StubGeminiClient(_missing_creds),
            )
            assert run_after_fail.status == ImportStatus.COMPLETED
            det_matches = db.scalars(
                select(Match).where(
                    Match.workspace_id == ws_id,
                    Match.status == MatchStatus.AUTO_MATCHED,
                )
            ).all()
            assert len(det_matches) == 1
            failed_logs = db.scalars(
                select(AISuggestionLog).where(AISuggestionLog.run_id == completed.id)
            ).all()
            assert any(log.status == AISuggestionStatus.FAILED for log in failed_logs)
            # 2. Successful mocked Gemini disambiguation produces AI_SUGGESTED (never CONFIRMED)
            def _valid_ai(payload, _call):
                bank_id = payload["bank_transaction"]["bank_line_id"]
                cand_id = payload["candidates"][0]["ledger_entry_id"]
                return json.dumps(
                    {
                        "bank_line_id": bank_id,
                        "selected_candidate_id": cand_id,
                        "confidence_score": 93,
                        "explanation": "Blue Bottle merchant description matches ledger vendor on same date.",
                        "supporting_evidence": ["Blue Bottle merchant name match", "Exact -48.00 debit"],
                        "uncertainty_flags": [],
                        "model_identifier": "gemini-4-hydrogen",
                    }
                )

            stub = _StubGeminiClient(_valid_ai)
            ai_run = execute_ai_reconciliation_run(db, completed.id, gemini_client=stub)
            assert ai_run.ai_invoked_count == 1

            ai_match = db.scalar(
                select(Match).where(
                    Match.workspace_id == ws_id,
                    Match.match_stage == MatchStage.STAGE_4_AI,
                )
            )
            assert ai_match is not None
            assert ai_match.status == MatchStatus.AI_SUGGESTED
            assert ai_match.status != MatchStatus.CONFIRMED

            ai_bank = db.scalar(select(BankLine).where(BankLine.id == ai_match.bank_line_id))
            assert ai_bank is not None
            assert ai_bank.reconciliation_status == BankLineStatus.AI_SUGGESTED

            ai_ledger = db.scalar(select(LedgerEntry).where(LedgerEntry.id == ai_match.ledger_entry_id))
            assert ai_ledger is not None
            assert ai_ledger.is_reconciled is False

            # 3. Re-running Stage 4 on the same run must be idempotent (0 extra Gemini calls)
            execute_ai_reconciliation_run(db, completed.id, gemini_client=stub)
            assert stub.calls == 1

        # 4. Human confirms the AI-suggested match via existing /confirm endpoint
        confirm_res = client.post(
            f"/api/v1/matches/{ai_match.id}/confirm",
            headers=headers,
            json={"reason": "Verified Blue Bottle receipt against AI suggestion."},
        )
        assert confirm_res.status_code == 200
        assert confirm_res.json()["status"] == "confirmed"

        # 5. AI suggestion logs readable in same workspace, forbidden (403) in another workspace
        logs_res = client.get(f"/api/v1/reconciliations/{completed.id}/ai-logs", headers=headers)
        assert logs_res.status_code == 200
        assert len(logs_res.json()) >= 1

        other_reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"qa-phase4-other-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Other Tenant",
                "password": "StrongPassword123!",
                "workspace_name": "Other Tenant Workspace",
            },
        )
        assert other_reg.status_code == 201
        other_auth = other_reg.json()
        ws_ids.append(uuid.UUID(other_auth["workspaces"][0]["workspace_id"]))
        user_ids.append(uuid.UUID(other_auth["user"]["id"]))
        forbidden = client.get(
            f"/api/v1/reconciliations/{completed.id}/ai-logs",
            headers={
                "Authorization": f"Bearer {other_auth['access_token']}",
                "X-Workspace-ID": str(ws_id),
            },
        )
        assert forbidden.status_code == 403
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)


def test_phase4_competing_bank_lines_same_ledger_downgrade_and_confirm_release() -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.main import app
    from app.models.reconciliation import (
        BankLine,
        BankLineStatus,
        LedgerEntry,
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
                "email": f"qa-p4-conflict-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Phase 4 Conflict Tester",
                "password": "StrongPassword123!",
                "workspace_name": "Phase 4 Conflict Workspace",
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
            "TxID,Date,Description,Amount,Direction\n"
            "TX-COMP-A,2026-10-12,SQ *BLUE BOTTLE COFFEE SFO A,-48.00,Debit\n"
            "TX-COMP-B,2026-10-12,SQ *BLUE BOTTLE COFFEE SFO B,-48.00,Debit\n"
        ).encode("utf-8")
        ledger_csv = (
            "EntryID,Vendor,Date,Amount,Direction\n"
            "LED-SINGLE,Blue Bottle Coffee,2026-10-12,-48.00,Debit\n"
        ).encode("utf-8")

        # Note ledger CSV missing InvoiceRef column in header -> explicit 5-column mapping
        assert (
            client.post(
                "/api/v1/imports",
                headers=headers,
                data={
                    "source_type": "bank_statement",
                    "column_mapping_json": '{"external_tx_id":"TxID","tx_date":"Date","description":"Description","amount":"Amount","direction":"Direction"}',
                },
                files={"file": ("bank_conflict.csv", bank_csv, "text/csv")},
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
                files={"file": ("ledger_conflict.csv", ledger_csv, "text/csv")},
            ).status_code
            == 201
        )

        with SessionLocal() as db:
            ws = db.scalar(select(Workspace).where(Workspace.id == ws_id))
            assert ws is not None
            run, _ = create_pending_reconciliation_run(
                db, workspace=ws, user_id=user_id, idempotency_key="p4-conflict-run"
            )
            completed = execute_reconciliation_run(db, run.id)

            def _both_select_same_ledger(payload, _call):
                bank_id = payload["bank_transaction"]["bank_line_id"]
                cand_id = payload["candidates"][0]["ledger_entry_id"]
                return json.dumps(
                    {
                        "bank_line_id": bank_id,
                        "selected_candidate_id": cand_id,
                        "confidence_score": 95,
                        "explanation": "Matched Blue Bottle Coffee entry.",
                        "supporting_evidence": ["Amount -48.00 debit parity"],
                        "uncertainty_flags": [],
                        "model_identifier": "gemini-4-hydrogen",
                    }
                )

            stub = _StubGeminiClient(_both_select_same_ledger)
            execute_ai_reconciliation_run(db, completed.id, gemini_client=stub)
            assert stub.calls == 2

            matches = db.scalars(select(Match).where(Match.workspace_id == ws_id)).all()
            assert len(matches) == 2
            assert all(m.status == MatchStatus.NEEDS_REVIEW for m in matches)
            assert not any(m.status == MatchStatus.AI_SUGGESTED for m in matches)
            assert all(bool((m.evidence or {}).get("competing_ledger_conflict")) for m in matches)
            first_match_id = matches[0].id
            other_bank_id = matches[1].bank_line_id
            shared_ledger_id = matches[0].ledger_entry_id

            # Re-running Stage 4 stays idempotent
            execute_ai_reconciliation_run(db, completed.id, gemini_client=stub)
            assert stub.calls == 2

        # Human confirms one competing proposal -> ledger reconciles and the competing bank line resets to unmatched
        confirm_res = client.post(
            f"/api/v1/matches/{first_match_id}/confirm",
            headers=headers,
            json={"reason": "Selected the true bank line for the shared ledger entry."},
        )
        assert confirm_res.status_code == 200
        assert confirm_res.json()["status"] == "confirmed"

        with SessionLocal() as db:
            released_bank = db.scalar(select(BankLine).where(BankLine.id == other_bank_id))
            assert released_bank is not None
            assert released_bank.reconciliation_status == BankLineStatus.UNMATCHED
            settled_ledger = db.scalar(select(LedgerEntry).where(LedgerEntry.id == shared_ledger_id))
            assert settled_ledger is not None
            assert settled_ledger.is_reconciled is True
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)

