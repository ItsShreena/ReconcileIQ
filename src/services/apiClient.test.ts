import assert from 'node:assert/strict';
import test from 'node:test';
import {
  ApiError,
  buildQueryString,
  getBuildMetadata,
  ReconcileApiClient,
  type AuthSession,
} from './apiClient.ts';
import type { WorkspaceSettings } from '../types/reconciliation.ts';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function makeSeedSession(overrides?: Partial<AuthSession>): AuthSession {
  return {
    accessToken: 'access-1',
    refreshToken: 'refresh-1',
    userId: 'user-1',
    userEmail: 'owner@acme.test',
    userFullName: 'Jordan Vance',
    workspaceId: 'ws-1',
    workspaceName: 'Primary Ops',
    businessName: 'Acme Corp',
    role: 'owner',
    workspaces: [
      {
        workspace_id: 'ws-1',
        workspace_name: 'Primary Ops',
        business_name: 'Acme Corp',
        role: 'owner',
      },
      {
        workspace_id: 'ws-2',
        workspace_name: 'EU Subsidiary',
        business_name: 'Acme EU GmbH',
        role: 'viewer',
      },
    ],
    ...overrides,
  };
}

function makeTokenPayload(accessToken: string, refreshToken: string) {
  return {
    access_token: accessToken,
    refresh_token: refreshToken,
    token_type: 'bearer',
    user: {
      id: 'user-1',
      email: 'owner@acme.test',
      full_name: 'Jordan Vance',
    },
    workspaces: makeSeedSession().workspaces,
  };
}

test('successful token refresh on 401 retries original request once with new Bearer token and preserves X-Workspace-ID', async () => {
  const calls: Array<{ url: string; auth: string | null; workspace: string | null; method: string }> = [];

  const mockFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    const headers = new Headers(init?.headers);
    calls.push({
      url,
      auth: headers.get('Authorization'),
      workspace: headers.get('X-Workspace-ID'),
      method: init?.method ?? 'GET',
    });

    if (url.endsWith('/settings') && headers.get('Authorization') === 'Bearer access-1') {
      return jsonResponse({ detail: 'Token expired' }, 401);
    }
    if (url.endsWith('/auth/refresh')) {
      return jsonResponse(makeTokenPayload('access-2', 'refresh-2'));
    }
    if (url.endsWith('/settings') && headers.get('Authorization') === 'Bearer access-2') {
      return jsonResponse({
        workspace_id: 'ws-1',
        name: 'Primary Ops',
        business_name: 'Acme Corp',
        base_currency: 'USD',
        date_format: 'YYYY-MM-DD',
        date_window_days: 5,
        fuzzy_threshold: '82.00',
        auto_match_threshold: '92.00',
        ambiguity_gap_threshold: '10.00',
        ai_suggested_threshold: '85.00',
        ai_review_threshold: '60.00',
        require_2fa_for_confirm: true,
      });
    }
    return jsonResponse({ detail: 'Unexpected call' }, 500);
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSeedSession());

  const sessionEvents: Array<{ hasSession: boolean; notice?: string }> = [];
  client.setOnSessionChange((session, notice) => {
    sessionEvents.push({ hasSession: Boolean(session), notice });
  });

  const settings = await client.getSettings();
  assert.equal(settings.workspace_id, 'ws-1');
  assert.equal(settings.fuzzy_threshold, 82);
  assert.equal(client.activeSession?.accessToken, 'access-2');
  assert.equal(client.activeSession?.refreshToken, 'refresh-2');

  assert.equal(calls.length, 3);
  assert.deepEqual(
    calls.map((c) => `${c.method} ${c.url.replace('https://api.example.test/api/v1', '')}`),
    ['GET /settings', 'POST /auth/refresh', 'GET /settings']
  );
  assert.equal(calls[0].workspace, 'ws-1');
  assert.equal(calls[1].workspace, null);
  assert.equal(calls[2].workspace, 'ws-1');
  assert.equal(sessionEvents.length, 1);
  assert.equal(sessionEvents[0].hasSession, true);
});

test('concurrent 401 requests share a single POST /auth/refresh call', async () => {
  let refreshCount = 0;
  let releaseRefresh!: () => void;
  const refreshGate = new Promise<void>((resolve) => {
    releaseRefresh = resolve;
  });

  const mockFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    const headers = new Headers(init?.headers);
    const auth = headers.get('Authorization');

    if (url.endsWith('/auth/refresh')) {
      refreshCount += 1;
      await refreshGate;
      return jsonResponse(makeTokenPayload('access-2', 'refresh-2'));
    }

    if (auth === 'Bearer access-1') {
      return jsonResponse({ detail: 'Expired token' }, 401);
    }

    if (auth === 'Bearer access-2') {
      if (url.includes('/transactions')) return jsonResponse([]);
      if (url.includes('/ledger')) return jsonResponse([]);
      if (url.includes('/imports')) return jsonResponse([]);
    }

    return jsonResponse({ detail: 'Unexpected call' }, 500);
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSeedSession());

  const pending = Promise.all([
    client.listTransactions(),
    client.listLedgerEntries(),
    client.listImports(),
  ]);

  // Allow all three initial 401 responses to settle into single-flight refresh.
  await new Promise((r) => setTimeout(r, 15));
  releaseRefresh();

  const [txs, ledger, imports] = await pending;
  assert.deepEqual(txs, []);
  assert.deepEqual(ledger, []);
  assert.deepEqual(imports, []);
  assert.equal(refreshCount, 1);
  assert.equal(client.activeSession?.accessToken, 'access-2');
});

test('refresh failure clears in-memory session and notifies expiry listener', async () => {
  const mockFetch: typeof fetch = async (input) => {
    const url = String(input);
    if (url.endsWith('/auth/refresh')) {
      return jsonResponse({ detail: 'Refresh token revoked' }, 401);
    }
    return jsonResponse({ detail: 'Access token expired' }, 401);
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSeedSession());

  const expiredNotifications: Array<string | undefined> = [];
  client.setOnSessionChange((session, notice) => {
    assert.equal(session, null);
    expiredNotifications.push(notice);
  });

  await assert.rejects(
    () => client.getSettings(),
    (err: unknown) =>
      err instanceof ApiError && err.kind === 'unauthorized' && err.status === 401
  );

  assert.equal(client.activeSession, null);
  assert.equal(expiredNotifications.length, 1);
  assert.match(expiredNotifications[0] ?? '', /expired/i);
});

test('retried request returning 401 only retries once and never enters an infinite refresh loop', async () => {
  let settingsCalls = 0;
  let refreshCalls = 0;

  const mockFetch: typeof fetch = async (input) => {
    const url = String(input);
    if (url.endsWith('/auth/refresh')) {
      refreshCalls += 1;
      return jsonResponse(makeTokenPayload('access-2', 'refresh-2'));
    }
    if (url.endsWith('/settings')) {
      settingsCalls += 1;
      return jsonResponse({ detail: 'Still unauthorized' }, 401);
    }
    return jsonResponse({}, 500);
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSeedSession());

  let clearedCount = 0;
  client.setOnSessionChange((session) => {
    if (session === null) clearedCount += 1;
  });

  await assert.rejects(
    () => client.getSettings(),
    (err: unknown) => err instanceof ApiError && err.kind === 'unauthorized'
  );

  assert.equal(refreshCalls, 1);
  assert.equal(settingsCalls, 2);
  assert.equal(clearedCount, 1);
  assert.equal(client.activeSession, null);
});

test('switchWorkspace updates active workspace membership, X-Workspace-ID header, and blocks non-member workspaces', async () => {
  const seenWorkspaces: Array<string | null> = [];
  const mockFetch: typeof fetch = async (_input, init) => {
    const headers = new Headers(init?.headers);
    seenWorkspaces.push(headers.get('X-Workspace-ID'));
    return jsonResponse([]);
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSeedSession());

  const switched = client.switchWorkspace('ws-2');
  assert.equal(switched.workspaceId, 'ws-2');
  assert.equal(switched.workspaceName, 'EU Subsidiary');
  assert.equal(switched.role, 'viewer');

  await client.listTransactions();
  assert.deepEqual(seenWorkspaces, ['ws-2']);

  assert.throws(
    () => client.switchWorkspace('ws-nonexistent'),
    (err: unknown) => err instanceof ApiError && err.kind === 'forbidden' && err.status === 403
  );
  // Active workspace remains unchanged after rejected switch
  assert.equal(client.activeSession?.workspaceId, 'ws-2');
});

test('settings hydration normalizes FastAPI Decimal strings and updateSettings persists all tolerances and updates session workspace labels', async () => {
  let putBody: Record<string, unknown> | null = null;

  const mockFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    if (url.endsWith('/settings') && (!init?.method || init.method === 'GET')) {
      return jsonResponse({
        workspace_id: 'ws-1',
        name: 'Primary Ops',
        business_name: 'Acme Corp',
        base_currency: 'EUR',
        date_format: 'DD/MM/YYYY',
        date_window_days: 7,
        fuzzy_threshold: '84.50',
        auto_match_threshold: '93.25',
        ambiguity_gap_threshold: '12.00',
        ai_suggested_threshold: '88.00',
        ai_review_threshold: '64.00',
        require_2fa_for_confirm: false,
      });
    }
    if (url.endsWith('/settings') && init?.method === 'PUT') {
      putBody = JSON.parse(String(init.body)) as Record<string, unknown>;
      return jsonResponse({
        workspace_id: 'ws-1',
        ...putBody,
      });
    }
    return jsonResponse({}, 404);
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSeedSession());

  const hydrated = await client.getSettings();
  assert.equal(hydrated.base_currency, 'EUR');
  assert.equal(hydrated.fuzzy_threshold, 84.5);
  assert.equal(hydrated.auto_match_threshold, 93.25);
  assert.equal(hydrated.ambiguity_gap_threshold, 12);
  assert.equal(hydrated.ai_suggested_threshold, 88);
  assert.equal(hydrated.ai_review_threshold, 64);
  assert.equal(hydrated.require_2fa_for_confirm, false);
  assert.equal(hydrated.user_email, 'owner@acme.test');

  const updatedInput: WorkspaceSettings = {
    ...hydrated,
    name: 'Global Treasury',
    business_name: 'Acme Global Holdings',
    require_2fa_for_confirm: true,
    ai_review_threshold: 65,
  };
  const saved = await client.updateSettings(updatedInput);
  assert.equal(saved.name, 'Global Treasury');
  assert.equal(saved.require_2fa_for_confirm, true);
  assert.equal(putBody?.['ambiguity_gap_threshold'], 12);
  assert.equal(putBody?.['ai_suggested_threshold'], 88);
  assert.equal(putBody?.['ai_review_threshold'], 65);
  assert.equal(putBody?.['require_2fa_for_confirm'], true);
  assert.equal(client.activeSession?.workspaceName, 'Global Treasury');
  assert.equal(client.activeSession?.businessName, 'Acme Global Holdings');
});

test('pagination, filter parameters, and run path endpoints match FastAPI query contracts without unsupported params', async () => {
  const requestedUrls: string[] = [];

  const mockFetch: typeof fetch = async (input) => {
    requestedUrls.push(String(input));
    if (String(input).includes('/reconciliations/run-99/ai-logs')) {
      return jsonResponse([
        {
          id: 'log-1',
          reconciliation_run_id: 'run-99',
          bank_line_id: 'bl-1',
          model_name: 'gemini-2.5-flash',
          model_confidence_score: '87.50',
          backend_confidence_score: '86.00',
          outcome: 'ai_suggested',
          reasoning: 'Matched reference',
          created_at: '2026-11-26T00:00:00Z',
        },
      ]);
    }
    if (String(input).includes('/reconciliations/run-99')) {
      return jsonResponse({
        id: 'run-99',
        workspace_id: 'ws-1',
        status: 'completed',
        ai_status: 'not_started',
        total_bank_lines: 10,
        matched_count: 8,
        needs_review_count: 1,
        unmatched_count: 1,
        created_at: '2026-11-26T00:00:00Z',
      });
    }
    return jsonResponse([]);
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSeedSession());

  await client.listTransactions({
    status: 'needs_review',
    q: 'stripe',
    limit: 50,
    offset: 100,
  });
  await client.listLedgerEntries({
    is_reconciled: false,
    q: 'INV-401',
    limit: 25,
    offset: 50,
  });
  await client.listMatches({
    status: 'all',
    stage: 'stage_3_fuzzy',
    q: 'acme',
    limit: 20,
    offset: 40,
  });
  await client.listImports({ limit: 10, offset: 20 });
  await client.listReconciliationRuns({ limit: 5, offset: 10 });
  const run = await client.getReconciliationRun('run-99');
  const logs = await client.listAiLogs('run-99', { limit: 15, offset: 30 });

  assert.equal(run.id, 'run-99');
  assert.equal(logs[0].model_confidence_score, 87.5);
  assert.equal(logs[0].backend_confidence_score, 86);

  assert.equal(
    requestedUrls[0],
    'https://api.example.test/api/v1/transactions?status=needs_review&q=stripe&limit=50&offset=100'
  );
  assert.equal(
    requestedUrls[1],
    'https://api.example.test/api/v1/ledger?is_reconciled=false&q=INV-401&limit=25&offset=50'
  );
  assert.equal(
    requestedUrls[2],
    'https://api.example.test/api/v1/matches?stage=stage_3_fuzzy&q=acme&limit=20&offset=40'
  );
  assert.equal(requestedUrls[2].includes('run_id'), false);
  assert.equal(
    requestedUrls[3],
    'https://api.example.test/api/v1/imports?limit=10&offset=20'
  );
  assert.equal(
    requestedUrls[4],
    'https://api.example.test/api/v1/reconciliations?limit=5&offset=10'
  );
  assert.equal(
    requestedUrls[5],
    'https://api.example.test/api/v1/reconciliations/run-99'
  );
  assert.equal(
    requestedUrls[6],
    'https://api.example.test/api/v1/reconciliations/run-99/ai-logs?limit=15&offset=30'
  );

  assert.equal(buildQueryString({ empty: '   ', ignored: undefined, ok: 0 }), '?ok=0');
});

test('typed ApiError classification handles 403, 409, Pydantic 422 arrays, and network failures', async () => {
  const client403 = new ReconcileApiClient('https://api.example.test/api/v1', async () =>
    jsonResponse({ detail: 'Insufficient workspace permissions' }, 403)
  );
  client403.setSession(makeSeedSession());

  await assert.rejects(
    () => client403.updateSettings({
      workspace_id: 'ws-1',
      name: 'X',
      business_name: 'Y',
      base_currency: 'USD',
      date_format: 'YYYY-MM-DD',
      date_window_days: 5,
      fuzzy_threshold: 82,
      auto_match_threshold: 92,
      user_full_name: 'A',
      user_email: 'a@b.test',
      require_2fa_for_confirm: true,
    }),
    (err: unknown) =>
      err instanceof ApiError &&
      err.kind === 'forbidden' &&
      err.status === 403 &&
      err.message === 'Insufficient workspace permissions'
  );

  const client409 = new ReconcileApiClient('https://api.example.test/api/v1', async () =>
    jsonResponse({ detail: 'Duplicate CSV file hash in workspace' }, 409)
  );
  client409.setSession(makeSeedSession());
  await assert.rejects(
    () => client409.runReconciliation('idem-1'),
    (err: unknown) => err instanceof ApiError && err.kind === 'conflict' && err.status === 409
  );

  const client422 = new ReconcileApiClient('https://api.example.test/api/v1', async () =>
    jsonResponse(
      {
        detail: [
          {
            loc: ['body', 'reason'],
            msg: 'String should have at least 3 characters',
          },
        ],
      },
      422
    )
  );
  client422.setSession(makeSeedSession());
  await assert.rejects(
    () => client422.confirmMatch('match-1', 'ok'),
    (err: unknown) =>
      err instanceof ApiError &&
      err.kind === 'validation' &&
      err.status === 422 &&
      err.message.includes('reason: String should have at least 3 characters')
  );

  const clientNet = new ReconcileApiClient('https://api.example.test/api/v1', async () => {
    throw new Error('ECONNREFUSED');
  });
  await assert.rejects(
    () => clientNet.getHealth(),
    (err: unknown) =>
      err instanceof ApiError &&
      err.kind === 'network' &&
      err.status === null &&
      err.message.includes('ECONNREFUSED')
  );
});

test('typed ApiError classifies 429 rate limiting with Retry-After and logout revokes active tokens', async () => {
  const client429 = new ReconcileApiClient('https://api.example.test/api/v1', async () =>
    new Response(JSON.stringify({ detail: 'Too many requests' }), {
      status: 429,
      headers: {
        'Content-Type': 'application/json',
        'Retry-After': '45',
      },
    })
  );
  client429.setSession(makeSeedSession());

  await assert.rejects(
    () => client429.login('owner@acme.test', 'secret'),
    (err: unknown) =>
      err instanceof ApiError &&
      err.kind === 'rate_limited' &&
      err.status === 429 &&
      err.message.includes('Retry after 45s')
  );

  const logoutCalls: Array<{ url: string; auth: string | null; body: string | null }> = [];
  const clientLogout = new ReconcileApiClient('https://api.example.test/api/v1', async (input, init) => {
    const headers = new Headers(init?.headers);
    logoutCalls.push({
      url: String(input),
      auth: headers.get('Authorization'),
      body: init?.body ? String(init.body) : null,
    });
    return jsonResponse({ revoked: true, detail: 'Signed out' });
  });
  clientLogout.setSession(makeSeedSession());

  await clientLogout.logout();
  assert.equal(clientLogout.activeSession, null);
  assert.equal(logoutCalls.length, 1);
  assert.equal(logoutCalls[0].url, 'https://api.example.test/api/v1/auth/logout');
  assert.equal(logoutCalls[0].auth, 'Bearer access-1');
  assert.equal(logoutCalls[0].body, JSON.stringify({ refresh_token: 'refresh-1' }));
});

test('downloadImportCsv streams raw archived CSV with Content-Disposition filename and enforces preview/auth guards', async () => {
  const previewClient = new ReconcileApiClient(null);
  await assert.rejects(
    () => previewClient.downloadImportCsv('stmt-1', 'bank.csv'),
    (err: unknown) => err instanceof ApiError && err.kind === 'not_configured'
  );

  const unauthClient = new ReconcileApiClient('https://api.example.test/api/v1');
  await assert.rejects(
    () => unauthClient.downloadImportCsv('stmt-1', 'bank.csv'),
    (err: unknown) => err instanceof ApiError && err.kind === 'unauthorized' && err.status === 401
  );

  const seenUrls: string[] = [];
  const liveClient = new ReconcileApiClient('https://api.example.test/api/v1', async (input) => {
    seenUrls.push(String(input));
    if (String(input).includes('stmt-no-header')) {
      return new Response('date,amount\n2026-11-01,-10.00\n', {
        status: 200,
        headers: { 'Content-Type': 'text/csv; charset=utf-8' },
      });
    }
    return new Response('date,description,amount\n2026-11-01,ACME,-48.00\n', {
      status: 200,
      headers: {
        'Content-Type': 'text/csv; charset=utf-8',
        'Content-Disposition': 'attachment; filename="november_bank.csv"',
      },
    });
  });
  liveClient.setSession(makeSeedSession());

  const res = await liveClient.downloadImportCsv('stmt-1', 'fallback.csv');
  assert.equal(res.filename, 'november_bank.csv');
  assert.equal(res.contentType, 'text/csv; charset=utf-8');
  assert.match(await res.blob.text(), /ACME,-48\.00/);
  assert.equal(seenUrls[0], 'https://api.example.test/api/v1/imports/stmt-1/download');

  const fallbackRes = await liveClient.downloadImportCsv('stmt-no-header', '../../raw statement!.csv');
  assert.equal(fallbackRes.filename, 'rawstatement.csv');
});

test('getBuildMetadata returns fallback SemVer metadata and getVersion hits /version without auth', async () => {
  const meta = getBuildMetadata();
  assert.match(meta.version, /^\d+\.\d+\.\d+/);
  assert.ok(meta.gitSha.length > 0);
  assert.ok(meta.buildDate.length > 0);

  const seenHeaders: Array<Record<string, string>> = [];
  const client = new ReconcileApiClient('https://api.example.test/api/v1', async (input, init) => {
    const hdrs: Record<string, string> = {};
    new Headers(init?.headers).forEach((v, k) => {
      hdrs[k] = v;
    });
    seenHeaders.push(hdrs);
    assert.equal(String(input), 'https://api.example.test/api/v1/version');
    return jsonResponse({
      service: 'reconcileiq-api',
      version: '0.3.0',
      git_sha: 'abc1234',
      build_date: '2026-12-01T00:00:00Z',
      environment: 'production',
    });
  });

  const version = await client.getVersion();
  assert.equal(version.version, '0.3.0');
  assert.equal(version.git_sha, 'abc1234');
  assert.equal(seenHeaders[0]['authorization'], undefined);
  assert.equal(seenHeaders[0]['x-workspace-id'], undefined);
});
