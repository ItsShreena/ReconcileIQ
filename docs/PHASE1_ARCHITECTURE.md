# ReconcileIQ — Phase 1 Architecture & Implementation Specification

**Tagline:** Every transaction. Accounted for.  
**Phase Status:** Phase 1 — Product Architecture, Requirements & Project Foundation

---

## 1. Dual-Boundary Architecture (AI Studio Preview vs. Production Target)

| Layer | AI Studio Preview Runtime (Current Sandbox) | Target Self-Hosted Stack (Docker Compose / Local) |
| :--- | :--- | :--- |
| **Frontend UI** | Vite 8 + React 19 + TypeScript + Tailwind CSS v4 (port `3000`) | Vite 8 + React 19 + TypeScript + unprivileged Nginx reverse proxy |
| **API Transport** | `ReconcileApiClient` abstraction (`src/services/apiClient.ts`) | FastAPI REST API (`/api/v1/*`) + Pydantic v2 |
| **Database** | None in Phase 1 (zero SQLite/localStorage substitution) | PostgreSQL 16 + SQLAlchemy 2.0 + Alembic migrations |
| **Matching** | Specification & pipeline contract defined | Python 4-stage engine (`RapidFuzz` + `Decimal` + `Gemini`) |
| **Background Jobs** | Unavailable in sandbox | Redis 7 + Celery worker queue |
| **AI Disambiguation** | Server-side proxy pattern ready (`GEMINI_API_KEY`) | FastAPI/Celery server-side `google-genai` client |
| **Deployment** | AI Studio preview container | Hardened Docker Compose (`postgres`, `redis`, `migrate`, `api`, `celery-worker`, `frontend`, optional `prometheus` + `grafana`) + GitHub Actions CI |

---

## 2. Database Schema & Integrity Guarantees (`backend/app/models/reconciliation.py`)

Core entities:
- `users` (`UUID PK`, unique `email`, `password_hash`, `full_name`)
- `workspaces` (`UUID PK`, `base_currency`, `date_format`, `date_window_days`, `fuzzy_threshold`, `auto_match_threshold`)
- `workspace_memberships` (`workspace_id`, `user_id`, `role`, unique pair)
- `statements` (`source_type`, `file_sha256`, `column_mapping JSONB`, `UNIQUE(workspace_id, source_type, file_sha256)`)
- `bank_lines` (`NUMERIC(14,2)`, `direction`, `row_hash` unique per workspace, `reconciliation_status`)
- `ledger_entries` (`NUMERIC(14,2)`, `invoice_reference`, `counterparty_name`, `row_hash` unique per workspace, `is_reconciled`)
- `reconciliation_runs` (batch execution counters & evaluation telemetry)
- `matches` (`bank_line_id`, `ledger_entry_id`, `match_stage`, `status`, `confidence_score`, `evidence JSONB`, partial unique indexes preventing double-matching)
- `audit_events` (append-only log of `previous_value`, `updated_value`, `reason`, `actor_user_id`)

> **Currency Architecture (Single-Workspace-Currency MVP + Phase 6A.1 Deterministic & AI Currency Safety):** `bank_lines` and `ledger_entries` store monetary amounts in `NUMERIC(14,2)` without a dedicated `currency` column, and no automatic FX conversion is ever performed. Both deterministic matching (Stages 1–3) and AI candidate preparation (Stage 4) share `backend/app/services/currency_policy.py` (`resolve_record_currency`, `check_currency_compatibility`):
> - Supported row aliases in `source_row`: `currency`, `ccy`, `currency_code`, `iso_currency`, `tx_currency` (case-insensitive). Valid ISO 4217 3-letter codes normalize to uppercase.
> - **When `workspace.base_currency` IS a valid fallback:** Only when `source_row` is absent (`None`) or contains none of the supported currency alias keys, and `workspace.base_currency` itself is a valid ISO 4217 code.
> - **When `workspace.base_currency` is NOT a valid fallback:** When `source_row` declares a currency column whose cell on that row is blank/null, when any currency alias holds a malformed/non-ISO value (e.g. `???`, `EURO`, `ZZZ`, `UNK`), when aliases in the same row conflict (e.g. `currency=USD` and `ccy=EUR`), or inside direct `BankCandidateInput`/`LedgerCandidateInput` calls omitting `currency`. All such cases resolve to `UNKNOWN`. Currency is never inferred from symbols (`$`, `€`, `₹`), descriptions, or locale.
> - **Hard Gate Across Stages 1–4:** Pairs with differing currencies (`currency_mismatch`) or `UNKNOWN` on either/both records (`currency_unknown`) are blocked before identifier, amount/date, fuzzy, and Gemini stages.

---

## 3. Environment Limitations & Unimplemented Backend Components

1. **No `pip3`, local `psql`, `redis-server`, or `docker` in the AI Studio sandbox**: Python FastAPI, SQLAlchemy/Alembic, RapidFuzz, and Celery workers are defined in `/backend` and `/infrastructure` for local VS Code / Docker Compose execution, and cannot execute natively inside this preview container.
2. **Backend Endpoint Status**:
   - `/api/v1/auth/*`, `/api/v1/imports*`, `/api/v1/transactions`, `/api/v1/ledger` -> **Phase 2 (Implemented)**
   - `/api/v1/reconciliations/*`, `/api/v1/matches*` -> **Phases 3–5 (Implemented)**
   - `/api/v1/audit-events` -> **Phase 6A (Implemented)**
   - `/api/v1/reports/summary`, `/api/v1/reports/export.csv` -> **Phase 6B (Implemented)**
3. **No Simulated Backend Responses**: The preview UI does not fabricate synthetic transactions as live backend data; frontend integration for Phase 6A/6B views belongs to Phase 6C.

---

## 4. Phase 6B Reporting & CSV Export Specification (`backend/app/api/v1/reports.py`)

### 4.1 Summary Endpoint (`GET /api/v1/reports/summary`)

- **Authorization:** Requires authenticated user (`Authorization: Bearer ...`) and valid workspace membership (`X-Workspace-ID`). Allowed roles: `owner`, `accountant`, `reviewer`, `viewer` (viewer receives summary analytics only; CSV export remains restricted).
- **Query Parameters:** `date_from` (optional `YYYY-MM-DD`), `date_to` (optional `YYYY-MM-DD`). Invalid formats or `date_from > date_to` fail with HTTP `422`.
- **Current-State Workspace Semantics & Date Filtering:**
  - `bank_lines` metrics and `matches` counts filter by `bank_lines.tx_date` (`>= date_from`, `<= date_to`).
  - `ledger_entries` metrics filter by `ledger_entries.tx_date` (`>= date_from`, `<= date_to`).
  - All counts and `Decimal` sums execute directly in PostgreSQL (`backend/app/services/reporting_service.py`) without client-side row caps (such as 500-row limits).
- **Metric Formulas:**
  - `matched_transactions = auto_matched_transactions + confirmed_transactions` (distinct current `BankLine` rows with `reconciliation_status IN ('auto_matched', 'confirmed')`)
  - `needs_review_transactions = needs_review_only_transactions + ai_suggested_transactions` (distinct current `BankLine` rows with `reconciliation_status IN ('needs_review', 'ai_suggested')`)
  - `unmatched_transactions = bank_status_counts["unmatched"]` (distinct current `BankLine` rows with `reconciliation_status = 'unmatched'`; historical `Match(status='rejected')` records transition `BankLine` to `unmatched` and are NEVER added to `unmatched_transactions`)
  - `reconciliation_rate_pct = round((matched_transactions * 100) / total_bank_transactions, 2)` (`0.00` when `total_bank_transactions == 0`, where numerator counts distinct currently reconciled `BankLine` rows in `auto_matched`/`confirmed` and denominator counts distinct in-scope `BankLine` rows)
  - `ledger_reconciliation_rate_pct = round((reconciled_ledger_entries * 100) / total_ledger_entries, 2)` (`0.00` when zero ledger entries)
  - `match_record_counts` strictly separates active/open `matches` rows (`active_auto_matched`, `active_confirmed`, `open_needs_review`, `open_ai_suggested`, `open_unmatched_records`) from `historical_rejected` rows, and `stage_breakdown` counts distinct reconciled `bank_line_id` values on active matches (`status IN ('auto_matched', 'confirmed')`) only.
- **Per-Currency Financial Policy (`currency_breakdown`):**
  - Currency is resolved per record using Phase 6A.1 `currency_policy.resolve_currency_tags` (aliases `currency`, `ccy`, `currency_code`, `iso_currency`, `tx_currency`; workspace `base_currency` fallback only when no alias key exists in `source_row`; otherwise `UNKNOWN`).
  - Monetary totals (`inflows` where `amount > 0`, signed negative `outflows` where `amount < 0`, `net_amount = inflows + outflows`, plus unreconciled subsets) are computed in `Decimal` and segmented strictly by resolved currency. Distinct currencies and `UNKNOWN` buckets are never summed together and no FX conversion is performed.

### 4.2 Streaming CSV Export (`GET /api/v1/reports/export.csv`)

- **Authorization:** Requires `owner`, `accountant`, or `reviewer` role (`viewer` receives HTTP `403`).
- **Query Parameters:** `scope` (`full | matched | unmatched | review`, default `full`), `date_from`, `date_to` (validated before streaming starts; invalid values return HTTP `422`).
- **Scope Partition:** `full` exports all workspace bank lines in date range; `matched` exports `auto_matched | confirmed` with active match associations only; `review` exports `needs_review | ai_suggested` with open review associations only; `unmatched` exports `unmatched` bank lines with no rejected or stale ledger links. Historical `rejected` `Match` records are always excluded.
- **Streaming & Headers:** Streams RFC 4180 UTF-8 CSV via `StreamingResponse` backed by a SQLAlchemy streaming cursor (`yield_per=500`, deterministic ordering by `tx_date`, `created_at`, `source_row_number`, `occurrence_index`, `id`) excluding historical `rejected` match duplicates. Sets `Content-Type: text/csv; charset=utf-8`, sanitized `Content-Disposition: attachment; filename="reconcileiq-report-{scope}-{date_tag}.csv"`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, and CORS `expose_headers=["Content-Disposition"]`.
- **Columns (27):** `bank_line_id`, `bank_tx_date`, `bank_account_identifier`, `bank_reference_number`, `bank_external_tx_id`, `bank_description_raw`, `bank_direction`, `bank_currency`, `bank_amount`, `bank_reconciliation_status`, `match_id`, `match_status`, `match_stage`, `confidence_score`, `decision_reason`, `reviewed_at`, `ledger_entry_id`, `ledger_tx_date`, `ledger_account_identifier`, `ledger_entry_identifier`, `ledger_invoice_reference`, `ledger_counterparty_name`, `ledger_direction`, `ledger_currency`, `ledger_amount`, `ledger_payment_status`, `amount_delta_bank_minus_ledger`.
- **Formula-Injection Protection:** All untrusted textual cells pass through `sanitize_csv_text_cell`, prepending `'` when a cell begins with `=`, `+`, `-`, `@`, `\t`, `\r`, `\n`, ASCII control bytes, or leading whitespace/control bytes followed by `=`, `+`, `-`, or `@`. Numeric `Decimal` cells (`bank_amount`, `ledger_amount`, `confidence_score`, `amount_delta_bank_minus_ledger`) bypass text prefixing so legitimate negative amounts (e.g., `-420.00`) stay numeric. `amount_delta_bank_minus_ledger` (`bank_amount - ledger_amount`) is emitted only when linked and sharing identical valid ISO 4217 currencies.
- **Limitations:** Frontend `ReportsView` remains deferred to Phase 6C; `GET /api/v1/reports/export.csv` exposes current-state bank-line reconciliation snapshots rather than point-in-time historical run snapshots.

---

## 5. Phase 6D.1 Synthetic Benchmark & Evaluation Observability (`backend/tests/test_matching_engine.py`, `backend/app/services/matching_engine.py`)

### 5.1 What the Benchmark Metrics Measure (and Do Not Measure)
- **Measured:** Controlled deterministic matching behavior across Stages 1–3 (`run_deterministic_matching`) over a 25-row synthetic fixture partitioned into mutually exclusive ground-truth populations:
  - `auto_match_confusion_matrix`: Mutually exclusive partition (`TP + FP + FN + TN == N = 25`), where a wrong-target `auto_matched` row counts once under `fp_wrong_target_auto_match` (never double-counted as both `FP` and `FN`). Reports `precision = TP / (TP + FP)`, `recall_on_auto_eligible = TP / 10`, `recall_on_all_unique_matchable = TP_unique / 14`, `f1_on_auto_eligible`, and `specificity = TN / 15`.
  - `unique_pair_retrieval`: Evaluated strictly over non-ambiguous 1-to-1 pairs (`14` positive) vs explicit unmatched traps (`8` negative; `N_eval = 22`). Separately tracks `pre_consumption_candidate_set_recall`, `post_filter_candidate_set_recall`, `truncated_top5_candidate_set_recall` (via opt-in `include_evaluation_observability=True`), `top_selection_hit_rate`, `precision`, `recall`, `f1`, and `unmatched_trap_rejection_rate`.
  - `ambiguous_and_competing_routing`: Evaluates multi-ledger ambiguity (`b15 -> {l15a, l15b}`) and multi-bank competing groups (`{b16, b17} -> l16`) separately at the group/ambiguity level so duplicate competing claims never inflate 1-to-1 retrieval recall.
  - `safety_invariants`: Asserts `one_to_one_violations == 0`, `currency_safety_violations == 0` (using `currency_policy.py` over USD, INR, USD-vs-EUR mismatch, `UNKNOWN` blank cells, and conflicting alias tags), and `rejected_pair_reproposal_violations == 0`.
- **Not Measured (Yet):** End-to-end Stage 4 Gemini-assisted disambiguation, seeded large-scale datasets (`100` / `1,000` / `10,000` rows), memory profiling, and PostgreSQL/Celery concurrency races (deferred to subsequent Phase 6D subphases).
- **Synthetic Precision vs. Production Accuracy:** Synthetic precision/recall (`1.0` on the controlled 25-row fixture) verifies rule correctness and invariant enforcement on deterministic test cases. It does **not** equate to production accuracy on real customer bank statements and ledgers, where descriptor noise, merchant abbreviations, partial payments, and skewed volume distributions vary widely.

### 5.2 Opt-In Observability & Environment Disclosure
- **Opt-In Observability Hook:** `run_deterministic_matching(..., include_evaluation_observability=False)` exposes `MatchingEngineResult.evaluation_observability` (`dict[str, BankCandidateObservability] | None`, default `None`) containing only `bank_line_id`, `relevant_stage`, `pre_consumption_candidate_ids`, `post_filter_candidate_ids`, and `truncated_candidate_ids` (top 5). It is disabled by default, introduces zero secrets or raw financial text, and produces identical matching decisions, scores, stages, and `Match.evidence`.
- **Fuzzy Backend & Sandbox Limitations:** In this preview sandbox, `rapidfuzz` is absent (`RAPIDFUZZ_AVAILABLE=False`), so `compute_fuzzy_similarity()` uses `stdlib_fallback` (`difflib.SequenceMatcher`), which differs numerically and performance-wise from production `rapidfuzz>=3.10.0`. PostgreSQL, Redis, Celery, and live Gemini API credentials are also unavailable in the sandbox.

---

## 6. Phase 6D.2 Seeded Synthetic Datasets & Stage 4 Evaluation Harness (`backend/tests/benchmark/`)

- **Package Structure:** `backend/tests/benchmark/` (`__init__.py`, `__main__.py`, `datasets.py`, `ai_mock.py`, `metrics.py`, `runner.py`) with dedicated unittest coverage in `backend/tests/test_phase6d2_benchmark.py`.
- **Seeded Generator (`datasets.py`, `reconcileiq-synth-6d2-v1`):** Uses `random.Random(seed)` across presets (`clean`, `realistic_noisy`, `adversarial_traps`, `skewed_scale`) and size presets (`small=100`, `medium=1000`, `large=10000`), synthesizing shared common amounts (`$18.50`, `$50.00`, `$100.00`, etc.), exact IDs, typos, abbreviations, word-order permutations, credit reversals, partial-payment installments, split-settlement traps, duplicate imports, overlapping exports, multi-stream accounts, `USD`/`INR`/`EUR`, `UNKNOWN`/conflicting currency aliases via `currency_policy.resolve_record_currency`, ambiguous multi-ledger rows, competing multi-bank groups, `>5`-candidate pools, and previously rejected pairs with deterministic SHA-256 dataset hashing.
- **Deterministic Mock AI (`ai_mock.py`):** Conforms to `GeminiDisambiguationProtocol` (`model_name`, `generate_disambiguation_json`) with zero live Gemini calls by default and deterministic support for `correct_selection`, `wrong_in_allowlist`, `legitimate_none`, `hallucinated_id`, `malformed_json`, `invalid_confidence`, `timeout`, `transient_failure`, `permanent_failure`, `competing_selection`, `truncated_pool`, and `close_competitor_uncertainty`.
- **End-to-End Pipeline & Five-Pillar Reporting (`runner.py`, `metrics.py`):** Sequentially exercises production `run_deterministic_matching`, `prepare_ai_candidates_for_bank_line` (currency/amount/direction/stream/ref/5-candidate limit), `build_minimal_ai_request_payload`, `validate_ai_raw_response`, `evaluate_ai_suggestion`, and `resolve_competing_ai_ledger_suggestions`. Reports five separate metric pillars (Automatic Matching, Candidate Retrieval, Review & Unmatched, Stage 4 AI, Safety) and asserts zero violations for 1-to-1, currency safety, sign/direction, rejected-pair reproposal, and AI auto-confirmation invariants.
- **Pure-Python Evaluation Boundary:** Executes completely in-memory; PostgreSQL `SELECT ... FOR UPDATE` row locking, Celery retry scheduling, `AISuggestionLog` idempotent upserts, RapidFuzz C-extension speeds, and live Gemini API behavior are outside this harness.

