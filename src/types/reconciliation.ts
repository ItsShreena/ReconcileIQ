export type NavSectionId =
  | 'overview'
  | 'reconciliation'
  | 'transactions'
  | 'ledger'
  | 'imports'
  | 'reports'
  | 'audit-trail'
  | 'settings';

export type ImportSourceType = 'bank_statement' | 'ledger';
export type ImportStatus = 'pending' | 'processing' | 'completed' | 'failed';
export type TransactionDirection = 'credit' | 'debit';
export type BankLineStatus =
  | 'unmatched'
  | 'auto_matched'
  | 'needs_review'
  | 'ai_suggested'
  | 'confirmed'
  | 'rejected';
export type LedgerPaymentStatus = 'open' | 'partial' | 'paid';
export type MatchStage =
  | 'stage_1_exact'
  | 'stage_2_amount_date'
  | 'stage_3_fuzzy'
  | 'stage_4_ai'
  | 'manual';
export type MatchStatus =
  | 'auto_matched'
  | 'needs_review'
  | 'ai_suggested'
  | 'confirmed'
  | 'rejected'
  | 'unmatched';

export interface WorkspaceSettings {
  workspace_id: string;
  name: string;
  business_name: string;
  base_currency: string;
  date_format: string;
  date_window_days: number;
  fuzzy_threshold: number;
  auto_match_threshold: number;
  ambiguity_gap_threshold?: number;
  ai_suggested_threshold?: number;
  ai_review_threshold?: number;
  user_full_name: string;
  user_email: string;
  require_2fa_for_confirm: boolean;
}

export interface ImportRecord {
  id: string;
  source_type: ImportSourceType;
  filename: string;
  source_stream?: string | null;
  file_sha256: string;
  file_size_bytes: number;
  row_count: number;
  duplicate_rows_skipped: number;
  status: ImportStatus;
  error_summary: string | null;
  created_at: string;
}

export interface BankLine {
  id: string;
  statement_id: string;
  account_identifier?: string | null;
  external_tx_id: string | null;
  tx_date: string;
  description_raw: string;
  description_normalized: string;
  amount: string;
  raw_amount_str: string;
  direction: TransactionDirection;
  raw_direction_str: string | null;
  reference_number: string | null;
  source_row_number: number;
  occurrence_index: number;
  reconciliation_status: BankLineStatus;
}

export interface LedgerEntry {
  id: string;
  statement_id: string;
  account_identifier?: string | null;
  entry_identifier: string;
  invoice_reference: string | null;
  counterparty_name: string;
  tx_date: string;
  amount: string;
  raw_amount_str: string;
  direction: TransactionDirection;
  raw_direction_str: string | null;
  payment_status: LedgerPaymentStatus;
  source_row_number: number;
  occurrence_index: number;
  is_reconciled: boolean;
}

export interface ReconciliationRun {
  id: string;
  workspace_id: string;
  triggered_by: string;
  celery_task_id: string | null;
  idempotency_key: string | null;
  status: ImportStatus;
  total_processed: number;
  auto_matched_count: number;
  review_count: number;
  unmatched_count: number;
  ai_invoked_count: number;
  duration_ms: number | null;
  error_message: string | null;
  config_snapshot: Record<string, unknown>;
  started_at: string;
  completed_at: string | null;
}

export interface MatchRecord {
  id: string;
  bank_line: BankLine;
  ledger_entry: LedgerEntry | null;
  match_stage: MatchStage;
  status: MatchStatus;
  confidence_score: number;
  evidence: Record<string, unknown>;
  decision_reason?: string | null;
  reviewed_at: string | null;
  created_at: string;
}

export type AuditActorType = 'system' | 'user';
export type AuditActorStatus = 'system' | 'user' | 'deleted_user';

export interface AuditEventRecord {
  id: string;
  workspace_id?: string;
  actor_user_id?: string | null;
  actor_type?: AuditActorType;
  actor_status?: AuditActorStatus;
  actor_email: string | null;
  actor_display?: string;
  entity_type: string;
  entity_id: string;
  action: string;
  summary?: string;
  previous_value: Record<string, unknown> | null;
  updated_value: Record<string, unknown> | null;
  reason: string | null;
  payload_redacted?: boolean;
  created_at: string;
}

export interface AuditEventListParams extends PaginationParams {
  entity_type?: string;
  action?: string;
  actor_user_id?: string;
  actor_type?: AuditActorType;
  date_from?: string;
  date_to?: string;
  q?: string;
}

export interface AuditEventListResponse {
  items: AuditEventRecord[];
  total: number;
  limit: number;
  offset: number;
}

export type ReportScope = 'full' | 'matched' | 'unmatched' | 'review';

export interface DateFilterSemantics {
  date_from: string | null;
  date_to: string | null;
  bank_and_match_date_field: 'bank_lines.tx_date';
  ledger_date_field: 'ledger_entries.tx_date';
}

export interface MatchRecordCounts {
  active_auto_matched: number;
  active_confirmed: number;
  active_total: number;
  open_needs_review: number;
  open_ai_suggested: number;
  open_unmatched_records: number;
  historical_rejected: number;
}

export interface CurrencyFinancialSummary {
  currency: string;
  is_unknown_currency: boolean;
  bank_transaction_count: number;
  ledger_entry_count: number;
  bank_inflows: string | number;
  bank_outflows: string | number;
  bank_net_amount: string | number;
  unreconciled_bank_count: number;
  unreconciled_bank_inflows: string | number;
  unreconciled_bank_outflows: string | number;
  unreconciled_bank_net_amount: string | number;
  ledger_inflows: string | number;
  ledger_outflows: string | number;
  ledger_net_amount: string | number;
  unreconciled_ledger_count: number;
  unreconciled_ledger_inflows: string | number;
  unreconciled_ledger_outflows: string | number;
  unreconciled_ledger_net_amount: string | number;
}

export interface SummaryQueryParams {
  date_from?: string;
  date_to?: string;
}

export interface ReportExportParams extends SummaryQueryParams {
  scope?: ReportScope;
}

export interface ReportExportResult {
  blob: Blob;
  filename: string;
  contentType: string;
}

export interface ReconciliationSummary {
  workspace_id: string;
  workspace_base_currency: string;
  date_filter_semantics: DateFilterSemantics;
  total_bank_transactions: number;
  matched_transactions: number;
  needs_review_transactions: number;
  unmatched_transactions: number;
  auto_matched_transactions: number;
  confirmed_transactions: number;
  needs_review_only_transactions: number;
  ai_suggested_transactions: number;
  bank_status_counts: Record<BankLineStatus, number>;
  reconciliation_progress_pct: number;
  reconciliation_rate_pct: string | number;
  total_ledger_entries: number;
  reconciled_ledger_entries: number;
  unreconciled_ledger_entries: number;
  ledger_reconciliation_rate_pct: string | number;
  ledger_payment_status_counts: Record<LedgerPaymentStatus, number>;
  match_record_counts: MatchRecordCounts;
  stage_breakdown: Record<MatchStage, number>;
  currencies_detected: string[];
  has_multiple_currencies: boolean;
  has_unknown_currency: boolean;
  currency_breakdown: CurrencyFinancialSummary[];
}

export type WorkspaceRole = 'owner' | 'accountant' | 'reviewer' | 'viewer';

export interface WorkspaceMembership {
  workspace_id: string;
  workspace_name: string;
  business_name: string;
  role: WorkspaceRole;
}

export interface UserProfile {
  id: string;
  email: string;
  full_name: string;
  is_active: boolean;
}

export interface AuthMeResponse {
  user: UserProfile;
  workspaces: WorkspaceMembership[];
}

export interface HealthStatusResponse {
  status: 'ok';
  service: string;
  phase: string;
  version?: string;
  git_sha?: string;
  build_date?: string;
  backend_configured: {
    database: boolean;
    redis_celery: boolean;
    jwt_auth: boolean;
    gemini: boolean;
  };
}

export interface AppVersionResponse {
  service: string;
  version: string;
  git_sha: string;
  build_date: string;
  environment: string;
}

export interface ServerCsvPreview {
  filename: string;
  headers: string[];
  sample_rows: Record<string, string>[];
  suggested_mapping: Record<string, string>;
  detected_row_count: number;
}

export interface PaginationParams {
  limit?: number;
  offset?: number;
}

export interface TransactionQueryParams extends PaginationParams {
  status?: BankLineStatus | 'all';
  direction?: TransactionDirection;
  date_from?: string;
  date_to?: string;
  q?: string;
}

export interface LedgerQueryParams extends PaginationParams {
  payment_status?: LedgerPaymentStatus;
  is_reconciled?: boolean;
  q?: string;
}

export interface MatchQueryParams extends PaginationParams {
  status?: MatchStatus | 'all';
  stage?: MatchStage;
  min_confidence?: number;
  q?: string;
}

export interface ClientCsvPreview {
  filename: string;
  fileSizeBytes: number;
  headers: string[];
  sampleRows: Record<string, string>[];
  totalPreviewedRows: number;
}

export interface AIAssistDispatchResponse {
  run_id: string;
  celery_task_id: string | null;
  status: 'queued' | 'completed';
  model_identifier: string;
  prompt_version: string;
  message: string;
}

export interface AISuggestionLogRecord {
  id: string;
  run_id: string | null;
  bank_line_id: string;
  match_id: string | null;
  status: 'pending' | 'processing' | 'completed' | 'skipped' | 'failed' | 'rejected_output';
  model_identifier: string;
  prompt_version: string;
  candidate_ids_supplied: string[];
  selected_candidate_id: string | null;
  model_confidence_score: number | null;
  backend_confidence_score: number | null;
  decision_status: string | null;
  explanation: string | null;
  supporting_evidence: string[];
  uncertainty_flags: string[];
  error_category: string | null;
  error_message: string | null;
  processed_at: string;
}
