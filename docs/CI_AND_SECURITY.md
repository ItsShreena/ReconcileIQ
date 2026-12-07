# ReconcileIQ CI/CD, Security Automation, Local Storage & Limitations

## 1. GitHub Actions CI Workflow (`.github/workflows/ci.yml`)

- **Triggers:** `pull_request` to `main`, `push` to `main`, and manual `workflow_dispatch`.
- **Cost & Privileges:** Runs exclusively on standard free-allowance `ubuntu-latest` hosted runners with `permissions: { contents: read }`. No cloud credentials, no registry push (`push: false`), no deployment jobs, and no `|| true` / `continue-on-error: true` error masking.
- **Supply-Chain Pinning:** All third-party actions (`actions/checkout`, `actions/setup-node`, `actions/setup-python`, `actions/upload-artifact`, `docker/setup-buildx-action`, `docker/build-push-action`, `aquasecurity/trivy-action`) are pinned to reviewed 40-character commit SHAs.
- **Jobs:**
  1. **`frontend`**: Runs `npm ci`, `npm run lint` (`tsc --noEmit`), `npx tsx --test src/services/*.test.ts`, and `npm run build`.
  2. **`backend`**: Installs `backend` with `[dev]` constrained by `backend/constraints.txt` (enforcing `passlib==1.7.4` + `bcrypt==4.0.1`), runs `ruff check` on `app` and Phase 7/8 test modules, `mypy app`, `alembic heads && alembic branches`, verifies `_db_guard.can_run_pg_integration_tests()` fails closed without `TEST_DATABASE_URL`, runs `pytest -v -rs --ignore=tests/test_phase6d3_scale.py --junitxml=junit-unit.xml`, and uploads the JUnit artifact.
  3. **`security`**: Checks out full git history (`fetch-depth: 0`) and runs:
     - `npm audit --audit-level=high`
     - `pip-audit --skip-editable` (installed against `backend/constraints.txt`)
     - **OSS Gitleaks CLI (`v8.30.1`)** downloaded with `sha256sum --check` checksum verification (`gitleaks git --redact --no-banner` and `gitleaks dir . --redact --no-banner`) — no paid `GITLEAKS_LICENSE` required
     - **Trivy filesystem scan** (`vuln,misconfig,secret`, severity `CRITICAL,HIGH`, `ignore-unfixed: true`, `exit-code: "1"`)
  4. **`containers`**: Validates `infrastructure/docker-compose.yml` (base and `--profile monitoring` via `config -q` with CI-only dummy placeholder env vars), builds local-only images `reconcileiq-backend:ci-local` and `reconcileiq-frontend:ci-local`, and scans both images with Trivy (`CRITICAL,HIGH`, `ignore-unfixed: true`, `exit-code: "1"`).

### CI Workflow Limitations
- `ci.yml` executes pure-Python unit/policy tests; PostgreSQL 16 and Redis 7 integration tests skip honestly because no live PostgreSQL/Redis services or `TEST_DATABASE_URL` are provisioned in ordinary CI.
- `tests/test_phase6d3_scale.py` is explicitly excluded (`--ignore=tests/test_phase6d3_scale.py`) because it is an obsolete pre-refactor file superseded by `tests/test_phase6d2_benchmark.py` and `tests/test_phase6d3_scale_and_telemetry.py` (which cover all benchmark and scale telemetry checks).
- Stage 4 live Gemini API calls are not executed in CI (deterministic mock protocols test Stage 4 validation, allowlists, and conflict downgrades).

---

## 2. Continuous Delivery & Self-Hosted Deployment (`.github/workflows/release.yml`, `.github/workflows/deploy.yml`)

- **Release Workflow (`release.yml`):** Triggered only by SemVer tags (`vX.Y.Z[-prerelease]`) or explicit `workflow_dispatch` (never `pull_request`). Validates manifest version parity (`VERSION`, `package.json`, `backend/pyproject.toml`), confirms passing `ci.yml` on the exact commit SHA, builds versioned frontend/backend packages + Trivy-scanned Docker images (`reconcileiq-backend:<version>`, `reconcileiq-frontend:<version>`), generates CycloneDX 1.5 SBOMs and `SHA256SUMS.txt`, exports a zero-cost compressed image archive as a workflow artifact (`actions/upload-artifact`), publishes a GitHub Release, and enforces a `production` Environment manual approval gate.
- **Deployment & Rollback Workflow (`deploy.yml`):** Manual `workflow_dispatch` only. Verifies the referenced `release.yml` run succeeded and did not originate from a PR, targets GitHub Environment `staging` or `production` on a dedicated `[self-hosted, linux]` runner, validates `.env` fail-closed via `scripts/deploy/validate_env.py`, takes a verified `pg_dump` backup before running `migrate`, deploys via `infrastructure/docker-compose.yml`, runs HTTP smoke checks (`scripts/deploy/smoke_test.sh`), and supports safe non-downgrading rollback (`scripts/deploy/rollback.sh`) plus explicit confirmation-gated DB backup restore (`scripts/deploy/restore_db_backup.sh`).
- See [`docs/DEPLOYMENT_AND_ROLLBACK_RUNBOOK.md`](DEPLOYMENT_AND_ROLLBACK_RUNBOOK.md) for full setup and recovery steps.

---

## 3. Dependabot (`.github/dependabot.yml`)

- Runs weekly on Mondays at `06:00 UTC` with `open-pull-requests-limit: 5` across:
  - `npm` (`/`)
  - `pip` (`/backend`)
  - `github-actions` (`/`)
- Pull requests require manual review and passing CI checks (auto-merge is intentionally disabled).

---

## 4. Local CSV Storage & Backup Considerations

- Raw CSV uploads are validated for `.csv` extension, allowed MIME types, `MAX_CSV_UPLOAD_BYTES` (`10 MB`), and normalized via `sanitize_upload_filename()`.
- `LocalFilesystemImportStorage` (`backend/app/services/storage.py`) stores files under:
  ```text
  /var/lib/reconcileiq/imports/workspaces/<workspace_id>/imports/<source_type>/<YYYY>/<MM>/<sha256_16>_<filename>
  ```
- **Security Controls:** Path traversal rejection, NUL/backslash rejection, symlink component rejection across the full resolved path, atomic write (`NamedTemporaryFile` + `fsync` + `chmod 0640` + `os.replace`), and post-write + pre-download SHA-256 integrity checks.
- **Shared Volume:** Both `api` and `celery-worker` mount the same Docker named volume (`local_imports:/var/lib/reconcileiq/imports`) as non-root user `reconcileiq` (`uid 10001`).
- **Authorized Downloads:** `GET /api/v1/imports/{statement_id}/download` enforces `require_workspace_roles(OWNER, ACCOUNTANT, REVIEWER)` (`viewer` receives `403`).
- **Backup & Retention:** Local volumes do not replicate automatically across hosts. Back up `postgres_data` and `local_imports` together per [`docs/BACKUP_RESTORE_RUNBOOK.md`](BACKUP_RESTORE_RUNBOOK.md) and enforce archival lifecycle externally according to `IMPORT_RETENTION_DAYS` (`2555` days default policy metadata).

---

## 5. Known Limitations & Unverified Runtime Behavior

- **Live Container Stack & Networking:** Requires local Docker Engine (`docker compose`) to verify live inter-container startup (`postgres` -> `migrate` -> `api`/`celery-worker` -> `frontend` -> optional `prometheus`/`grafana`).
- **Live GitHub Actions Release & Self-Hosted Deployment:** `release.yml` and `deploy.yml` require a real GitHub repository, configured GitHub Environments (`staging`, `production`), `vars.RECONCILEIQ_DEPLOY_DIR`, and a registered `[self-hosted, linux]` runner to execute live.
- **PostgreSQL 16 + Redis 7 Integration Tests:** Must be verified against an isolated local `*_test` database per [`backend/tests/INTEGRATION_TESTING.md`](../backend/tests/INTEGRATION_TESTING.md).
- **Stage 4 Live Gemini Requests:** Requires a real server-side `GEMINI_API_KEY`; sandbox and CI runs verify deterministic prompt building, schema validation, and mock disambiguation only.
- **Host Reverse Proxy / Public TLS:** Docker Compose binds Nginx (`127.0.0.1:3000`), Prometheus (`127.0.0.1:9090`), and Grafana (`127.0.0.1:3001`) to loopback only. Any external/LAN exposure requires placing a TLS-terminating reverse proxy (e.g., Caddy or Nginx with valid certificates) in front of `127.0.0.1:3000` and updating `CORS_ORIGINS` / `TRUSTED_HOSTS` accordingly.
