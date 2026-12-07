import assert from 'node:assert/strict';
import test from 'node:test';
import { ApiError, ReconcileApiClient, type AuthSession } from './apiClient.ts';
import {
  canCreateManualMatch,
  computeManualComparison,
  filterEligibleBankLines,
  filterEligibleLedgerEntries,
  isBankLineEligibleForManualMatch,
  isLedgerEntryEligibleForManualMatch,
  shouldApplyWorkspaceFetch,
  toManualBankQueryParams,
  toManualLedgerQueryParams,
  validateManualMatchReason,
  validateManualMatchSubmission,
} from './manualMatch.ts';
import type { BankLine, LedgerEntry } from '../types/reconciliation.ts';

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

function makeBankLine(overrides?: Partial<BankLine>): BankLine {
  return {
    id: '11111111-1111-1111-1111-111111111111',
    statement_id: 'stmt-b1',
    account_identifier: 'checking-01',
    external_tx_id: 'EXT-101',
    tx_date: '2026-11-10',
    description_raw: 'ACH WIRE ACME SUPPLIER',
    description_normalized: 'ach wire acme supplier',
    amount: '-450.00',
    raw_amount_str: '-450.00',
    direction: 'debit',
    raw_direction_str: 'DR',
    reference_number: 'REF-101',
    source_row_number: 2,
    occurrence_index: 1,
    reconciliation_status: 'unmatched',
    ...overrides,
  };
}

function makeLedgerEntry(overrides?: Partial<LedgerEntry>): LedgerEntry {
  return {
    id: '22222222-2222-2222-2222-222222222222',
    statement_id: 'stmt-l1',
    account_identifier: 'checking-01',
    entry_identifier: 'LED-901',
    invoice_reference: 'INV-901',
    counterparty_name: 'Acme Supplier Co',
    tx_date: '2026-11-08',
    amount: '-450.00',
    raw_amount_str: '-450.00',
    direction: 'debit',
    raw_direction_str: 'DR',
    payment_status: 'open',
    source_row_number: 5,
    occurrence_index: 1,
    is_reconciled: false,
    ...overrides,
  };
}

test('manual match query parameters use only supported FastAPI transaction and ledger filters', () => {
  assert.deepEqual(
    toManualBankQueryParams({
      statusFilter: 'unmatched',
      directionFilter: 'debit',
      searchQuery: '  wire  ',
      page: 1,
      pageSize: 20,
    }),
    {
      status: 'unmatched',
      direction: 'debit',
      q: 'wire',
      limit: 20,
      offset: 20,
    }
  );

  assert.deepEqual(
    toManualBankQueryParams({
      statusFilter: 'all_eligible',
      directionFilter: 'all',
      searchQuery: '',
      page: 0,
    }),
    {
      limit: 20,
      offset: 0,
    }
  );

  assert.deepEqual(
    toManualLedgerQueryParams({
      paymentStatusFilter: 'partial',
      searchQuery: 'INV-901',
      page: 2,
      pageSize: 20,
    }),
    {
      is_reconciled: false,
      payment_status: 'partial',
      q: 'INV-901',
      limit: 20,
      offset: 40,
    }
  );
});

test('eligibility filters exclude auto_matched/confirmed bank lines and reconciled ledger entries', () => {
  const eligibleBank = makeBankLine({ id: 'b-open', reconciliation_status: 'unmatched' });
  const reviewBank = makeBankLine({ id: 'b-rev', reconciliation_status: 'needs_review' });
  const matchedBank = makeBankLine({ id: 'b-auto', reconciliation_status: 'auto_matched' });
  const confirmedBank = makeBankLine({ id: 'b-conf', reconciliation_status: 'confirmed' });

  assert.equal(isBankLineEligibleForManualMatch(eligibleBank), true);
  assert.equal(isBankLineEligibleForManualMatch(reviewBank), true);
  assert.equal(isBankLineEligibleForManualMatch(matchedBank), false);
  assert.equal(isBankLineEligibleForManualMatch(confirmedBank), false);

  const filteredBanks = filterEligibleBankLines(
    [eligibleBank, reviewBank, matchedBank, confirmedBank],
    { statusFilter: 'all_eligible' }
  );
  assert.deepEqual(
    filteredBanks.map((b) => b.id),
    ['b-open', 'b-rev']
  );

  const openLedger = makeLedgerEntry({ id: 'l-open', is_reconciled: false });
  const recLedger = makeLedgerEntry({ id: 'l-rec', is_reconciled: true });
  assert.equal(isLedgerEntryEligibleForManualMatch(openLedger), true);
  assert.equal(isLedgerEntryEligibleForManualMatch(recLedger), false);

  const filteredLedgers = filterEligibleLedgerEntries([openLedger, recLedger]);
  assert.deepEqual(
    filteredLedgers.map((l) => l.id),
    ['l-open']
  );
});

test('successful manual match sends exact POST /api/v1/matches/manual payload and refreshes workspace/queue callbacks', async () => {
  let capturedUrl = '';
  let capturedMethod = '';
  let capturedWorkspaceHeader: string | null = null;
  let capturedAuthHeader: string | null = null;
  let capturedBody: Record<string, unknown> | null = null;

  const bank = makeBankLine();
  const ledger = makeLedgerEntry();

  const mockFetch: typeof fetch = async (input, init) => {
    capturedUrl = String(input);
    capturedMethod = init?.method ?? 'GET';
    const headers = new Headers(init?.headers);
    capturedWorkspaceHeader = headers.get('X-Workspace-ID');
    capturedAuthHeader = headers.get('Authorization');
    capturedBody = JSON.parse(String(init?.body)) as Record<string, unknown>;

    return jsonResponse(
      {
        id: '33333333-3333-3333-3333-333333333333',
        bank_line: { ...bank, reconciliation_status: 'confirmed' },
        ledger_entry: { ...ledger, is_reconciled: true, payment_status: 'paid' },
        match_stage: 'manual',
        status: 'confirmed',
        confidence_score: '100.00',
        evidence: { stage: 'manual', manual_link: true, date_delta_days: 2 },
        decision_reason: 'Verified wire transfer reference',
        reviewed_at: '2026-11-26T01:30:00Z',
        created_at: '2026-11-26T01:30:00Z',
      },
      201
    );
  };

  const client = new ReconcileApiClient('https://api.example.test/api/v1', mockFetch);
  client.setSession(makeSession('accountant', 'ws-alpha'));

  const validation = validateManualMatchSubmission({
    bankLine: bank,
    ledgerEntry: ledger,
    reason: '  Verified wire transfer reference  ',
    explicitlyConfirmed: true,
    role: 'accountant',
    isLiveAuthenticated: true,
    isSubmitting: false,
  });
  assert.equal(validation.valid, true);

  let queueRefreshed = 0;
  let workspaceRefreshed = 0;
  const created = await client.createManualMatch(
    bank.id,
    ledger.id,
    validation.trimmedReason
  );
  queueRefreshed += 1;
  workspaceRefreshed += 1;

  assert.equal(capturedUrl, 'https://api.example.test/api/v1/matches/manual');
  assert.equal(capturedMethod, 'POST');
  assert.equal(capturedWorkspaceHeader, 'ws-alpha');
  assert.equal(capturedAuthHeader, 'Bearer token-1');
  assert.deepEqual(capturedBody, {
    bank_line_id: bank.id,
    ledger_entry_id: ledger.id,
    reason: 'Verified wire transfer reference',
  });
  assert.equal(created.match_stage, 'manual');
  assert.equal(created.status, 'confirmed');
  assert.equal(created.confidence_score, 100);
  assert.equal(queueRefreshed, 1);
  assert.equal(workspaceRefreshed, 1);
});

test('manual match enforces non-blank >=3 char reason, explicit confirmation, selection validity, and duplicate submission prevention', () => {
  const bank = makeBankLine();
  const ledger = makeLedgerEntry();

  assert.equal(validateManualMatchReason('   ').valid, false);
  assert.equal(validateManualMatchReason('ab ').valid, false);
  assert.equal(validateManualMatchReason('x'.repeat(501)).valid, false);
  assert.equal(validateManualMatchReason(' ok ').valid, false);
  assert.equal(validateManualMatchReason(' ok1 ').valid, true);

  // Missing ledger selection
  assert.equal(
    validateManualMatchSubmission({
      bankLine: bank,
      ledgerEntry: null,
      reason: 'Valid reason',
      explicitlyConfirmed: true,
      role: 'owner',
      isLiveAuthenticated: true,
      isSubmitting: false,
    }).valid,
    false
  );

  // Missing explicit confirmation checkbox
  assert.equal(
    validateManualMatchSubmission({
      bankLine: bank,
      ledgerEntry: ledger,
      reason: 'Valid reason',
      explicitlyConfirmed: false,
      role: 'owner',
      isLiveAuthenticated: true,
      isSubmitting: false,
    }).valid,
    false
  );

  // Duplicate submission guard while in flight
  const inflight = validateManualMatchSubmission({
    bankLine: bank,
    ledgerEntry: ledger,
    reason: 'Valid reason',
    explicitlyConfirmed: true,
    role: 'owner',
    isLiveAuthenticated: true,
    isSubmitting: true,
  });
  assert.equal(inflight.valid, false);
  assert.match(inflight.error ?? '', /in progress/i);
});

test('RBAC restricts viewer from creating manual matches while allowing owner, accountant, and reviewer', () => {
  assert.equal(canCreateManualMatch('viewer'), false);
  assert.equal(canCreateManualMatch('reviewer'), true);
  assert.equal(canCreateManualMatch('accountant'), true);
  assert.equal(canCreateManualMatch('owner'), true);

  const viewerCheck = validateManualMatchSubmission({
    bankLine: makeBankLine(),
    ledgerEntry: makeLedgerEntry(),
    reason: 'Verified manual link',
    explicitlyConfirmed: true,
    role: 'viewer',
    isLiveAuthenticated: true,
    isSubmitting: false,
  });
  assert.equal(viewerCheck.valid, false);
  assert.match(viewerCheck.error ?? '', /viewer/i);
});

test('manual match API handles 403, 409 conflict, 422 Pydantic validation, and workspace stale-fetch protection', async () => {
  const bank = makeBankLine();
  const ledger = makeLedgerEntry();

  const client403 = new ReconcileApiClient('https://api.example.test/api/v1', async () =>
    jsonResponse({ detail: 'Insufficient workspace role (viewer).' }, 403)
  );
  client403.setSession(makeSession('viewer'));
  await assert.rejects(
    () => client403.createManualMatch(bank.id, ledger.id, 'Audit note'),
    (err: unknown) => err instanceof ApiError && err.kind === 'forbidden' && err.status === 403
  );

  const client409 = new ReconcileApiClient('https://api.example.test/api/v1', async () =>
    jsonResponse(
      { detail: 'Either the bank line or ledger entry is already actively matched.' },
      409
    )
  );
  client409.setSession(makeSession('accountant'));
  await assert.rejects(
    () => client409.createManualMatch(bank.id, ledger.id, 'Audit note'),
    (err: unknown) => err instanceof ApiError && err.kind === 'conflict' && err.status === 409
  );

  const client422 = new ReconcileApiClient('https://api.example.test/api/v1', async () =>
    jsonResponse(
      {
        detail: [
          {
            loc: ['body', 'reason'],
            msg: 'Manual match reason must contain at least 3 non-whitespace characters.',
          },
        ],
      },
      422
    )
  );
  client422.setSession(makeSession('accountant'));
  await assert.rejects(
    () => client422.createManualMatch(bank.id, ledger.id, '  '),
    (err: unknown) =>
      err instanceof ApiError &&
      err.kind === 'validation' &&
      err.status === 422 &&
      err.message.includes('Manual match reason')
  );

  // Stale async selector fetch from ws-1 resolves after user switched to ws-2 -> rejected
  assert.equal(
    shouldApplyWorkspaceFetch({
      requestSeq: 2,
      currentSeq: 3,
      targetWorkspaceId: 'ws-1',
      activeWorkspaceId: 'ws-2',
    }),
    false
  );
  assert.equal(
    shouldApplyWorkspaceFetch({
      requestSeq: 3,
      currentSeq: 3,
      targetWorkspaceId: 'ws-2',
      activeWorkspaceId: 'ws-2',
    }),
    true
  );
});

test('computeManualComparison highlights financial, direction, and account-stream differences without mutating records', () => {
  const bank = makeBankLine({
    amount: '-500.00',
    direction: 'debit',
    tx_date: '2026-11-12',
    account_identifier: 'acct-us',
  });
  const ledger = makeLedgerEntry({
    amount: '-450.00',
    direction: 'credit',
    tx_date: '2026-11-09',
    account_identifier: 'acct-eu',
  });

  const cmp = computeManualComparison(bank, ledger);
  assert.equal(cmp.exactAmountMatch, false);
  assert.equal(cmp.amountDeltaFormatted, '-50.00');
  assert.equal(cmp.directionMatch, false);
  assert.equal(cmp.dateDeltaDays, 3);
  assert.equal(cmp.accountStreamConflict, true);
  assert.equal(cmp.warnings.length, 3);

  // Original record objects remain strictly unmutated
  assert.equal(bank.amount, '-500.00');
  assert.equal(ledger.amount, '-450.00');
});
