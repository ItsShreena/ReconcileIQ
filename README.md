# ReconcileIQ

**Every transaction. Accounted for.**

ReconcileIQ is a self-hosted financial reconciliation SaaS for matching bank statement lines against business ledger entries across multi-tenant workspaces, with deterministic reconciliation stages, advisory Gemini AI disambiguation, immutable audit logging, and formula-safe CSV reporting.

> **Current Status:** Application code, Docker Compose orchestration, self-hosted Prometheus/Grafana observability, and GitHub Actions CI/CD definitions are implemented in the repository. Live Docker container execution, PostgreSQL 16 + Redis 7 integration suites, and end-to-end runtime verification must be executed in a local or CI Docker environment (see [Known Limitations & Unverified Behavior](docs/CI_AND_SECURITY.md#known-limitations-and-unverified-runtime-behavior)). ReconcileIQ does **not** claim production readiness solely from static code or CI definitions.

---

## Architecture & Technology Stack

- **Frontend:** Vite 8 + React 19 + TypeScript + Tailwind CSS v4, served by unprivileged Nginx (`1.27-alpine`) on container port `8080` (`127.0.0.1:3000` on host).
- **Backend API:** FastAPI + Python 3.11 + SQLAlchemy 2.0 + Pydantic v2 + RapidFuzz + Uvicorn (`--workers 2`), internal port `8000` (proxied behind Nginx `/api/`).
- **Database & Migrations:** PostgreSQL 16 (`postgres:16-alpine`) + Alembic linear schema migrations (`0001` through `0007`), executed strictly by a dedicated one-off `migrate` container before `api` and `celery-worker` start.
- **Queue & Background Jobs:** Celery + Redis 7 (`redis:7-alpine`, append-only persistence), using Redis DB `15` for broker/revocation/rate-limiting and Redis DB `14` for Celery task results.
- **CSV Artifact Storage:** `LocalFilesystemImportStorage` persisting raw uploaded CSVs under tenant-isolated `workspaces/{workspace_id}/imports/...` directories on the shared Docker volume `local_imports` (`/var/lib/reconcileiq/imports`).
- **Stage 4 AI Disambiguation:** Server-side `google-genai` integration (`GEMINI_API_KEY` stays strictly server-side; AI suggestions remain advisory only and require human confirmation).
- **Optional Observability (`--profile monitoring`):** Self-hosted Prometheus (`127.0.0.1:9090`) and Grafana OSS (`127.0.0.1:3001`), disabled by default unless `--profile monitoring` is specified.
- **CI/CD, Release & Security Automation:** Free-tier GitHub Actions (`ubuntu-latest`) for CI (`.github/workflows/ci.yml`), versioned SemVer releases with CycloneDX SBOMs & SHA-256 artifacts (`.github/workflows/release.yml`), and gated self-hosted deployment/rollback (`.github/workflows/deploy.yml`).

No paid cloud services, AWS infrastructure, or Kubernetes cluster are required.

---

## Prerequisites

- **Docker Engine** with **Docker Compose v2** (`docker compose version`)
- **For bare-metal local dev / unit testing without Docker:**
  - Node.js `22+` and `npm`
  - Python `3.11+` (`python3 -m venv`)

---

## Local Environment Setup & `.env` Configuration

1. Copy the template to `.env` at the repository root (`.env` is ignored by Git and Docker build contexts):
   ```bash
   cp .env.example .env
   ```
2. Populate the required local values in `.env` (never commit `.env`):
   - `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` (e.g., `reconcileiq_user`, a strong password, `reconcileiq`)
   - `DATABASE_URL` pointing to the Compose `postgres` service using matching credentials:
     ```dotenv
     DATABASE_URL="postgresql+psycopg://<POSTGRES_USER>:<POSTGRES_PASSWORD>@postgres:5432/<POSTGRES_DB>"
     ```
   - `JWT_SECRET_KEY`: cryptographically random string (`>= 32` chars, e.g., `openssl rand -hex 32`)
   - **Optional:** `GEMINI_API_KEY` if testing Stage 4 AI-assisted disambiguation (when omitted, deterministic Stages 1–3, manual matching, reporting, and audit logs continue to work normally).
   - **Optional (only if using `--profile monitoring`):** `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD`.

See [`docs/ENVIRONMENT_VARIABLES.md`](docs/ENVIRONMENT_VARIABLES.md) for the complete reference of every environment variable, default, and secret boundary.

---

## Starting the Application (Docker Compose)

From the repository root, pass `--env-file .env` so Compose variable interpolation reads your root `.env`:

```bash
# Core stack (postgres, redis, migrate, api, celery-worker, frontend)
docker compose --env-file .env -f infrastructure/docker-compose.yml up -d --build
```

To include optional self-hosted Prometheus & Grafana (requires `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` in `.env`):

```bash
docker compose --env-file .env -f infrastructure/docker-compose.yml --profile monitoring up -d --build
```

Check service health:

```bash
docker compose --env-file .env -f infrastructure/docker-compose.yml ps
```

---

## How Migrations Are Run

- The `migrate` service (`reconcileiq-migrate`) depends on `postgres` (`condition: service_healthy`) and runs `alembic upgrade head` once before exiting (`restart: "no"`).
- `api` and `celery-worker` depend on `migrate` (`condition: service_completed_successfully`) and **never** run Alembic migrations concurrently on startup.
- To run migrations manually after pulling new revisions (see [`docs/DATABASE_MIGRATION_RUNBOOK.md`](docs/DATABASE_MIGRATION_RUNBOOK.md)):
  ```bash
  docker compose --env-file .env -f infrastructure/docker-compose.yml run --rm migrate
  ```
- Optional least-privilege DB role baseline (`reconcileiq_app`) is available in `infrastructure/postgres/roles_and_governance.sql` (requires manual DBA password replacement before execution).

---

## Accessing Frontend, API & Monitoring

- **Web Application (Nginx SPA + API Proxy):** `http://127.0.0.1:3000`
- **FastAPI via Nginx Reverse Proxy:** `http://127.0.0.1:3000/api/v1/health/live`, `http://127.0.0.1:3000/api/v1/health/ready`, and `http://127.0.0.1:3000/api/v1/version`
- **Public `/metrics` Blocked:** Nginx returns `404` on `/metrics`; Prometheus scrapes `api:8000/metrics` and `celery-worker:9100/metrics` exclusively over the internal `reconcileiq_net` bridge network.
- **Optional Grafana UI (`--profile monitoring`):** `http://127.0.0.1:3001` (loopback-only)
- **Optional Prometheus UI (`--profile monitoring`):** `http://127.0.0.1:9090` (loopback-only)

PostgreSQL (`5432`), Redis (`6379`), FastAPI (`8000`), and worker metrics (`9100`) are exposed internally only and are not bound to host ports by default.

---

## Running Tests

### Frontend Checks
```bash
npm ci
npm run lint
npx tsx --test src/services/*.test.ts
npm run build
```

### Backend Unit & Policy Suite (No PostgreSQL/Redis Required)
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]" -c constraints.txt

ruff check app tests/test_phase7_hardening_and_governance.py tests/test_phase73_observability.py tests/test_phase74_ci_and_security_hygiene.py tests/test_phase7_remediation.py tests/test_phase8_release_and_cd.py
mypy app
pytest -v -rs --ignore=tests/test_phase6d3_scale.py
```

### PostgreSQL 16 + Redis 7 Integration Tests
Integration suites are fail-closed behind `backend/tests/_db_guard.py` and require a dedicated `*_test` database via `TEST_DATABASE_URL` (never `DATABASE_URL`). Follow the full safety rules and commands in [`backend/tests/INTEGRATION_TESTING.md`](backend/tests/INTEGRATION_TESTING.md).

---

## Stopping & Restarting Services

```bash
# Graceful stop (preserves all named volumes and persistent data)
docker compose --env-file .env -f infrastructure/docker-compose.yml --profile monitoring down

# Restart existing stack
docker compose --env-file .env -f infrastructure/docker-compose.yml up -d
```

> **Warning:** Never pass `-v` (`down -v`) unless you intend to permanently destroy PostgreSQL data, Redis AOF state, uploaded CSV files, and Grafana/Prometheus history.

---

## Persistent Data Storage

Docker Compose stores all durable state in named volumes:
- `postgres_data` (`/var/lib/postgresql/data`): Users, workspaces, memberships, statements, bank lines, ledger entries, matches, AI logs, and immutable `audit_events`.
- `redis_data` (`/data`): Redis 7 AOF persistence (`--appendonly yes`) for Celery queues, rate-limit counters, and revoked JWT `jti` entries.
- `local_imports` (`/var/lib/reconcileiq/imports`): Shared between `api` and `celery-worker` for tenant-isolated raw CSV archival (`LocalFilesystemImportStorage`).
- `prometheus_data` (`/prometheus`) & `grafana_data` (`/var/lib/grafana`): Optional 15-day metrics TSDB and Grafana state when `--profile monitoring` is enabled.

---

## Companion Documentation

- [`docs/ENVIRONMENT_VARIABLES.md`](docs/ENVIRONMENT_VARIABLES.md) — Complete environment variable & secret reference
- [`docs/DEPLOYMENT_AND_ROLLBACK_RUNBOOK.md`](docs/DEPLOYMENT_AND_ROLLBACK_RUNBOOK.md) — SemVer release packaging, gated self-hosted deploy, pre-migration backups & safe rollback
- [`docs/CI_AND_SECURITY.md`](docs/CI_AND_SECURITY.md) — GitHub Actions CI/CD, Dependabot, security scanners, local CSV storage/backups & known limitations
- [`docs/OBSERVABILITY_GUIDE.md`](docs/OBSERVABILITY_GUIDE.md) — Self-hosted Prometheus & Grafana setup, metrics & alerts
- [`backend/tests/INTEGRATION_TESTING.md`](backend/tests/INTEGRATION_TESTING.md) — Fail-closed `TEST_DATABASE_URL` guard and integration test runbook
- [`docs/DATABASE_MIGRATION_RUNBOOK.md`](docs/DATABASE_MIGRATION_RUNBOOK.md) — Alembic migration safety and pre-migration backups
- [`docs/BACKUP_RESTORE_RUNBOOK.md`](docs/BACKUP_RESTORE_RUNBOOK.md) — PostgreSQL and local CSV volume backup/restore procedures
- [`docs/DATA_GOVERNANCE_AND_SECURITY.md`](docs/DATA_GOVERNANCE_AND_SECURITY.md) — Tenant isolation, audit immutability, CSV safety & Gemini minimization
- [`docs/SECURITY_CHECKLIST.md`](docs/SECURITY_CHECKLIST.md) — Security controls & pending live verification checklist
- [`docs/PHASE2_VS_CODE_RUNBOOK.md`](docs/PHASE2_VS_CODE_RUNBOOK.md) — Bare-metal VS Code & Docker quickstart
- [`docs/UAT_E2E_TEST_PLAN.md`](docs/UAT_E2E_TEST_PLAN.md) — End-to-end acceptance plan for local Compose runtime
- [`docs/LAUNCH_READINESS_REPORT.md`](docs/LAUNCH_READINESS_REPORT.md) — Honest verification status and gating summary
