# ReconcileIQ Backend Integration Testing & Safety Guards

All PostgreSQL, FastAPI, Alembic, Redis, and Celery integration tests are isolated behind a **fail-closed** test database guard in `backend/tests/_db_guard.py` and `backend/tests/conftest.py`.

## Safety Requirements (Fail-Closed)

Integration tests refuse to run unless every condition below is satisfied:

1. **`TEST_DATABASE_URL` is mandatory** — tests never fall back to `DATABASE_URL`.
   - If `DATABASE_URL` is also set in the environment and differs from `TEST_DATABASE_URL`, execution aborts immediately.
2. **Explicit `ENVIRONMENT`** — must be one of `integration-test`, `test`, or `local-test`.
3. **PostgreSQL dialect only** — scheme must be `postgresql`, `postgresql+psycopg`, `postgresql+psycopg2`, or `postgresql+asyncpg` (SQLite/MySQL are rejected), and the instantiated SQLAlchemy engine's `dialect.name` must equal `"postgresql"`.
4. **Dedicated test database name** — database name must be lowercase alphanumeric/underscore ending in `_test` or `_integration_test` (e.g., `reconcileiq_test` or `reconcileiq_integration_test`).
5. **No production or staging targets** — database name, host, username, and query options must not contain `prod`, `production`, `staging`, `stage`, `live`, `canary`, `uat`, `prd`, or `stg`.
6. **Localhost only** — host must be `localhost`, `127.0.0.1`, or `::1`.
7. **Direct import protection** — `conftest.py` and `_db_guard.py` hook `app.db.base.get_engine` so even direct callers of `get_engine()`, `build_session_factory()`, or `app.db.base.get_db()` validate `TEST_DATABASE_URL` and `engine.url` before any DDL, DML, or migration runs.
8. **Redacted errors** — passwords are always masked (`***`) via `sanitize_database_url()` in errors and logs.

## Repeatable Test Database Lifecycle

All 10 PostgreSQL integration suites (`test_phase2_auth_security.py`, `test_phase2_integration.py`, `test_phase3_integration.py`, `test_phase4_integration.py`, `test_phase5_integration.py`, `test_phase6a_audit_integration.py`, `test_phase6a1_currency_integration.py`, `test_phase6b_reporting_integration.py`, `test_phase6d3_concurrency_integration.py`, and `test_phase6d3_pg_concurrency_and_celery.py`):

- Use unique per-test UUID-suffixed user emails and randomized SHA-256 CSV payloads / hashes, never falling back on `409 Conflict` login reuse.
- Track all created workspace IDs and user IDs and delete them inside `finally:` blocks using `cleanup_test_workspaces_and_users(session_factory, ws_ids, user_ids)`.
- Respect PostgreSQL `trg_audit_events_immutable` (migration `20261126_0007`) and `Match` `ON DELETE RESTRICT` foreign keys by deleting `Match` rows first, then deleting parent `Workspace` rows (which `ON DELETE CASCADE` to `audit_events`, `ai_suggestion_logs`, `reconciliation_runs`, `bank_lines`, `ledger_entries`, `statements`, and `workspace_memberships`), and finally deleting test `User` rows.

## Destructive Migration Tests

`test_alembic_0006_upgrade_downgrade_and_existing_workspace_default` in `backend/tests/test_phase5_integration.py` performs Alembic `downgrade` / `upgrade` operations and is guarded by `require_destructive_migration_db()`:

- Requires explicit opt-in `ALLOW_DESTRUCTIVE_MIGRATION_TESTS=1` (`true`/`yes` also accepted); otherwise the test is skipped in `can_run_destructive_migration_tests()` and `require_destructive_migration_db()` fails closed.
- Refuses to execute unless all `TEST_DATABASE_URL` + `ENVIRONMENT` + local PostgreSQL checks pass and `alembic.ini` / `app.core.config.get_settings().DATABASE_URL` / `engine.url` agree.
- Restores the schema to `head` and deletes the temporary test workspace row in `finally`, even if assertions fail mid-test.

## Explicitly Gated Disposable Test Database Reset Procedure (Manual Only)

Because every suite cleans up its own workspaces and users in `finally:`, routine runs against `reconcileiq_test` are repeatable without dropping the database. If an aborted run or schema experiment leaves stale state, reset **only** the disposable local `*_test` database after running the Python guard validation:

1. Verify `ENVIRONMENT=integration-test` and `TEST_DATABASE_URL` pass `validate_test_database_config()` (local host, PostgreSQL dialect, `*_test` suffix, no `DATABASE_URL` mismatch).
2. Confirm manually that the printed sanitized database name is strictly `reconcileiq_test` (never a production or shared database).
3. Terminate active connections to `reconcileiq_test`, drop and recreate `reconcileiq_test`, and re-apply `alembic upgrade head` strictly against `TEST_DATABASE_URL`.

## Local Execution Commands (Once Infrastructure & Packages Are Installed)

> **Compose Network Note:** By default, `infrastructure/docker-compose.yml` uses `expose:` (internal Docker bridge network only) for PostgreSQL (`5432`) and Redis (`6379`) rather than publishing host ports. If running bare-metal `pytest` / `alembic` directly from your host OS against Docker Compose's Postgres/Redis, either target local host PostgreSQL 16 + Redis 7 services on `127.0.0.1`, or start Postgres/Redis with an explicit local override mapping `127.0.0.1:5432:5432` and `127.0.0.1:6379:6379`. Replace `<POSTGRES_USER>` and `<POSTGRES_PASSWORD>` below with the values configured in your root `.env`.

### Linux / macOS (Bash)

```bash
# Ensure Postgres 16 + Redis 7 are reachable on 127.0.0.1:5432 and 127.0.0.1:6379,
# and verify `reconcileiq_test` exists inside PostgreSQL.
cd backend
export ENVIRONMENT=integration-test
export TEST_DATABASE_URL="postgresql+psycopg://<POSTGRES_USER>:<POSTGRES_PASSWORD>@127.0.0.1:5432/reconcileiq_test"
export JWT_SECRET_KEY="local-integration-test-jwt-secret-key"
export REDIS_URL="redis://127.0.0.1:6379/15"
export CELERY_BROKER_URL="redis://127.0.0.1:6379/15"
export CELERY_RESULT_BACKEND="redis://127.0.0.1:6379/14"

# 1. Apply migrations strictly to TEST_DATABASE_URL
DATABASE_URL="$TEST_DATABASE_URL" alembic upgrade head

# 2. Run DB-guard & pure-Python unit tests (works without live DB as well)
python3 -m unittest tests.test_phase6d3_test_db_guard tests.test_phase7_remediation

# 3. Run non-destructive PostgreSQL & Celery/Redis integration suites
# (excludes stale superseded tests/test_phase6d3_scale.py)
pytest -v --ignore=tests/test_phase6d3_scale.py

# 4. Run destructive migration upgrade/downgrade test only with explicit opt-in
ALLOW_DESTRUCTIVE_MIGRATION_TESTS=1 pytest -v tests/test_phase5_integration.py -k alembic_0006
```

### Windows PowerShell (Docker Compose + Local Venv)

```powershell
# From repo root: pass --env-file .env consistently (add a local compose override mapping
# 127.0.0.1:5432:5432 and 127.0.0.1:6379:6379 if running pytest bare-metal on host).
docker compose --env-file .env -f infrastructure/docker-compose.yml up -d postgres redis

# Verify PostgreSQL readiness and confirm the dedicated *_test database exists using container env vars
docker compose --env-file .env -f infrastructure/docker-compose.yml exec -T postgres sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
$dbExists = docker compose --env-file .env -f infrastructure/docker-compose.yml exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "SELECT 1 FROM pg_database WHERE datname = '\''reconcileiq_test'\'';"'
if ($dbExists.Trim() -ne "1") {
    docker compose --env-file .env -f infrastructure/docker-compose.yml exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE DATABASE reconcileiq_test;"'
}

# Set isolated integration-test environment matching your .env POSTGRES_USER/POSTGRES_PASSWORD
$env:ENVIRONMENT = "integration-test"
$env:TEST_DATABASE_URL = "postgresql+psycopg://<POSTGRES_USER>:<POSTGRES_PASSWORD>@127.0.0.1:5432/reconcileiq_test"
$env:JWT_SECRET_KEY = "local-integration-test-jwt-secret-key"
$env:REDIS_URL = "redis://127.0.0.1:6379/15"
$env:CELERY_BROKER_URL = "redis://127.0.0.1:6379/15"
$env:CELERY_RESULT_BACKEND = "redis://127.0.0.1:6379/14"

# Validate guard configuration before running migrations
python -c "import sys; sys.path.insert(0, 'backend'); from tests._db_guard import validate_test_database_config; cfg = validate_test_database_config(); print('Validated:', cfg.sanitized_url)"

# Apply Alembic migrations strictly to TEST_DATABASE_URL, then run suites
Push-Location backend
$env:DATABASE_URL = $env:TEST_DATABASE_URL
alembic upgrade head
pytest -v --ignore=tests/test_phase6d3_scale.py
Pop-Location
```
