import type {
  BankLineStatus,
  CurrencyFinancialSummary,
  LedgerPaymentStatus,
  MatchRecordCounts,
  MatchStage,
  ReconciliationSummary,
  ReportScope,
  WorkspaceRole,
} from '../types/reconciliation';

const DEFAULT_BANK_STATUS_COUNTS: Record<BankLineStatus, number> = {
  unmatched: 0,
  auto_matched: 0,
  needs_review: 0,
  ai_suggested: 0,
  confirmed: 0,
  rejected: 0,
};

const DEFAULT_LEDGER_PAYMENT_STATUS_COUNTS: Record<LedgerPaymentStatus, number> = {
  open: 0,
  partial: 0,
  paid: 0,
};

const DEFAULT_MATCH_RECORD_COUNTS: MatchRecordCounts = {
  active_auto_matched: 0,
  active_confirmed: 0,
  active_total: 0,
  open_needs_review: 0,
  open_ai_suggested: 0,
  open_unmatched_records: 0,
  historical_rejected: 0,
};

const DEFAULT_STAGE_BREAKDOWN: Record<MatchStage, number> = {
  stage_1_exact: 0,
  stage_2_amount_date: 0,
  stage_3_fuzzy: 0,
  stage_4_ai: 0,
  manual: 0,
};

export function createEmptySummary(
  workspaceId = '',
  baseCurrency = 'USD'
): ReconciliationSummary {
  return {
    workspace_id: workspaceId,
    workspace_base_currency: (baseCurrency || 'USD').toUpperCase(),
    date_filter_semantics: {
      date_from: null,
      date_to: null,
      bank_and_match_date_field: 'bank_lines.tx_date',
      ledger_date_field: 'ledger_entries.tx_date',
    },
    total_bank_transactions: 0,
    matched_transactions: 0,
    needs_review_transactions: 0,
    unmatched_transactions: 0,
    auto_matched_transactions: 0,
    confirmed_transactions: 0,
    needs_review_only_transactions: 0,
    ai_suggested_transactions: 0,
    bank_status_counts: { ...DEFAULT_BANK_STATUS_COUNTS },
    reconciliation_progress_pct: 0,
    reconciliation_rate_pct: '0.00',
    total_ledger_entries: 0,
    reconciled_ledger_entries: 0,
    unreconciled_ledger_entries: 0,
    ledger_reconciliation_rate_pct: '0.00',
    ledger_payment_status_counts: { ...DEFAULT_LEDGER_PAYMENT_STATUS_COUNTS },
    match_record_counts: { ...DEFAULT_MATCH_RECORD_COUNTS },
    stage_breakdown: { ...DEFAULT_STAGE_BREAKDOWN },
    currencies_detected: [],
    has_multiple_currencies: false,
    has_unknown_currency: false,
    currency_breakdown: [],
  };
}

function toCount(value: unknown): number {
  const parsed = Number(value ?? 0);
  if (!Number.isFinite(parsed) || parsed < 0) return 0;
  return Math.trunc(parsed);
}

function toMoneyField(value: unknown): string {
  if (typeof value === 'string' && value.trim() !== '') {
    return value.trim();
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    return value.toFixed(2);
  }
  return '0.00';
}

function normalizeCurrencyRow(raw: Partial<CurrencyFinancialSummary>): CurrencyFinancialSummary {
  const currency =
    typeof raw.currency === 'string' && raw.currency.trim()
      ? raw.currency.trim().toUpperCase()
      : 'UNKNOWN';
  return {
    currency,
    is_unknown_currency: Boolean(raw.is_unknown_currency ?? currency === 'UNKNOWN'),
    bank_transaction_count: toCount(raw.bank_transaction_count),
    ledger_entry_count: toCount(raw.ledger_entry_count),
    bank_inflows: toMoneyField(raw.bank_inflows),
    bank_outflows: toMoneyField(raw.bank_outflows),
    bank_net_amount: toMoneyField(raw.bank_net_amount),
    unreconciled_bank_count: toCount(raw.unreconciled_bank_count),
    unreconciled_bank_inflows: toMoneyField(raw.unreconciled_bank_inflows),
    unreconciled_bank_outflows: toMoneyField(raw.unreconciled_bank_outflows),
    unreconciled_bank_net_amount: toMoneyField(raw.unreconciled_bank_net_amount),
    ledger_inflows: toMoneyField(raw.ledger_inflows),
    ledger_outflows: toMoneyField(raw.ledger_outflows),
    ledger_net_amount: toMoneyField(raw.ledger_net_amount),
    unreconciled_ledger_count: toCount(raw.unreconciled_ledger_count),
    unreconciled_ledger_inflows: toMoneyField(raw.unreconciled_ledger_inflows),
    unreconciled_ledger_outflows: toMoneyField(raw.unreconciled_ledger_outflows),
    unreconciled_ledger_net_amount: toMoneyField(raw.unreconciled_ledger_net_amount),
  };
}

export function normalizeReconciliationSummary(
  raw: Partial<ReconciliationSummary> | null | undefined,
  fallbackWorkspaceId = '',
  fallbackCurrency = 'USD'
): ReconciliationSummary {
  const empty = createEmptySummary(fallbackWorkspaceId, fallbackCurrency);
  if (!raw || typeof raw !== 'object') {
    return empty;
  }

  const rawRate = raw.reconciliation_rate_pct ?? raw.reconciliation_progress_pct ?? 0;
  const numericProgress = Number(raw.reconciliation_progress_pct ?? rawRate);
  const safeProgressPct = Number.isFinite(numericProgress)
    ? Math.max(0, Math.min(100, numericProgress))
    : 0;

  return {
    workspace_id: typeof raw.workspace_id === 'string' ? raw.workspace_id : empty.workspace_id,
    workspace_base_currency:
      typeof raw.workspace_base_currency === 'string' && raw.workspace_base_currency.trim()
        ? raw.workspace_base_currency.trim().toUpperCase()
        : empty.workspace_base_currency,
    date_filter_semantics: {
      date_from: raw.date_filter_semantics?.date_from ?? null,
      date_to: raw.date_filter_semantics?.date_to ?? null,
      bank_and_match_date_field: 'bank_lines.tx_date',
      ledger_date_field: 'ledger_entries.tx_date',
    },
    total_bank_transactions: toCount(raw.total_bank_transactions),
    matched_transactions: toCount(raw.matched_transactions),
    needs_review_transactions: toCount(raw.needs_review_transactions),
    unmatched_transactions: toCount(raw.unmatched_transactions),
    auto_matched_transactions: toCount(raw.auto_matched_transactions),
    confirmed_transactions: toCount(raw.confirmed_transactions),
    needs_review_only_transactions: toCount(raw.needs_review_only_transactions),
    ai_suggested_transactions: toCount(raw.ai_suggested_transactions),
    bank_status_counts: {
      unmatched: toCount(raw.bank_status_counts?.unmatched),
      auto_matched: toCount(raw.bank_status_counts?.auto_matched),
      needs_review: toCount(raw.bank_status_counts?.needs_review),
      ai_suggested: toCount(raw.bank_status_counts?.ai_suggested),
      confirmed: toCount(raw.bank_status_counts?.confirmed),
      rejected: toCount(raw.bank_status_counts?.rejected),
    },
    reconciliation_progress_pct: safeProgressPct,
    reconciliation_rate_pct:
      typeof raw.reconciliation_rate_pct === 'string' || typeof raw.reconciliation_rate_pct === 'number'
        ? raw.reconciliation_rate_pct
        : safeProgressPct.toFixed(2),
    total_ledger_entries: toCount(raw.total_ledger_entries),
    reconciled_ledger_entries: toCount(raw.reconciled_ledger_entries),
    unreconciled_ledger_entries: toCount(raw.unreconciled_ledger_entries),
    ledger_reconciliation_rate_pct:
      typeof raw.ledger_reconciliation_rate_pct === 'string' ||
      typeof raw.ledger_reconciliation_rate_pct === 'number'
        ? raw.ledger_reconciliation_rate_pct
        : '0.00',
    ledger_payment_status_counts: {
      open: toCount(raw.ledger_payment_status_counts?.open),
      partial: toCount(raw.ledger_payment_status_counts?.partial),
      paid: toCount(raw.ledger_payment_status_counts?.paid),
    },
    match_record_counts: {
      active_auto_matched: toCount(raw.match_record_counts?.active_auto_matched),
      active_confirmed: toCount(raw.match_record_counts?.active_confirmed),
      active_total: toCount(raw.match_record_counts?.active_total),
      open_needs_review: toCount(raw.match_record_counts?.open_needs_review),
      open_ai_suggested: toCount(raw.match_record_counts?.open_ai_suggested),
      open_unmatched_records: toCount(raw.match_record_counts?.open_unmatched_records),
      historical_rejected: toCount(raw.match_record_counts?.historical_rejected),
    },
    stage_breakdown: {
      stage_1_exact: toCount(raw.stage_breakdown?.stage_1_exact),
      stage_2_amount_date: toCount(raw.stage_breakdown?.stage_2_amount_date),
      stage_3_fuzzy: toCount(raw.stage_breakdown?.stage_3_fuzzy),
      stage_4_ai: toCount(raw.stage_breakdown?.stage_4_ai),
      manual: toCount(raw.stage_breakdown?.manual),
    },
    currencies_detected: Array.isArray(raw.currencies_detected)
      ? raw.currencies_detected.map((c) => String(c).toUpperCase())
      : [],
    has_multiple_currencies: Boolean(raw.has_multiple_currencies),
    has_unknown_currency: Boolean(raw.has_unknown_currency),
    currency_breakdown: Array.isArray(raw.currency_breakdown)
      ? raw.currency_breakdown.map((row) => normalizeCurrencyRow(row))
      : [],
  };
}

export function formatPct(value: string | number | null | undefined): string {
  const num = Number(value ?? 0);
  if (!Number.isFinite(num)) return '0.0%';
  return `${num.toFixed(1)}%`;
}

/**
 * Format signed monetary decimal strings strictly for a single currency without float loss
 * and without calling Intl.NumberFormat on non-ISO codes such as "UNKNOWN".
 */
export function formatSignedDecimalString(value: string | number | null | undefined): string {
  const raw =
    typeof value === 'number'
      ? Number.isFinite(value)
        ? value.toFixed(2)
        : '0.00'
      : String(value ?? '0.00').trim() || '0.00';

  const negative = raw.startsWith('-');
  const unsigned = raw.replace(/^[+-]/, '');
  const [intPartRaw, fracPartRaw = '00'] = unsigned.split('.');
  const digits = intPartRaw.replace(/[^0-9]/g, '') || '0';
  const grouped = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  const frac = (fracPartRaw.replace(/[^0-9]/g, '') + '00').slice(0, 2);
  const isZero = /^0+$/.test(digits) && frac === '00';
  return `${negative && !isZero ? '-' : ''}${grouped}.${frac}`;
}

export function formatMoneyWithCurrency(
  value: string | number | null | undefined,
  currency: string
): string {
  const formatted = formatSignedDecimalString(value);
  const code = (currency || 'UNKNOWN').trim().toUpperCase();
  return `${formatted} ${code}`;
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export function validateReportDateRange(
  dateFrom: string,
  dateTo: string
): { valid: boolean; error: string | null } {
  const from = dateFrom.trim();
  const to = dateTo.trim();

  if (from && !ISO_DATE_RE.test(from)) {
    return { valid: false, error: 'Start date must use YYYY-MM-DD format.' };
  }
  if (to && !ISO_DATE_RE.test(to)) {
    return { valid: false, error: 'End date must use YYYY-MM-DD format.' };
  }
  if (from && to && from > to) {
    return { valid: false, error: 'Start date cannot be after end date.' };
  }
  return { valid: true, error: null };
}

export function canRoleExportReportCsv(role: WorkspaceRole | null | undefined): boolean {
  return role === 'owner' || role === 'accountant' || role === 'reviewer';
}

export function buildFallbackExportFilename(
  scope: ReportScope = 'full',
  dateFrom?: string,
  dateTo?: string
): string {
  const cleanScope = scope.replace(/[^a-z0-9_-]/gi, '') || 'full';
  const from = dateFrom?.trim();
  const to = dateTo?.trim();
  const dateTag =
    from && to
      ? `${from}_to_${to}`
      : from
      ? `from_${from}`
      : to
      ? `to_${to}`
      : 'all_dates';
  const cleanTag = dateTag.replace(/[^a-z0-9_-]/gi, '');
  return `reconcileiq-report-${cleanScope}-${cleanTag}.csv`;
}

export function sanitizeDownloadFilename(name: string): string {
  const base = name.split(/[/\\]/).pop() ?? '';
  const cleaned = base.replace(/[^a-zA-Z0-9._-]+/g, '');
  if (!cleaned || cleaned === '.' || cleaned === '..') {
    return 'reconcileiq-report.csv';
  }
  return cleaned;
}

export function parseContentDispositionFilename(
  headerValue: string | null,
  fallbackScope: ReportScope = 'full',
  dateFrom?: string,
  dateTo?: string
): string {
  if (headerValue && headerValue.trim()) {
    const extMatch = /filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)/i.exec(headerValue);
    if (extMatch && extMatch[1]) {
      try {
        return sanitizeDownloadFilename(decodeURIComponent(extMatch[1].replace(/^["']|["']$/g, '')));
      } catch {
        return sanitizeDownloadFilename(extMatch[1]);
      }
    }

    const quotedMatch = /filename\s*=\s*"([^"\r\n]+)"/i.exec(headerValue);
    if (quotedMatch && quotedMatch[1]) {
      return sanitizeDownloadFilename(quotedMatch[1]);
    }

    const bareMatch = /filename\s*=\s*([^;\r\n]+)/i.exec(headerValue);
    if (bareMatch && bareMatch[1]) {
      return sanitizeDownloadFilename(bareMatch[1].replace(/^["']|["']$/g, ''));
    }
  }
  return buildFallbackExportFilename(fallbackScope, dateFrom, dateTo);
}

export function triggerBlobDownload(
  blob: Blob,
  filename: string,
  doc: Document | undefined = typeof document !== 'undefined' ? document : undefined
): boolean {
  if (!doc || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
    return false;
  }
  const safeName = sanitizeDownloadFilename(filename);
  const objectUrl = URL.createObjectURL(blob);
  const anchor = doc.createElement('a');
  anchor.href = objectUrl;
  anchor.download = safeName;
  anchor.style.display = 'none';
  doc.body?.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => {
    URL.revokeObjectURL(objectUrl);
  }, 1000);
  return true;
}

export function isReportSummaryEmpty(summary: ReconciliationSummary): boolean {
  return summary.total_bank_transactions === 0 && summary.total_ledger_entries === 0;
}
