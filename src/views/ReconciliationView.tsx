import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  Clock,
  Eye,
  GitCompareArrows,
  Link2,
  Play,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
} from 'lucide-react';
import { AiSuggestionLogsPanel } from '../components/reconciliation/AiSuggestionLogsPanel';
import { ManualMatchModal } from '../components/reconciliation/ManualMatchModal';
import { MatchInspectorDrawer } from '../components/reconciliation/MatchInspectorDrawer';
import {
  RunHistoryPanel,
  RunMonitorBanner,
} from '../components/reconciliation/RunStatusAndHistoryPanel';
import { apiClient, type AuthSession } from '../services/apiClient';
import { canCreateManualMatch } from '../services/manualMatch';
import {
  canTriggerPipelineRuns,
  DEFAULT_MATCH_PAGE_SIZE,
  filterMatchesLocally,
  formatMatchStageLabel,
  formatMatchStatusLabel,
  MATCH_FILTER_TABS,
  MATCH_STAGE_OPTIONS,
  paginateMatchesLocally,
  parseMatchEvidence,
  toMatchQueryParams,
  type MatchFilterTab,
  type MatchStageFilter,
} from '../services/matchInspection';
import {
  createAiLogRefresher,
  createRunPoller,
  DEFAULT_AI_LOGS_PAGE_SIZE,
  DEFAULT_RUN_HISTORY_PAGE_SIZE,
  findActiveNonTerminalRun,
  findRelatedAiLogForMatch,
  isNonTerminalRunStatus,
  type AiLogRefresherController,
  type AiLogRefreshSnapshot,
  type RunPollerController,
  type RunPollSnapshot,
} from '../services/runMonitoring';
import type {
  AIAssistDispatchResponse,
  AISuggestionLogRecord,
  BankLine,
  LedgerEntry,
  MatchRecord,
  NavSectionId,
  ReconciliationRun,
} from '../types/reconciliation';

interface ReconciliationViewProps {
  matches: MatchRecord[];
  runs: ReconciliationRun[];
  previewTransactions?: BankLine[];
  previewLedgerEntries?: LedgerEntry[];
  session: AuthSession | null;
  baseCurrency: string;
  requireDecisionReasonPolicy: boolean;
  onNavigate: (section: NavSectionId) => void;
  onRefreshWorkspace: () => void;
}

type WorkspaceSubTab = 'queue' | 'runs' | 'ai_logs';

const EMPTY_POLL_SNAPSHOT: RunPollSnapshot = {
  isPolling: false,
  runId: null,
  workspaceId: null,
  consecutiveErrors: 0,
  lastError: null,
};

const EMPTY_AI_LOG_REFRESH_SNAPSHOT: AiLogRefreshSnapshot = {
  isRefreshing: false,
  runId: null,
  workspaceId: null,
  attempts: 0,
  consecutiveErrors: 0,
  lastError: null,
  timedOut: false,
  completed: false,
  lastLogCount: 0,
};

function statusTextClass(status: MatchRecord['status']): string {
  switch (status) {
    case 'confirmed':
    case 'auto_matched':
      return 'text-[#4F8A6B]';
    case 'ai_suggested':
      return 'text-[#D6C5A5]';
    case 'rejected':
      return 'text-[#B85C52]';
    default:
      return 'text-[#C79248]';
  }
}

function upsertRunList(list: ReconciliationRun[], updated: ReconciliationRun): ReconciliationRun[] {
  const exists = list.some((item) => item.id === updated.id);
  if (!exists) {
    return [updated, ...list];
  }
  return list.map((item) => (item.id === updated.id ? updated : item));
}

export const ReconciliationView: React.FC<ReconciliationViewProps> = ({
  matches,
  runs,
  previewTransactions = [],
  previewLedgerEntries = [],
  session,
  baseCurrency,
  requireDecisionReasonPolicy,
  onNavigate,
  onRefreshWorkspace,
}) => {
  const isLiveAuthenticated = apiClient.isLiveConfigured && session !== null;
  const userRole = session?.role ?? null;
  const workspaceId = session?.workspaceId ?? null;
  const canRunPipelines = !isLiveAuthenticated || canTriggerPipelineRuns(userRole);
  const canManualLink = !isLiveAuthenticated || canCreateManualMatch(userRole);

  const [subTab, setSubTab] = useState<WorkspaceSubTab>('queue');

  // Match Review Queue state
  const [activeTab, setActiveTab] = useState<MatchFilterTab>('needs_review');
  const [stageFilter, setStageFilter] = useState<MatchStageFilter>('all');
  const [minConfidenceInput, setMinConfidenceInput] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(DEFAULT_MATCH_PAGE_SIZE);

  const [liveMatches, setLiveMatches] = useState<MatchRecord[]>(matches);
  const [loadingQueue, setLoadingQueue] = useState(false);
  const [queueError, setQueueError] = useState<string | null>(null);

  const [inspectedMatch, setInspectedMatch] = useState<MatchRecord | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [inspectedMatchAiLog, setInspectedMatchAiLog] = useState<AISuggestionLogRecord | null>(null);
  const [loadingMatchAiLog, setLoadingMatchAiLog] = useState(false);

  const [manualModalOpen, setManualModalOpen] = useState(false);
  const [manualInitialBankLine, setManualInitialBankLine] = useState<BankLine | null>(null);

  // Run execution, async polling, & history state
  const [running, setRunning] = useState(false);
  const [runningAi, setRunningAi] = useState(false);
  const [monitoredRun, setMonitoredRun] = useState<ReconciliationRun | null>(null);
  const [pollSnapshot, setPollSnapshot] = useState<RunPollSnapshot>(EMPTY_POLL_SNAPSHOT);
  const [aiAssistDispatch, setAiAssistDispatch] = useState<AIAssistDispatchResponse | null>(null);
  const [aiLogRefreshSnapshot, setAiLogRefreshSnapshot] = useState<AiLogRefreshSnapshot>(
    EMPTY_AI_LOG_REFRESH_SNAPSHOT
  );

  const [runHistory, setRunHistory] = useState<ReconciliationRun[]>(runs);
  const [runHistoryPage, setRunHistoryPage] = useState(0);
  const [loadingRunHistory, setLoadingRunHistory] = useState(false);
  const [runHistoryError, setRunHistoryError] = useState<string | null>(null);

  // Stage 4 AI suggestion logs state
  const [selectedAiRunId, setSelectedAiRunId] = useState<string | null>(null);
  const [aiLogs, setAiLogs] = useState<AISuggestionLogRecord[]>([]);
  const [selectedAiLogId, setSelectedAiLogId] = useState<string | null>(null);
  const [aiLogsPage, setAiLogsPage] = useState(0);
  const [loadingAiLogs, setLoadingAiLogs] = useState(false);
  const [aiLogsError, setAiLogsError] = useState<string | null>(null);

  const [feedback, setFeedback] = useState<{
    type: 'info' | 'error' | 'success';
    message: string;
  } | null>(null);

  const fetchSeqRef = useRef(0);
  const runHistorySeqRef = useRef(0);
  const aiLogsSeqRef = useRef(0);
  const matchAiLookupSeqRef = useRef(0);
  const activeWorkspaceIdRef = useRef<string | null>(workspaceId);
  const autoResumedRunIdsRef = useRef<Set<string>>(new Set());
  const pollerRef = useRef<RunPollerController | null>(null);
  const aiLogRefresherRef = useRef<AiLogRefresherController | null>(null);

  const loadMatchQueue = useCallback(async () => {
    if (!isLiveAuthenticated || !workspaceId) {
      setLoadingQueue(false);
      setQueueError(null);
      return;
    }

    const seq = ++fetchSeqRef.current;
    const reqWorkspaceId = workspaceId;
    setLoadingQueue(true);
    setQueueError(null);

    try {
      const params = toMatchQueryParams({
        activeTab,
        stageFilter,
        minConfidenceInput,
        searchQuery,
        page,
        pageSize,
      });
      const rows = await apiClient.listMatches(params);
      if (seq !== fetchSeqRef.current || reqWorkspaceId !== activeWorkspaceIdRef.current) return;
      setLiveMatches(rows);
      setInspectedMatch((prev) => {
        if (!prev) return null;
        return rows.find((r) => r.id === prev.id) ?? prev;
      });
    } catch (err) {
      if (seq !== fetchSeqRef.current || reqWorkspaceId !== activeWorkspaceIdRef.current) return;
      setQueueError(
        err instanceof Error ? err.message : 'Unable to load match queue from FastAPI.'
      );
    } finally {
      if (seq === fetchSeqRef.current && reqWorkspaceId === activeWorkspaceIdRef.current) {
        setLoadingQueue(false);
      }
    }
  }, [
    isLiveAuthenticated,
    workspaceId,
    activeTab,
    stageFilter,
    minConfidenceInput,
    searchQuery,
    page,
    pageSize,
  ]);

  const loadRunHistory = useCallback(async () => {
    if (!isLiveAuthenticated || !workspaceId) {
      setRunHistory(runs);
      setLoadingRunHistory(false);
      setRunHistoryError(null);
      return;
    }

    const seq = ++runHistorySeqRef.current;
    const reqWorkspaceId = workspaceId;
    setLoadingRunHistory(true);
    setRunHistoryError(null);

    try {
      const rows = await apiClient.listReconciliationRuns({
        limit: DEFAULT_RUN_HISTORY_PAGE_SIZE,
        offset: runHistoryPage * DEFAULT_RUN_HISTORY_PAGE_SIZE,
      });
      if (seq !== runHistorySeqRef.current || reqWorkspaceId !== activeWorkspaceIdRef.current) {
        return;
      }
      setRunHistory(rows);
    } catch (err) {
      if (seq !== runHistorySeqRef.current || reqWorkspaceId !== activeWorkspaceIdRef.current) {
        return;
      }
      setRunHistoryError(
        err instanceof Error ? err.message : 'Unable to load reconciliation run history.'
      );
    } finally {
      if (seq === runHistorySeqRef.current && reqWorkspaceId === activeWorkspaceIdRef.current) {
        setLoadingRunHistory(false);
      }
    }
  }, [isLiveAuthenticated, workspaceId, runHistoryPage, runs]);

  const loadAiLogsForRun = useCallback(
    async (runId: string | null, pageIndex: number) => {
      if (!isLiveAuthenticated || !workspaceId || !runId) {
        setAiLogs([]);
        setLoadingAiLogs(false);
        setAiLogsError(null);
        return;
      }

      const seq = ++aiLogsSeqRef.current;
      const reqWorkspaceId = workspaceId;
      setLoadingAiLogs(true);
      setAiLogsError(null);

      try {
        const rows = await apiClient.listAiLogs(runId, {
          limit: DEFAULT_AI_LOGS_PAGE_SIZE,
          offset: pageIndex * DEFAULT_AI_LOGS_PAGE_SIZE,
        });
        if (seq !== aiLogsSeqRef.current || reqWorkspaceId !== activeWorkspaceIdRef.current) return;
        setAiLogs(rows);
      } catch (err) {
        if (seq !== aiLogsSeqRef.current || reqWorkspaceId !== activeWorkspaceIdRef.current) return;
        setAiLogsError(
          err instanceof Error ? err.message : 'Unable to load Stage 4 AI suggestion logs.'
        );
      } finally {
        if (seq === aiLogsSeqRef.current && reqWorkspaceId === activeWorkspaceIdRef.current) {
          setLoadingAiLogs(false);
        }
      }
    },
    [isLiveAuthenticated, workspaceId]
  );

  // Refs for poller callbacks so polling never invokes stale closures.
  const callbacksRef = useRef({
    loadMatchQueue,
    loadRunHistory,
    loadAiLogsForRun,
    onRefreshWorkspace,
  });
  callbacksRef.current = {
    loadMatchQueue,
    loadRunHistory,
    loadAiLogsForRun,
    onRefreshWorkspace,
  };

  const selectedAiRunIdRef = useRef<string | null>(selectedAiRunId);
  selectedAiRunIdRef.current = selectedAiRunId;
  const aiLogsPageRef = useRef<number>(aiLogsPage);
  aiLogsPageRef.current = aiLogsPage;

  // Initialize poller once and stop cleanly on unmount.
  useEffect(() => {
    const poller = createRunPoller({
      fetchRun: (runId) => apiClient.getReconciliationRun(runId),
      onUpdate: (run) => {
        setMonitoredRun(run);
        setRunHistory((prev) => upsertRunList(prev, run));
      },
      onTerminal: (run) => {
        setMonitoredRun(run);
        setRunHistory((prev) => upsertRunList(prev, run));
        if (run.status === 'completed') {
          setFeedback({
            type: 'success',
            message: `Reconciliation run ${run.id.slice(0, 8)} completed: ${run.auto_matched_count} auto-matched, ${run.review_count} for review, ${run.unmatched_count} unmatched.`,
          });
        } else {
          setFeedback({
            type: 'error',
            message: run.error_message
              ? `Reconciliation run ${run.id.slice(0, 8)} failed: ${run.error_message}`
              : `Reconciliation run ${run.id.slice(0, 8)} failed.`,
          });
        }
        void callbacksRef.current.loadMatchQueue();
        void callbacksRef.current.loadRunHistory();
        callbacksRef.current.onRefreshWorkspace();
        if (run.status === 'completed' && selectedAiRunIdRef.current === run.id) {
          void callbacksRef.current.loadAiLogsForRun(run.id, aiLogsPageRef.current);
        }
      },
      onError: () => {
        // Poll snapshot carries consecutiveErrors + lastError for RunMonitorBanner.
      },
      onStateChange: (snap) => {
        setPollSnapshot(snap);
      },
    });
    pollerRef.current = poller;
    const aiLogRefresher = createAiLogRefresher({
      fetchAiLogs: (runId) =>
        apiClient.listAiLogs(runId, {
          limit: DEFAULT_AI_LOGS_PAGE_SIZE,
          offset: 0,
        }),
      onLogs: (rows, runId) => {
        if (selectedAiRunIdRef.current === runId && aiLogsPageRef.current === 0) {
          setAiLogs(rows);
        }
      },
      onComplete: (rows, runId) => {
        if (selectedAiRunIdRef.current === runId && aiLogsPageRef.current === 0) {
          setAiLogs(rows);
        }
        void callbacksRef.current.loadMatchQueue();
        void callbacksRef.current.loadRunHistory();
        callbacksRef.current.onRefreshWorkspace();
      },
      onStateChange: (snap) => {
        setAiLogRefreshSnapshot(snap);
      },
    });
    aiLogRefresherRef.current = aiLogRefresher;
    return () => {
      poller.stop();
      pollerRef.current = null;
      aiLogRefresher.stop();
      aiLogRefresherRef.current = null;
    };
  }, []);

  // Reset workspace-scoped queues, drawers, polls, and AI logs cleanly on workspace switch/sign-out.
  useEffect(() => {
    activeWorkspaceIdRef.current = workspaceId;
    fetchSeqRef.current += 1;
    runHistorySeqRef.current += 1;
    aiLogsSeqRef.current += 1;
    matchAiLookupSeqRef.current += 1;
    autoResumedRunIdsRef.current.clear();

    pollerRef.current?.setWorkspace(workspaceId);
    aiLogRefresherRef.current?.setWorkspace(workspaceId);

    setPage(0);
    setRunHistoryPage(0);
    setAiLogsPage(0);
    setDrawerOpen(false);
    setInspectedMatch(null);
    setInspectedMatchAiLog(null);
    setLoadingMatchAiLog(false);
    setManualModalOpen(false);
    setManualInitialBankLine(null);
    setMonitoredRun(null);
    setPollSnapshot(EMPTY_POLL_SNAPSHOT);
    setAiAssistDispatch(null);
    setAiLogRefreshSnapshot(EMPTY_AI_LOG_REFRESH_SNAPSHOT);
    setRunHistory(runs);
    setRunHistoryError(null);
    setSelectedAiRunId(null);
    setAiLogs([]);
    setSelectedAiLogId(null);
    setAiLogsError(null);
    setQueueError(null);
    setFeedback(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workspaceId]);

  useEffect(() => {
    void loadMatchQueue();
  }, [loadMatchQueue]);

  useEffect(() => {
    void loadRunHistory();
  }, [loadRunHistory]);

  const effectiveRuns = useMemo(
    () => (runHistory.length > 0 ? runHistory : runs),
    [runHistory, runs]
  );

  const recentRunsForLookup = useMemo(() => {
    if (runHistoryPage === 0 && runHistory.length > 0) {
      return runHistory;
    }
    return runs.length > 0 ? runs : runHistory;
  }, [runHistoryPage, runHistory, runs]);

  // Default AI log run selector to the latest run with AI calls, or latest run.
  useEffect(() => {
    if (effectiveRuns.length === 0) {
      setSelectedAiRunId(null);
      return;
    }
    setSelectedAiRunId((prev) => {
      if (prev && effectiveRuns.some((r) => r.id === prev)) return prev;
      const withAi = effectiveRuns.find((r) => r.ai_invoked_count > 0);
      return (withAi ?? effectiveRuns[0]).id;
    });
  }, [effectiveRuns]);

  useEffect(() => {
    aiLogRefresherRef.current?.setActiveRun(selectedAiRunId);
    void loadAiLogsForRun(selectedAiRunId, aiLogsPage);
  }, [loadAiLogsForRun, selectedAiRunId, aiLogsPage]);

  // Resume monitoring automatically if workspace has an existing non-terminal run.
  useEffect(() => {
    if (!isLiveAuthenticated || !workspaceId) return;
    const active = findActiveNonTerminalRun(effectiveRuns);
    if (!active) return;

    setMonitoredRun((prev) => (prev && prev.id === active.id ? prev : active));

    const snap = pollerRef.current?.getSnapshot();
    if (!snap?.isPolling && !autoResumedRunIdsRef.current.has(active.id)) {
      autoResumedRunIdsRef.current.add(active.id);
      pollerRef.current?.start(active.id, workspaceId);
    }
  }, [effectiveRuns, isLiveAuthenticated, workspaceId]);

  // Resolve real Stage 4 AI log association for the currently inspected MatchRecord (no fabrication).
  useEffect(() => {
    if (!drawerOpen || !inspectedMatch) {
      setInspectedMatchAiLog(null);
      setLoadingMatchAiLog(false);
      return;
    }

    const immediate = findRelatedAiLogForMatch(inspectedMatch, aiLogs);
    if (immediate) {
      setInspectedMatchAiLog(immediate);
      setLoadingMatchAiLog(false);
      return;
    }

    if (!isLiveAuthenticated || !workspaceId || recentRunsForLookup.length === 0) {
      setInspectedMatchAiLog(null);
      setLoadingMatchAiLog(false);
      return;
    }

    const shouldLookup =
      inspectedMatch.match_stage === 'stage_4_ai' ||
      inspectedMatch.status === 'ai_suggested' ||
      inspectedMatch.status === 'needs_review' ||
      inspectedMatch.status === 'unmatched';

    if (!shouldLookup) {
      setInspectedMatchAiLog(null);
      setLoadingMatchAiLog(false);
      return;
    }

    const seq = ++matchAiLookupSeqRef.current;
    const reqWorkspaceId = workspaceId;
    setLoadingMatchAiLog(true);
    setInspectedMatchAiLog(null);

    const candidateRuns = recentRunsForLookup.slice(0, 5);
    void (async () => {
      try {
        for (const run of candidateRuns) {
          if (seq !== matchAiLookupSeqRef.current || reqWorkspaceId !== activeWorkspaceIdRef.current) {
            return;
          }
          const runLogs = await apiClient.listAiLogs(run.id, { limit: 500, offset: 0 });
          if (seq !== matchAiLookupSeqRef.current || reqWorkspaceId !== activeWorkspaceIdRef.current) {
            return;
          }
          const found = findRelatedAiLogForMatch(inspectedMatch, runLogs);
          if (found) {
            setInspectedMatchAiLog(found);
            return;
          }
        }
        if (seq === matchAiLookupSeqRef.current && reqWorkspaceId === activeWorkspaceIdRef.current) {
          setInspectedMatchAiLog(null);
        }
      } catch {
        if (seq === matchAiLookupSeqRef.current && reqWorkspaceId === activeWorkspaceIdRef.current) {
          setInspectedMatchAiLog(null);
        }
      } finally {
        if (seq === matchAiLookupSeqRef.current && reqWorkspaceId === activeWorkspaceIdRef.current) {
          setLoadingMatchAiLog(false);
        }
      }
    })();
  }, [drawerOpen, inspectedMatch, aiLogs, isLiveAuthenticated, workspaceId, recentRunsForLookup]);

  const localFilteredMatches = isLiveAuthenticated
    ? liveMatches
    : paginateMatchesLocally(
        filterMatchesLocally(matches, {
          activeTab,
          stageFilter,
          minConfidenceInput,
          searchQuery,
        }),
        page,
        pageSize
      );

  const totalLocalFiltered = isLiveAuthenticated
    ? null
    : filterMatchesLocally(matches, {
        activeTab,
        stageFilter,
        minConfidenceInput,
        searchQuery,
      }).length;

  const hasPreviousPage = page > 0;
  const hasNextPage = isLiveAuthenticated
    ? liveMatches.length === pageSize
    : totalLocalFiltered !== null && (page + 1) * pageSize < totalLocalFiltered;

  const latestRun = effectiveRuns[0] ?? null;
  const hasActiveRun =
    (monitoredRun !== null && isNonTerminalRunStatus(monitoredRun.status)) ||
    findActiveNonTerminalRun(effectiveRuns) !== null;

  const handleFilterChange = (updater: () => void) => {
    setPage(0);
    updater();
  };

  const handleResetFilters = () => {
    setActiveTab('all');
    setStageFilter('all');
    setMinConfidenceInput('');
    setSearchQuery('');
    setPage(0);
  };

  const handleOpenInspector = (match: MatchRecord) => {
    setInspectedMatch(match);
    setDrawerOpen(true);
  };

  const handleRunReconciliation = async () => {
    setFeedback(null);
    aiLogRefresherRef.current?.stop();
    setAiAssistDispatch(null);
    setRunning(true);
    try {
      const run = await apiClient.runReconciliation();
      setMonitoredRun(run);
      setRunHistory((prev) => upsertRunList(prev, run));
      setFeedback({
        type: 'success',
        message: `Queued reconciliation run ${run.id.slice(0, 8)}... (${run.status}).`,
      });
      if (isNonTerminalRunStatus(run.status) && workspaceId) {
        autoResumedRunIdsRef.current.add(run.id);
        pollerRef.current?.start(run.id, workspaceId);
      } else {
        onRefreshWorkspace();
        void loadMatchQueue();
        void loadRunHistory();
      }
    } catch (err) {
      setFeedback({
        type: apiClient.isLiveConfigured ? 'error' : 'info',
        message: err instanceof Error ? err.message : 'Unable to start reconciliation run.',
      });
    } finally {
      setRunning(false);
    }
  };

  const handleRunAiStage = async () => {
    const targetRun =
      (monitoredRun?.status === 'completed' ? monitoredRun : null) ??
      recentRunsForLookup.find((r) => r.status === 'completed') ??
      null;

    if (!targetRun) {
      setFeedback({
        type: 'info',
        message:
          'Complete a Stages 1–3 reconciliation run before dispatching Stage 4 Gemini AI.',
      });
      return;
    }
    setFeedback(null);
    setRunningAi(true);
    const baselineLogs =
      selectedAiRunId === targetRun.id && aiLogsPage === 0 ? aiLogs : [];
    try {
      const res = await apiClient.runAiAssist(targetRun.id);
      setAiAssistDispatch(res);
      setFeedback({
        type: 'success',
        message: `${res.message} (${res.model_identifier})`,
      });
      setSelectedAiRunId(res.run_id);
      setAiLogsPage(0);
      if (workspaceId && isLiveAuthenticated) {
        aiLogRefresherRef.current?.start(res.run_id, workspaceId, baselineLogs);
      } else {
        void loadAiLogsForRun(res.run_id, 0);
      }
      onRefreshWorkspace();
    } catch (err) {
      setFeedback({
        type: apiClient.isLiveConfigured ? 'error' : 'info',
        message: err instanceof Error ? err.message : 'Unable to start Stage 4 Gemini AI pass.',
      });
    } finally {
      setRunningAi(false);
    }
  };

  const handleConfirmMatch = async (match: MatchRecord, reason: string) => {
    const updated = await apiClient.confirmMatch(match.id, reason);
    setInspectedMatch(updated);
    setFeedback({
      type: 'success',
      message: `Confirmed match ${updated.id.slice(0, 8)} and reconciled ledger entry.`,
    });
    await loadMatchQueue();
    onRefreshWorkspace();
  };

  const handleRejectMatch = async (match: MatchRecord, reason: string) => {
    const updated = await apiClient.rejectMatch(match.id, reason);
    setInspectedMatch(updated);
    setFeedback({
      type: 'info',
      message: `Rejected match ${updated.id.slice(0, 8)} and released bank line for review or manual linking.`,
    });
    await loadMatchQueue();
    onRefreshWorkspace();
  };

  const handleOpenManualMatch = (bankLine: BankLine | null = null) => {
    if (!canManualLink) return;
    setDrawerOpen(false);
    setManualInitialBankLine(bankLine);
    setManualModalOpen(true);
  };

  const handleManualMatchSuccess = async (created: MatchRecord) => {
    setManualModalOpen(false);
    setManualInitialBankLine(null);
    setFeedback({
      type: 'success',
      message: `Created manual match ${created.id.slice(0, 8)} (${created.bank_line.description_raw} → ${created.ledger_entry?.counterparty_name ?? 'Ledger Entry'}).`,
    });
    await loadMatchQueue();
    onRefreshWorkspace();
  };

  const handleNavigateToAiLogs = (runId: string, logId?: string | null) => {
    setDrawerOpen(false);
    setSubTab('ai_logs');
    setAiLogsPage(0);
    setSelectedAiRunId(runId);
    setSelectedAiLogId(logId ?? null);
    void loadAiLogsForRun(runId, 0);
  };

  const handleResumePoll = (run: ReconciliationRun) => {
    if (!workspaceId) return;
    setMonitoredRun(run);
    pollerRef.current?.start(run.id, workspaceId);
    void pollerRef.current?.pollNow();
  };

  const handleOpenMatchById = async (matchId: string) => {
    const localMatch =
      liveMatches.find((m) => m.id === matchId) ?? matches.find((m) => m.id === matchId) ?? null;
    if (localMatch) {
      setInspectedMatch(localMatch);
      setDrawerOpen(true);
      return;
    }
    const fetched = await apiClient.getMatchDetail(matchId);
    setInspectedMatch(fetched);
    setDrawerOpen(true);
  };

  const hasActiveFilters =
    stageFilter !== 'all' || minConfidenceInput.trim() !== '' || searchQuery.trim() !== '';

  return (
    <div className="space-y-6">
      {/* Phase 5E Section Switcher + Pipeline Controls */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div
          role="tablist"
          aria-label="Reconciliation workspace views"
          className="inline-flex flex-wrap items-center gap-1.5 rounded-xl border border-[#D6C5A5]/12 bg-[#242521] p-1.5"
        >
          <button
            type="button"
            role="tab"
            aria-selected={subTab === 'queue'}
            onClick={() => setSubTab('queue')}
            className={`inline-flex h-8 items-center gap-2 rounded-lg px-3.5 text-xs font-medium transition-colors whitespace-nowrap ${
              subTab === 'queue'
                ? 'bg-[#D6C5A5] text-[#171817]'
                : 'text-[#A7A69E] hover:text-[#F3EBDD]'
            }`}
          >
            <GitCompareArrows className="h-3.5 w-3.5" />
            <span>Match Review Queue</span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={subTab === 'runs'}
            onClick={() => setSubTab('runs')}
            className={`inline-flex h-8 items-center gap-2 rounded-lg px-3.5 text-xs font-medium transition-colors whitespace-nowrap ${
              subTab === 'runs'
                ? 'bg-[#D6C5A5] text-[#171817]'
                : 'text-[#A7A69E] hover:text-[#F3EBDD]'
            }`}
          >
            <Clock className="h-3.5 w-3.5" />
            <span>Run History</span>
            {hasActiveRun && (
              <span
                className={`h-2 w-2 rounded-full ${
                  subTab === 'runs' ? 'bg-[#171817]' : 'bg-[#D6C5A5]'
                } animate-pulse`}
              />
            )}
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={subTab === 'ai_logs'}
            onClick={() => setSubTab('ai_logs')}
            className={`inline-flex h-8 items-center gap-2 rounded-lg px-3.5 text-xs font-medium transition-colors whitespace-nowrap ${
              subTab === 'ai_logs'
                ? 'bg-[#D6C5A5] text-[#171817]'
                : 'text-[#A7A69E] hover:text-[#F3EBDD]'
            }`}
          >
            <Sparkles className="h-3.5 w-3.5" />
            <span>AI Suggestion Logs</span>
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 shrink-0">
          {canManualLink && (
            <button
              type="button"
              onClick={() => handleOpenManualMatch(null)}
              className="rq-btn-outline-champagne"
            >
              <Link2 className="h-3.5 w-3.5" />
              <span>Manual Match</span>
            </button>
          )}

          {canRunPipelines && (
            <>
              <button
                type="button"
                disabled={running || hasActiveRun}
                onClick={handleRunReconciliation}
                className="rq-btn-primary"
              >
                <Play className="h-3.5 w-3.5" />
                <span>
                  {running
                    ? 'Queueing Run...'
                    : hasActiveRun
                      ? 'Run Active...'
                      : 'Run Stages 1–3'}
                </span>
              </button>

              <button
                type="button"
                disabled={
                  runningAi ||
                  !effectiveRuns.some((r) => r.status === 'completed')
                }
                onClick={handleRunAiStage}
                className="rq-btn-secondary text-[#D6C5A5]"
              >
                <Sparkles className="h-3.5 w-3.5" />
                <span>{runningAi ? 'Queueing AI...' : 'Run Stage 4 AI'}</span>
              </button>
            </>
          )}
        </div>
      </div>

      {/* Live Run Polling Banner */}
      <RunMonitorBanner
        monitoredRun={monitoredRun}
        pollSnapshot={pollSnapshot}
        aiAssistDispatch={aiAssistDispatch}
        aiLogRefreshSnapshot={aiLogRefreshSnapshot}
        onCheckStatusNow={() => void pollerRef.current?.pollNow()}
        onRetryPoll={() => pollerRef.current?.retry()}
        onRefreshAiLogsNow={() => void aiLogRefresherRef.current?.refreshNow()}
        onRetryAiLogs={() => aiLogRefresherRef.current?.retry()}
        onInspectAiLogs={(runId) => handleNavigateToAiLogs(runId)}
        onDismissAiNotice={() => {
          aiLogRefresherRef.current?.stop();
          setAiAssistDispatch(null);
        }}
      />

      {feedback && (
        <div
          className={`flex items-start gap-2.5 rounded-xl border bg-[#242521] p-3.5 text-xs leading-relaxed ${
            feedback.type === 'error'
              ? 'border-[#B85C52]/45 text-[#B85C52]'
              : feedback.type === 'success'
                ? 'border-[#4F8A6B]/45 text-[#4F8A6B]'
                : 'border-[#D6C5A5]/25 text-[#D6C5A5]'
          }`}
        >
          <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
          <span className="min-w-0 break-words">{feedback.message}</span>
        </div>
      )}

      {subTab === 'runs' && (
        <RunHistoryPanel
          runs={effectiveRuns}
          monitoredRunId={monitoredRun?.id ?? null}
          isLiveAuthenticated={isLiveAuthenticated}
          loading={loadingRunHistory}
          error={runHistoryError}
          page={runHistoryPage}
          pageSize={DEFAULT_RUN_HISTORY_PAGE_SIZE}
          hasNextPage={isLiveAuthenticated && runHistory.length === DEFAULT_RUN_HISTORY_PAGE_SIZE}
          onRefresh={() => void loadRunHistory()}
          onPageChange={setRunHistoryPage}
          onResumePoll={handleResumePoll}
          onInspectAiLogs={(runId) => handleNavigateToAiLogs(runId)}
        />
      )}

      {subTab === 'ai_logs' && (
        <AiSuggestionLogsPanel
          runs={effectiveRuns}
          selectedRunId={selectedAiRunId}
          logs={aiLogs}
          selectedLogId={selectedAiLogId}
          knownMatches={isLiveAuthenticated ? liveMatches : matches}
          isLiveAuthenticated={isLiveAuthenticated}
          loading={loadingAiLogs}
          error={aiLogsError}
          page={aiLogsPage}
          pageSize={DEFAULT_AI_LOGS_PAGE_SIZE}
          hasNextPage={isLiveAuthenticated && aiLogs.length === DEFAULT_AI_LOGS_PAGE_SIZE}
          onSelectRunId={(runId) => {
            aiLogRefresherRef.current?.setActiveRun(runId || null);
            setAiLogsPage(0);
            setSelectedAiLogId(null);
            setSelectedAiRunId(runId || null);
          }}
          onSelectLog={setSelectedAiLogId}
          onRefresh={() => void loadAiLogsForRun(selectedAiRunId, aiLogsPage)}
          onPageChange={setAiLogsPage}
          onOpenMatchById={handleOpenMatchById}
        />
      )}

      {subTab === 'queue' && (
        <>
          {/* Review Queue Filters & Tabs */}
          <div className="rq-toolbar">
            <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:flex lg:flex-1 lg:items-center">
                <div className="relative flex-1 lg:max-w-sm">
                  <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#A7A69E]" />
                  <input
                    type="search"
                    value={searchQuery}
                    onChange={(e) => handleFilterChange(() => setSearchQuery(e.target.value))}
                    placeholder="Search description, counterparty, reference, or ID..."
                    aria-label="Search matches"
                    className="rq-input-search"
                  />
                </div>

                <select
                  aria-label="Filter by matching stage"
                  value={stageFilter}
                  onChange={(e) =>
                    handleFilterChange(() => setStageFilter(e.target.value as MatchStageFilter))
                  }
                  className="rq-select w-full lg:w-[200px]"
                >
                  {MATCH_STAGE_OPTIONS.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.label}
                    </option>
                  ))}
                </select>

                <div className="flex items-center gap-2">
                  <label htmlFor="min-confidence-filter" className="text-xs text-[#A7A69E] whitespace-nowrap">
                    Min %
                  </label>
                  <input
                    id="min-confidence-filter"
                    type="number"
                    min={0}
                    max={100}
                    step={1}
                    value={minConfidenceInput}
                    onChange={(e) => handleFilterChange(() => setMinConfidenceInput(e.target.value))}
                    placeholder="0–100"
                    className="rq-input w-full sm:w-24 font-mono tabular-nums"
                  />
                </div>
              </div>

              {isLiveAuthenticated && (
                <button
                  type="button"
                  disabled={loadingQueue}
                  onClick={() => void loadMatchQueue()}
                  className="rq-btn-secondary"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${loadingQueue ? 'animate-spin' : ''}`} />
                  <span>Refresh Queue</span>
                </button>
              )}
            </div>

            {/* Review Queue Status Tabs */}
            <div
              role="tablist"
              aria-label="Match review queues"
              className="flex flex-wrap items-center gap-1.5 border-t border-[#D6C5A5]/10 pt-3"
            >
              {MATCH_FILTER_TABS.map((tab) => {
                const active = activeTab === tab.id;
                return (
                  <button
                    key={tab.id}
                    role="tab"
                    type="button"
                    aria-selected={active}
                    onClick={() => handleFilterChange(() => setActiveTab(tab.id))}
                    className={`inline-flex h-8 items-center rounded-lg px-3 text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
                      active
                        ? 'bg-[#D6C5A5] text-[#171817]'
                        : 'bg-[#171817] text-[#A7A69E] hover:text-[#F3EBDD]'
                    }`}
                  >
                    {tab.label}
                  </button>
                );
              })}

              {hasActiveFilters && (
                <button
                  type="button"
                  onClick={handleResetFilters}
                  className="ml-auto inline-flex h-8 items-center rounded-lg px-2.5 text-xs text-[#D6C5A5] hover:underline whitespace-nowrap"
                >
                  Clear filters
                </button>
              )}
            </div>

            {latestRun && (
              <div className="flex flex-wrap items-center justify-between gap-x-5 gap-y-2 border-t border-[#D6C5A5]/10 pt-3 text-xs text-[#A7A69E]">
                <div className="flex flex-wrap items-center gap-x-5 gap-y-1">
                  <span>
                    Latest Run:{' '}
                    <span className="font-mono text-[#D6C5A5]">{latestRun.id.slice(0, 8)}</span>
                  </span>
                  <span>
                    Status: <span className="font-mono text-[#F3EBDD]">{latestRun.status}</span>
                  </span>
                  <span className="font-mono tabular-nums">
                    Processed {latestRun.total_processed} · Auto {latestRun.auto_matched_count} · Review{' '}
                    {latestRun.review_count} · Unmatched {latestRun.unmatched_count} · AI Calls{' '}
                    {latestRun.ai_invoked_count}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => handleNavigateToAiLogs(latestRun.id)}
                  className="font-medium text-[#D6C5A5] hover:underline whitespace-nowrap"
                >
                  View Run AI Logs →
                </button>
              </div>
            )}
          </div>

          {queueError && (
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-xl border border-[#B85C52]/45 bg-[#242521] p-4 text-xs text-[#B85C52]">
              <div className="flex items-start gap-2.5 min-w-0">
                <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
                <span className="break-words">{queueError}</span>
              </div>
              <button
                type="button"
                onClick={() => void loadMatchQueue()}
                className="rq-btn-secondary w-full sm:w-auto"
              >
                Retry Query
              </button>
            </div>
          )}

          {/* Match Queue Table */}
          <section className="rq-card overflow-hidden">
            <div className="overflow-x-auto">
              <table className="rq-table">
                <thead className="rq-thead">
                  <tr>
                    <th className="rq-th">Bank Transaction</th>
                    <th className="rq-th">Ledger Candidate</th>
                    <th className="rq-th text-right">Amount</th>
                    <th className="rq-th">Stage</th>
                    <th className="rq-th text-right">Confidence</th>
                    <th className="rq-th">Status</th>
                    <th className="rq-th text-right">Inspect</th>
                  </tr>
                </thead>
                <tbody>
                  {loadingQueue ? (
                    Array.from({ length: 5 }).map((_, idx) => (
                      <tr key={idx} className="border-b border-[#D6C5A5]/8">
                        <td colSpan={7} className="px-4 py-4">
                          <div className="h-4 w-full animate-pulse rounded bg-[#2C2D28]" />
                        </td>
                      </tr>
                    ))
                  ) : localFilteredMatches.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="p-0">
                        <div className="rq-empty-state">
                          <GitCompareArrows className="h-7 w-7 text-[#D6C5A5]/60" />
                          <p className="mt-3 text-sm font-medium text-[#F3EBDD]">
                            No matches in &ldquo;
                            {MATCH_FILTER_TABS.find((t) => t.id === activeTab)?.label}&rdquo;
                          </p>
                          <p className="mt-1 max-w-md text-xs text-[#A7A69E] leading-relaxed">
                            {hasActiveFilters
                              ? 'No records matched your current stage, confidence, or search filters.'
                              : 'Once bank statements and ledger CSVs are imported and Stages 1–4 run on FastAPI + PostgreSQL, match candidates and advisory suggestions appear here.'}
                          </p>
                          <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
                            {hasActiveFilters ? (
                              <button
                                type="button"
                                onClick={handleResetFilters}
                                className="rq-btn-outline-champagne"
                              >
                                Reset Filters
                              </button>
                            ) : (
                              <button
                                type="button"
                                onClick={() => onNavigate('imports')}
                                className="rq-btn-outline-champagne"
                              >
                                Go to Imports
                              </button>
                            )}
                          </div>
                        </div>
                      </td>
                    </tr>
                  ) : (
                    localFilteredMatches.map((m) => {
                      const isSelected = drawerOpen && inspectedMatch?.id === m.id;
                      const parsed = parseMatchEvidence(m);
                      return (
                        <tr
                          key={m.id}
                          tabIndex={0}
                          onClick={() => handleOpenInspector(m)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault();
                              handleOpenInspector(m);
                            }
                          }}
                          className={`cursor-pointer border-b border-[#D6C5A5]/8 transition-colors focus:outline-none focus-visible:bg-[#2E2F29] ${
                            isSelected ? 'bg-[#2E2F29]' : 'hover:bg-[#2C2D28]/60'
                          }`}
                        >
                          <td className="rq-td max-w-[260px]">
                            <div className="truncate font-medium text-[#F3EBDD]">
                              {m.bank_line.description_raw}
                            </div>
                            <div className="mt-0.5 font-mono text-[11px] text-[#A7A69E] truncate">
                              {m.bank_line.tx_date}
                              {m.bank_line.reference_number ? ` · ${m.bank_line.reference_number}` : ''}
                            </div>
                          </td>

                          <td className="rq-td max-w-[220px]">
                            {m.ledger_entry ? (
                              <>
                                <div className="truncate text-[#F3EBDD]">
                                  {m.ledger_entry.counterparty_name}
                                </div>
                                <div className="mt-0.5 font-mono text-[11px] text-[#A7A69E] truncate">
                                  {m.ledger_entry.invoice_reference ?? m.ledger_entry.entry_identifier}
                                </div>
                              </>
                            ) : (
                              <span className="text-[#A7A69E]">No ledger candidate</span>
                            )}
                          </td>

                          <td className="rq-td font-mono text-right tabular-nums text-[#F3EBDD] whitespace-nowrap">
                            <div>{m.bank_line.amount}</div>
                            <div className="mt-0.5 text-[11px] text-[#A7A69E]">
                              {m.bank_line.direction}
                            </div>
                          </td>

                          <td className="rq-td font-mono text-[#D6C5A5] whitespace-nowrap">
                            {formatMatchStageLabel(m.match_stage)}
                          </td>

                          <td className="rq-td font-mono text-right tabular-nums whitespace-nowrap">
                            {m.match_stage === 'manual' ? (
                              <>
                                <div className="text-[#D6C5A5]">Manual</div>
                                <div className="mt-0.5 text-[11px] text-[#A7A69E]">
                                  Human confirmed ({parsed.backendConfidenceScore.toFixed(0)})
                                </div>
                              </>
                            ) : (
                              <>
                                <div className="text-[#F3EBDD]">
                                  {parsed.backendConfidenceScore.toFixed(1)}%
                                </div>
                                {parsed.modelConfidenceScore !== null && (
                                  <div className="mt-0.5 text-[11px] text-[#D6C5A5]">
                                    Model {parsed.modelConfidenceScore.toFixed(1)}%
                                  </div>
                                )}
                              </>
                            )}
                          </td>

                          <td
                            className={`rq-td whitespace-nowrap font-medium ${statusTextClass(
                              m.status
                            )}`}
                          >
                            {formatMatchStatusLabel(m.status)}
                          </td>

                          <td className="rq-td text-right whitespace-nowrap">
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                handleOpenInspector(m);
                              }}
                              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#D6C5A5]/25 bg-[#171817] px-3 text-xs font-medium text-[#D6C5A5] hover:border-[#D6C5A5]/55 hover:bg-[#242521] transition-colors"
                            >
                              <Eye className="h-3.5 w-3.5" />
                              <span>Inspect</span>
                            </button>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>

            {/* Pagination Bar */}
            <div className="flex flex-col gap-3 border-t border-[#D6C5A5]/10 bg-[#1D1E1B] px-4 py-3 sm:flex-row sm:items-center sm:justify-between text-xs text-[#A7A69E]">
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-mono tabular-nums">
                  Page {page + 1} · Showing{' '}
                  {localFilteredMatches.length === 0
                    ? '0'
                    : `${page * pageSize + 1}–${page * pageSize + localFilteredMatches.length}`}
                  {totalLocalFiltered !== null ? ` of ${totalLocalFiltered}` : ''}
                </span>
                <label className="inline-flex items-center gap-2">
                  <span>Rows:</span>
                  <select
                    aria-label="Rows per page"
                    value={pageSize}
                    onChange={(e) => {
                      setPageSize(Number(e.target.value));
                      setPage(0);
                    }}
                    className="rq-select h-8 px-2 text-xs font-mono"
                  >
                    <option value={25}>25</option>
                    <option value={50}>50</option>
                    <option value={100}>100</option>
                  </select>
                </label>
              </div>

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={!hasPreviousPage || loadingQueue}
                  onClick={() => setPage((p) => Math.max(0, p - 1))}
                  className="rq-btn-secondary h-8 px-3"
                >
                  <ChevronLeft className="h-3.5 w-3.5" />
                  <span>Previous</span>
                </button>
                <button
                  type="button"
                  disabled={!hasNextPage || loadingQueue}
                  onClick={() => setPage((p) => p + 1)}
                  className="rq-btn-secondary h-8 px-3"
                >
                  <span>Next</span>
                  <ChevronRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </section>
        </>
      )}

      <MatchInspectorDrawer
        match={inspectedMatch}
        open={drawerOpen}
        baseCurrency={baseCurrency}
        userRole={userRole}
        isLiveAuthenticated={isLiveAuthenticated}
        requireDecisionReasonPolicy={requireDecisionReasonPolicy}
        onClose={() => setDrawerOpen(false)}
        onConfirm={handleConfirmMatch}
        onReject={handleRejectMatch}
        onStartManualLink={canManualLink ? (bankLine) => handleOpenManualMatch(bankLine) : undefined}
        relatedAiLog={inspectedMatchAiLog}
        loadingAiLog={loadingMatchAiLog}
        onInspectAiLog={(log) => {
          if (log.run_id) {
            handleNavigateToAiLogs(log.run_id, log.id);
          } else {
            setDrawerOpen(false);
            setSubTab('ai_logs');
            setSelectedAiLogId(log.id);
          }
        }}
      />

      <ManualMatchModal
        open={manualModalOpen}
        initialBankLine={manualInitialBankLine}
        previewTransactions={previewTransactions}
        previewLedgerEntries={previewLedgerEntries}
        session={session}
        baseCurrency={baseCurrency}
        onClose={() => setManualModalOpen(false)}
        onSuccess={handleManualMatchSuccess}
      />
    </div>
  );
};
