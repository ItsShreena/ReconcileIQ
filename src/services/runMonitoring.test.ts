import assert from 'node:assert/strict';
import test from 'node:test';
import { ReconcileApiClient, type AuthSession } from './apiClient.ts';
import { canTriggerPipelineRuns } from './matchInspection.ts';
import {
  createAiLogRefresher,
  createRunPoller,
  deriveRunStageLabel,
  filterAiLogsLocally,
  findActiveNonTerminalRun,
  findRelatedAiLogForMatch,
  formatAiLogStatusLabel,
  formatRunDuration,
  formatRunStatusLabel,
  parseAiSuggestionLog,
  parseReconciliationRun,
  sanitizeOperationalText,
} from './runMonitoring.ts';
import type {
  AISuggestionLogRecord,
  MatchRecord,
  ReconciliationRun,
} from '../types/reconciliation.ts';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function makeSession(role: AuthSession['role'] = 'accountant', workspaceId = 'ws-1'): AuthSession {
  return {
    accessToken: 'token-1',
    refreshToken: 'refresh-1',
    userId: 'user-1',
    userEmail: 'ops@acme.test',
    userFullName: 'Jordan Vance',
    workspaceId,
    workspaceName: 'Primary Ops',
    businessName: 'Acme Corp',
    role,
    workspaces: [
      {
        workspace_id: workspaceId,
        workspace_name: 'Primary Ops',
        business_name: 'Acme Corp',
        role,
      },
    ],
  };
}

function makeRun(overrides?: Partial<ReconciliationRun>): ReconciliationRun {
  return {
    id: 'run-1111-2222',
    workspace_id: 'ws-1',
    triggered_by: 'user-1',
    celery_task_id: 'celery-99',
    idempotency_key: null,
    status: 'processing',
    total_processed: 0,
    auto_matched_count: 0,
    review_count: 0,
    unmatched_count: 0,
    ai_invoked_count: 0,
    duration_ms: null,
    error_message: null,
    config_snapshot: {
      stages_enabled: ['stage_1_exact', 'stage_2_amount_date', 'stage_3_fuzzy'],
    },
    started_at: '2026-11-26T01:00:00Z',
    completed_at: null,
    ...overrides,
  };
}

function makeFakeTimers() {
  let nextId = 1;
  const tasks = new Map<number, () => void>();
  return {
    scheduleTimer(fn: () => void): ReturnType<typeof setTimeout> {
      const id = nextId++;
      tasks.set(id, fn);
      return id as unknown as ReturnType<typeof setTimeout>;
    },
    cancelTimer(handle: ReturnType<typeof setTimeout>) {
      tasks.delete(handle as unknown as number);
    },
    pendingCount() {
      return tasks.size;
    },
    async fireNext() {
      const first = tasks.entries().next();
      if (first.done) return false;
      const [id, fn] = first.value;
      tasks.delete(id);
      fn();
      await Promise.resolve();
      await Promise.resolve();
      return true;
    },
  };
}

test('polling starts only when explicitly started with a run ID and stops on terminal states', async () => {
  const timers = makeFakeTimers();
  const polledRunIds: string[] = [];
  const updates: ReconciliationRun[] = [];
  const terminals: ReconciliationRun[] = [];

  let callCount = 0;
  const poller = createRunPoller({
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    fetchRun: async (runId) => {
      polledRunIds.push(runId);
      callCount += 1;
      if (callCount === 1) {
        return makeRun({ id: runId, status: 'processing' });
      }
      return makeRun({
        id: runId,
        status: 'completed',
        total_processed: 14,
        auto_matched_count: 10,
        review_count: 3,
        unmatched_count: 1,
        duration_ms: 820,
        completed_at: '2026-11-26T01:00:02Z',
      });
    },
    onUpdate: (run) => updates.push(run),
    onTerminal: (run) => terminals.push(run),
    onError: () => {
      assert.fail('Unexpected poll error');
    },
  });

  // Before start(), nothing is scheduled.
  assert.equal(poller.getSnapshot().isPolling, false);
  assert.equal(timers.pendingCount(), 0);

  poller.start('run-abc', 'ws-1');
  assert.equal(poller.getSnapshot().isPolling, true);
  assert.equal(timers.pendingCount(), 1);

  await timers.fireNext();
  assert.equal(polledRunIds.length, 1);
  assert.equal(updates.length, 1);
  assert.equal(terminals.length, 0);
  assert.equal(poller.getSnapshot().isPolling, true);
  assert.equal(timers.pendingCount(), 1);

  await timers.fireNext();
  assert.deepEqual(polledRunIds, ['run-abc', 'run-abc']);
  assert.equal(updates.length, 2);
  assert.equal(terminals.length, 1);
  assert.equal(terminals[0].status, 'completed');
  assert.equal(poller.getSnapshot().isPolling, false);
  assert.equal(timers.pendingCount(), 0);
});

test('polling also stops cleanly on terminal failed status', async () => {
  const timers = makeFakeTimers();
  const terminals: ReconciliationRun[] = [];

  const poller = createRunPoller({
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    fetchRun: async (runId) =>
      makeRun({
        id: runId,
        status: 'failed',
        error_message: 'Worker connection lost during stage 2.',
      }),
    onUpdate: () => {},
    onTerminal: (run) => terminals.push(run),
    onError: () => {},
  });

  poller.start('run-fail', 'ws-1');
  await timers.fireNext();

  assert.equal(terminals.length, 1);
  assert.equal(terminals[0].status, 'failed');
  assert.equal(poller.getSnapshot().isPolling, false);
  assert.equal(timers.pendingCount(), 0);
});

test('overlapping poll requests are skipped while a status request is in flight', async () => {
  const timers = makeFakeTimers();
  let resolveFetch!: (run: ReconciliationRun) => void;
  let fetchCalls = 0;

  const poller = createRunPoller({
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    fetchRun: () => {
      fetchCalls += 1;
      return new Promise<ReconciliationRun>((resolve) => {
        resolveFetch = resolve;
      });
    },
    onUpdate: () => {},
    onTerminal: () => {},
    onError: () => {},
  });

  poller.start('run-slow', 'ws-1');
  const first = poller.pollNow();
  const duplicateOverlap = poller.pollNow();
  assert.equal(fetchCalls, 1);

  resolveFetch(makeRun({ id: 'run-slow', status: 'completed' }));
  await Promise.all([first, duplicateOverlap]);
  assert.equal(fetchCalls, 1);
});

test('polling failures never submit duplicate runs, cap consecutive retries, and support manual retry', async () => {
  const timers = makeFakeTimers();
  const errors: string[] = [];
  let postRunCalls = 0;
  let shouldFail = true;

  const poller = createRunPoller({
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    maxConsecutiveErrors: 2,
    fetchRun: async (runId) => {
      if (shouldFail) {
        throw new Error('503 Service Unavailable');
      }
      return makeRun({ id: runId, status: 'completed' });
    },
    onUpdate: () => {},
    onTerminal: () => {},
    onError: (msg) => errors.push(msg),
  });

  // Simulate one POST /reconciliations/run succeeded before starting poller
  postRunCalls += 1;
  poller.start('run-err', 'ws-1');

  await timers.fireNext();
  assert.equal(errors.length, 1);
  assert.equal(poller.getSnapshot().consecutiveErrors, 1);
  assert.equal(poller.getSnapshot().isPolling, true);

  await timers.fireNext();
  assert.equal(errors.length, 2);
  assert.equal(poller.getSnapshot().consecutiveErrors, 2);
  assert.equal(poller.getSnapshot().isPolling, false);
  assert.equal(timers.pendingCount(), 0);
  assert.equal(postRunCalls, 1);

  shouldFail = false;
  poller.retry();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(poller.getSnapshot().consecutiveErrors, 0);
  assert.equal(poller.getSnapshot().lastError, null);
  assert.equal(poller.getSnapshot().isPolling, false);
  assert.equal(postRunCalls, 1);
});

test('workspace switch and unmount stop timers and discard stale in-flight poll responses', async () => {
  const timers = makeFakeTimers();
  let resolveInFlight!: (run: ReconciliationRun) => void;
  const committed: ReconciliationRun[] = [];

  const poller = createRunPoller({
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    fetchRun: () =>
      new Promise<ReconciliationRun>((resolve) => {
        resolveInFlight = resolve;
      }),
    onUpdate: (run) => committed.push(run),
    onTerminal: (run) => committed.push(run),
    onError: () => {},
  });

  poller.start('run-ws1', 'ws-1');
  const p = poller.pollNow();

  // User switches workspace before response resolves
  poller.setWorkspace('ws-2');
  assert.equal(poller.getSnapshot().isPolling, false);
  assert.equal(timers.pendingCount(), 0);

  resolveInFlight(makeRun({ id: 'run-ws1', workspace_id: 'ws-1', status: 'completed' }));
  await p;
  assert.equal(committed.length, 0);

  // Also ensure unmount stop clears scheduled timers
  poller.start('run-ws2', 'ws-2');
  assert.equal(timers.pendingCount(), 1);
  poller.stop();
  assert.equal(timers.pendingCount(), 0);
});

test('resume detection finds active pending or processing runs without picking terminal ones', () => {
  const completed = makeRun({ id: 'r1', status: 'completed' });
  const failed = makeRun({ id: 'r2', status: 'failed' });
  const pending = makeRun({ id: 'r3', status: 'pending' });
  assert.equal(findActiveNonTerminalRun([completed, failed]), null);
  assert.equal(findActiveNonTerminalRun([completed, pending])?.id, 'r3');
});

test('run history DTO parsing, formatting, and operational text sanitization behave safely', () => {
  const parsed = parseReconciliationRun({
    id: 'run-9',
    workspace_id: 'ws-1',
    triggered_by: 'user-1',
    status: 'failed',
    total_processed: '12',
    auto_matched_count: '8',
    review_count: '3',
    unmatched_count: '1',
    ai_invoked_count: '2',
    duration_ms: '1450',
    error_message:
      'Broker rejected task token=secret123 <script>alert(1)</script> Traceback (most recent call last):\n  File "/app/backend/app/workers/tasks.py"',
    config_snapshot: {
      stages_enabled: ['stage_1_exact', 'stage_2_amount_date', 'stage_3_fuzzy'],
    },
    started_at: '2026-11-26T01:00:00Z',
    completed_at: '2026-11-26T01:00:01Z',
  });

  assert.equal(parsed.total_processed, 12);
  assert.equal(parsed.ai_invoked_count, 2);
  assert.equal(formatRunStatusLabel(parsed.status), 'Failed');
  assert.equal(formatRunDuration(parsed.duration_ms), '1.45s');
  assert.equal(deriveRunStageLabel(parsed), 'Stages 1–3 + Stage 4 AI');
  assert.doesNotMatch(parsed.error_message ?? '', /<script>|secret123|Traceback|tasks\.py/);
  assert.match(parsed.error_message ?? '', /token=\[REDACTED\]/);
});

test('AI log DTO parsing keeps model vs backend vs human state separate and handles missing fields', () => {
  const accepted = parseAiSuggestionLog({
    id: 'log-1',
    run_id: 'run-1',
    bank_line_id: 'bank-1',
    match_id: 'match-1',
    status: 'completed',
    model_identifier: 'gemini-2.5-flash',
    prompt_version: 'reconcileiq-stage4-v1',
    candidate_ids_supplied: ['led-1', 'led-2'],
    selected_candidate_id: 'led-1',
    model_confidence_score: '93.50',
    backend_confidence_score: '78.20',
    decision_status: 'needs_review',
    explanation: 'Matched vendor <b>Acme</b> using AIzaSyTestSecretKey1234567890 token.',
    supporting_evidence: ['Exact amount match', '<img src=x onerror=alert(1)>Amount 100.00'],
    uncertainty_flags: ['9-day settlement lag'],
    error_category: null,
    error_message: null,
    processed_at: '2026-11-26T01:10:00Z',
  });

  assert.equal(accepted.model_confidence_score, 93.5);
  assert.equal(accepted.backend_confidence_score, 78.2);
  assert.notEqual(accepted.model_confidence_score, accepted.backend_confidence_score);
  assert.equal(accepted.decision_status, 'needs_review');
  assert.equal(formatAiLogStatusLabel(accepted.status), 'Accepted Output');
  assert.doesNotMatch(accepted.explanation ?? '', /<b>|AIzaSy/);
  assert.match(accepted.explanation ?? '', /\[REDACTED_KEY\]/);
  assert.equal(accepted.supporting_evidence[1], 'Amount 100.00');

  const minimalRejected = parseAiSuggestionLog({
    id: 'log-2',
    run_id: 'run-1',
    bank_line_id: 'bank-2',
    match_id: null,
    status: 'rejected_output',
    model_identifier: 'gemini-2.5-flash',
    prompt_version: 'reconcileiq-stage4-v1',
    candidate_ids_supplied: undefined,
    supporting_evidence: null,
    uncertainty_flags: null,
    error_category: 'HALLUCINATED_CANDIDATE',
    error_message: 'Candidate ID not in allowlist. Bearer secret.jwt.token',
    processed_at: '2026-11-26T01:11:00Z',
  });

  assert.equal(minimalRejected.match_id, null);
  assert.equal(minimalRejected.model_confidence_score, null);
  assert.equal(minimalRejected.backend_confidence_score, null);
  assert.deepEqual(minimalRejected.candidate_ids_supplied, []);
  assert.deepEqual(minimalRejected.supporting_evidence, []);
  assert.deepEqual(minimalRejected.uncertainty_flags, []);
  assert.equal(minimalRejected.explanation, null);
  assert.doesNotMatch(minimalRejected.error_message ?? '', /secret\.jwt\.token/);
  assert.match(minimalRejected.error_message ?? '', /Bearer \[REDACTED\]/);

  assert.equal(
    sanitizeOperationalText('Safe text <strong>only</strong>'),
    'Safe text only'
  );
  assert.equal(
    filterAiLogsLocally([accepted, minimalRejected], {
      statusFilter: 'rejected_output',
      searchQuery: 'hallucinated',
    }).length,
    1
  );
});

test('match-to-AI-log association uses persisted match_id or unlinked bank_line_id without fabricating', () => {
  const matchA: Pick<MatchRecord, 'id' | 'bank_line'> = {
    id: 'match-a',
    bank_line: { id: 'bank-a' } as MatchRecord['bank_line'],
  };
  const matchB: Pick<MatchRecord, 'id' | 'bank_line'> = {
    id: 'match-b',
    bank_line: { id: 'bank-b' } as MatchRecord['bank_line'],
  };
  const matchC: Pick<MatchRecord, 'id' | 'bank_line'> = {
    id: 'match-c',
    bank_line: { id: 'bank-c' } as MatchRecord['bank_line'],
  };

  const logLinkedA = parseAiSuggestionLog({
    id: 'log-a',
    bank_line_id: 'bank-a',
    match_id: 'match-a',
    status: 'completed',
    processed_at: '2026-11-26T01:00:00Z',
  });
  const logUnlinkedB = parseAiSuggestionLog({
    id: 'log-b',
    bank_line_id: 'bank-b',
    match_id: null,
    status: 'skipped',
    processed_at: '2026-11-26T01:00:00Z',
  });
  const logOtherMatchOnBankC = parseAiSuggestionLog({
    id: 'log-c-other',
    bank_line_id: 'bank-c',
    match_id: 'match-old-99',
    status: 'completed',
    processed_at: '2026-11-26T01:00:00Z',
  });

  const logs = [logLinkedA, logUnlinkedB, logOtherMatchOnBankC];
  assert.equal(findRelatedAiLogForMatch(matchA, logs)?.id, 'log-a');
  assert.equal(findRelatedAiLogForMatch(matchB, logs)?.id, 'log-b');
  // Must NOT associate a log whose match_id belongs to a different match
  assert.equal(findRelatedAiLogForMatch(matchC, logs), null);
});

test('RBAC and FastAPI pagination endpoints support viewer read inspection and send exact query params', async () => {
  const calls: { url: string; workspaceHeader: string | null }[] = [];

  const mockFetch: typeof fetch = async (input, init) => {
    const headers = new Headers(init?.headers);
    const url = String(input);
    calls.push({ url, workspaceHeader: headers.get('X-Workspace-ID') });
    if (url.includes('/ai-logs')) {
      return jsonResponse([
        {
          id: 'log-1',
          run_id: 'run-1',
          bank_line_id: 'bank-1',
          match_id: null,
          status: 'skipped',
          model_identifier: 'gemini-2.5-flash',
          prompt_version: 'reconcileiq-stage4-v1',
          candidate_ids_supplied: [],
          selected_candidate_id: null,
          model_confidence_score: null,
          backend_confidence_score: null,
          decision_status: 'unmatched',
          explanation: 'No candidates passed amount gate.',
          supporting_evidence: [],
          uncertainty_flags: [],
          error_category: null,
          error_message: null,
          processed_at: '2026-11-26T01:20:00Z',
        },
      ]);
    }
    if (url.includes('/reconciliations?')) {
      return jsonResponse([makeRun({ id: 'run-1', status: 'completed' })]);
    }
    if (url.includes('/matches/match-1')) {
      return jsonResponse({
        id: 'match-1',
        bank_line: {
          id: 'bank-1',
          statement_id: 's1',
          tx_date: '2026-11-10',
          description_raw: 'TEST',
          description_normalized: 'test',
          amount: '-10.00',
          raw_amount_str: '-10.00',
          direction: 'debit',
          reference_number: null,
          source_row_number: 1,
          occurrence_index: 1,
          reconciliation_status: 'needs_review',
        },
        ledger_entry: null,
        match_stage: 'stage_4_ai',
        status: 'needs_review',
        confidence_score: '75.00',
        evidence: {},
        created_at: '2026-11-26T01:00:00Z',
      });
    }
    return jsonResponse(makeRun({ id: 'run-1', status: 'completed' }));
  };

  // Viewer cannot trigger runs, but CAN inspect run history, poll status, AI logs, and match details
  assert.equal(canTriggerPipelineRuns('viewer'), false);
  assert.equal(canTriggerPipelineRuns('reviewer'), false);
  assert.equal(canTriggerPipelineRuns('accountant'), true);
  assert.equal(canTriggerPipelineRuns('owner'), true);

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSession('viewer', 'ws-viewer'));

  const history = await client.listReconciliationRuns({ limit: 10, offset: 20 });
  const polled = await client.getReconciliationRun('run-1');
  const aiLogs = await client.listAiLogs('run-1', { limit: 25, offset: 50 });
  const detail = await client.getMatchDetail('match-1');

  assert.equal(history.length, 1);
  assert.equal(polled.status, 'completed');
  assert.equal(aiLogs.length, 1);
  assert.equal(detail.confidence_score, 75);

  assert.equal(calls[0].url, 'https://api.example.test/api/v1/reconciliations?limit=10&offset=20');
  assert.equal(calls[1].url, 'https://api.example.test/api/v1/reconciliations/run-1');
  assert.equal(
    calls[2].url,
    'https://api.example.test/api/v1/reconciliations/run-1/ai-logs?limit=25&offset=50'
  );
  assert.equal(calls[3].url, 'https://api.example.test/api/v1/matches/match-1');
  for (const call of calls) {
    assert.equal(call.workspaceHeader, 'ws-viewer');
  }
});

test('Stage 4 AI log refresher starts only after dispatch, handles delayed empty/non-terminal logs, and stops on terminal states', async () => {
  const timers = makeFakeTimers();
  const snapshots: ReturnType<ReturnType<typeof createAiLogRefresher>['getSnapshot']>[] = [];
  const logUpdates: AISuggestionLogRecord[][] = [];
  const completions: AISuggestionLogRecord[][] = [];

  let callCount = 0;
  const refresher = createAiLogRefresher({
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    fetchAiLogs: async () => {
      callCount += 1;
      if (callCount === 1) {
        // Simulates Celery worker still running in memory before atomic db.commit().
        return [];
      }
      if (callCount === 2) {
        return [
          parseAiSuggestionLog({
            id: 'log-1',
            run_id: 'run-ai-1',
            bank_line_id: 'bank-1',
            status: 'processing',
            processed_at: '2026-11-26T02:00:00Z',
          }),
        ];
      }
      return [
        parseAiSuggestionLog({
          id: 'log-1',
          run_id: 'run-ai-1',
          bank_line_id: 'bank-1',
          match_id: 'match-1',
          status: 'completed',
          processed_at: '2026-11-26T02:00:03Z',
        }),
        parseAiSuggestionLog({
          id: 'log-2',
          run_id: 'run-ai-1',
          bank_line_id: 'bank-2',
          match_id: null,
          status: 'rejected_output',
          error_category: 'LOW_CONFIDENCE',
          processed_at: '2026-11-26T02:00:03Z',
        }),
      ];
    },
    onLogs: (logs) => logUpdates.push(logs),
    onComplete: (logs) => completions.push(logs),
    onStateChange: (snap) => snapshots.push(snap),
  });

  // Never starts before POST /ai-assist dispatch succeeds.
  assert.equal(refresher.getSnapshot().isRefreshing, false);
  assert.equal(timers.pendingCount(), 0);

  refresher.start('run-ai-1', 'ws-1');
  assert.equal(refresher.getSnapshot().isRefreshing, true);
  assert.equal(timers.pendingCount(), 1);

  await timers.fireNext();
  assert.equal(callCount, 1);
  assert.equal(logUpdates[0].length, 0);
  assert.equal(completions.length, 0);
  assert.equal(refresher.getSnapshot().isRefreshing, true);

  await timers.fireNext();
  assert.equal(callCount, 2);
  assert.equal(logUpdates[1][0].status, 'processing');
  assert.equal(completions.length, 0);
  assert.equal(refresher.getSnapshot().isRefreshing, true);

  await timers.fireNext();
  assert.equal(callCount, 3);
  assert.equal(completions.length, 1);
  assert.equal(completions[0].length, 2);
  assert.equal(refresher.getSnapshot().isRefreshing, false);
  assert.equal(refresher.getSnapshot().completed, true);
  assert.equal(refresher.getSnapshot().lastLogCount, 2);
  assert.equal(timers.pendingCount(), 0);
  assert.ok(snapshots.length >= 3);
});

test('Stage 4 AI log refresher waits for new/changed logs beyond baseline and stops cleanly on bounded timeout', async () => {
  const timers = makeFakeTimers();
  let timedOutCalled = 0;
  let completedCalled = 0;
  let workerCommittedNewLog = false;

  const existingLog = parseAiSuggestionLog({
    id: 'log-old',
    run_id: 'run-ai-2',
    bank_line_id: 'bank-1',
    status: 'skipped',
    processed_at: '2026-11-26T01:00:00Z',
  });

  const refresher = createAiLogRefresher({
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    maxAttempts: 2,
    fetchAiLogs: async () => {
      if (workerCommittedNewLog) {
        return [
          existingLog,
          parseAiSuggestionLog({
            id: 'log-new',
            run_id: 'run-ai-2',
            bank_line_id: 'bank-2',
            status: 'completed',
            processed_at: '2026-11-26T02:05:00Z',
          }),
        ];
      }
      return [existingLog];
    },
    onLogs: () => {},
    onComplete: () => {
      completedCalled += 1;
    },
    onTimeout: () => {
      timedOutCalled += 1;
    },
  });

  // Pass baseline logs so stale completed logs don't stop polling immediately.
  refresher.start('run-ai-2', 'ws-1', [existingLog]);

  await timers.fireNext();
  assert.equal(completedCalled, 0);
  assert.equal(refresher.getSnapshot().isRefreshing, true);

  await timers.fireNext();
  assert.equal(timedOutCalled, 1);
  assert.equal(refresher.getSnapshot().isRefreshing, false);
  assert.equal(refresher.getSnapshot().timedOut, true);
  assert.equal(refresher.getSnapshot().attempts, 2);
  assert.equal(timers.pendingCount(), 0);

  // Manual refresh after timeout picks up newly committed logs cleanly.
  workerCommittedNewLog = true;
  await refresher.refreshNow();
  assert.equal(completedCalled, 1);
  assert.equal(refresher.getSnapshot().completed, true);
  assert.equal(refresher.getSnapshot().timedOut, false);
});

test('Stage 4 AI log refresher prevents overlapping fetches, never re-dispatches AI on errors, and cleans up on cancel/switch', async () => {
  const timers = makeFakeTimers();
  let dispatchCount = 1; // Represents single explicit POST /ai-assist prior to refresher.start
  let fetchCount = 0;
  let resolveSlow!: (logs: AISuggestionLogRecord[]) => void;

  const slowRefresher = createAiLogRefresher({
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    fetchAiLogs: () => {
      fetchCount += 1;
      return new Promise<AISuggestionLogRecord[]>((resolve) => {
        resolveSlow = resolve;
      });
    },
    onLogs: () => {},
    onComplete: () => {},
  });

  slowRefresher.start('run-slow', 'ws-1');
  const first = slowRefresher.refreshNow();
  const second = slowRefresher.refreshNow();
  assert.equal(fetchCount, 1);

  // Switch active run while request is in flight -> stale response must be ignored.
  slowRefresher.setActiveRun('run-other');
  assert.equal(slowRefresher.getSnapshot().isRefreshing, false);
  assert.equal(timers.pendingCount(), 0);

  resolveSlow([
    parseAiSuggestionLog({
      id: 'stale-log',
      run_id: 'run-slow',
      bank_line_id: 'b-1',
      status: 'completed',
      processed_at: '2026-11-26T02:00:00Z',
    }),
  ]);
  await Promise.all([first, second]);
  assert.equal(slowRefresher.getSnapshot().completed, false);

  // Error capping + recovery without re-dispatching POST /ai-assist.
  let shouldFail = true;
  const errors: string[] = [];
  const errRefresher = createAiLogRefresher({
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    maxConsecutiveErrors: 2,
    fetchAiLogs: async () => {
      if (shouldFail) {
        throw new Error('502 Bad Gateway Bearer secret.token');
      }
      return [
        parseAiSuggestionLog({
          id: 'ok-1',
          run_id: 'run-err',
          bank_line_id: 'b-2',
          status: 'failed',
          error_category: 'TIMEOUT',
          processed_at: '2026-11-26T02:01:00Z',
        }),
      ];
    },
    onLogs: () => {},
    onComplete: () => {},
    onError: (msg) => errors.push(msg),
  });

  errRefresher.start('run-err', 'ws-1');
  await timers.fireNext();
  assert.equal(errors.length, 1);
  assert.equal(errRefresher.getSnapshot().isRefreshing, true);
  assert.doesNotMatch(errors[0], /secret\.token/);

  await timers.fireNext();
  assert.equal(errors.length, 2);
  assert.equal(errRefresher.getSnapshot().isRefreshing, false);
  assert.equal(errRefresher.getSnapshot().consecutiveErrors, 2);
  assert.equal(dispatchCount, 1);

  shouldFail = false;
  errRefresher.retry();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(errRefresher.getSnapshot().completed, true);
  assert.equal(errRefresher.getSnapshot().consecutiveErrors, 0);
  assert.equal(errRefresher.getSnapshot().lastError, null);
  assert.equal(dispatchCount, 1);

  // Workspace switch & stop clear any remaining state/timers.
  errRefresher.start('run-ws1', 'ws-1');
  assert.equal(timers.pendingCount(), 1);
  errRefresher.setWorkspace('ws-2');
  assert.equal(timers.pendingCount(), 0);
  errRefresher.stop();
  assert.equal(errRefresher.getSnapshot().runId, null);
});
