# ReconcileIQ Release, Deployment & Rollback Runbook (Phase 8)

This runbook documents ReconcileIQ's zero-cost release management, artifact packaging, gated self-hosted deployment, and safe rollback procedures built on GitHub Actions, Docker Compose, PostgreSQL 16, Redis 7, and local persistent volumes.

> **Important Honesty & Readiness Boundary:** Workflows, Docker build metadata, release packaging scripts, and deployment/rollback bash automation are implemented in the repository. Live execution requires a real Git repository on GitHub, configured GitHub Environments (`staging`, `production`), and a hardened self-hosted Linux Docker host (`[self-hosted, linux]`).

---

## 1. CI vs CD Responsibility Split

| Workflow | File | Triggers | Runners | Purpose |
| --- | --- | --- | --- | --- |
| **CI** | `.github/workflows/ci.yml` | `pull_request` (`main`), `push` (`main`), `workflow_dispatch` | `ubuntu-latest` (hosted free allowance) | Frontend lint/tests/build, Ruff, Mypy, pure-Python `pytest`, `npm audit`, `pip-audit`, Gitleaks, Trivy FS & image scans, Compose validation |
| **Release (CD)** | `.github/workflows/release.yml` | SemVer tags (`v*.*.*`) and manual `workflow_dispatch` | `ubuntu-latest` (hosted free allowance) | Verify passing CI on target commit, validate SemVer parity, build/Trivy-scan images, export compressed image archive + CycloneDX SBOMs + changelog + SHA-256 manifest, publish GitHub Release, wait on `production` approval gate |
| **Deploy / Rollback** | `.github/workflows/deploy.yml` | Manual `workflow_dispatch` **only** | `ubuntu-latest` verify job + `[self-hosted, linux]` target job | Verify approved `release.yml` artifact, validate `.env`, create verified `pg_dump` backup, run `migrate`, deploy Compose stack (`--no-build`), run HTTP smoke tests, or roll back safely |

Untrusted `pull_request` and `pull_request_target` events **never** trigger `release.yml` or `deploy.yml` and never touch the self-hosted Docker daemon.

---

## 2. Semantic Versioning & Release Tag Preparation

ReconcileIQ maintains a single canonical version across:
- `VERSION`
- `package.json` (`"version"`)
- `backend/pyproject.toml` (`version = "..."`)

Supported SemVer tags:
- Stable release: `vMAJOR.MINOR.PATCH` (e.g. `v0.3.0`)
- Pre-release: `vMAJOR.MINOR.PATCH-label` (e.g. `v0.3.1-rc.1`)

Before tagging a release locally:
1. Update `VERSION`, `package.json`, and `backend/pyproject.toml` together.
2. Validate parity locally:
   ```bash
   python3 scripts/release/release_tool.py validate-tag v0.3.0
   ```
3. Push the commit to `main` and confirm **ReconcileIQ CI** (`.github/workflows/ci.yml`) succeeds on that exact commit SHA.
4. Create and push an annotated SemVer tag:
   ```bash
   git tag -a v0.3.0 -m "ReconcileIQ v0.3.0"
   git push origin v0.3.0
   ```

---

## 3. Release Artifact Bundle Format

Each `release.yml` run generates a 30-day downloadable GitHub Actions artifact named `reconcileiq-release-<version>` (and attaches packages, SBOMs, manifest, and checksums to the GitHub Release — **zero paid container registry required**):

- `reconcileiq-images-<version>.tar.gz`: Compressed `docker save` bundle containing `reconcileiq-backend:<version>` and `reconcileiq-frontend:<version>` (both Trivy-scanned for `CRITICAL`/`HIGH` vulnerabilities).
- `reconcileiq-frontend-dist-<version>.tar.gz`: Compiled Vite SPA static bundle (`dist/`).
- `reconcileiq_backend-<version>-py3-none-any.whl` and `reconcileiq_backend-<version>.tar.gz`: Python wheel and source distribution.
- `reconcileiq-frontend-<version>.cdx.json` and `reconcileiq-backend-<version>.cdx.json`: CycloneDX 1.5 JSON SBOMs.
- `RELEASE_NOTES.md`: Categorized changelog generated from git commits since the previous `v*` tag.
- `release-manifest.json`: Version, tag, Git SHA, build timestamp, image refs, and per-file sizes/digests.
- `SHA256SUMS.txt`: Authoritative SHA-256 digests verified with `sha256sum -c SHA256SUMS.txt`.

---

## 4. Required GitHub Settings & Self-Hosted Host Prerequisites

### GitHub Repository Configuration
1. **GitHub Environments:** Create `staging` and `production`.
   - On `production`, configure **Required reviewers** so every `production-release-approval` and `deploy.yml` run targeting `production` requires explicit human approval.
   - Restrict deployment branches/tags appropriately (`main` and `v*` tags).
2. **Environment Variable (not secret):** Set `RECONCILEIQ_DEPLOY_DIR` on each GitHub Environment (for example `/opt/reconcileiq/staging` or `/opt/reconcileiq/production`).

### Target Linux Host & Self-Hosted Runner Security Hardening
1. **Use a dedicated repository/environment-scoped runner**, never a shared runner accessible by forks or untrusted pull requests.
2. **Prepare `${RECONCILEIQ_DEPLOY_DIR}` on the host:**
   - Copy `.env.example` to `${RECONCILEIQ_DEPLOY_DIR}/.env` with `chmod 0600`.
   - Set strong non-placeholder `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `DATABASE_URL`, `JWT_SECRET_KEY` (`>= 32` chars), `ENVIRONMENT` (`staging` or `production`), `STORAGE_BACKEND="local_filesystem"`, explicit `TRUSTED_HOSTS`, and explicit `CORS_ORIGINS`.
   - Never commit `.env`, `.dump` backups, or CSV data into Git.
3. **Host TLS Reverse Proxy:** Because `infrastructure/docker-compose.yml` binds Nginx (`127.0.0.1:3000`), Prometheus (`127.0.0.1:9090`), and Grafana (`127.0.0.1:3001`) to loopback only, configure a host TLS reverse proxy (e.g. Caddy or host Nginx) forwarding HTTPS traffic to `127.0.0.1:3000`.
4. **Docker Socket Scope:** Only the `[self-hosted, linux]` deployment job accesses the host Docker socket to load verified artifacts and orchestrate `infrastructure/docker-compose.yml`.

---

## 5. Deployment Procedure (GitHub Actions or Manual CLI)

### Via GitHub Actions (`deploy.yml`)
1. Open **Actions -> ReconcileIQ Deploy & Rollback -> Run workflow**.
2. Choose:
   - `target_environment`: `staging` (verify first) or `production`
   - `release_version`: e.g. `0.3.0`
   - `release_run_id`: numeric workflow run ID from the passing **ReconcileIQ Release** run
   - `action`: `deploy`
   - `enable_monitoring`: `true` if Prometheus/Grafana should also run (requires `GRAFANA_ADMIN_USER` & `GRAFANA_ADMIN_PASSWORD` in `.env`)
3. For `production`, review and approve the Environment gate prompt.

### What `scripts/deploy/deploy.sh` Executes
1. Validates `${DEPLOY_DIR}/.env` via `scripts/deploy/validate_env.py` (fails closed without printing secrets).
2. Verifies `sha256sum -c SHA256SUMS.txt` on the downloaded artifact bundle.
3. Loads `reconcileiq-images-<version>.tar.gz` into the local Docker daemon and copies verified bundle metadata to `${DEPLOY_DIR}/releases/<version>/` for offline rollback.
4. Records the currently active version in `${DEPLOY_DIR}/.deploy_state/previous_version`.
5. Ensures `postgres` and `redis` are healthy, then captures a **mandatory pre-migration backup** (`pg_dump -Fc`) into `${DEPLOY_DIR}/backups/`, verifies it with `pg_restore --list`, and writes a `.sha256` sidecar. Deployment aborts before touching the schema if backup creation or verification fails.
6. Runs `docker compose ... run --rm migrate` (`alembic upgrade head`) once before starting application replicas.
7. Starts `api`, `celery-worker`, `frontend` (and optional `prometheus`/`grafana`) using `--no-build --wait`.
8. Runs `scripts/deploy/smoke_test.sh` checking `/healthz`, `/`, public `/metrics` `404` isolation, `/api/v1/health/live`, `/api/v1/health/ready`, `/api/v1/health`, `/api/v1/version` exact version match, unauthenticated `/api/v1/imports` `401`, and Celery worker `inspect ping`.

---

## 6. Safe Rollback & Explicit Database Restore Procedure

### Application Rollback (`scripts/deploy/rollback.sh` or `deploy.yml` with `action: rollback`)
ReconcileIQ preserves previous image archives under `${DEPLOY_DIR}/releases/<version>/` and **never runs `alembic downgrade` automatically** so financial records, matches, and immutable `audit_events` are never silently truncated or dropped.

1. Trigger **ReconcileIQ Deploy & Rollback** with `action=rollback` and `release_version=<known-good-version>` (or run `bash scripts/deploy/rollback.sh --target-env <env> --deploy-dir <dir>` directly on the host, which defaults to `.deploy_state/previous_version`).
2. `rollback.sh` reloads the preserved image tag if pruned, checks live `alembic current` against the target image's `alembic heads`:
   - If the revisions match, services restart immediately on `--no-build` and pass `smoke_test.sh`.
   - If a newer migration was applied, rollback **halts safely** and informs the operator of two explicit options:
     - **Option A (Backward-compatible additive schema):** Re-run rollback with `allow_forward_schema: true` (`--allow-forward-schema true`) after confirming the older code works safely with the newer columns/tables.
     - **Option B (Incompatible schema requiring pre-migration state):** Explicitly restore the verified pre-migration PostgreSQL backup taken before the failed deploy.

### Explicit PostgreSQL Backup Restore (`scripts/deploy/restore_db_backup.sh`)
Database restoration is always a deliberate operator action requiring a confirmation token matching `RESTORE-<POSTGRES_DB>`:

```bash
bash scripts/deploy/restore_db_backup.sh \
  --deploy-dir /opt/reconcileiq/staging \
  --backup-file /opt/reconcileiq/staging/backups/pre_deploy_staging_0.3.1_20261201T020000Z.dump \
  --confirm-restore "RESTORE-reconcileiq_staging"
```

After restoring the database, run `scripts/deploy/rollback.sh` to start the matching previous application version and verify `smoke_test.sh` passes.
