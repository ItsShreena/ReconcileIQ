import assert from 'node:assert/strict';
import test from 'node:test';
import {
  canMutateMatchDecisions,
  canTriggerPipelineRuns,
  filterMatchesLocally,
  getAvailableMatchActions,
  MATCH_FILTER_TABS,
  paginateMatchesLocally,
  parseMatchEvidence,
  toMatchQueryParams,
  validateDecisionReason,
} from './matchInspection.ts';
import type { MatchRecord } from '../types/reconciliation.ts';

function makeMatch(overrides?: Partial<MatchRecord>): MatchRecord {
  return {
    id: 'match-1',
    bank_line: {
      id: 'bank-1',
      statement_id: 'stmt-bank-1',
      account_identifier: 'checking-001',
      external_tx_id: 'TX-9001',
      tx_date: '2026-11-10',
      description_raw: 'STRIPE TRANSFER INV-402',
      description_normalized: 'stripe transfer inv 402',
      amount: '1250.00',
      raw_amount_str: '1250.00',
      direction: 'credit',
      raw_direction_str: 'CR',
      reference_number: 'INV-402',
      source_row_number: 4,
      occurrence_index: 1,
      reconciliation_status: 'needs_review',
    },
    ledger_entry: {
      id: 'led-1',
      statement_id: 'stmt-led-1',
      account_identifier: 'checking-001',
      entry_identifier: 'LED-402',
      invoice_reference: 'INV-402',
      counterparty_name: 'Acme Retail LLC',
      tx_date: '2026-11-09',
      amount: '1250.00',
      raw_amount_str: '1250.00',
      direction: 'credit',
      raw_direction_str: 'CR',
      payment_status: 'open',
      source_row_number: 2,
      occurrence_index: 1,
      is_reconciled: false,
    },
    match_stage: 'stage_3_fuzzy',
    status: 'needs_review',
    confidence_score: 86.5,
    evidence: {},
    decision_reason: null,
    reviewed_at: null,
    created_at: '2026-11-12T10:00:00Z',
    ...overrides,
  };
}

test('status-to-filter mapping represents all 7 backend review queues including Rejected', () => {
  assert.deepEqual(
    MATCH_FILTER_TABS.map((t) => [t.id, t.label]),
    [
      ['all', 'All Matches'],
      ['auto_matched', 'Auto-Matched'],
      ['needs_review', 'Needs Review'],
      ['unmatched', 'Unmatched'],
      ['confirmed', 'Manually Confirmed'],
      ['ai_suggested', 'AI Suggested'],
      ['rejected', 'Rejected'],
    ]
  );

  for (const tab of MATCH_FILTER_TABS) {
    const query = toMatchQueryParams({
      activeTab: tab.id,
      stageFilter: 'all',
      minConfidenceInput: '',
      searchQuery: '',
      page: 0,
      pageSize: 25,
    });
    if (tab.id === 'all') {
      assert.equal('status' in query, false);
    } else {
      assert.equal(query.status, tab.id);
    }
  }
});

test('rejected queue visibility keeps rejected matches accessible for inspection and disallows re-confirm', () => {
  const rejectedMatch = makeMatch({
    id: 'match-rej',
    status: 'rejected',
    decision_reason: 'Duplicate invoice reference from prior month',
    reviewed_at: '2026-11-13T09:00:00Z',
  });
  const pendingMatch = makeMatch({ id: 'match-rev', status: 'needs_review' });

  const rejectedOnly = filterMatchesLocally([rejectedMatch, pendingMatch], {
    activeTab: 'rejected',
    stageFilter: 'all',
    minConfidenceInput: '',
    searchQuery: '',
  });
  assert.equal(rejectedOnly.length, 1);
  assert.equal(rejectedOnly[0].id, 'match-rej');

  const allQueue = filterMatchesLocally([rejectedMatch, pendingMatch], {
    activeTab: 'all',
    stageFilter: 'all',
    minConfidenceInput: '',
    searchQuery: '',
  });
  assert.equal(allQueue.length, 2);

  const actions = getAvailableMatchActions(rejectedMatch, 'owner', true);
  assert.equal(actions.canConfirm, false);
  assert.equal(actions.canReject, false);
  assert.match(actions.disabledReason ?? '', /archived|rejected/i);
});

test('evidence parsing exposes deterministic and Stage 4 fields while strictly separating backend and model confidence', () => {
  const stage4Match = makeMatch({
    id: 'match-ai',
    match_stage: 'stage_4_ai',
    status: 'ai_suggested',
    confidence_score: 79.25,
    decision_reason: null,
    evidence: {
      stage: 'stage_4_ai',
      model_identifier: 'gemini-2.5-flash',
      prompt_version: 'reconcileiq-stage4-v1',
      ai_selected_candidate_id: 'led-1',
      model_confidence_score: 94.0,
      backend_confidence_score: 79.25,
      backend_score_breakdown: {
        amount_and_direction_pts: 35,
        date_proximity_pts: 21.88,
        deterministic_text_pts: 11.2,
        account_stream_pts: 5,
        bounded_ai_advisory_pts: 14.1,
        ambiguity_or_uncertainty_capped: true,
        competing_ledger_conflict_capped: true,
      },
      date_delta_days: 9,
      date_anomaly: true,
      identifier_match_type: 'none',
      account_stream_matched: true,
      rapidfuzz_score: 56.0,
      rapidfuzz_breakdown: {
        token_sort_ratio: 54.0,
        token_set_ratio: 62.0,
        wratio: 51.0,
      },
      ambiguity_gap: '6.50',
      ambiguity_blocked: true,
      competing_ledger_conflict: true,
      competing_bank_line_ids: ['bank-2', 'bank-3'],
      competing_bank_candidates: ['bank-3', 'bank-4'],
      candidate_ids_supplied: ['led-1', 'led-9'],
      ai_explanation: 'Descriptor matches parent merchant name.',
      ai_supporting_evidence: ['Exact amount 1250.00', 'Same checking stream'],
      ai_uncertainty_flags: ['Date delta 9 days'],
    },
  });

  const parsed = parseMatchEvidence(stage4Match);

  // Strict distinction: backend confidence != model confidence
  assert.equal(parsed.backendConfidenceScore, 79.25);
  assert.equal(parsed.evidenceBackendConfidenceScore, 79.25);
  assert.equal(parsed.modelConfidenceScore, 94.0);
  assert.notEqual(parsed.backendConfidenceScore, parsed.modelConfidenceScore);

  assert.equal(parsed.deterministicSignals.dateAnomaly, true);
  assert.equal(parsed.deterministicSignals.dateDeltaDays, 9);
  assert.equal(parsed.deterministicSignals.ambiguityGap, 6.5);
  assert.equal(parsed.deterministicSignals.ambiguityBlocked, true);
  assert.equal(parsed.deterministicSignals.rapidfuzzBreakdown?.tokenSetRatio, 62.0);
  assert.equal(parsed.stage4ScoreBreakdown?.boundedAiAdvisoryPts, 14.1);
  assert.equal(parsed.competingLedgerConflict, true);
  assert.deepEqual(parsed.competingBankLineIds, ['bank-2', 'bank-3', 'bank-4']);
  assert.deepEqual(parsed.competingLedgerCandidates, ['led-1', 'led-9']);
  assert.equal(parsed.aiEvidence?.explanation, 'Descriptor matches parent merchant name.');
  assert.deepEqual(parsed.aiEvidence?.uncertaintyFlags, ['Date delta 9 days']);
});

test('missing evidence fields default safely to null/empty without fabricating AI text or model confidence', () => {
  const bareMatch = makeMatch({
    match_stage: 'stage_2_amount_date',
    status: 'needs_review',
    confidence_score: 74.0,
    evidence: {},
  });

  const parsed = parseMatchEvidence(bareMatch);
  assert.equal(parsed.backendConfidenceScore, 74.0);
  assert.equal(parsed.modelConfidenceScore, null);
  assert.equal(parsed.evidenceBackendConfidenceScore, null);
  assert.equal(parsed.deterministicSignals.dateDeltaDays, null);
  assert.equal(parsed.deterministicSignals.dateAnomaly, null);
  assert.equal(parsed.stage4ScoreBreakdown, null);
  assert.equal(parsed.competingLedgerConflict, false);
  assert.deepEqual(parsed.competingBankLineIds, []);
  assert.deepEqual(parsed.competingLedgerCandidates, []);
  assert.equal(parsed.aiEvidence, null);
});

test('RBAC restricts viewer from confirm/reject and restricts reviewer/viewer from pipeline runs', () => {
  const candidate = makeMatch({ status: 'needs_review' });

  assert.equal(canMutateMatchDecisions('viewer'), false);
  assert.equal(canMutateMatchDecisions('reviewer'), true);
  assert.equal(canMutateMatchDecisions('accountant'), true);
  assert.equal(canMutateMatchDecisions('owner'), true);

  assert.equal(canTriggerPipelineRuns('viewer'), false);
  assert.equal(canTriggerPipelineRuns('reviewer'), false);
  assert.equal(canTriggerPipelineRuns('accountant'), true);
  assert.equal(canTriggerPipelineRuns('owner'), true);

  const viewerActions = getAvailableMatchActions(candidate, 'viewer', true);
  assert.equal(viewerActions.rolePermitsDecision, false);
  assert.equal(viewerActions.canConfirm, false);
  assert.equal(viewerActions.canReject, false);

  const reviewerActions = getAvailableMatchActions(candidate, 'reviewer', true);
  assert.equal(reviewerActions.rolePermitsDecision, true);
  assert.equal(reviewerActions.canConfirm, true);
  assert.equal(reviewerActions.canReject, true);

  const unmatched = makeMatch({ status: 'unmatched', ledger_entry: null });
  const unmatchedActions = getAvailableMatchActions(unmatched, 'owner', true);
  assert.equal(unmatchedActions.canConfirm, false);
  assert.equal(unmatchedActions.canReject, false);
});

test('decision-reason validation enforces 3 trimmed characters on AI matches only when require_2fa_for_confirm is enabled', () => {
  const aiSuggested = makeMatch({ status: 'ai_suggested', match_stage: 'stage_4_ai' });
  const stage4Review = makeMatch({ status: 'needs_review', match_stage: 'stage_4_ai' });
  const deterministic = makeMatch({ status: 'needs_review', match_stage: 'stage_3_fuzzy' });

  // Enabled policy: whitespace-only or < 3 trimmed chars blocked for AI matches
  assert.equal(validateDecisionReason(aiSuggested, '   ', true).valid, false);
  assert.equal(validateDecisionReason(aiSuggested, ' ok ', true).valid, false);
  assert.equal(validateDecisionReason(stage4Review, 'a ', true).valid, false);
  const validAi = validateDecisionReason(aiSuggested, '  Verified invoice reference  ', true);
  assert.equal(validAi.valid, true);
  assert.equal(validAi.required, true);
  assert.equal(validAi.trimmed, 'Verified invoice reference');

  // Deterministic matches keep optional decision notes
  const detValid = validateDecisionReason(deterministic, '', true);
  assert.equal(detValid.required, false);
  assert.equal(detValid.valid, true);

  // Disabled policy: AI decision reason becomes optional
  const disabledPolicy = validateDecisionReason(aiSuggested, '', false);
  assert.equal(disabledPolicy.required, false);
  assert.equal(disabledPolicy.valid, true);
});

test('pagination and filter state produce exact FastAPI query parameters and local slices', () => {
  const params = toMatchQueryParams({
    activeTab: 'ai_suggested',
    stageFilter: 'stage_4_ai',
    minConfidenceInput: '82.5',
    searchQuery: '  acme  ',
    page: 2,
    pageSize: 25,
  });

  assert.deepEqual(params, {
    status: 'ai_suggested',
    stage: 'stage_4_ai',
    min_confidence: 82.5,
    q: 'acme',
    limit: 25,
    offset: 50,
  });

  // Invalid or out-of-range inputs are normalized safely
  const clamped = toMatchQueryParams({
    activeTab: 'all',
    stageFilter: 'all',
    minConfidenceInput: '150',
    searchQuery: '   ',
    page: -1,
    pageSize: 50,
  });
  assert.deepEqual(clamped, {
    min_confidence: 100,
    limit: 50,
    offset: 0,
  });

  const sampleList = Array.from({ length: 6 }, (_, i) =>
    makeMatch({ id: `m-${i}`, confidence_score: 90 - i })
  );
  assert.deepEqual(
    paginateMatchesLocally(sampleList, 1, 2).map((m) => m.id),
    ['m-2', 'm-3']
  );
});
