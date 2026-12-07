import React from 'react';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  XCircle,
} from 'lucide-react';
import {
  deriveRunStageLabel,
  formatRunDuration,
  formatRunStatusLabel,
  formatUtcDateTime,
  isNonTerminalRunStatus,
  MAX_AI_LOG_REFRESH_ATTEMPTS,
  type AiLogRefreshSnapshot,
  type RunPollSnapshot,
} from '../../services/runMonitoring';
import type { AIAssistDispatchResponse, ImportStatus, ReconciliationRun } from '../../types/reconciliation';

interface RunMonitorBannerProps {
  monitoredRun: ReconciliationRun | null;
  pollSnapshot: RunPollSnapshot;
  aiAssistDispatch: AIAssistDispatchResponse | null;
  aiLogRefreshSnapshot?: AiLogRefreshSnapshot;
  onCheckStatusNow: () => void;
  onRetryPoll: () => void;
  onRefreshAiLogsNow?: () => void;
  onRetryAiLogs?: () => void;
  onInspectAiLogs: (runId: string) => void;
  onDismissAiNotice: () => void;
}

function runStatusAccent(status: ImportStatus): string {
  switch (status) {
    case 'completed':
      return 'text-[#4F8A6B]';
    case 'failed':
      return 'text-[#B85C52]';
    case 'processing':
      return 'text-[#D6C5A5]';
    case 'pending':
      return 'text-[#C79248]';
  }
}

function RunStatusIcon({ status }: { status: ImportStatus }) {
  switch (status) {
    case 'completed':
      return <CheckCircle2 className="h-4 w-4 text-[#4F8A6B] shrink-0" />;
    case 'failed':
      return <XCircle className="h-4 w-4 text-[#B85C52] shrink-0" />;
    case 'processing':
      return <Activity className="h-4 w-4 text-[#D6C5A5] animate-pulse shrink-0" />;
    case 'pending':
      return <Clock className="h-4 w-4 text-[#C79248] shrink-0" />;
  }
}

export const RunMonitorBanner: React.FC<RunMonitorBannerProps> = ({
  monitoredRun,
  pollSnapshot,
  aiAssistDispatch,
  aiLogRefreshSnapshot,
  onCheckStatusNow,
  onRetryPoll,
  onRefreshAiLogsNow,
  onRetryAiLogs,
  onInspectAiLogs,
  onDismissAiNotice,
}) => {
  const showAiBanner = Boolean(
    aiAssistDispatch ||
      aiLogRefreshSnapshot?.isRefreshing ||
      aiLogRefreshSnapshot?.lastError ||
      aiLogRefreshSnapshot?.timedOut ||
      aiLogRefreshSnapshot?.completed
  );

  if (!monitoredRun && !pollSnapshot.lastError && !showAiBanner) {
    return null;
  }

  const activeAiRunId = aiAssistDispatch?.run_id ?? aiLogRefreshSnapshot?.runId ?? null;
  const activeNonTerminal = monitoredRun ? isNonTerminalRunStatus(monitoredRun.status) : false;

  return (
    <section aria-label="Active reconciliation run status" className="space-y-3">
      {monitoredRun && (
        <div
          className={`rounded-xl border bg-[#242521] p-4 ${
            activeNonTerminal
              ? 'border-[#D6C5A5]/45'
              : monitoredRun.status === 'failed'
                ? 'border-[#B85C52]/45'
                : 'border-[#4F8A6B]/35'
          }`}
        >
          <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
            <div className="space-y-1.5 min-w-0">
              <div className="flex flex-wrap items-center gap-2.5 text-xs">
                <RunStatusIcon status={monitoredRun.status} />
                <span className={`font-semibold ${runStatusAccent(monitoredRun.status)}`}>
                  {formatRunStatusLabel(monitoredRun.status)}
                </span>
                <span className="text-[#A7A69E]" aria-hidden="true">
                  ·
                </span>
                <span className="font-mono text-[#D6C5A5]" title={monitoredRun.id}>
                  Run {monitoredRun.id.slice(0, 8)}
                </span>
                <span className="text-[#A7A69E]" aria-hidden="true">
                  ·
                </span>
                <span className="text-[#F3EBDD]">{deriveRunStageLabel(monitoredRun)}</span>
                {pollSnapshot.isPolling && (
                  <span className="font-mono text-[11px] text-[#D6C5A5]">
                    (Polling backend status)
                  </span>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-[#A7A69E] font-mono tabular-nums">
                <span>Started: {formatUtcDateTime(monitoredRun.started_at)}</span>
                {monitoredRun.completed_at && (
                  <span>Completed: {formatUtcDateTime(monitoredRun.completed_at)}</span>
                )}
                <span>Duration: {formatRunDuration(monitoredRun.duration_ms)}</span>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 shrink-0">
              {activeNonTerminal && (
                <button
                  type="button"
                  onClick={onCheckStatusNow}
                  className="rq-btn-secondary h-8 px-3"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${pollSnapshot.isPolling ? 'animate-spin' : ''}`} />
                  <span>Check Status</span>
                </button>
              )}

              {monitoredRun.status === 'completed' && (
                <button
                  type="button"
                  onClick={() => onInspectAiLogs(monitoredRun.id)}
                  className="rq-btn-outline-champagne h-8 px-3"
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>Inspect AI Logs ({monitoredRun.ai_invoked_count})</span>
                </button>
              )}
            </div>
          </div>

          <div className="mt-3 grid grid-cols-2 gap-3 border-t border-[#D6C5A5]/10 pt-3 sm:grid-cols-5 text-xs">
            <div>
              <div className="text-[11px] text-[#A7A69E]">Processed</div>
              <div className="mt-0.5 font-mono tabular-nums text-[#F3EBDD]">
                {activeNonTerminal && monitoredRun.total_processed === 0
                  ? 'Pending commit'
                  : monitoredRun.total_processed}
              </div>
            </div>
            <div>
              <div className="text-[11px] text-[#A7A69E]">Auto-Matched</div>
              <div className="mt-0.5 font-mono tabular-nums text-[#4F8A6B]">
                {monitoredRun.auto_matched_count}
              </div>
            </div>
            <div>
              <div className="text-[11px] text-[#A7A69E]">Needs Review</div>
              <div className="mt-0.5 font-mono tabular-nums text-[#C79248]">
                {monitoredRun.review_count}
              </div>
            </div>
            <div>
              <div className="text-[11px] text-[#A7A69E]">Unmatched</div>
              <div className="mt-0.5 font-mono tabular-nums text-[#F3EBDD]">
                {monitoredRun.unmatched_count}
              </div>
            </div>
            <div>
              <div className="text-[11px] text-[#A7A69E]">AI Calls Logged</div>
              <div className="mt-0.5 font-mono tabular-nums text-[#D6C5A5]">
                {monitoredRun.ai_invoked_count}
              </div>
            </div>
          </div>

          {monitoredRun.status === 'failed' && monitoredRun.error_message && (
            <div className="mt-3 flex items-start gap-2 rounded-lg border border-[#B85C52]/40 bg-[#171817] p-2.5 text-xs text-[#B85C52]">
              <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
              <span className="min-w-0 break-words">{monitoredRun.error_message}</span>
            </div>
          )}
        </div>
      )}

      {pollSnapshot.lastError && (
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-xl border border-[#B85C52]/45 bg-[#242521] p-3.5 text-xs text-[#B85C52]">
          <div className="flex items-start gap-2.5 min-w-0">
            <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
            <div className="min-w-0 space-y-0.5">
              <div className="font-medium">
                Status polling failed ({pollSnapshot.consecutiveErrors} attempt
                {pollSnapshot.consecutiveErrors === 1 ? '' : 's'}) — no duplicate run was submitted.
              </div>
              <div className="text-[#F3EBDD]/85 break-words">{pollSnapshot.lastError}</div>
            </div>
          </div>
          <button
            type="button"
            onClick={onRetryPoll}
            className="rq-btn-secondary h-8 px-3 w-full sm:w-auto"
          >
            Retry Status Check
          </button>
        </div>
      )}

      {showAiBanner && (
        <div
          className={`flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-xl border bg-[#242521] p-3.5 text-xs ${
            aiLogRefreshSnapshot?.lastError
              ? 'border-[#B85C52]/45'
              : aiLogRefreshSnapshot?.timedOut
                ? 'border-[#C79248]/40'
                : aiLogRefreshSnapshot?.completed
                  ? 'border-[#4F8A6B]/40'
                  : 'border-[#D6C5A5]/30'
          }`}
        >
          <div className="flex items-start gap-2.5 min-w-0">
            <Sparkles className="h-4 w-4 shrink-0 mt-0.5 text-[#D6C5A5]" />
            <div className="min-w-0 space-y-1">
              {aiAssistDispatch && (
                <>
                  <div className="text-[#F3EBDD] font-medium break-words">
                    {aiAssistDispatch.message}
                  </div>
                  <div className="font-mono text-[11px] text-[#A7A69E]">
                    Run {aiAssistDispatch.run_id.slice(0, 8)} · Model{' '}
                    {aiAssistDispatch.model_identifier} · Prompt {aiAssistDispatch.prompt_version} ·
                    Dispatch {aiAssistDispatch.status}
                  </div>
                </>
              )}

              {aiLogRefreshSnapshot?.isRefreshing && (
                <div className="flex items-center gap-2 text-[#D6C5A5]">
                  <RefreshCw className="h-3 w-3 animate-spin shrink-0" />
                  <span>
                    Checking persisted Stage 4 AI logs (attempt{' '}
                    {aiLogRefreshSnapshot.attempts}/{MAX_AI_LOG_REFRESH_ATTEMPTS}) — logs commit when
                    the backend worker completes.
                  </span>
                </div>
              )}

              {aiLogRefreshSnapshot?.completed && (
                <div className="text-[#4F8A6B] font-medium">
                  Stage 4 AI logs updated ({aiLogRefreshSnapshot.lastLogCount} persisted{' '}
                  {aiLogRefreshSnapshot.lastLogCount === 1 ? 'record' : 'records'}).
                </div>
              )}

              {aiLogRefreshSnapshot?.timedOut && !aiLogRefreshSnapshot.isRefreshing && (
                <div className="text-[#C79248]">
                  Bounded AI log monitoring window ended ({aiLogRefreshSnapshot.attempts} checks) —
                  no new terminal logs committed yet. Use Refresh AI Logs to check again (no new AI
                  pass will be queued).
                </div>
              )}

              {aiLogRefreshSnapshot?.lastError && (
                <div className="text-[#B85C52] break-words">
                  AI log refresh failed ({aiLogRefreshSnapshot.consecutiveErrors}{' '}
                  {aiLogRefreshSnapshot.consecutiveErrors === 1 ? 'attempt' : 'attempts'}):{' '}
                  {aiLogRefreshSnapshot.lastError} — no duplicate AI run was queued.
                </div>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            {aiLogRefreshSnapshot?.lastError &&
            !aiLogRefreshSnapshot.isRefreshing &&
            onRetryAiLogs ? (
              <button
                type="button"
                onClick={onRetryAiLogs}
                className="rq-btn-secondary h-8 px-3"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                <span>Retry AI Log Refresh</span>
              </button>
            ) : (
              activeAiRunId &&
              onRefreshAiLogsNow && (
                <button
                  type="button"
                  onClick={onRefreshAiLogsNow}
                  className="rq-btn-secondary h-8 px-3"
                >
                  <RefreshCw
                    className={`h-3.5 w-3.5 ${
                      aiLogRefreshSnapshot?.isRefreshing ? 'animate-spin' : ''
                    }`}
                  />
                  <span>Refresh AI Logs</span>
                </button>
              )
            )}

            {activeAiRunId && (
              <button
                type="button"
                onClick={() => onInspectAiLogs(activeAiRunId)}
                className="rq-btn-outline-champagne h-8 px-3"
              >
                Inspect AI Logs
              </button>
            )}

            <button
              type="button"
              onClick={onDismissAiNotice}
              className="rq-btn-secondary h-8 px-3"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}
    </section>
  );
};

interface RunHistoryPanelProps {
  runs: ReconciliationRun[];
  monitoredRunId: string | null;
  isLiveAuthenticated: boolean;
  loading: boolean;
  error: string | null;
  page: number;
  pageSize: number;
  hasNextPage: boolean;
  onRefresh: () => void;
  onPageChange: (nextPage: number) => void;
  onResumePoll: (run: ReconciliationRun) => void;
  onInspectAiLogs: (runId: string) => void;
}

export const RunHistoryPanel: React.FC<RunHistoryPanelProps> = ({
  runs,
  monitoredRunId,
  isLiveAuthenticated,
  loading,
  error,
  page,
  pageSize,
  hasNextPage,
  onRefresh,
  onPageChange,
  onResumePoll,
  onInspectAiLogs,
}) => {
  return (
    <div className="space-y-4">
      <div className="rq-toolbar">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="font-display text-2xl font-semibold text-[#F3EBDD]">
              Reconciliation Run History
            </h2>
            <p className="mt-0.5 text-xs text-[#A7A69E]">
              Persisted backend runs from{' '}
              <span className="font-mono text-[#D6C5A5]">GET /api/v1/reconciliations</span>.
              Cancellation is not supported by the backend worker API.
            </p>
          </div>

          {isLiveAuthenticated && (
            <button
              type="button"
              disabled={loading}
              onClick={onRefresh}
              className="rq-btn-secondary"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              <span>Refresh History</span>
            </button>
          )}
        </div>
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

      <section className="rq-card overflow-hidden">
        <div className="overflow-x-auto">
          <table className="rq-table">
            <thead className="rq-thead">
              <tr>
                <th className="rq-th">Run &amp; Stage</th>
                <th className="rq-th">Status</th>
                <th className="rq-th">Timestamps</th>
                <th className="rq-th text-right">Duration</th>
                <th className="rq-th text-right">Counters</th>
                <th className="rq-th">Error</th>
                <th className="rq-th text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                Array.from({ length: 4 }).map((_, idx) => (
                  <tr key={idx} className="border-b border-[#D6C5A5]/8">
                    <td colSpan={7} className="px-4 py-4">
                      <div className="h-4 w-full animate-pulse rounded bg-[#2C2D28]" />
                    </td>
                  </tr>
                ))
              ) : runs.length === 0 ? (
                <tr>
                  <td colSpan={7} className="p-0">
                    <div className="rq-empty-state">
                      <Clock className="h-7 w-7 text-[#D6C5A5]/60" />
                      <p className="mt-3 text-sm font-medium text-[#F3EBDD]">
                        No persisted reconciliation runs found
                      </p>
                      <p className="mt-1 max-w-md text-xs text-[#A7A69E] leading-relaxed">
                        {isLiveAuthenticated
                          ? 'Start a Stages 1–3 reconciliation run to record execution telemetry and review outputs.'
                          : 'AI Studio preview runs without FastAPI/PostgreSQL. Historical runs appear here when connected to a live backend.'}
                      </p>
                    </div>
                  </td>
                </tr>
              ) : (
                runs.map((run) => {
                  const isRunning = isNonTerminalRunStatus(run.status);
                  const isHighlighted = isRunning || run.id === monitoredRunId;
                  return (
                    <tr
                      key={run.id}
                      className={`border-b border-[#D6C5A5]/8 transition-colors ${
                        isHighlighted ? 'champagne-active-row' : 'hover:bg-[#2C2D28]/60'
                      }`}
                    >
                      <td className="rq-td whitespace-nowrap">
                        <div className="flex items-center gap-2 font-mono text-[#D6C5A5]" title={run.id}>
                          <span>{run.id.slice(0, 8)}</span>
                          {isRunning && (
                            <span className="rounded bg-[#D6C5A5]/15 px-1.5 py-0.5 text-[10px] font-sans font-medium text-[#D6C5A5]">
                              Active
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 text-[11px] text-[#A7A69E]">
                          {deriveRunStageLabel(run)}
                        </div>
                      </td>

                      <td className="rq-td whitespace-nowrap">
                        <div className="flex items-center gap-2">
                          <RunStatusIcon status={run.status} />
                          <span className={`font-medium ${runStatusAccent(run.status)}`}>
                            {formatRunStatusLabel(run.status)}
                          </span>
                        </div>
                      </td>

                      <td className="rq-td font-mono text-[11px] text-[#A7A69E] whitespace-nowrap">
                        <div className="text-[#F3EBDD]">{formatUtcDateTime(run.started_at)}</div>
                        <div>
                          {run.completed_at
                            ? `Done ${formatUtcDateTime(run.completed_at)}`
                            : 'Not completed'}
                        </div>
                      </td>

                      <td className="rq-td text-right font-mono tabular-nums text-[#F3EBDD] whitespace-nowrap">
                        {formatRunDuration(run.duration_ms)}
                      </td>

                      <td className="rq-td text-right font-mono tabular-nums whitespace-nowrap">
                        <div className="text-[#F3EBDD]">
                          {run.total_processed} processed · {run.auto_matched_count} auto
                        </div>
                        <div className="mt-0.5 text-[11px] text-[#A7A69E]">
                          {run.review_count} review · {run.unmatched_count} unmatched ·{' '}
                          {run.ai_invoked_count} AI
                        </div>
                      </td>

                      <td className="rq-td max-w-[240px]">
                        {run.error_message ? (
                          <span className="text-[#B85C52] break-words">{run.error_message}</span>
                        ) : (
                          <span className="text-[#A7A69E]">—</span>
                        )}
                      </td>

                      <td className="rq-td text-right whitespace-nowrap">
                        <div className="inline-flex items-center justify-end gap-2">
                          {isRunning && (
                            <button
                              type="button"
                              onClick={() => onResumePoll(run)}
                              className="rq-btn-secondary h-8 px-2.5"
                            >
                              <Activity className="h-3.5 w-3.5" />
                              <span>Monitor</span>
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => onInspectAiLogs(run.id)}
                            className="rq-btn-outline-champagne h-8 px-2.5"
                          >
                            <Sparkles className="h-3.5 w-3.5" />
                            <span>AI Logs</span>
                          </button>
                        </div>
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
            {runs.length === 0 ? '0' : `${page * pageSize + 1}–${page * pageSize + runs.length}`}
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
    </div>
  );
};
