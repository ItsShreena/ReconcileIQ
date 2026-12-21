"""Security, RBAC, workspace-isolation, and financial DB integrity tests for Phase 2.

Requires installed backend dependencies (`pip install -e .[dev]`), PyJWT + Passlib,
and an isolated PostgreSQL test database (`TEST_DATABASE_URL`, `ENVIRONMENT=integration-test`,
`JWT_SECRET_KEY`) in a local VS Code / Docker environment.
"""
from __future__ import annotations

import os
import uuid
from datetime import timedelta

import pytest

from tests._db_guard import (
    PG_INTEGRATION_SKIP_REASON,
    can_run_pg_integration_tests,
    cleanup_test_workspaces_and_users,
    require_isolated_test_session_factory,
)


def _has_crypto_and_jwt() -> bool:
    try:
        import jwt  # noqa: F401
        from passlib.context import CryptContext  # noqa: F401
        return bool(os.getenv("JWT_SECRET_KEY"))
    except ImportError:
        return False


@pytest.mark.skipif(
    not _has_crypto_and_jwt(),
    reason="PyJWT, passlib[bcrypt], and JWT_SECRET_KEY are required.",
)
def test_bcrypt_72_byte_guard_and_jwt_validation() -> None:
    import jwt

    from app.core.security import (
        create_access_token,
        create_refresh_token,
        create_token,
        decode_token,
        hash_password,
        verify_password,
    )

    hashed = hash_password("CorrectHorseBatteryStaple!")
    assert verify_password("CorrectHorseBatteryStaple!", hashed) is True
    assert verify_password("WrongPassword!", hashed) is False
    assert verify_password("a" * 80, hashed) is False

    with pytest.raises(ValueError):
        hash_password("a" * 73)

    user_id = uuid.uuid4()
    access = create_access_token(user_id)
    refresh = create_refresh_token(user_id)

    assert decode_token(access, expected_type="access")["sub"] == str(user_id)
    assert decode_token(refresh, expected_type="refresh")["sub"] == str(user_id)

    # Token-type confusion must fail
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(refresh, expected_type="access")
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(access, expected_type="refresh")

    # Expired token must fail
    expired = create_token(user_id, token_type="access", expires_delta=timedelta(seconds=-5))
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(expired, expected_type="access")

    # Token missing required 'exp' claim must fail
    from app.core.config import get_settings

    settings = get_settings()
    forged_no_exp = jwt.encode(
        {"sub": str(user_id), "type": "access"},
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )
    with pytest.raises(jwt.MissingRequiredClaimError):
        decode_token(forged_no_exp, expected_type="access")


@pytest.mark.skipif(
    not can_run_pg_integration_tests(require_jwt=True, require_fastapi=True),
    reason=PG_INTEGRATION_SKIP_REASON,
)
def test_cross_workspace_isolation_rbac_and_repeated_row_persistence() -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.main import app
    from app.models.reconciliation import WorkspaceMembership, WorkspaceRole

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    def _register_strict(email: str, ws_name: str) -> dict:
        res = client.post(
            "/api/v1/auth/register",
            json={
                "email": email,
                "full_name": "Audit Tester",
                "password": "StrongAuditPassword123!",
                "workspace_name": ws_name,
            },
        )

        assert res.status_code == 201
        payload = res.json()
        ws_ids.append(uuid.UUID(payload["workspaces"][0]["workspace_id"]))
        user_ids.append(uuid.UUID(payload["user"]["id"]))
        return payload

    try:
        user_a = _register_strict(f"audit-a-{uuid.uuid4().hex[:6]}@example.com", "Workspace A")
        user_b = _register_strict(f"audit-b-{uuid.uuid4().hex[:6]}@example.com", "Workspace B")

        ws_a_id = user_a["workspaces"][0]["workspace_id"]
        ws_b_id = user_b["workspaces"][0]["workspace_id"]
        headers_a = {"Authorization": f"Bearer {user_a['access_token']}", "X-Workspace-ID": ws_a_id}

        # 1. Cross-workspace access by user A against workspace B must be 403 Forbidden
        cross_res = client.get(
            "/api/v1/transactions",
            headers={"Authorization": f"Bearer {user_a['access_token']}", "X-Workspace-ID": ws_b_id},
        )
        assert cross_res.status_code == 403

        # 2. Repeated identical transactions in same CSV must both be persisted
        repeated_csv = (
            "Date,Description,Amount\n"
            "2026-10-15,COFFEE COUNTER,-4.75\n"
            "2026-10-15,COFFEE COUNTER,-4.75\n"
        ).encode("utf-8")
        imp_res = client.post(
            "/api/v1/imports",
            headers=headers_a,
            data={
                "source_type": "bank_statement",
                "column_mapping_json": '{"tx_date":"Date","description":"Description","amount":"Amount"}',
            },
            files={"file": ("repeated.csv", repeated_csv, "text/csv")},
        )

        assert imp_res.status_code == 201, f"First import returned {imp_res.status_code}: {imp_res.text}"
        assert imp_res.json()["row_count"] == 2
        assert imp_res.json()["duplicate_rows_skipped"] == 0

        # 3. Overlapping file with one new third occurrence preserves only the new occurrence
        overlap_csv = (
            "Date,Description,Amount\n"
            "2026-10-15,COFFEE COUNTER,-4.75\n"
            "2026-10-15,COFFEE COUNTER,-4.75\n"
            "2026-10-15,COFFEE COUNTER,-4.75\n"
        ).encode("utf-8")
        overlap_res = client.post(
            "/api/v1/imports",
            headers=headers_a,
            data={
                "source_type": "bank_statement",
                "column_mapping_json": '{"tx_date":"Date","description":"Description","amount":"Amount"}',
            },
            files={"file": ("overlap.csv", overlap_csv, "text/csv")},
        )
        assert overlap_res.status_code == 201
        assert overlap_res.json()["row_count"] == 1
        assert overlap_res.json()["duplicate_rows_skipped"] == 2

        # 3b. Reordered identical export does not insert duplicates
        reordered_csv = (
            "Date,Description,Amount\n"
            "2026-10-15,COFFEE COUNTER,-4.75\n"
            "2026-10-15,OTHER MERCHANT,-12.00\n"
            "2026-10-15,COFFEE COUNTER,-4.75\n"
            "2026-10-15,COFFEE COUNTER,-4.75\n"
        ).encode("utf-8")
        reordered_res = client.post(
            "/api/v1/imports",
            headers=headers_a,
            data={
                "source_type": "bank_statement",
                "column_mapping_json": '{"tx_date":"Date","description":"Description","amount":"Amount"}',
            },
            files={"file": ("reordered.csv", reordered_csv, "text/csv")},
        )
        assert reordered_res.status_code == 201
        assert reordered_res.json()["row_count"] == 1
        assert reordered_res.json()["duplicate_rows_skipped"] == 3

        # 3c. Separate source_stream preserves identical transactions from a second account
        stream_res = client.post(
            "/api/v1/imports",
            headers=headers_a,
            data={
                "source_type": "bank_statement",
                "source_stream": "Amex ****4002",
                "column_mapping_json": '{"tx_date":"Date","description":"Description","amount":"Amount"}',
            },
            files={"file": ("amex.csv", repeated_csv, "text/csv")},
        )

        assert stream_res.status_code == 201, f"Stream import returned {stream_res.status_code}: {stream_res.text}"
        assert stream_res.json()["row_count"] == 2
        assert stream_res.json()["duplicate_rows_skipped"] == 0

        # 4. RBAC check: demote user A to VIEWER and verify POST /imports & PUT /settings return 403
        with SessionLocal() as db:
            membership = db.scalar(
                select(WorkspaceMembership).where(
                    WorkspaceMembership.workspace_id == uuid.UUID(ws_a_id),
                    WorkspaceMembership.user_id == uuid.UUID(user_a["user"]["id"]),
                )
            )
            assert membership is not None
            membership.role = WorkspaceRole.VIEWER
            db.commit()

        viewer_upload = client.post(
            "/api/v1/imports",
            headers=headers_a,
            data={
                "source_type": "bank_statement",
                "column_mapping_json": '{"tx_date":"Date","description":"Description","amount":"Amount"}',
            },
            files={"file": ("blocked.csv", b"Date,Description,Amount\n2026-10-16,TEST,-1.00\n", "text/csv")},
        )
        assert viewer_upload.status_code == 403

        viewer_settings = client.put(
            "/api/v1/settings",
            headers=headers_a,
            json={
                "name": "Hacked",
                "business_name": "Hacked Co",
                "base_currency": "USD",
                "date_format": "YYYY-MM-DD",
                "date_window_days": 5,
                "fuzzy_threshold": "82.00",
                "auto_match_threshold": "92.00",
            },
        )
        assert viewer_settings.status_code == 403
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)
