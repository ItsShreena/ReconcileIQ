import type {
  BankLine,
  BankLineStatus,
  LedgerEntry,
  LedgerPaymentStatus,
  LedgerQueryParams,
  TransactionDirection,
  TransactionQueryParams,
  WorkspaceRole,
} from '../types/reconciliation';

export const MANUAL_MATCH_REASON_MIN_LENGTH = 3;
export const MANUAL_MATCH_REASON_MAX_LENGTH = 500;
export const MANUAL_SELECTOR_PAGE_SIZE = 20;

export type ManualBankStatusFilter = 'unmatched' | 'needs_review' | 'ai_suggested' | 'all_eligible';
export type ManualDirectionFilter = 'all' | TransactionDirection;
export type ManualPaymentStatusFilter = 'all' | LedgerPaymentStatus;

export const MANUAL_BANK_STATUS_OPTIONS: { id: ManualBankStatusFilter; label: string }[] = [
  { id: 'unmatched', label: 'Unmatched Only' },
  { id: 'needs_review', label: 'Needs Review' },
  { id: 'ai_suggested', label: 'AI Suggested' },
  { id: 'all_eligible', label: 'All Eligible (Unmatched + Review)' },
];

export const MANUAL_PAYMENT_STATUS_OPTIONS: { id: ManualPaymentStatusFilter; label: string }[] = [
  { id: 'all', label: 'All Unreconciled' },
  { id: 'open', label: 'Open' },
  { id: 'partial', label: 'Partial' },
];

export function canCreateManualMatch(role: WorkspaceRole | null): boolean {
  if (role === null) return false;
  return role === 'owner' || role === 'accountant' || role === 'reviewer';
}

export function isBankLineEligibleForManualMatch(line: BankLine | null | undefined): boolean {
  if (!line || !line.id) return false;
  return line.reconciliation_status !== 'auto_matched' && line.reconciliation_status !== 'confirmed';
}

export function isLedgerEntryEligibleForManualMatch(entry: LedgerEntry | null | undefined): boolean {
  if (!entry || !entry.id) return false;
  return !entry.is_reconciled;
}

export function toManualBankQueryParams(params: {
  statusFilter: ManualBankStatusFilter;
  directionFilter: ManualDirectionFilter;
  searchQuery: string;
  page: number;
  pageSize?: number;
}): TransactionQueryParams {
  const limit = Math.min(500, Math.max(1, Math.floor(params.pageSize ?? MANUAL_SELECTOR_PAGE_SIZE)));
  const page = Math.max(0, Math.floor(params.page));
  const q = params.searchQuery.trim();
  const status: BankLineStatus | undefined =
    params.statusFilter === 'all_eligible' ? undefined : params.statusFilter;

  return {
    ...(status ? { status } : {}),
    ...(params.directionFilter !== 'all' ? { direction: params.directionFilter } : {}),
    ...(q ? { q: q.slice(0, 120) } : {}),
    limit,
    offset: page * limit,
  };
}

export function toManualLedgerQueryParams(params: {
  paymentStatusFilter: ManualPaymentStatusFilter;
  searchQuery: string;
  page: number;
  pageSize?: number;
}): LedgerQueryParams {
  const limit = Math.min(500, Math.max(1, Math.floor(params.pageSize ?? MANUAL_SELECTOR_PAGE_SIZE)));
  const page = Math.max(0, Math.floor(params.page));
  const q = params.searchQuery.trim();

  return {
    is_reconciled: false,
    ...(params.paymentStatusFilter !== 'all'
      ? { payment_status: params.paymentStatusFilter }
      : {}),
    ...(q ? { q: q.slice(0, 120) } : {}),
    limit,
    offset: page * limit,
  };
}

export function filterEligibleBankLines(
  lines: BankLine[],
  filters?: {
    statusFilter?: ManualBankStatusFilter;
    directionFilter?: ManualDirectionFilter;
    searchQuery?: string;
  }
): BankLine[] {
  const q = filters?.searchQuery?.trim().toLowerCase() ?? '';
  return lines.filter((line) => {
    if (!isBankLineEligibleForManualMatch(line)) return false;
    if (
      filters?.statusFilter &&
      filters.statusFilter !== 'all_eligible' &&
      line.reconciliation_status !== filters.statusFilter
    ) {
      return false;
    }
    if (
      filters?.directionFilter &&
      filters.directionFilter !== 'all' &&
      line.direction !== filters.directionFilter
    ) {
      return false;
    }
    if (!q) return true;
    return [line.description_raw, line.reference_number, line.external_tx_id].some((val) =>
      Boolean(val && val.toLowerCase().includes(q))
    );
  });
}

export function filterEligibleLedgerEntries(
  entries: LedgerEntry[],
  filters?: {
    paymentStatusFilter?: ManualPaymentStatusFilter;
    searchQuery?: string;
  }
): LedgerEntry[] {
  const q = filters?.searchQuery?.trim().toLowerCase() ?? '';
  return entries.filter((entry) => {
    if (!isLedgerEntryEligibleForManualMatch(entry)) return false;
    if (
      filters?.paymentStatusFilter &&
      filters.paymentStatusFilter !== 'all' &&
      entry.payment_status !== filters.paymentStatusFilter
    ) {
      return false;
    }
    if (!q) return true;
    return [entry.counterparty_name, entry.invoice_reference, entry.entry_identifier].some((val) =>
      Boolean(val && val.toLowerCase().includes(q))
    );
  });
}

export interface ManualReasonValidation {
  valid: boolean;
  trimmed: string;
  error: string | null;
}

export function validateManualMatchReason(reason: string): ManualReasonValidation {
  const trimmed = reason.trim();
  if (trimmed.length < MANUAL_MATCH_REASON_MIN_LENGTH) {
    return {
      valid: false,
      trimmed,
      error: `A non-blank audit reason of at least ${MANUAL_MATCH_REASON_MIN_LENGTH} characters is required by POST /api/v1/matches/manual.`,
    };
  }
  if (trimmed.length > MANUAL_MATCH_REASON_MAX_LENGTH) {
    return {
      valid: false,
      trimmed,
      error: `Reason must not exceed ${MANUAL_MATCH_REASON_MAX_LENGTH} characters.`,
    };
  }
  return {
    valid: true,
    trimmed,
    error: null,
  };
}

export interface ManualComparisonSummary {
  bankAmount: string;
  ledgerAmount: string;
  amountDeltaFormatted: string;
  exactAmountMatch: boolean;
  directionMatch: boolean;
  dateDeltaDays: number | null;
  accountStreamConflict: boolean;
  warnings: string[];
}

export function computeManualComparison(
  bank: BankLine,
  ledger: LedgerEntry
): ManualComparisonSummary {
  const bNum = Number(bank.amount);
  const lNum = Number(ledger.amount);
  const finiteAmounts = Number.isFinite(bNum) && Number.isFinite(lNum);
  const delta = finiteAmounts ? bNum - lNum : NaN;
  const exactAmountMatch =
    bank.amount === ledger.amount || (Number.isFinite(delta) && Math.abs(delta) < 0.005);

  const directionMatch = bank.direction === ledger.direction;

  const bDateMs = Date.parse(bank.tx_date);
  const lDateMs = Date.parse(ledger.tx_date);
  const dateDeltaDays =
    Number.isFinite(bDateMs) && Number.isFinite(lDateMs)
      ? Math.abs(Math.round((bDateMs - lDateMs) / 86400000))
      : null;

  const bAcct = bank.account_identifier?.trim().toLowerCase() ?? '';
  const lAcct = ledger.account_identifier?.trim().toLowerCase() ?? '';
  const accountStreamConflict = Boolean(bAcct && lAcct && bAcct !== lAcct);

  const warnings: string[] = [];
  if (!exactAmountMatch) {
    warnings.push(
      `Signed amount differs (delta ${Number.isFinite(delta) ? delta.toFixed(2) : 'unknown'}). Backend will record the delta without modifying amounts.`
    );
  }
  if (!directionMatch) {
    warnings.push(
      `Transaction direction differs (bank ${bank.direction} vs ledger ${ledger.direction}).`
    );
  }
  if (accountStreamConflict) {
    warnings.push(
      `Account streams differ (${bank.account_identifier} vs ${ledger.account_identifier}).`
    );
  }

  return {
    bankAmount: bank.amount,
    ledgerAmount: ledger.amount,
    amountDeltaFormatted: Number.isFinite(delta) ? delta.toFixed(2) : '—',
    exactAmountMatch,
    directionMatch,
    dateDeltaDays,
    accountStreamConflict,
    warnings,
  };
}

export interface ManualSubmissionValidation {
  valid: boolean;
  error: string | null;
  trimmedReason: string;
}

export function validateManualMatchSubmission(params: {
  bankLine: BankLine | null;
  ledgerEntry: LedgerEntry | null;
  reason: string;
  explicitlyConfirmed: boolean;
  role: WorkspaceRole | null;
  isLiveAuthenticated: boolean;
  isSubmitting: boolean;
}): ManualSubmissionValidation {
  if (params.isSubmitting) {
    return { valid: false, error: 'Manual match submission is already in progress.', trimmedReason: '' };
  }
  if (params.isLiveAuthenticated && !canCreateManualMatch(params.role)) {
    return {
      valid: false,
      error:
        'Viewer role has read-only access and cannot create manual matches.',
      trimmedReason: '',
    };
  }
  if (!params.bankLine || !isBankLineEligibleForManualMatch(params.bankLine)) {
    return {
      valid: false,
      error: 'Select an eligible unmatched or pending-review bank transaction.',
      trimmedReason: '',
    };
  }
  if (!params.ledgerEntry || !isLedgerEntryEligibleForManualMatch(params.ledgerEntry)) {
    return {
      valid: false,
      error: 'Select an eligible unreconciled ledger entry.',
      trimmedReason: '',
    };
  }
  const reasonCheck = validateManualMatchReason(params.reason);
  if (!reasonCheck.valid) {
    return {
      valid: false,
      error: reasonCheck.error,
      trimmedReason: reasonCheck.trimmed,
    };
  }
  if (!params.explicitlyConfirmed) {
    return {
      valid: false,
      error: 'Confirm that you want to link these two records 1-to-1 before submitting.',
      trimmedReason: reasonCheck.trimmed,
    };
  }
  return {
    valid: true,
    error: null,
    trimmedReason: reasonCheck.trimmed,
  };
}

export function shouldApplyWorkspaceFetch(params: {
  requestSeq: number;
  currentSeq: number;
  targetWorkspaceId: string | null;
  activeWorkspaceId: string | null;
}): boolean {
  return (
    params.requestSeq === params.currentSeq &&
    params.targetWorkspaceId === params.activeWorkspaceId
  );
}
