"""Fail-closed test database guard and cascade-safe fixture cleanup for integration tests.

Pure-Python standard-library core so unit tests can verify every safety check without
requiring a live PostgreSQL server or optional web/ORM packages.

Strict guarantees:
1. Integration tests MUST read ``TEST_DATABASE_URL`` and NEVER silently fall back to
   ``DATABASE_URL``.
2. ``ENVIRONMENT`` MUST be explicitly set to an approved integration-test value
   (``integration-test``, ``test``, or ``local-test``).
3. Dialect/scheme MUST be PostgreSQL (never SQLite, MySQL, etc.).
4. Database name MUST follow the dedicated test naming convention
   (``*_test`` or ``*_integration_test``) and MUST NOT contain production or staging
   markers (``prod``, ``production``, ``staging``, ``stage``, ``live``, ``canary``,
   ``uat``, ``prd``, ``stg``).
5. Host MUST be local (``localhost``, ``127.0.0.1``, or ``::1``).
6. ``app.db.base.get_engine`` is hooked so direct imports of ``get_engine`` or
   ``build_session_factory`` cannot bypass validation or target a non-test database.
7. Passwords are NEVER exposed in exceptions, skip reasons, or logs.
"""
from __future__ import annotations

import importlib.util
import os
import re
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit


class TestDatabaseSafetyError(RuntimeError):
    """Raised when integration test database configuration violates isolation guards."""


ALLOWED_TEST_ENVIRONMENTS: frozenset[str] = frozenset(
    {"integration-test", "test", "local-test"}
)
ALLOWED_TRUTHY_FLAGS: frozenset[str] = frozenset({"1", "true", "yes"})
ALLOWED_PG_SCHEMES: frozenset[str] = frozenset(
    {
        "postgresql",
        "postgresql+psycopg",
        "postgresql+psycopg2",
        "postgresql+asyncpg",
    }
)
ALLOWED_LOCAL_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})
APPROVED_TEST_DB_NAME_RE = re.compile(r"^[a-z0-9_]+_(test|integration_test)$")
FORBIDDEN_TARGET_TOKENS: frozenset[str] = frozenset(
    {"prod", "production", "staging", "stage", "live", "canary", "uat", "prd", "stg"}
)
FORBIDDEN_TARGET_SUBSTRINGS: tuple[str, ...] = ("production", "staging")
_CREDENTIAL_URL_RE = re.compile(r"([a-zA-Z0-9+._-]+://[^:/@\s]+:)([^@/\s]+)(@)")

PG_INTEGRATION_SKIP_REASON = (
    "Isolated PostgreSQL TEST_DATABASE_URL, ENVIRONMENT=integration-test, JWT_SECRET_KEY, "
    "and backend dependencies are required (refuses to fall back to DATABASE_URL)."
)
DESTRUCTIVE_MIGRATION_SKIP_REASON = (
    "Isolated PostgreSQL TEST_DATABASE_URL, ENVIRONMENT=integration-test, "
    "ALLOW_DESTRUCTIVE_MIGRATION_TESTS=1, SQLAlchemy, and Alembic are required for "
    "destructive migration upgrade/downgrade tests."
)


@dataclass(frozen=True)
class ValidatedTestDatabaseConfig:
    raw_url: str
    sanitized_url: str
    scheme: str
    username: str | None
    host: str
    port: int | None
    database: str
    environment: str


def sanitize_database_url(raw_url: str | None) -> str:
    """Return a connection URL with any password replaced by '***'."""
    if not raw_url:
        return "<unset>"
    candidate = raw_url.strip()
    if not candidate:
        return "<unset>"
    try:
        parsed = urlsplit(candidate)
        if parsed.scheme and parsed.netloc:
            userinfo = ""
            hostport = parsed.netloc
            if "@" in parsed.netloc:
                creds, hostport = parsed.netloc.rsplit("@", 1)
                if ":" in creds:
                    user_part, _ = creds.split(":", 1)
                    userinfo = f"{user_part}:***@"
                else:
                    userinfo = f"{creds}@"
            return urlunsplit(
                (parsed.scheme, f"{userinfo}{hostport}", parsed.path, parsed.query, parsed.fragment)
            )
    except Exception:
        pass
    redacted = _CREDENTIAL_URL_RE.sub(r"\1***\3", candidate)
    if redacted != candidate:
        return redacted
    if "://" in candidate and "@" in candidate:
        return "<redacted-malformed-database-url>"
    return candidate


def _assert_no_forbidden_markers(value: str | None, *, label: str) -> None:
    if not value:
        return
    lowered = value.strip().lower()
    for substr in FORBIDDEN_TARGET_SUBSTRINGS:
        if substr in lowered:
            raise TestDatabaseSafetyError(
                f"Refusing test database configuration: forbidden '{substr}' marker in {label}."
            )
    tokens = {tok for tok in re.split(r"[^a-z0-9]+", lowered) if tok}
    bad_tokens = sorted(tokens & FORBIDDEN_TARGET_TOKENS)
    if bad_tokens:
        raise TestDatabaseSafetyError(
            f"Refusing test database configuration: forbidden environment token(s) "
            f"{bad_tokens} in {label}."
        )


def _validate_target_components(
    *,
    scheme: str,
    host: str | None,
    port: int | None,
    database: str | None,
    username: str | None,
    query: str,
    sanitized_url: str,
) -> tuple[str, str, int | None, str]:
    normalized_scheme = (scheme or "").strip().lower()
    if normalized_scheme not in ALLOWED_PG_SCHEMES:
        raise TestDatabaseSafetyError(
            f"Refusing non-PostgreSQL test database scheme '{normalized_scheme or '<empty>'}' "
            f"({sanitized_url}). Allowed schemes: {sorted(ALLOWED_PG_SCHEMES)}."
        )

    normalized_host = (host or "").strip().lower()
    if normalized_host not in ALLOWED_LOCAL_HOSTS:
        raise TestDatabaseSafetyError(
            f"Refusing non-local database host '{normalized_host or '<empty>'}' "
            f"({sanitized_url}). Local integration tests allow only {sorted(ALLOWED_LOCAL_HOSTS)}."
        )

    raw_db = (database or "").strip().lstrip("/")
    if not raw_db or "/" in raw_db:
        raise TestDatabaseSafetyError(
            f"Refusing test database with missing or invalid database name ({sanitized_url})."
        )
    if not APPROVED_TEST_DB_NAME_RE.match(raw_db):
        raise TestDatabaseSafetyError(
            f"Refusing database '{raw_db}' ({sanitized_url}): dedicated test database name must "
            "be lowercase alphanumeric/underscore ending in '_test' or '_integration_test'."
        )

    _assert_no_forbidden_markers(raw_db, label="database name")
    _assert_no_forbidden_markers(normalized_host, label="database host")
    _assert_no_forbidden_markers(username, label="database username")
    _assert_no_forbidden_markers(query, label="database query options")
    return normalized_scheme, normalized_host, port, raw_db


def validate_test_database_config(
    environ: Mapping[str, str] | None = None,
) -> ValidatedTestDatabaseConfig:
    """Strictly validate TEST_DATABASE_URL and ENVIRONMENT without falling back to DATABASE_URL."""
    env = os.environ if environ is None else environ

    raw_test_url = (env.get("TEST_DATABASE_URL") or "").strip()
    raw_db_url = (env.get("DATABASE_URL") or "").strip()

    if not raw_test_url:
        if raw_db_url:
            raise TestDatabaseSafetyError(
                "TEST_DATABASE_URL is required for integration tests; refusing to fall back to "
                f"DATABASE_URL ({sanitize_database_url(raw_db_url)})."
            )
        raise TestDatabaseSafetyError(
            "TEST_DATABASE_URL is not set. Configure an isolated local PostgreSQL *_test "
            "database in TEST_DATABASE_URL."
        )

    if raw_db_url and raw_db_url != raw_test_url:
        raise TestDatabaseSafetyError(
            "Conflicting DATABASE_URL detected alongside TEST_DATABASE_URL: "
            f"DATABASE_URL={sanitize_database_url(raw_db_url)} vs "
            f"TEST_DATABASE_URL={sanitize_database_url(raw_test_url)}. "
            "Unset DATABASE_URL or point both strictly to the isolated test database."
        )

    environment = (env.get("ENVIRONMENT") or "").strip().lower()
    if environment not in ALLOWED_TEST_ENVIRONMENTS:
        raise TestDatabaseSafetyError(
            f"Refusing integration test execution with ENVIRONMENT={environment!r}. "
            f"Explicit integration-test ENVIRONMENT required: {sorted(ALLOWED_TEST_ENVIRONMENTS)}."
        )

    sanitized = sanitize_database_url(raw_test_url)
    try:
        parsed = urlsplit(raw_test_url)
        port = parsed.port
    except Exception as exc:
        raise TestDatabaseSafetyError(
            f"Invalid TEST_DATABASE_URL ({sanitized}): {type(exc).__name__}."
        ) from exc

    scheme, host, valid_port, db_name = _validate_target_components(
        scheme=parsed.scheme,
        host=parsed.hostname,
        port=port,
        database=parsed.path,
        username=parsed.username,
        query=parsed.query,
        sanitized_url=sanitized,
    )

    return ValidatedTestDatabaseConfig(
        raw_url=raw_test_url,
        sanitized_url=sanitized,
        scheme=scheme,
        username=parsed.username,
        host=host,
        port=valid_port,
        database=db_name,
        environment=environment,
    )


def _extract_engine_url_string(engine: Any) -> str:
    url_obj = getattr(engine, "url", None)
    if url_obj is None:
        raise TestDatabaseSafetyError("SQLAlchemy engine has no 'url' attribute.")
    render_fn = getattr(url_obj, "render_as_string", None)
    if callable(render_fn):
        return str(render_fn(hide_password=False))
    return str(url_obj)


def validate_sqlalchemy_engine(
    engine: Any,
    environ: Mapping[str, str] | None = None,
) -> ValidatedTestDatabaseConfig:
    """Validate an instantiated SQLAlchemy engine's dialect and URL before any DDL/DML."""
    expected = validate_test_database_config(environ)
    dialect_name = (getattr(getattr(engine, "dialect", None), "name", None) or "").strip().lower()
    rendered = _extract_engine_url_string(engine)
    sanitized_engine_url = sanitize_database_url(rendered)

    try:
        if dialect_name != "postgresql":
            raise TestDatabaseSafetyError(
                f"Refusing non-PostgreSQL SQLAlchemy engine dialect '{dialect_name or '<empty>'}' "
                f"({sanitized_engine_url})."
            )

        parsed = urlsplit(rendered)
        scheme, host, port, db_name = _validate_target_components(
            scheme=parsed.scheme,
            host=parsed.hostname,
            port=parsed.port,
            database=parsed.path,
            username=parsed.username,
            query=parsed.query,
            sanitized_url=sanitized_engine_url,
        )
        if (
            host != expected.host
            or db_name != expected.database
            or port != expected.port
            or scheme != expected.scheme
            or parsed.username != expected.username
        ):
            raise TestDatabaseSafetyError(
                "SQLAlchemy engine URL does not match validated TEST_DATABASE_URL: "
                f"engine={sanitized_engine_url} vs expected={expected.sanitized_url}."
            )
    except Exception:
        dispose = getattr(engine, "dispose", None)
        if callable(dispose):
            try:
                dispose()
            except Exception:
                pass
        raise

    return expected


def install_engine_safety_hook() -> None:
    """Wrap app.db.base.get_engine so direct imports cannot bypass TEST_DATABASE_URL guards."""
    try:
        import app.db.base as db_base
    except ImportError:
        return

    current_get_engine = getattr(db_base, "get_engine", None)
    if current_get_engine is None or getattr(
        current_get_engine, "_reconcileiq_db_guard_installed", False
    ):
        return

    orig_get_engine: Callable[[], Any] = current_get_engine

    def _guarded_get_engine() -> Any:
        validated = validate_test_database_config(os.environ)
        os.environ["DATABASE_URL"] = validated.raw_url

        try:
            from app.core.config import get_settings

            settings = get_settings()
            if settings.DATABASE_URL != validated.raw_url:
                get_settings.cache_clear()
                settings = get_settings()
            if settings.DATABASE_URL != validated.raw_url:
                raise TestDatabaseSafetyError(
                    "app.core.config.get_settings().DATABASE_URL diverged from validated "
                    f"TEST_DATABASE_URL ({validated.sanitized_url})."
                )
        except ImportError:
            pass

        engine = orig_get_engine()
        validate_sqlalchemy_engine(engine, os.environ)
        return engine

    cache_clear = getattr(orig_get_engine, "cache_clear", None)
    if callable(cache_clear):
        _guarded_get_engine.cache_clear = cache_clear  # type: ignore[attr-defined]
    cache_info = getattr(orig_get_engine, "cache_info", None)
    if callable(cache_info):
        _guarded_get_engine.cache_info = cache_info  # type: ignore[attr-defined]
    _guarded_get_engine._reconcileiq_db_guard_installed = True  # type: ignore[attr-defined]
    _guarded_get_engine._reconcileiq_original_get_engine = orig_get_engine  # type: ignore[attr-defined]

    db_base.get_engine = _guarded_get_engine


def activate_isolated_test_db_env(
    environ: MutableMapping[str, str] | None = None,
) -> ValidatedTestDatabaseConfig:
    """Validate TEST_DATABASE_URL, bind DATABASE_URL strictly to it, and hook get_engine."""
    target_env = os.environ if environ is None else environ
    validated = validate_test_database_config(target_env)
    target_env["DATABASE_URL"] = validated.raw_url

    if target_env is os.environ:
        try:
            from app.core.config import get_settings

            get_settings.cache_clear()
        except ImportError:
            pass
        install_engine_safety_hook()
        try:
            import app.db.base as db_base

            cache_clear = getattr(db_base.get_engine, "cache_clear", None)
            if callable(cache_clear):
                cache_clear()
        except ImportError:
            pass

    return validated


def require_isolated_test_session_factory() -> Any:
    """Activate guarded TEST_DATABASE_URL environment, verify engine, and return sessionmaker."""
    activate_isolated_test_db_env()
    from app.db.base import build_session_factory, get_engine

    engine = get_engine()
    validate_sqlalchemy_engine(engine, os.environ)
    session_factory = build_session_factory()
    return session_factory


def require_destructive_migration_db(
    *,
    alembic_cfg: Any = None,
    engine: Any = None,
    environ: Mapping[str, str] | None = None,
) -> ValidatedTestDatabaseConfig:
    """Fail-closed guard specifically for destructive Alembic upgrade/downgrade tests."""
    env = os.environ if environ is None else environ
    gate_val = (env.get("ALLOW_DESTRUCTIVE_MIGRATION_TESTS") or "").strip().lower()
    if gate_val not in ALLOWED_TRUTHY_FLAGS:
        raise TestDatabaseSafetyError(
            "Refusing destructive migration upgrade/downgrade test without explicit opt-in: "
            "set ALLOW_DESTRUCTIVE_MIGRATION_TESTS=1."
        )

    validated = activate_isolated_test_db_env(environ=None if environ is None else dict(environ))

    if alembic_cfg is not None:
        cfg_url = (alembic_cfg.get_main_option("sqlalchemy.url") or "").strip()
        if cfg_url and cfg_url != validated.raw_url:
            raise TestDatabaseSafetyError(
                "Alembic config sqlalchemy.url diverges from validated TEST_DATABASE_URL: "
                f"alembic={sanitize_database_url(cfg_url)} vs "
                f"expected={validated.sanitized_url}."
            )

    from app.core.config import get_settings

    settings = get_settings()
    if settings.DATABASE_URL != validated.raw_url:
        raise TestDatabaseSafetyError(
            "Alembic target settings.DATABASE_URL does not match validated TEST_DATABASE_URL "
            f"({validated.sanitized_url})."
        )

    if engine is not None:
        validate_sqlalchemy_engine(engine, env)

    return validated


def can_run_pg_integration_tests(
    *,
    require_jwt: bool = True,
    require_fastapi: bool = True,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return True only when TEST_DATABASE_URL (never DATABASE_URL) and deps are present."""
    env = os.environ if environ is None else environ
    if not (env.get("TEST_DATABASE_URL") or "").strip():
        return False
    if require_jwt and not (env.get("JWT_SECRET_KEY") or "").strip():
        return False
    if importlib.util.find_spec("sqlalchemy") is None:
        return False
    if require_fastapi and importlib.util.find_spec("fastapi") is None:
        return False
    return True


def can_run_destructive_migration_tests(
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return True only when explicit opt-in, TEST_DATABASE_URL, SQLAlchemy, and Alembic are present."""
    env = os.environ if environ is None else environ
    gate_val = (env.get("ALLOW_DESTRUCTIVE_MIGRATION_TESTS") or "").strip().lower()
    if gate_val not in ALLOWED_TRUTHY_FLAGS:
        return False
    return (
        can_run_pg_integration_tests(
            require_jwt=False,
            require_fastapi=False,
            environ=env,
        )
        and importlib.util.find_spec("alembic") is not None
    )


def cleanup_test_workspaces_and_users(
    session_factory: Any,
    workspace_ids: Sequence[Any],
    user_ids: Sequence[Any] = (),
) -> None:
    """Delete test workspaces & users without bypassing trg_audit_events_immutable.

    Order:
    1. Delete Match rows first (matches.bank_line_id / ledger_entry_id use ON DELETE RESTRICT).
    2. Delete Workspace rows & commit (PostgreSQL ON DELETE CASCADE deletes audit_events,
       ai_suggestion_logs, reconciliation_runs, bank_lines, ledger_entries, statements,
       and workspace_memberships; trg_audit_events_immutable explicitly allows CASCADE
       once the parent workspace row is deleted).
    3. Delete User rows & commit (safe once statements & reconciliation_runs are removed).
    """
    ws_list = [wid for wid in workspace_ids if wid is not None]
    user_list = [uid for uid in user_ids if uid is not None]
    if not ws_list and not user_list:
        return

    from sqlalchemy import delete

    from app.models.reconciliation import Match, User, Workspace

    with session_factory() as db:
        validate_sqlalchemy_engine(db.get_bind(), os.environ)
        if ws_list:
            db.execute(delete(Match).where(Match.workspace_id.in_(ws_list)))
            db.flush()
            db.execute(delete(Workspace).where(Workspace.id.in_(ws_list)))
            db.commit()
        if user_list:
            db.execute(delete(User).where(User.id.in_(user_list)))
            db.commit()


# Install engine safety hook on import when app.db.base is importable (covers unittest runs).
install_engine_safety_hook()
