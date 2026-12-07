import type { AuthSession } from './apiClient';
import { createEmptySummary } from './reportingViewModel';
import type { ReconciliationSummary, WorkspaceSettings } from '../types/reconciliation';

export const INITIAL_SETTINGS: WorkspaceSettings = {
  workspace_id: 'phase-2-workspace-preview',
  name: 'Primary Operations',
  business_name: 'ReconcileIQ Workspace',
  base_currency: 'USD',
  date_format: 'YYYY-MM-DD',
  date_window_days: 5,
  fuzzy_threshold: 82,
  auto_match_threshold: 92,
  ambiguity_gap_threshold: 10,
  ai_suggested_threshold: 85,
  ai_review_threshold: 60,
  user_full_name: 'Workspace Accountant',
  user_email: 'accountant@workspace.local',
  require_2fa_for_confirm: true,
};

export const EMPTY_SUMMARY: ReconciliationSummary = createEmptySummary();

export function seedWorkspaceSettings(session: AuthSession): WorkspaceSettings {
  return {
    ...INITIAL_SETTINGS,
    workspace_id: session.workspaceId,
    name: session.workspaceName,
    business_name: session.businessName,
    user_full_name: session.userFullName,
    user_email: session.userEmail,
  };
}

export function shouldCommitHydration(params: {
  requestSeq: number;
  currentSeq: number;
  targetWorkspaceId: string | null;
  activeWorkspaceId: string | null;
}): boolean {
  return (
    params.requestSeq === params.currentSeq &&
    params.targetWorkspaceId === params.activeWorkspaceId
  );
}
