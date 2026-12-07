import type {
  AISuggestionLogRecord,
  ImportStatus,
  MatchRecord,
  ReconciliationRun,
} from '../types/reconciliation';

export const RUN_POLL_INTERVAL_MS = 2500;
export const MAX_CONSECUTIVE_POLL_ERRORS = 4;
export const AI_LOG_REFRESH_INTERVAL_MS = 2500;
export const MAX_AI_LOG_REFRESH_ATTEMPTS = 12;
export const MAX_CONSECUTIVE_AI_LOG_ERRORS = 3;
export const DEFAULT_RUN_HISTORY_PAGE_SIZE = 10;
export const DEFAULT_AI_LOGS_PAGE_SIZE = 25;

export const TERMINAL_RUN_STATUSES: ReadonlySet<ImportStatus> = new Set<ImportStatus>([
  'completed',
  'failed',
]);

export const TERMINAL_AI_LOG_STATUSES: ReadonlySet<AISuggestionLogRecord['status']> = new Set<
  AISuggestionLogRecord['status']
>(['completed', 'skipped', 'failed', 'rejected_output']);

export function isTerminalAiLogStatus(status: AISuggestionLogRecord['status']): boolean {
  return TERMINAL_AI_LOG_STATUSES.has(status);
}

export function isNonTerminalAiLogStatus(status: AISuggestionLogRecord['status']): boolean {
  return status === 'pending' || status === 'processing';
}

export type AiLogStatusFilter =
  | 'all'
  | 'completed'
  | 'skipped'
  | 'failed'
  | 'rejected_output'
  | 'pending'
  | 'processing';

export function isTerminalRunStatus(status: ImportStatus): boolean {
  return TERMINAL_RUN_STATUSES.has(status);
}

export function isNonTerminalRunStatus(status: ImportStatus): boolean {
  return status === 'pending' || status === 'processing';
}

export function findActiveNonTerminalRun(runs: ReconciliationRun[]): ReconciliationRun | null {
  return runs.find((run) => isNonTerminalRunStatus(run.status)) ?? null;
}

/**
 * Redact potential secrets, bearer tokens, raw API keys, or stack trace internals
 * before presenting persisted operational errors or model explanations in the UI.
 */
export function sanitizeOperationalText(
  raw: string | null | undefined,
  maxLength = 800
): string | null {
  if (typeof raw !== 'string') return null;
  // Strip any HTML tags and ASCII control characters except standard newlines/tabs.
  let cleaned = raw
    .replace(/<[^>]*>/g, '')
    .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '')
    .trim();

  if (!cleaned) return null;

  // Truncate Python tracebacks before exposing internal file paths.
  const tracebackIdx = cleaned.indexOf('Traceback (most recent call last)');
  if (tracebackIdx !== -1) {
    cleaned = cleaned.slice(0, tracebackIdx).trim() || 'Execution failed on backend worker.';
  }

  // Redact common credential/token formats.
  cleaned = cleaned
    .replace(/AIza[0-9A-Za-z\-_]{16,}/g, '[REDACTED_KEY]')
    .replace(/Bearer\s+[A-Za-z0-9\-._~+/]+=*/gi, 'Bearer [REDACTED]')
    .replace(/(api[_-]?key|secret|token|password)\s*[:=]\s*\S+/gi, '$1=[REDACTED]')
    .replace(/(\/[A-Za-z0-9_.-]+){3,}\.py\b/g, '[internal-module]');

  if (cleaned.length > maxLength) {
    return `${cleaned.slice(0, maxLength - 3)}...`;
  }
  return cleaned;
}

export function parseReconciliationRun(raw: unknown): ReconciliationRun {
  const rec = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const statusRaw = typeof rec.status === 'string' ? rec.status : 'failed';
  const status: ImportStatus =
    statusRaw === 'pending' ||
    statusRaw === 'processing' ||
    statusRaw === 'completed' ||
    statusRaw === 'failed'
      ? statusRaw
      : 'failed';

  const durationNum =
    rec.duration_ms !== null && rec.duration_ms !== undefined && Number.isFinite(Number(rec.duration_ms))
      ? Number(rec.duration_ms)
      : null;

  const snapshot =
    rec.config_snapshot && typeof rec.config_snapshot === 'object' && !Array.isArray(rec.config_snapshot)
      ? (rec.config_snapshot as Record<string, unknown>)
      : {};

  return {
    id: String(rec.id ?? ''),
    workspace_id: String(rec.workspace_id ?? ''),
    triggered_by: String(rec.triggered_by ?? ''),
    celery_task_id: typeof rec.celery_task_id === 'string' ? rec.celery_task_id : null,
    idempotency_key: typeof rec.idempotency_key === 'string' ? rec.idempotency_key : null,
    status,
    total_processed: Number.isFinite(Number(rec.total_processed)) ? Number(rec.total_processed) : 0,
    auto_matched_count: Number.isFinite(Number(rec.auto_matched_count))
      ? Number(rec.auto_matched_count)
      : 0,
    review_count: Number.isFinite(Number(rec.review_count)) ? Number(rec.review_count) : 0,
    unmatched_count: Number.isFinite(Number(rec.unmatched_count)) ? Number(rec.unmatched_count) : 0,
    ai_invoked_count: Number.isFinite(Number(rec.ai_invoked_count))
      ? Number(rec.ai_invoked_count)
      : 0,
    duration_ms: durationNum,
    error_message: sanitizeOperationalText(
      typeof rec.error_message === 'string' ? rec.error_message : null,
      400
    ),
    config_snapshot: snapshot,
    started_at: typeof rec.started_at === 'string' ? rec.started_at : new Date(0).toISOString(),
    completed_at: typeof rec.completed_at === 'string' ? rec.completed_at : null,
  };
}

export function formatRunStatusLabel(status: ImportStatus): string {
  switch (status) {
    case 'pending':
      return 'Queued';
    case 'processing':
      return 'Running';
    case 'completed':
      return 'Completed';
    case 'failed':
      return 'Failed';
  }
}

export function deriveRunStageLabel(run: ReconciliationRun): string {
  const snapshotStages = Array.isArray(run.config_snapshot?.stages_enabled)
    ? run.config_snapshot.stages_enabled.filter((s): s is string => typeof s === 'string')
    : [];

  const hasDeterministic =
    snapshotStages.length === 0 ||
    snapshotStages.some((s) => s.startsWith('stage_1') || s.startsWith('stage_2') || s.startsWith('stage_3'));

  if (hasDeterministic && run.ai_invoked_count > 0) {
    return 'Stages 1–3 + Stage 4 AI';
  }
  if (hasDeterministic) {
    return 'Stages 1–3 Deterministic';
  }
  return snapshotStages.join(', ');
}

export function formatRunDuration(durationMs: number | null): string {
  if (durationMs === null || !Number.isFinite(durationMs)) return '—';
  if (durationMs < 1000) return `${Math.round(durationMs)} ms`;
  return `${(durationMs / 1000).toFixed(2)}s`;
}

export function formatUtcDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return `${parsed.toISOString().replace('T', ' ').slice(0, 19)} UTC`;
}

function asStringArray(value: unknown, sanitizeItems = false): string[] {
  if (!Array.isArray(value)) return [];
  const result: string[] = [];
  for (const item of value) {
    if (typeof item !== 'string') continue;
    const text = sanitizeItems ? sanitizeOperationalText(item, 400) : item.trim();
    if (text) result.push(text);
  }
  return result;
}

export function parseAiSuggestionLog(raw: unknown): AISuggestionLogRecord {
  const rec = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const rawStatus = typeof rec.status === 'string' ? rec.status : 'failed';
  const status: AISuggestionLogRecord['status'] =
    rawStatus === 'pending' ||
    rawStatus === 'processing' ||
    rawStatus === 'completed' ||
    rawStatus === 'skipped' ||
    rawStatus === 'failed' ||
    rawStatus === 'rejected_output'
      ? rawStatus
      : 'failed';

  const modelScore =
    rec.model_confidence_score !== null &&
    rec.model_confidence_score !== undefined &&
    Number.isFinite(Number(rec.model_confidence_score))
      ? Number(rec.model_confidence_score)
      : null;

  const backendScore =
    rec.backend_confidence_score !== null &&
    rec.backend_confidence_score !== undefined &&
    Number.isFinite(Number(rec.backend_confidence_score))
      ? Number(rec.backend_confidence_score)
      : null;

  return {
    id: String(rec.id ?? ''),
    run_id: typeof rec.run_id === 'string' ? rec.run_id : null,
    bank_line_id: String(rec.bank_line_id ?? ''),
    match_id: typeof rec.match_id === 'string' ? rec.match_id : null,
    status,
    model_identifier:
      typeof rec.model_identifier === 'string' && rec.model_identifier.trim()
        ? rec.model_identifier.trim()
        : 'Unknown model',
    prompt_version:
      typeof rec.prompt_version === 'string' && rec.prompt_version.trim()
        ? rec.prompt_version.trim()
        : '—',
    candidate_ids_supplied: asStringArray(rec.candidate_ids_supplied, false),
    selected_candidate_id:
      typeof rec.selected_candidate_id === 'string' && rec.selected_candidate_id.trim()
        ? rec.selected_candidate_id.trim()
        : null,
    model_confidence_score: modelScore,
    backend_confidence_score: backendScore,
    decision_status:
      typeof rec.decision_status === 'string' && rec.decision_status.trim()
        ? rec.decision_status.trim()
        : null,
    explanation: sanitizeOperationalText(
      typeof rec.explanation === 'string' ? rec.explanation : null,
      1000
    ),
    supporting_evidence: asStringArray(rec.supporting_evidence, true),
    uncertainty_flags: asStringArray(rec.uncertainty_flags, true),
    error_category:
      typeof rec.error_category === 'string' && rec.error_category.trim()
        ? rec.error_category.trim()
        : null,
    error_message: sanitizeOperationalText(
      typeof rec.error_message === 'string' ? rec.error_message : null,
      500
    ),
    processed_at:
      typeof rec.processed_at === 'string' ? rec.processed_at : new Date(0).toISOString(),
  };
}

export function formatAiLogStatusLabel(status: AISuggestionLogRecord['status']): string {
  switch (status) {
    case 'completed':
      return 'Accepted Output';
    case 'skipped':
      return 'Skipped (Pre-Gate)';
    case 'rejected_output':
      return 'Rejected Output';
    case 'failed':
      return 'API Failed';
    case 'processing':
      return 'Processing';
    case 'pending':
      return 'Pending';
  }
}

export function filterAiLogsLocally(
  logs: AISuggestionLogRecord[],
  options: { statusFilter: AiLogStatusFilter; searchQuery: string }
): AISuggestionLogRecord[] {
  const q = options.searchQuery.trim().toLowerCase();
  return logs.filter((log) => {
    if (options.statusFilter !== 'all' && log.status !== options.statusFilter) {
      return false;
    }
    if (!q) return true;
    const fields = [
      log.id,
      log.bank_line_id,
      log.match_id,
      log.selected_candidate_id,
      log.model_identifier,
      log.decision_status,
      log.error_category,
      log.explanation,
      ...log.candidate_ids_supplied,
    ];
    return fields.some((f) => Boolean(f && f.toLowerCase().includes(q)));
  });
}

/**
 * Associate a MatchRecord with its persisted AISuggestionLogRecord using backend IDs only.
 * Never fabricates a link:
 * 1. Exact `log.match_id === match.id` match wins.
 * 2. Otherwise, matches on `log.bank_line_id === match.bank_line.id` ONLY when `log.match_id === null`
 *    (e.g., AI pass evaluated an unmatched/review bank line before or without linking a Match ID).
 */
export function findRelatedAiLogForMatch(
  match: Pick<MatchRecord, 'id' | 'bank_line'>,
  logs: AISuggestionLogRecord[]
): AISuggestionLogRecord | null {
  const byMatchId = logs.find((log) => log.match_id === match.id);
  if (byMatchId) return byMatchId;

  const byBankUnlinked = logs.find(
    (log) => log.bank_line_id === match.bank_line.id && log.match_id === null
  );
  return byBankUnlinked ?? null;
}

export interface RunPollSnapshot {
  isPolling: boolean;
  runId: string | null;
  workspaceId: string | null;
  consecutiveErrors: number;
  lastError: string | null;
}

export interface RunPollerCallbacks {
  fetchRun: (runId: string) => Promise<ReconciliationRun>;
  onUpdate: (run: ReconciliationRun) => void;
  onTerminal: (run: ReconciliationRun) => void;
  onError: (message: string, snapshot: RunPollSnapshot) => void;
  onStateChange?: (snapshot: RunPollSnapshot) => void;
  intervalMs?: number;
  maxConsecutiveErrors?: number;
  scheduleTimer?: (fn: () => void, ms: number) => ReturnType<typeof setTimeout>;
  cancelTimer?: (handle: ReturnType<typeof setTimeout>) => void;
}

export interface RunPollerController {
  start: (runId: string, workspaceId: string) => void;
  retry: () => void;
  pollNow: () => Promise<void>;
  stop: () => void;
  setWorkspace: (workspaceId: string | null) => void;
  getSnapshot: () => RunPollSnapshot;
}

/**
 * Bounded, overlap-safe, workspace-isolated async run polling state machine.
 * - Never starts without an explicit `runId` from a backend response or run list.
 * - Prevents concurrent overlapping GET `/reconciliations/{run_id}` calls.
 * - Discards stale responses if workspace changed, polling stopped, or a newer run started.
 * - Stops immediately on terminal states (`completed` / `failed`) or repeated failures.
 * - Never submits duplicate POST `/reconciliations/run` requests.
 */
export function createRunPoller(callbacks: RunPollerCallbacks): RunPollerController {
  const intervalMs = callbacks.intervalMs ?? RUN_POLL_INTERVAL_MS;
  const maxErrors = callbacks.maxConsecutiveErrors ?? MAX_CONSECUTIVE_POLL_ERRORS;
  const scheduleTimer = callbacks.scheduleTimer ?? ((fn, ms) => setTimeout(fn, ms));
  const cancelTimer = callbacks.cancelTimer ?? ((handle) => clearTimeout(handle));

  let activeRunId: string | null = null;
  let activeWorkspaceId: string | null = null;
  let epoch = 0;
  let isPolling = false;
  let inFlight = false;
  let consecutiveErrors = 0;
  let lastError: string | null = null;
  let timerHandle: ReturnType<typeof setTimeout> | null = null;

  const snapshot = (): RunPollSnapshot => ({
    isPolling,
    runId: activeRunId,
    workspaceId: activeWorkspaceId,
    consecutiveErrors,
    lastError,
  });

  const emitState = () => {
    callbacks.onStateChange?.(snapshot());
  };

  const clearScheduled = () => {
    if (timerHandle !== null) {
      cancelTimer(timerHandle);
      timerHandle = null;
    }
  };

  const stopInternal = (clearRunTarget: boolean) => {
    epoch += 1;
    clearScheduled();
    isPolling = false;
    inFlight = false;
    if (clearRunTarget) {
      activeRunId = null;
    }
    emitState();
  };

  const scheduleNext = (expectedEpoch: number) => {
    clearScheduled();
    if (!isPolling || expectedEpoch !== epoch) return;
    timerHandle = scheduleTimer(() => {
      timerHandle = null;
      if (!isPolling || expectedEpoch !== epoch) return;
      void pollOnce();
    }, intervalMs);
  };

  const pollOnce = async () => {
    if (!isPolling || !activeRunId || !activeWorkspaceId) return;
    if (inFlight) return;

    const reqEpoch = epoch;
    const reqRunId = activeRunId;
    const reqWorkspaceId = activeWorkspaceId;
    inFlight = true;

    try {
      const rawRun = await callbacks.fetchRun(reqRunId);
      if (reqEpoch !== epoch || reqWorkspaceId !== activeWorkspaceId || reqRunId !== activeRunId) {
        return;
      }

      const run = parseReconciliationRun(rawRun);
      if (run.workspace_id && run.workspace_id !== reqWorkspaceId) {
        return;
      }

      consecutiveErrors = 0;
      lastError = null;
      callbacks.onUpdate(run);

      if (isTerminalRunStatus(run.status)) {
        isPolling = false;
        clearScheduled();
        emitState();
        callbacks.onTerminal(run);
        return;
      }

      emitState();
      scheduleNext(reqEpoch);
    } catch (err) {
      if (reqEpoch !== epoch || reqWorkspaceId !== activeWorkspaceId || reqRunId !== activeRunId) {
        return;
      }

      consecutiveErrors += 1;
      const rawMsg =
        err instanceof Error ? err.message : 'Unable to fetch reconciliation run status.';
      lastError = sanitizeOperationalText(rawMsg, 300) ?? 'Status query failed.';

      if (consecutiveErrors >= maxErrors) {
        isPolling = false;
        clearScheduled();
      } else {
        scheduleNext(reqEpoch);
      }

      const snap = snapshot();
      emitState();
      callbacks.onError(lastError, snap);
    } finally {
      if (reqEpoch === epoch) {
        inFlight = false;
      }
    }
  };

  return {
    start(runId: string, workspaceId: string) {
      if (!runId || !workspaceId) return;
      if (isPolling && activeRunId === runId && activeWorkspaceId === workspaceId) {
        return;
      }
      epoch += 1;
      clearScheduled();
      activeRunId = runId;
      activeWorkspaceId = workspaceId;
      isPolling = true;
      inFlight = false;
      consecutiveErrors = 0;
      lastError = null;
      emitState();
      scheduleNext(epoch);
    },

    retry() {
      if (!activeRunId || !activeWorkspaceId) return;
      epoch += 1;
      clearScheduled();
      isPolling = true;
      inFlight = false;
      consecutiveErrors = 0;
      lastError = null;
      emitState();
      void pollOnce();
    },

    async pollNow() {
      await pollOnce();
    },

    stop() {
      stopInternal(true);
    },

    setWorkspace(workspaceId: string | null) {
      if (workspaceId === activeWorkspaceId) return;
      activeWorkspaceId = workspaceId;
      consecutiveErrors = 0;
      lastError = null;
      stopInternal(true);
    },

    getSnapshot: snapshot,
  };
}

export interface AiLogRefreshSnapshot {
  isRefreshing: boolean;
  runId: string | null;
  workspaceId: string | null;
  attempts: number;
  consecutiveErrors: number;
  lastError: string | null;
  timedOut: boolean;
  completed: boolean;
  lastLogCount: number;
}

export interface AiLogRefresherCallbacks {
  fetchAiLogs: (runId: string) => Promise<AISuggestionLogRecord[]>;
  onLogs: (logs: AISuggestionLogRecord[], runId: string) => void;
  onComplete: (logs: AISuggestionLogRecord[], runId: string) => void;
  onTimeout?: (snapshot: AiLogRefreshSnapshot) => void;
  onError?: (message: string, snapshot: AiLogRefreshSnapshot) => void;
  onStateChange?: (snapshot: AiLogRefreshSnapshot) => void;
  intervalMs?: number;
  maxAttempts?: number;
  maxConsecutiveErrors?: number;
  scheduleTimer?: (fn: () => void, ms: number) => ReturnType<typeof setTimeout>;
  cancelTimer?: (handle: ReturnType<typeof setTimeout>) => void;
}

export interface AiLogRefresherController {
  start: (
    runId: string,
    workspaceId: string,
    baselineLogs?: AISuggestionLogRecord[]
  ) => void;
  refreshNow: () => Promise<void>;
  retry: () => void;
  stop: () => void;
  setWorkspace: (workspaceId: string | null) => void;
  setActiveRun: (runId: string | null) => void;
  getSnapshot: () => AiLogRefreshSnapshot;
}

function aiLogSignature(log: AISuggestionLogRecord): string {
  return `${log.id}:${log.status}:${log.processed_at}`;
}

/**
 * Bounded, overlap-safe Stage 4 AI suggestion log refresher.
 *
 * Backend `POST /reconciliations/{run_id}/ai-assist` enqueues Celery asynchronously without
 * pre-creating `pending` log rows; logs commit atomically when Stage 4 finishes.
 * - Starts only after an explicit `start(runId, workspaceId)` call (post-dispatch).
 * - Handles empty `[]` (delayed worker commit) and non-terminal (`pending`/`processing`) logs.
 * - Stops when all known log records are terminal (and newer than baseline if prior logs existed),
 *   or when `maxAttempts` / `maxConsecutiveErrors` bounds are reached.
 * - Prevents overlapping requests and discards stale responses on run/workspace switch or unmount.
 * - Never re-dispatches `POST /ai-assist` when GET `/ai-logs` fails.
 */
export function createAiLogRefresher(
  callbacks: AiLogRefresherCallbacks
): AiLogRefresherController {
  const intervalMs = callbacks.intervalMs ?? AI_LOG_REFRESH_INTERVAL_MS;
  const maxAttempts = callbacks.maxAttempts ?? MAX_AI_LOG_REFRESH_ATTEMPTS;
  const maxErrors = callbacks.maxConsecutiveErrors ?? MAX_CONSECUTIVE_AI_LOG_ERRORS;
  const scheduleTimer = callbacks.scheduleTimer ?? ((fn, ms) => setTimeout(fn, ms));
  const cancelTimer = callbacks.cancelTimer ?? ((handle) => clearTimeout(handle));

  let activeRunId: string | null = null;
  let activeWorkspaceId: string | null = null;
  let epoch = 0;
  let isRefreshing = false;
  let inFlight = false;
  let attempts = 0;
  let consecutiveErrors = 0;
  let lastError: string | null = null;
  let timedOut = false;
  let completed = false;
  let lastLogCount = 0;
  let baselineSignatures = new Set<string>();
  let timerHandle: ReturnType<typeof setTimeout> | null = null;

  const snapshot = (): AiLogRefreshSnapshot => ({
    isRefreshing,
    runId: activeRunId,
    workspaceId: activeWorkspaceId,
    attempts,
    consecutiveErrors,
    lastError,
    timedOut,
    completed,
    lastLogCount,
  });

  const emitState = () => {
    callbacks.onStateChange?.(snapshot());
  };

  const clearScheduled = () => {
    if (timerHandle !== null) {
      cancelTimer(timerHandle);
      timerHandle = null;
    }
  };

  const stopInternal = (clearTarget: boolean) => {
    epoch += 1;
    clearScheduled();
    isRefreshing = false;
    inFlight = false;
    if (clearTarget) {
      activeRunId = null;
      attempts = 0;
      consecutiveErrors = 0;
      lastError = null;
      timedOut = false;
      completed = false;
      lastLogCount = 0;
      baselineSignatures = new Set();
    }
    emitState();
  };

  const scheduleNext = (expectedEpoch: number) => {
    clearScheduled();
    if (!isRefreshing || expectedEpoch !== epoch) return;
    timerHandle = scheduleTimer(() => {
      timerHandle = null;
      if (!isRefreshing || expectedEpoch !== epoch) return;
      void tick();
    }, intervalMs);
  };

  const hasReachedCompletion = (logs: AISuggestionLogRecord[]): boolean => {
    if (logs.length === 0) return false;
    if (!logs.every((log) => isTerminalAiLogStatus(log.status))) return false;
    if (baselineSignatures.size === 0) return true;
    return logs.some((log) => !baselineSignatures.has(aiLogSignature(log)));
  };

  const tick = async () => {
    if (!isRefreshing || !activeRunId || !activeWorkspaceId) return;
    if (inFlight) return;

    const reqEpoch = epoch;
    const reqRunId = activeRunId;
    const reqWorkspaceId = activeWorkspaceId;
    inFlight = true;

    try {
      const rawLogs = await callbacks.fetchAiLogs(reqRunId);
      if (reqEpoch !== epoch || reqWorkspaceId !== activeWorkspaceId || reqRunId !== activeRunId) {
        return;
      }

      const logs = rawLogs.map((item) => parseAiSuggestionLog(item));
      attempts += 1;
      consecutiveErrors = 0;
      lastError = null;
      lastLogCount = logs.length;

      callbacks.onLogs(logs, reqRunId);

      if (hasReachedCompletion(logs)) {
        isRefreshing = false;
        completed = true;
        timedOut = false;
        clearScheduled();
        emitState();
        callbacks.onComplete(logs, reqRunId);
        return;
      }

      if (attempts >= maxAttempts) {
        isRefreshing = false;
        timedOut = true;
        clearScheduled();
        const snap = snapshot();
        emitState();
        callbacks.onTimeout?.(snap);
        return;
      }

      emitState();
      scheduleNext(reqEpoch);
    } catch (err) {
      if (reqEpoch !== epoch || reqWorkspaceId !== activeWorkspaceId || reqRunId !== activeRunId) {
        return;
      }

      attempts += 1;
      consecutiveErrors += 1;
      const rawMsg = err instanceof Error ? err.message : 'Unable to refresh Stage 4 AI logs.';
      lastError = sanitizeOperationalText(rawMsg, 300) ?? 'AI log refresh failed.';

      if (consecutiveErrors >= maxErrors || attempts >= maxAttempts) {
        isRefreshing = false;
        timedOut = attempts >= maxAttempts && consecutiveErrors < maxErrors;
        clearScheduled();
      } else {
        scheduleNext(reqEpoch);
      }

      const snap = snapshot();
      emitState();
      callbacks.onError?.(lastError, snap);
    } finally {
      if (reqEpoch === epoch) {
        inFlight = false;
      }
    }
  };

  return {
    start(runId: string, workspaceId: string, baselineLogs: AISuggestionLogRecord[] = []) {
      if (!runId || !workspaceId) return;
      epoch += 1;
      clearScheduled();
      activeRunId = runId;
      activeWorkspaceId = workspaceId;
      isRefreshing = true;
      inFlight = false;
      attempts = 0;
      consecutiveErrors = 0;
      lastError = null;
      timedOut = false;
      completed = false;
      lastLogCount = baselineLogs.length;
      baselineSignatures = new Set(baselineLogs.map(aiLogSignature));
      emitState();
      scheduleNext(epoch);
    },

    async refreshNow() {
      if (!activeRunId || !activeWorkspaceId) return;
      if (!isRefreshing) {
        isRefreshing = true;
        timedOut = false;
        completed = false;
      }
      await tick();
    },

    retry() {
      if (!activeRunId || !activeWorkspaceId) return;
      epoch += 1;
      clearScheduled();
      isRefreshing = true;
      inFlight = false;
      attempts = 0;
      consecutiveErrors = 0;
      lastError = null;
      timedOut = false;
      completed = false;
      emitState();
      void tick();
    },

    stop() {
      stopInternal(true);
    },

    setWorkspace(workspaceId: string | null) {
      if (workspaceId === activeWorkspaceId) return;
      activeWorkspaceId = workspaceId;
      attempts = 0;
      consecutiveErrors = 0;
      lastError = null;
      timedOut = false;
      completed = false;
      lastLogCount = 0;
      stopInternal(true);
    },

    setActiveRun(runId: string | null) {
      if (activeRunId && runId !== activeRunId) {
        attempts = 0;
        consecutiveErrors = 0;
        lastError = null;
        timedOut = false;
        completed = false;
        lastLogCount = 0;
        stopInternal(true);
      }
    },

    getSnapshot: snapshot,
  };
}

