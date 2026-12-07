# ReconcileIQ UAT & End-to-End Verification Plan

Execute this end-to-end acceptance plan against a running local Docker Compose stack (`postgres`, `redis`, `migrate`, `api`, `celery-worker`, `frontend`) with `.env` configured (and optional `GEMINI_API_KEY` for Stage 4).

1. **Auth, RBAC & Session Lifecycle**
   - Register Owner workspace (`POST /api/v1/auth/register`) and invite/verify secondary roles (`accountant`, `viewer`).
   - Confirm `viewer` cannot mutate settings, upload CSVs, trigger runs, confirm/reject matches, or download raw CSVs (`403`).
   - Sign out via Settings/Sidebar -> verify `POST /api/v1/auth/logout` revokes active `jti` (`401` on reuse of revoked access/refresh tokens).
2. **CSV Ingestion, Deduplication & Local Filesystem Archival**
   - Upload balanced Bank Statement CSV (`10+` rows including repeated identical pattern rows and edge dates) and Ledger CSV.
   - Re-upload duplicate CSV -> verify cross-file SHA-256 deduplication (`409` / duplicate skip counts) without creating duplicate `BankLine` rows.
   - Verify raw CSV is persisted under `/var/lib/reconcileiq/imports/workspaces/{workspace_id}/...` in `local_imports` and `GET /api/v1/imports/{statement_id}/download` returns matching bytes with `X-Content-Type-Options: nosniff`.
3. **Deterministic Stages 1–3 & Concurrency**
   - Trigger `POST /api/v1/reconciliations/run` -> poll run status cleanly until `COMPLETED`.
   - Verify Exact, Amount+Date, and Fuzzy matches follow 1-to-1 constraints, signed amount polarity, currency isolation, and `account_identifier` stream boundaries.
4. **Stage 4 Advisory Gemini AI Disambiguation (Requires `GEMINI_API_KEY`)**
   - Trigger `POST /api/v1/reconciliations/{run_id}/ai-assist` on ambiguous/unmatched items.
   - Confirm `AISuggestionLog` captures `model_identifier`, `prompt_version`, bounded `GEMINI_MAX_REQUESTS_PER_RUN`, and backend-validated confidence scores.
   - Verify conflicting AI suggestions targeting the same `LedgerEntry` downgrade cleanly to `needs_review` and AI never auto-confirms a match.
5. **Human Review, Audit Trail & CSV Report Export**
   - Confirm an `ai_suggested` / `needs_review` match with mandatory reason when `require_2fa_for_confirm` is enabled.
   - Verify `AuditTrailView` shows immutable events with accurate `actor_type` and redacted sensitive payloads for viewers.
   - Export `full`, `matched`, `unmatched`, and `review` CSV reports and verify Excel/formula-injection sanitization (`'` prefix on `=`, `+`, `-`, `@`).
6. **Optional Observability Verification (`--profile monitoring`)**
   - Verify `http://127.0.0.1:3000/metrics` returns `404` via Nginx.
   - Verify `http://127.0.0.1:9090` scrapes `reconcileiq-api` and `reconcileiq-worker` as `UP`, and `http://127.0.0.1:3001` loads the `ReconcileIQ Overview` Grafana dashboard after login.
