# ReconcileIQ Self-Hosted Observability Guide (Phase 7.3)

ReconcileIQ uses a zero-cost, self-hosted observability stack built on **Prometheus** and **Grafana OSS**, activated opt-in via the Docker Compose `monitoring` profile.

## Architecture Overview

- **FastAPI API (`/metrics`)**: Exposes `reconcileiq_*` metrics internally on port `8000` (`api:8000/metrics`).
- **Celery Worker (`/metrics`)**: Starts an internal HTTP metrics server on port `9100` (`celery-worker:9100/metrics`) when `ENABLE_WORKER_METRICS_SERVER=true`.
- **Multiprocess Aggregation**: Both `api` (`--workers 2`) and `celery-worker` (`--concurrency=2`) set `PROMETHEUS_MULTIPROC_DIR` (`/tmp/prometheus_multiproc` and `/tmp/prometheus_multiproc_worker`) and wipe stale shard files at container startup so metrics are aggregated accurately across worker processes without double-counting.
- **Nginx Reverse Proxy Isolation**: The frontend reverse proxy explicitly blocks external requests to `= /metrics` with HTTP `404` before proxying `/api/` traffic.
- **Local-Only Bindings**: Prometheus (`127.0.0.1:9090`) and Grafana (`127.0.0.1:3001`) bind to loopback only and never expose unauthenticated metrics endpoints to `0.0.0.0`.

## Implemented Metrics

| Metric Name | Type | Labels (Bounded) | Purpose |
| --- | --- | --- | --- |
| `reconcileiq_http_requests_total` | Counter | `method`, `route`, `status_code` | Total API requests grouped by matched FastAPI route template |
| `reconcileiq_http_request_duration_seconds` | Histogram | `method`, `route` | API request latency distribution |
| `reconcileiq_http_requests_in_progress` | Gauge | `method` | Currently active in-flight HTTP requests |
| `reconcileiq_reconciliation_runs_total` | Counter | `stage_group`, `status` | Reconciliation pipeline runs (`deterministic` / `ai_stage4`, `completed` / `failed`) |
| `reconcileiq_reconciliation_run_duration_seconds` | Histogram | `stage_group`, `status` | Execution time per reconciliation stage group |
| `reconcileiq_matching_decisions_total` | Counter | `match_stage`, `outcome` | Outcomes by matching stage (`stage_1_exact`..`stage_4_ai`, `manual`) |
| `reconcileiq_imports_total` | Counter | `source_type`, `outcome` | CSV imports (`bank_statement` / `ledger`, `completed` / `failed`) |
| `reconcileiq_import_duration_seconds` | Histogram | `source_type`, `outcome` | End-to-end CSV upload, ingestion, and local storage duration |
| `reconcileiq_import_failures_total` | Counter | `source_type`, `error_category` | Import failures categorized cleanly (size, extension, validation, duplicate, storage) |
| `reconcileiq_celery_tasks_started_total` | Counter | `task_name` | Celery tasks started |
| `reconcileiq_celery_tasks_total` | Counter | `task_name`, `outcome` | Celery tasks finished (`succeeded`, `failed`, `retried`, `duplicate_skipped`) |
| `reconcileiq_celery_task_duration_seconds` | Histogram | `task_name`, `outcome` | Celery task execution duration |
| `reconcileiq_celery_tasks_in_progress` | Gauge | `task_name` | Celery tasks currently executing |
| `reconcileiq_readiness_probes_total` | Counter | `component`, `outcome` | Database and Redis `/health/ready` check results |
| `reconcileiq_readiness_probe_latency_seconds` | Histogram | `component` | Database and Redis probe round-trip latency |

### Cardinality & Financial Privacy Rules
All metric labels are strictly bounded to finite enums or FastAPI route templates (e.g., `/api/v1/imports/{statement_id}`). Metrics never contain workspace IDs, user IDs, emails, uploaded filenames, monetary amounts, descriptions, or raw URLs.

## Running with the Monitoring Stack

1. Ensure `.env` defines your normal database/JWT settings plus Grafana admin credentials (no defaults are hardcoded):
   ```dotenv
   METRICS_ENABLED="true"
   GRAFANA_ADMIN_USER="your-local-admin"
   GRAFANA_ADMIN_PASSWORD="your-strong-local-password"
   ```
2. Start ReconcileIQ with the monitoring profile enabled:
   ```bash
   docker compose --env-file .env -f infrastructure/docker-compose.yml --profile monitoring up -d --build
   ```
3. To run ReconcileIQ normally without Prometheus or Grafana:
   ```bash
   docker compose --env-file .env -f infrastructure/docker-compose.yml up -d --build
   ```

## Accessing Prometheus & Grafana Locally

- **Grafana UI**: `http://127.0.0.1:3001` (sign in with `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD`; anonymous access and sign-ups are disabled).
- **Pre-provisioned Dashboard**: Open **Dashboards -> ReconcileIQ -> ReconcileIQ Overview** (`reconcileiq-overview`).
- **Prometheus UI (localhost only)**: `http://127.0.0.1:9090` -> **Status -> Targets** (verify `reconcileiq-api` and `reconcileiq-worker` are `UP`) and **Alerts** (`infrastructure/monitoring/prometheus/alert_rules.yml`).

## Disabling Metrics

Set `METRICS_ENABLED="false"` in `.env` and restart `api` and `celery-worker`. All instrumentation helpers become no-ops and `GET /metrics` returns HTTP `404`.
