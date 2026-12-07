import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Lock,
  RefreshCw,
  Search,
} from 'lucide-react';
import { ApiError, apiClient } from '../services/apiClient';
import {
  type AuditTrailFilters,
  DEFAULT_AUDIT_FILTERS,
  buildAuditQueryParams,
  computeAuditPaginationMeta,
  formatAuditActorPresentation,
  formatAuditTimestamp,
  hasActiveAuditFilters,
  isAuditPayloadRedacted,
  validateAuditFilters,
} from '../services/auditTrailState';
import { shouldCommitHydration } from '../services/workspaceState';
import type {
  AuditActorType,
  AuditEventRecord,
  WorkspaceRole,
} from '../types/reconciliation';

interface AuditTrailViewProps {
  workspaceId: string | null;
  userRole: WorkspaceRole | null;
  isLiveConfigured: boolean;
  isAuthenticated: boolean;
  previewEvents?: AuditEventRecord[];
}

const KNOWN_AUDIT_ACTIONS = [
  'statement.imported',
  'reconciliation.queued',
  'reconciliation.completed',
  'reconciliation.failed',
  'reconciliation.ai_queued',
  'reconciliation.ai_retry_scheduled',
  'reconciliation.ai_completed',
  'reconciliation.ai_dispatch_failed',
  'match.auto_matched',
  'match.ai_suggested',
  'match.ai_review_suggested',
  'match.ai_conflict_downgraded',
  'match.ai_no_match',
  'match.ai_failed',
  'match.confirmed',
  'match.rejected',
  'match.manual_created',
  'match.superseded',
  'workspace.created',
  'workspace.settings_updated',
];

export const AuditTrailView: React.FC<AuditTrailViewProps> = ({
  workspaceId,
  userRole,
  isLiveConfigured,
  isAuthenticated,
  previewEvents = [],
}) => {
  const isLiveSession = isLiveConfigured && isAuthenticated;
  const isViewer = userRole === 'viewer';

  const [draftFilters, setDraftFilters] = useState<AuditTrailFilters>(DEFAULT_AUDIT_FILTERS);
  const [appliedFilters, setAppliedFilters] = useState<AuditTrailFilters>(DEFAULT_AUDIT_FILTERS);
  const [validationError, setValidationError] = useState<string | null>(null);

  const [events, setEvents] = useState<AuditEventRecord[]>(previewEvents);
  const [total, setTotal] = useState(previewEvents.length);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const requestSeqRef = useRef(0);
  const activeWorkspaceRef = useRef<string | null>(workspaceId);

  const fetchAuditEvents = useCallback(
    async (filters: AuditTrailFilters, targetWorkspaceId: string | null) => {
      const seq = ++requestSeqRef.current;

      if (!isLiveSession || !targetWorkspaceId) {
        setIsLoading(false);
        setLoadError(null);
        setEvents([]);
        setTotal(0);
        return;
      }

      setIsLoading(true);
      setLoadError(null);

      try {
        const res = await apiClient.listAuditEvents(buildAuditQueryParams(filters));
        if (
          !shouldCommitHydration({
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            targetWorkspaceId,
            activeWorkspaceId: activeWorkspaceRef.current,
          })
        ) {
          return;
        }
        setEvents(res.items);
        setTotal(res.total);
      } catch (err) {
        if (
          !shouldCommitHydration({
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            targetWorkspaceId,
            activeWorkspaceId: activeWorkspaceRef.current,
          })
        ) {
          return;
        }
        const message =
          err instanceof ApiError
            ? err.message
            : err instanceof Error
            ? err.message
            : 'Unable to load workspace audit events.';
        setLoadError(message);
      } finally {
        if (
          shouldCommitHydration({
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            targetWorkspaceId,
            activeWorkspaceId: activeWorkspaceRef.current,
          })
        ) {
          setIsLoading(false);
        }
      }
    },
    [isLiveSession]
  );

  useEffect(() => {
    activeWorkspaceRef.current = workspaceId;
    requestSeqRef.current += 1;

    setDraftFilters(DEFAULT_AUDIT_FILTERS);
    setAppliedFilters(DEFAULT_AUDIT_FILTERS);
    setValidationError(null);
    setExpandedId(null);
    setEvents([]);
    setTotal(0);
    setLoadError(null);

    void fetchAuditEvents(DEFAULT_AUDIT_FILTERS, workspaceId);
  }, [workspaceId, isLiveSession, fetchAuditEvents]);

  const applyFilterState = (nextFilters: AuditTrailFilters) => {
    const validation = validateAuditFilters(nextFilters);
    if (validation) {
      setValidationError(validation);
      return;
    }
    setValidationError(null);
    setExpandedId(null);
    setAppliedFilters(nextFilters);
    void fetchAuditEvents(nextFilters, workspaceId);
  };

  const handleSubmitFilters = (e: React.FormEvent) => {
    e.preventDefault();
    applyFilterState({ ...draftFilters, offset: 0 });
  };

  const handleResetFilters = () => {
    setDraftFilters(DEFAULT_AUDIT_FILTERS);
    setValidationError(null);
    setExpandedId(null);
    setAppliedFilters(DEFAULT_AUDIT_FILTERS);
    void fetchAuditEvents(DEFAULT_AUDIT_FILTERS, workspaceId);
  };

  const handlePageChange = (nextOffset: number) => {
    const paged: AuditTrailFilters = { ...appliedFilters, offset: Math.max(0, nextOffset) };
    setDraftFilters((prev) => ({ ...prev, offset: paged.offset }));
    setAppliedFilters(paged);
    setExpandedId(null);
    void fetchAuditEvents(paged, workspaceId);
  };

  const handleLimitChange = (nextLimit: number) => {
    const updated: AuditTrailFilters = { ...appliedFilters, limit: nextLimit, offset: 0 };
    setDraftFilters((prev) => ({ ...prev, limit: nextLimit, offset: 0 }));
    applyFilterState(updated);
  };

  const pagination = computeAuditPaginationMeta(total, appliedFilters.limit, appliedFilters.offset);
  const filtersActive = hasActiveAuditFilters(appliedFilters);

  return (
    <div className="space-y-5">
      {isViewer && (
        <div
          data-testid="viewer-audit-notice"
          className="flex items-start gap-2.5 rounded-xl border border-[#D6C5A5]/25 bg-[#242521] px-4 py-3 text-xs text-[#A7A69E]"
        >
          <Lock className="mt-0.5 h-4 w-4 shrink-0 text-[#D6C5A5]" />
          <span>
            Viewer permissions allow inspection of audit event timestamps, actions, entity references, and actor attribution. Full before/after field diffs and internal decision reasons are redacted by the backend.
          </span>
        </div>
      )}

      {/* Server-side Filter Toolbar */}
      <form onSubmit={handleSubmitFilters} className="rq-toolbar space-y-3">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-12">
          <div className="relative md:col-span-4">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#A7A69E]" />
            <input
              type="search"
              value={draftFilters.q}
              onChange={(e) => setDraftFilters((prev) => ({ ...prev, q: e.target.value }))}
              placeholder={
                isViewer
                  ? 'Search action, entity, ID, or actor email...'
                  : 'Search action, entity, ID, actor email, or reason...'
              }
              aria-label="Search audit events"
              className="rq-input-search"
            />
          </div>

          <select
            value={draftFilters.entity_type}
            onChange={(e) => setDraftFilters((prev) => ({ ...prev, entity_type: e.target.value }))}
            aria-label="Filter by entity type"
            className="rq-select md:col-span-2"
          >
            <option value="">All Entity Types</option>
            <option value="statement">Imports / Statements</option>
            <option value="reconciliation_run">Reconciliation Runs</option>
            <option value="match">Matches</option>
            <option value="workspace">Workspace Settings</option>
          </select>

          <div className="md:col-span-2">
            <input
              type="text"
              list="audit-action-suggestions"
              value={draftFilters.action}
              onChange={(e) => setDraftFilters((prev) => ({ ...prev, action: e.target.value }))}
              placeholder="Exact action..."
              aria-label="Filter by exact action"
              className="rq-input font-mono"
            />
            <datalist id="audit-action-suggestions">
              {KNOWN_AUDIT_ACTIONS.map((act) => (
                <option key={act} value={act} />
              ))}
            </datalist>
          </div>

          <select
            value={draftFilters.actor_type}
            onChange={(e) =>
              setDraftFilters((prev) => ({
                ...prev,
                actor_type: e.target.value as '' | AuditActorType,
              }))
            }
            aria-label="Filter by actor type"
            className="rq-select md:col-span-2"
          >
            <option value="">All Actors</option>
            <option value="user">User Actions</option>
            <option value="system">System Pipeline</option>
          </select>

          <input
            type="text"
            value={draftFilters.actor_user_id}
            onChange={(e) =>
              setDraftFilters((prev) => ({ ...prev, actor_user_id: e.target.value }))
            }
            placeholder="Actor User UUID (opt)"
            aria-label="Filter by actor user UUID"
            className="rq-input font-mono md:col-span-2"
          />
        </div>

        <div className="flex flex-col gap-3 border-t border-[#D6C5A5]/10 pt-3 sm:flex-row sm:items-end sm:justify-between">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 sm:flex sm:items-end sm:gap-3">
            <div>
              <label htmlFor="audit-date-from" className="block text-[11px] text-[#A7A69E]">
                From Date (UTC)
              </label>
              <input
                id="audit-date-from"
                type="date"
                value={draftFilters.date_from}
                onChange={(e) =>
                  setDraftFilters((prev) => ({ ...prev, date_from: e.target.value }))
                }
                className="rq-input mt-1 font-mono"
              />
            </div>

            <div>
              <label htmlFor="audit-date-to" className="block text-[11px] text-[#A7A69E]">
                To Date (UTC)
              </label>
              <input
                id="audit-date-to"
                type="date"
                value={draftFilters.date_to}
                onChange={(e) => setDraftFilters((prev) => ({ ...prev, date_to: e.target.value }))}
                className="rq-input mt-1 font-mono"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <select
              value={appliedFilters.limit}
              onChange={(e) => handleLimitChange(Number(e.target.value))}
              aria-label="Events per page"
              className="rq-select"
            >
              <option value={25}>25 / page</option>
              <option value={50}>50 / page</option>
              <option value={100}>100 / page</option>
            </select>

            {(filtersActive ||
              draftFilters.q ||
              draftFilters.entity_type ||
              draftFilters.action ||
              draftFilters.actor_type ||
              draftFilters.actor_user_id ||
              draftFilters.date_from ||
              draftFilters.date_to) && (
              <button
                type="button"
                onClick={handleResetFilters}
                disabled={isLoading}
                className="rq-btn-secondary"
              >
                <span>Clear Filters</span>
              </button>
            )}

            <button type="submit" disabled={isLoading} className="rq-btn-primary">
              <span>{isLoading ? 'Filtering...' : 'Apply Filters'}</span>
            </button>
          </div>
        </div>
      </form>

      {validationError && (
        <div className="rounded-lg border border-[#C79248]/40 bg-[#242521] px-4 py-2.5 text-xs text-[#C79248]">
          {validationError}
        </div>
      )}

      {loadError && (
        <div
          role="alert"
          className="flex flex-col gap-3 rounded-xl border border-[#B85C52]/40 bg-[#242521] px-4 py-3 text-xs sm:flex-row sm:items-center sm:justify-between"
        >
          <div className="flex items-start gap-2 text-[#B85C52]">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{loadError}</span>
          </div>
          <button
            type="button"
            onClick={() => void fetchAuditEvents(appliedFilters, workspaceId)}
            className="rq-btn-secondary self-start sm:self-auto"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            <span>Retry</span>
          </button>
        </div>
      )}

      {/* Immutable Audit Events Table */}
      <section className="rq-card overflow-hidden">
        <div className="overflow-x-auto">
          <table className="rq-table">
            <thead className="rq-thead">
              <tr>
                <th className="rq-th">Timestamp</th>
                <th className="rq-th">Action &amp; Entity</th>
                <th className="rq-th">Actor Attribution</th>
                <th className="rq-th">Summary</th>
                <th className="rq-th">Reason / Payload</th>
                <th className="rq-th text-right">Details</th>
              </tr>
            </thead>
            <tbody>
              {isLoading ? (
                <tr>
                  <td colSpan={6} className="py-12 text-center text-xs text-[#A7A69E]">
                    Loading immutable audit events from backend...
                  </td>
                </tr>
              ) : events.length === 0 ? (
                <tr>
                  <td colSpan={6} className="p-0">
                    <div className="rq-empty-state">
                      <Activity className="h-7 w-7 text-[#D6C5A5]/60" />
                      <p className="mt-3 text-sm font-medium text-[#F3EBDD]">
                        {filtersActive
                          ? 'No audit events match the active filters'
                          : 'Audit log is empty'}
                      </p>
                      <p className="mt-1 max-w-md text-xs text-[#A7A69E] leading-relaxed">
                        {filtersActive
                          ? 'Adjust or clear your search, actor, entity, or date filters to view earlier records.'
                          : isLiveSession
                          ? 'Imports, reconciliation runs, match decisions, and workspace updates append immutably here.'
                          : 'Connect a live FastAPI backend and sign in to inspect persisted workspace audit logs.'}
                      </p>
                      {filtersActive && (
                        <button
                          type="button"
                          onClick={handleResetFilters}
                          className="rq-btn-secondary mt-4"
                        >
                          Reset Audit Filters
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ) : (
                events.map((ev) => {
                  const actor = formatAuditActorPresentation(ev);
                  const redacted = isAuditPayloadRedacted(ev, userRole);
                  const isExpanded = expandedId === ev.id;

                  return (
                    <React.Fragment key={ev.id}>
                      <tr className="border-b border-[#D6C5A5]/8 hover:bg-[#2C2D28]/60">
                        <td className="rq-td font-mono tabular-nums text-[#A7A69E] whitespace-nowrap">
                          {formatAuditTimestamp(ev.created_at)}
                        </td>
                        <td className="rq-td whitespace-nowrap">
                          <div className="font-mono text-[#D6C5A5]">{ev.action}</div>
                          <div className="mt-0.5 text-[11px] text-[#A7A69E]">
                            {ev.entity_type} ·{' '}
                            <span className="font-mono">{ev.entity_id.slice(0, 8)}...</span>
                          </div>
                        </td>
                        <td className="rq-td whitespace-nowrap">
                          <div className="flex items-center gap-2">
                            <span
                              className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${actor.badgeClass}`}
                            >
                              {actor.badgeText}
                            </span>
                            <span className="text-[#F3EBDD]">{actor.primaryLabel}</span>
                          </div>
                          {actor.secondaryLabel && (
                            <div className="mt-0.5 text-[11px] text-[#A7A69E]">
                              {actor.secondaryLabel}
                            </div>
                          )}
                        </td>
                        <td className="rq-td text-[#F3EBDD] max-w-xs">
                          <div className="truncate">{ev.summary || `${ev.entity_type} · ${ev.action}`}</div>
                        </td>
                        <td className="rq-td max-w-xs">
                          {redacted ? (
                            <span className="inline-flex items-center gap-1 text-[11px] text-[#A7A69E]">
                              <Lock className="h-3 w-3 text-[#D6C5A5]/70" />
                              Redacted (viewer)
                            </span>
                          ) : (
                            <div className="space-y-0.5">
                              <div className="truncate text-[#A7A69E]">
                                {ev.reason || '—'}
                              </div>
                              {(ev.previous_value || ev.updated_value) && (
                                <div className="font-mono text-[10px] text-[#D6C5A5]">
                                  Diff attached
                                </div>
                              )}
                            </div>
                          )}
                        </td>
                        <td className="rq-td text-right whitespace-nowrap">
                          <button
                            type="button"
                            onClick={() => setExpandedId(isExpanded ? null : ev.id)}
                            aria-expanded={isExpanded}
                            className="inline-flex items-center gap-1 rounded border border-[#D6C5A5]/25 px-2.5 py-1 text-[11px] text-[#D6C5A5] hover:border-[#D6C5A5]/60"
                          >
                            <span>{isExpanded ? 'Hide' : 'Inspect'}</span>
                            {isExpanded ? (
                              <ChevronUp className="h-3 w-3" />
                            ) : (
                              <ChevronDown className="h-3 w-3" />
                            )}
                          </button>
                        </td>
                      </tr>

                      {isExpanded && (
                        <tr className="border-b border-[#D6C5A5]/12 bg-[#171817]">
                          <td colSpan={6} className="px-4 py-4">
                            <div className="space-y-3 text-xs">
                              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3 text-[11px]">
                                <div>
                                  <span className="text-[#A7A69E]">Event ID: </span>
                                  <span className="font-mono text-[#F3EBDD]">{ev.id}</span>
                                </div>
                                <div>
                                  <span className="text-[#A7A69E]">Entity ID: </span>
                                  <span className="font-mono text-[#F3EBDD]">{ev.entity_id}</span>
                                </div>
                                <div>
                                  <span className="text-[#A7A69E]">Actor Status: </span>
                                  <span className="font-mono text-[#D6C5A5]">
                                    {ev.actor_status ?? ev.actor_type ?? 'system'}
                                  </span>
                                </div>
                              </div>

                              {redacted ? (
                                <div className="flex items-center gap-2 rounded-lg border border-[#D6C5A5]/20 bg-[#242521] px-3.5 py-2.5 text-xs text-[#A7A69E]">
                                  <Lock className="h-3.5 w-3.5 shrink-0 text-[#D6C5A5]" />
                                  <span>
                                    Before/after state diffs and internal decision reasons are omitted for viewer access.
                                  </span>
                                </div>
                              ) : (
                                <>
                                  {ev.reason && (
                                    <div className="rounded-lg border border-[#D6C5A5]/15 bg-[#242521] px-3.5 py-2.5">
                                      <div className="text-[11px] font-medium text-[#D6C5A5]">
                                        Decision / Mutation Reason
                                      </div>
                                      <p className="mt-1 text-xs text-[#F3EBDD] whitespace-pre-wrap">
                                        {ev.reason}
                                      </p>
                                    </div>
                                  )}

                                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                                    <div className="rounded-lg border border-[#D6C5A5]/12 bg-[#242521] p-3">
                                      <div className="text-[11px] font-medium text-[#A7A69E]">
                                        Previous Value
                                      </div>
                                      <pre className="mt-1.5 overflow-x-auto font-mono text-[11px] text-[#A7A69E]">
                                        {ev.previous_value
                                          ? JSON.stringify(ev.previous_value, null, 2)
                                          : 'null'}
                                      </pre>
                                    </div>
                                    <div className="rounded-lg border border-[#D6C5A5]/12 bg-[#242521] p-3">
                                      <div className="text-[11px] font-medium text-[#D6C5A5]">
                                        Updated Value
                                      </div>
                                      <pre className="mt-1.5 overflow-x-auto font-mono text-[11px] text-[#F3EBDD]">
                                        {ev.updated_value
                                          ? JSON.stringify(ev.updated_value, null, 2)
                                          : 'null'}
                                      </pre>
                                    </div>
                                  </div>
                                </>
                              )}
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* Server-Side Pagination Footer */}
        <div className="flex flex-col gap-3 border-t border-[#D6C5A5]/10 bg-[#1D1E1B] px-4 py-3 text-xs sm:flex-row sm:items-center sm:justify-between">
          <div className="text-[#A7A69E] tabular-nums">
            Showing <span className="font-mono text-[#F3EBDD]">{pagination.startRow}</span>–
            <span className="font-mono text-[#F3EBDD]">{pagination.endRow}</span> of{' '}
            <span className="font-mono text-[#F3EBDD]">{total.toLocaleString()}</span> audit events
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={isLoading || !pagination.hasPrev}
              onClick={() => handlePageChange(appliedFilters.offset - appliedFilters.limit)}
              className="rq-btn-secondary h-8 px-3"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
              <span>Previous</span>
            </button>
            <span className="px-2 font-mono text-[11px] text-[#A7A69E] tabular-nums">
              Page {pagination.page} / {pagination.totalPages}
            </span>
            <button
              type="button"
              disabled={isLoading || !pagination.hasNext}
              onClick={() => handlePageChange(appliedFilters.offset + appliedFilters.limit)}
              className="rq-btn-secondary h-8 px-3"
            >
              <span>Next</span>
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </section>
    </div>
  );
};
