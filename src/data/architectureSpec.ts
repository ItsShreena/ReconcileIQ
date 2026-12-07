export interface SchemaTableSpec {
  name: string;
  purpose: string;
  columns: { name: string; type: string; constraint?: string }[];
  indexesAndConstraints: string[];
}

export interface ApiEndpointSpec {
  method: 'GET' | 'POST' | 'PUT';
  path: string;
  phase: string;
  summary: string;
  status: 'implemented' | 'internal';
}

export interface PhaseRoadmapItem {
  phase: string;
  title: string;
  status: 'implemented' | 'pending';
  summary: string;
}

export const DATABASE_SCHEMA_SPEC: SchemaTableSpec[] = [
  {
    name: 'users',
    purpose: 'Authenticated account holders across workspaces.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'email', type: 'VARCHAR(320)', constraint: 'UNIQUE NOT NULL' },
      { name: 'password_hash', type: 'VARCHAR(255)', constraint: 'NOT NULL' },
      { name: 'full_name', type: 'VARCHAR(160)', constraint: 'NOT NULL' },
      { name: 'is_active', type: 'BOOLEAN', constraint: 'NOT NULL DEFAULT TRUE' },
      { name: 'created_at', type: 'TIMESTAMPTZ', constraint: 'NOT NULL DEFAULT NOW()' },
    ],
    indexesAndConstraints: ['UNIQUE(email)'],
  },
  {
    name: 'workspaces',
    purpose: 'Tenant boundary storing currency, date formatting, and matching tolerances.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'name', type: 'VARCHAR(160)', constraint: 'NOT NULL' },
      { name: 'business_name', type: 'VARCHAR(200)', constraint: 'NOT NULL' },
      { name: 'base_currency', type: 'CHAR(3)', constraint: 'DEFAULT USD' },
      { name: 'date_window_days', type: 'INTEGER', constraint: 'DEFAULT 5' },
      { name: 'fuzzy_threshold', type: 'NUMERIC(5,2)', constraint: 'DEFAULT 82.00' },
      { name: 'auto_match_threshold', type: 'NUMERIC(5,2)', constraint: 'DEFAULT 92.00' },
    ],
    indexesAndConstraints: ['Referenced by workspace_memberships, statements, bank_lines, ledger_entries, matches, audit_events'],
  },
  {
    name: 'workspace_memberships',
    purpose: 'Supporting RBAC mapping between users and workspaces.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'workspace_id', type: 'UUID', constraint: 'FK -> workspaces.id CASCADE' },
      { name: 'user_id', type: 'UUID', constraint: 'FK -> users.id CASCADE' },
      { name: 'role', type: 'workspace_role', constraint: 'owner | accountant | reviewer | viewer' },
    ],
    indexesAndConstraints: ['UNIQUE(workspace_id, user_id)'],
  },
  {
    name: 'statements',
    purpose: 'CSV import batches (bank statement or ledger) with SHA-256 duplicate prevention.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'workspace_id', type: 'UUID', constraint: 'FK -> workspaces.id' },
      { name: 'source_type', type: 'import_source_type', constraint: 'bank_statement | ledger' },
      { name: 'file_sha256', type: 'CHAR(64)', constraint: 'NOT NULL' },
      { name: 'column_mapping', type: 'JSONB', constraint: 'NOT NULL' },
      { name: 'status', type: 'import_status', constraint: 'pending | processing | completed | failed' },
    ],
    indexesAndConstraints: ['UNIQUE(workspace_id, source_type, file_sha256)'],
  },
  {
    name: 'bank_lines',
    purpose: 'Normalized bank statement rows preserving signed NUMERIC(14,2) amounts and raw source rows.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'workspace_id', type: 'UUID', constraint: 'FK -> workspaces.id' },
      { name: 'statement_id', type: 'UUID', constraint: 'FK -> statements.id' },
      { name: 'tx_date', type: 'DATE', constraint: 'NOT NULL' },
      { name: 'amount', type: 'NUMERIC(14,2)', constraint: 'SIGNED (inflows +, outflows/reversals -)' },
      { name: 'raw_amount_str', type: 'VARCHAR(64)', constraint: 'NOT NULL' },
      { name: 'direction', type: 'transaction_direction', constraint: 'credit | debit' },
      { name: 'occurrence_index', type: 'INTEGER', constraint: 'CHECK (occurrence_index >= 1)' },
      { name: 'content_hash', type: 'CHAR(64)', constraint: 'NOT NULL' },
      { name: 'row_hash', type: 'CHAR(64)', constraint: 'NOT NULL (SHA256(content_hash|occurrence))' },
      { name: 'source_row', type: 'JSONB', constraint: 'NOT NULL' },
      { name: 'reconciliation_status', type: 'bank_line_status', constraint: 'DEFAULT unmatched' },
    ],
    indexesAndConstraints: [
      'UNIQUE(workspace_id, row_hash)',
      'INDEX(workspace_id, content_hash)',
      'INDEX(workspace_id, amount, direction)',
    ],
  },
  {
    name: 'ledger_entries',
    purpose: 'Imported business ledger rows preserving signed NUMERIC(14,2) amounts and raw source rows.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'workspace_id', type: 'UUID', constraint: 'FK -> workspaces.id' },
      { name: 'statement_id', type: 'UUID', constraint: 'FK -> statements.id' },
      { name: 'entry_identifier', type: 'VARCHAR(128)', constraint: 'NOT NULL' },
      { name: 'invoice_reference', type: 'VARCHAR(128)', constraint: 'NULLABLE' },
      { name: 'amount', type: 'NUMERIC(14,2)', constraint: 'SIGNED (inflows +, outflows/reversals -)' },
      { name: 'raw_amount_str', type: 'VARCHAR(64)', constraint: 'NOT NULL' },
      { name: 'occurrence_index', type: 'INTEGER', constraint: 'CHECK (occurrence_index >= 1)' },
      { name: 'content_hash', type: 'CHAR(64)', constraint: 'NOT NULL' },
      { name: 'row_hash', type: 'CHAR(64)', constraint: 'NOT NULL' },
      { name: 'source_row', type: 'JSONB', constraint: 'NOT NULL' },
      { name: 'is_reconciled', type: 'BOOLEAN', constraint: 'DEFAULT FALSE' },
    ],
    indexesAndConstraints: [
      'UNIQUE(workspace_id, row_hash)',
      'INDEX(workspace_id, content_hash)',
      'INDEX(workspace_id, invoice_reference)',
    ],
  },
  {
    name: 'matches',
    purpose: 'Links BankLine and LedgerEntry with stage, deterministic score, and JSONB evidence.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'bank_line_id', type: 'UUID', constraint: 'FK -> bank_lines.id RESTRICT' },
      { name: 'ledger_entry_id', type: 'UUID', constraint: 'FK -> ledger_entries.id NULLABLE RESTRICT' },
      { name: 'match_stage', type: 'match_stage', constraint: 'stage_1..4 | manual' },
      { name: 'status', type: 'match_status', constraint: 'auto_matched | needs_review | ai_suggested | confirmed | rejected | unmatched' },
      { name: 'confidence_score', type: 'NUMERIC(5,2)', constraint: 'CHECK (0..100)' },
    ],
    indexesAndConstraints: [
      "PARTIAL UNIQUE INDEX (bank_line_id) WHERE status IN ('auto_matched', 'confirmed')",
      "PARTIAL UNIQUE INDEX (bank_line_id) WHERE status = 'ai_suggested'",
      "PARTIAL UNIQUE INDEX (ledger_entry_id) WHERE ledger_entry_id IS NOT NULL AND status IN ('auto_matched', 'confirmed')",
    ],
  },
  {
    name: 'ai_suggestion_logs',
    purpose: 'Auditable Stage 4 Gemini invocation log storing candidate allowlists, scores, explanations, and errors.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'run_id', type: 'UUID', constraint: 'FK -> reconciliation_runs.id NULLABLE' },
      { name: 'bank_line_id', type: 'UUID', constraint: 'FK -> bank_lines.id' },
      { name: 'status', type: 'ai_suggestion_status', constraint: 'pending | processing | completed | skipped | failed | rejected_output' },
      { name: 'model_identifier', type: 'VARCHAR(128)', constraint: 'NOT NULL' },
      { name: 'prompt_version', type: 'VARCHAR(64)', constraint: 'NOT NULL' },
      { name: 'model_confidence_score', type: 'NUMERIC(5,2)', constraint: 'CHECK (0..100)' },
      { name: 'backend_confidence_score', type: 'NUMERIC(5,2)', constraint: 'CHECK (0..100)' },
    ],
    indexesAndConstraints: [
      'UNIQUE (run_id, bank_line_id) WHERE run_id IS NOT NULL',
      'INDEX (workspace_id, processed_at DESC)',
    ],
  },
  {
    name: 'reconciliation_runs',
    purpose: 'Tracks asynchronous deterministic Stages 1-3 and Stage 4 AI execution runs with idempotency keys.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'workspace_id', type: 'UUID', constraint: 'FK -> workspaces.id CASCADE' },
      { name: 'triggered_by', type: 'UUID', constraint: 'FK -> users.id SET NULL' },
      { name: 'celery_task_id', type: 'VARCHAR(128)', constraint: 'NULLABLE' },
      { name: 'idempotency_key', type: 'VARCHAR(128)', constraint: 'NULLABLE' },
      { name: 'status', type: 'import_status', constraint: 'pending | processing | completed | failed' },
      { name: 'auto_matched_count', type: 'INTEGER', constraint: 'DEFAULT 0' },
      { name: 'ai_invoked_count', type: 'INTEGER', constraint: 'DEFAULT 0' },
    ],
    indexesAndConstraints: [
      'UNIQUE(workspace_id, idempotency_key) WHERE idempotency_key IS NOT NULL',
      'INDEX(workspace_id, started_at DESC)',
    ],
  },
  {
    name: 'audit_events',
    purpose: 'Append-only immutable audit trail of all state mutations and reasons.',
    columns: [
      { name: 'id', type: 'UUID', constraint: 'PK' },
      { name: 'workspace_id', type: 'UUID', constraint: 'FK -> workspaces.id' },
      { name: 'actor_user_id', type: 'UUID', constraint: 'FK -> users.id NULLABLE' },
      { name: 'action', type: 'VARCHAR(80)', constraint: 'NOT NULL' },
      { name: 'previous_value', type: 'JSONB', constraint: 'NULLABLE' },
      { name: 'updated_value', type: 'JSONB', constraint: 'NULLABLE' },
      { name: 'reason', type: 'TEXT', constraint: 'NULLABLE' },
    ],
    indexesAndConstraints: ['INDEX(workspace_id, created_at DESC)', 'INDEX(entity_type, entity_id)'],
  },
];

export const API_ENDPOINTS_SPEC: ApiEndpointSpec[] = [
  { method: 'GET', path: '/api/v1/health', phase: 'Phase 1', summary: 'FastAPI configuration & environment status summary', status: 'implemented' },
  { method: 'GET', path: '/api/v1/version', phase: 'Phase 8', summary: 'Application SemVer, Git SHA, build timestamp, and environment metadata', status: 'implemented' },
  { method: 'GET', path: '/api/v1/health/live', phase: 'Phase 7', summary: 'Unauthenticated process liveness probe', status: 'implemented' },
  { method: 'GET', path: '/api/v1/health/ready', phase: 'Phase 7', summary: 'PostgreSQL + Redis readiness probe (returns 503 when degraded)', status: 'implemented' },
  { method: 'POST', path: '/api/v1/auth/register', phase: 'Phase 2', summary: 'Register user & default workspace', status: 'implemented' },
  { method: 'POST', path: '/api/v1/auth/login', phase: 'Phase 2', summary: 'Authenticate and issue JWT access/refresh tokens', status: 'implemented' },
  { method: 'POST', path: '/api/v1/auth/refresh', phase: 'Phase 2', summary: 'Rotate refresh token and issue fresh JWT session', status: 'implemented' },
  { method: 'POST', path: '/api/v1/auth/logout', phase: 'Phase 7', summary: 'Revoke active access/refresh JWT JTIs via Redis', status: 'implemented' },
  { method: 'GET', path: '/api/v1/auth/me', phase: 'Phase 2', summary: 'Return authenticated user profile and workspace memberships', status: 'implemented' },
  { method: 'POST', path: '/api/v1/imports/preview', phase: 'Phase 2', summary: 'Detect headers & suggest CSV column mapping', status: 'implemented' },
  { method: 'POST', path: '/api/v1/imports', phase: 'Phase 2', summary: 'SHA-256 idempotent CSV upload, normalization & local archive', status: 'implemented' },
  { method: 'GET', path: '/api/v1/imports', phase: 'Phase 2', summary: 'List historical statement & ledger imports', status: 'implemented' },
  { method: 'GET', path: '/api/v1/imports/{statement_id}/download', phase: 'Phase 7', summary: 'Download archived raw CSV artifact (owner/accountant/reviewer)', status: 'implemented' },
  { method: 'GET', path: '/api/v1/transactions', phase: 'Phase 2', summary: 'Filterable bank statement lines', status: 'implemented' },
  { method: 'GET', path: '/api/v1/ledger', phase: 'Phase 2', summary: 'Filterable imported ledger entries', status: 'implemented' },
  { method: 'POST', path: '/api/v1/reconciliations/run', phase: 'Phase 3', summary: 'Queue Stages 1–3 reconciliation pipeline via Celery', status: 'implemented' },
  { method: 'GET', path: '/api/v1/reconciliations', phase: 'Phase 3', summary: 'List workspace reconciliation runs', status: 'implemented' },
  { method: 'GET', path: '/api/v1/reconciliations/{run_id}', phase: 'Phase 3', summary: 'Poll reconciliation run status and stage totals', status: 'implemented' },
  { method: 'POST', path: '/api/v1/reconciliations/{run_id}/ai-assist', phase: 'Phase 4', summary: 'Queue Stage 4 advisory Gemini AI disambiguation for unresolved items', status: 'implemented' },
  { method: 'GET', path: '/api/v1/reconciliations/{run_id}/ai-logs', phase: 'Phase 4', summary: 'Inspect audited Gemini AI suggestion logs and scores', status: 'implemented' },
  { method: 'GET', path: '/api/v1/matches', phase: 'Phase 3', summary: 'Confidence-ranked match queue with status & search filters', status: 'implemented' },
  { method: 'POST', path: '/api/v1/matches/{id}/confirm', phase: 'Phase 3', summary: 'Row-locked match confirmation + audit event', status: 'implemented' },
  { method: 'POST', path: '/api/v1/matches/{id}/reject', phase: 'Phase 3', summary: 'Reject candidate with reason + audit event', status: 'implemented' },
  { method: 'POST', path: '/api/v1/matches/manual', phase: 'Phase 3', summary: 'Create manual 1-to-1 match', status: 'implemented' },
  { method: 'GET', path: '/api/v1/reports/summary', phase: 'Phase 6', summary: 'Reconciliation performance & currency-safe stage metrics', status: 'implemented' },
  { method: 'GET', path: '/api/v1/reports/export.csv', phase: 'Phase 6', summary: 'Formula-safe CSV reconciliation export', status: 'implemented' },
  { method: 'GET', path: '/api/v1/audit-events', phase: 'Phase 6', summary: 'Immutable workspace audit log with viewer redaction', status: 'implemented' },
  { method: 'GET', path: '/api/v1/settings', phase: 'Phase 2', summary: 'Fetch workspace matching & currency tolerances', status: 'implemented' },
  { method: 'PUT', path: '/api/v1/settings', phase: 'Phase 2', summary: 'Update workspace matching & format preferences', status: 'implemented' },
  { method: 'GET', path: '/metrics', phase: 'Phase 7', summary: 'Prometheus text metrics endpoint (internal Docker network only)', status: 'internal' },
];

export const PHASE_ROADMAP: PhaseRoadmapItem[] = [
  {
    phase: 'Phase 1',
    title: 'Product Architecture, Requirements & Foundation',
    status: 'implemented',
    summary: 'Obsidian & Champagne 8-tab shell, FastAPI/SQLAlchemy/Pydantic contracts, and Docker Compose blueprint.',
  },
  {
    phase: 'Phase 2',
    title: 'Database & CSV Import System',
    status: 'implemented',
    summary: 'Alembic migrations, JWT + RBAC, SHA-256 duplicate prevention, CSV validation, and row normalization.',
  },
  {
    phase: 'Phase 3',
    title: 'Deterministic Reconciliation Engine',
    status: 'implemented',
    summary: 'Stages 1–3 (Exact, Amount+Date, RapidFuzz), Celery tasks, and row-locked confirm/reject.',
  },
  {
    phase: 'Phase 4',
    title: 'Gemini AI Integration (Stage 4)',
    status: 'implemented',
    summary: 'Server-side Gemini disambiguation with strict JSON schema, deterministic pre-gates, and advisory-only confidence scoring.',
  },
  {
    phase: 'Phase 5',
    title: 'Frontend Review Workflow & Controls',
    status: 'implemented',
    summary: 'Full interactive match inspector, manual linking, and live FastAPI integration.',
  },
  {
    phase: 'Phase 6',
    title: 'Reports, Audit Trail & Synthetic Testing',
    status: 'implemented',
    summary: 'Formula-safe CSV export, immutable audit diff history, and deterministic precision/recall evaluation suite.',
  },
  {
    phase: 'Phase 7',
    title: 'Zero-Cost Containerization, Observability & CI/CD',
    status: 'implemented',
    summary: 'Hardened Docker Compose, Nginx proxy, local persistent CSV storage, Prometheus/Grafana, and GitHub Actions CI.',
  },
  {
    phase: 'Phase 8',
    title: 'Zero-Cost Release Management, Continuous Delivery & Rollback',
    status: 'implemented',
    summary: 'SemVer tag parity, CycloneDX SBOMs, SHA-256 release bundles, gated Compose deployments, pre-migration backups, and safe rollback.',
  },
];
