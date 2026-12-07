import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Calendar,
  CheckCircle2,
  Download,
  FileBarChart2,
  Info,
  Lock,
  RefreshCw,
} from 'lucide-react';
import { ApiError, apiClient } from '../services/apiClient';
import {
  canRoleExportReportCsv,
  createEmptySummary,
  formatMoneyWithCurrency,
  formatPct,
  isReportSummaryEmpty,
  triggerBlobDownload,
  validateReportDateRange,
} from '../services/reportingViewModel';
import { shouldCommitHydration } from '../services/workspaceState';
import type {
  NavSectionId,
  ReconciliationSummary,
  ReportScope,
  WorkspaceRole,
} from '../types/reconciliation';

interface ReportsViewProps {
  workspaceId: string | null;
  baseCurrency: string;
  userRole: WorkspaceRole | null;
  isLiveConfigured: boolean;
  isAuthenticated: boolean;
  initialSummary?: ReconciliationSummary;
  onNavigate?: (section: NavSectionId) => void;
}

export const ReportsView: React.FC<ReportsViewProps> = ({
  workspaceId,
  baseCurrency,
  userRole,
  isLiveConfigured,
  isAuthenticated,
  initialSummary,
  onNavigate,
}) => {
  const isLiveSession = isLiveConfigured && isAuthenticated;
  const canExportCsv = canRoleExportReportCsv(userRole);

  const [scope, setScope] = useState<ReportScope>('full');
  const [draftDateFrom, setDraftDateFrom] = useState('');
  const [draftDateTo, setDraftDateTo] = useState('');
  const [appliedDateFrom, setAppliedDateFrom] = useState('');
  const [appliedDateTo, setAppliedDateTo] = useState('');
  const [dateValidationError, setDateValidationError] = useState<string | null>(null);

  const [summary, setSummary] = useState<ReconciliationSummary>(
    initialSummary ?? createEmptySummary(workspaceId ?? '', baseCurrency)
  );
  const [isLoading, setIsLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [isExporting, setIsExporting] = useState(false);
  const [exportSuccess, setExportSuccess] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);

  const requestSeqRef = useRef(0);
  const activeWorkspaceRef = useRef<string | null>(workspaceId);
  const exportInFlightRef = useRef(false);

  const fetchSummary = useCallback(
    async (dateFrom: string, dateTo: string, targetWorkspaceId: string | null) => {
      const seq = ++requestSeqRef.current;

      if (!isLiveSession || !targetWorkspaceId) {
        setIsLoading(false);
        setLoadError(null);
        setSummary(initialSummary ?? createEmptySummary(targetWorkspaceId ?? '', baseCurrency));
        return;
      }

      setIsLoading(true);
      setLoadError(null);

      try {
        const fetched = await apiClient.getSummary({
          date_from: dateFrom || undefined,
          date_to: dateTo || undefined,
        });

        if (
          !shouldCommitHydration({
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            targetWorkspaceId,
            activeWorkspaceId: activeWorkspaceRef.current,
          })
        ) {
          return;
        }
        setSummary(fetched);
      } catch (err) {
        if (
          !shouldCommitHydration({
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            targetWorkspaceId,
            activeWorkspaceId: activeWorkspaceRef.current,
          })
        ) {
          return;
        }
        const message =
          err instanceof ApiError
            ? err.message
            : err instanceof Error
            ? err.message
            : 'Unable to load workspace reconciliation report summary.';
        setLoadError(message);
      } finally {
        if (
          shouldCommitHydration({
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            targetWorkspaceId,
            activeWorkspaceId: activeWorkspaceRef.current,
          })
        ) {
          setIsLoading(false);
        }
      }
    },
    [baseCurrency, initialSummary, isLiveSession]
  );

  // Reset filters/errors cleanly on workspace switch or sign-out and load fresh workspace summary.
  useEffect(() => {
    activeWorkspaceRef.current = workspaceId;
    requestSeqRef.current += 1;
    exportInFlightRef.current = false;

    setDraftDateFrom('');
    setDraftDateTo('');
    setAppliedDateFrom('');
    setAppliedDateTo('');
    setDateValidationError(null);
    setLoadError(null);
    setExportSuccess(null);
    setExportError(null);
    setIsExporting(false);
    setSummary(createEmptySummary(workspaceId ?? '', baseCurrency));

    void fetchSummary('', '', workspaceId);
  }, [workspaceId, isLiveSession, baseCurrency, fetchSummary]);

  const handleApplyDateFilter = (e: React.FormEvent) => {
    e.preventDefault();
    const validation = validateReportDateRange(draftDateFrom, draftDateTo);
    if (!validation.valid) {
      setDateValidationError(validation.error);
      return;
    }
    setDateValidationError(null);
    setExportSuccess(null);
    setExportError(null);
    const nextFrom = draftDateFrom.trim();
    const nextTo = draftDateTo.trim();
    setAppliedDateFrom(nextFrom);
    setAppliedDateTo(nextTo);
    void fetchSummary(nextFrom, nextTo, workspaceId);
  };

  const handleResetDateFilter = () => {
    setDraftDateFrom('');
    setDraftDateTo('');
    setAppliedDateFrom('');
    setAppliedDateTo('');
    setDateValidationError(null);
    setExportSuccess(null);
    setExportError(null);
    void fetchSummary('', '', workspaceId);
  };

  const handleExportClick = async () => {
    if (exportInFlightRef.current || isExporting) return;
    if (!canExportCsv) return;

    const validation = validateReportDateRange(appliedDateFrom, appliedDateTo);
    if (!validation.valid) {
      setExportError(validation.error);
      return;
    }

    const seqAtStart = requestSeqRef.current;
    const workspaceAtStart = activeWorkspaceRef.current;
    exportInFlightRef.current = true;
    setIsExporting(true);
    setExportSuccess(null);
    setExportError(null);

    try {
      const result = await apiClient.exportReportCsv({
        scope,
        date_from: appliedDateFrom || undefined,
        date_to: appliedDateTo || undefined,
      });

      if (
        !shouldCommitHydration({
          requestSeq: seqAtStart,
          currentSeq: requestSeqRef.current,
          targetWorkspaceId: workspaceAtStart,
          activeWorkspaceId: activeWorkspaceRef.current,
        })
      ) {
        return;
      }

      triggerBlobDownload(result.blob, result.filename);
      setExportSuccess(`Downloaded ${result.filename}`);
    } catch (err) {
      if (
        !shouldCommitHydration({
          requestSeq: seqAtStart,
          currentSeq: requestSeqRef.current,
          targetWorkspaceId: workspaceAtStart,
          activeWorkspaceId: activeWorkspaceRef.current,
        })
      ) {
        return;
      }
      if (err instanceof ApiError) {
        if (err.kind === 'forbidden') {
          setExportError(
            'Access denied (403): CSV exports require owner, accountant, or reviewer permissions.'
          );
        } else if (err.kind === 'validation') {
          setExportError(`Invalid export parameters (422): ${err.message}`);
        } else if (err.kind === 'unauthorized') {
          setExportError('Authentication required (401): Please sign in before exporting CSVs.');
        } else {
          setExportError(err.message);
        }
      } else {
        setExportError(err instanceof Error ? err.message : 'Unable to export CSV report.');
      }
    } finally {
      exportInFlightRef.current = false;
      setIsExporting(false);
    }
  };

  const hasDateFilter = Boolean(appliedDateFrom || appliedDateTo);
  const isEmpty = !isLoading && !loadError && isReportSummaryEmpty(summary);
  const ledgerRateNum = Math.max(
    0,
    Math.min(100, Number(summary.ledger_reconciliation_rate_pct) || 0)
  );
  const stageRows = [
    { key: 'stage_1_exact', label: 'Stage 1 · Exact Reference & Amount', count: summary.stage_breakdown.stage_1_exact },
    { key: 'stage_2_amount_date', label: 'Stage 2 · Amount & Date Window', count: summary.stage_breakdown.stage_2_amount_date },
    { key: 'stage_3_fuzzy', label: 'Stage 3 · Fuzzy Counterparty', count: summary.stage_breakdown.stage_3_fuzzy },
    { key: 'stage_4_ai', label: 'Stage 4 · Gemini AI Assisted', count: summary.stage_breakdown.stage_4_ai },
    { key: 'manual', label: 'Manual Confirmation', count: summary.stage_breakdown.manual },
  ];
  const totalStageAttributed = stageRows.reduce((acc, row) => acc + row.count, 0);

  return (
    <div className="space-y-6">
      {/* Header + Export Controls */}
      <section className="rq-card-pad">
        <div className="rq-card-header">
          <div className="min-w-0">
            <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
              Reconciliation Reports &amp; CSV Export
            </h2>
            <p className="mt-1 text-xs text-[#A7A69E]">
              Workspace-scoped reconciliation performance, ledger coverage, currency-separated exposures, and streaming CSV schedules.
            </p>
          </div>

          {canExportCsv ? (
            <div className="flex flex-col sm:flex-row sm:items-center gap-3 w-full sm:w-auto shrink-0">
              <select
                value={scope}
                onChange={(e) => {
                  setScope(e.target.value as ReportScope);
                  setExportSuccess(null);
                  setExportError(null);
                }}
                disabled={isExporting}
                aria-label="Select report export scope"
                className="rq-select w-full sm:w-56"
              >
                <option value="full">Full Reconciliation Report</option>
                <option value="matched">Matched Transactions Only</option>
                <option value="unmatched">Unmatched Transactions Only</option>
                <option value="review">Pending Review Queue</option>
              </select>

              <button
                type="button"
                onClick={handleExportClick}
                disabled={isExporting}
                aria-busy={isExporting}
                className="rq-btn-primary w-full sm:w-auto"
              >
                <Download className="h-3.5 w-3.5" />
                <span>{isExporting ? 'Exporting CSV...' : 'Export CSV'}</span>
              </button>
            </div>
          ) : (
            <div
              data-testid="viewer-export-restriction"
              className="flex items-center gap-2 rounded-lg border border-[#D6C5A5]/20 bg-[#171817] px-3.5 py-2 text-xs text-[#A7A69E] shrink-0"
            >
              <Lock className="h-3.5 w-3.5 text-[#D6C5A5]" />
              <span>
                {isLiveSession
                  ? 'Viewer role: CSV export requires owner, accountant, or reviewer access.'
                  : 'Sign in with owner, accountant, or reviewer access to export CSV reports.'}
              </span>
            </div>
          )}
        </div>

        {/* Date Filter Bar */}
        <form
          onSubmit={handleApplyDateFilter}
          className="mt-4 flex flex-col gap-3 rounded-lg border border-[#D6C5A5]/10 bg-[#171817] p-3.5 lg:flex-row lg:items-end lg:justify-between"
        >
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:flex lg:items-end lg:gap-3">
            <div>
              <label htmlFor="report-date-from" className="block text-[11px] font-medium text-[#A7A69E]">
                Transaction Date From
              </label>
              <div className="relative mt-1">
                <Calendar className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#A7A69E]" />
                <input
                  id="report-date-from"
                  type="date"
                  value={draftDateFrom}
                  onChange={(e) => {
                    setDraftDateFrom(e.target.value);
                    setDateValidationError(null);
                  }}
                  className="rq-input pl-9 font-mono"
                />
              </div>
            </div>

            <div>
              <label htmlFor="report-date-to" className="block text-[11px] font-medium text-[#A7A69E]">
                Transaction Date To
              </label>
              <div className="relative mt-1">
                <Calendar className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#A7A69E]" />
                <input
                  id="report-date-to"
                  type="date"
                  value={draftDateTo}
                  onChange={(e) => {
                    setDraftDateTo(e.target.value);
                    setDateValidationError(null);
                  }}
                  className="rq-input pl-9 font-mono"
                />
              </div>
            </div>

            <div className="flex items-center gap-2 sm:col-span-2 lg:col-span-1">
              <button type="submit" disabled={isLoading} className="rq-btn-secondary">
                <span>Apply Dates</span>
              </button>
              {(draftDateFrom || draftDateTo || hasDateFilter) && (
                <button
                  type="button"
                  onClick={handleResetDateFilter}
                  disabled={isLoading}
                  className="rq-btn-secondary"
                >
                  <span>Clear</span>
                </button>
              )}
            </div>
          </div>

          <div className="flex items-start gap-2 text-[11px] text-[#A7A69E] lg:max-w-md lg:text-right">
            <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#D6C5A5] lg:order-2" />
            <span>
              Date filter semantics:{' '}
              {hasDateFilter
                ? `${appliedDateFrom || 'earliest'} → ${appliedDateTo || 'latest'}`
                : 'All workspace dates'}{' '}
              · Bank &amp; match metrics filter by{' '}
              <span className="font-mono text-[#F3EBDD]">
                {summary.date_filter_semantics.bank_and_match_date_field}
              </span>
              ; ledger metrics filter by{' '}
              <span className="font-mono text-[#F3EBDD]">
                {summary.date_filter_semantics.ledger_date_field}
              </span>
              .
            </span>
          </div>
        </form>

        {dateValidationError && (
          <div className="mt-3 rounded-lg border border-[#C79248]/40 bg-[#171817] px-4 py-2.5 text-xs text-[#C79248]">
            {dateValidationError}
          </div>
        )}

        {exportSuccess && (
          <div className="mt-3 flex items-center gap-2 rounded-lg border border-[#4F8A6B]/40 bg-[#171817] px-4 py-2.5 text-xs text-[#4F8A6B]">
            <CheckCircle2 className="h-4 w-4 shrink-0" />
            <span>{exportSuccess}</span>
          </div>
        )}

        {exportError && (
          <div
            role="alert"
            className="mt-3 flex items-start gap-2 rounded-lg border border-[#B85C52]/40 bg-[#171817] px-4 py-2.5 text-xs text-[#B85C52]"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{exportError}</span>
          </div>
        )}

        {loadError && (
          <div
            role="alert"
            className="mt-4 flex flex-col gap-3 rounded-lg border border-[#B85C52]/40 bg-[#171817] px-4 py-3 text-xs sm:flex-row sm:items-center sm:justify-between"
          >
            <div className="flex items-start gap-2 text-[#B85C52]">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{loadError}</span>
            </div>
            <button
              type="button"
              onClick={() => void fetchSummary(appliedDateFrom, appliedDateTo, workspaceId)}
              className="rq-btn-secondary self-start sm:self-auto"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              <span>Retry</span>
            </button>
          </div>
        )}

        {/* Bank Transaction KPI Strip */}
        <div className="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {[
            {
              label: 'Total Bank Lines',
              value: isLoading ? '—' : summary.total_bank_transactions.toLocaleString(),
              sub: `Base currency: ${summary.workspace_base_currency}`,
              accent: 'text-[#F3EBDD]',
            },
            {
              label: 'Matched Volume',
              value: isLoading ? '—' : summary.matched_transactions.toLocaleString(),
              sub: `${summary.auto_matched_transactions.toLocaleString()} auto · ${summary.confirmed_transactions.toLocaleString()} confirmed`,
              accent: 'text-[#4F8A6B]',
            },
            {
              label: 'Pending Review Queue',
              value: isLoading ? '—' : summary.needs_review_transactions.toLocaleString(),
              sub: `${summary.needs_review_only_transactions.toLocaleString()} review · ${summary.ai_suggested_transactions.toLocaleString()} AI suggested`,
              accent: 'text-[#C79248]',
            },
            {
              label: 'Unmatched Exceptions',
              value: isLoading ? '—' : summary.unmatched_transactions.toLocaleString(),
              sub: 'Current unmatched bank lines only',
              accent: 'text-[#B85C52]',
            },
          ].map((item) => (
            <div
              key={item.label}
              className="rounded-lg border border-[#D6C5A5]/10 bg-[#171817] p-4 sm:p-5 flex flex-col justify-between h-full"
            >
              <div className="text-xs text-[#A7A69E]">{item.label}</div>
              <div className={`mt-2 font-mono text-2xl font-medium tabular-nums ${item.accent}`}>
                {item.value}
              </div>
              <div className="mt-2 text-[11px] text-[#A7A69E]">{item.sub}</div>
            </div>
          ))}
        </div>
      </section>

      {isLoading ? (
        <section className="rq-card-pad py-12 text-center text-xs text-[#A7A69E]">
          Loading backend reconciliation report aggregations...
        </section>
      ) : isEmpty ? (
        <section className="rq-card rq-empty-state">
          <FileBarChart2 className="h-7 w-7 text-[#D6C5A5]/60" />
          <h3 className="mt-3 text-sm font-medium text-[#F3EBDD]">
            {hasDateFilter
              ? 'No Transactions Match the Selected Date Range'
              : 'No Reconciliation Data Available Yet'}
          </h3>
          <p className="mt-1 max-w-lg text-xs text-[#A7A69E] leading-relaxed">
            {hasDateFilter
              ? 'Try widening or clearing your transaction date filters to inspect workspace totals.'
              : isLiveSession
              ? 'Import bank statements and ledger entries in Imports, then run reconciliation to generate live reports.'
              : 'Connect a live FastAPI backend and sign in to view workspace-scoped PostgreSQL reports.'}
          </p>
          {hasDateFilter ? (
            <button type="button" onClick={handleResetDateFilter} className="rq-btn-secondary mt-4">
              Clear Date Filters
            </button>
          ) : onNavigate ? (
            <button
              type="button"
              onClick={() => onNavigate('imports')}
              className="rq-btn-primary mt-4"
            >
              Open Imports
            </button>
          ) : null}
        </section>
      ) : (
        <>
          {/* Reconciliation Performance & Ledger Coverage */}
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <section className="rq-card-pad space-y-5">
              <div className="border-b border-[#D6C5A5]/10 pb-3">
                <h3 className="font-display text-lg font-semibold text-[#F3EBDD]">
                  Reconciliation Performance
                </h3>
                <p className="mt-0.5 text-xs text-[#A7A69E]">
                  Current-state bank line coverage across authoritative statuses.
                </p>
              </div>

              <div>
                <div className="flex items-baseline justify-between text-xs">
                  <span className="text-[#A7A69E]">Bank Reconciliation Rate</span>
                  <span className="font-mono text-base font-medium text-[#D6C5A5] tabular-nums">
                    {formatPct(summary.reconciliation_rate_pct)}
                  </span>
                </div>
                <div className="mt-2 h-2.5 w-full overflow-hidden rounded-full bg-[#171817]">
                  <div
                    className="h-full bg-[#D6C5A5] transition-all duration-300"
                    style={{ width: `${summary.reconciliation_progress_pct}%` }}
                  />
                </div>
                <p className="mt-2 text-[11px] text-[#A7A69E]">
                  Formula: (Auto Matched + Confirmed Bank Lines) ÷ Total Bank Lines in scope.
                </p>
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                {(
                  [
                    ['Auto Matched', summary.bank_status_counts.auto_matched],
                    ['Confirmed', summary.bank_status_counts.confirmed],
                    ['Needs Review', summary.bank_status_counts.needs_review],
                    ['AI Suggested', summary.bank_status_counts.ai_suggested],
                    ['Unmatched', summary.bank_status_counts.unmatched],
                    ['Rejected Status', summary.bank_status_counts.rejected],
                  ] as const
                ).map(([label, count]) => (
                  <div
                    key={label}
                    className="rounded-lg border border-[#D6C5A5]/10 bg-[#171817] px-3 py-2.5"
                  >
                    <div className="text-[11px] text-[#A7A69E]">{label}</div>
                    <div className="mt-1 font-mono text-sm font-medium text-[#F3EBDD] tabular-nums">
                      {count.toLocaleString()}
                    </div>
                  </div>
                ))}
              </div>
            </section>

            <section className="rq-card-pad space-y-5">
              <div className="border-b border-[#D6C5A5]/10 pb-3">
                <h3 className="font-display text-lg font-semibold text-[#F3EBDD]">
                  Ledger Reconciliation Metrics
                </h3>
                <p className="mt-0.5 text-xs text-[#A7A69E]">
                  Counterpart general ledger settlement coverage and invoice payment state.
                </p>
              </div>

              <div>
                <div className="flex items-baseline justify-between text-xs">
                  <span className="text-[#A7A69E]">Ledger Reconciliation Rate</span>
                  <span className="font-mono text-base font-medium text-[#4F8A6B] tabular-nums">
                    {formatPct(summary.ledger_reconciliation_rate_pct)}
                  </span>
                </div>
                <div className="mt-2 h-2.5 w-full overflow-hidden rounded-full bg-[#171817]">
                  <div
                    className="h-full bg-[#4F8A6B] transition-all duration-300"
                    style={{ width: `${ledgerRateNum}%` }}
                  />
                </div>
                <p className="mt-2 text-[11px] text-[#A7A69E]">
                  {summary.reconciled_ledger_entries.toLocaleString()} reconciled ·{' '}
                  {summary.unreconciled_ledger_entries.toLocaleString()} unreconciled of{' '}
                  {summary.total_ledger_entries.toLocaleString()} total entries.
                </p>
              </div>

              <div className="grid grid-cols-3 gap-3">
                {(
                  [
                    ['Open', summary.ledger_payment_status_counts.open, 'text-[#B85C52]'],
                    ['Partial', summary.ledger_payment_status_counts.partial, 'text-[#C79248]'],
                    ['Paid', summary.ledger_payment_status_counts.paid, 'text-[#4F8A6B]'],
                  ] as const
                ).map(([label, count, colorClass]) => (
                  <div
                    key={label}
                    className="rounded-lg border border-[#D6C5A5]/10 bg-[#171817] px-3 py-2.5"
                  >
                    <div className="text-[11px] text-[#A7A69E]">Payment: {label}</div>
                    <div className={`mt-1 font-mono text-sm font-medium tabular-nums ${colorClass}`}>
                      {count.toLocaleString()}
                    </div>
                  </div>
                ))}
              </div>
            </section>
          </div>

          {/* Match Stage Breakdown + Match Record Separation */}
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
            <section className="lg:col-span-7 rq-card-pad">
              <div className="border-b border-[#D6C5A5]/10 pb-3">
                <h3 className="font-display text-lg font-semibold text-[#F3EBDD]">
                  Active Match Stage Breakdown
                </h3>
                <p className="mt-0.5 text-xs text-[#A7A69E]">
                  Distinct matched bank lines attributed by deterministic, Stage 4 AI, or manual confirmation stage.
                </p>
              </div>

              <div className="mt-4 space-y-3.5">
                {stageRows.map((row) => {
                  const pct =
                    totalStageAttributed > 0 ? (row.count / totalStageAttributed) * 100 : 0;
                  return (
                    <div key={row.key} className="space-y-1.5">
                      <div className="flex items-baseline justify-between gap-4 text-xs">
                        <span className="text-[#F3EBDD]">{row.label}</span>
                        <span className="font-mono text-[#D6C5A5] tabular-nums shrink-0">
                          {row.count.toLocaleString()} ({pct.toFixed(1)}%)
                        </span>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-[#171817]">
                        <div
                          className="h-full bg-[#D6C5A5]"
                          style={{ width: `${Math.min(100, pct)}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>

            <section className="lg:col-span-5 rq-card-pad flex flex-col justify-between gap-4">
              <div>
                <div className="border-b border-[#D6C5A5]/10 pb-3">
                  <h3 className="font-display text-lg font-semibold text-[#F3EBDD]">
                    Match Record Lifecycle Counts
                  </h3>
                  <p className="mt-0.5 text-xs text-[#A7A69E]">
                    Separates active and open queue records from historical rejected attempts.
                  </p>
                </div>

                <div className="mt-4 divide-y divide-[#D6C5A5]/10 text-xs">
                  <div className="flex justify-between py-2.5">
                    <span className="text-[#A7A69E]">Active Auto-Matched</span>
                    <span className="font-mono text-[#4F8A6B] tabular-nums">
                      {summary.match_record_counts.active_auto_matched.toLocaleString()}
                    </span>
                  </div>
                  <div className="flex justify-between py-2.5">
                    <span className="text-[#A7A69E]">Active Confirmed</span>
                    <span className="font-mono text-[#4F8A6B] tabular-nums">
                      {summary.match_record_counts.active_confirmed.toLocaleString()}
                    </span>
                  </div>
                  <div className="flex justify-between py-2.5">
                    <span className="text-[#A7A69E]">Open Needs Review</span>
                    <span className="font-mono text-[#C79248] tabular-nums">
                      {summary.match_record_counts.open_needs_review.toLocaleString()}
                    </span>
                  </div>
                  <div className="flex justify-between py-2.5">
                    <span className="text-[#A7A69E]">Open AI Suggested</span>
                    <span className="font-mono text-[#C79248] tabular-nums">
                      {summary.match_record_counts.open_ai_suggested.toLocaleString()}
                    </span>
                  </div>
                  <div className="flex justify-between py-2.5">
                    <span className="text-[#A7A69E]">Open Unmatched Match Records</span>
                    <span className="font-mono text-[#F3EBDD] tabular-nums">
                      {summary.match_record_counts.open_unmatched_records.toLocaleString()}
                    </span>
                  </div>
                  <div className="flex justify-between py-2.5">
                    <span className="text-[#F3EBDD] font-medium">
                      Historical Rejected Matches
                    </span>
                    <span className="font-mono text-[#A7A69E] tabular-nums">
                      {summary.match_record_counts.historical_rejected.toLocaleString()}
                    </span>
                  </div>
                </div>
              </div>

              <div className="rounded-lg border border-[#D6C5A5]/15 bg-[#171817] px-3.5 py-2.5 text-[11px] text-[#A7A69E] leading-relaxed">
                Historical rejected records preserve decision history when a reviewer rejects a candidate. Rejected bank lines return to <span className="font-mono text-[#F3EBDD]">unmatched</span> and are never double-counted.
              </div>
            </section>
          </div>

          {/* Currency-Separated Financial Summaries */}
          <section className="rq-card-pad space-y-4">
            <div className="rq-card-header">
              <div>
                <h3 className="font-display text-lg font-semibold text-[#F3EBDD]">
                  Currency-Separated Financial Exposure
                </h3>
                <p className="mt-0.5 text-xs text-[#A7A69E]">
                  Inflows, signed outflows, net totals, and unreconciled exposures grouped strictly per currency without cross-currency mixing.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {summary.has_multiple_currencies && (
                  <span className="rounded border border-[#D6C5A5]/30 bg-[#171817] px-2.5 py-1 text-[11px] text-[#D6C5A5]">
                    Multi-Currency Workspace · Isolated Totals
                  </span>
                )}
                {summary.has_unknown_currency && (
                  <span className="rounded border border-[#C79248]/40 bg-[#C79248]/12 px-2.5 py-1 text-[11px] text-[#C79248]">
                    Unknown Currency Present · Auto-Match Blocked
                  </span>
                )}
              </div>
            </div>

            {summary.has_unknown_currency && (
              <div className="flex items-start gap-2.5 rounded-lg border border-[#C79248]/35 bg-[#171817] px-4 py-3 text-xs text-[#C79248]">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>
                  Transactions with ambiguous or missing ISO currency metadata are isolated under{' '}
                  <span className="font-mono font-semibold">UNKNOWN</span> and excluded from automatic matching stages.
                </span>
              </div>
            )}

            {summary.currency_breakdown.length === 0 ? (
              <div className="rounded-lg border border-[#D6C5A5]/10 bg-[#171817] p-6 text-center text-xs text-[#A7A69E]">
                No currency-tagged financial rows in the current date window.
              </div>
            ) : (
              <div className="overflow-x-auto rounded-lg border border-[#D6C5A5]/10">
                <table className="rq-table">
                  <thead className="rq-thead">
                    <tr>
                      <th className="rq-th">Currency</th>
                      <th className="rq-th text-right">Bank Rows (Open)</th>
                      <th className="rq-th text-right">Bank Inflows</th>
                      <th className="rq-th text-right">Bank Outflows</th>
                      <th className="rq-th text-right">Bank Net</th>
                      <th className="rq-th text-right">Unreconciled Bank Net</th>
                      <th className="rq-th text-right">Ledger Rows (Open)</th>
                      <th className="rq-th text-right">Ledger Net</th>
                      <th className="rq-th text-right">Unreconciled Ledger Net</th>
                    </tr>
                  </thead>
                  <tbody>
                    {summary.currency_breakdown.map((row) => (
                      <tr
                        key={row.currency}
                        className="border-b border-[#D6C5A5]/8 bg-[#171817] hover:bg-[#2C2D28]/50"
                      >
                        <td className="rq-td whitespace-nowrap">
                          <span
                            className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-[11px] font-medium ${
                              row.is_unknown_currency
                                ? 'border-[#C79248]/40 bg-[#C79248]/12 text-[#C79248]'
                                : 'border-[#D6C5A5]/25 bg-[#242521] text-[#D6C5A5]'
                            }`}
                          >
                            {row.currency}
                          </span>
                        </td>
                        <td className="rq-td text-right font-mono tabular-nums text-[#F3EBDD]">
                          {row.bank_transaction_count.toLocaleString()}{' '}
                          <span className="text-[#A7A69E]">
                            ({row.unreconciled_bank_count.toLocaleString()})
                          </span>
                        </td>
                        <td className="rq-td text-right font-mono tabular-nums text-[#4F8A6B]">
                          {formatMoneyWithCurrency(row.bank_inflows, row.currency)}
                        </td>
                        <td className="rq-td text-right font-mono tabular-nums text-[#B85C52]">
                          {formatMoneyWithCurrency(row.bank_outflows, row.currency)}
                        </td>
                        <td className="rq-td text-right font-mono tabular-nums text-[#F3EBDD]">
                          {formatMoneyWithCurrency(row.bank_net_amount, row.currency)}
                        </td>
                        <td className="rq-td text-right font-mono tabular-nums text-[#C79248]">
                          {formatMoneyWithCurrency(row.unreconciled_bank_net_amount, row.currency)}
                        </td>
                        <td className="rq-td text-right font-mono tabular-nums text-[#F3EBDD]">
                          {row.ledger_entry_count.toLocaleString()}{' '}
                          <span className="text-[#A7A69E]">
                            ({row.unreconciled_ledger_count.toLocaleString()})
                          </span>
                        </td>
                        <td className="rq-td text-right font-mono tabular-nums text-[#F3EBDD]">
                          {formatMoneyWithCurrency(row.ledger_net_amount, row.currency)}
                        </td>
                        <td className="rq-td text-right font-mono tabular-nums text-[#C79248]">
                          {formatMoneyWithCurrency(row.unreconciled_ledger_net_amount, row.currency)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
};
