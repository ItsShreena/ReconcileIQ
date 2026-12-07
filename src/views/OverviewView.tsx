import React from 'react';
import {
  AlertTriangle,
  ArrowUpRight,
  FileSpreadsheet,
  Layers,
  RefreshCw,
  ShieldCheck,
  UploadCloud,
} from 'lucide-react';
import { formatAuditActorPresentation, formatAuditTimestamp, isAuditPayloadRedacted } from '../services/auditTrailState';
import { formatPct, isReportSummaryEmpty } from '../services/reportingViewModel';
import type {
  AuditEventRecord,
  ImportRecord,
  NavSectionId,
  ReconciliationSummary,
  WorkspaceRole,
} from '../types/reconciliation';

interface OverviewViewProps {
  summary: ReconciliationSummary;
  recentImports: ImportRecord[];
  recentAuditEvents: AuditEventRecord[];
  isLoading: boolean;
  error: string | null;
  onRetry: () => void;
  userRole: WorkspaceRole | null;
  isLiveMode: boolean;
  onNavigate: (section: NavSectionId) => void;
  onOpenBlueprint: () => void;
}

const IMPORT_STATUS_CLASS: Record<ImportRecord['status'], string> = {
  completed: 'border-[#4F8A6B]/35 bg-[#4F8A6B]/12 text-[#4F8A6B]',
  processing: 'border-[#C79248]/35 bg-[#C79248]/12 text-[#C79248]',
  pending: 'border-[#D6C5A5]/25 bg-[#D6C5A5]/10 text-[#D6C5A5]',
  failed: 'border-[#B85C52]/35 bg-[#B85C52]/12 text-[#B85C52]',
};

export const OverviewView: React.FC<OverviewViewProps> = ({
  summary,
  recentImports,
  recentAuditEvents,
  isLoading,
  error,
  onRetry,
  userRole,
  isLiveMode,
  onNavigate,
  onOpenBlueprint,
}) => {
  const showSkeletonValues = isLoading && isReportSummaryEmpty(summary) && recentImports.length === 0;
  const workspaceEmpty = !isLoading && !error && isReportSummaryEmpty(summary);

  const kpiCards = [
    {
      label: 'Total Bank Transactions',
      value: showSkeletonValues ? '—' : summary.total_bank_transactions.toLocaleString(),
      detail: `${summary.total_ledger_entries.toLocaleString()} ledger entries · Base ${summary.workspace_base_currency}`,
      accentClass: 'text-[#F3EBDD]',
    },
    {
      label: 'Successfully Matched',
      value: showSkeletonValues ? '—' : summary.matched_transactions.toLocaleString(),
      detail: `${summary.auto_matched_transactions.toLocaleString()} auto · ${summary.confirmed_transactions.toLocaleString()} confirmed`,
      accentClass: 'text-[#4F8A6B]',
    },
    {
      label: 'Requiring Review',
      value: showSkeletonValues ? '—' : summary.needs_review_transactions.toLocaleString(),
      detail: `${summary.needs_review_only_transactions.toLocaleString()} review · ${summary.ai_suggested_transactions.toLocaleString()} AI suggested`,
      accentClass: 'text-[#C79248]',
    },
    {
      label: 'Unmatched Transactions',
      value: showSkeletonValues ? '—' : summary.unmatched_transactions.toLocaleString(),
      detail: `${summary.unreconciled_ledger_entries.toLocaleString()} unreconciled ledger entries`,
      accentClass: 'text-[#B85C52]',
    },
  ];

  const pipelineStages = [
    {
      stage: 'Stage 01',
      name: 'Exact Reference & Amount',
      spec: 'Currency-compatible normalized reference, exact NUMERIC(14,2) amount, direction',
      count: summary.stage_breakdown.stage_1_exact,
    },
    {
      stage: 'Stage 02',
      name: 'Amount & Date Window',
      spec: 'Currency-compatible clearing lag tolerance across bank and ledger dates',
      count: summary.stage_breakdown.stage_2_amount_date,
    },
    {
      stage: 'Stage 03',
      name: 'Fuzzy Counterparty Matching',
      spec: 'Token similarity on normalized descriptions with ambiguity margin gating',
      count: summary.stage_breakdown.stage_3_fuzzy,
    },
    {
      stage: 'Stage 04',
      name: 'AI Disambiguation',
      spec: 'Server-side Gemini with strict candidate ID allowlist and human decision policy',
      count: summary.stage_breakdown.stage_4_ai,
    },
  ];

  const ledgerPctNum = Math.max(
    0,
    Math.min(100, Number(summary.ledger_reconciliation_rate_pct) || 0)
  );

  return (
    <div className="space-y-6">
      {error && (
        <div
          role="alert"
          className="flex flex-col gap-3 rounded-xl border border-[#B85C52]/40 bg-[#242521] px-4 py-3.5 text-xs text-[#F3EBDD] sm:flex-row sm:items-center sm:justify-between"
        >
          <div className="flex items-start gap-2.5">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[#B85C52]" />
            <div>
              <p className="font-medium text-[#B85C52]">Failed to load workspace overview summary</p>
              <p className="mt-0.5 text-[#A7A69E]">{error}</p>
            </div>
          </div>
          <button type="button" onClick={onRetry} className="rq-btn-secondary self-start sm:self-auto">
            <RefreshCw className="h-3.5 w-3.5" />
            <span>Retry</span>
          </button>
        </div>
      )}

      {/* Compact KPI Strip */}
      <section
        aria-label="Reconciliation summary metrics"
        className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4"
      >
        {kpiCards.map((kpi) => (
          <div
            key={kpi.label}
            className="rq-card p-5 flex flex-col justify-between h-full"
          >
            <div className="text-xs font-medium text-[#A7A69E]">{kpi.label}</div>
            <div className={`mt-2.5 font-mono text-3xl font-medium tabular-nums ${kpi.accentClass}`}>
              {kpi.value}
            </div>
            <div className="mt-2.5 text-xs text-[#A7A69E]">{kpi.detail}</div>
          </div>
        ))}
      </section>

      {/* Main Working Grid: Coverage & Pipeline + Stage Attribution */}
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
        <section className="xl:col-span-8 rq-card-pad flex flex-col">
          <div className="rq-card-header">
            <div className="min-w-0">
              <div className="flex items-center gap-2.5">
                <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
                  Reconciliation Coverage
                </h2>
                {isLoading && (
                  <span className="font-mono text-[11px] text-[#D6C5A5]">Syncing...</span>
                )}
              </div>
              <p className="mt-1 text-xs text-[#A7A69E]">
                Authoritative workspace-scoped coverage from FastAPI reporting aggregations
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                onClick={() => onNavigate('reports')}
                className="rq-btn-secondary"
              >
                <span>Open Reports</span>
              </button>
              <button
                type="button"
                onClick={() => onNavigate('imports')}
                className="rq-btn-primary"
              >
                <UploadCloud className="h-3.5 w-3.5" />
                <span>Import CSV</span>
              </button>
            </div>
          </div>

          {/* Bank & Ledger Coverage Bars */}
          <div className="mt-5 grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div className="rounded-lg border border-[#D6C5A5]/10 bg-[#171817] p-4">
              <div className="flex items-baseline justify-between gap-4 text-xs">
                <span className="text-[#A7A69E]">Bank transaction reconciliation rate</span>
                <span className="font-mono text-[#F3EBDD] tabular-nums shrink-0">
                  {formatPct(summary.reconciliation_rate_pct)}
                </span>
              </div>
              <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-[#242521]">
                <div
                  className="h-full bg-[#D6C5A5] transition-all duration-300"
                  style={{ width: `${summary.reconciliation_progress_pct}%` }}
                />
              </div>
              <p className="mt-2 text-[11px] text-[#A7A69E] tabular-nums">
                {summary.matched_transactions.toLocaleString()} matched of{' '}
                {summary.total_bank_transactions.toLocaleString()} total bank lines
              </p>
            </div>

            <div className="rounded-lg border border-[#D6C5A5]/10 bg-[#171817] p-4">
              <div className="flex items-baseline justify-between gap-4 text-xs">
                <span className="text-[#A7A69E]">Ledger entry reconciliation rate</span>
                <span className="font-mono text-[#F3EBDD] tabular-nums shrink-0">
                  {formatPct(summary.ledger_reconciliation_rate_pct)}
                </span>
              </div>
              <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-[#242521]">
                <div
                  className="h-full bg-[#4F8A6B] transition-all duration-300"
                  style={{ width: `${ledgerPctNum}%` }}
                />
              </div>
              <p className="mt-2 text-[11px] text-[#A7A69E] tabular-nums">
                {summary.reconciled_ledger_entries.toLocaleString()} reconciled of{' '}
                {summary.total_ledger_entries.toLocaleString()} ledger entries
              </p>
            </div>
          </div>

          {/* Currency Isolation Posture */}
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[#D6C5A5]/10 bg-[#171817] px-4 py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[#A7A69E]">Detected currencies:</span>
              {summary.currencies_detected.length === 0 ? (
                <span className="font-mono text-[#A7A69E]">None ingested yet</span>
              ) : (
                summary.currencies_detected.map((ccy) => (
                  <span
                    key={ccy}
                    className={`rounded border px-2 py-0.5 font-mono text-[11px] ${
                      ccy === 'UNKNOWN'
                        ? 'border-[#C79248]/40 bg-[#C79248]/10 text-[#C79248]'
                        : 'border-[#D6C5A5]/25 bg-[#242521] text-[#F3EBDD]'
                    }`}
                  >
                    {ccy}
                  </span>
                ))
              )}
            </div>
            {summary.has_multiple_currencies && (
              <span className="text-[11px] text-[#D6C5A5]">
                Totals remain isolated per currency in Reports
              </span>
            )}
          </div>

          {workspaceEmpty && (
            <div className="mt-4 rounded-lg border border-[#D6C5A5]/20 bg-[#171817] p-4 text-xs">
              <p className="font-medium text-[#F3EBDD]">
                {isLiveMode
                  ? 'This workspace has no imported bank or ledger records yet.'
                  : 'Preview mode — connect FastAPI backend to load persisted workspace activity.'}
              </p>
              <p className="mt-1 text-[#A7A69E]">
                {isLiveMode
                  ? 'Upload a bank statement and general ledger CSV in Imports, then start a reconciliation run.'
                  : 'Metrics remain at zero in static preview mode without fabricated balances.'}
              </p>
            </div>
          )}

          {/* 4-Stage Pipeline Summary */}
          <div className="mt-6 flex-1">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[#A7A69E] pb-2.5">
              <span>Matching Pipeline Stages</span>
              <button
                type="button"
                onClick={onOpenBlueprint}
                className="inline-flex items-center gap-1 text-[#D6C5A5] hover:underline whitespace-nowrap"
              >
                <span>Inspect SQLAlchemy &amp; API contracts</span>
                <ArrowUpRight className="h-3 w-3" />
              </button>
            </div>
            <div className="divide-y divide-[#D6C5A5]/10 border-t border-[#D6C5A5]/10">
              {pipelineStages.map((item) => (
                <div
                  key={item.stage}
                  className="flex flex-col gap-1.5 py-3.5 sm:flex-row sm:items-center sm:justify-between sm:gap-4"
                >
                  <div className="min-w-0">
                    <div className="flex items-baseline gap-2.5">
                      <span className="w-20 shrink-0 font-mono text-xs text-[#D6C5A5]">
                        {item.stage}
                      </span>
                      <span className="text-sm font-medium text-[#F3EBDD]">{item.name}</span>
                    </div>
                    <p className="mt-0.5 text-xs text-[#A7A69E] sm:pl-[90px]">{item.spec}</p>
                  </div>
                  <span className="font-mono text-xs text-[#F3EBDD] tabular-nums shrink-0 sm:text-right">
                    {item.count.toLocaleString()} active
                  </span>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* Secondary Analytics Panel */}
        <section className="xl:col-span-4 rq-card-pad flex flex-col justify-between gap-6">
          <div>
            <div className="flex items-start justify-between gap-3 border-b border-[#D6C5A5]/10 pb-4">
              <div className="min-w-0">
                <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
                  Matching Performance
                </h2>
                <p className="mt-1 text-xs text-[#A7A69E]">
                  Active matched bank lines by attribution stage and current match record breakdown.
                </p>
              </div>
              <Layers className="h-4 w-4 text-[#D6C5A5] shrink-0 mt-1" />
            </div>

            <div className="mt-5 divide-y divide-[#D6C5A5]/10 border-b border-[#D6C5A5]/10">
              {[
                { label: 'Stage 1 · Exact', count: summary.stage_breakdown.stage_1_exact },
                { label: 'Stage 2 · Amount + Date', count: summary.stage_breakdown.stage_2_amount_date },
                { label: 'Stage 3 · Fuzzy Match', count: summary.stage_breakdown.stage_3_fuzzy },
                { label: 'Stage 4 · Gemini AI', count: summary.stage_breakdown.stage_4_ai },
                { label: 'Manual Confirmation', count: summary.stage_breakdown.manual },
              ].map((row) => (
                <div key={row.label} className="flex items-baseline justify-between gap-4 py-2.5 text-xs">
                  <span className="text-[#A7A69E]">{row.label}</span>
                  <span className="font-mono text-[#F3EBDD] tabular-nums text-right shrink-0">
                    {row.count.toLocaleString()}
                  </span>
                </div>
              ))}
            </div>

            <div className="mt-4 space-y-2 text-xs">
              <div className="flex items-center justify-between text-[#A7A69E]">
                <span>Active match records</span>
                <span className="font-mono text-[#4F8A6B] tabular-nums">
                  {summary.match_record_counts.active_total.toLocaleString()}
                </span>
              </div>
              <div className="flex items-center justify-between text-[#A7A69E]">
                <span>Open review / AI queue records</span>
                <span className="font-mono text-[#C79248] tabular-nums">
                  {(
                    summary.match_record_counts.open_needs_review +
                    summary.match_record_counts.open_ai_suggested
                  ).toLocaleString()}
                </span>
              </div>
              <div className="flex items-center justify-between text-[#A7A69E]">
                <span>Historical rejected records</span>
                <span className="font-mono text-[#A7A69E] tabular-nums">
                  {summary.match_record_counts.historical_rejected.toLocaleString()}
                </span>
              </div>
            </div>
          </div>

          <div className="pt-4 border-t border-[#D6C5A5]/10 space-y-2">
            <div className="flex items-center gap-2 text-xs font-medium text-[#F3EBDD]">
              <ShieldCheck className="h-4 w-4 shrink-0 text-[#4F8A6B]" />
              <span>Workspace Reporting Integrity</span>
            </div>
            <p className="text-xs text-[#A7A69E] leading-relaxed">
              KPI metrics derive directly from PostgreSQL workspace aggregates. Rejected match records remain historical and do not inflate current unmatched totals.
            </p>
            <button
              type="button"
              onClick={() => onNavigate('reconciliation')}
              className="rq-btn-outline-champagne w-full mt-2"
            >
              <span>Open Match Review Queue</span>
            </button>
          </div>
        </section>
      </div>

      {/* Recent Activity Row */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <section className="rq-card-pad flex flex-col h-full">
          <div className="flex items-center justify-between gap-3 border-b border-[#D6C5A5]/10 pb-3">
            <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
              Recent Import Activity
            </h2>
            <button
              type="button"
              onClick={() => onNavigate('imports')}
              className="text-xs font-medium text-[#D6C5A5] hover:underline whitespace-nowrap shrink-0"
            >
              Open Imports
            </button>
          </div>

          {isLoading && recentImports.length === 0 ? (
            <div className="py-8 text-center text-xs text-[#A7A69E]">Loading recent imports...</div>
          ) : recentImports.length === 0 ? (
            <div className="flex-1 flex flex-col items-center justify-center py-8 text-center">
              <FileSpreadsheet className="h-6 w-6 text-[#D6C5A5]/50" />
              <p className="mt-2.5 text-sm text-[#F3EBDD]">No statement or ledger files imported yet.</p>
              <p className="mt-1 max-w-md text-xs text-[#A7A69E]">
                Upload bank statements or ledger CSVs to populate reconciliation records.
              </p>
            </div>
          ) : (
            <div className="mt-3 divide-y divide-[#D6C5A5]/10">
              {recentImports.map((imp) => (
                <div key={imp.id} className="flex items-center justify-between gap-3 py-3 text-xs">
                  <div className="min-w-0">
                    <div className="truncate font-medium text-[#F3EBDD]">{imp.filename}</div>
                    <div className="mt-0.5 text-[11px] text-[#A7A69E]">
                      {imp.source_type === 'bank_statement' ? 'Bank Statement' : 'General Ledger'} ·{' '}
                      <span className="font-mono tabular-nums">{imp.row_count}</span> rows
                      {imp.duplicate_rows_skipped > 0
                        ? ` (${imp.duplicate_rows_skipped} dup skipped)`
                        : ''}
                    </div>
                  </div>
                  <div className="flex flex-col items-end gap-1 shrink-0">
                    <span
                      className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                        IMPORT_STATUS_CLASS[imp.status]
                      }`}
                    >
                      {imp.status}
                    </span>
                    <span className="font-mono text-[10px] text-[#A7A69E] tabular-nums">
                      {formatAuditTimestamp(imp.created_at)}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="rq-card-pad flex flex-col h-full">
          <div className="flex items-center justify-between gap-3 border-b border-[#D6C5A5]/10 pb-3">
            <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
              Recent Audit Activity
            </h2>
            <button
              type="button"
              onClick={() => onNavigate('audit-trail')}
              className="text-xs font-medium text-[#D6C5A5] hover:underline whitespace-nowrap shrink-0"
            >
              View Audit Trail
            </button>
          </div>

          {isLoading && recentAuditEvents.length === 0 ? (
            <div className="py-8 text-center text-xs text-[#A7A69E]">
              Loading recent audit events...
            </div>
          ) : recentAuditEvents.length === 0 ? (
            <div className="flex-1 flex flex-col items-center justify-center py-8 text-center">
              <p className="text-sm text-[#F3EBDD]">No immutable audit events recorded yet.</p>
              <p className="mt-1 max-w-md text-xs text-[#A7A69E]">
                Every import, match decision, and setting mutation appends to{' '}
                <span className="font-mono">audit_events</span>.
              </p>
            </div>
          ) : (
            <div className="mt-3 divide-y divide-[#D6C5A5]/10">
              {recentAuditEvents.map((ev) => {
                const actor = formatAuditActorPresentation(ev);
                const redacted = isAuditPayloadRedacted(ev, userRole);
                return (
                  <div key={ev.id} className="flex items-start justify-between gap-3 py-3 text-xs">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-[#D6C5A5]">{ev.action}</span>
                        <span className="text-[11px] text-[#A7A69E]">· {ev.entity_type}</span>
                      </div>
                      <div className="mt-1 text-[11px] text-[#A7A69E] truncate">
                        {actor.primaryLabel}
                        {!redacted && ev.reason ? ` — ${ev.reason}` : ''}
                        {redacted ? ' — Payload & reason redacted (viewer)' : ''}
                      </div>
                    </div>
                    <span className="font-mono text-[10px] text-[#A7A69E] tabular-nums shrink-0">
                      {formatAuditTimestamp(ev.created_at)}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  );
};
