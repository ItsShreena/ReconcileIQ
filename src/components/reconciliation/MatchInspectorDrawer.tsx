import React, { useEffect, useState } from 'react';
import { AlertTriangle, Check, Link2, Lock, ShieldAlert, Sparkles, X } from 'lucide-react';
import { ApiError } from '../../services/apiClient';
import {
  canCreateManualMatch,
  isBankLineEligibleForManualMatch,
} from '../../services/manualMatch';
import {
  formatMatchStageLabel,
  formatMatchStatusLabel,
  getAvailableMatchActions,
  parseMatchEvidence,
  validateDecisionReason,
} from '../../services/matchInspection';
import type {
  AISuggestionLogRecord,
  BankLine,
  MatchRecord,
  WorkspaceRole,
} from '../../types/reconciliation';
import { formatAiLogStatusLabel } from '../../services/runMonitoring';

interface MatchInspectorDrawerProps {
  match: MatchRecord | null;
  open: boolean;
  baseCurrency: string;
  userRole: WorkspaceRole | null;
  isLiveAuthenticated: boolean;
  requireDecisionReasonPolicy: boolean;
  onClose: () => void;
  onConfirm: (match: MatchRecord, reason: string) => Promise<void>;
  onReject: (match: MatchRecord, reason: string) => Promise<void>;
  onStartManualLink?: (bankLine: BankLine) => void;
  relatedAiLog?: AISuggestionLogRecord | null;
  loadingAiLog?: boolean;
  onInspectAiLog?: (log: AISuggestionLogRecord) => void;
}

function formatUtcTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toISOString().replace('T', ' ').slice(0, 19) + ' UTC';
}

function statusAccentClass(status: MatchRecord['status']): string {
  switch (status) {
    case 'confirmed':
    case 'auto_matched':
      return 'text-[#4F8A6B]';
    case 'ai_suggested':
      return 'text-[#D6C5A5]';
    case 'rejected':
      return 'text-[#B85C52]';
    default:
      return 'text-[#C79248]';
  }
}

export const MatchInspectorDrawer: React.FC<MatchInspectorDrawerProps> = ({
  match,
  open,
  baseCurrency,
  userRole,
  isLiveAuthenticated,
  requireDecisionReasonPolicy,
  onClose,
  onConfirm,
  onReject,
  onStartManualLink,
  relatedAiLog = null,
  loadingAiLog = false,
  onInspectAiLog,
}) => {
  const [decisionReason, setDecisionReason] = useState('');
  const [actionBusy, setActionBusy] = useState<'confirm' | 'reject' | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    setDecisionReason('');
    setActionError(null);
    setActionBusy(null);
  }, [match?.id, open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open || !match) return null;

  const parsed = parseMatchEvidence(match);
  const actions = getAvailableMatchActions(match, userRole, isLiveAuthenticated);
  const reasonCheck = validateDecisionReason(
    match,
    decisionReason,
    requireDecisionReasonPolicy
  );

  const bankCurrency =
    (match.bank_line as { currency?: string | null }).currency ??
    `${baseCurrency} (Workspace base)`;
  const ledgerCurrency =
    match.ledger_entry &&
    ((match.ledger_entry as { currency?: string | null }).currency ??
      `${baseCurrency} (Workspace base)`);

  const handleAction = async (kind: 'confirm' | 'reject') => {
    setActionError(null);
    const check = validateDecisionReason(match, decisionReason, requireDecisionReasonPolicy);
    if (!check.valid) {
      setActionError(check.error);
      return;
    }

    setActionBusy(kind);
    try {
      if (kind === 'confirm') {
        await onConfirm(match, check.trimmed);
      } else {
        await onReject(match, check.trimmed);
      }
      setDecisionReason('');
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.kind === 'forbidden') {
          setActionError(`Permission denied (403): ${err.message}`);
        } else if (err.kind === 'conflict') {
          setActionError(`Conflict (409): ${err.message}`);
        } else if (err.kind === 'validation') {
          setActionError(`Validation error (422): ${err.message}`);
        } else {
          setActionError(err.message);
        }
      } else {
        setActionError(err instanceof Error ? err.message : 'Match decision request failed.');
      }
    } finally {
      setActionBusy(null);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-labelledby="match-inspector-title"
    >
      <div
        className="fixed inset-0 bg-black/75 backdrop-blur-[2px]"
        onClick={onClose}
        aria-hidden="true"
      />

      <aside className="relative z-10 flex h-full w-full max-w-4xl flex-col border-l border-[#D6C5A5]/15 bg-[#171817] text-[#F3EBDD]">
        {/* Sticky Drawer Header */}
        <header className="flex items-start justify-between gap-4 border-b border-[#D6C5A5]/12 bg-[#1D1E1B] px-5 py-4 sm:px-6">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-[#A7A69E]">
              <span className={`font-medium ${statusAccentClass(match.status)}`}>
                {formatMatchStatusLabel(match.status)}
              </span>
              <span aria-hidden="true">·</span>
              <span className="font-mono text-[#D6C5A5]">
                {formatMatchStageLabel(match.match_stage)}
              </span>
              <span aria-hidden="true">·</span>
              <span className="font-mono tabular-nums">ID {match.id.slice(0, 8)}</span>
            </div>
            <h2
              id="match-inspector-title"
              className="mt-1 font-display text-2xl font-semibold tracking-tight text-[#F3EBDD] truncate"
            >
              {match.bank_line.description_raw}
            </h2>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close match inspector"
            className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[#D6C5A5]/20 bg-[#242521] text-[#A7A69E] hover:border-[#D6C5A5]/45 hover:text-[#F3EBDD] transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </header>

        {/* Scrollable Inspection Body */}
        <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6 space-y-6">
          {/* 3-Column Distinction: Backend Confidence vs Model Confidence vs Human Decision */}
          <section aria-label="Confidence and Decision Provenance" className="rq-card overflow-hidden">
            <div className="grid grid-cols-1 divide-y divide-[#D6C5A5]/10 sm:grid-cols-3 sm:divide-x sm:divide-y-0">
              <div className="p-4">
                <div className="text-xs text-[#A7A69E]">
                  {match.match_stage === 'manual'
                    ? 'Manual Decision Confirmation'
                    : 'Backend-Calculated Confidence'}
                </div>
                <div className="mt-1 font-mono text-2xl font-semibold tabular-nums text-[#F3EBDD]">
                  {match.match_stage === 'manual'
                    ? 'Manual'
                    : `${parsed.backendConfidenceScore.toFixed(1)}%`}
                </div>
                <div className="mt-1 text-[11px] text-[#A7A69E]">
                  {match.match_stage === 'manual'
                    ? `Human-confirmed 1-to-1 link (DTO value ${parsed.backendConfidenceScore.toFixed(0)}; not an algorithmic or AI prediction)`
                    : (
                      <>
                        Deterministic &amp; policy-capped score
                        {parsed.evidenceBackendConfidenceScore !== null
                          ? ` (${parsed.evidenceBackendConfidenceScore.toFixed(1)}% logged)`
                          : ''}
                      </>
                    )}
                </div>
              </div>

              <div className="p-4">
                <div className="text-xs text-[#A7A69E]">Model-Provided Confidence</div>
                <div className="mt-1 font-mono text-2xl font-semibold tabular-nums text-[#D6C5A5]">
                  {parsed.modelConfidenceScore !== null
                    ? `${parsed.modelConfidenceScore.toFixed(1)}%`
                    : 'Not invoked'}
                </div>
                <div className="mt-1 text-[11px] text-[#A7A69E]">
                  {parsed.modelConfidenceScore !== null
                    ? 'Self-reported advisory Gemini score (capped at 15 pts)'
                    : 'No Stage 4 model confidence recorded'}
                </div>
              </div>

              <div className="p-4">
                <div className="text-xs text-[#A7A69E]">Human Decision</div>
                <div
                  className={`mt-1 text-base font-semibold ${statusAccentClass(
                    parsed.humanDecision.status
                  )}`}
                >
                  {formatMatchStatusLabel(parsed.humanDecision.status)}
                </div>
                <div className="mt-1 text-[11px] text-[#A7A69E] break-words">
                  {parsed.humanDecision.reviewedAt
                    ? `Reviewed ${formatUtcTimestamp(parsed.humanDecision.reviewedAt)}`
                    : 'Awaiting human review'}
                </div>
              </div>
            </div>

            {parsed.humanDecision.decisionReason && (
              <div className="border-t border-[#D6C5A5]/10 bg-[#1D1E1B] px-4 py-3 text-xs">
                <span className="text-[#A7A69E]">Recorded Decision Reason: </span>
                <span className="text-[#F3EBDD] break-words">
                  {parsed.humanDecision.decisionReason}
                </span>
              </div>
            )}
          </section>

          {/* Side-by-Side Comparison: Bank Transaction vs Ledger Entry */}
          <section aria-label="Side-by-side record comparison" className="grid grid-cols-1 gap-5 md:grid-cols-2">
            {/* Bank Transaction */}
            <div className="rq-card-pad space-y-3">
              <div className="border-b border-[#D6C5A5]/10 pb-3">
                <h3 className="font-display text-xl font-semibold text-[#F3EBDD]">
                  Bank Transaction
                </h3>
                <p className="mt-0.5 font-mono text-[11px] text-[#A7A69E] truncate">
                  {match.bank_line.id}
                </p>
              </div>

              <dl className="divide-y divide-[#D6C5A5]/8 text-xs">
                <div className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-[#A7A69E]">Amount &amp; Direction</dt>
                  <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                    {match.bank_line.amount} · {match.bank_line.direction}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-[#A7A69E]">Currency</dt>
                  <dd className="font-mono text-[#F3EBDD] text-right">{bankCurrency}</dd>
                </div>
                <div className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-[#A7A69E]">Transaction Date</dt>
                  <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                    {match.bank_line.tx_date}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-[#A7A69E]">Counterparty</dt>
                  <dd className="text-[#A7A69E] text-right">Not supplied by BankLineDTO</dd>
                </div>
                <div className="py-2">
                  <dt className="text-[#A7A69E]">Description</dt>
                  <dd className="mt-1 text-[#F3EBDD] break-words leading-relaxed">
                    {match.bank_line.description_raw}
                  </dd>
                  {match.bank_line.description_normalized &&
                    match.bank_line.description_normalized !== match.bank_line.description_raw && (
                      <dd className="mt-1 font-mono text-[11px] text-[#A7A69E] break-words">
                        Normalized: {match.bank_line.description_normalized}
                      </dd>
                    )}
                </div>
                <div className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-[#A7A69E]">External Transaction ID</dt>
                  <dd className="font-mono text-[#F3EBDD] text-right break-all">
                    {match.bank_line.external_tx_id ?? '—'}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-[#A7A69E]">Reference Number</dt>
                  <dd className="font-mono text-[#F3EBDD] text-right break-all">
                    {match.bank_line.reference_number ?? '—'}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-[#A7A69E]">Account / Source Stream</dt>
                  <dd className="font-mono text-[#F3EBDD] text-right break-all">
                    {match.bank_line.account_identifier ?? '—'}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-[#A7A69E]">Occurrence Index</dt>
                  <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                    #{match.bank_line.occurrence_index}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-[#A7A69E]">Reconciliation Status</dt>
                  <dd className="font-mono text-[#D6C5A5] text-right">
                    {match.bank_line.reconciliation_status}
                  </dd>
                </div>
              </dl>
            </div>

            {/* Ledger Entry */}
            <div className="rq-card-pad space-y-3">
              <div className="border-b border-[#D6C5A5]/10 pb-3">
                <h3 className="font-display text-xl font-semibold text-[#F3EBDD]">
                  Ledger Entry
                </h3>
                <p className="mt-0.5 font-mono text-[11px] text-[#A7A69E] truncate">
                  {match.ledger_entry ? match.ledger_entry.id : 'No candidate linked'}
                </p>
              </div>

              {match.ledger_entry ? (
                <dl className="divide-y divide-[#D6C5A5]/8 text-xs">
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Amount &amp; Direction</dt>
                    <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                      {match.ledger_entry.amount} · {match.ledger_entry.direction}
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Currency</dt>
                    <dd className="font-mono text-[#F3EBDD] text-right">{ledgerCurrency}</dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Entry Date</dt>
                    <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                      {match.ledger_entry.tx_date}
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Counterparty</dt>
                    <dd className="text-[#F3EBDD] text-right break-words">
                      {match.ledger_entry.counterparty_name}
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Description</dt>
                    <dd className="text-[#A7A69E] text-right">
                      Not supplied by LedgerEntryDTO
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Entry Identifier</dt>
                    <dd className="font-mono text-[#F3EBDD] text-right break-all">
                      {match.ledger_entry.entry_identifier}
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Invoice Reference</dt>
                    <dd className="font-mono text-[#F3EBDD] text-right break-all">
                      {match.ledger_entry.invoice_reference ?? '—'}
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Account / Source Stream</dt>
                    <dd className="font-mono text-[#F3EBDD] text-right break-all">
                      {match.ledger_entry.account_identifier ?? '—'}
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Occurrence Index</dt>
                    <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                      #{match.ledger_entry.occurrence_index}
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Payment Status</dt>
                    <dd className="font-mono text-[#F3EBDD] text-right">
                      {match.ledger_entry.payment_status}
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-4 py-2">
                    <dt className="text-[#A7A69E]">Reconciliation Status</dt>
                    <dd className="font-mono text-[#D6C5A5] text-right">
                      {match.ledger_entry.is_reconciled ? 'reconciled' : 'unreconciled'}
                    </dd>
                  </div>
                </dl>
              ) : (
                <div className="py-6 text-xs leading-relaxed text-[#A7A69E] space-y-3">
                  <p>
                    No ledger candidate met deterministic or advisory AI eligibility gates for this
                    bank line.
                  </p>
                  {onStartManualLink &&
                    (!isLiveAuthenticated || canCreateManualMatch(userRole)) &&
                    isBankLineEligibleForManualMatch(match.bank_line) && (
                      <button
                        type="button"
                        onClick={() => onStartManualLink(match.bank_line)}
                        className="rq-btn-outline-champagne"
                      >
                        <Link2 className="h-3.5 w-3.5" />
                        <span>Link Manually to Ledger Entry</span>
                      </button>
                    )}
                </div>
              )}
            </div>
          </section>

          {/* Persisted Matching Evidence */}
          <section aria-label="Persisted matching evidence" className="rq-card-pad space-y-4">
            <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-[#D6C5A5]/10 pb-3">
              <div>
                <h3 className="font-display text-xl font-semibold text-[#F3EBDD]">
                  Persisted Matching Evidence
                </h3>
                <p className="mt-0.5 text-xs text-[#A7A69E]">
                  Signals stored in <span className="font-mono text-[#D6C5A5]">Match.evidence</span>{' '}
                  by the backend reconciliation pipeline
                </p>
              </div>
              <span className="font-mono text-xs text-[#A7A69E]">
                Created {formatUtcTimestamp(match.created_at)}
              </span>
            </div>

            {/* Anomaly / Conflict Callouts (rendered only when persisted evidence indicates them) */}
            {(parsed.deterministicSignals.dateAnomaly || parsed.competingLedgerConflict) && (
              <div className="space-y-2">
                {parsed.deterministicSignals.dateAnomaly && (
                  <div className="flex items-start gap-2.5 rounded-lg border border-[#C79248]/45 bg-[#171817] p-3 text-xs text-[#C79248]">
                    <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                    <span>
                      Date anomaly flagged: settlement delta of{' '}
                      {parsed.deterministicSignals.dateDeltaDays ?? '?'} day(s) exceeded the
                      Stage 1 tolerance window, preventing automatic match confirmation.
                    </span>
                  </div>
                )}
                {parsed.competingLedgerConflict && (
                  <div className="flex items-start gap-2.5 rounded-lg border border-[#C79248]/45 bg-[#171817] p-3 text-xs text-[#C79248]">
                    <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                    <span>
                      Competing candidate conflict detected: multiple bank lines or close
                      candidates competed for this match, keeping the proposal in human review.
                    </span>
                  </div>
                )}
              </div>
            )}

            <dl className="grid grid-cols-1 gap-x-8 divide-y divide-[#D6C5A5]/8 text-xs md:grid-cols-2">
              <div className="flex items-baseline justify-between gap-4 py-2.5">
                <dt className="text-[#A7A69E]">Matching Stage</dt>
                <dd className="font-mono text-[#D6C5A5] text-right">
                  {formatMatchStageLabel(parsed.matchingStage)}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-4 py-2.5">
                <dt className="text-[#A7A69E]">Settlement Date Delta</dt>
                <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                  {parsed.deterministicSignals.dateDeltaDays !== null
                    ? `${parsed.deterministicSignals.dateDeltaDays} day(s)`
                    : '—'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-4 py-2.5">
                <dt className="text-[#A7A69E]">Date Anomaly Flag</dt>
                <dd
                  className={`font-mono text-right ${
                    parsed.deterministicSignals.dateAnomaly ? 'text-[#C79248]' : 'text-[#F3EBDD]'
                  }`}
                >
                  {parsed.deterministicSignals.dateAnomaly === null
                    ? 'Not flagged'
                    : parsed.deterministicSignals.dateAnomaly
                      ? 'True (Anomaly)'
                      : 'False'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-4 py-2.5">
                <dt className="text-[#A7A69E]">Identifier Match Type</dt>
                <dd className="font-mono text-[#F3EBDD] text-right">
                  {parsed.deterministicSignals.identifierMatchType ?? '—'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-4 py-2.5">
                <dt className="text-[#A7A69E]">RapidFuzz Similarity</dt>
                <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                  {parsed.deterministicSignals.rapidfuzzScore !== null
                    ? `${parsed.deterministicSignals.rapidfuzzScore.toFixed(2)}%`
                    : '—'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-4 py-2.5">
                <dt className="text-[#A7A69E]">Ambiguity Gap</dt>
                <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                  {parsed.deterministicSignals.ambiguityGap !== null
                    ? `${parsed.deterministicSignals.ambiguityGap.toFixed(2)} pts`
                    : '—'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-4 py-2.5">
                <dt className="text-[#A7A69E]">Account Stream Matched</dt>
                <dd className="font-mono text-[#F3EBDD] text-right">
                  {parsed.deterministicSignals.accountStreamMatched === null
                    ? '—'
                    : parsed.deterministicSignals.accountStreamMatched
                      ? 'Yes'
                      : 'No'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-4 py-2.5">
                <dt className="text-[#A7A69E]">Competing Ledger Conflict</dt>
                <dd
                  className={`font-mono text-right ${
                    parsed.competingLedgerConflict ? 'text-[#C79248]' : 'text-[#F3EBDD]'
                  }`}
                >
                  {parsed.competingLedgerConflict ? 'Yes' : 'No'}
                </dd>
              </div>
              {parsed.deterministicSignals.fuzzyBackend && (
                <div className="flex items-baseline justify-between gap-4 py-2.5">
                  <dt className="text-[#A7A69E]">Text Matcher Backend</dt>
                  <dd className="font-mono text-[#F3EBDD] text-right">
                    {parsed.deterministicSignals.fuzzyBackend}
                  </dd>
                </div>
              )}
              {parsed.deterministicSignals.amountDelta && (
                <div className="flex items-baseline justify-between gap-4 py-2.5">
                  <dt className="text-[#A7A69E]">Manual Amount Delta</dt>
                  <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                    {parsed.deterministicSignals.amountDelta}
                  </dd>
                </div>
              )}
            </dl>

            {/* RapidFuzz Sub-Metrics */}
            {parsed.deterministicSignals.rapidfuzzBreakdown && (
              <div className="border-t border-[#D6C5A5]/10 pt-3 text-xs">
                <div className="text-[#A7A69E]">RapidFuzz Component Breakdown</div>
                <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-3 font-mono tabular-nums text-[#F3EBDD]">
                  <div>
                    token_sort:{' '}
                    {parsed.deterministicSignals.rapidfuzzBreakdown.tokenSortRatio?.toFixed(2) ??
                      '—'}
                    %
                  </div>
                  <div>
                    token_set:{' '}
                    {parsed.deterministicSignals.rapidfuzzBreakdown.tokenSetRatio?.toFixed(2) ?? '—'}
                    %
                  </div>
                  <div>
                    wratio:{' '}
                    {parsed.deterministicSignals.rapidfuzzBreakdown.wRatio?.toFixed(2) ?? '—'}%
                  </div>
                </div>
              </div>
            )}

            {/* Stage 4 Backend Score Breakdown */}
            {parsed.stage4ScoreBreakdown && (
              <div className="border-t border-[#D6C5A5]/10 pt-3 text-xs space-y-2">
                <div className="text-[#A7A69E]">Backend Score Breakdown (Stage 4 Policy)</div>
                <div className="grid grid-cols-1 gap-x-6 gap-y-1.5 sm:grid-cols-2 lg:grid-cols-3 font-mono tabular-nums text-[#F3EBDD]">
                  <div>
                    Amount &amp; Direction:{' '}
                    {parsed.stage4ScoreBreakdown.amountAndDirectionPts ?? '—'} pts
                  </div>
                  <div>
                    Date Proximity: {parsed.stage4ScoreBreakdown.dateProximityPts ?? '—'} pts
                  </div>
                  <div>
                    Text Similarity: {parsed.stage4ScoreBreakdown.deterministicTextPts ?? '—'} pts
                  </div>
                  <div>
                    Account Stream: {parsed.stage4ScoreBreakdown.accountStreamPts ?? '—'} pts
                  </div>
                  <div>
                    Bounded AI Advisory: {parsed.stage4ScoreBreakdown.boundedAiAdvisoryPts ?? '—'}{' '}
                    pts
                  </div>
                </div>
              </div>
            )}

            {/* Competing Bank & Ledger IDs */}
            {(parsed.competingBankLineIds.length > 0 ||
              parsed.competingLedgerCandidates.length > 0) && (
              <div className="border-t border-[#D6C5A5]/10 pt-3 grid grid-cols-1 gap-4 md:grid-cols-2 text-xs">
                <div>
                  <div className="text-[#A7A69E]">Competing Bank Line IDs</div>
                  {parsed.competingBankLineIds.length > 0 ? (
                    <ul className="mt-1.5 space-y-1 font-mono text-[11px] text-[#F3EBDD]">
                      {parsed.competingBankLineIds.map((id) => (
                        <li key={id} className="truncate">
                          {id}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1 text-[#A7A69E]">None recorded</p>
                  )}
                </div>

                <div>
                  <div className="text-[#A7A69E]">Competing / Supplied Ledger Candidates</div>
                  {parsed.competingLedgerCandidates.length > 0 ? (
                    <ul className="mt-1.5 space-y-1 font-mono text-[11px] text-[#F3EBDD]">
                      {parsed.competingLedgerCandidates.map((id) => (
                        <li key={id} className="truncate">
                          {id}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1 text-[#A7A69E]">None recorded</p>
                  )}
                </div>
              </div>
            )}

            {parsed.deterministicSignals.unmatchedReason && (
              <div className="border-t border-[#D6C5A5]/10 pt-3 text-xs text-[#A7A69E]">
                <span className="font-medium text-[#F3EBDD]">Unmatched Reason: </span>
                {parsed.deterministicSignals.unmatchedReason}
              </div>
            )}
          </section>

          {/* Advisory Stage 4 AI Explanation & Uncertainty Flags */}
          {parsed.aiEvidence && (
            <section aria-label="Stage 4 Advisory AI Evidence" className="rq-card-pad space-y-3">
              <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-[#D6C5A5]/10 pb-3">
                <div className="flex items-center gap-2">
                  <Sparkles className="h-4 w-4 text-[#D6C5A5]" />
                  <h3 className="font-display text-xl font-semibold text-[#F3EBDD]">
                    Advisory AI Explanation
                  </h3>
                </div>
                <div className="font-mono text-[11px] text-[#A7A69E]">
                  {[parsed.aiEvidence.modelIdentifier, parsed.aiEvidence.promptVersion]
                    .filter(Boolean)
                    .join(' · ') || 'Stage 4 Gemini'}
                </div>
              </div>

              <p className="text-xs text-[#D6C5A5]">
                Advisory output only — human confirmation is required before reconciling records.
              </p>

              {parsed.aiEvidence.explanation ? (
                <p className="text-xs leading-relaxed text-[#F3EBDD]">
                  {parsed.aiEvidence.explanation}
                </p>
              ) : (
                <p className="text-xs text-[#A7A69E]">No AI explanation text persisted.</p>
              )}

              {parsed.aiEvidence.supportingEvidence.length > 0 && (
                <div className="text-xs">
                  <div className="font-medium text-[#A7A69E]">Supporting Clues</div>
                  <ul className="mt-1.5 list-disc pl-4 space-y-1 text-[#F3EBDD]">
                    {parsed.aiEvidence.supportingEvidence.map((item, idx) => (
                      <li key={idx}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}

              {parsed.aiEvidence.uncertaintyFlags.length > 0 && (
                <div className="text-xs">
                  <div className="font-medium text-[#C79248]">Uncertainty Flags</div>
                  <ul className="mt-1.5 list-disc pl-4 space-y-1 text-[#C79248]">
                    {parsed.aiEvidence.uncertaintyFlags.map((flag, idx) => (
                      <li key={idx}>{flag}</li>
                    ))}
                  </ul>
                </div>
              )}
            </section>
          )}

          {/* Persisted Stage 4 AI Suggestion Log Association (shown only when backend log exists, loading, or stage_4_ai fallback note applies) */}
          {(loadingAiLog ||
            relatedAiLog ||
            (match.match_stage === 'stage_4_ai' && isLiveAuthenticated)) && (
            <section aria-label="Persisted Stage 4 AI Log Association" className="rq-card-pad space-y-3">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div className="space-y-1 min-w-0">
                  <div className="flex items-center gap-2 text-xs">
                    <Sparkles className="h-4 w-4 text-[#D6C5A5] shrink-0" />
                    <h3 className="font-display text-lg font-semibold text-[#F3EBDD]">
                      Persisted Stage 4 AI Suggestion Log
                    </h3>
                  </div>
                  {loadingAiLog && !relatedAiLog ? (
                    <p className="text-xs text-[#A7A69E]">
                      Checking recent backend AI suggestion logs for this match or bank line...
                    </p>
                  ) : relatedAiLog ? (
                    <p className="font-mono text-[11px] text-[#A7A69E] break-all">
                      Log {relatedAiLog.id.slice(0, 8)} · Run {relatedAiLog.run_id?.slice(0, 8) ?? '—'} ·{' '}
                      {formatAiLogStatusLabel(relatedAiLog.status)} · {relatedAiLog.model_identifier}
                    </p>
                  ) : (
                    <p className="text-xs text-[#A7A69E]">
                      No persisted Stage 4 AI log was found in recent workspace runs. Match records do
                      not include a run ID; older runs can be inspected via Run History or AI
                      Suggestion Logs.
                    </p>
                  )}
                </div>

                {relatedAiLog && onInspectAiLog && (
                  <button
                    type="button"
                    onClick={() => onInspectAiLog(relatedAiLog)}
                    className="rq-btn-outline-champagne h-9 px-3 shrink-0"
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    <span>Inspect Full AI Log</span>
                  </button>
                )}
              </div>
            </section>
          )}
        </div>

        {/* Sticky Decision Controls Footer (RBAC-enforced) */}
        <footer className="border-t border-[#D6C5A5]/12 bg-[#1D1E1B] px-5 py-4 sm:px-6 space-y-3">
          {actionError && (
            <div className="flex items-start gap-2 rounded-lg border border-[#B85C52]/45 bg-[#171817] p-3 text-xs text-[#B85C52]">
              <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
              <span className="min-w-0 break-words">{actionError}</span>
            </div>
          )}

          {!actions.rolePermitsDecision ? (
            <div className="flex items-start gap-2.5 rounded-lg border border-[#D6C5A5]/20 bg-[#171817] p-3 text-xs text-[#A7A69E]">
              <Lock className="h-4 w-4 shrink-0 mt-0.5 text-[#D6C5A5]" />
              <span>{actions.disabledReason}</span>
            </div>
          ) : (
            <>
              {actions.disabledReason && (
                <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                  <p className="text-xs text-[#A7A69E]">{actions.disabledReason}</p>
                  {match.status === 'rejected' &&
                    onStartManualLink &&
                    (!isLiveAuthenticated || canCreateManualMatch(userRole)) &&
                    isBankLineEligibleForManualMatch(match.bank_line) && (
                      <button
                        type="button"
                        onClick={() => onStartManualLink(match.bank_line)}
                        className="rq-btn-outline-champagne h-9 px-3 shrink-0"
                      >
                        <Link2 className="h-3.5 w-3.5" />
                        <span>Manual Link Bank Line</span>
                      </button>
                    )}
                </div>
              )}

              {(actions.canConfirm || actions.canReject) && (
                <div className="space-y-3">
                  <div>
                    <div className="flex items-baseline justify-between gap-2 mb-1.5">
                      <label
                        htmlFor="inspector-decision-reason"
                        className="text-xs font-medium text-[#F3EBDD]"
                      >
                        {reasonCheck.required
                          ? 'Written Decision Reason (Required · min 3 characters)'
                          : 'Audit Decision Note (Optional)'}
                      </label>
                      <span className="font-mono text-[11px] tabular-nums text-[#A7A69E]">
                        {reasonCheck.trimmed.length} chars
                      </span>
                    </div>
                    <input
                      id="inspector-decision-reason"
                      type="text"
                      value={decisionReason}
                      onChange={(e) => {
                        setDecisionReason(e.target.value);
                        if (actionError) setActionError(null);
                      }}
                      maxLength={500}
                      placeholder={
                        reasonCheck.required
                          ? 'Enter written reason for confirming or rejecting this AI match...'
                          : 'Optional note recorded in the immutable audit log...'
                      }
                      className="rq-input"
                    />
                    {reasonCheck.required && (
                      <p className="mt-1.5 text-[11px] text-[#A7A69E]">
                        Enforced by workspace policy (
                        <span className="font-mono text-[#D6C5A5]">require_2fa_for_confirm</span>
                        ): requires a written reason for AI-suggested or Stage 4 AI decisions (not
                        two-factor authentication).
                      </p>
                    )}
                    {!reasonCheck.valid && reasonCheck.trimmed.length > 0 && (
                      <p className="mt-1 text-[11px] text-[#C79248]">{reasonCheck.error}</p>
                    )}
                  </div>

                  <div className="flex flex-col-reverse sm:flex-row sm:items-center sm:justify-end gap-2.5">
                    {actions.canReject && (
                      <button
                        type="button"
                        disabled={
                          actionBusy !== null ||
                          (reasonCheck.required && !reasonCheck.valid)
                        }
                        onClick={() => handleAction('reject')}
                        className="inline-flex h-10 items-center justify-center gap-2 rounded-lg border border-[#B85C52]/50 bg-[#171817] px-4 text-xs font-semibold text-[#B85C52] hover:bg-[#241B19] disabled:opacity-45 transition-colors whitespace-nowrap"
                      >
                        <X className="h-3.5 w-3.5" />
                        <span>{actionBusy === 'reject' ? 'Rejecting...' : 'Reject Match'}</span>
                      </button>
                    )}

                    {actions.canConfirm && (
                      <button
                        type="button"
                        disabled={
                          actionBusy !== null ||
                          (reasonCheck.required && !reasonCheck.valid)
                        }
                        onClick={() => handleAction('confirm')}
                        className="inline-flex h-10 items-center justify-center gap-2 rounded-lg bg-[#4F8A6B] px-4 text-xs font-semibold text-[#171817] hover:bg-[#5E9D7B] disabled:opacity-45 transition-colors whitespace-nowrap"
                      >
                        <Check className="h-3.5 w-3.5" />
                        <span>{actionBusy === 'confirm' ? 'Confirming...' : 'Confirm Match'}</span>
                      </button>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </footer>
      </aside>
    </div>
  );
};
