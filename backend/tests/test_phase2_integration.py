"""Integration test suite for Phase 2 FastAPI + PostgreSQL + Alembic.

Requires an isolated PostgreSQL test database (`TEST_DATABASE_URL` + `ENVIRONMENT=integration-test`
+ `JWT_SECRET_KEY`), installed backend dependencies (`pip install -e .[dev]`), and `alembic upgrade head`.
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


def test_register_upload_and_duplicate_sha256_rejection() -> None:
    from fastapi.testclient import TestClient
    from app.main import app

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"qa-phase2-{uuid.uuid4().hex[:8]}@example.com",
                "full_name": "QA Accountant",
                "password": "StrongPassword123!",
                "workspace_name": "QA Workspace",
            },
        )
        assert reg.status_code == 201
        auth_data = reg.json()

        token = auth_data["access_token"]
        workspace_id = auth_data["workspaces"][0]["workspace_id"]
        ws_ids.append(uuid.UUID(workspace_id))
        user_ids.append(uuid.UUID(auth_data["user"]["id"]))
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Workspace-ID": workspace_id,
        }

        csv_payload = (
            "Date,Description,Amount,Direction,Reference\n"
            "2026-10-10,ACH DEBIT CLOUD HOSTING,299.00,Debit,INV-9001\n"
        ).encode("utf-8")

        first = client.post(
            "/api/v1/imports",
            headers=headers,
            data={
                "source_type": "bank_statement",
                "column_mapping_json": '{"tx_date":"Date","description":"Description","amount":"Amount","direction":"Direction","reference_number":"Reference"}',
            },
            files={"file": ("october_bank.csv", csv_payload, "text/csv")},
        )
        assert first.status_code == 201
        assert first.json()["row_count"] == 1

        duplicate = client.post(
            "/api/v1/imports",
            headers=headers,
            data={
                "source_type": "bank_statement",
                "column_mapping_json": '{"tx_date":"Date","description":"Description","amount":"Amount","direction":"Direction","reference_number":"Reference"}',
            },
            files={"file": ("october_bank_copy.csv", csv_payload, "text/csv")},
        )
        assert duplicate.status_code == 409

        tx_list = client.get("/api/v1/transactions", headers=headers)
        assert tx_list.status_code == 200
        rows = tx_list.json()
        assert len(rows) == 1
        assert rows[0]["amount"] == "-299.00"
        assert rows[0]["raw_amount_str"] == "299.00"
        assert rows[0]["direction"] == "debit"
        assert rows[0]["occurrence_index"] == 1
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)
