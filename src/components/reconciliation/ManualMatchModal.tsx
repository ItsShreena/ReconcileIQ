import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  Link2,
  RefreshCw,
  Search,
  ShieldAlert,
  X,
} from 'lucide-react';
import { ApiError, apiClient, type AuthSession } from '../../services/apiClient';
import {
  canCreateManualMatch,
  computeManualComparison,
  filterEligibleBankLines,
  filterEligibleLedgerEntries,
  isBankLineEligibleForManualMatch,
  isLedgerEntryEligibleForManualMatch,
  MANUAL_BANK_STATUS_OPTIONS,
  MANUAL_PAYMENT_STATUS_OPTIONS,
  MANUAL_SELECTOR_PAGE_SIZE,
  shouldApplyWorkspaceFetch,
  toManualBankQueryParams,
  toManualLedgerQueryParams,
  validateManualMatchReason,
  validateManualMatchSubmission,
  type ManualBankStatusFilter,
  type ManualDirectionFilter,
  type ManualPaymentStatusFilter,
} from '../../services/manualMatch';
import type { BankLine, LedgerEntry, MatchRecord } from '../../types/reconciliation';

interface ManualMatchModalProps {
  open: boolean;
  initialBankLine: BankLine | null;
  previewTransactions: BankLine[];
  previewLedgerEntries: LedgerEntry[];
  session: AuthSession | null;
  baseCurrency: string;
  onClose: () => void;
  onSuccess: (createdMatch: MatchRecord) => Promise<void> | void;
}

export const ManualMatchModal: React.FC<ManualMatchModalProps> = ({
  open,
  initialBankLine,
  previewTransactions,
  previewLedgerEntries,
  session,
  baseCurrency,
  onClose,
  onSuccess,
}) => {
  const isLiveAuthenticated = apiClient.isLiveConfigured && session !== null;
  const userRole = session?.role ?? null;
  const activeWorkspaceId = session?.workspaceId ?? null;

  const [step, setStep] = useState<'select' | 'confirm'>('select');
  const [selectedBank, setSelectedBank] = useState<BankLine | null>(null);
  const [selectedLedger, setSelectedLedger] = useState<LedgerEntry | null>(null);

  // Bank selector state
  const [bankStatusFilter, setBankStatusFilter] = useState<ManualBankStatusFilter>('unmatched');
  const [bankDirectionFilter, setBankDirectionFilter] = useState<ManualDirectionFilter>('all');
  const [bankSearch, setBankSearch] = useState('');
  const [bankPage, setBankPage] = useState(0);
  const [bankRows, setBankRows] = useState<BankLine[]>([]);
  const [bankLoading, setBankLoading] = useState(false);
  const [bankError, setBankError] = useState<string | null>(null);

  // Ledger selector state
  const [ledgerPaymentFilter, setLedgerPaymentFilter] = useState<ManualPaymentStatusFilter>('all');
  const [ledgerSearch, setLedgerSearch] = useState('');
  const [ledgerPage, setLedgerPage] = useState(0);
  const [ledgerRows, setLedgerRows] = useState<LedgerEntry[]>([]);
  const [ledgerLoading, setLedgerLoading] = useState(false);
  const [ledgerError, setLedgerError] = useState<string | null>(null);

  // Confirmation & submission state
  const [reason, setReason] = useState('');
  const [explicitlyConfirmed, setExplicitlyConfirmed] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<{
    kind: string;
    message: string;
  } | null>(null);

  const bankSeqRef = useRef(0);
  const ledgerSeqRef = useRef(0);
  const activeWorkspaceRef = useRef<string | null>(activeWorkspaceId);
  const submittingRef = useRef(false);

  useEffect(() => {
    activeWorkspaceRef.current = activeWorkspaceId;
  }, [activeWorkspaceId]);

  // Reset modal cleanly when opened/closed or when workspace switches.
  useEffect(() => {
    bankSeqRef.current += 1;
    ledgerSeqRef.current += 1;

    if (!open) {
      setStep('select');
      setSelectedBank(null);
      setSelectedLedger(null);
      setReason('');
      setExplicitlyConfirmed(false);
      setSubmitError(null);
      setBankError(null);
      setLedgerError(null);
      submittingRef.current = false;
      setSubmitting(false);
      return;
    }

    const preselected =
      initialBankLine && isBankLineEligibleForManualMatch(initialBankLine)
        ? initialBankLine
        : null;
    setStep('select');
    setSelectedBank(preselected);
    setSelectedLedger(null);
    setBankStatusFilter(
      preselected &&
        (preselected.reconciliation_status === 'needs_review' ||
          preselected.reconciliation_status === 'ai_suggested')
        ? preselected.reconciliation_status
        : 'unmatched'
    );
    setBankDirectionFilter('all');
    setBankSearch('');
    setBankPage(0);
    setLedgerPaymentFilter('all');
    setLedgerSearch('');
    setLedgerPage(0);
    setReason('');
    setExplicitlyConfirmed(false);
    setSubmitError(null);
  }, [open, initialBankLine, activeWorkspaceId]);

  const loadBankCandidates = useCallback(async () => {
    if (!open) return;
    if (!isLiveAuthenticated) {
      setBankLoading(false);
      setBankError(null);
      const local = filterEligibleBankLines(previewTransactions, {
        statusFilter: bankStatusFilter,
        directionFilter: bankDirectionFilter,
        searchQuery: bankSearch,
      });
      const start = bankPage * MANUAL_SELECTOR_PAGE_SIZE;
      setBankRows(local.slice(start, start + MANUAL_SELECTOR_PAGE_SIZE));
      return;
    }

    const seq = ++bankSeqRef.current;
    const targetWorkspaceId = activeWorkspaceId;
    setBankLoading(true);
    setBankError(null);

    try {
      const params = toManualBankQueryParams({
        statusFilter: bankStatusFilter,
        directionFilter: bankDirectionFilter,
        searchQuery: bankSearch,
        page: bankPage,
        pageSize: MANUAL_SELECTOR_PAGE_SIZE,
      });
      const rows = await apiClient.listTransactions(params);
      if (
        !shouldApplyWorkspaceFetch({
          requestSeq: seq,
          currentSeq: bankSeqRef.current,
          targetWorkspaceId,
          activeWorkspaceId: activeWorkspaceRef.current,
        })
      ) {
        return;
      }
      setBankRows(filterEligibleBankLines(rows));
    } catch (err) {
      if (
        !shouldApplyWorkspaceFetch({
          requestSeq: seq,
          currentSeq: bankSeqRef.current,
          targetWorkspaceId,
          activeWorkspaceId: activeWorkspaceRef.current,
        })
      ) {
        return;
      }
      setBankError(
        err instanceof Error ? err.message : 'Unable to load eligible bank transactions.'
      );
    } finally {
      if (seq === bankSeqRef.current) {
        setBankLoading(false);
      }
    }
  }, [
    open,
    isLiveAuthenticated,
    previewTransactions,
    bankStatusFilter,
    bankDirectionFilter,
    bankSearch,
    bankPage,
    activeWorkspaceId,
  ]);

  const loadLedgerCandidates = useCallback(async () => {
    if (!open) return;
    if (!isLiveAuthenticated) {
      setLedgerLoading(false);
      setLedgerError(null);
      const local = filterEligibleLedgerEntries(previewLedgerEntries, {
        paymentStatusFilter: ledgerPaymentFilter,
        searchQuery: ledgerSearch,
      });
      const start = ledgerPage * MANUAL_SELECTOR_PAGE_SIZE;
      setLedgerRows(local.slice(start, start + MANUAL_SELECTOR_PAGE_SIZE));
      return;
    }

    const seq = ++ledgerSeqRef.current;
    const targetWorkspaceId = activeWorkspaceId;
    setLedgerLoading(true);
    setLedgerError(null);

    try {
      const params = toManualLedgerQueryParams({
        paymentStatusFilter: ledgerPaymentFilter,
        searchQuery: ledgerSearch,
        page: ledgerPage,
        pageSize: MANUAL_SELECTOR_PAGE_SIZE,
      });
      const rows = await apiClient.listLedgerEntries(params);
      if (
        !shouldApplyWorkspaceFetch({
          requestSeq: seq,
          currentSeq: ledgerSeqRef.current,
          targetWorkspaceId,
          activeWorkspaceId: activeWorkspaceRef.current,
        })
      ) {
        return;
      }
      setLedgerRows(filterEligibleLedgerEntries(rows));
    } catch (err) {
      if (
        !shouldApplyWorkspaceFetch({
          requestSeq: seq,
          currentSeq: ledgerSeqRef.current,
          targetWorkspaceId,
          activeWorkspaceId: activeWorkspaceRef.current,
        })
      ) {
        return;
      }
      setLedgerError(
        err instanceof Error ? err.message : 'Unable to load eligible ledger entries.'
      );
    } finally {
      if (seq === ledgerSeqRef.current) {
        setLedgerLoading(false);
      }
    }
  }, [
    open,
    isLiveAuthenticated,
    previewLedgerEntries,
    ledgerPaymentFilter,
    ledgerSearch,
    ledgerPage,
    activeWorkspaceId,
  ]);

  useEffect(() => {
    void loadBankCandidates();
  }, [loadBankCandidates]);

  useEffect(() => {
    void loadLedgerCandidates();
  }, [loadLedgerCandidates]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !submittingRef.current) {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const rolePermitted = !isLiveAuthenticated || canCreateManualMatch(userRole);
  const reasonCheck = validateManualMatchReason(reason);
  const submissionCheck = validateManualMatchSubmission({
    bankLine: selectedBank,
    ledgerEntry: selectedLedger,
    reason,
    explicitlyConfirmed,
    role: userRole,
    isLiveAuthenticated,
    isSubmitting: submitting,
  });

  const comparison =
    selectedBank && selectedLedger
      ? computeManualComparison(selectedBank, selectedLedger)
      : null;

  const bankHasNext = isLiveAuthenticated
    ? bankRows.length === MANUAL_SELECTOR_PAGE_SIZE
    : filterEligibleBankLines(previewTransactions, {
        statusFilter: bankStatusFilter,
        directionFilter: bankDirectionFilter,
        searchQuery: bankSearch,
      }).length >
      (bankPage + 1) * MANUAL_SELECTOR_PAGE_SIZE;

  const ledgerHasNext = isLiveAuthenticated
    ? ledgerRows.length === MANUAL_SELECTOR_PAGE_SIZE
    : filterEligibleLedgerEntries(previewLedgerEntries, {
        paymentStatusFilter: ledgerPaymentFilter,
        searchQuery: ledgerSearch,
      }).length >
      (ledgerPage + 1) * MANUAL_SELECTOR_PAGE_SIZE;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submittingRef.current) return;

    const check = validateManualMatchSubmission({
      bankLine: selectedBank,
      ledgerEntry: selectedLedger,
      reason,
      explicitlyConfirmed,
      role: userRole,
      isLiveAuthenticated,
      isSubmitting: submittingRef.current,
    });
    if (!check.valid || !selectedBank || !selectedLedger) {
      setSubmitError({ kind: 'validation', message: check.error ?? 'Selection is incomplete.' });
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    setSubmitError(null);

    try {
      const created = await apiClient.createManualMatch(
        selectedBank.id,
        selectedLedger.id,
        check.trimmedReason
      );
      await onSuccess(created);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.kind === 'conflict') {
          setSubmitError({
            kind: 'conflict',
            message: `Conflict (409): ${err.message} Eligible records have been refreshed so you can verify availability.`,
          });
          // Refresh eligible records immediately on 409 conflict
          void loadBankCandidates();
          void loadLedgerCandidates();
        } else if (err.kind === 'forbidden') {
          setSubmitError({ kind: 'forbidden', message: `Permission denied (403): ${err.message}` });
        } else if (err.kind === 'validation') {
          setSubmitError({ kind: 'validation', message: `Validation error (422): ${err.message}` });
        } else {
          setSubmitError({ kind: err.kind, message: err.message });
        }
      } else {
        setSubmitError({
          kind: 'error',
          message: err instanceof Error ? err.message : 'Unable to create manual match.',
        });
      }
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-3 sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-labelledby="manual-match-dialog-title"
    >
      <div
        className="fixed inset-0 bg-black/75 backdrop-blur-[2px]"
        onClick={() => {
          if (!submittingRef.current) onClose();
        }}
        aria-hidden="true"
      />

      <div className="relative z-10 flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-xl border border-[#D6C5A5]/20 bg-[#171817] text-[#F3EBDD]">
        {/* Header */}
        <header className="flex items-start justify-between gap-4 border-b border-[#D6C5A5]/12 bg-[#1D1E1B] px-5 py-4 sm:px-6">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2 text-xs text-[#A7A69E]">
              <span className="text-[#D6C5A5]">Manual 1-to-1 Reconciliation</span>
              <span aria-hidden="true">·</span>
              <span>
                {step === 'select'
                  ? 'Step 1 of 2: Select Eligible Pair'
                  : 'Step 2 of 2: Review Comparison & Confirm'}
              </span>
            </div>
            <h2
              id="manual-match-dialog-title"
              className="mt-1 font-display text-2xl font-semibold tracking-tight text-[#F3EBDD]"
            >
              Manual Match Linking
            </h2>
          </div>

          <button
            type="button"
            disabled={submitting}
            onClick={onClose}
            aria-label="Close manual match dialog"
            className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[#D6C5A5]/20 bg-[#242521] text-[#A7A69E] hover:border-[#D6C5A5]/45 hover:text-[#F3EBDD] disabled:opacity-45 transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </header>

        {!rolePermitted ? (
          <div className="p-6 text-xs text-[#A7A69E] space-y-3">
            <div className="flex items-start gap-2.5 rounded-lg border border-[#D6C5A5]/20 bg-[#242521] p-4 text-[#D6C5A5]">
              <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
              <span>
                Viewer role has read-only access. Manual match creation requires Owner,
                Accountant, or Reviewer permissions.
              </span>
            </div>
          </div>
        ) : step === 'select' ? (
          <>
            {/* Step 1: Side-by-Side Eligible Candidate Selection */}
            <div className="flex-1 overflow-y-auto p-5 sm:p-6">
              <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                {/* Bank Transaction Selector */}
                <section aria-label="Eligible bank transactions" className="rq-card flex flex-col overflow-hidden">
                  <div className="border-b border-[#D6C5A5]/10 bg-[#1D1E1B] p-4 space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      <div>
                        <h3 className="font-display text-lg font-semibold text-[#F3EBDD]">
                          1. Bank Transaction
                        </h3>
                        <p className="text-[11px] text-[#A7A69E]">
                          Excludes auto-matched and confirmed bank lines
                        </p>
                      </div>
                      <button
                        type="button"
                        disabled={bankLoading}
                        onClick={() => void loadBankCandidates()}
                        aria-label="Refresh eligible bank transactions"
                        className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-[#D6C5A5]/20 bg-[#171817] text-[#A7A69E] hover:text-[#F3EBDD] disabled:opacity-45"
                      >
                        <RefreshCw className={`h-3.5 w-3.5 ${bankLoading ? 'animate-spin' : ''}`} />
                      </button>
                    </div>

                    <div className="relative">
                      <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#A7A69E]" />
                      <input
                        type="search"
                        value={bankSearch}
                        onChange={(e) => {
                          setBankSearch(e.target.value);
                          setBankPage(0);
                        }}
                        placeholder="Search description, ref, external ID..."
                        aria-label="Search eligible bank transactions"
                        className="rq-input-search h-9"
                      />
                    </div>

                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                      <select
                        aria-label="Filter bank transaction status"
                        value={bankStatusFilter}
                        onChange={(e) => {
                          setBankStatusFilter(e.target.value as ManualBankStatusFilter);
                          setBankPage(0);
                        }}
                        className="rq-select h-9 w-full"
                      >
                        {MANUAL_BANK_STATUS_OPTIONS.map((opt) => (
                          <option key={opt.id} value={opt.id}>
                            {opt.label}
                          </option>
                        ))}
                      </select>

                      <select
                        aria-label="Filter bank direction"
                        value={bankDirectionFilter}
                        onChange={(e) => {
                          setBankDirectionFilter(e.target.value as ManualDirectionFilter);
                          setBankPage(0);
                        }}
                        className="rq-select h-9 w-full"
                      >
                        <option value="all">All Directions</option>
                        <option value="credit">Credit Only</option>
                        <option value="debit">Debit Only</option>
                      </select>
                    </div>
                  </div>

                  {bankError && (
                    <div className="border-b border-[#B85C52]/30 bg-[#241B19] p-3 text-xs text-[#B85C52]">
                      {bankError}
                    </div>
                  )}

                  <div className="max-h-[320px] flex-1 overflow-y-auto divide-y divide-[#D6C5A5]/8">
                    {bankLoading ? (
                      <div className="p-4 space-y-2.5">
                        {Array.from({ length: 4 }).map((_, i) => (
                          <div key={i} className="h-10 animate-pulse rounded bg-[#2C2D28]" />
                        ))}
                      </div>
                    ) : bankRows.length === 0 ? (
                      <div className="p-6 text-center text-xs text-[#A7A69E]">
                        No eligible bank transactions matched your current filters.
                      </div>
                    ) : (
                      bankRows.map((line) => {
                        const selected = selectedBank?.id === line.id;
                        return (
                          <button
                            key={line.id}
                            type="button"
                            onClick={() => setSelectedBank(line)}
                            className={`w-full text-left px-4 py-3 transition-colors ${
                              selected
                                ? 'bg-[#2E2F29] border-l-0 ring-1 ring-inset ring-[#D6C5A5]/45'
                                : 'hover:bg-[#2C2D28]/60'
                            }`}
                          >
                            <div className="flex items-baseline justify-between gap-3">
                              <span className="truncate text-xs font-medium text-[#F3EBDD]">
                                {line.description_raw}
                              </span>
                              <span className="font-mono text-xs tabular-nums text-[#D6C5A5] shrink-0">
                                {line.amount} · {line.direction}
                              </span>
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[11px] text-[#A7A69E]">
                              <span>{line.tx_date}</span>
                              {line.reference_number && <span>· Ref {line.reference_number}</span>}
                              {line.external_tx_id && <span>· Ext {line.external_tx_id}</span>}
                              <span>· {line.reconciliation_status}</span>
                            </div>
                          </button>
                        );
                      })
                    )}
                  </div>

                  <div className="flex items-center justify-between border-t border-[#D6C5A5]/10 bg-[#1D1E1B] px-3 py-2 text-[11px] text-[#A7A69E]">
                    <span className="font-mono tabular-nums">Page {bankPage + 1}</span>
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        disabled={bankPage === 0 || bankLoading}
                        onClick={() => setBankPage((p) => Math.max(0, p - 1))}
                        className="rq-btn-secondary h-7 px-2 text-[11px]"
                      >
                        <ChevronLeft className="h-3 w-3" />
                        <span>Prev</span>
                      </button>
                      <button
                        type="button"
                        disabled={!bankHasNext || bankLoading}
                        onClick={() => setBankPage((p) => p + 1)}
                        className="rq-btn-secondary h-7 px-2 text-[11px]"
                      >
                        <span>Next</span>
                        <ChevronRight className="h-3 w-3" />
                      </button>
                    </div>
                  </div>
                </section>

                {/* Ledger Entry Selector */}
                <section aria-label="Eligible ledger entries" className="rq-card flex flex-col overflow-hidden">
                  <div className="border-b border-[#D6C5A5]/10 bg-[#1D1E1B] p-4 space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      <div>
                        <h3 className="font-display text-lg font-semibold text-[#F3EBDD]">
                          2. Ledger Entry
                        </h3>
                        <p className="text-[11px] text-[#A7A69E]">
                          Queries <span className="font-mono">is_reconciled=false</span> only
                        </p>
                      </div>
                      <button
                        type="button"
                        disabled={ledgerLoading}
                        onClick={() => void loadLedgerCandidates()}
                        aria-label="Refresh eligible ledger entries"
                        className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-[#D6C5A5]/20 bg-[#171817] text-[#A7A69E] hover:text-[#F3EBDD] disabled:opacity-45"
                      >
                        <RefreshCw className={`h-3.5 w-3.5 ${ledgerLoading ? 'animate-spin' : ''}`} />
                      </button>
                    </div>

                    <div className="relative">
                      <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#A7A69E]" />
                      <input
                        type="search"
                        value={ledgerSearch}
                        onChange={(e) => {
                          setLedgerSearch(e.target.value);
                          setLedgerPage(0);
                        }}
                        placeholder="Search counterparty, invoice ref, entry ID..."
                        aria-label="Search eligible ledger entries"
                        className="rq-input-search h-9"
                      />
                    </div>

                    <select
                      aria-label="Filter ledger payment status"
                      value={ledgerPaymentFilter}
                      onChange={(e) => {
                        setLedgerPaymentFilter(e.target.value as ManualPaymentStatusFilter);
                        setLedgerPage(0);
                      }}
                      className="rq-select h-9 w-full"
                    >
                      {MANUAL_PAYMENT_STATUS_OPTIONS.map((opt) => (
                        <option key={opt.id} value={opt.id}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  {ledgerError && (
                    <div className="border-b border-[#B85C52]/30 bg-[#241B19] p-3 text-xs text-[#B85C52]">
                      {ledgerError}
                    </div>
                  )}

                  <div className="max-h-[320px] flex-1 overflow-y-auto divide-y divide-[#D6C5A5]/8">
                    {ledgerLoading ? (
                      <div className="p-4 space-y-2.5">
                        {Array.from({ length: 4 }).map((_, i) => (
                          <div key={i} className="h-10 animate-pulse rounded bg-[#2C2D28]" />
                        ))}
                      </div>
                    ) : ledgerRows.length === 0 ? (
                      <div className="p-6 text-center text-xs text-[#A7A69E]">
                        No unreconciled ledger entries matched your current filters.
                      </div>
                    ) : (
                      ledgerRows.map((entry) => {
                        const selected = selectedLedger?.id === entry.id;
                        return (
                          <button
                            key={entry.id}
                            type="button"
                            onClick={() => setSelectedLedger(entry)}
                            className={`w-full text-left px-4 py-3 transition-colors ${
                              selected
                                ? 'bg-[#2E2F29] ring-1 ring-inset ring-[#D6C5A5]/45'
                                : 'hover:bg-[#2C2D28]/60'
                            }`}
                          >
                            <div className="flex items-baseline justify-between gap-3">
                              <span className="truncate text-xs font-medium text-[#F3EBDD]">
                                {entry.counterparty_name}
                              </span>
                              <span className="font-mono text-xs tabular-nums text-[#D6C5A5] shrink-0">
                                {entry.amount} · {entry.direction}
                              </span>
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[11px] text-[#A7A69E]">
                              <span>{entry.tx_date}</span>
                              <span>· {entry.entry_identifier}</span>
                              {entry.invoice_reference && <span>· {entry.invoice_reference}</span>}
                              <span>· {entry.payment_status}</span>
                            </div>
                          </button>
                        );
                      })
                    )}
                  </div>

                  <div className="flex items-center justify-between border-t border-[#D6C5A5]/10 bg-[#1D1E1B] px-3 py-2 text-[11px] text-[#A7A69E]">
                    <span className="font-mono tabular-nums">Page {ledgerPage + 1}</span>
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        disabled={ledgerPage === 0 || ledgerLoading}
                        onClick={() => setLedgerPage((p) => Math.max(0, p - 1))}
                        className="rq-btn-secondary h-7 px-2 text-[11px]"
                      >
                        <ChevronLeft className="h-3 w-3" />
                        <span>Prev</span>
                      </button>
                      <button
                        type="button"
                        disabled={!ledgerHasNext || ledgerLoading}
                        onClick={() => setLedgerPage((p) => p + 1)}
                        className="rq-btn-secondary h-7 px-2 text-[11px]"
                      >
                        <span>Next</span>
                        <ChevronRight className="h-3 w-3" />
                      </button>
                    </div>
                  </div>
                </section>
              </div>
            </div>

            {/* Step 1 Footer */}
            <footer className="flex flex-col gap-3 border-t border-[#D6C5A5]/12 bg-[#1D1E1B] px-5 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-6">
              <div className="min-w-0 text-xs text-[#A7A69E] space-y-1">
                <div className="truncate">
                  Bank:{' '}
                  <span className="text-[#F3EBDD]">
                    {selectedBank
                      ? `${selectedBank.description_raw} (${selectedBank.amount})`
                      : 'None selected'}
                  </span>
                </div>
                <div className="truncate">
                  Ledger:{' '}
                  <span className="text-[#F3EBDD]">
                    {selectedLedger
                      ? `${selectedLedger.counterparty_name} (${selectedLedger.amount})`
                      : 'None selected'}
                  </span>
                </div>
              </div>

              <div className="flex items-center justify-end gap-2.5 shrink-0">
                <button type="button" onClick={onClose} className="rq-btn-secondary">
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={
                    !isBankLineEligibleForManualMatch(selectedBank) ||
                    !isLedgerEntryEligibleForManualMatch(selectedLedger)
                  }
                  onClick={() => {
                    setSubmitError(null);
                    setExplicitlyConfirmed(false);
                    setStep('confirm');
                  }}
                  className="rq-btn-primary"
                >
                  <span>Review &amp; Confirm</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </footer>
          </>
        ) : (
          /* Step 2: Final Side-by-Side Comparison, Audit Reason & Confirmation */
          <form onSubmit={handleSubmit} className="flex flex-1 flex-col overflow-hidden">
            <div className="flex-1 overflow-y-auto p-5 sm:p-6 space-y-5">
              {selectedBank && selectedLedger && comparison && (
                <>
                  {/* Comparison Summary Strip */}
                  <div className="rq-card overflow-hidden">
                    <div className="grid grid-cols-1 divide-y divide-[#D6C5A5]/10 sm:grid-cols-3 sm:divide-x sm:divide-y-0">
                      <div className="p-3.5">
                        <div className="text-xs text-[#A7A69E]">Amount Delta (Bank − Ledger)</div>
                        <div
                          className={`mt-1 font-mono text-lg font-semibold tabular-nums ${
                            comparison.exactAmountMatch ? 'text-[#4F8A6B]' : 'text-[#C79248]'
                          }`}
                        >
                          {comparison.amountDeltaFormatted} {baseCurrency}
                        </div>
                      </div>

                      <div className="p-3.5">
                        <div className="text-xs text-[#A7A69E]">Direction Parity</div>
                        <div
                          className={`mt-1 font-mono text-lg font-semibold ${
                            comparison.directionMatch ? 'text-[#4F8A6B]' : 'text-[#C79248]'
                          }`}
                        >
                          {comparison.directionMatch
                            ? `Matched (${selectedBank.direction})`
                            : `${selectedBank.direction} vs ${selectedLedger.direction}`}
                        </div>
                      </div>

                      <div className="p-3.5">
                        <div className="text-xs text-[#A7A69E]">Settlement Date Delta</div>
                        <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-[#F3EBDD]">
                          {comparison.dateDeltaDays !== null
                            ? `${comparison.dateDeltaDays} day(s)`
                            : '—'}
                        </div>
                      </div>
                    </div>
                  </div>

                  {comparison.warnings.length > 0 && (
                    <div className="rounded-lg border border-[#C79248]/45 bg-[#242521] p-3.5 space-y-1.5 text-xs text-[#C79248]">
                      <div className="flex items-center gap-2 font-medium">
                        <AlertTriangle className="h-4 w-4 shrink-0" />
                        <span>Financial or Stream Differences Detected</span>
                      </div>
                      <ul className="list-disc pl-5 space-y-0.5">
                        {comparison.warnings.map((w, idx) => (
                          <li key={idx}>{w}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {/* Side-by-Side Details */}
                  <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
                    <div className="rq-card-pad space-y-2.5">
                      <h3 className="font-display text-lg font-semibold text-[#F3EBDD] border-b border-[#D6C5A5]/10 pb-2">
                        Selected Bank Transaction
                      </h3>
                      <dl className="divide-y divide-[#D6C5A5]/8 text-xs">
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Description</dt>
                          <dd className="text-[#F3EBDD] text-right break-words">
                            {selectedBank.description_raw}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Amount &amp; Direction</dt>
                          <dd className="font-mono tabular-nums text-[#F3EBDD]">
                            {selectedBank.amount} ({selectedBank.direction})
                          </dd>
                        </div>
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Date</dt>
                          <dd className="font-mono tabular-nums text-[#F3EBDD]">
                            {selectedBank.tx_date}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Reference / External ID</dt>
                          <dd className="font-mono text-[#F3EBDD] text-right break-all">
                            {selectedBank.reference_number ?? selectedBank.external_tx_id ?? '—'}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Account Stream</dt>
                          <dd className="font-mono text-[#F3EBDD]">
                            {selectedBank.account_identifier ?? '—'}
                          </dd>
                        </div>
                      </dl>
                    </div>

                    <div className="rq-card-pad space-y-2.5">
                      <h3 className="font-display text-lg font-semibold text-[#F3EBDD] border-b border-[#D6C5A5]/10 pb-2">
                        Selected Ledger Entry
                      </h3>
                      <dl className="divide-y divide-[#D6C5A5]/8 text-xs">
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Counterparty</dt>
                          <dd className="text-[#F3EBDD] text-right break-words">
                            {selectedLedger.counterparty_name}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Amount &amp; Direction</dt>
                          <dd className="font-mono tabular-nums text-[#F3EBDD]">
                            {selectedLedger.amount} ({selectedLedger.direction})
                          </dd>
                        </div>
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Entry Date</dt>
                          <dd className="font-mono tabular-nums text-[#F3EBDD]">
                            {selectedLedger.tx_date}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Entry ID / Invoice Ref</dt>
                          <dd className="font-mono text-[#F3EBDD] text-right break-all">
                            {selectedLedger.entry_identifier}
                            {selectedLedger.invoice_reference
                              ? ` · ${selectedLedger.invoice_reference}`
                              : ''}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-3 py-1.5">
                          <dt className="text-[#A7A69E]">Account Stream</dt>
                          <dd className="font-mono text-[#F3EBDD]">
                            {selectedLedger.account_identifier ?? '—'}
                          </dd>
                        </div>
                      </dl>
                    </div>
                  </div>
                </>
              )}

              {/* Mandatory Audit Reason */}
              <div className="rq-card-pad space-y-3">
                <div>
                  <div className="flex items-baseline justify-between gap-2 mb-1.5">
                    <label
                      htmlFor="manual-match-reason"
                      className="text-xs font-medium text-[#F3EBDD]"
                    >
                      Written Audit Reason (Required · minimum 3 non-whitespace characters)
                    </label>
                    <span className="font-mono text-[11px] tabular-nums text-[#A7A69E]">
                      {reasonCheck.trimmed.length}/500
                    </span>
                  </div>
                  <input
                    id="manual-match-reason"
                    type="text"
                    required
                    maxLength={500}
                    disabled={submitting}
                    value={reason}
                    onChange={(e) => {
                      setReason(e.target.value);
                      if (submitError) setSubmitError(null);
                    }}
                    placeholder="Explain why these records are linked manually (stored in Match.decision_reason and AuditEvent)..."
                    className="rq-input"
                  />
                  {!reasonCheck.valid && reason.length > 0 && (
                    <p className="mt-1.5 text-[11px] text-[#C79248]">{reasonCheck.error}</p>
                  )}
                </div>

                <label className="flex items-start gap-2.5 text-xs text-[#F3EBDD] cursor-pointer">
                  <input
                    type="checkbox"
                    disabled={submitting}
                    checked={explicitlyConfirmed}
                    onChange={(e) => {
                      setExplicitlyConfirmed(e.target.checked);
                      if (submitError) setSubmitError(null);
                    }}
                    className="mt-0.5 h-4 w-4 shrink-0 accent-[#D6C5A5]"
                  />
                  <span>
                    {comparison && comparison.warnings.length > 0
                      ? 'I acknowledge the financial, direction, or account-stream differences detected above and confirm linking this bank transaction and ledger entry 1-to-1, marking both as confirmed and reconciled.'
                      : 'I confirm linking this bank transaction and ledger entry 1-to-1, marking both as confirmed and reconciled.'}
                  </span>
                </label>
              </div>

              {submitError && (
                <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between rounded-lg border border-[#B85C52]/45 bg-[#241B19] p-3.5 text-xs text-[#B85C52]">
                  <div className="flex items-start gap-2 min-w-0">
                    <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
                    <span className="min-w-0 break-words">{submitError.message}</span>
                  </div>
                  {submitError.kind === 'conflict' && (
                    <button
                      type="button"
                      onClick={() => {
                        setStep('select');
                        setSelectedBank(null);
                        setSelectedLedger(null);
                        setSubmitError(null);
                      }}
                      className="rq-btn-secondary h-8 px-3 shrink-0"
                    >
                      Select Another Pair
                    </button>
                  )}
                </div>
              )}
            </div>

            {/* Step 2 Footer */}
            <footer className="flex flex-col-reverse gap-2.5 border-t border-[#D6C5A5]/12 bg-[#1D1E1B] px-5 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-6">
              <button
                type="button"
                disabled={submitting}
                onClick={() => {
                  setStep('select');
                  setSubmitError(null);
                }}
                className="rq-btn-secondary"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                <span>Back to Selection</span>
              </button>

              <button
                type="submit"
                disabled={!submissionCheck.valid || submitting}
                className="inline-flex h-10 items-center justify-center gap-2 rounded-lg bg-[#D6C5A5] px-5 text-xs font-semibold text-[#171817] hover:bg-[#E4D6BA] disabled:opacity-45 transition-colors whitespace-nowrap"
              >
                <Link2 className="h-3.5 w-3.5" />
                <span>{submitting ? 'Creating Manual Match...' : 'Confirm & Create Manual Match'}</span>
              </button>
            </footer>
          </form>
        )}
      </div>
    </div>
  );
};
