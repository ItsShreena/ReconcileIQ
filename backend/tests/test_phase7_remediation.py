"""Phase 7 final release remediation verification and regression tests."""
from __future__ import annotations

import ast
import hashlib
import inspect
import os
import sys
import tempfile
import types
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.redis_client import close_redis_clients, get_redis_client  # noqa: E402
from app.services.gemini_client import (  # noqa: E402
    DEFAULT_GEMINI_MODEL,
    GeminiClientConfig,
    GeminiPermanentApiError,
    GoogleGeminiDisambiguationClient,
    classify_gemini_sdk_exception,
    load_gemini_client_config,
)
from app.services.storage import (  # noqa: E402
    LocalFilesystemImportStorage,
    LocalMemoryImportStorage,
    StorageArtifactNotFoundError,
    StorageConfigurationError,
    StorageIntegrityError,
    StorageKeyValidationError,
    StoredImportArtifact,
)

try:  # pragma: no cover - optional only in minimal stdlib-only environments
    from fastapi.testclient import TestClient

    from app.api.deps import WorkspaceContext
    from app.core.config import Settings, get_settings, validate_startup_configuration
    from app.core.rate_limit import RateLimitResult, clear_in_memory_rate_limits, extract_client_ip
    from app.core.security import hash_password, verify_password
    from app.db.base import get_db
    from app.main import create_app
    from app.api.v1.imports import create_csv_import
    from app.api.v1.reconciliations import trigger_ai_assist_stage
    from app.models.reconciliation import ImportSourceType, WorkspaceRole, WorkspaceMembership
    from app.services.csv_ingestion import ingest_csv_statement

    FULL_BACKEND_AVAILABLE = True
except ImportError:  # pragma: no cover
    FULL_BACKEND_AVAILABLE = False


class RemediationStorageAtomicityPureTests(unittest.TestCase):
    def test_delete_csv_bytes_and_tenant_isolation(self) -> None:
        ws1 = uuid.uuid4()
        ws2 = uuid.uuid4()

        mem = LocalMemoryImportStorage()
        art = mem.put_csv_bytes(
            workspace_id=ws1,
            source_type="bank_statement",
            filename="bank.csv",
            raw_bytes=b"date,description,amount\n2026-11-01,ACME,-10.00\n",
        )
        self.assertTrue(art.created_new)
        art2 = mem.put_csv_bytes(
            workspace_id=ws1,
            source_type="bank_statement",
            filename="bank.csv",
            raw_bytes=b"date,description,amount\n2026-11-01,ACME,-10.00\n",
        )
        self.assertFalse(art2.created_new)

        with self.assertRaises(StorageKeyValidationError):
            mem.delete_csv_bytes(workspace_id=ws2, object_key=art.object_key)
        self.assertTrue(mem.delete_csv_bytes(workspace_id=ws1, object_key=art.object_key))
        self.assertFalse(mem.delete_csv_bytes(workspace_id=ws1, object_key=art.object_key))

        with tempfile.TemporaryDirectory() as tmp_dir:
            fs = LocalFilesystemImportStorage(root_dir=tmp_dir)
            fs_art = fs.put_csv_bytes(
                workspace_id=ws1,
                source_type="ledger",
                filename="ledger.csv",
                raw_bytes=b"entry_id,tx_date,counterparty_name,amount\nE1,2026-11-01,Acme,-10.00\n",
                now=datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc),
            )
            self.assertTrue(fs_art.created_new)
            fs_art_again = fs.put_csv_bytes(
                workspace_id=ws1,
                source_type="ledger",
                filename="ledger.csv",
                raw_bytes=b"entry_id,tx_date,counterparty_name,amount\nE1,2026-11-01,Acme,-10.00\n",
                now=datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc),
            )
            self.assertFalse(fs_art_again.created_new)

            with self.assertRaises(StorageKeyValidationError):
                fs.delete_csv_bytes(workspace_id=ws2, object_key=fs_art.object_key)
            self.assertTrue(fs.delete_csv_bytes(workspace_id=ws1, object_key=fs_art.object_key))
            with self.assertRaises(StorageArtifactNotFoundError):
                fs.get_csv_bytes(workspace_id=ws1, object_key=fs_art.object_key)

    def test_filesystem_oserror_wrapped_and_corrupt_write_unlinks_new_target(self) -> None:
        ws = uuid.uuid4()
        with tempfile.TemporaryDirectory() as tmp_dir:
            fs = LocalFilesystemImportStorage(root_dir=tmp_dir)
            now = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
            payload = b"tx_date,description,amount\n2026-11-10,VENDOR,-42.00\n"

            with patch("pathlib.Path.mkdir", side_effect=OSError("read-only filesystem")):
                with self.assertRaises(StorageConfigurationError):
                    fs.put_csv_bytes(
                        workspace_id=ws,
                        source_type="bank_statement",
                        filename="ro.csv",
                        raw_bytes=payload,
                        now=now,
                    )

            with patch("os.replace") as mock_replace:
                def _corrupt_replace(src, dst) -> None:
                    Path(src).unlink(missing_ok=True)
                    Path(dst).write_bytes(b"corrupted")

                mock_replace.side_effect = _corrupt_replace
                with self.assertRaises(StorageIntegrityError):
                    fs.put_csv_bytes(
                        workspace_id=ws,
                        source_type="bank_statement",
                        filename="corrupt.csv",
                        raw_bytes=payload,
                        now=now,
                    )

                expected_dir = (
                    Path(tmp_dir).resolve()
                    / "workspaces"
                    / str(ws)
                    / "imports"
                    / "bank_statement"
                    / "2026"
                    / "11"
                )
                self.assertEqual(list(expected_dir.glob("*corrupt.csv")), [])


class RemediationRedisLifecycleTests(unittest.TestCase):
    def tearDown(self) -> None:
        close_redis_clients()

    def test_shared_redis_client_reuses_pool_and_shutdown_closes_resources(self) -> None:
        close_redis_clients()
        pools: list[object] = []
        clients: list[object] = []

        class _FakePool:
            def __init__(self) -> None:
                self.disconnected = False

            @classmethod
            def from_url(cls, url: str, **kwargs):
                inst = cls()
                inst.url = url  # type: ignore[attr-defined]
                inst.kwargs = kwargs  # type: ignore[attr-defined]
                pools.append(inst)
                return inst

            def disconnect(self, *, inuse_connections: bool = False) -> None:
                self.disconnected = inuse_connections

        class _FakeRedis:
            def __init__(self, *, connection_pool) -> None:
                self.connection_pool = connection_pool
                self.closed = False
                clients.append(self)

            def close(self) -> None:
                self.closed = True

        fake_redis_mod = types.ModuleType("redis")
        fake_redis_mod.ConnectionPool = _FakePool  # type: ignore[attr-defined]
        fake_redis_mod.Redis = _FakeRedis  # type: ignore[attr-defined]

        with patch.dict(sys.modules, {"redis": fake_redis_mod}):
            c1 = get_redis_client("redis://redis:6379/15", timeout_seconds=5.0, max_connections=20)
            c2 = get_redis_client("redis://redis:6379/15", timeout_seconds=5.0, max_connections=20)
            self.assertIs(c1, c2)
            self.assertEqual(len(pools), 1)
            self.assertEqual(pools[0].kwargs["max_connections"], 20)  # type: ignore[attr-defined]

            closed_count = close_redis_clients()
            self.assertEqual(closed_count, 1)
            self.assertTrue(clients[0].closed)  # type: ignore[attr-defined]
            self.assertTrue(pools[0].disconnected)  # type: ignore[attr-defined]

            c3 = get_redis_client("redis://redis:6379/15", timeout_seconds=5.0, max_connections=20)
            self.assertIsNot(c3, c1)
            self.assertEqual(len(pools), 2)

    def test_no_direct_redis_from_url_calls_remain_in_app_package(self) -> None:
        direct_calls: list[str] = []
        for py_file in (BACKEND_ROOT / "app").rglob("*.py"):
            if py_file.name == "redis_client.py":
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr == "from_url":
                    source_seg = ast.get_source_segment(py_file.read_text(encoding="utf-8"), node)
                    if source_seg and "Redis" in source_seg:
                        direct_calls.append(f"{py_file.relative_to(BACKEND_ROOT)}:{node.lineno}")
        self.assertEqual(direct_calls, [])


class RemediationProxyDependencyGeminiAndDocsPureTests(unittest.TestCase):
    def test_nginx_compose_and_dockerfile_harden_forwarded_headers(self) -> None:
        nginx_conf = (REPO_ROOT / "infrastructure" / "nginx" / "default.conf").read_text(
            encoding="utf-8"
        )
        self.assertIn("proxy_set_header X-Forwarded-For $remote_addr;", nginx_conf)
        self.assertNotIn("$proxy_add_x_forwarded_for", nginx_conf)

        compose_text = (REPO_ROOT / "infrastructure" / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("--forwarded-allow-ips '*'", compose_text)
        self.assertNotIn('--forwarded-allow-ips "*"', compose_text)
        self.assertIn("--forwarded-allow-ips '127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,::1'", compose_text)

        dockerfile_text = (BACKEND_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY pyproject.toml constraints.txt ./", dockerfile_text)
        self.assertIn("pip install --no-cache-dir --constraint constraints.txt .", dockerfile_text)
        self.assertNotIn('"--forwarded-allow-ips", "*"', dockerfile_text)
        self.assertIn("127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,::1", dockerfile_text)

    def test_backend_constraints_and_pyproject_pin_passlib_bcrypt(self) -> None:
        pyproject_text = (BACKEND_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = "0.3.0"', pyproject_text)
        self.assertIn('"passlib[bcrypt]==1.9.6"', pyproject_text)
        self.assertIn('"bcrypt>=4.0.1,<5.2.0"', pyproject_text)

        constraints_path = BACKEND_ROOT / "constraints.txt"
        self.assertTrue(constraints_path.is_file())
        constraints_text = constraints_path.read_text(encoding="utf-8")
        self.assertIn("passlib==1.9.6", constraints_text)
        self.assertIn("bcrypt==5.1.0", constraints_text)
        # pip constraints files must not include extras syntax [extra]
        for line in constraints_text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            self.assertNotIn("[", stripped, f"pip constraints cannot contain extras: {stripped}")

        ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("-c constraints.txt", ci_text)

    def test_gemini_client_handles_deprecated_and_unavailable_models_gracefully(self) -> None:
        with patch.dict(os.environ, {"GEMINI_MODEL": "models/gemini-4-hydrogen"}):
            cfg = load_gemini_client_config()
            self.assertEqual(cfg.model_name, DEFAULT_GEMINI_MODEL)

        dep_client = GoogleGeminiDisambiguationClient(
            GeminiClientConfig(api_key="dummy-key", model_name="gemini-1.5-flash", timeout_seconds=10.0)
        )
        with self.assertRaises(GeminiPermanentApiError) as ctx:
            dep_client.generate_disambiguation_json({"bank_transaction": {}, "candidates": []})
        self.assertEqual(ctx.exception.category, "MODEL_UNAVAILABLE")
        self.assertFalse(ctx.exception.retryable)

        class _NotFoundSdkError(Exception):
            status_code = 404

        mapped = classify_gemini_sdk_exception(
            _NotFoundSdkError("models/unknown-model is not found for API version v1beta")
        )
        self.assertIsInstance(mapped, GeminiPermanentApiError)
        self.assertEqual(mapped.category, "MODEL_UNAVAILABLE")
        self.assertFalse(mapped.retryable)

    def test_documentation_env_consistency_and_runbook_fixes(self) -> None:
        integ_doc = (BACKEND_ROOT / "tests" / "INTEGRATION_TESTING.md").read_text(encoding="utf-8")
        self.assertNotIn("pg_isready -U postgres", integ_doc)
        self.assertNotIn("psql -U postgres", integ_doc)
        self.assertIn("--env-file .env -f infrastructure/docker-compose.yml", integ_doc)
        self.assertIn('pg_isready -U "$POSTGRES_USER"', integ_doc)

        runbook = (REPO_ROOT / "docs" / "PHASE2_VS_CODE_RUNBOOK.md").read_text(encoding="utf-8")
        self.assertIn("source ../.env", runbook)
        self.assertIn("-c constraints.txt", runbook)

        env_ex = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("TRUSTED_PROXY_CIDRS=", env_ex)
        self.assertIn("REDIS_MAX_CONNECTIONS=", env_ex)

        audit_view = (REPO_ROOT / "src" / "views" / "AuditTrailView.tsx").read_text(encoding="utf-8")
        self.assertIn("'statement.imported'", audit_view)
        self.assertNotIn("'import.created'", audit_view)

        pkg = (REPO_ROOT / "package.json").read_text(encoding="utf-8")
        self.assertIn('"name": "reconcileiq-frontend"', pkg)
        self.assertIn('"version": "0.3.0"', pkg)
        for removed in ('"@google/genai"', '"express"', '"dotenv"', '"motion"', '"@types/express"'):
            self.assertNotIn(removed, pkg)


@unittest.skipUnless(
    FULL_BACKEND_AVAILABLE,
    "Full backend dependencies (FastAPI/SQLAlchemy/Pydantic/Passlib) are not installed in this Python runtime.",
)
class RemediationFullBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_in_memory_rate_limits()
        get_settings.cache_clear()

    def tearDown(self) -> None:
        clear_in_memory_rate_limits()
        get_settings.cache_clear()
        close_redis_clients()

    def test_password_hash_and_verify_compatible_with_bcrypt_401(self) -> None:
        hashed = hash_password("CorrectHorse!2026#Audit")
        self.assertTrue(hashed.startswith("$2"))
        self.assertTrue(verify_password("CorrectHorse!2026#Audit", hashed))
        self.assertFalse(verify_password("WrongPassword", hashed))

    def test_deployed_validation_rejects_local_memory_and_warns_deprecated_gemini(self) -> None:
        bad_mem = Settings(
            ENVIRONMENT="production",
            DATABASE_URL="postgresql+psycopg://app:pw@postgres:5432/reconcileiq",
            REDIS_URL="redis://redis:6379/15",
            CELERY_BROKER_URL="redis://redis:6379/15",
            JWT_SECRET_KEY="x" * 48,
            CORS_ORIGINS="https://reconcileiq.example.com",
            TRUSTED_HOSTS="reconcileiq.example.com",
            STORAGE_BACKEND="local_memory",
        )
        res = validate_startup_configuration(bad_mem, raise_on_deployed_error=False)
        self.assertFalse(res.valid)
        self.assertTrue(any("local_memory" in err for err in res.errors))

        # Deprecated Gemini model emits warning cleanly without blocking startup,
        # and omitted GEMINI_API_KEY does not fail startup.
        dep_prod = Settings(
            ENVIRONMENT="production",
            DATABASE_URL="postgresql+psycopg://app:pw@postgres:5432/reconcileiq",
            REDIS_URL="redis://redis:6379/15",
            CELERY_BROKER_URL="redis://redis:6379/15",
            JWT_SECRET_KEY="x" * 48,
            CORS_ORIGINS="https://reconcileiq.example.com",
            TRUSTED_HOSTS="reconcileiq.example.com",
            STORAGE_BACKEND="local_filesystem",
            LOCAL_STORAGE_PATH="/var/lib/reconcileiq/imports",
            GEMINI_API_KEY=None,
            GEMINI_MODEL="gemini-1.5-flash",
        )
        dep_res = validate_startup_configuration(dep_prod, raise_on_deployed_error=True)
        self.assertTrue(dep_res.valid)
        self.assertTrue(dep_prod.is_gemini_model_deprecated)
        self.assertTrue(any("deprecated" in w.lower() for w in dep_res.warnings))

    def test_extract_client_ip_and_rate_limit_block_untrusted_xff_spoofing(self) -> None:
        def _req(peer: str, xff: str | None = None, real_ip: str | None = None):
            headers: dict[str, str] = {}
            if xff is not None:
                headers["X-Forwarded-For"] = xff
            if real_ip is not None:
                headers["X-Real-IP"] = real_ip
            return SimpleNamespace(
                client=SimpleNamespace(host=peer),
                headers=headers,
            )

        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "test",
                "JWT_SECRET_KEY": "test-only-signing-secret-with-sufficient-length",
                "TRUSTED_PROXY_CIDRS": "127.0.0.1/32,10.0.0.0/8,172.16.0.0/12",
                "RATE_LIMIT_AUTH_PER_MINUTE": "2",
            },
        ):
            get_settings.cache_clear()
            # Untrusted direct peer cannot spoof X-Forwarded-For
            self.assertEqual(
                extract_client_ip(_req("198.51.100.7", xff="203.0.113.1")),  # type: ignore[arg-type]
                "198.51.100.7",
            )
            # Trusted proxy strips attacker-prepended leftmost IP by reading right-to-left
            self.assertEqual(
                extract_client_ip(
                    _req("172.18.0.5", xff="198.51.100.99, 203.0.113.45, 10.0.0.4")  # type: ignore[arg-type]
                ),
                "203.0.113.45",
            )
            # Invalid XFF tokens fall back to valid X-Real-IP or peer
            self.assertEqual(
                extract_client_ip(
                    _req("127.0.0.1", xff="invalid-ip", real_ip="192.0.2.55")  # type: ignore[arg-type]
                ),
                "192.0.2.55",
            )

            # End-to-end TestClient rate-limit test: changing X-Forwarded-For from an
            # untrusted peer CIDR cannot bypass login rate limit.
            with patch.dict(os.environ, {"TRUSTED_PROXY_CIDRS": "10.0.0.0/8"}):
                get_settings.cache_clear()
                app = create_app()
                client = TestClient(app, base_url="http://testserver")
                with patch.object(
                    Settings,
                    "is_deployed_environment",
                    new_callable=PropertyMock,
                    return_value=True,
                ):
                    with patch(
                        "app.core.rate_limit._check_redis_limit",
                        side_effect=[
                            ConnectionError("Simulated Redis outage"),
                            ConnectionError("Simulated Redis outage"),
                            RateLimitResult(
                                allowed=False,
                                limit=2,
                                remaining=0,
                                retry_after_seconds=60,
                            ),
                        ],
                    ):
                        for idx in range(2):
                            r = client.post(
                                "/api/v1/auth/login",
                                headers={"X-Forwarded-For": f"203.0.113.{idx + 10}"},
                                json={"email": "u@example.com", "password": "password123"},
                            )
                            self.assertEqual(r.status_code, 503)

                        blocked = client.post(
                            "/api/v1/auth/login",
                            headers={"X-Forwarded-For": "203.0.113.99"},
                            json={"email": "u@example.com", "password": "password123"},
                        )
                        self.assertEqual(blocked.status_code, 429)

    def test_ingest_csv_statement_atomicity_rollback_and_compensating_delete(self) -> None:
        ws = SimpleNamespace(id=uuid.uuid4(), date_format="YYYY-MM-DD")
        uid = uuid.uuid4()
        csv_bytes = b"tx_date,description,amount\n2026-11-01,ACME HOSTING,-25.00\n"
        mapping = {"tx_date": "tx_date", "description": "description", "amount": "amount"}

        def _fake_db() -> MagicMock:
            db = MagicMock()
            db.scalar.return_value = None
            db.scalars.return_value.all.return_value = []
            db.execute.return_value.all.return_value = []

            def _assign_ids() -> None:
                for call in db.add.call_args_list:
                    obj = call.args[0]
                    if getattr(obj, "id", None) is None:
                        obj.id = uuid.uuid4()
                    if hasattr(obj, "created_at") and getattr(obj, "created_at", None) is None:
                        obj.created_at = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)

            db.flush.side_effect = _assign_ids
            return db

        # 1. Archival fails after flush -> DB rolls back, commit never called
        db_arch_fail = _fake_db()
        rollback_hook = MagicMock()
        with patch("app.services.csv_ingestion.record_audit_event"):
            with self.assertRaises(StorageConfigurationError):
                ingest_csv_statement(
                    db_arch_fail,
                    workspace=ws,  # type: ignore[arg-type]
                    user_id=uid,
                    source_type=ImportSourceType.BANK_STATEMENT,
                    filename="bank.csv",
                    raw_bytes=csv_bytes,
                    column_mapping=mapping,
                    archive_fn=MagicMock(side_effect=StorageConfigurationError("disk full")),
                    rollback_archive_fn=rollback_hook,
                )
        db_arch_fail.commit.assert_not_called()
        db_arch_fail.rollback.assert_called_once()
        rollback_hook.assert_not_called()

        # 2. Archive succeeds, then DB commit raises -> DB rolls back AND artifact rollback runs
        db_commit_fail = _fake_db()
        db_commit_fail.commit.side_effect = RuntimeError("db commit connection drop")
        artifact = StoredImportArtifact(
            backend="local_filesystem",
            bucket=None,
            object_key=f"workspaces/{ws.id}/imports/bank_statement/2026/11/abc_bank.csv",
            sha256=hashlib.sha256(csv_bytes).hexdigest(),
            size_bytes=len(csv_bytes),
            encryption="local_volume_atomic",
            created_new=True,
        )
        rollback_hook2 = MagicMock()
        with patch("app.services.csv_ingestion.record_audit_event"):
            with self.assertRaises(RuntimeError):
                ingest_csv_statement(
                    db_commit_fail,
                    workspace=ws,  # type: ignore[arg-type]
                    user_id=uid,
                    source_type=ImportSourceType.BANK_STATEMENT,
                    filename="bank.csv",
                    raw_bytes=csv_bytes,
                    column_mapping=mapping,
                    archive_fn=lambda _stmt: artifact,
                    rollback_archive_fn=rollback_hook2,
                )
        db_commit_fail.rollback.assert_called_once()
        rollback_hook2.assert_called_once_with(artifact)

    def test_imports_endpoint_storage_failure_returns_503_and_allows_retry(self) -> None:
        ws = SimpleNamespace(id=uuid.uuid4(), date_format="YYYY-MM-DD")
        user = SimpleNamespace(id=uuid.uuid4())
        csv_bytes = b"tx_date,description,amount\n2026-11-01,CLOUD HOSTING,-99.00\n"
        mapping_json = '{"tx_date":"tx_date","description":"description","amount":"amount"}'

        class _FlakyStorage:
            def __init__(self) -> None:
                self.calls = 0
                self.inner = LocalMemoryImportStorage()

            def put_csv_bytes(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    raise StorageConfigurationError("Volume temporarily read-only")
                return self.inner.put_csv_bytes(**kwargs)

            def delete_csv_bytes(self, **kwargs):
                return self.inner.delete_csv_bytes(**kwargs)

        flaky_storage = _FlakyStorage()
        fake_db = MagicMock()
        fake_db.scalar.return_value = None
        fake_db.scalars.return_value.all.return_value = []
        fake_db.execute.return_value.all.return_value = []

        def _assign_ids() -> None:
            for call in fake_db.add.call_args_list:
                obj = call.args[0]
                if getattr(obj, "id", None) is None:
                    obj.id = uuid.uuid4()
                if hasattr(obj, "created_at") and getattr(obj, "created_at", None) is None:
                    obj.created_at = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)

        fake_db.flush.side_effect = _assign_ids

        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "test",
                "JWT_SECRET_KEY": "test-only-signing-secret-with-sufficient-length",
            },
        ):
            get_settings.cache_clear()
            app = create_app()
            app.dependency_overrides[get_db] = lambda: fake_db
            app.dependency_overrides[
                inspect.signature(create_csv_import).parameters["ctx"].default.dependency
            ] = lambda: WorkspaceContext(
                user=user,  # type: ignore[arg-type]
                workspace=ws,  # type: ignore[arg-type]
                membership=WorkspaceMembership(
                    user_id=user.id,
                    workspace_id=ws.id,
                    role=WorkspaceRole.ACCOUNTANT,
                ),
            )
            client = TestClient(app, base_url="http://testserver")

            with (
                patch("app.api.v1.imports.get_import_storage", return_value=flaky_storage),
                patch("app.services.csv_ingestion.record_audit_event"),
            ):
                first = client.post(
                    "/api/v1/imports",
                    data={
                        "source_type": "bank_statement",
                        "column_mapping_json": mapping_json,
                    },
                    files={"file": ("retry.csv", csv_bytes, "text/csv")},
                )
                self.assertEqual(first.status_code, 503)
                fake_db.commit.assert_not_called()
                fake_db.rollback.assert_called()

                retry = client.post(
                    "/api/v1/imports",
                    data={
                        "source_type": "bank_statement",
                        "column_mapping_json": mapping_json,
                    },
                    files={"file": ("retry.csv", csv_bytes, "text/csv")},
                )
                self.assertEqual(retry.status_code, 201)
                self.assertEqual(retry.json()["filename"], "retry.csv")
                self.assertEqual(fake_db.commit.call_count, 1)

            app.dependency_overrides.clear()

    def test_ai_assist_endpoint_returns_503_on_deprecated_gemini_model(self) -> None:
        ws = SimpleNamespace(id=uuid.uuid4())
        user = SimpleNamespace(id=uuid.uuid4())
        run_id = uuid.uuid4()

        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "test",
                "JWT_SECRET_KEY": "test-only-signing-secret-with-sufficient-length",
                "REDIS_URL": "redis://redis:6379/15",
                "CELERY_BROKER_URL": "redis://redis:6379/15",
                "GEMINI_API_KEY": "test-only-api-key",
                "GEMINI_MODEL": "gemini-1.5-flash",
            },
        ):
            get_settings.cache_clear()
            app = create_app()
            app.dependency_overrides[get_db] = lambda: MagicMock()
            app.dependency_overrides[
                inspect.signature(trigger_ai_assist_stage).parameters["ctx"].default.dependency
            ] = lambda: WorkspaceContext(
                user=user,  # type: ignore[arg-type]
                workspace=ws,  # type: ignore[arg-type]
                membership=WorkspaceMembership(
                    user_id=user.id,
                    workspace_id=ws.id,
                    role=WorkspaceRole.OWNER,
                ),
            )
            client = TestClient(app, base_url="http://testserver")
            resp = client.post(f"/api/v1/reconciliations/{run_id}/ai-assist")
            self.assertEqual(resp.status_code, 503)
            self.assertIn("deprecated", resp.json()["detail"].lower())
            app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()
