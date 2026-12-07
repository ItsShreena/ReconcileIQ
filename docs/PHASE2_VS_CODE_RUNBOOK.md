# ReconcileIQ — Local VS Code & Docker Compose Runbook

This runbook covers running ReconcileIQ locally in VS Code using either the full Docker Compose stack or local Python/Node processes backed by PostgreSQL 16 and Redis 7.

## 1. Configure Environment Variables

Copy `.env.example` to `.env` at the repository root and set required local credentials (never commit `.env`):

```bash
cp .env.example .env
```

Minimum variables for Docker Compose (`infrastructure/docker-compose.yml`):
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`
- `DATABASE_URL="postgresql+psycopg://<POSTGRES_USER>:<POSTGRES_PASSWORD>@postgres:5432/<POSTGRES_DB>"`
- `JWT_SECRET_KEY` (`>= 32` random characters, e.g., `openssl rand -hex 32`)

For bare-metal local Uvicorn + Vite (outside the Nginx container), set `DATABASE_URL` to `@127.0.0.1:5432` and `VITE_API_BASE_URL="http://localhost:8000/api/v1"`. See [`docs/ENVIRONMENT_VARIABLES.md`](ENVIRONMENT_VARIABLES.md) for the complete reference.

## 2. Option A — Run the Full Stack with Docker Compose (Recommended)

```bash
docker compose --env-file .env -f infrastructure/docker-compose.yml up -d --build
```

- Access the app and proxied API at `http://127.0.0.1:3000`.
- Add `--profile monitoring` (after setting `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` in `.env`) to enable Prometheus (`127.0.0.1:9090`) and Grafana (`127.0.0.1:3001`).

## 3. Option B — Run FastAPI & Vite Bare-Metal (PostgreSQL + Redis via Compose)

> **Host Port Note:** `infrastructure/docker-compose.yml` uses `expose:` (internal bridge network) for `postgres` (`5432`) and `redis` (`6379`) by default. For bare-metal host dev, either run local Postgres 16 + Redis 7 services on `127.0.0.1` or use a local Compose override exposing `127.0.0.1:5432:5432` and `127.0.0.1:6379:6379`.

1. Install backend dependencies and apply Alembic migrations (loading root `.env` explicitly so `Settings` and `alembic` read your variables even when executed inside `backend/`):
   ```bash
   cd backend
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]" -c constraints.txt
   set -a && source ../.env && set +a
   alembic upgrade head
   ```
2. Run FastAPI, Celery worker, and Vite dev server in separate terminals (ensure root `.env` is sourced in the backend/worker shells):
   ```bash
   # Terminal 1 (Backend API)
   cd backend && set -a && source ../.env && set +a && uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

   # Terminal 2 (Celery Worker)
   cd backend && set -a && source ../.env && set +a && celery -A app.workers.celery_app worker --loglevel=info --concurrency=2

   # Terminal 3 (Frontend)
   npm ci && npm run dev
   ```

## 4. Run Tests

- Pure-Python & unit tests: `cd backend && pytest -v -rs --ignore=tests/test_phase6d3_scale.py`
- Frontend tests: `npm run lint && npx tsx --test src/services/*.test.ts`
- Live PostgreSQL 16 + Redis 7 integration tests: follow [`backend/tests/INTEGRATION_TESTING.md`](../backend/tests/INTEGRATION_TESTING.md) using `TEST_DATABASE_URL`.

## 5. Release Tagging, Staging/Production Deploy & Rollback

For SemVer release validation (`scripts/release/release_tool.py`), CI/CD workflow setup, pre-migration backups, and safe non-downgrading rollback (`scripts/deploy/*.sh`), see [`docs/DEPLOYMENT_AND_ROLLBACK_RUNBOOK.md`](DEPLOYMENT_AND_ROLLBACK_RUNBOOK.md).
