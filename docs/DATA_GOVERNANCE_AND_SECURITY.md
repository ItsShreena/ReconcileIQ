# ReconcileIQ Data Governance, Security & Retention Architecture

## 1. Local Deployment & Transport Security

- **Container Privileges:** `api`, `celery-worker`, `migrate`, and `frontend` (`nginxinc/nginx-unprivileged`) run as non-root users with `cap_drop: [ALL]` and `security_opt: [no-new-privileges:true]`.
- **Network Isolation:** Only Nginx (`127.0.0.1:3000`) and optional monitoring UIs (`127.0.0.1:9090`, `127.0.0.1:3001`) bind to loopback host ports. PostgreSQL (`5432`), Redis (`6379`), FastAPI (`8000`), and Celery metrics (`9100`) stay internal to `reconcileiq_net`.
- **Reverse Proxy Hardening:** Nginx (`infrastructure/nginx/default.conf`) disables `server_tokens`, sets security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`), caps uploads at `12m`, and returns `404` on `/metrics`.
- **Remote Database TLS (Optional):** When `DATABASE_URL` targets a remote PostgreSQL server, SQLAlchemy supports `DB_SSL_MODE` (`require` / `verify-full`) and `DB_SSL_ROOT_CERT`.

## 2. Role Separation & Immutable Audit Trail

- **Migrator Separation:** `migrate` runs `alembic upgrade head` once before application containers launch; API and worker containers never run migrations at startup.
- **Least-Privilege DB Role (`infrastructure/postgres/roles_and_governance.sql`):** Defines non-superuser, `NOINHERIT` `reconcileiq_app` role with `30s` statement timeout, `10s` lock timeout, `60s` idle-in-transaction timeout, and `REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_events`.
- **Database Trigger Enforcement:** `trg_audit_events_immutable` (migrations `0001_initial_schema` & `20261126_0007`) rejects `UPDATE` and `DELETE` on `audit_events` at the PostgreSQL trigger layer.

## 3. Multi-Tenant & Local CSV Artifact Isolation

- Every domain table (`statements`, `bank_lines`, `ledger_entries`, `reconciliation_runs`, `matches`, `ai_suggestion_logs`, `audit_events`) is scoped by `workspace_id` and guarded by `require_workspace_roles(...)`.
- Raw uploaded CSV archives are sanitized with `sanitize_upload_filename()` and stored by `LocalFilesystemImportStorage` (`backend/app/services/storage.py`) under `workspaces/{workspace_id}/imports/{source_type}/{YYYY}/{MM}/{sha256[:16]}_{filename}` on the shared `local_imports` volume (`/var/lib/reconcileiq/imports`).
- Storage reads and writes enforce NUL/backslash rejection, path-traversal checks, symlink rejection along every path component, atomic temp-file writes (`fsync` + `chmod 0640` + `os.replace`), and SHA-256 verification before returning bytes.
- Authorized download uses `GET /api/v1/imports/{statement_id}/download` (`owner`, `accountant`, `reviewer`; `viewer` receives `403`).

## 4. Retention & Logging Controls

- **Raw CSV Retention Policy:** Controlled by `IMPORT_RETENTION_DAYS` (default `2555` days / ~7 years). Operators manage volume snapshots and archival purging outside the container (`docs/BACKUP_RESTORE_RUNBOOK.md`).
- **Structured JSON Logs (`app/core/logging.py`):** Automatically scrubs PostgreSQL/Redis connection strings (`postgres://` / `postgresql+psycopg://` / `redis://` / `rediss://`), Bearer JWTs, `AIza...` keys, and secret assignments before emitting logs.

## 5. Gemini AI Data Minimization & Guardrails

- `GEMINI_API_KEY` stays strictly in server-side backend/worker configuration and is never exposed in `VITE_*` variables or frontend `dist/` bundles.
- Prompts contain only scoped bank line metadata and deterministically filtered candidate ledger summaries (`app/services/ai_reconciliation.py`).
- Output candidate IDs are verified against a strict server-side allowlist; **AI is strictly advisory** (never creates `confirmed` matches or writes ledger payment status).
- Per-run caps (`GEMINI_MAX_REQUESTS_PER_RUN`, default `100`) and rate limits (`RATE_LIMIT_AI_PER_MINUTE`) bound usage.
