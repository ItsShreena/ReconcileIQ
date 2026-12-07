import type {
  MatchQueryParams,
  MatchRecord,
  MatchStage,
  MatchStatus,
  WorkspaceRole,
} from '../types/reconciliation';

export type MatchFilterTab = 'all' | MatchStatus;
export type MatchStageFilter = 'all' | MatchStage;

export interface MatchFilterOption {
  id: MatchFilterTab;
  label: string;
}

export const MATCH_FILTER_TABS: MatchFilterOption[] = [
  { id: 'all', label: 'All Matches' },
  { id: 'auto_matched', label: 'Auto-Matched' },
  { id: 'needs_review', label: 'Needs Review' },
  { id: 'unmatched', label: 'Unmatched' },
  { id: 'confirmed', label: 'Manually Confirmed' },
  { id: 'ai_suggested', label: 'AI Suggested' },
  { id: 'rejected', label: 'Rejected' },
];

export const MATCH_STAGE_OPTIONS: { id: MatchStageFilter; label: string }[] = [
  { id: 'all', label: 'All Stages' },
  { id: 'stage_1_exact', label: 'Stage 1 · Exact ID' },
  { id: 'stage_2_amount_date', label: 'Stage 2 · Amount & Date' },
  { id: 'stage_3_fuzzy', label: 'Stage 3 · Fuzzy Match' },
  { id: 'stage_4_ai', label: 'Stage 4 · Gemini Advisory' },
  { id: 'manual', label: 'Manual Link' },
];

export const DEFAULT_MATCH_PAGE_SIZE = 25;
export const MIN_DECISION_REASON_LENGTH = 3;

export interface MatchQueueQueryState {
  activeTab: MatchFilterTab;
  stageFilter: MatchStageFilter;
  minConfidenceInput: string;
  searchQuery: string;
  page: number;
  pageSize: number;
}

export function parseMinConfidence(raw: string): number | undefined {
  const trimmed = raw.trim();
  if (!trimmed) return undefined;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) return undefined;
  return Math.min(100, Math.max(0, parsed));
}

export function toMatchQueryParams(state: MatchQueueQueryState): MatchQueryParams {
  const safePage = Math.max(0, Math.floor(state.page));
  const safeLimit = Math.min(500, Math.max(1, Math.floor(state.pageSize)));
  const minConfidence = parseMinConfidence(state.minConfidenceInput);
  const q = state.searchQuery.trim();

  return {
    ...(state.activeTab !== 'all' ? { status: state.activeTab } : {}),
    ...(state.stageFilter !== 'all' ? { stage: state.stageFilter } : {}),
    ...(minConfidence !== undefined ? { min_confidence: minConfidence } : {}),
    ...(q ? { q: q.slice(0, 120) } : {}),
    limit: safeLimit,
    offset: safePage * safeLimit,
  };
}

export function filterMatchesLocally(
  matches: MatchRecord[],
  state: Omit<MatchQueueQueryState, 'page' | 'pageSize'>
): MatchRecord[] {
  const minConfidence = parseMinConfidence(state.minConfidenceInput);
  const q = state.searchQuery.trim().toLowerCase();

  return matches.filter((m) => {
    if (state.activeTab !== 'all' && m.status !== state.activeTab) return false;
    if (state.stageFilter !== 'all' && m.match_stage !== state.stageFilter) return false;
    if (minConfidence !== undefined && Number(m.confidence_score) < minConfidence) return false;
    if (!q) return true;

    const candidates = [
      m.bank_line.description_raw,
      m.bank_line.reference_number,
      m.bank_line.external_tx_id,
      m.ledger_entry?.counterparty_name,
      m.ledger_entry?.invoice_reference,
      m.ledger_entry?.entry_identifier,
    ];
    return candidates.some((field) => Boolean(field && field.toLowerCase().includes(q)));
  });
}

export function paginateMatchesLocally(
  matches: MatchRecord[],
  page: number,
  pageSize: number
): MatchRecord[] {
  const safePage = Math.max(0, Math.floor(page));
  const safeLimit = Math.min(500, Math.max(1, Math.floor(pageSize)));
  const start = safePage * safeLimit;
  return matches.slice(start, start + safeLimit);
}

export function canMutateMatchDecisions(role: WorkspaceRole | null): boolean {
  if (role === null) return false;
  return role === 'owner' || role === 'accountant' || role === 'reviewer';
}

export function canTriggerPipelineRuns(role: WorkspaceRole | null): boolean {
  if (role === null) return false;
  return role === 'owner' || role === 'accountant';
}

export function isStage4OrAiSuggestedMatch(match: Pick<MatchRecord, 'match_stage' | 'status'>): boolean {
  return match.status === 'ai_suggested' || match.match_stage === 'stage_4_ai';
}

export function requiresWrittenDecisionReason(
  match: Pick<MatchRecord, 'match_stage' | 'status'>,
  requireDecisionReasonPolicy: boolean
): boolean {
  return requireDecisionReasonPolicy && isStage4OrAiSuggestedMatch(match);
}

export interface DecisionReasonValidation {
  required: boolean;
  valid: boolean;
  trimmed: string;
  error: string | null;
}

export function validateDecisionReason(
  match: Pick<MatchRecord, 'match_stage' | 'status'>,
  reason: string,
  requireDecisionReasonPolicy: boolean
): DecisionReasonValidation {
  const required = requiresWrittenDecisionReason(match, requireDecisionReasonPolicy);
  const trimmed = reason.trim();
  if (required && trimmed.length < MIN_DECISION_REASON_LENGTH) {
    return {
      required: true,
      valid: false,
      trimmed,
      error: `Workspace policy requires at least ${MIN_DECISION_REASON_LENGTH} non-whitespace characters when confirming or rejecting an AI-suggested or Stage 4 AI match.`,
    };
  }
  return {
    required,
    valid: true,
    trimmed,
    error: null,
  };
}

export interface AvailableMatchActions {
  rolePermitsDecision: boolean;
  canConfirm: boolean;
  canReject: boolean;
  disabledReason: string | null;
}

export function getAvailableMatchActions(
  match: Pick<MatchRecord, 'status' | 'ledger_entry'>,
  role: WorkspaceRole | null,
  isLiveAuthenticated: boolean
): AvailableMatchActions {
  if (isLiveAuthenticated && !canMutateMatchDecisions(role)) {
    return {
      rolePermitsDecision: false,
      canConfirm: false,
      canReject: false,
      disabledReason:
        'Viewer role has read-only permissions. Confirming or rejecting matches requires Owner, Accountant, or Reviewer role.',
    };
  }

  if (!match.ledger_entry) {
    return {
      rolePermitsDecision: true,
      canConfirm: false,
      canReject: false,
      disabledReason:
        'Unmatched bank transactions without a ledger candidate cannot be confirmed or rejected.',
    };
  }

  if (match.status === 'rejected') {
    return {
      rolePermitsDecision: true,
      canConfirm: false,
      canReject: false,
      disabledReason:
        'Rejected candidates remain archived for audit inspection and cannot be re-confirmed directly.',
    };
  }

  if (match.status === 'confirmed') {
    return {
      rolePermitsDecision: true,
      canConfirm: false,
      canReject: true,
      disabledReason:
        'Already confirmed. Rejecting this match will release both records back to unmatched.',
    };
  }

  return {
    rolePermitsDecision: true,
    canConfirm: true,
    canReject: true,
    disabledReason: null,
  };
}

export interface Stage4ScoreBreakdown {
  amountAndDirectionPts: number | null;
  dateProximityPts: number | null;
  deterministicTextPts: number | null;
  accountStreamPts: number | null;
  boundedAiAdvisoryPts: number | null;
  ambiguityOrUncertaintyCapped: boolean;
  competingLedgerConflictCapped: boolean;
}

export interface RapidFuzzBreakdown {
  tokenSortRatio: number | null;
  tokenSetRatio: number | null;
  wRatio: number | null;
}

export interface ParsedAIStageEvidence {
  modelIdentifier: string | null;
  promptVersion: string | null;
  selectedCandidateId: string | null;
  explanation: string | null;
  supportingEvidence: string[];
  uncertaintyFlags: string[];
  advisoryOnly: boolean;
  humanConfirmationRequired: boolean;
}

export interface ParsedMatchEvidence {
  backendConfidenceScore: number;
  evidenceBackendConfidenceScore: number | null;
  modelConfidenceScore: number | null;
  matchingStage: MatchStage;
  humanDecision: {
    status: MatchStatus;
    decisionReason: string | null;
    reviewedAt: string | null;
  };
  deterministicSignals: {
    amountExactMatch: boolean | null;
    signedAmount: string | null;
    direction: string | null;
    dateDeltaDays: number | null;
    dateWindowDays: number | null;
    dateAnomaly: boolean | null;
    identifierMatchType: string | null;
    exactNormalizedCounterparty: boolean | null;
    accountStreamMatched: boolean | null;
    rapidfuzzScore: number | null;
    referenceFuzzyScore: number | null;
    rapidfuzzBreakdown: RapidFuzzBreakdown | null;
    ambiguityGap: number | null;
    ambiguityBlocked: boolean | null;
    fuzzyBackend: string | null;
    manualLink: boolean;
    amountDelta: string | null;
    directionMatch: boolean | null;
    unmatchedReason: string | null;
  };
  stage4ScoreBreakdown: Stage4ScoreBreakdown | null;
  competingLedgerConflict: boolean;
  competingBankLineIds: string[];
  competingLedgerCandidates: string[];
  aiEvidence: ParsedAIStageEvidence | null;
}

function asFiniteNumber(value: unknown): number | null {
  if (value === null || value === undefined || typeof value === 'boolean') return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

function asBooleanOrNull(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null;
}

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function asUniqueStringArray(...sources: unknown[]): string[] {
  const seen = new Set<string>();
  for (const src of sources) {
    if (!Array.isArray(src)) continue;
    for (const item of src) {
      if (typeof item === 'string' && item.trim()) {
        seen.add(item.trim());
      }
    }
  }
  return Array.from(seen);
}

export function parseMatchEvidence(match: MatchRecord): ParsedMatchEvidence {
  const raw =
    match.evidence && typeof match.evidence === 'object' && !Array.isArray(match.evidence)
      ? (match.evidence as Record<string, unknown>)
      : {};

  const backendConfidenceScore = Number(match.confidence_score);
  const evidenceBackendConfidenceScore = asFiniteNumber(raw.backend_confidence_score);
  const modelConfidenceScore = asFiniteNumber(raw.model_confidence_score);

  const rawRfBreakdown =
    raw.rapidfuzz_breakdown &&
    typeof raw.rapidfuzz_breakdown === 'object' &&
    !Array.isArray(raw.rapidfuzz_breakdown)
      ? (raw.rapidfuzz_breakdown as Record<string, unknown>)
      : null;

  const rapidfuzzBreakdown: RapidFuzzBreakdown | null = rawRfBreakdown
    ? {
        tokenSortRatio: asFiniteNumber(rawRfBreakdown.token_sort_ratio),
        tokenSetRatio: asFiniteNumber(rawRfBreakdown.token_set_ratio),
        wRatio: asFiniteNumber(rawRfBreakdown.wratio),
      }
    : null;

  const rawStage4Breakdown =
    raw.backend_score_breakdown &&
    typeof raw.backend_score_breakdown === 'object' &&
    !Array.isArray(raw.backend_score_breakdown)
      ? (raw.backend_score_breakdown as Record<string, unknown>)
      : null;

  const stage4ScoreBreakdown: Stage4ScoreBreakdown | null = rawStage4Breakdown
    ? {
        amountAndDirectionPts: asFiniteNumber(rawStage4Breakdown.amount_and_direction_pts),
        dateProximityPts: asFiniteNumber(rawStage4Breakdown.date_proximity_pts),
        deterministicTextPts: asFiniteNumber(rawStage4Breakdown.deterministic_text_pts),
        accountStreamPts: asFiniteNumber(rawStage4Breakdown.account_stream_pts),
        boundedAiAdvisoryPts: asFiniteNumber(rawStage4Breakdown.bounded_ai_advisory_pts),
        ambiguityOrUncertaintyCapped: Boolean(
          rawStage4Breakdown.ambiguity_or_uncertainty_capped
        ),
        competingLedgerConflictCapped: Boolean(
          rawStage4Breakdown.competing_ledger_conflict_capped
        ),
      }
    : null;

  const competingBankLineIds = asUniqueStringArray(
    raw.competing_bank_line_ids,
    raw.competing_bank_candidates
  );
  const competingLedgerCandidates = asUniqueStringArray(
    raw.competing_ledger_candidates,
    raw.candidate_ids_supplied
  );
  const competingLedgerConflict =
    Boolean(raw.competing_ledger_conflict) ||
    Boolean(raw.ambiguity_blocked) ||
    competingBankLineIds.length > 0;

  const explanation = asNonEmptyString(raw.ai_explanation);
  const supportingEvidence = asUniqueStringArray(raw.ai_supporting_evidence);
  const uncertaintyFlags = asUniqueStringArray(raw.ai_uncertainty_flags);
  const modelIdentifier = asNonEmptyString(raw.model_identifier);
  const promptVersion = asNonEmptyString(raw.prompt_version);
  const selectedCandidateId = asNonEmptyString(raw.ai_selected_candidate_id);

  const hasAiPayload =
    match.match_stage === 'stage_4_ai' ||
    match.status === 'ai_suggested' ||
    explanation !== null ||
    supportingEvidence.length > 0 ||
    uncertaintyFlags.length > 0 ||
    modelIdentifier !== null ||
    modelConfidenceScore !== null;

  const aiEvidence: ParsedAIStageEvidence | null = hasAiPayload
    ? {
        modelIdentifier,
        promptVersion,
        selectedCandidateId,
        explanation,
        supportingEvidence,
        uncertaintyFlags,
        advisoryOnly: raw.advisory_only !== false,
        humanConfirmationRequired: raw.human_confirmation_required !== false,
      }
    : null;

  return {
    backendConfidenceScore: Number.isFinite(backendConfidenceScore) ? backendConfidenceScore : 0,
    evidenceBackendConfidenceScore,
    modelConfidenceScore,
    matchingStage: match.match_stage,
    humanDecision: {
      status: match.status,
      decisionReason: asNonEmptyString(match.decision_reason),
      reviewedAt: match.reviewed_at,
    },
    deterministicSignals: {
      amountExactMatch: asBooleanOrNull(raw.amount_exact_match),
      signedAmount: asNonEmptyString(raw.signed_amount),
      direction: asNonEmptyString(raw.direction),
      dateDeltaDays: asFiniteNumber(raw.date_delta_days),
      dateWindowDays: asFiniteNumber(raw.date_window_days),
      dateAnomaly: asBooleanOrNull(raw.date_anomaly),
      identifierMatchType: asNonEmptyString(raw.identifier_match_type),
      exactNormalizedCounterparty: asBooleanOrNull(raw.exact_normalized_counterparty),
      accountStreamMatched: asBooleanOrNull(raw.account_stream_matched),
      rapidfuzzScore: asFiniteNumber(raw.rapidfuzz_score),
      referenceFuzzyScore: asFiniteNumber(raw.reference_fuzzy_score),
      rapidfuzzBreakdown,
      ambiguityGap: asFiniteNumber(raw.ambiguity_gap),
      ambiguityBlocked: asBooleanOrNull(raw.ambiguity_blocked),
      fuzzyBackend: asNonEmptyString(raw.fuzzy_backend),
      manualLink: Boolean(raw.manual_link),
      amountDelta: asNonEmptyString(raw.amount_delta),
      directionMatch: asBooleanOrNull(raw.direction_match),
      unmatchedReason: asNonEmptyString(raw.reason),
    },
    stage4ScoreBreakdown,
    competingLedgerConflict,
    competingBankLineIds,
    competingLedgerCandidates,
    aiEvidence,
  };
}

export function formatMatchStatusLabel(status: MatchStatus): string {
  switch (status) {
    case 'auto_matched':
      return 'Auto-Matched';
    case 'needs_review':
      return 'Needs Review';
    case 'ai_suggested':
      return 'AI Suggested';
    case 'confirmed':
      return 'Manually Confirmed';
    case 'rejected':
      return 'Rejected';
    case 'unmatched':
      return 'Unmatched';
  }
}

export function formatMatchStageLabel(stage: MatchStage): string {
  switch (stage) {
    case 'stage_1_exact':
      return 'Stage 1 · Exact ID';
    case 'stage_2_amount_date':
      return 'Stage 2 · Amount & Date';
    case 'stage_3_fuzzy':
      return 'Stage 3 · Fuzzy';
    case 'stage_4_ai':
      return 'Stage 4 · AI Advisory';
    case 'manual':
      return 'Manual Link';
  }
}
