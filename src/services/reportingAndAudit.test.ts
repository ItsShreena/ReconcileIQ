import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { ApiError, ReconcileApiClient, type AuthSession } from './apiClient.ts';
import {
  buildAuditQueryParams,
  computeAuditPaginationMeta,
  DEFAULT_AUDIT_FILTERS,
  formatAuditActorPresentation,
  isAuditPayloadRedacted,
  validateAuditFilters,
} from './auditTrailState.ts';
import {
  canRoleExportReportCsv,
  createEmptySummary,
  formatMoneyWithCurrency,
  formatPct,
  isReportSummaryEmpty,
  normalizeReconciliationSummary,
  parseContentDispositionFilename,
  validateReportDateRange,
} from './reportingViewModel.ts';
import { shouldCommitHydration } from './workspaceState.ts';
import type {
  AuditEventRecord,
  ImportRecord,
  ReconciliationSummary,
} from '../types/reconciliation.ts';
import { AuditTrailView } from '../views/AuditTrailView.tsx';
import { OverviewView } from '../views/OverviewView.tsx';
import { ReportsView } from '../views/ReportsView.tsx';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function makeSession(overrides?: Partial<AuthSession>): AuthSession {
  return {
    accessToken: 'access-1',
    refreshToken: 'refresh-1',
    userId: 'user-1',
    userEmail: 'owner@acme.test',
    userFullName: 'Jordan Vance',
    workspaceId: 'ws-1',
    workspaceName: 'US Treasury',
    businessName: 'Acme Corp',
    role: 'owner',
    workspaces: [
      {
        workspace_id: 'ws-1',
        workspace_name: 'US Treasury',
        business_name: 'Acme Corp',
        role: 'owner',
      },
      {
        workspace_id: 'ws-2',
        workspace_name: 'EU Operations',
        business_name: 'Acme EU',
        role: 'viewer',
      },
    ],
    ...overrides,
  };
}

function makeRichSummary(overrides?: Partial<ReconciliationSummary>): ReconciliationSummary {
  return normalizeReconciliationSummary({
    workspace_id: 'ws-1',
    workspace_base_currency: 'USD',
    date_filter_semantics: {
      date_from: '2026-11-01',
      date_to: '2026-11-30',
      bank_and_match_date_field: 'bank_lines.tx_date',
      ledger_date_field: 'ledger_entries.tx_date',
    },
    total_bank_transactions: 12,
    matched_transactions: 8,
    needs_review_transactions: 2,
    unmatched_transactions: 2,
    auto_matched_transactions: 5,
    confirmed_transactions: 3,
    needs_review_only_transactions: 1,
    ai_suggested_transactions: 1,
    bank_status_counts: {
      auto_matched: 5,
      confirmed: 3,
      needs_review: 1,
      ai_suggested: 1,
      unmatched: 2,
      rejected: 0,
    },
    reconciliation_progress_pct: 66.67,
    reconciliation_rate_pct: '66.67',
    total_ledger_entries: 10,
    reconciled_ledger_entries: 8,
    unreconciled_ledger_entries: 2,
    ledger_reconciliation_rate_pct: '80.00',
    ledger_payment_status_counts: {
      open: 1,
      partial: 1,
      paid: 8,
    },
    match_record_counts: {
      active_auto_matched: 5,
      active_confirmed: 3,
      active_total: 8,
      open_needs_review: 1,
      open_ai_suggested: 1,
      open_unmatched_records: 2,
      historical_rejected: 4,
    },
    stage_breakdown: {
      stage_1_exact: 4,
      stage_2_amount_date: 1,
      stage_3_fuzzy: 1,
      stage_4_ai: 1,
      manual: 1,
    },
    currencies_detected: ['EUR', 'USD', 'UNKNOWN'],
    has_multiple_currencies: true,
    has_unknown_currency: true,
    currency_breakdown: [
      {
        currency: 'EUR',
        is_unknown_currency: false,
        bank_transaction_count: 4,
        ledger_entry_count: 4,
        bank_inflows: '2000.00',
        bank_outflows: '-420.50',
        bank_net_amount: '1579.50',
        unreconciled_bank_count: 1,
        unreconciled_bank_inflows: '0.00',
        unreconciled_bank_outflows: '-420.50',
        unreconciled_bank_net_amount: '-420.50',
        ledger_inflows: '2000.00',
        ledger_outflows: '-420.50',
        ledger_net_amount: '1579.50',
        unreconciled_ledger_count: 1,
        unreconciled_ledger_inflows: '0.00',
        unreconciled_ledger_outflows: '-420.50',
        unreconciled_ledger_net_amount: '-420.50',
      },
      {
        currency: 'USD',
        is_unknown_currency: false,
        bank_transaction_count: 7,
        ledger_entry_count: 6,
        bank_inflows: '5500.00',
        bank_outflows: '-1200.00',
        bank_net_amount: '4300.00',
        unreconciled_bank_count: 0,
        unreconciled_bank_inflows: '0.00',
        unreconciled_bank_outflows: '0.00',
        unreconciled_bank_net_amount: '0.00',
        ledger_inflows: '5500.00',
        ledger_outflows: '-1200.00',
        ledger_net_amount: '4300.00',
        unreconciled_ledger_count: 1,
        unreconciled_ledger_inflows: '100.00',
        unreconciled_ledger_outflows: '0.00',
        unreconciled_ledger_net_amount: '100.00',
      },
      {
        currency: 'UNKNOWN',
        is_unknown_currency: true,
        bank_transaction_count: 1,
        ledger_entry_count: 0,
        bank_inflows: '75.00',
        bank_outflows: '0.00',
        bank_net_amount: '75.00',
        unreconciled_bank_count: 1,
        unreconciled_bank_inflows: '75.00',
        unreconciled_bank_outflows: '0.00',
        unreconciled_bank_net_amount: '75.00',
        ledger_inflows: '0.00',
        ledger_outflows: '0.00',
        ledger_net_amount: '0.00',
        unreconciled_ledger_count: 0,
        unreconciled_ledger_inflows: '0.00',
        unreconciled_ledger_outflows: '0.00',
        unreconciled_ledger_net_amount: '0.00',
      },
    ],
    ...overrides,
  });
}

test('apiClient.getSummary queries GET /reports/summary with date filters, X-Workspace-ID, and preserves Decimal/currency semantics', async () => {
  const requests: Array<{ url: string; workspace: string | null }> = [];
  const summaryPayload = makeRichSummary();

  const mockFetch: typeof fetch = async (input, init) => {
    const headers = new Headers(init?.headers);
    requests.push({
      url: String(input),
      workspace: headers.get('X-Workspace-ID'),
    });
    return jsonResponse(summaryPayload);
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSession());

  const summary = await client.getSummary({
    date_from: '2026-11-01',
    date_to: '2026-11-30',
  });

  assert.equal(
    requests[0].url,
    'https://api.example.test/api/v1/reports/summary?date_from=2026-11-01&date_to=2026-11-30'
  );
  assert.equal(requests[0].workspace, 'ws-1');
  assert.equal(summary.unmatched_transactions, 2);
  assert.equal(summary.match_record_counts.historical_rejected, 4);
  assert.equal(summary.reconciliation_rate_pct, '66.67');
  assert.equal(summary.currency_breakdown.length, 3);
  assert.equal(summary.currency_breakdown[0].bank_outflows, '-420.50');
  assert.equal(summary.currency_breakdown[2].is_unknown_currency, true);
});

test('apiClient.exportReportCsv sends scope/date params, refreshes on 401, parses Content-Disposition, and handles 403/422 errors', async () => {
  const calls: Array<{ url: string; auth: string | null }> = [];

  const mockFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    const headers = new Headers(init?.headers);
    const auth = headers.get('Authorization');
    calls.push({ url, auth });

    if (url.includes('/reports/export.csv') && auth === 'Bearer access-1') {
      return jsonResponse({ detail: 'Token expired' }, 401);
    }
    if (url.endsWith('/auth/refresh')) {
      return jsonResponse({
        access_token: 'access-2',
        refresh_token: 'refresh-2',
        user: { id: 'user-1', email: 'owner@acme.test', full_name: 'Jordan Vance' },
        workspaces: makeSession().workspaces,
      });
    }
    if (url.includes('/reports/export.csv') && auth === 'Bearer access-2') {
      return new Response('bank_line_id,bank_amount\nbl-1,-420.50\n', {
        status: 200,
        headers: {
          'Content-Type': 'text/csv; charset=utf-8',
          'Content-Disposition': 'attachment; filename="reconcileiq-report-unmatched-2026-11-01_to_2026-11-30.csv"',
        },
      });
    }
    return jsonResponse({ detail: 'Unexpected' }, 500);
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSession());

  const exported = await client.exportReportCsv({
    scope: 'unmatched',
    date_from: '2026-11-01',
    date_to: '2026-11-30',
  });

  assert.equal(
    exported.filename,
    'reconcileiq-report-unmatched-2026-11-01_to_2026-11-30.csv'
  );
  assert.match(exported.contentType, /text\/csv/);
  assert.equal(await exported.blob.text(), 'bank_line_id,bank_amount\nbl-1,-420.50\n');
  assert.equal(calls.length, 3);
  assert.equal(
    calls[2].url,
    'https://api.example.test/api/v1/reports/export.csv?scope=unmatched&date_from=2026-11-01&date_to=2026-11-30'
  );

  // 403 Forbidden for viewer
  const viewerClient = new ReconcileApiClient('https://api.example.test/api/v1', async () =>
    jsonResponse({ detail: 'Insufficient permissions for CSV export' }, 403)
  );
  viewerClient.setSession(makeSession({ role: 'viewer' }));
  await assert.rejects(
    () => viewerClient.exportReportCsv({ scope: 'full' }),
    (err: unknown) => err instanceof ApiError && err.kind === 'forbidden' && err.status === 403
  );

  // 422 Validation error
  const invalidClient = new ReconcileApiClient('https://api.example.test/api/v1', async () =>
    jsonResponse({ detail: 'date_from cannot be after date_to.' }, 422)
  );
  invalidClient.setSession(makeSession());
  await assert.rejects(
    () => invalidClient.exportReportCsv({ scope: 'full', date_from: '2026-12-01', date_to: '2026-11-01' }),
    (err: unknown) => err instanceof ApiError && err.kind === 'validation' && err.status === 422
  );
});

test('Content-Disposition parsing, date range validation, currency formatting, and viewer export RBAC helpers', () => {
  assert.equal(
    parseContentDispositionFilename("attachment; filename*=UTF-8''custom%20report%20Q4.csv"),
    'customreportQ4.csv'
  );
  assert.equal(
    parseContentDispositionFilename('attachment; filename="../../etc/passwd.csv"'),
    'passwd.csv'
  );
  assert.equal(
    parseContentDispositionFilename(null, 'review', '2026-11-01', '2026-11-15'),
    'reconcileiq-report-review-2026-11-01_to_2026-11-15.csv'
  );

  assert.equal(validateReportDateRange('2026-11-01', '2026-11-30').valid, true);
  assert.equal(validateReportDateRange('2026-11-30', '2026-11-01').valid, false);

  assert.equal(formatMoneyWithCurrency('-1420.5', 'EUR'), '-1,420.50 EUR');
  assert.equal(formatMoneyWithCurrency('75.00', 'UNKNOWN'), '75.00 UNKNOWN');
  assert.equal(formatPct('66.67'), '66.7%');

  assert.equal(canRoleExportReportCsv('owner'), true);
  assert.equal(canRoleExportReportCsv('accountant'), true);
  assert.equal(canRoleExportReportCsv('reviewer'), true);
  assert.equal(canRoleExportReportCsv('viewer'), false);
  assert.equal(canRoleExportReportCsv(null), false);
});

test('apiClient.listAuditEvents sends server filters & pagination and auditTrailState handles actor attribution, redaction, and pagination', async () => {
  const seenUrls: string[] = [];
  const mockFetch: typeof fetch = async (input) => {
    seenUrls.push(String(input));
    return jsonResponse({
      items: [
        {
          id: 'ev-1',
          workspace_id: 'ws-1',
          actor_user_id: null,
          actor_type: 'system',
          actor_status: 'system',
          actor_email: null,
          actor_display: 'System pipeline',
          entity_type: 'reconciliation_run',
          entity_id: '11111111-1111-1111-1111-111111111111',
          action: 'reconciliation.completed',
          summary: 'Completed deterministic run',
          previous_value: null,
          updated_value: null,
          reason: null,
          payload_redacted: true,
          created_at: '2026-11-26T12:00:00Z',
        },
      ],
      total: 42,
      limit: 25,
      offset: 25,
    });
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSession({ role: 'viewer' }));

  const filters = {
    ...DEFAULT_AUDIT_FILTERS,
    q: 'reconciliation',
    entity_type: 'reconciliation_run',
    action: 'reconciliation.completed',
    actor_type: 'system' as const,
    date_from: '2026-11-01',
    date_to: '2026-11-30',
    limit: 25,
    offset: 25,
  };
  assert.equal(validateAuditFilters(filters), null);

  const response = await client.listAuditEvents(buildAuditQueryParams(filters));
  assert.equal(response.total, 42);
  assert.equal(response.items.length, 1);
  assert.equal(
    seenUrls[0],
    'https://api.example.test/api/v1/audit-events?entity_type=reconciliation_run&action=reconciliation.completed&actor_type=system&date_from=2026-11-01&date_to=2026-11-30&q=reconciliation&limit=25&offset=25'
  );

  // Deleted user attribution & viewer redaction checks
  const deletedActor = formatAuditActorPresentation({
    id: 'ev-del',
    actor_user_id: '22222222-2222-2222-2222-222222222222',
    actor_type: 'user',
    actor_status: 'deleted_user',
    actor_email: null,
    actor_display: 'Deleted user',
    entity_type: 'match',
    entity_id: '33333333-3333-3333-3333-333333333333',
    action: 'match.confirmed',
    previous_value: null,
    updated_value: null,
    reason: null,
    payload_redacted: true,
    created_at: '2026-11-26T12:00:00Z',
  });
  assert.equal(deletedActor.badgeText, 'Deleted User');
  assert.equal(deletedActor.primaryLabel, 'Deleted user');

  assert.equal(isAuditPayloadRedacted(response.items[0], 'viewer'), true);
  assert.equal(
    validateAuditFilters({ ...DEFAULT_AUDIT_FILTERS, actor_user_id: 'not-a-uuid' }) !== null,
    true
  );

  const pageMeta = computeAuditPaginationMeta(42, 25, 25);
  assert.deepEqual(pageMeta, {
    page: 2,
    totalPages: 2,
    startRow: 26,
    endRow: 42,
    hasPrev: true,
    hasNext: false,
  });
});

test('workspace switch, stale-response protection, and sign-out cleanup clear sensitive state', async () => {
  const seenWorkspaces: Array<string | null> = [];
  const mockFetch: typeof fetch = async (input, init) => {
    const headers = new Headers(init?.headers);
    seenWorkspaces.push(headers.get('X-Workspace-ID'));
    if (String(input).includes('/reports/summary')) {
      return jsonResponse(createEmptySummary(headers.get('X-Workspace-ID') ?? ''));
    }
    return jsonResponse({ items: [], total: 0, limit: 25, offset: 0 });
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSession());

  await client.getSummary();
  client.switchWorkspace('ws-2');
  await client.getSummary();
  await client.listAuditEvents({ limit: 10, offset: 0 });
  assert.deepEqual(seenWorkspaces, ['ws-1', 'ws-2', 'ws-2']);

  // Stale hydration from ws-1 cannot commit into ws-2
  assert.equal(
    shouldCommitHydration({
      requestSeq: 1,
      currentSeq: 2,
      targetWorkspaceId: 'ws-1',
      activeWorkspaceId: 'ws-2',
    }),
    false
  );

  // Sign out clears session and prevents further privileged calls
  client.setSession(null);
  assert.equal(client.activeSession, null);
  const signedOutSummary = await client.getSummary();
  assert.equal(isReportSummaryEmpty(signedOutSummary), true);
  const signedOutAudit = await client.listAuditEvents({ limit: 10, offset: 0 });
  assert.equal(signedOutAudit.items.length, 0);
  await assert.rejects(
    () => client.exportReportCsv({ scope: 'full' }),
    (err: unknown) => err instanceof ApiError && err.kind === 'unauthorized' && err.status === 401
  );
});

test('OverviewView, ReportsView, and AuditTrailView render backend states and enforce viewer RBAC accurately', () => {
  const summary = makeRichSummary();
  const sampleImports: ImportRecord[] = [
    {
      id: 'imp-1',
      source_type: 'bank_statement',
      filename: 'nov_bank.csv',
      file_sha256: 'abc',
      file_size_bytes: 1024,
      row_count: 12,
      duplicate_rows_skipped: 1,
      status: 'completed',
      error_summary: null,
      created_at: '2026-11-26T10:00:00Z',
    },
  ];
  const sampleAudit: AuditEventRecord[] = [
    {
      id: 'aud-1',
      workspace_id: 'ws-1',
      actor_user_id: null,
      actor_type: 'system',
      actor_status: 'system',
      actor_email: null,
      actor_display: 'System pipeline',
      entity_type: 'reconciliation_run',
      entity_id: '44444444-4444-4444-4444-444444444444',
      action: 'reconciliation.completed',
      summary: 'Run completed',
      previous_value: null,
      updated_value: null,
      reason: null,
      payload_redacted: true,
      created_at: '2026-11-26T10:05:00Z',
    },
  ];

  const overviewHtml = renderToStaticMarkup(
    React.createElement(OverviewView, {
      summary,
      recentImports: sampleImports,
      recentAuditEvents: sampleAudit,
      isLoading: false,
      error: null,
      onRetry: () => {},
      userRole: 'viewer',
      isLiveMode: true,
      onNavigate: () => {},
      onOpenBlueprint: () => {},
    })
  );
  assert.match(overviewHtml, /nov_bank\.csv/);
  assert.match(overviewHtml, /reconciliation\.completed/);
  assert.match(overviewHtml, /Payload &amp; reason redacted \(viewer\)/);

  const overviewErrorHtml = renderToStaticMarkup(
    React.createElement(OverviewView, {
      summary: createEmptySummary('ws-1'),
      recentImports: [],
      recentAuditEvents: [],
      isLoading: false,
      error: 'Database timeout',
      onRetry: () => {},
      userRole: 'owner',
      isLiveMode: true,
      onNavigate: () => {},
      onOpenBlueprint: () => {},
    })
  );
  assert.match(overviewErrorHtml, /Database timeout/);
  assert.match(overviewErrorHtml, /Retry/);

  // Viewer ReportsView must NOT render an enabled export button
  const viewerReportsHtml = renderToStaticMarkup(
    React.createElement(ReportsView, {
      workspaceId: 'ws-1',
      baseCurrency: 'USD',
      userRole: 'viewer',
      isLiveConfigured: true,
      isAuthenticated: true,
      initialSummary: summary,
    })
  );
  assert.match(viewerReportsHtml, /viewer-export-restriction/);
  assert.doesNotMatch(viewerReportsHtml, />Export CSV</);
  assert.match(viewerReportsHtml, /Historical Rejected Matches/);
  assert.match(viewerReportsHtml, /EUR/);
  assert.match(viewerReportsHtml, /UNKNOWN/);

  // Accountant ReportsView renders Export CSV control
  const accountantReportsHtml = renderToStaticMarkup(
    React.createElement(ReportsView, {
      workspaceId: 'ws-1',
      baseCurrency: 'USD',
      userRole: 'accountant',
      isLiveConfigured: true,
      isAuthenticated: true,
      initialSummary: summary,
    })
  );
  assert.match(accountantReportsHtml, />Export CSV</);

  // Viewer AuditTrailView renders viewer redaction notice
  const viewerAuditHtml = renderToStaticMarkup(
    React.createElement(AuditTrailView, {
      workspaceId: 'ws-1',
      userRole: 'viewer',
      isLiveConfigured: true,
      isAuthenticated: true,
      previewEvents: sampleAudit,
    })
  );
  assert.match(viewerAuditHtml, /viewer-audit-notice/);
  assert.match(viewerAuditHtml, /Previous/);
  assert.match(viewerAuditHtml, /Next/);
});
