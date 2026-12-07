"""Pure-Python unit tests for the fail-closed integration test DB safety guard.

Executes with Python stdlib ``unittest`` (no live PostgreSQL, Redis, or web packages required).
"""
from __future__ import annotations

import ast
import os
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from tests import _db_guard as db_guard
from tests._db_guard import (
    TestDatabaseSafetyError,
    can_run_destructive_migration_tests,
    can_run_pg_integration_tests,
    install_engine_safety_hook,
    require_destructive_migration_db,
    sanitize_database_url,
    validate_sqlalchemy_engine,
    validate_test_database_config,
)


class _StubURL:
    def __init__(self, url_str: str) -> None:
        self._url_str = url_str

    def render_as_string(self, hide_password: bool = True) -> str:
        return sanitize_database_url(self._url_str) if hide_password else self._url_str

    def __str__(self) -> str:
        return sanitize_database_url(self._url_str)


class _StubDialect:
    def __init__(self, name: str) -> None:
        self.name = name


class _StubEngine:
    def __init__(self, dialect_name: str, url_str: str) -> None:
        self.dialect = _StubDialect(dialect_name)
        self.url = _StubURL(url_str)
        self.disposed = False

    def dispose(self) -> None:
        self.disposed = True


class _StubAlembicConfig:
    def __init__(self, sqlalchemy_url: str | None = None) -> None:
        self._opts = {}
        if sqlalchemy_url is not None:
            self._opts["sqlalchemy.url"] = sqlalchemy_url

    def get_main_option(self, name: str) -> str | None:
        return self._opts.get(name)


class TestDatabaseGuardUnitTests(unittest.TestCase):
    def test_valid_isolated_local_test_urls_pass(self) -> None:
        for env_name in ("integration-test", "test", "local-test"):
            for host, suffix in (
                ("localhost", "reconcileiq_test"),
                ("127.0.0.1", "reconcileiq_integration_test"),
                ("[::1]", "reconcileiq_v2_test"),
            ):
                url = f"postgresql+psycopg://reconcile_tester:Sup3rS3cret!@{host}:5432/{suffix}"
                cfg = validate_test_database_config(
                    {
                        "TEST_DATABASE_URL": url,
                        "ENVIRONMENT": env_name,
                    }
                )
                self.assertEqual(cfg.database, suffix)
                self.assertEqual(cfg.environment, env_name)
                self.assertNotIn("Sup3rS3cret!", cfg.sanitized_url)
                self.assertIn("***", cfg.sanitized_url)

    def test_missing_test_database_url_fails_closed(self) -> None:
        with self.assertRaises(TestDatabaseSafetyError) as ctx:
            validate_test_database_config({"ENVIRONMENT": "integration-test"})
        self.assertIn("TEST_DATABASE_URL", str(ctx.exception))

    def test_accidental_production_database_url_never_falls_back(self) -> None:
        prod_pw = "UltraProdPass999!"
        prod_url = f"postgresql+psycopg://prod_admin:{prod_pw}@prod-db.internal:5432/reconcileiq"
        with self.assertRaises(TestDatabaseSafetyError) as ctx:
            validate_test_database_config(
                {
                    "DATABASE_URL": prod_url,
                    "ENVIRONMENT": "integration-test",
                }
            )
        msg = str(ctx.exception)
        self.assertIn("refusing to fall back to DATABASE_URL", msg)
        self.assertNotIn(prod_pw, msg)
        self.assertIn("***", msg)

        self.assertFalse(
            can_run_pg_integration_tests(
                require_jwt=False,
                require_fastapi=False,
                environ={"DATABASE_URL": prod_url, "ENVIRONMENT": "integration-test"},
            )
        )
        self.assertFalse(
            can_run_destructive_migration_tests(
                environ={"DATABASE_URL": prod_url, "ENVIRONMENT": "integration-test"}
            )
        )

    def test_conflicting_database_url_alongside_test_database_url_rejected(self) -> None:
        prod_pw = "ProdSecretXYZ!"
        test_pw = "TestSecretABC!"
        with self.assertRaises(TestDatabaseSafetyError) as ctx:
            validate_test_database_config(
                {
                    "DATABASE_URL": f"postgresql+psycopg://prod:{prod_pw}@prod.internal:5432/reconcileiq",
                    "TEST_DATABASE_URL": f"postgresql+psycopg://tester:{test_pw}@127.0.0.1:5432/reconcileiq_test",
                    "ENVIRONMENT": "integration-test",
                }
            )
        msg = str(ctx.exception)
        self.assertIn("Conflicting DATABASE_URL", msg)
        self.assertNotIn(prod_pw, msg)
        self.assertNotIn(test_pw, msg)

    def test_requires_explicit_integration_test_environment(self) -> None:
        test_pw = "SecretPw123!"
        for bad_env in ("", "phase-1-unconfigured", "production", "staging", "development"):
            with self.assertRaises(TestDatabaseSafetyError) as ctx:
                validate_test_database_config(
                    {
                        "TEST_DATABASE_URL": f"postgresql+psycopg://u:{test_pw}@localhost:5432/reconcileiq_test",
                        "ENVIRONMENT": bad_env,
                    }
                )
            self.assertIn("ENVIRONMENT", str(ctx.exception))
            self.assertNotIn(test_pw, str(ctx.exception))

    def test_rejects_non_postgresql_urls(self) -> None:
        pw = "MysqlPass123!"
        for bad_url in (
            "sqlite:///tmp/reconcileiq_test.db",
            "sqlite+pysqlite:///:memory:",
            f"mysql+pymysql://root:{pw}@localhost:3306/reconcileiq_test",
            f"postgres://user:{pw}@localhost:5432/reconcileiq_test",
        ):
            with self.assertRaises(TestDatabaseSafetyError) as ctx:
                validate_test_database_config(
                    {
                        "TEST_DATABASE_URL": bad_url,
                        "ENVIRONMENT": "integration-test",
                    }
                )
            self.assertNotIn(pw, str(ctx.exception))

    def test_rejects_remote_database_hosts(self) -> None:
        pw = "RemoteSecret456!"
        for bad_host in ("prod.db.internal", "10.0.2.15", "reconcileiq.cluster-abc.us-east-1.rds.amazonaws.com"):
            with self.assertRaises(TestDatabaseSafetyError) as ctx:
                validate_test_database_config(
                    {
                        "TEST_DATABASE_URL": f"postgresql+psycopg://u:{pw}@{bad_host}:5432/reconcileiq_test",
                        "ENVIRONMENT": "integration-test",
                    }
                )
            msg = str(ctx.exception)
            self.assertIn("non-local database host", msg)
            self.assertNotIn(pw, msg)

    def test_rejects_missing_test_suffix_and_prod_or_staging_markers(self) -> None:
        pw = "TrapSecret789!"
        for bad_db in (
            "reconcileiq",
            "reconcileiq_dev",
            "prod_test",
            "reconcileiq_production_test",
            "reconcileiq_staging_test",
            "staging_integration_test",
            "live_test",
            "uat_test",
            "canary_test",
        ):
            with self.assertRaises(TestDatabaseSafetyError) as ctx:
                validate_test_database_config(
                    {
                        "TEST_DATABASE_URL": f"postgresql+psycopg://u:{pw}@127.0.0.1:5432/{bad_db}",
                        "ENVIRONMENT": "integration-test",
                    }
                )
            self.assertNotIn(pw, str(ctx.exception))

        # Forbidden prod/staging marker in username or query options must also fail closed
        for bad_url in (
            f"postgresql+psycopg://prod_admin:{pw}@127.0.0.1:5432/reconcileiq_test",
            f"postgresql+psycopg://tester:{pw}@127.0.0.1:5432/reconcileiq_test?application_name=staging",
        ):
            with self.assertRaises(TestDatabaseSafetyError) as ctx:
                validate_test_database_config(
                    {
                        "TEST_DATABASE_URL": bad_url,
                        "ENVIRONMENT": "integration-test",
                    }
                )
            self.assertNotIn(pw, str(ctx.exception))

    def test_validate_sqlalchemy_engine_and_dispose_on_mismatch(self) -> None:
        test_pw = "EnginePass111!"
        valid_url = f"postgresql+psycopg://tester:{test_pw}@localhost:5432/reconcileiq_test"
        env = {"TEST_DATABASE_URL": valid_url, "ENVIRONMENT": "integration-test"}

        good_engine = _StubEngine("postgresql", valid_url)
        validated = validate_sqlalchemy_engine(good_engine, env)
        self.assertEqual(validated.database, "reconcileiq_test")
        self.assertFalse(good_engine.disposed)

        sqlite_engine = _StubEngine("sqlite", "sqlite:///reconcileiq_test.db")
        with self.assertRaises(TestDatabaseSafetyError):
            validate_sqlalchemy_engine(sqlite_engine, env)
        self.assertTrue(sqlite_engine.disposed)

        wrong_db_pw = "WrongDbSecret!"
        mismatched_engine = _StubEngine(
            "postgresql",
            f"postgresql+psycopg://tester:{wrong_db_pw}@localhost:5432/other_test",
        )
        with self.assertRaises(TestDatabaseSafetyError) as ctx:
            validate_sqlalchemy_engine(mismatched_engine, env)
        self.assertTrue(mismatched_engine.disposed)
        self.assertNotIn(test_pw, str(ctx.exception))
        self.assertNotIn(wrong_db_pw, str(ctx.exception))

    def test_direct_get_engine_import_cannot_bypass_guard(self) -> None:
        test_pw = "BypassCheckPw!"
        valid_url = f"postgresql+psycopg://tester:{test_pw}@127.0.0.1:5432/reconcileiq_test"

        fake_config_mod = types.ModuleType("app.core.config")

        class _FakeSettings:
            DATABASE_URL: str | None = os.environ.get("DATABASE_URL")

        def _get_settings() -> _FakeSettings:
            s = _FakeSettings()
            s.DATABASE_URL = os.environ.get("DATABASE_URL")
            return s

        _get_settings.cache_clear = lambda: None  # type: ignore[attr-defined]
        fake_config_mod.get_settings = _get_settings  # type: ignore[attr-defined]

        fake_base_mod = types.ModuleType("app.db.base")
        engine_calls = 0

        def _orig_get_engine():
            nonlocal engine_calls
            engine_calls += 1
            return _StubEngine("postgresql", os.environ["DATABASE_URL"])

        _orig_get_engine.cache_clear = lambda: None  # type: ignore[attr-defined]
        fake_base_mod.get_engine = _orig_get_engine  # type: ignore[attr-defined]

        def _build_session_factory():
            return fake_base_mod.get_engine()

        fake_base_mod.build_session_factory = _build_session_factory  # type: ignore[attr-defined]

        fake_app_pkg = types.ModuleType("app")
        fake_app_pkg.__path__ = []  # type: ignore[attr-defined]
        fake_core_pkg = types.ModuleType("app.core")
        fake_core_pkg.__path__ = []  # type: ignore[attr-defined]
        fake_db_pkg = types.ModuleType("app.db")
        fake_db_pkg.__path__ = []  # type: ignore[attr-defined]

        with patch.dict(
            sys.modules,
            {
                "app": fake_app_pkg,
                "app.core": fake_core_pkg,
                "app.core.config": fake_config_mod,
                "app.db": fake_db_pkg,
                "app.db.base": fake_base_mod,
            },
        ):
            install_engine_safety_hook()

            # 1. Direct call with unsafe/missing TEST_DATABASE_URL is blocked before orig_get_engine runs
            with patch.dict(
                os.environ,
                {"DATABASE_URL": "postgresql+psycopg://u:pw@prod.internal:5432/reconcileiq"},
                clear=True,
            ):
                with self.assertRaises(TestDatabaseSafetyError):
                    fake_base_mod.build_session_factory()
                self.assertEqual(engine_calls, 0)

            # 2. Direct call with valid TEST_DATABASE_URL & ENVIRONMENT succeeds
            with patch.dict(
                os.environ,
                {"TEST_DATABASE_URL": valid_url, "ENVIRONMENT": "integration-test"},
                clear=True,
            ):
                eng = fake_base_mod.build_session_factory()
                self.assertEqual(engine_calls, 1)
                self.assertFalse(eng.disposed)

            # 3. If get_settings().DATABASE_URL diverges (e.g., stale .env), hook fails closed
            def _rogue_settings():
                s = _FakeSettings()
                s.DATABASE_URL = "postgresql+psycopg://prod:pw@prod.internal:5432/reconcileiq"
                return s

            _rogue_settings.cache_clear = lambda: None  # type: ignore[attr-defined]
            fake_config_mod.get_settings = _rogue_settings  # type: ignore[attr-defined]
            with patch.dict(
                os.environ,
                {"TEST_DATABASE_URL": valid_url, "ENVIRONMENT": "integration-test"},
                clear=True,
            ):
                with self.assertRaises(TestDatabaseSafetyError):
                    fake_base_mod.get_engine()
                self.assertEqual(engine_calls, 1)

    def test_destructive_migration_guard_refuses_unsafe_or_diverging_targets(self) -> None:
        test_pw = "MigPass42!"
        valid_url = f"postgresql+psycopg://tester:{test_pw}@localhost:5432/reconcileiq_test"

        fake_config_mod = types.ModuleType("app.core.config")

        class _FakeSettings:
            def __init__(self, url: str | None) -> None:
                self.DATABASE_URL = url

        fake_config_mod.get_settings = lambda: _FakeSettings(os.environ.get("DATABASE_URL"))  # type: ignore[attr-defined]
        fake_config_mod.get_settings.cache_clear = lambda: None  # type: ignore[attr-defined]

        fake_app_pkg = types.ModuleType("app")
        fake_app_pkg.__path__ = []  # type: ignore[attr-defined]
        fake_core_pkg = types.ModuleType("app.core")
        fake_core_pkg.__path__ = []  # type: ignore[attr-defined]
        fake_db_pkg = types.ModuleType("app.db")
        fake_db_pkg.__path__ = []  # type: ignore[attr-defined]
        fake_db_base = types.ModuleType("app.db.base")
        fake_db_base.get_engine = lambda: None  # type: ignore[attr-defined]

        with patch.dict(
            sys.modules,
            {
                "app": fake_app_pkg,
                "app.core": fake_core_pkg,
                "app.core.config": fake_config_mod,
                "app.db": fake_db_pkg,
                "app.db.base": fake_db_base,
            },
        ):
            # Fails when TEST_DATABASE_URL is absent
            with patch.dict(
                os.environ,
                {
                    "DATABASE_URL": "postgresql+psycopg://p:pw@localhost:5432/reconcileiq",
                    "ENVIRONMENT": "integration-test",
                },
                clear=True,
            ):
                with self.assertRaises(TestDatabaseSafetyError):
                    require_destructive_migration_db(alembic_cfg=_StubAlembicConfig())

            # Fails when explicit ALLOW_DESTRUCTIVE_MIGRATION_TESTS opt-in gate is missing or false
            with patch.dict(
                os.environ,
                {"TEST_DATABASE_URL": valid_url, "ENVIRONMENT": "integration-test"},
                clear=True,
            ):
                self.assertFalse(can_run_destructive_migration_tests(environ=os.environ))
                with self.assertRaises(TestDatabaseSafetyError) as gate_ctx:
                    require_destructive_migration_db(alembic_cfg=_StubAlembicConfig())
                self.assertIn("ALLOW_DESTRUCTIVE_MIGRATION_TESTS", str(gate_ctx.exception))

            with patch.dict(
                os.environ,
                {
                    "TEST_DATABASE_URL": valid_url,
                    "ENVIRONMENT": "integration-test",
                    "ALLOW_DESTRUCTIVE_MIGRATION_TESTS": "0",
                },
                clear=True,
            ):
                self.assertFalse(can_run_destructive_migration_tests(environ=os.environ))
                with self.assertRaises(TestDatabaseSafetyError):
                    require_destructive_migration_db(alembic_cfg=_StubAlembicConfig())

            # Fails when alembic_cfg points elsewhere
            divergent_pw = "DivergentPw!"
            with patch.dict(
                os.environ,
                {
                    "TEST_DATABASE_URL": valid_url,
                    "ENVIRONMENT": "integration-test",
                    "ALLOW_DESTRUCTIVE_MIGRATION_TESTS": "1",
                },
                clear=True,
            ):
                with self.assertRaises(TestDatabaseSafetyError) as ctx:
                    require_destructive_migration_db(
                        alembic_cfg=_StubAlembicConfig(
                            f"postgresql+psycopg://p:{divergent_pw}@localhost:5432/reconcileiq"
                        )
                    )
                self.assertNotIn(divergent_pw, str(ctx.exception))
                self.assertNotIn(test_pw, str(ctx.exception))

            # Succeeds when TEST_DATABASE_URL, ENVIRONMENT, ALLOW_DESTRUCTIVE_MIGRATION_TESTS, alembic_cfg, and engine align
            with patch.dict(
                os.environ,
                {
                    "TEST_DATABASE_URL": valid_url,
                    "ENVIRONMENT": "integration-test",
                    "ALLOW_DESTRUCTIVE_MIGRATION_TESTS": "1",
                },
                clear=True,
            ):
                cfg = require_destructive_migration_db(
                    alembic_cfg=_StubAlembicConfig(),
                    engine=_StubEngine("postgresql", valid_url),
                )
                self.assertEqual(cfg.database, "reconcileiq_test")

    def test_static_audit_of_integration_test_files(self) -> None:
        tests_dir = os.path.dirname(__file__)
        guard_exempt = {"_db_guard.py", os.path.basename(__file__)}

        for fname in sorted(os.listdir(tests_dir)):
            if not fname.endswith(".py") or fname in guard_exempt:
                continue
            fpath = os.path.join(tests_dir, fname)
            with open(fpath, "r", encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotIn(
                'os.getenv("DATABASE_URL")',
                src,
                f"{fname} must gate on TEST_DATABASE_URL via _db_guard, not raw DATABASE_URL",
            )
            self.assertNotIn(
                "ImportSourceType.LEDGER_ENTRIES",
                src,
                f"{fname} uses invalid enum ImportSourceType.LEDGER_ENTRIES",
            )

        pg_conc_path = os.path.join(tests_dir, "test_phase6d3_pg_concurrency_and_celery.py")
        with open(pg_conc_path, "r", encoding="utf-8") as fh:
            pg_conc_src = fh.read()
        self.assertNotIn("delete(AuditEvent)", pg_conc_src)
        self.assertIn("cleanup_test_workspaces_and_users", pg_conc_src)

        conc_int_path = os.path.join(tests_dir, "test_phase6d3_concurrency_integration.py")
        with open(conc_int_path, "r", encoding="utf-8") as fh:
            conc_src = fh.read()
        tree = ast.parse(conc_src)
        test_funcs = [
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
        ]
        self.assertEqual(len(test_funcs), 6)
        for fn in test_funcs:
            fn_src = ast.get_source_segment(conc_src, fn) or ""
            self.assertIn("cleanup_test_workspaces_and_users", fn_src, fn.name)

        p5_path = os.path.join(tests_dir, "test_phase5_integration.py")
        with open(p5_path, "r", encoding="utf-8") as fh:
            p5_src = fh.read()
        self.assertIn("require_destructive_migration_db", p5_src)
        self.assertIn("can_run_destructive_migration_tests", p5_src)

        # Verify all 10 PostgreSQL integration suites wire cascade-safe cleanup and avoid fixed fixtures
        suite_expected_cleanup_fns: dict[str, set[str]] = {
            "test_phase2_integration.py": {"test_register_upload_and_duplicate_sha256_rejection"},
            "test_phase2_auth_security.py": {"test_cross_workspace_isolation_rbac_and_repeated_row_persistence"},
            "test_phase3_integration.py": {
                "test_reconciliation_run_idempotency_confirm_reject_manual_and_rbac",
                "test_postgresql_concurrency_row_locking_and_partial_unique_rollback",
            },
            "test_phase4_integration.py": {
                "test_phase4_ai_pipeline_advisory_only_idempotency_fallback_and_workspace_isolation",
                "test_phase4_competing_bank_lines_same_ledger_downgrade_and_confirm_release",
            },
            "test_phase5_integration.py": {
                "test_ledger_is_reconciled_filter_and_workspace_isolation",
                "test_workspace_decision_reason_policy_settings_audit_enforcement_and_rbac",
            },
            "test_phase6a_audit_integration.py": {
                "test_phase6a_audit_api_rbac_redaction_filters_pagination_and_actor_attribution",
                "test_phase6a_postgresql_immutability_trigger_and_workspace_cascade_delete",
                "test_phase6a_newly_covered_audit_events_and_no_duplicates",
            },
            "test_phase6a1_currency_integration.py": {
                "test_deterministic_and_stage4_currency_gates_block_fx_mismatch_and_skip_gemini",
            },
            "test_phase6b_reporting_integration.py": {
                "test_reports_summary_and_streaming_csv_full_lifecycle_security_and_multi_currency",
                "test_reports_large_dataset_over_500_rows_no_truncation",
            },
            "test_phase6d3_concurrency_integration.py": {
                "test_concurrency_a_reject_vs_confirm_match_postgresql",
                "test_concurrency_b_create_manual_match_vs_confirm_match_postgresql",
                "test_concurrency_c_execute_ai_run_vs_confirm_match_postgresql",
                "test_concurrency_d_repeated_and_concurrent_runs_idempotency_postgresql",
                "test_concurrency_e_reverse_uuid_lock_ordering_no_deadlocks_postgresql",
                "test_celery_redis_worker_locks_redelivery_retries_and_idempotent_ai_logs",
            },
        }
        for fname, required_fns in suite_expected_cleanup_fns.items():
            fpath = os.path.join(tests_dir, fname)
            with open(fpath, "r", encoding="utf-8") as fh:
                suite_src = fh.read()
            self.assertIn("cleanup_test_workspaces_and_users", suite_src, fname)
            suite_tree = ast.parse(suite_src)
            fn_map = {
                node.name: node
                for node in suite_tree.body
                if isinstance(node, ast.FunctionDef)
            }
            for fn_name in required_fns:
                self.assertIn(fn_name, fn_map, f"{fname} missing {fn_name}")
                fn_src = ast.get_source_segment(suite_src, fn_map[fn_name]) or ""
                self.assertIn("finally:", fn_src, f"{fname}:{fn_name} missing finally block")
                self.assertIn(
                    "cleanup_test_workspaces_and_users",
                    fn_src,
                    f"{fname}:{fn_name} missing cleanup_test_workspaces_and_users",
                )

        # Verify Phase 2 auth/import suites no longer use fixed emails or 409 login fallbacks
        for p2_fname in ("test_phase2_integration.py", "test_phase2_auth_security.py"):
            with open(os.path.join(tests_dir, p2_fname), "r", encoding="utf-8") as fh:
                p2_src = fh.read()
            self.assertNotIn("qa-phase2@example.com", p2_src, p2_fname)
            self.assertNotIn("reg.status_code == 409", p2_src, p2_fname)
            self.assertNotIn("/api/v1/auth/login", p2_src, f"{p2_fname} must assert 201 on registration, never fall back to login on 409")


    def test_sanitize_database_url_redacts_passwords_safely(self) -> None:
        self.assertEqual(sanitize_database_url(None), "<unset>")
        self.assertEqual(
            sanitize_database_url("postgresql+psycopg://user:secret_pass!@127.0.0.1:5432/app_test"),
            "postgresql+psycopg://user:***@127.0.0.1:5432/app_test",
        )
        self.assertNotIn(
            "secret_pass!",
            sanitize_database_url("postgresql+psycopg://user:secret_pass!@[bad-host/app_test"),
        )


if __name__ == "__main__":
    unittest.main()
