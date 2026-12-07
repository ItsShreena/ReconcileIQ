import React, { useState } from 'react';
import { ArrowLeft, ArrowRight, KeyRound, ShieldAlert, ShieldCheck } from 'lucide-react';
import { apiClient, type AuthSession } from '../services/apiClient';
import type { AppRoute } from '../services/routing';

interface AuthViewProps {
  mode: 'login' | 'register';
  redirectNotice: string | null;
  onNavigate: (route: AppRoute) => void;
  onAuthSuccess: (session: AuthSession) => void;
}

export const AuthView: React.FC<AuthViewProps> = ({
  mode,
  redirectNotice,
  onNavigate,
  onAuthSuccess,
}) => {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [workspaceName, setWorkspaceName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const isLiveConfigured = apiClient.isLiveConfigured;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!isLiveConfigured) return;

    setError(null);
    setBusy(true);
    try {
      const nextSession =
        mode === 'login'
          ? await apiClient.login(email, password)
          : await apiClient.register({
              email,
              fullName,
              password,
              workspaceName,
            });
      onAuthSuccess(nextSession);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Authentication failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen bg-[#171817] text-[#F3EBDD] flex flex-col">
      {/* Minimal Header aligned with public container */}
      <header className="border-b border-[#D6C5A5]/12">
        <div className="rq-public-container flex h-[72px] items-center justify-between gap-6">
          <button
            type="button"
            onClick={() => onNavigate('/')}
            className="font-display text-2xl font-semibold tracking-tight text-[#F3EBDD] whitespace-nowrap shrink-0"
          >
            Reconcile<span className="text-[#D6C5A5]">IQ</span>
          </button>

          <button
            type="button"
            onClick={() => onNavigate('/')}
            className="inline-flex h-9 items-center gap-2 text-xs font-medium text-[#A7A69E] hover:text-[#F3EBDD] transition-colors whitespace-nowrap shrink-0"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Back to Home</span>
          </button>
        </div>
      </header>

      {/* Main Auth Panel */}
      <main className="flex-1 flex items-center justify-center px-6 py-12">
        <div className="w-full max-w-md space-y-6">
          <div className="space-y-2 text-center">
            <h1 className="font-display text-3xl font-semibold tracking-tight text-[#F3EBDD] [text-wrap:balance]">
              {mode === 'login' ? 'Sign in to your workspace' : 'Create a ReconcileIQ workspace'}
            </h1>
            <p className="text-xs leading-relaxed text-[#A7A69E]">
              {mode === 'login'
                ? 'Authenticate with your FastAPI workspace credentials (JWT held strictly in memory).'
                : 'Provision a new tenant workspace and owner role backed by PostgreSQL.'}
            </p>
          </div>

          {redirectNotice && (
            <div className="flex items-start gap-2.5 rounded-xl border border-[#D6C5A5]/30 bg-[#242521] p-3.5 text-xs text-[#D6C5A5] leading-relaxed">
              <KeyRound className="h-4 w-4 shrink-0 mt-0.5" />
              <span className="min-w-0 break-words">{redirectNotice}</span>
            </div>
          )}

          <section className="rq-card-pad space-y-5">
            {/* Mode Switcher Tabs synced to /login and /register */}
            <div className="grid grid-cols-2 gap-1.5 rounded-lg bg-[#171817] p-1">
              <button
                type="button"
                onClick={() => {
                  setError(null);
                  onNavigate('/login');
                }}
                className={`inline-flex h-9 items-center justify-center rounded-md px-3 text-xs font-medium transition-colors whitespace-nowrap ${
                  mode === 'login'
                    ? 'bg-[#D6C5A5] text-[#171817]'
                    : 'text-[#A7A69E] hover:text-[#F3EBDD]'
                }`}
              >
                Sign In
              </button>
              <button
                type="button"
                onClick={() => {
                  setError(null);
                  onNavigate('/register');
                }}
                className={`inline-flex h-9 items-center justify-center rounded-md px-3 text-xs font-medium transition-colors whitespace-nowrap ${
                  mode === 'register'
                    ? 'bg-[#D6C5A5] text-[#171817]'
                    : 'text-[#A7A69E] hover:text-[#F3EBDD]'
                }`}
              >
                Register
              </button>
            </div>

            {!isLiveConfigured ? (
              <div className="space-y-4">
                <div className="rounded-lg border border-[#A45F3C]/40 bg-[#171817] p-4 space-y-2">
                  <div className="flex items-center gap-2 text-xs font-semibold text-[#D6C5A5]">
                    <ShieldAlert className="h-4 w-4 shrink-0 text-[#A45F3C]" />
                    <span>Backend Authentication Unavailable in Preview Mode</span>
                  </div>
                  <p className="text-xs leading-relaxed text-[#A7A69E]">
                    This AI Studio preview runs without FastAPI, PostgreSQL, Redis, or JWT secrets (
                    <span className="font-mono text-[#F3EBDD]">VITE_API_BASE_URL</span> is unset).
                    Real sign-in and workspace registration activate when connected to the backend
                    per <span className="font-mono text-[#F3EBDD]">docs/PHASE2_VS_CODE_RUNBOOK.md</span>.
                  </p>
                </div>

                <button
                  type="button"
                  onClick={() => onNavigate('/app')}
                  className="rq-btn-primary w-full"
                >
                  <span>Open Dashboard Preview</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </button>

                <p className="text-center text-[11px] text-[#A7A69E]">
                  Opens the empty workspace shell with zero fabricated accounts or transactions.
                </p>
              </div>
            ) : (
              <form onSubmit={handleSubmit} className="space-y-4">
                {error && (
                  <div className="flex items-start gap-2.5 rounded-lg border border-[#B85C52]/45 bg-[#171817] p-3 text-xs text-[#B85C52] leading-relaxed">
                    <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
                    <span className="min-w-0 break-words">{error}</span>
                  </div>
                )}

                <div className="space-y-3.5">
                  {mode === 'register' && (
                    <>
                      <div>
                        <label htmlFor="auth-fullname" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                          Full Name
                        </label>
                        <input
                          id="auth-fullname"
                          type="text"
                          required
                          value={fullName}
                          onChange={(e) => setFullName(e.target.value)}
                          placeholder="Jordan Rivera"
                          className="rq-input"
                        />
                      </div>
                      <div>
                        <label htmlFor="auth-workspace" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                          Workspace Name
                        </label>
                        <input
                          id="auth-workspace"
                          type="text"
                          required
                          value={workspaceName}
                          onChange={(e) => setWorkspaceName(e.target.value)}
                          placeholder="Northstar Accounting"
                          className="rq-input"
                        />
                      </div>
                    </>
                  )}

                  <div>
                    <label htmlFor="auth-email" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                      Work Email
                    </label>
                    <input
                      id="auth-email"
                      type="email"
                      required
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      placeholder="accountant@company.com"
                      className="rq-input"
                    />
                  </div>

                  <div>
                    <label htmlFor="auth-password" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
                      Password
                    </label>
                    <input
                      id="auth-password"
                      type="password"
                      required
                      minLength={8}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="Minimum 8 characters"
                      className="rq-input"
                    />
                  </div>
                </div>

                <button
                  type="submit"
                  disabled={busy}
                  className="rq-btn-primary w-full"
                >
                  {busy
                    ? 'Authenticating...'
                    : mode === 'login'
                      ? 'Sign In to Workspace'
                      : 'Register & Provision Workspace'}
                </button>

                <div className="flex items-start gap-2 pt-1 text-[11px] leading-relaxed text-[#A7A69E]">
                  <ShieldCheck className="h-3.5 w-3.5 shrink-0 mt-0.5 text-[#4F8A6B]" />
                  <span>JWT Bearer tokens stay in memory and are never written to localStorage.</span>
                </div>
              </form>
            )}
          </section>
        </div>
      </main>
    </div>
  );
};
