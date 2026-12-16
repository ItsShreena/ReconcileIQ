"""Unit and FastAPI TestClient verification for Phase 7B hardening and Phase 7C governance."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.api.deps import get_current_user
from app.core.config import Settings, get_settings, validate_startup_configuration
from app.core.logging import JsonLogFormatter, SensitiveDataFilter, redact_sensitive_text
from app.core.rate_limit import clear_in_memory_rate_limits
from app.core.security import create_access_token, create_refresh_token, decode_token
from app.core.token_revocation import (
    clear_in_memory_revocations,
    extract_jti_and_exp,
    is_token_jti_revoked,
)
from app.db.base import DatabaseProbeResult, get_db
from app.main import create_app
from app.models.reconciliation import ImportSourceType, WorkspaceRole
from app.services.storage import (
    LocalFilesystemImportStorage,
    LocalMemoryImportStorage,
    StorageArtifactNotFoundError,
    StorageConfigurationError,
    StorageIntegrityError,
    StorageKeyValidationError,
    build_workspace_import_key,
    get_import_storage,
    sanitize_upload_filename,
    validate_workspace_object_key,
)
from app.workers.celery_app import RedisProbeResult


class Phase7LoggingAndConfigTests(unittest.TestCase):
    def test_redaction_filter_and_json_formatter_scrub_secrets(self) -> None:
        raw = (
            "Connecting postgresql+psycopg://admin:SuperSecret99!@db.internal:5432/reconcileiq "
            "with Authorization: Bearer aaa.bbb.ccc and GEMINI_API_KEY=TEST_GEMINI_KEY_PLACEHOLDER"
        )
        scrubbed = redact_sensitive_text(raw)
        self.assertNotIn("SuperSecret99!", scrubbed)
        self.assertNotIn("aaa.bbb.ccc", scrubbed)
        self.assertNotIn("TEST_GEMINI_KEY_PLACEHOLDER", scrubbed)
        self.assertIn("***REDACTED***", scrubbed)

        record = logging.LogRecord(
            name="reconcileiq.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Failed redis://:RedisPass77!@cache:6379/15",
            args=(),
            exc_info=None,
        )
        filt = SensitiveDataFilter()
        self.assertTrue(filt.filter(record))
        formatted = JsonLogFormatter().format(record)
        parsed = json.loads(formatted)
        self.assertEqual(parsed["logger"], "reconcileiq.test")
        self.assertNotIn("RedisPass77!", parsed["message"])
        self.assertIn("***REDACTED***", parsed["message"])

    def test_deployed_startup_validation_fails_closed_on_weak_or_missing_config(self) -> None:
        bad_prod = Settings(
            ENVIRONMENT="production",
            DATABASE_URL=None,
            REDIS_URL=None,
            CELERY_BROKER_URL=None,
            JWT_SECRET_KEY="local-dev-secret",
            TRUSTED_HOSTS="*",
            STORAGE_BACKEND="local_filesystem",
            LOCAL_STORAGE_PATH="",
        )
        res = validate_startup_configuration(bad_prod, raise_on_deployed_error=False)
        self.assertFalse(res.valid)
        self.assertTrue(any("DATABASE_URL" in e for e in res.errors))
        self.assertTrue(any("REDIS_URL" in e for e in res.errors))
        self.assertTrue(any("JWT_SECRET_KEY" in e for e in res.errors))
        self.assertTrue(any("TRUSTED_HOSTS" in e for e in res.errors))
        self.assertTrue(any("STORAGE_BACKEND" in e for e in res.errors))

        with self.assertRaises(RuntimeError):
            validate_startup_configuration(bad_prod, raise_on_deployed_error=True)

        good_prod = Settings(
            ENVIRONMENT="production",
            DATABASE_URL="postgresql+psycopg://app:pw@postgres:5432/reconcileiq",
            REDIS_URL="redis://redis:6379/15",
            CELERY_BROKER_URL="redis://redis:6379/15",
            JWT_SECRET_KEY="x" * 48,
            CORS_ORIGINS="http://localhost:3000",
            TRUSTED_HOSTS="localhost,api",
            STORAGE_BACKEND="local_filesystem",
            LOCAL_STORAGE_PATH="/var/lib/reconcileiq/imports",
        )
        good_res = validate_startup_configuration(good_prod, raise_on_deployed_error=True)
        self.assertTrue(good_res.valid)
        self.assertEqual(good_res.errors, ())


class Phase7MiddlewareSecurityAndHealthTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_in_memory_rate_limits()
        clear_in_memory_revocations()
        get_settings.cache_clear()

    def tearDown(self) -> None:
        clear_in_memory_rate_limits()
        clear_in_memory_revocations()
        get_settings.cache_clear()

    def test_health_live_ready_and_security_headers(self) -> None:
        app = create_app()
        client = TestClient(app, base_url="http://testserver")

        # Existing /api/v1/health remains backward-compatible
        health = client.get("/api/v1/health", headers={"X-Request-ID": "req-smoke-001"})
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")
        self.assertEqual(health.headers.get("X-Request-ID"), "req-smoke-001")
        self.assertEqual(health.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(health.headers.get("X-Frame-Options"), "DENY")

        # Liveness probe succeeds even when DB/Redis are unconfigured
        live = client.get("/api/v1/health/live")
        self.assertEqual(live.status_code, 200)
        self.assertEqual(live.json()["status"], "alive")

        # Readiness probe returns 503 degraded when DB/Redis are not reachable

        with (
            patch(
                "app.api.v1.router.probe_database",
                return_value=DatabaseProbeResult(False, False, None, "unavailable"),
            ),
            patch(
                "app.api.v1.router.probe_redis",
                return_value=RedisProbeResult(False, False, None, "unavailable"),
            ),
        ):
            degraded = client.get("/api/v1/health/ready")

        self.assertEqual(degraded.status_code, 503)
        self.assertEqual(degraded.json()["status"], "degraded")
        # Readiness probe returns 200 ready when probes pass
        with (
            patch(
                "app.api.v1.router.probe_database",
                return_value=DatabaseProbeResult(True, True, 1.4, "ok"),
            ),
            patch(
                "app.api.v1.router.probe_redis",
                return_value=RedisProbeResult(True, True, 0.8, "ok"),
            ),
        ):
            ready = client.get("/api/v1/health/ready")
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.json()["status"], "ready")

    def test_trusted_host_body_limit_and_sanitized_exception_handler(self) -> None:
        app = create_app()

        @app.get("/api/v1/_test-boom")
        def _boom() -> None:
            raise RuntimeError("postgresql+psycopg://u:TopSecretPass@host:5432/db exploded")

        bad_host_client = TestClient(app, base_url="http://evil.attacker.example")
        blocked = bad_host_client.get("/api/v1/health/live")
        self.assertEqual(blocked.status_code, 400)

        client = TestClient(app, base_url="http://testserver", raise_server_exceptions=False)
        oversize = client.post(
            "/api/v1/auth/login",
            headers={"Content-Length": str(20 * 1024 * 1024)},
            json={"email": "a@example.com", "password": "password123"},
        )
        self.assertEqual(oversize.status_code, 413)
        self.assertIn("request_id", oversize.json())

        boom_resp = client.get("/api/v1/_test-boom")
        self.assertEqual(boom_resp.status_code, 500)
        body = boom_resp.json()
        self.assertEqual(body["detail"], "An internal server error occurred.")
        self.assertIn("request_id", body)
        self.assertNotIn("TopSecretPass", boom_resp.text)

    def test_rate_limit_and_jwt_revocation_logout(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "test",
                "DATABASE_URL": "",
                "JWT_SECRET_KEY": "test-only-signing-secret-with-sufficient-length",
                "RATE_LIMIT_AUTH_PER_MINUTE": "2",
                "REDIS_URL": "",
            },
        ):
            get_settings.cache_clear()
            from app.core.rate_limit import clear_in_memory_rate_limits

            clear_in_memory_rate_limits()
            app = create_app()

            from fastapi import HTTPException

            def _db_unavailable():
                raise HTTPException(
                    status_code=503, detail="Database unavailable"
                )

            app.dependency_overrides[get_db] = _db_unavailable

            try:
                client = TestClient(app, base_url="http://testserver")

                user_id = uuid.uuid4()
                access = create_access_token(user_id)
                refresh = create_refresh_token(user_id)
                access_payload = decode_token(access, expected_type="access")
                jti, _ = extract_jti_and_exp(access_payload)
                self.assertFalse(is_token_jti_revoked(jti))

                logout_resp = client.post(
                    "/api/v1/auth/logout",
                    headers={"Authorization": f"Bearer {access}"},
                    json={"refresh_token": refresh},
                )
                self.assertEqual(logout_resp.status_code, 200)
                self.assertEqual(logout_resp.json()["revoked_tokens"], 2)
                self.assertTrue(is_token_jti_revoked(jti))

                reuse_logout = client.post(
                    "/api/v1/auth/logout",
                    headers={"Authorization": f"Bearer {access}"},
                )
                self.assertEqual(reuse_logout.status_code, 401)

                r1 = client.post(
                    "/api/v1/auth/login",
                    json={"email": "a@example.com", "password": "password123"},
                )
                r2 = client.post(
                    "/api/v1/auth/login",
                    json={"email": "a@example.com", "password": "password123"},
                )
                r3 = client.post(
                    "/api/v1/auth/login",
                    json={"email": "a@example.com", "password": "password123"},
                )

                self.assertEqual(r1.status_code, 503)
                self.assertEqual(r2.status_code, 503)
                self.assertEqual(r3.status_code, 429)
                self.assertIn("Retry-After", r3.headers)
            finally:
                app.dependency_overrides.clear()
                get_settings.cache_clear()
    def test_filename_sanitization_and_workspace_key_isolation(self) -> None:
        self.assertEqual(sanitize_upload_filename("../../etc/passwd.csv"), "passwd.csv")
        self.assertEqual(sanitize_upload_filename("C:\\fakepath\\bank 2026!.csv"), "bank_2026_.csv")
        self.assertEqual(sanitize_upload_filename("weird"), "weird.csv")

        ws1 = uuid.uuid4()
        ws2 = uuid.uuid4()
        key = build_workspace_import_key(
            workspace_id=ws1,
            source_type="bank_statement",
            file_sha256="abcdef1234567890" * 4,
            filename="../march.csv",
        )
        self.assertTrue(key.startswith(f"workspaces/{ws1}/imports/bank_statement/"))
        self.assertEqual(validate_workspace_object_key(ws1, key), key)

        with self.assertRaises(StorageKeyValidationError):
            validate_workspace_object_key(ws2, key)
        with self.assertRaises(StorageKeyValidationError):
            validate_workspace_object_key(ws1, f"workspaces/{ws1}/../other.csv")
        with self.assertRaises(StorageKeyValidationError):
            validate_workspace_object_key(ws1, f"workspaces\\{ws1}\\other.csv")

    def test_local_memory_and_local_filesystem_storage(self) -> None:
        ws_id = uuid.uuid4()
        other_ws_id = uuid.uuid4()

        local_mem = LocalMemoryImportStorage()
        mem_payload = b"id,amount\n1,10.00\n"
        mem_artifact = local_mem.put_csv_bytes(
            workspace_id=ws_id,
            source_type="ledger",
            filename="ledger.csv",
            raw_bytes=mem_payload,
        )
        self.assertEqual(mem_artifact.backend, "local_memory")
        self.assertEqual(
            local_mem.get_csv_bytes(
                workspace_id=ws_id,
                object_key=mem_artifact.object_key,
                expected_sha256=mem_artifact.sha256,
            ),
            mem_payload,
        )
        with self.assertRaises(StorageArtifactNotFoundError):
            local_mem.get_csv_bytes(
                workspace_id=ws_id,
                object_key=f"workspaces/{ws_id}/imports/ledger/2026/11/missing.csv",
            )

        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(StorageConfigurationError):
                LocalFilesystemImportStorage(root_dir="   ")

            fs_storage = LocalFilesystemImportStorage(root_dir=tmp_dir)
            csv_bytes = b"date,description,amount\n2026-11-01,ACME,-48.00\n"
            fixed_now = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)
            stored = fs_storage.put_csv_bytes(
                workspace_id=ws_id,
                source_type="bank_statement",
                filename="../../bank.csv",
                raw_bytes=csv_bytes,
                now=fixed_now,
            )
            self.assertEqual(stored.backend, "local_filesystem")
            self.assertEqual(stored.encryption, "local_volume_atomic")
            self.assertEqual(stored.size_bytes, len(csv_bytes))
            self.assertTrue(
                stored.object_key.startswith(f"workspaces/{ws_id}/imports/bank_statement/2026/11/")
            )

            target_path = Path(tmp_dir).resolve() / stored.object_key
            self.assertTrue(target_path.is_file())
            self.assertEqual(list(target_path.parent.glob(".tmp_import_*")), [])

            loaded = fs_storage.get_csv_bytes(
                workspace_id=ws_id,
                object_key=stored.object_key,
                expected_sha256=stored.sha256,
            )
            self.assertEqual(loaded, csv_bytes)

            with self.assertRaises(StorageKeyValidationError):
                fs_storage.get_csv_bytes(
                    workspace_id=other_ws_id,
                    object_key=stored.object_key,
                )

            # Tamper with stored artifact on disk -> SHA-256 verification must fail
            target_path.write_bytes(b"date,description,amount\n2026-11-01,TAMPERED,-99.00\n")
            with self.assertRaises(StorageIntegrityError):
                fs_storage.get_csv_bytes(
                    workspace_id=ws_id,
                    object_key=stored.object_key,
                    expected_sha256=stored.sha256,
                )

            cfg = Settings(
                STORAGE_BACKEND="local_filesystem",
                LOCAL_STORAGE_PATH=tmp_dir,
            )
            factory_backend = get_import_storage(cfg)
            self.assertIsInstance(factory_backend, LocalFilesystemImportStorage)

    def test_authenticated_import_download_endpoint(self) -> None:
        ws_id = uuid.uuid4()
        user_id = uuid.uuid4()
        stmt_id = uuid.uuid4()
        csv_bytes = b"tx_date,description,amount\n2026-11-05,CLOUD HOSTING,-25.00\n"
        sha = hashlib.sha256(csv_bytes).hexdigest()
        created_at = datetime(2026, 11, 5, 8, 30, tzinfo=timezone.utc)

        class _FakeUser:
            id = user_id

        class _FakeWorkspace:
            id = ws_id


        class _FakeStmt:
            id = stmt_id
            workspace_id = ws_id
            source_type = ImportSourceType.BANK_STATEMENT
            file_sha256 = sha
            filename = "../november statement.csv"

        _FakeStmt.created_at = created_at

        class _FakeMembership:
            def __init__(self, role):
                self.role = role

        class _FakeDb:
            def __init__(self, role):
                self.role = role

            def scalar(self, *_args, **_kwargs):
                return _FakeStmt()

            def execute(self, *_args, **_kwargs):
                class _Result:
                    def first(inner_self):
                        return (_FakeMembership(self.role), _FakeWorkspace())
                return _Result()


        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.dict(
                os.environ,
                {
                    "ENVIRONMENT": "test",
                    "JWT_SECRET_KEY": "test-only-signing-secret-with-sufficient-length",
                    "STORAGE_BACKEND": "local_filesystem",
                    "LOCAL_STORAGE_PATH": tmp_dir,
                },
            ):
                get_settings.cache_clear()
                storage = LocalFilesystemImportStorage(root_dir=tmp_dir)
                storage.put_csv_bytes(
                    workspace_id=ws_id,
                    source_type="bank_statement",
                    filename=_FakeStmt.filename,
                    raw_bytes=csv_bytes,
                    file_sha256=sha,
                    now=created_at,
                )

                app = create_app()

                unauth_client = TestClient(app, base_url="http://testserver")
                unauth_resp = unauth_client.get(f"/api/v1/imports/{stmt_id}/download")
                self.assertEqual(unauth_resp.status_code, 401)

                app.dependency_overrides[get_current_user] = lambda: _FakeUser()
                app.dependency_overrides[get_db] = lambda: _FakeDb(WorkspaceRole.REVIEWER)

                client = TestClient(app, base_url="http://testserver")
                headers = {"X-Workspace-ID": str(ws_id)}

                ok_resp = client.get(
                    f"/api/v1/imports/{stmt_id}/download", headers=headers
                )
                self.assertEqual(ok_resp.status_code, 200)
                self.assertEqual(ok_resp.content, csv_bytes)
                self.assertEqual(ok_resp.headers.get("Cache-Control"), "no-store")
                self.assertIn(
                    "november_statement.csv",
                    ok_resp.headers.get("Content-Disposition", ""),
                )

                # Viewer role is forbidden from downloading raw CSV artifacts
                app.dependency_overrides[get_db] = lambda: _FakeDb(WorkspaceRole.VIEWER)
                viewer_resp = client.get(
                    f"/api/v1/imports/{stmt_id}/download", headers=headers
                )
                self.assertEqual(viewer_resp.status_code, 403)
                # Legacy S3 presigned URL endpoint must no longer exist
                legacy_resp = client.get(
                    f"/api/v1/imports/{stmt_id}/download-url", headers=headers
                )
                self.assertEqual(legacy_resp.status_code, 404)

                app.dependency_overrides.clear()
                get_settings.cache_clear()
