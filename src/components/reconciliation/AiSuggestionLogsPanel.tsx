import React, { useMemo, useState } from 'react';
import {
  AlertTriangle,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Eye,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
} from 'lucide-react';
import { formatMatchStatusLabel } from '../../services/matchInspection';
import {
  filterAiLogsLocally,
  formatAiLogStatusLabel,
  formatRunStatusLabel,
  formatUtcDateTime,
  type AiLogStatusFilter,
} from '../../services/runMonitoring';
import type {
  AISuggestionLogRecord,
  MatchRecord,
  ReconciliationRun,
} from '../../types/reconciliation';

interface AiSuggestionLogsPanelProps {
  runs: ReconciliationRun[];
  selectedRunId: string | null;
  logs: AISuggestionLogRecord[];
  selectedLogId: string | null;
  knownMatches: MatchRecord[];
  isLiveAuthenticated: boolean;
  loading: boolean;
  error: string | null;
  page: number;
  pageSize: number;
  hasNextPage: boolean;
  onSelectRunId: (runId: string) => void;
  onSelectLog: (logId: string | null) => void;
  onRefresh: () => void;
  onPageChange: (nextPage: number) => void;
  onOpenMatchById: (matchId: string) => Promise<void>;
}

function logOutcomeColorClass(status: AISuggestionLogRecord['status']): string {
  switch (status) {
    case 'completed':
      return 'text-[#4F8A6B]';
    case 'rejected_output':
    case 'failed':
      return 'text-[#B85C52]';
    case 'skipped':
      return 'text-[#C79248]';
    default:
      return 'text-[#D6C5A5]';
  }
}

export const AiSuggestionLogsPanel: React.FC<AiSuggestionLogsPanelProps> = ({
  runs,
  selectedRunId,
  logs,
  selectedLogId,
  knownMatches,
  isLiveAuthenticated,
  loading,
  error,
  page,
  pageSize,
  hasNextPage,
  onSelectRunId,
  onSelectLog,
  onRefresh,
  onPageChange,
  onOpenMatchById,
}) => {
  const [statusFilter, setStatusFilter] = useState<AiLogStatusFilter>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [openingMatchId, setOpeningMatchId] = useState<string | null>(null);
  const [matchOpenError, setMatchOpenError] = useState<string | null>(null);

  const filteredLogs = useMemo(
    () => filterAiLogsLocally(logs, { statusFilter, searchQuery }),
    [logs, statusFilter, searchQuery]
  );

  const selectedLog = useMemo(() => {
    if (selectedLogId) {
      const explicit = logs.find((l) => l.id === selectedLogId);
      if (explicit) return explicit;
    }
    return filteredLogs[0] ?? null;
  }, [logs, filteredLogs, selectedLogId]);

  const linkedMatch = useMemo(() => {
    if (!selectedLog?.match_id) return null;
    return knownMatches.find((m) => m.id === selectedLog.match_id) ?? null;
  }, [knownMatches, selectedLog]);

  const handleOpenLinkedMatch = async (matchId: string) => {
    setMatchOpenError(null);
    setOpeningMatchId(matchId);
    try {
      await onOpenMatchById(matchId);
    } catch (err) {
      setMatchOpenError(
        err instanceof Error ? err.message : 'Unable to load linked match record.'
      );
    } finally {
      setOpeningMatchId(null);
    }
  };

  return (
    <div className="space-y-5">
      {/* Toolbar */}
      <div className="rq-toolbar">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:flex lg:flex-1 lg:items-center">
            <select
              aria-label="Select reconciliation run for AI logs"
              value={selectedRunId ?? ''}
              onChange={(e) => onSelectRunId(e.target.value)}
              disabled={runs.length === 0}
              className="rq-select w-full lg:w-[290px] font-mono"
            >
              {runs.length === 0 ? (
                <option value="">No reconciliation runs available</option>
              ) : (
                runs.map((run) => (
                  <option key={run.id} value={run.id}>
                    {run.id.slice(0, 8)} · {formatRunStatusLabel(run.status)} · {run.ai_invoked_count}{' '}
                    AI
                  </option>
                ))
              )}
            </select>

            <select
              aria-label="Filter loaded AI logs by outcome"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as AiLogStatusFilter)}
              className="rq-select w-full lg:w-[195px]"
            >
              <option value="all">All Log Outcomes</option>
              <option value="completed">Accepted Output</option>
              <option value="skipped">Skipped (Pre-Gate)</option>
              <option value="rejected_output">Rejected Output</option>
              <option value="failed">API Failed</option>
              <option value="processing">Processing</option>
              <option value="pending">Pending</option>
            </select>

            <div className="relative flex-1 lg:max-w-sm">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#A7A69E]" />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Filter page by bank ID, match ID, candidate, or reason..."
                aria-label="Filter loaded AI suggestion logs"
                className="rq-input-search"
              />
            </div>
          </div>

          {isLiveAuthenticated && selectedRunId && (
            <button
              type="button"
              disabled={loading}
              onClick={onRefresh}
              className="rq-btn-secondary"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              <span>Refresh Logs</span>
            </button>
          )}
        </div>

        <p className="border-t border-[#D6C5A5]/10 pt-2.5 text-xs text-[#A7A69E]">
          Persisted Stage 4 evaluations from{' '}
          <span className="font-mono text-[#D6C5A5]">
            GET /api/v1/reconciliations/&#123;run_id&#125;/ai-logs
          </span>
          . Gemini outputs remain strictly advisory — unlinked logs (without a Match ID) and
          rejected model responses remain inspectable below.
        </p>
      </div>

      {error && (
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-xl border border-[#B85C52]/45 bg-[#242521] p-4 text-xs text-[#B85C52]">
          <div className="flex items-start gap-2.5 min-w-0">
            <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
            <span className="break-words">{error}</span>
          </div>
          <button
            type="button"
            onClick={onRefresh}
            className="rq-btn-secondary w-full sm:w-auto"
          >
            Retry Query
          </button>
        </div>
      )}

      {/* Logs Table */}
      <section className="rq-card overflow-hidden">
        <div className="overflow-x-auto">
          <table className="rq-table">
            <thead className="rq-thead">
              <tr>
                <th className="rq-th">Bank Line &amp; Match</th>
                <th className="rq-th">Model &amp; Prompt</th>
                <th className="rq-th">Gemini Suggestion</th>
                <th className="rq-th">Backend Outcome</th>
                <th className="rq-th">Processed</th>
                <th className="rq-th text-right">Inspect</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                Array.from({ length: 4 }).map((_, idx) => (
                  <tr key={idx} className="border-b border-[#D6C5A5]/8">
                    <td colSpan={6} className="px-4 py-4">
                      <div className="h-4 w-full animate-pulse rounded bg-[#2C2D28]" />
                    </td>
                  </tr>
                ))
              ) : filteredLogs.length === 0 ? (
                <tr>
                  <td colSpan={6} className="p-0">
                    <div className="rq-empty-state">
                      <Sparkles className="h-7 w-7 text-[#D6C5A5]/60" />
                      <p className="mt-3 text-sm font-medium text-[#F3EBDD]">
                        {logs.length === 0
                          ? 'No Stage 4 AI suggestion logs for this run'
                          : 'No AI logs match the current filter'}
                      </p>
                      <p className="mt-1 max-w-md text-xs text-[#A7A69E] leading-relaxed">
                        {isLiveAuthenticated
                          ? selectedRunId
                            ? 'Stage 4 logs appear once Gemini AI disambiguation runs for unresolved bank lines in the selected run.'
                            : 'Run Stages 1–3 reconciliation first, then select a run to view Stage 4 AI logs.'
                          : 'AI Studio preview runs without FastAPI/PostgreSQL. Persisted Stage 4 AI logs appear here in live mode.'}
                      </p>
                    </div>
                  </td>
                </tr>
              ) : (
                filteredLogs.map((log) => {
                  const isSelected = selectedLog?.id === log.id;
                  return (
                    <tr
                      key={log.id}
                      tabIndex={0}
                      onClick={() => onSelectLog(log.id)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          onSelectLog(log.id);
                        }
                      }}
                      className={`cursor-pointer border-b border-[#D6C5A5]/8 transition-colors focus:outline-none focus-visible:bg-[#2E2F29] ${
                        isSelected ? 'champagne-active-row' : 'hover:bg-[#2C2D28]/60'
                      }`}
                    >
                      <td className="rq-td whitespace-nowrap font-mono">
                        <div className="text-[#F3EBDD]" title={log.bank_line_id}>
                          Bank {log.bank_line_id.slice(0, 8)}
                        </div>
                        <div className="mt-0.5 text-[11px] text-[#A7A69E]">
                          {log.match_id ? `Match ${log.match_id.slice(0, 8)}` : 'No Match linked'}
                        </div>
                      </td>

                      <td className="rq-td whitespace-nowrap font-mono text-[11px]">
                        <div className="text-[#F3EBDD]">{log.model_identifier}</div>
                        <div className="mt-0.5 text-[#A7A69E]">{log.prompt_version}</div>
                      </td>

                      <td className="rq-td whitespace-nowrap font-mono">
                        <div className="text-[#D6C5A5]">
                          {log.selected_candidate_id
                            ? `Candidate ${log.selected_candidate_id.slice(0, 8)}`
                            : 'No candidate selected'}
                        </div>
                        <div className="mt-0.5 text-[11px] text-[#A7A69E] tabular-nums">
                          Model:{' '}
                          {log.model_confidence_score !== null
                            ? `${log.model_confidence_score.toFixed(1)}%`
                            : '—'}{' '}
                          · {log.candidate_ids_supplied.length} supplied
                        </div>
                      </td>

                      <td className="rq-td whitespace-nowrap">
                        <div className={`font-medium ${logOutcomeColorClass(log.status)}`}>
                          {formatAiLogStatusLabel(log.status)}
                        </div>
                        <div className="mt-0.5 font-mono text-[11px] text-[#A7A69E] tabular-nums">
                          {log.decision_status ?? log.error_category ?? '—'}
                          {log.backend_confidence_score !== null
                            ? ` · Backend ${log.backend_confidence_score.toFixed(1)}%`
                            : ''}
                        </div>
                      </td>

                      <td className="rq-td font-mono text-[11px] text-[#A7A69E] whitespace-nowrap">
                        {formatUtcDateTime(log.processed_at)}
                      </td>

                      <td className="rq-td text-right whitespace-nowrap">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            onSelectLog(log.id);
                          }}
                          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#D6C5A5]/25 bg-[#171817] px-3 text-xs font-medium text-[#D6C5A5] hover:border-[#D6C5A5]/55 hover:bg-[#242521] transition-colors"
                        >
                          <Eye className="h-3.5 w-3.5" />
                          <span>Inspect</span>
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        <div className="flex flex-col gap-3 border-t border-[#D6C5A5]/10 bg-[#1D1E1B] px-4 py-3 sm:flex-row sm:items-center sm:justify-between text-xs text-[#A7A69E]">
          <span className="font-mono tabular-nums">
            Page {page + 1} · Showing{' '}
            {logs.length === 0 ? '0' : `${page * pageSize + 1}–${page * pageSize + logs.length}`}
            {filteredLogs.length !== logs.length ? ` (${filteredLogs.length} matching filter)` : ''}
          </span>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={page === 0 || loading}
              onClick={() => onPageChange(Math.max(0, page - 1))}
              className="rq-btn-secondary h-8 px-3"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
              <span>Previous</span>
            </button>
            <button
              type="button"
              disabled={!hasNextPage || loading}
              onClick={() => onPageChange(page + 1)}
              className="rq-btn-secondary h-8 px-3"
            >
              <span>Next</span>
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </section>

      {/* Detailed AI Log Inspector */}
      {selectedLog && (
        <section
          aria-label="Selected AI Suggestion Log Details"
          className="rq-card-pad space-y-5"
        >
          <div className="flex flex-col gap-3 border-b border-[#D6C5A5]/10 pb-4 sm:flex-row sm:items-start sm:justify-between">
            <div className="space-y-1 min-w-0">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className={`font-semibold ${logOutcomeColorClass(selectedLog.status)}`}>
                  {formatAiLogStatusLabel(selectedLog.status)}
                </span>
                <span className="text-[#A7A69E]" aria-hidden="true">
                  ·
                </span>
                <span className="font-mono text-[#D6C5A5]">{selectedLog.model_identifier}</span>
                <span className="text-[#A7A69E]" aria-hidden="true">
                  ·
                </span>
                <span className="font-mono text-[#A7A69E]">{selectedLog.prompt_version}</span>
              </div>
              <h3 className="font-display text-2xl font-semibold text-[#F3EBDD]">
                AI Evaluation Log <span className="font-mono text-lg">{selectedLog.id.slice(0, 8)}</span>
              </h3>
              <p className="font-mono text-[11px] text-[#A7A69E] break-all">
                Run: {selectedLog.run_id ?? '—'} · Bank Line: {selectedLog.bank_line_id} · Processed:{' '}
                {formatUtcDateTime(selectedLog.processed_at)}
              </p>
            </div>

            {selectedLog.match_id && isLiveAuthenticated && (
              <button
                type="button"
                disabled={openingMatchId === selectedLog.match_id}
                onClick={() => void handleOpenLinkedMatch(selectedLog.match_id!)}
                className="rq-btn-outline-champagne h-9 px-3 shrink-0"
              >
                <ExternalLink className="h-3.5 w-3.5" />
                <span>
                  {openingMatchId === selectedLog.match_id
                    ? 'Loading Match...'
                    : 'Open Match Inspector'}
                </span>
              </button>
            )}
          </div>

          {matchOpenError && (
            <div className="flex items-start gap-2 rounded-lg border border-[#B85C52]/45 bg-[#171817] p-3 text-xs text-[#B85C52]">
              <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
              <span>{matchOpenError}</span>
            </div>
          )}

          {/* Explicit 3-way provenance separation */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            {/* 1. Gemini Model Suggestion */}
            <div className="rounded-xl border border-[#D6C5A5]/20 bg-[#171817] p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h4 className="text-xs font-semibold uppercase tracking-wider text-[#D6C5A5]">
                  1. Gemini Model Suggestion
                </h4>
                <span className="font-mono text-[11px] text-[#A7A69E]">Advisory only</span>
              </div>

              <p className="rounded-lg border border-[#C79248]/35 bg-[#242521] p-2.5 text-[11px] text-[#C79248]">
                Advisory model output only — never treated as a confirmed financial decision.
              </p>

              <dl className="space-y-2 text-xs">
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-[#A7A69E]">Selected Candidate</dt>
                  <dd className="font-mono text-[#F3EBDD] text-right break-all">
                    {selectedLog.selected_candidate_id ?? 'None selected'}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-[#A7A69E]">Model Confidence</dt>
                  <dd className="font-mono tabular-nums text-[#D6C5A5] text-right">
                    {selectedLog.model_confidence_score !== null
                      ? `${selectedLog.model_confidence_score.toFixed(2)}%`
                      : '—'}
                  </dd>
                </div>
              </dl>

              <div className="border-t border-[#D6C5A5]/10 pt-2.5 text-xs space-y-1.5">
                <div className="text-[#A7A69E]">AI Explanation</div>
                <p className="text-[#F3EBDD] leading-relaxed break-words">
                  {selectedLog.explanation ?? 'No explanation persisted.'}
                </p>
              </div>
            </div>

            {/* 2. Backend Validation & Gate Outcome */}
            <div className="rounded-xl border border-[#D6C5A5]/20 bg-[#171817] p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h4 className="text-xs font-semibold uppercase tracking-wider text-[#F3EBDD]">
                  2. Backend Validation
                </h4>
                <span className="font-mono text-[11px] text-[#A7A69E]">Authoritative</span>
              </div>

              <dl className="space-y-2 text-xs">
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-[#A7A69E]">Log Outcome</dt>
                  <dd className={`font-medium text-right ${logOutcomeColorClass(selectedLog.status)}`}>
                    {formatAiLogStatusLabel(selectedLog.status)}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-[#A7A69E]">Backend Decision Status</dt>
                  <dd className="font-mono text-[#F3EBDD] text-right">
                    {selectedLog.decision_status ?? '—'}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-[#A7A69E]">Backend Confidence</dt>
                  <dd className="font-mono tabular-nums text-[#F3EBDD] text-right">
                    {selectedLog.backend_confidence_score !== null
                      ? `${selectedLog.backend_confidence_score.toFixed(2)}%`
                      : '—'}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-[#A7A69E]">Error Category</dt>
                  <dd className="font-mono text-[#F3EBDD] text-right">
                    {selectedLog.error_category ?? '—'}
                  </dd>
                </div>
              </dl>

              {selectedLog.error_message && (
                <div className="flex items-start gap-2 rounded-lg border border-[#B85C52]/40 bg-[#242521] p-2.5 text-xs text-[#B85C52]">
                  <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                  <span className="min-w-0 break-words">{selectedLog.error_message}</span>
                </div>
              )}
            </div>

            {/* 3. Persisted Match & Human Review */}
            <div className="rounded-xl border border-[#D6C5A5]/20 bg-[#171817] p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h4 className="text-xs font-semibold uppercase tracking-wider text-[#F3EBDD]">
                  3. Persisted Match &amp; Human Review
                </h4>
              </div>

              <dl className="space-y-2 text-xs">
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-[#A7A69E]">Persisted Match ID</dt>
                  <dd className="font-mono text-[#F3EBDD] text-right break-all">
                    {selectedLog.match_id ?? 'None (unlinked log)'}
                  </dd>
                </div>

                {linkedMatch ? (
                  <>
                    <div className="flex items-baseline justify-between gap-3">
                      <dt className="text-[#A7A69E]">Current Match Status</dt>
                      <dd className="font-medium text-[#D6C5A5] text-right">
                        {formatMatchStatusLabel(linkedMatch.status)}
                      </dd>
                    </div>
                    <div className="flex items-baseline justify-between gap-3">
                      <dt className="text-[#A7A69E]">Human Reviewed</dt>
                      <dd className="font-mono text-[#F3EBDD] text-right">
                        {linkedMatch.reviewed_at
                          ? formatUtcDateTime(linkedMatch.reviewed_at)
                          : 'Awaiting human decision'}
                      </dd>
                    </div>
                    {linkedMatch.decision_reason && (
                      <div className="border-t border-[#D6C5A5]/10 pt-2">
                        <dt className="text-[#A7A69E]">Decision Reason</dt>
                        <dd className="mt-1 text-[#F3EBDD] break-words">
                          {linkedMatch.decision_reason}
                        </dd>
                      </div>
                    )}
                  </>
                ) : (
                  <p className="text-[#A7A69E] leading-relaxed pt-1">
                    {selectedLog.match_id
                      ? 'Use "Open Match Inspector" above to fetch the current human review state from FastAPI.'
                      : 'This Stage 4 log has no persisted Match record (for example, pre-gate skip, API failure, or rejected output).'}
                  </p>
                )}
              </dl>
            </div>
          </div>

          {/* Supplied Candidate Allowlist, Supporting Clues, Uncertainty Flags */}
          <div className="grid grid-cols-1 gap-4 md:grid-cols-3 text-xs border-t border-[#D6C5A5]/10 pt-4">
            <div>
              <div className="font-medium text-[#A7A69E]">
                Candidate IDs Supplied ({selectedLog.candidate_ids_supplied.length})
              </div>
              {selectedLog.candidate_ids_supplied.length > 0 ? (
                <ul className="mt-1.5 space-y-1 font-mono text-[11px] text-[#F3EBDD]">
                  {selectedLog.candidate_ids_supplied.map((id) => (
                    <li
                      key={id}
                      className={`truncate ${
                        id === selectedLog.selected_candidate_id ? 'text-[#D6C5A5]' : ''
                      }`}
                    >
                      {id}
                      {id === selectedLog.selected_candidate_id ? ' (selected)' : ''}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-1.5 text-[#A7A69E]">None supplied (pre-gate skip)</p>
              )}
            </div>

            <div>
              <div className="font-medium text-[#A7A69E]">Supporting Clues</div>
              {selectedLog.supporting_evidence.length > 0 ? (
                <ul className="mt-1.5 list-disc pl-4 space-y-1 text-[#F3EBDD]">
                  {selectedLog.supporting_evidence.map((clue, idx) => (
                    <li key={idx} className="break-words">
                      {clue}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-1.5 text-[#A7A69E]">No supporting clues persisted</p>
              )}
            </div>

            <div>
              <div className="font-medium text-[#C79248]">Uncertainty Flags</div>
              {selectedLog.uncertainty_flags.length > 0 ? (
                <ul className="mt-1.5 list-disc pl-4 space-y-1 text-[#C79248]">
                  {selectedLog.uncertainty_flags.map((flag, idx) => (
                    <li key={idx} className="break-words">
                      {flag}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-1.5 text-[#A7A69E]">No uncertainty flags recorded</p>
              )}
            </div>
          </div>
        </section>
      )}
    </div>
  );
};
