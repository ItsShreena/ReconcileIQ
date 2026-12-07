import { useCallback, useEffect, useRef, useState } from 'react';
import { BlueprintModal } from './components/BlueprintModal';
import { Sidebar } from './components/layout/Sidebar';
import { TopHeader } from './components/layout/TopHeader';
import { apiClient, type AuthSession } from './services/apiClient';
import {
  type AppRoute,
  computeRouteGuard,
  getBrowserWindow,
  normalizePathname,
  subscribePopState,
  syncHistoryRoute,
} from './services/routing';
import {
  EMPTY_SUMMARY,
  INITIAL_SETTINGS,
  seedWorkspaceSettings,
  shouldCommitHydration,
} from './services/workspaceState';
import type {
  AuditEventRecord,
  BankLine,
  ImportRecord,
  LedgerEntry,
  MatchRecord,
  NavSectionId,
  ReconciliationRun,
  ReconciliationSummary,
  WorkspaceSettings,
} from './types/reconciliation';
import { AuditTrailView } from './views/AuditTrailView';
import { AuthView } from './views/AuthView';
import { ImportsView } from './views/ImportsView';
import { LandingPageView } from './views/LandingPageView';
import { LedgerView } from './views/LedgerView';
import { OverviewView } from './views/OverviewView';
import { ReconciliationView } from './views/ReconciliationView';
import { ReportsView } from './views/ReportsView';
import { SettingsView } from './views/SettingsView';
import { TransactionsView } from './views/TransactionsView';

export default function App() {
  const isLiveConfigured = apiClient.isLiveConfigured;

  const [session, setSession] = useState<AuthSession | null>(null);
  const [route, setRoute] = useState<AppRoute>(() => {
    const win = getBrowserWindow();
    const initial = normalizePathname(win?.location.pathname ?? '/');
    const guard = computeRouteGuard({
      route: initial,
      isLiveConfigured,
      isAuthenticated: false,
    });
    if (win && (guard.redirected || win.location.pathname !== guard.resolvedRoute)) {
      syncHistoryRoute(win, guard.resolvedRoute, { replace: true });
    }
    return guard.resolvedRoute;
  });
  const [authNotice, setAuthNotice] = useState<string | null>(() => {
    const win = getBrowserWindow();
    const initial = normalizePathname(win?.location.pathname ?? '/');
    const guard = computeRouteGuard({
      route: initial,
      isLiveConfigured,
      isAuthenticated: false,
    });
    return guard.notice;
  });

  const [activeSection, setActiveSection] = useState<NavSectionId>('overview');
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [blueprintOpen, setBlueprintOpen] = useState(false);

  const [settings, setSettings] = useState<WorkspaceSettings>(INITIAL_SETTINGS);
  const [savedSettings, setSavedSettings] = useState<WorkspaceSettings>(INITIAL_SETTINGS);
  const [summary, setSummary] = useState<ReconciliationSummary>(EMPTY_SUMMARY);
  const [imports, setImports] = useState<ImportRecord[]>([]);
  const [transactions, setTransactions] = useState<BankLine[]>([]);
  const [ledgerEntries, setLedgerEntries] = useState<LedgerEntry[]>([]);
  const [matches, setMatches] = useState<MatchRecord[]>([]);
  const [runs, setRuns] = useState<ReconciliationRun[]>([]);
  const [auditEvents, setAuditEvents] = useState<AuditEventRecord[]>([]);
  const [isHydratingWorkspace, setIsHydratingWorkspace] = useState(false);
  const [hydrationError, setHydrationError] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  const hydrationSeqRef = useRef(0);
  const activeWorkspaceIdRef = useRef<string | null>(null);

  const navigate = useCallback(
    (
      target: AppRoute,
      options?: { replace?: boolean; authOverride?: boolean; noticeOverride?: string | null }
    ) => {
      const win = getBrowserWindow();
      const isAuthenticated = options?.authOverride ?? session !== null;
      const guard = computeRouteGuard({
        route: target,
        isLiveConfigured,
        isAuthenticated,
      });

      setAuthNotice(
        options?.noticeOverride !== undefined ? options.noticeOverride : guard.notice
      );
      setRoute(guard.resolvedRoute);
      syncHistoryRoute(win, guard.resolvedRoute, {
        replace: options?.replace || guard.redirected,
      });
      if (win) {
        win.scrollTo?.({ top: 0, behavior: 'auto' });
      }
    },
    [isLiveConfigured, session]
  );

  // Keep React route state synced with browser Back/Forward history navigation.
  useEffect(() => {
    const win = getBrowserWindow();
    return subscribePopState(win, (nextRawRoute) => {
      const guard = computeRouteGuard({
        route: nextRawRoute,
        isLiveConfigured,
        isAuthenticated: session !== null,
      });
      setAuthNotice(guard.notice);
      setRoute(guard.resolvedRoute);
      if (guard.redirected) {
        syncHistoryRoute(win, guard.resolvedRoute, { replace: true });
      }
    });
  }, [isLiveConfigured, session]);

  const clearWorkspaceData = useCallback(() => {
    hydrationSeqRef.current += 1;
    setSettings(INITIAL_SETTINGS);
    setSavedSettings(INITIAL_SETTINGS);
    setSummary(EMPTY_SUMMARY);
    setImports([]);
    setTransactions([]);
    setLedgerEntries([]);
    setMatches([]);
    setRuns([]);
    setAuditEvents([]);
    setIsHydratingWorkspace(false);
    setHydrationError(null);
  }, []);

  // Synchronize automatic token refresh and expired-session redirects from apiClient.
  useEffect(() => {
    apiClient.setOnSessionChange((updatedSession, expiredNotice) => {
      if (updatedSession) {
        setSession(updatedSession);
        return;
      }
      activeWorkspaceIdRef.current = null;
      setSession(null);
      clearWorkspaceData();
      setActiveSection('overview');
      navigate('/login', {
        authOverride: false,
        replace: true,
        noticeOverride: expiredNotice ?? 'Your session expired. Please sign in again.',
      });
    });
    return () => {
      apiClient.setOnSessionChange(null);
    };
  }, [clearWorkspaceData, navigate]);

  const hydrateWorkspaceData = useCallback(
    async (activeSession: AuthSession | null) => {
      const seq = ++hydrationSeqRef.current;
      const targetWorkspaceId = activeSession?.workspaceId ?? null;
      activeWorkspaceIdRef.current = targetWorkspaceId;
      setHydrationError(null);

      if (!isLiveConfigured || !activeSession) {
        setIsHydratingWorkspace(false);
        setSummary(EMPTY_SUMMARY);
        setImports([]);
        setTransactions([]);
        setLedgerEntries([]);
        setMatches([]);
        setRuns([]);
        setAuditEvents([]);
        return;
      }

      setIsHydratingWorkspace(true);

      try {
        const [, me, fetchedSettings, backendSummary, imp, txs, led, mch, runList, aud] =
          await Promise.all([
            apiClient.getHealth().catch(() => null),
            apiClient.getMe(),
            apiClient.getSettings(INITIAL_SETTINGS),
            apiClient.getSummary(),
            apiClient.listImports(),
            apiClient.listTransactions(),
            apiClient.listLedgerEntries(),
            apiClient.listMatches(),
            apiClient.listReconciliationRuns(),
            apiClient.listAuditEvents({ limit: 5, offset: 0 }),
          ]);

        // Guard against stale async responses after workspace switch or logout.
        if (
          !shouldCommitHydration({
            requestSeq: seq,
            currentSeq: hydrationSeqRef.current,
            targetWorkspaceId,
            activeWorkspaceId: activeWorkspaceIdRef.current,
          })
        ) {
          return;
        }

        const syncedSession = apiClient.activeSession;
        if (syncedSession && syncedSession.workspaceId === targetWorkspaceId) {
          setSession(syncedSession);
        }

        const mergedSettings: WorkspaceSettings = {
          ...fetchedSettings,
          user_full_name: me.user.full_name,
          user_email: me.user.email,
        };
        setSettings(mergedSettings);
        setSavedSettings(mergedSettings);
        setSummary(backendSummary);
        setImports(imp);
        setTransactions(txs);
        setLedgerEntries(led);
        setMatches(mch);
        setRuns(runList);
        setAuditEvents(aud.items);
        setIsHydratingWorkspace(false);
      } catch (err) {
        if (
          !shouldCommitHydration({
            requestSeq: seq,
            currentSeq: hydrationSeqRef.current,
            targetWorkspaceId,
            activeWorkspaceId: activeWorkspaceIdRef.current,
          })
        ) {
          return;
        }
        setIsHydratingWorkspace(false);
        setHydrationError(
          err instanceof Error ? err.message : 'Unable to load workspace data from FastAPI.'
        );
      }
    },
    [isLiveConfigured]
  );

  useEffect(() => {
    if (route === '/app') {
      void hydrateWorkspaceData(apiClient.activeSession ?? session);
    }
    // Keyed intentionally on route, userId, workspaceId, and explicit refreshTick so silent token
    // refresh or /auth/me metadata updates do not cause recursive re-hydration.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [route, session?.userId, session?.workspaceId, refreshTick, hydrateWorkspaceData]);

  const triggerWorkspaceRefresh = useCallback(() => {
    setRefreshTick((prev) => prev + 1);
  }, []);

  const handleSaveSettings = async (updated: WorkspaceSettings) => {
    const saved = await apiClient.updateSettings(updated);
    setSettings(saved);
    setSavedSettings(saved);
    if (apiClient.activeSession) {
      setSession({ ...apiClient.activeSession });
    }
  };

  const handleAuthChange = (nextSession: AuthSession | null) => {
    clearWorkspaceData();
    setSession(nextSession);
    if (nextSession) {
      activeWorkspaceIdRef.current = nextSession.workspaceId;
      setAuthNotice(null);
      const seededSettings = seedWorkspaceSettings(nextSession);
      setSettings(seededSettings);
      setSavedSettings(seededSettings);
      navigate('/app', { authOverride: true });
    } else {
      activeWorkspaceIdRef.current = null;
      void apiClient.logout();
      navigate('/', { authOverride: false });
    }
  };

  const handleSwitchWorkspace = (workspaceId: string) => {
    if (!session || workspaceId === session.workspaceId) return;
    const nextSession = apiClient.switchWorkspace(workspaceId);
    clearWorkspaceData();
    activeWorkspaceIdRef.current = nextSession.workspaceId;
    const seededSettings = seedWorkspaceSettings(nextSession);
    setSettings(seededSettings);
    setSavedSettings(seededSettings);
    setSession({ ...nextSession });
  };

  const handleSignOut = () => {
    activeWorkspaceIdRef.current = null;
    void apiClient.logout();
    setSession(null);
    clearWorkspaceData();
    setActiveSection('overview');
    navigate('/', { authOverride: false });
  };

  const renderView = () => {
    switch (activeSection) {
      case 'overview':
        return (
          <OverviewView
            summary={summary}
            recentImports={imports.slice(0, 5)}
            recentAuditEvents={auditEvents.slice(0, 5)}
            isLoading={isHydratingWorkspace}
            error={hydrationError}
            onRetry={triggerWorkspaceRefresh}
            userRole={session?.role ?? null}
            isLiveMode={isLiveConfigured && session !== null}
            onNavigate={setActiveSection}
            onOpenBlueprint={() => setBlueprintOpen(true)}
          />
        );
      case 'reconciliation':
        return (
          <ReconciliationView
            matches={matches}
            runs={runs}
            previewTransactions={transactions}
            previewLedgerEntries={ledgerEntries}
            session={session}
            baseCurrency={settings.base_currency}
            requireDecisionReasonPolicy={settings.require_2fa_for_confirm}
            onNavigate={setActiveSection}
            onRefreshWorkspace={triggerWorkspaceRefresh}
          />
        );
      case 'transactions':
        return <TransactionsView transactions={transactions} onNavigate={setActiveSection} />;
      case 'ledger':
        return <LedgerView entries={ledgerEntries} onNavigate={setActiveSection} />;
      case 'imports':
        return (
          <ImportsView
            imports={imports}
            userRole={session?.role ?? null}
            onImportSuccess={triggerWorkspaceRefresh}
          />
        );
      case 'reports':
        return (
          <ReportsView
            workspaceId={session?.workspaceId ?? null}
            baseCurrency={settings.base_currency}
            userRole={session?.role ?? null}
            isLiveConfigured={isLiveConfigured}
            isAuthenticated={session !== null}
            initialSummary={summary}
            onNavigate={setActiveSection}
          />
        );
      case 'audit-trail':
        return (
          <AuditTrailView
            workspaceId={session?.workspaceId ?? null}
            userRole={session?.role ?? null}
            isLiveConfigured={isLiveConfigured}
            isAuthenticated={session !== null}
            previewEvents={auditEvents}
          />
        );
      case 'settings':
        return (
          <SettingsView
            settings={settings}
            onSaveSettings={handleSaveSettings}
            onResetSettings={() => setSettings(savedSettings)}
            session={session}
            onAuthChange={handleAuthChange}
            onSwitchWorkspace={handleSwitchWorkspace}
          />
        );
    }
  };

  return (
    <>
      {route === '/' && (
        <LandingPageView
          isLiveConfigured={isLiveConfigured}
          isAuthenticated={session !== null}
          onNavigate={navigate}
          onOpenBlueprint={() => setBlueprintOpen(true)}
        />
      )}

      {(route === '/login' || route === '/register') && (
        <AuthView
          mode={route === '/register' ? 'register' : 'login'}
          redirectNotice={authNotice}
          onNavigate={navigate}
          onAuthSuccess={handleAuthChange}
        />
      )}

      {route === '/app' && (
        <div className="min-h-screen bg-[#171817] text-[#F3EBDD]">
          <Sidebar
            activeSection={activeSection}
            onSelectSection={setActiveSection}
            workspaceName={settings.name}
            baseCurrency={settings.base_currency}
            userRole={session?.role ?? null}
            mobileOpen={mobileNavOpen}
            onCloseMobile={() => setMobileNavOpen(false)}
            isAuthenticated={session !== null}
            isLiveConfigured={isLiveConfigured}
            onNavigateHome={() => navigate('/')}
            onSignOut={handleSignOut}
          />

          <div className="lg:pl-[252px] flex min-h-screen flex-col">
            <TopHeader
              activeSection={activeSection}
              businessName={settings.business_name}
              session={session}
              onSwitchWorkspace={handleSwitchWorkspace}
              onOpenMobileNav={() => setMobileNavOpen(true)}
              onOpenBlueprint={() => setBlueprintOpen(true)}
            />

            <main className="flex-1 px-4 py-6 sm:px-6 lg:px-8">
              <div className="rq-app-container space-y-4">
                {hydrationError && (
                  <div className="rounded-xl border border-[#B85C52]/40 bg-[#242521] px-4 py-3 text-xs text-[#B85C52]">
                    {hydrationError}
                  </div>
                )}
                {renderView()}
              </div>
            </main>
          </div>
        </div>
      )}

      <BlueprintModal open={blueprintOpen} onClose={() => setBlueprintOpen(false)} />
    </>
  );
}
