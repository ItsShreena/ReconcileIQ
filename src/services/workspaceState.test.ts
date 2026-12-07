import assert from 'node:assert/strict';
import test from 'node:test';
import type { AuthSession } from './apiClient.ts';
import {
  EMPTY_SUMMARY,
  INITIAL_SETTINGS,
  seedWorkspaceSettings,
  shouldCommitHydration,
} from './workspaceState.ts';

test('seedWorkspaceSettings derives workspace-scoped metadata without leaking prior workspace settings', () => {
  const session: AuthSession = {
    accessToken: 't1',
    refreshToken: 'r1',
    userId: 'u1',
    userEmail: 'controller@acme.test',
    userFullName: 'Taylor Reed',
    workspaceId: 'ws-eu',
    workspaceName: 'EU Treasury',
    businessName: 'Acme Europe',
    role: 'accountant',
    workspaces: [
      {
        workspace_id: 'ws-eu',
        workspace_name: 'EU Treasury',
        business_name: 'Acme Europe',
        role: 'accountant',
      },
    ],
  };

  const seeded = seedWorkspaceSettings(session);
  assert.equal(seeded.workspace_id, 'ws-eu');
  assert.equal(seeded.name, 'EU Treasury');
  assert.equal(seeded.business_name, 'Acme Europe');
  assert.equal(seeded.user_full_name, 'Taylor Reed');
  assert.equal(seeded.user_email, 'controller@acme.test');
  assert.equal(seeded.require_2fa_for_confirm, INITIAL_SETTINGS.require_2fa_for_confirm);
  assert.equal(EMPTY_SUMMARY.total_bank_transactions, 0);
});

test('shouldCommitHydration rejects stale responses from superseded sequence numbers or previous workspaces', () => {
  // Active request matches sequence and workspace
  assert.equal(
    shouldCommitHydration({
      requestSeq: 4,
      currentSeq: 4,
      targetWorkspaceId: 'ws-2',
      activeWorkspaceId: 'ws-2',
    }),
    true
  );

  // Stale request from ws-1 resolves after user switched to ws-2
  assert.equal(
    shouldCommitHydration({
      requestSeq: 3,
      currentSeq: 4,
      targetWorkspaceId: 'ws-1',
      activeWorkspaceId: 'ws-2',
    }),
    false
  );

  // Request cancelled/invalidated on sign-out
  assert.equal(
    shouldCommitHydration({
      requestSeq: 4,
      currentSeq: 5,
      targetWorkspaceId: 'ws-2',
      activeWorkspaceId: null,
    }),
    false
  );
});
