import React, { useEffect, useState } from 'react';
import { CheckCircle2, KeyRound, Lock, RotateCcw, Save, ShieldAlert } from 'lucide-react';
import { apiClient, type AuthSession } from '../services/apiClient';
import type { WorkspaceSettings } from '../types/reconciliation';

interface SettingsViewProps {
  settings: WorkspaceSettings;
  onSaveSettings: (updated: WorkspaceSettings) => Promise<void>;
  onResetSettings: () => void;
  session: AuthSession | null;
  onAuthChange: (session: AuthSession | null) => void;
  onSwitchWorkspace: (workspaceId: string) => void;
}

export const SettingsView: React.FC<SettingsViewProps> = ({
  settings,
  onSaveSettings,
  onResetSettings,
  session,
  onAuthChange,
  onSwitchWorkspace,
}) => {
  const [draft, setDraft] = useState<WorkspaceSettings>(settings);
  const [savedBanner, setSavedBanner] = useState<{ type: 'success' | 'error'; text: string } | null>(
    null
  );
  const [saving, setSaving] = useState(false);
  const [authMode, setAuthMode] = useState<'login' | 'register'>('login');
  const [authEmail, setAuthEmail] = useState('');
  const [authPassword, setAuthPassword] = useState('');
  const [authFullName, setAuthFullName] = useState('');
  const [authWorkspaceName, setAuthWorkspaceName] = useState('');
  const [authError, setAuthError] = useState<string | null>(null);
  const [authBusy, setAuthBusy] = useState(false);

  // Sync draft state whenever hydrated settings or active workspace changes.
  useEffect(() => {
    setDraft(settings);
  }, [settings]);

  const isLiveAuthenticated = apiClient.isLiveConfigured && session !== null;
  const canEditWorkspaceSettings =
    !isLiveAuthenticated || session?.role === 'owner' || session?.role === 'accountant';
  const hasMultipleWorkspaces = Boolean(session && session.workspaces.length > 1);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canEditWorkspaceSettings) return;
    setSaving(true);
    setSavedBanner(null);
    try {
      await onSaveSettings(draft);
      setSavedBanner({
        type: 'success',
        text: isLiveAuthenticated
          ? 'Workspace settings persisted to PostgreSQL via PUT /api/v1/settings.'
          : 'Workspace settings updated in preview memory (PostgreSQL persistence activates when connected to FastAPI).',
      });
    } catch (err) {
      setSavedBanner({
        type: 'error',
        text: err instanceof Error ? err.message : 'Unable to save settings.',
      });
    } finally {
      setSaving(false);
    }
  };

  const handleReset = () => {
    onResetSettings();
    setDraft(settings);
    setSavedBanner({ type: 'success', text: 'Draft reset to active configuration.' });
  };

  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    setAuthBusy(true);
    try {
      const nextSession =
        authMode === 'login'
          ? await apiClient.login(authEmail, authPassword)
          : await apiClient.register({
              email: authEmail,
              fullName: authFullName,
              password: authPassword,
              workspaceName: authWorkspaceName,
            });
      onAuthChange(nextSession);
      setAuthPassword('');
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : 'Authentication failed.');
    } finally {
      setAuthBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Backend Auth Session Panel */}
      <section className="rq-card-pad space-y-5">
        <div className="flex items-start justify-between gap-4 border-b border-[#D6C5A5]/10 pb-4">
          <div className="min-w-0">
            <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
              FastAPI &amp; PostgreSQL Session
            </h2>
            <p className="mt-1 text-xs text-[#A7A69E]">
              JWT Bearer authentication (held strictly in memory) for live PostgreSQL workspaces
            </p>
          </div>
          <KeyRound className="h-4 w-4 text-[#D6C5A5] shrink-0 mt-1" />
        </div>

        {!apiClient.isLiveConfigured ? (
          <div className="rounded-lg border border-[#D6C5A5]/20 bg-[#171817] p-4 text-xs leading-relaxed text-[#A7A69E]">
            Backend API is not configured in this AI Studio preview (
            <span className="font-mono text-[#F3EBDD]">VITE_API_BASE_URL</span> is unset). Follow{' '}
            <span className="font-mono text-[#F3EBDD]">docs/PHASE2_VS_CODE_RUNBOOK.md</span> after
            exporting to VS Code to authenticate against FastAPI + PostgreSQL.
          </div>
        ) : session ? (
          <div className="space-y-4">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-lg border border-[#4F8A6B]/40 bg-[#171817] p-4">
              <div className="text-xs min-w-0">
                <div className="font-medium text-[#F3EBDD]">
                  Signed in as {session.userFullName} ({session.userEmail})
                </div>
                <div className="mt-1 text-[#A7A69E]">
                  Workspace: <span className="text-[#D6C5A5]">{session.workspaceName}</span> · Role:{' '}
                  <span className="font-mono uppercase text-[#F3EBDD]">{session.role}</span>
                </div>
              </div>
              <button
                type="button"
                onClick={() => {
                  void apiClient.logout();
                  onAuthChange(null);
                }}
                className="rq-btn-outline-champagne w-full sm:w-auto text-[#F3EBDD]"
              >
                Sign Out
              </button>
            </div>

            {hasMultipleWorkspaces && (
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between rounded-lg border border-[#D6C5A5]/15 bg-[#171817] p-3.5">
                <label htmlFor="settings-ws-switch" className="text-xs text-[#A7A69E]">
                  Active Workspace Membership ({session.workspaces.length} available)
                </label>
                <select
                  id="settings-ws-switch"
                  value={session.workspaceId}
                  onChange={(e) => onSwitchWorkspace(e.target.value)}
                  className="rq-select w-full sm:w-auto sm:min-w-[260px]"
                >
                  {session.workspaces.map((ws) => (
                    <option key={ws.workspace_id} value={ws.workspace_id}>
                      {ws.workspace_name} — {ws.role}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
        ) : (
          <form onSubmit={handleAuthSubmit} className="space-y-4">
            <div className="inline-grid grid-cols-2 gap-1.5 rounded-lg bg-[#171817] p-1 w-full sm:w-auto">
              {(['login', 'register'] as const).map((mode) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => {
                    setAuthMode(mode);
                    setAuthError(null);
                  }}
                  className={`inline-flex h-9 items-center justify-center rounded-md px-3.5 text-xs font-medium transition-colors whitespace-nowrap ${
                    authMode === mode
                      ? 'bg-[#D6C5A5] text-[#171817]'
                      : 'text-[#A7A69E] hover:text-[#F3EBDD]'
                  }`}
                >
                  {mode === 'login' ? 'Sign In' : 'Create Workspace Account'}
                </button>
              ))}
            </div>

            {authError && (
              <div className="flex items-start gap-2.5 rounded-lg border border-[#B85C52]/40 bg-[#171817] p-3 text-xs text-[#B85C52] leading-relaxed">
                <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
                <span className="min-w-0 break-words">{authError}</span>
              </div>
            )}

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <input
                type="email"
                required
                value={authEmail}
                onChange={(e) => setAuthEmail(e.target.value)}
                placeholder="Email address"
                className="rq-input"
              />
              <input
                type="password"
                required
                minLength={8}
                value={authPassword}
                onChange={(e) => setAuthPassword(e.target.value)}
                placeholder="Password (min 8 chars)"
                className="rq-input"
              />
              {authMode === 'register' && (
                <>
                  <input
                    type="text"
                    required
                    value={authFullName}
                    onChange={(e) => setAuthFullName(e.target.value)}
                    placeholder="Full name"
                    className="rq-input"
                  />
                  <input
                    type="text"
                    required
                    value={authWorkspaceName}
                    onChange={(e) => setAuthWorkspaceName(e.target.value)}
                    placeholder="Workspace name"
                    className="rq-input"
                  />
                </>
              )}
            </div>

            <button
              type="submit"
              disabled={authBusy}
              className="rq-btn-primary w-full sm:w-auto"
            >
              {authBusy
                ? 'Authenticating...'
                : authMode === 'login'
                  ? 'Authenticate to Workspace'
                  : 'Register & Create Workspace'}
            </button>
          </form>
        )}
      </section>

      <form onSubmit={handleSubmit} className="space-y-6">
        {!canEditWorkspaceSettings && session && (
          <div className="flex items-start gap-2.5 rounded-xl border border-[#D6C5A5]/25 bg-[#242521] px-4 py-3 text-xs leading-relaxed text-[#D6C5A5]">
            <Lock className="h-4 w-4 shrink-0 mt-0.5" />
            <span>
              Your role (<span className="font-mono uppercase">{session.role}</span>) has read-only
              access to workspace settings. Only <span className="font-mono">owner</span> or{' '}
              <span className="font-mono">accountant</span> roles can update persisted settings.
            </span>
          </div>
        )}

        {savedBanner && (
          <div
            className={`flex items-start gap-2.5 rounded-xl border bg-[#242521] px-4 py-3 text-xs leading-relaxed ${
              savedBanner.type === 'error'
                ? 'border-[#B85C52]/45 text-[#B85C52]'
                : 'border-[#4F8A6B]/40 text-[#F3EBDD]'
            }`}
          >
            {savedBanner.type === 'error' ? (
              <ShieldAlert className="h-4 w-4 text-[#B85C52] shrink-0 mt-0.5" />
            ) : (
              <CheckCircle2 className="h-4 w-4 text-[#4F8A6B] shrink-0 mt-0.5" />
            )}
            <span className="min-w-0 break-words">{savedBanner.text}</span>
          </div>
        )}

        <section className="rq-card-pad space-y-5">
          <div className="border-b border-[#D6C5A5]/10 pb-4">
            <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
              Business &amp; Workspace Profile
            </h2>
            <p className="mt-1 text-xs text-[#A7A69E]">
              Tenant-scoped identity and base financial formatting rules
            </p>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="ws-name" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Workspace Name
              </label>
              <input
                id="ws-name"
                type="text"
                disabled={!canEditWorkspaceSettings}
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                className="rq-input disabled:opacity-60"
              />
            </div>

            <div>
              <label htmlFor="biz-name" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Legal / Business Name
              </label>
              <input
                id="biz-name"
                type="text"
                disabled={!canEditWorkspaceSettings}
                value={draft.business_name}
                onChange={(e) => setDraft({ ...draft, business_name: e.target.value })}
                className="rq-input disabled:opacity-60"
              />
            </div>

            <div>
              <label htmlFor="currency" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Workspace Currency (Single-Currency MVP · ISO 4217)
              </label>
              <select
                id="currency"
                disabled={!canEditWorkspaceSettings}
                value={draft.base_currency}
                onChange={(e) => setDraft({ ...draft, base_currency: e.target.value })}
                className="rq-select w-full font-mono disabled:opacity-60"
              >
                <option value="USD">USD ($)</option>
                <option value="EUR">EUR (€)</option>
                <option value="GBP">GBP (£)</option>
                <option value="INR">INR (₹)</option>
                <option value="CAD">CAD ($)</option>
              </select>
              <p className="mt-1.5 text-[11px] leading-relaxed text-[#A7A69E]">
                All imported bank and ledger amounts in a workspace are reconciled in this single base currency (no FX conversion).
              </p>
            </div>

            <div>
              <label htmlFor="date-fmt" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Date Display Format
              </label>
              <select
                id="date-fmt"
                disabled={!canEditWorkspaceSettings}
                value={draft.date_format}
                onChange={(e) => setDraft({ ...draft, date_format: e.target.value })}
                className="rq-select w-full font-mono disabled:opacity-60"
              >
                <option value="YYYY-MM-DD">YYYY-MM-DD</option>
                <option value="DD/MM/YYYY">DD/MM/YYYY</option>
                <option value="MM/DD/YYYY">MM/DD/YYYY</option>
              </select>
            </div>
          </div>
        </section>

        <section className="rq-card-pad space-y-5">
          <div className="border-b border-[#D6C5A5]/10 pb-4">
            <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
              Matching Engine Preferences
            </h2>
            <p className="mt-1 text-xs text-[#A7A69E]">
              Deterministic Stage 1–3 tolerances and Stage 4 AI advisory confidence thresholds
            </p>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div>
              <label htmlFor="date-win" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Date Window (± Days)
              </label>
              <input
                id="date-win"
                type="number"
                min={0}
                max={30}
                disabled={!canEditWorkspaceSettings}
                value={draft.date_window_days}
                onChange={(e) =>
                  setDraft({ ...draft, date_window_days: Number(e.target.value) || 0 })
                }
                className="rq-input font-mono tabular-nums disabled:opacity-60"
              />
            </div>

            <div>
              <label htmlFor="fuzzy-min" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Review Fuzzy Threshold (%)
              </label>
              <input
                id="fuzzy-min"
                type="number"
                step="0.01"
                min={50}
                max={99}
                disabled={!canEditWorkspaceSettings}
                value={draft.fuzzy_threshold}
                onChange={(e) =>
                  setDraft({ ...draft, fuzzy_threshold: Number(e.target.value) || 82 })
                }
                className="rq-input font-mono tabular-nums disabled:opacity-60"
              />
            </div>

            <div>
              <label htmlFor="auto-min" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Auto-Match Threshold (%)
              </label>
              <input
                id="auto-min"
                type="number"
                step="0.01"
                min={70}
                max={100}
                disabled={!canEditWorkspaceSettings}
                value={draft.auto_match_threshold}
                onChange={(e) =>
                  setDraft({ ...draft, auto_match_threshold: Number(e.target.value) || 92 })
                }
                className="rq-input font-mono tabular-nums disabled:opacity-60"
              />
            </div>

            <div>
              <label htmlFor="ambig-gap" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Ambiguity Gap Threshold (pts)
              </label>
              <input
                id="ambig-gap"
                type="number"
                step="0.01"
                min={1}
                max={50}
                disabled={!canEditWorkspaceSettings}
                value={draft.ambiguity_gap_threshold ?? 10}
                onChange={(e) =>
                  setDraft({ ...draft, ambiguity_gap_threshold: Number(e.target.value) || 10 })
                }
                className="rq-input font-mono tabular-nums disabled:opacity-60"
              />
            </div>

            <div>
              <label htmlFor="ai-suggested-min" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Stage 4 AI Suggested Threshold (%)
              </label>
              <input
                id="ai-suggested-min"
                type="number"
                step="0.01"
                min={60}
                max={99}
                disabled={!canEditWorkspaceSettings}
                value={draft.ai_suggested_threshold ?? 85}
                onChange={(e) =>
                  setDraft({ ...draft, ai_suggested_threshold: Number(e.target.value) || 85 })
                }
                className="rq-input font-mono tabular-nums disabled:opacity-60"
              />
            </div>

            <div>
              <label htmlFor="ai-review-min" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Stage 4 AI Review Threshold (%)
              </label>
              <input
                id="ai-review-min"
                type="number"
                step="0.01"
                min={30}
                max={95}
                disabled={!canEditWorkspaceSettings}
                value={draft.ai_review_threshold ?? 60}
                onChange={(e) =>
                  setDraft({ ...draft, ai_review_threshold: Number(e.target.value) || 60 })
                }
                className="rq-input font-mono tabular-nums disabled:opacity-60"
              />
            </div>
          </div>
        </section>

        <section className="rq-card-pad space-y-5">
          <div className="border-b border-[#D6C5A5]/10 pb-4">
            <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
              Operator Identity &amp; Decision Reason Policy
            </h2>
            <p className="mt-1 text-xs text-[#A7A69E]">
              Authenticated account attribution and mandatory audit-reason safeguards for AI decisions
            </p>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="user-name" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Accountant / Operator Name
              </label>
              <input
                id="user-name"
                type="text"
                disabled={isLiveAuthenticated}
                value={draft.user_full_name}
                onChange={(e) => setDraft({ ...draft, user_full_name: e.target.value })}
                className="rq-input disabled:opacity-60"
              />
            </div>

            <div>
              <label htmlFor="user-email" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                Operator Email
              </label>
              <input
                id="user-email"
                type="email"
                disabled={isLiveAuthenticated}
                value={draft.user_email}
                onChange={(e) => setDraft({ ...draft, user_email: e.target.value })}
                className="rq-input disabled:opacity-60"
              />
            </div>
          </div>

          <div className="space-y-1.5 pt-1">
            <label className="flex items-start sm:items-center gap-3 cursor-pointer">
              <input
                type="checkbox"
                disabled={!canEditWorkspaceSettings}
                checked={draft.require_2fa_for_confirm}
                onChange={(e) =>
                  setDraft({ ...draft, require_2fa_for_confirm: e.target.checked })
                }
                className="mt-0.5 sm:mt-0 h-4 w-4 shrink-0 accent-[#D6C5A5] disabled:opacity-60"
              />
              <span className="text-xs leading-relaxed text-[#F3EBDD]">
                Require written decision reason (minimum 3 characters) when confirming or rejecting
                AI-suggested or Stage 4 AI matches
              </span>
            </label>
            <p className="pl-7 text-[11px] leading-relaxed text-[#A7A69E]">
              Persisted as <span className="font-mono text-[#D6C5A5]">require_2fa_for_confirm</span>{' '}
              for API compatibility. Enforces written decision documentation on AI match actions and
              does not implement two-factor authentication.
            </p>
          </div>
        </section>

        <div className="flex flex-col-reverse sm:flex-row sm:items-center sm:justify-end gap-3">
          <button
            type="button"
            disabled={!canEditWorkspaceSettings || saving}
            onClick={handleReset}
            className="rq-btn-secondary w-full sm:w-auto text-[#A7A69E] hover:text-[#F3EBDD] disabled:opacity-45"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            <span>Reset</span>
          </button>

          <button
            type="submit"
            disabled={!canEditWorkspaceSettings || saving}
            className="rq-btn-primary w-full sm:w-auto px-5 disabled:opacity-45"
          >
            <Save className="h-3.5 w-3.5" />
            <span>{saving ? 'Saving...' : 'Save Preferences'}</span>
          </button>
        </div>
      </form>
    </div>
  );
};
