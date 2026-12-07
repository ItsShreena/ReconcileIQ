# ReconcileIQ Environment Variable Reference

This document is the single authoritative reference for every environment variable consumed by ReconcileIQ across the FastAPI backend, Celery workers, Vite frontend, Dockerfiles, Docker Compose, optional Prometheus/Grafana monitoring, GitHub Actions CI, and integration tests.

## Core Security Rules

1. `.env` is excluded by `.gitignore`, `.dockerignore`, and `backend/.dockerignore` — never commit `.env`.
2. `.env.example` contains empty (`""`) placeholders for all secret values and safe local defaults for non-secret flags.
3. In deployed environments (`ENVIRONMENT` in `production`, `prod`, `staging`, `stage`), `validate_startup_configuration()` in `backend/app/core/config.py` fails closed if `DATABASE_URL`, `REDIS_URL`, `CELERY_BROKER_URL`, `STORAGE_BACKEND="local_filesystem"` (rejecting ephemeral `local_memory`), or a strong (`>= 32` chars, non-placeholder) `JWT_SECRET_KEY` is missing.
4. `VITE_*` variables are embedded into static browser JavaScript at Vite build time (`Dockerfile`, `npm run build`). **Never place API keys, passwords, or secrets in `VITE_*` variables.**
5. Grafana admin variables (`GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD`) are required **only** when starting `--profile monitoring` and never block standard application startup.

---

## 1. Backend Application & Worker Variables (`backend/app/core/config.py`)

| Variable | Consumed By | Requirement | Safe Default / Local Value | Secret? | Example Placeholder |
| --- | --- | --- | --- | --- | --- |
| `APP_NAME` | FastAPI (`app/main.py`) | Optional | `"ReconcileIQ API"` | No | `"ReconcileIQ API"` |
| `APP_VERSION` | FastAPI (`config.py`, `main.py`, `/api/v1/health`, `/api/v1/version`), `backend/Dockerfile` | Optional (synced with `VERSION`) | `"0.3.0"` | No | `"0.3.0"` |
| `GIT_SHA` | FastAPI (`config.py`, `/api/v1/health`, `/api/v1/version`), `backend/Dockerfile` | Optional (set by CI/CD builds) | `"unknown"` | No | `"unknown"` |
| `BUILD_DATE` | FastAPI (`config.py`, `/api/v1/health`, `/api/v1/version`), `backend/Dockerfile` | Optional (UTC ISO-8601 build time) | `"unknown"` | No | `"unknown"` |
| `API_V1_PREFIX` | FastAPI (`app/main.py`) | Optional | `"/api/v1"` | No | `"/api/v1"` |
| `ENVIRONMENT` | FastAPI (`config.py`, `main.py`, `router.py`) | Optional (`development` locally; required `staging`/`production` in deployed mode) | `"phase-1-unconfigured"` (in code); `"development"` in `.env.example` | No | `"development"` |
| `CORS_ORIGINS` | FastAPI (`config.py`, `core/cors.py`, `main.py`) | Optional (must not be `*` with credentials) | `"http://localhost:3000,http://127.0.0.1:3000"` | No | `"http://localhost:3000,http://127.0.0.1:3000"` |
| `TRUSTED_HOSTS` | FastAPI `TrustedHostMiddleware` (`main.py`), Compose `api` | Optional (include `api` so internal Prometheus scrapes pass host validation) | `"localhost,127.0.0.1,frontend,api,testserver"` | No | `"localhost,127.0.0.1,frontend,api,testserver"` |
| `TRUSTED_PROXY_CIDRS` | Rate-limit client IP extraction (`core/rate_limit.py`) | Optional (comma-separated CIDRs permitted to supply `X-Forwarded-For` / `X-Real-IP`) | `"127.0.0.1/32,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"` | No | `"127.0.0.1/32,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"` |
| `LOG_LEVEL` | API & Celery logging (`main.py`, `celery_app.py`) | Optional | `"INFO"` | No | `"INFO"` |
| `LOG_JSON` | API & Celery logging (`main.py`, `celery_app.py`) | Optional | `"true"` | No | `"true"` |
| `DATABASE_URL` | SQLAlchemy (`db/base.py`), Alembic (`alembic/env.py`), Compose `migrate`/`api`/`celery-worker` | **Required** for backend & migrations | None (unset by default) | **Yes** (contains DB password) | `"postgresql+psycopg://<user>:<password>@postgres:5432/<db>"` |
| `DB_POOL_SIZE` | SQLAlchemy (`db/base.py`) | Optional | `"10"` | No | `"10"` |
| `DB_MAX_OVERFLOW` | SQLAlchemy (`db/base.py`) | Optional | `"20"` | No | `"20"` |
| `DB_POOL_TIMEOUT` | SQLAlchemy (`db/base.py`) | Optional | `"30"` | No | `"30"` |
| `DB_POOL_RECYCLE` | SQLAlchemy (`db/base.py`) | Optional | `"1800"` | No | `"1800"` |
| `DB_SSL_MODE` | SQLAlchemy (`db/base.py`) | Optional (recommended `require`/`verify-full` for remote PG) | Unset (`None`) | No | `""` (local Docker) / `"require"` (remote TLS) |
| `DB_SSL_ROOT_CERT` | SQLAlchemy (`db/base.py`) | Optional | Unset (`None`) | No | `""` |
| `REDIS_URL` | Token revocation, rate limiter, readiness probe, worker health (`redis://redis:6379/15` in Compose) | **Required** for Compose / deployed envs | Compose default: `"redis://redis:6379/15"` | Conditional (if Redis `AUTH` configured) | `"redis://redis:6379/15"` |
| `CELERY_BROKER_URL` | Celery broker (`workers/celery_app.py`), Compose `api`/`celery-worker` | **Required** for async reconciliation runs | Compose default: `"redis://redis:6379/15"` | Conditional (if Redis `AUTH` configured) | `"redis://redis:6379/15"` |
| `CELERY_RESULT_BACKEND` | Celery result backend (`workers/celery_app.py`) | Optional (falls back to `REDIS_URL`; Compose uses DB `14`) | Compose default: `"redis://redis:6379/14"` | Conditional (if Redis `AUTH` configured) | `"redis://redis:6379/14"` |
| `REDIS_SOCKET_TIMEOUT_SECONDS` | Redis clients & Celery transport options | Optional | `"5.0"` | No | `"5.0"` |
| `REDIS_MAX_CONNECTIONS` | Shared Redis connection pool (`core/redis_client.py`) | Optional | `"20"` | No | `"20"` |
| `JWT_SECRET_KEY` | JWT signing/verification (`core/security.py`), Compose `api`/`celery-worker` | **Required** for auth & Compose startup (`>= 32` chars in deployed envs) | None (unset by default) | **Yes** | `""` in `.env.example` (generate locally with `openssl rand -hex 32`) |
| `JWT_ALGORITHM` | JWT (`core/security.py`) | Optional | `"HS256"` | No | `"HS256"` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | JWT (`core/security.py`, `config.py`) | Optional (`5..120` recommended) | `"30"` | No | `"30"` |
| `REFRESH_TOKEN_EXPIRE_DAYS` | JWT (`core/security.py`) | Optional | `"7"` | No | `"7"` |
| `RATE_LIMIT_ENABLED` | Auth/AI rate limiter (`core/rate_limit.py`) | Optional | `"true"` | No | `"true"` |
| `RATE_LIMIT_AUTH_PER_MINUTE` | Auth endpoint limit (`core/rate_limit.py`) | Optional | `"60"` | No | `"60"` |
| `RATE_LIMIT_AI_PER_MINUTE` | AI endpoint limit (`core/rate_limit.py`) | Optional | `"10"` | No | `"10"` |
| `RATE_LIMIT_FAIL_OPEN` | Limiter behavior on Redis outage (`core/rate_limit.py`) | Optional (`false` fails closed in deployed mode) | `"false"` | No | `"false"` |
| `MAX_CSV_UPLOAD_BYTES` | CSV upload check (`api/v1/imports.py`) | Optional (`10 MB`) | `"10485760"` | No | `"10485760"` |
| `MAX_REQUEST_BODY_BYTES` | HTTP body cap middleware (`main.py`, matches Nginx `12m`) | Optional (`12 MB`) | `"12582912"` | No | `"12582912"` |
| `STORAGE_BACKEND` | CSV import archive (`services/storage.py`) | Optional locally; **must** be `local_filesystem` in deployed environments (`local_memory` is rejected) | `"local_filesystem"` in `.env.example` & Compose | No | `"local_filesystem"` |
| `LOCAL_STORAGE_PATH` | `LocalFilesystemImportStorage` (`services/storage.py`) | Conditional (required when `STORAGE_BACKEND=local_filesystem`) | `"./data/imports"` locally; `"/var/lib/reconcileiq/imports"` hardcoded in Compose & `backend/Dockerfile` | No | `"./data/imports"` |
| `IMPORT_RETENTION_DAYS` | Retention policy metadata (`config.py`) | Optional (~7 years) | `"2555"` | No | `"2555"` |
| `GEMINI_API_KEY` | Stage 4 Gemini client (`services/gemini_client.py`) | Conditional (required only for Stage 4 AI disambiguation; deterministic stages run without it) | None (unset by default) | **Yes** | `""` in `.env.example` |
| `GEMINI_MODEL` | `services/gemini_client.py`, `api/v1/reconciliations.py`, `workers/tasks.py` | Optional (`models/` prefix stripped; deprecated models warn on startup and return `503` on Stage 4 AI calls) | `"gemini-4-hydrogen"` | No | `"gemini-4-hydrogen"` |
| `GEMINI_TIMEOUT_SECONDS` | `services/gemini_client.py` | Optional | `"20"` | No | `"20"` |
| `GEMINI_MAX_RETRIES` | `config.py` / Gemini retry budget | Optional | `"3"` | No | `"3"` |
| `GEMINI_MAX_REQUESTS_PER_RUN` | Stage 4 per-run cap (`ai_reconciliation_service.py`, `1..1000`) | Optional | `"100"` | No | `"100"` |
| `AI_PROMPT_VERSION` | Stage 4 `AISuggestionLog` provenance | Optional | `"reconcileiq-stage4-v1"` | No | `"reconcileiq-stage4-v1"` |
| `AI_SUGGESTED_THRESHOLD` | Stage 4 confidence threshold metadata | Optional | `"85.00"` | No | `"85.00"` |
| `AI_REVIEW_THRESHOLD` | Stage 4 confidence threshold metadata | Optional | `"60.00"` | No | `"60.00"` |

---

## 2. Observability & Worker Runtime Variables

| Variable | Consumed By | Requirement | Safe Default / Local Value | Secret? | Example Placeholder |
| --- | --- | --- | --- | --- | --- |
| `METRICS_ENABLED` | `app/core/metrics.py`, `config.py`, Compose `api`/`celery-worker` | Optional (`false` disables `/metrics` -> HTTP `404`) | `"true"` | No | `"true"` |
| `WORKER_METRICS_PORT` | `app/workers/celery_app.py`, `config.py` | Optional | `"9100"` | No | `"9100"` |
| `ENABLE_WORKER_METRICS_SERVER` | `app/workers/celery_app.py`, Compose `celery-worker` | Optional (enables worker HTTP `/metrics` thread) | `"true"` in Compose; unset outside Compose | No | `"true"` |
| `PROMETHEUS_MULTIPROC_DIR` | `app/core/metrics.py` & `prometheus_client.multiprocess` | Optional (set by Compose on `api` and `celery-worker` to separate `/tmp` dirs) | `"/tmp/prometheus_multiproc"` (`api`), `"/tmp/prometheus_multiproc_worker"` (`celery-worker`) | No | `"/tmp/prometheus_multiproc"` |

---

## 3. Docker Compose Infrastructure & Optional Monitoring Variables

| Variable | Consumed By | Requirement | Safe Default / Local Value | Secret? | Example Placeholder |
| --- | --- | --- | --- | --- | --- |
| `POSTGRES_USER` | Compose `postgres` service | **Required** by Compose | None | No (username) | `""` in `.env.example` (e.g., `"reconcileiq_user"`) |
| `POSTGRES_PASSWORD` | Compose `postgres` service | **Required** by Compose | None | **Yes** | `""` in `.env.example` |
| `POSTGRES_DB` | Compose `postgres` service | **Required** by Compose | None | No | `""` in `.env.example` (e.g., `"reconcileiq"`) |
| `RECONCILEIQ_IMAGE_TAG` | Compose (`migrate`, `api`, `celery-worker`, `frontend`), `scripts/deploy/*.sh` | Optional locally; set to SemVer release version during CD deploy/rollback | `"local"` | No | `"local"` |
| `GRAFANA_ADMIN_USER` | Compose `grafana` (`--profile monitoring` only) -> maps to `GF_SECURITY_ADMIN_USER` | Conditional (required **only** when starting `--profile monitoring`) | None | No | `""` in `.env.example` |
| `GRAFANA_ADMIN_PASSWORD` | Compose `grafana` (`--profile monitoring` only) -> maps to `GF_SECURITY_ADMIN_PASSWORD` | Conditional (required **only** when starting `--profile monitoring`) | None | **Yes** | `""` in `.env.example` |

Compose also sets fixed internal Grafana container hardening variables (`GF_AUTH_ANONYMOUS_ENABLED="false"`, `GF_USERS_ALLOW_SIGN_UP="false"`, `GF_SERVER_ROOT_URL="http://127.0.0.1:3001"`).
GitHub Environments (`staging`, `production`) also configure non-secret variable `RECONCILEIQ_DEPLOY_DIR` for `.github/workflows/deploy.yml` pointing to the host directory containing `.env`, `.deploy_state/`, `releases/`, and `backups/`.

---

## 4. Frontend & Dev Server Variables (`src/`, `Dockerfile`, `vite.config.ts`)

| Variable | Consumed By | Requirement | Safe Default / Local Value | Secret? | Example Placeholder |
| --- | --- | --- | --- | --- | --- |
| `VITE_API_BASE_URL` | `src/services/apiClient.ts`, `Dockerfile` build arg | Optional (unset in preview; `/api/v1` in Compose Nginx build; `http://localhost:8000/api/v1` for bare-metal dev) | Unset in `.env.example`; `"/api/v1"` in `Dockerfile` & Compose | **NO (Never put secrets here)** | `""` |
| `VITE_APP_VERSION` | `src/services/apiClient.ts` (`getBuildMetadata()`), `Dockerfile` build arg | Optional (embedded at Vite build time) | `"0.3.0"` | **NO** | `"0.3.0"` |
| `VITE_GIT_SHA` | `src/services/apiClient.ts` (`getBuildMetadata()`), `Dockerfile` build arg | Optional (embedded at Vite build time) | `"unknown"` | **NO** | `"unknown"` |
| `VITE_BUILD_DATE` | `src/services/apiClient.ts` (`getBuildMetadata()`), `Dockerfile` build arg | Optional (embedded at Vite build time) | `"unknown"` | **NO** | `"unknown"` |
| `DISABLE_HMR` | `vite.config.ts` | Optional (dev server watcher/HMR control in AI Studio) | Unset | No | `""` |

---

## 5. Integration Test-Only Variables (`backend/tests/_db_guard.py`)

| Variable | Consumed By | Requirement | Safe Default / Local Value | Secret? | Example Placeholder |
| --- | --- | --- | --- | --- | --- |
| `TEST_DATABASE_URL` | `backend/tests/_db_guard.py`, `conftest.py` | **Required** only when running live PostgreSQL integration tests; must target `localhost`/`127.0.0.1`/`::1` and end in `_test` or `_integration_test` | Unset (fail-closed) | **Yes** (test DB URL) | `"postgresql+psycopg://postgres:<pw>@127.0.0.1:5432/reconcileiq_test"` |
| `ALLOW_DESTRUCTIVE_MIGRATION_TESTS` | `backend/tests/_db_guard.py`, `test_phase5_integration.py` | Optional explicit opt-in (`1`/`true`/`yes`) for Alembic downgrade/upgrade test | Unset (skipped by default) | No | `"1"` (explicit run only) |

---

## 6. Removed Obsolete Variables

Removed from `.env.example` and documentation after confirming zero active references in application code, Dockerfiles, Compose, or CI:
- `AWS_REGION` (removed with Phase 7.1 AWS/S3 removal)
- `AWS_S3_IMPORTS_BUCKET` (removed with Phase 7.1 AWS/S3 removal)
- `AWS_S3_KMS_KEY_ID` (removed with Phase 7.1 AWS/S3 removal)
- `AWS_S3_PRESIGN_EXPIRY_SECONDS` (removed with Phase 7.1 AWS/S3 removal)
- `APP_URL` (unused template placeholder with zero references in backend or frontend code)
