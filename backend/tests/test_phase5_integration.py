"""Phase 5A backend API & integration tests for CORS middleware, ledger filtering, and manual reason validation.

Requires FastAPI/SQLAlchemy/Pydantic (`pip install -e .[dev]`) and an isolated PostgreSQL test
database (`TEST_DATABASE_URL`, `ENVIRONMENT=integration-test`, `JWT_SECRET_KEY`) for full
DB-backed endpoint and migration tests.
"""
from __future__ import annotations

import importlib.util
import os
import uuid

import pytest

from tests._db_guard import (
    DESTRUCTIVE_MIGRATION_SKIP_REASON,
    PG_INTEGRATION_SKIP_REASON,
    can_run_destructive_migration_tests,
    can_run_pg_integration_tests,
    cleanup_test_workspaces_and_users,
    require_destructive_migration_db,
    require_isolated_test_session_factory,
)


def _has_fastapi() -> bool:
    return (
        importlib.util.find_spec("fastapi") is not None
        and importlib.util.find_spec("pydantic_settings") is not None
    )


@pytest.mark.skipif(
    not _has_fastapi(),
    reason="FastAPI and pydantic-settings are required for CORS middleware & schema validation tests.",
)
def test_cors_middleware_uses_env_cors_origins_and_blocks_disallowed(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from app.core.config import get_settings
    from app.main import create_app

    monkeypatch.setenv("CORS_ORIGINS", "http://127.0.0.1:3000,https://review.reconcileiq.local/")
    get_settings.cache_clear()
    try:
        app = create_app()
        client = TestClient(app)

        allowed = client.options(
            "/api/v1/health",
            headers={
                "Origin": "https://review.reconcileiq.local",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Authorization,X-Workspace-ID,Idempotency-Key",
            },
        )
        assert allowed.status_code == 200
        assert allowed.headers.get("access-control-allow-origin") == "https://review.reconcileiq.local"

        disallowed = client.options(
            "/api/v1/health",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert "access-control-allow-origin" not in disallowed.headers
    finally:
        get_settings.cache_clear()


@pytest.mark.skipif(
    not _has_fastapi(),
    reason="FastAPI/Pydantic are required for ManualMatchRequest validation test.",
)
def test_manual_match_request_rejects_whitespace_only_reason() -> None:
    from pydantic import ValidationError

    from app.schemas.reconciliation import ManualMatchRequest

    with pytest.raises(ValidationError):
        ManualMatchRequest(
            bank_line_id=uuid.uuid4(),
            ledger_entry_id=uuid.uuid4(),
            reason="   ",
        )

    valid = ManualMatchRequest(
        bank_line_id=uuid.uuid4(),
        ledger_entry_id=uuid.uuid4(),
        reason="  Verified bank wire against ledger invoice  ",
    )
    assert valid.reason == "Verified bank wire against ledger invoice"


@pytest.mark.skipif(
    not can_run_pg_integration_tests(require_jwt=True, require_fastapi=True),
    reason=PG_INTEGRATION_SKIP_REASON,
)
def test_ledger_is_reconciled_filter_and_workspace_isolation() -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.main import app
    from app.models.reconciliation import LedgerEntry

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"qa-p5a-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Phase 5A Tester",
                "password": "StrongPassword123!",
                "workspace_name": "Phase 5A Workspace",
            },
        )
        assert reg.status_code == 201
        auth = reg.json()
        ws_id = auth["workspaces"][0]["workspace_id"]
        ws_ids.append(uuid.UUID(ws_id))
        user_ids.append(uuid.UUID(auth["user"]["id"]))
        headers = {
            "Authorization": f"Bearer {auth['access_token']}",
            "X-Workspace-ID": ws_id,
        }

        ledger_csv = (
            "EntryID,Vendor,Date,Amount,Direction\n"
            "LED-OPEN-1,Open Vendor,2026-10-10,-100.00,Debit\n"
            "LED-REC-1,Reconciled Vendor,2026-10-11,-200.00,Debit\n"
        ).encode("utf-8")

        imp = client.post(
            "/api/v1/imports",
            headers=headers,
            data={
                "source_type": "ledger",
                "column_mapping_json": '{"entry_identifier":"EntryID","counterparty_name":"Vendor","tx_date":"Date","amount":"Amount","direction":"Direction"}',
            },
            files={"file": ("ledger_p5a.csv", ledger_csv, "text/csv")},
        )
        assert imp.status_code == 201

        with SessionLocal() as db:
            reconciled_row = db.scalar(
                select(LedgerEntry).where(
                    LedgerEntry.workspace_id == uuid.UUID(ws_id),
                    LedgerEntry.entry_identifier == "LED-REC-1",
                )
            )
            assert reconciled_row is not None
            reconciled_row.is_reconciled = True
            db.commit()

        all_res = client.get("/api/v1/ledger", headers=headers)
        assert all_res.status_code == 200
        assert len(all_res.json()) == 2

        open_res = client.get("/api/v1/ledger?is_reconciled=false", headers=headers)
        assert open_res.status_code == 200
        assert [row["entry_identifier"] for row in open_res.json()] == ["LED-OPEN-1"]

        rec_res = client.get("/api/v1/ledger?is_reconciled=true", headers=headers)
        assert rec_res.status_code == 200
        assert [row["entry_identifier"] for row in rec_res.json()] == ["LED-REC-1"]
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)


@pytest.mark.skipif(
    not can_run_pg_integration_tests(require_jwt=True, require_fastapi=True),
    reason=PG_INTEGRATION_SKIP_REASON,
)
def test_workspace_decision_reason_policy_settings_audit_enforcement_and_rbac() -> None:
    import hashlib
    from datetime import date
    from decimal import Decimal

    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.main import app
    from app.models.reconciliation import (
        AuditEvent,
        BankLine,
        BankLineStatus,
        ImportSourceType,
        ImportStatus,
        LedgerEntry,
        Match,
        MatchStage,
        MatchStatus,
        Statement,
        TransactionDirection,
        Workspace,
        WorkspaceMembership,
        WorkspaceRole,
    )

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        # 1. Default value on newly registered workspace
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"qa-p5a-policy-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Policy Owner",
                "password": "StrongPassword123!",
                "workspace_name": "Policy Workspace",
            },
        )
        assert reg.status_code == 201
        auth = reg.json()
        ws_id = auth["workspaces"][0]["workspace_id"]
        user_id = auth["user"]["id"]
        ws_ids.append(uuid.UUID(ws_id))
        user_ids.append(uuid.UUID(user_id))
        headers = {
            "Authorization": f"Bearer {auth['access_token']}",
            "X-Workspace-ID": ws_id,
        }

        settings_res = client.get("/api/v1/settings", headers=headers)
        assert settings_res.status_code == 200
        initial_settings = settings_res.json()
        assert initial_settings["require_2fa_for_confirm"] is True

        # Seed bank lines, ledger entries, and AI vs deterministic matches directly in PostgreSQL
        with SessionLocal() as db:
            ws = db.scalar(select(Workspace).where(Workspace.id == uuid.UUID(ws_id)))
            assert ws is not None
            assert ws.require_2fa_for_confirm is True

            bank_stmt = Statement(
                workspace_id=ws.id,
                uploaded_by=uuid.UUID(user_id),
                source_type=ImportSourceType.BANK_STATEMENT,
                filename="policy_bank.csv",
                file_sha256=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
                file_size_bytes=120,
                column_mapping={"tx_date": "Date", "description": "Description", "amount": "Amount"},
                row_count=5,
                status=ImportStatus.COMPLETED,
            )
            ledger_stmt = Statement(
                workspace_id=ws.id,
                uploaded_by=uuid.UUID(user_id),
                source_type=ImportSourceType.LEDGER,
                filename="policy_ledger.csv",
                file_sha256=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
                file_size_bytes=120,
                column_mapping={"entry_identifier": "ID", "counterparty_name": "Vendor", "tx_date": "Date", "amount": "Amount"},
                row_count=5,
                status=ImportStatus.COMPLETED,
            )
            db.add_all([bank_stmt, ledger_stmt])
            db.flush()

            def _make_pair(tag: str, stage: MatchStage, status_val: MatchStatus, bank_status: BankLineStatus) -> Match:
                b = BankLine(
                    workspace_id=ws.id,
                    statement_id=bank_stmt.id,
                    tx_date=date(2026, 10, 12),
                    description_raw=f"MERCHANT {tag}",
                    description_normalized=f"merchant {tag}",
                    amount=Decimal("-50.00"),
                    raw_amount_str="-50.00",
                    direction=TransactionDirection.DEBIT,
                    source_row_number=1,
                    occurrence_index=1,
                    content_hash=hashlib.sha256(f"b-{tag}-{uuid.uuid4()}".encode()).hexdigest(),
                    row_hash=hashlib.sha256(f"br-{tag}-{uuid.uuid4()}".encode()).hexdigest(),
                    reconciliation_status=bank_status,
                )
                ledger = LedgerEntry(
                    workspace_id=ws.id,
                    statement_id=ledger_stmt.id,
                    entry_identifier=f"LED-{tag}",
                    counterparty_name=f"Vendor {tag}",
                    counterparty_normalized=f"vendor {tag}",
                    tx_date=date(2026, 10, 12),
                    amount=Decimal("-50.00"),
                    raw_amount_str="-50.00",
                    direction=TransactionDirection.DEBIT,
                    source_row_number=1,
                    occurrence_index=1,
                    content_hash=hashlib.sha256(f"l-{tag}-{uuid.uuid4()}".encode()).hexdigest(),
                    row_hash=hashlib.sha256(f"lr-{tag}-{uuid.uuid4()}".encode()).hexdigest(),
                )
                db.add_all([b, ledger])
                db.flush()
                m = Match(
                    workspace_id=ws.id,
                    bank_line_id=b.id,
                    ledger_entry_id=ledger.id,
                    match_stage=stage,
                    status=status_val,
                    confidence_score=Decimal("88.00"),
                    evidence={"stage": stage.value},
                )
                db.add(m)
                db.flush()
                return m

            ai_confirm_match = _make_pair("AI-C", MatchStage.STAGE_4_AI, MatchStatus.AI_SUGGESTED, BankLineStatus.AI_SUGGESTED)
            ai_reject_match = _make_pair("AI-R", MatchStage.STAGE_4_AI, MatchStatus.AI_SUGGESTED, BankLineStatus.AI_SUGGESTED)
            ai_stage4_review_match = _make_pair("AI-REV", MatchStage.STAGE_4_AI, MatchStatus.NEEDS_REVIEW, BankLineStatus.NEEDS_REVIEW)
            det_confirm_match = _make_pair("DET-C", MatchStage.STAGE_3_FUZZY, MatchStatus.NEEDS_REVIEW, BankLineStatus.NEEDS_REVIEW)
            det_reject_match = _make_pair("DET-R", MatchStage.STAGE_2_AMOUNT_DATE, MatchStatus.NEEDS_REVIEW, BankLineStatus.NEEDS_REVIEW)
            ai_disabled_confirm_match = _make_pair("AI-OFF-C", MatchStage.STAGE_4_AI, MatchStatus.AI_SUGGESTED, BankLineStatus.AI_SUGGESTED)
            ai_disabled_reject_match = _make_pair("AI-OFF-R", MatchStage.STAGE_4_AI, MatchStatus.AI_SUGGESTED, BankLineStatus.AI_SUGGESTED)

            ai_confirm_id = str(ai_confirm_match.id)
            ai_reject_id = str(ai_reject_match.id)
            ai_stage4_review_id = str(ai_stage4_review_match.id)
            det_confirm_id = str(det_confirm_match.id)
            det_reject_id = str(det_reject_match.id)
            ai_disabled_confirm_id = str(ai_disabled_confirm_match.id)
            ai_disabled_reject_id = str(ai_disabled_reject_match.id)
            db.commit()

        # 2. When enabled: AI_SUGGESTED & Stage 4 AI confirm/reject without >=3 char reason returns 422
        for target_id in (ai_confirm_id, ai_stage4_review_id):
            assert client.post(f"/api/v1/matches/{target_id}/confirm", headers=headers).status_code == 422
            assert client.post(f"/api/v1/matches/{target_id}/confirm", headers=headers, json={"reason": "  ab "}).status_code == 422

        assert client.post(f"/api/v1/matches/{ai_reject_id}/reject", headers=headers).status_code == 422
        assert client.post(f"/api/v1/matches/{ai_reject_id}/reject", headers=headers, json={"reason": "  "}).status_code == 422

        # 3. Valid >= 3 trimmed char reason succeeds when enabled
        ok_ai_confirm = client.post(
            f"/api/v1/matches/{ai_confirm_id}/confirm",
            headers=headers,
            json={"reason": "  Verified invoice match  "},
        )
        assert ok_ai_confirm.status_code == 200
        assert ok_ai_confirm.json()["status"] == "confirmed"
        assert ok_ai_confirm.json()["decision_reason"] == "Verified invoice match"

        ok_ai_reject = client.post(
            f"/api/v1/matches/{ai_reject_id}/reject",
            headers=headers,
            json={"reason": "Wrong vendor entity"},
        )
        assert ok_ai_reject.status_code == 200
        assert ok_ai_reject.json()["status"] == "rejected"

        # 4. Deterministic matches remain unchanged (missing reason allowed even when enabled)
        ok_det_confirm = client.post(f"/api/v1/matches/{det_confirm_id}/confirm", headers=headers)
        assert ok_det_confirm.status_code == 200
        assert ok_det_confirm.json()["status"] == "confirmed"

        ok_det_reject = client.post(f"/api/v1/matches/{det_reject_id}/reject", headers=headers)
        assert ok_det_reject.status_code == 200
        assert ok_det_reject.json()["status"] == "rejected"

        # 5. PUT /api/v1/settings persists require_2fa_for_confirm=False and logs AuditEvent
        put_disable = client.put(
            "/api/v1/settings",
            headers=headers,
            json={
                "name": initial_settings["name"],
                "business_name": initial_settings["business_name"],
                "base_currency": initial_settings["base_currency"],
                "date_format": initial_settings["date_format"],
                "date_window_days": initial_settings["date_window_days"],
                "fuzzy_threshold": str(initial_settings["fuzzy_threshold"]),
                "auto_match_threshold": str(initial_settings["auto_match_threshold"]),
                "ambiguity_gap_threshold": str(initial_settings["ambiguity_gap_threshold"]),
                "ai_suggested_threshold": str(initial_settings["ai_suggested_threshold"]),
                "ai_review_threshold": str(initial_settings["ai_review_threshold"]),
                "require_2fa_for_confirm": False,
            },
        )
        assert put_disable.status_code == 200
        assert put_disable.json()["require_2fa_for_confirm"] is False

        get_after_disable = client.get("/api/v1/settings", headers=headers)
        assert get_after_disable.status_code == 200
        assert get_after_disable.json()["require_2fa_for_confirm"] is False

        # Omitting require_2fa_for_confirm in legacy PUT preserves existing False
        put_omit = client.put(
            "/api/v1/settings",
            headers=headers,
            json={
                "name": initial_settings["name"],
                "business_name": initial_settings["business_name"],
                "base_currency": initial_settings["base_currency"],
                "date_format": initial_settings["date_format"],
                "date_window_days": initial_settings["date_window_days"],
                "fuzzy_threshold": str(initial_settings["fuzzy_threshold"]),
                "auto_match_threshold": str(initial_settings["auto_match_threshold"]),
            },
        )
        assert put_omit.status_code == 200
        assert put_omit.json()["require_2fa_for_confirm"] is False

        with SessionLocal() as db:
            events = db.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.workspace_id == uuid.UUID(ws_id),
                    AuditEvent.action == "workspace.settings_updated",
                )
                .order_by(AuditEvent.created_at.asc())
            ).all()
            assert len(events) >= 1
            toggle_event = events[0]
            assert str(toggle_event.actor_user_id) == user_id
            assert toggle_event.previous_value is not None
            assert toggle_event.updated_value is not None
            assert toggle_event.previous_value.get("require_2fa_for_confirm") is True
            assert toggle_event.updated_value.get("require_2fa_for_confirm") is False

        # 6. When disabled, missing reason is permitted on AI_SUGGESTED confirm and reject
        assert client.post(f"/api/v1/matches/{ai_disabled_confirm_id}/confirm", headers=headers).status_code == 200
        assert client.post(f"/api/v1/matches/{ai_disabled_reject_id}/reject", headers=headers).status_code == 200

        # 7. Workspace isolation & RBAC remain intact
        other_reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"qa-p5a-other-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Other User",
                "password": "StrongPassword123!",
                "workspace_name": "Other Workspace",
            },
        )
        assert other_reg.status_code == 201
        other_auth = other_reg.json()
        ws_ids.append(uuid.UUID(other_auth["workspaces"][0]["workspace_id"]))
        user_ids.append(uuid.UUID(other_auth["user"]["id"]))
        other_headers = {
            "Authorization": f"Bearer {other_auth['access_token']}",
            "X-Workspace-ID": ws_id,
        }
        assert client.get("/api/v1/settings", headers=other_headers).status_code == 403
        assert client.post(
            f"/api/v1/matches/{ai_stage4_review_id}/confirm",
            headers=other_headers,
            json={"reason": "Cross-tenant attempt"},
        ).status_code == 403

        with SessionLocal() as db:
            membership = db.scalar(
                select(WorkspaceMembership).where(
                    WorkspaceMembership.workspace_id == uuid.UUID(ws_id),
                    WorkspaceMembership.user_id == uuid.UUID(user_id),
                )
            )
            assert membership is not None
            membership.role = WorkspaceRole.VIEWER
            db.commit()

        assert client.put(
            "/api/v1/settings",
            headers=headers,
            json={
                "name": "Viewer Attempt",
                "business_name": "Viewer Attempt",
                "base_currency": "USD",
                "date_format": "YYYY-MM-DD",
                "date_window_days": 5,
                "fuzzy_threshold": "82.00",
                "auto_match_threshold": "92.00",
                "require_2fa_for_confirm": True,
            },
        ).status_code == 403
        assert client.post(
            f"/api/v1/matches/{ai_stage4_review_id}/confirm",
            headers=headers,
            json={"reason": "Viewer attempt"},
        ).status_code == 403
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)


@pytest.mark.skipif(
    not can_run_destructive_migration_tests(),
    reason=DESTRUCTIVE_MIGRATION_SKIP_REASON,
)
def test_alembic_0006_upgrade_downgrade_and_existing_workspace_default() -> None:
    from alembic.config import Config
    from sqlalchemy import inspect, text

    from alembic import command
    from app.db.base import get_engine

    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    alembic_cfg = Config(os.path.join(backend_dir, "alembic.ini"))
    alembic_cfg.set_main_option("script_location", os.path.join(backend_dir, "alembic"))

    require_destructive_migration_db(alembic_cfg=alembic_cfg)
    engine = get_engine()
    require_destructive_migration_db(alembic_cfg=alembic_cfg, engine=engine)

    pre_ws_id = uuid.uuid4()
    command.upgrade(alembic_cfg, "head")
    try:
        command.downgrade(alembic_cfg, "20261125_0005")
        cols_after_down = {c["name"] for c in inspect(engine).get_columns("workspaces")}
        assert "require_2fa_for_confirm" not in cols_after_down

        # Insert a pre-0006 workspace row while downgraded, then upgrade to 20261126_0006
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO workspaces (id, name, business_name) "
                    "VALUES (:id, :name, :biz)"
                ),
                {"id": pre_ws_id, "name": "Legacy Pre-0006", "biz": "Legacy Co"},
            )

        command.upgrade(alembic_cfg, "20261126_0006")
        cols_after_up = {c["name"] for c in inspect(engine).get_columns("workspaces")}
        assert "require_2fa_for_confirm" in cols_after_up

        with engine.begin() as conn:
            val = conn.execute(
                text("SELECT require_2fa_for_confirm FROM workspaces WHERE id = :id"),
                {"id": pre_ws_id},
            ).scalar_one()
            assert val is True
    finally:
        upgrade_err: Exception | None = None
        try:
            command.upgrade(alembic_cfg, "head")
        except Exception as exc:
            upgrade_err = exc
        try:
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM workspaces WHERE id = :id"), {"id": pre_ws_id})
        except Exception:
            if upgrade_err is not None:
                raise upgrade_err
            raise
        if upgrade_err is not None:
            raise upgrade_err

