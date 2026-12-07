import type {
  AuditActorType,
  AuditEventListParams,
  AuditEventRecord,
  WorkspaceRole,
} from '../types/reconciliation';

export interface AuditTrailFilters {
  q: string;
  entity_type: string;
  action: string;
  actor_type: '' | AuditActorType;
  actor_user_id: string;
  date_from: string;
  date_to: string;
  limit: number;
  offset: number;
}

export const DEFAULT_AUDIT_FILTERS: AuditTrailFilters = {
  q: '',
  entity_type: '',
  action: '',
  actor_type: '',
  actor_user_id: '',
  date_from: '',
  date_to: '',
  limit: 25,
  offset: 0,
};

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function validateAuditFilters(filters: AuditTrailFilters): string | null {
  const from = filters.date_from.trim();
  const to = filters.date_to.trim();
  const actorUserId = filters.actor_user_id.trim();

  if (from && !ISO_DATE_RE.test(from)) {
    return 'Audit start date must use YYYY-MM-DD format.';
  }
  if (to && !ISO_DATE_RE.test(to)) {
    return 'Audit end date must use YYYY-MM-DD format.';
  }
  if (from && to && from > to) {
    return 'Audit start date cannot be after end date.';
  }
  if (actorUserId && !UUID_RE.test(actorUserId)) {
    return 'Actor user ID filter must be a valid UUID.';
  }
  return null;
}

export function buildAuditQueryParams(filters: AuditTrailFilters): AuditEventListParams {
  const limit = Math.min(Math.max(Math.trunc(filters.limit || 25), 1), 200);
  const offset = Math.max(Math.trunc(filters.offset || 0), 0);

  return {
    q: filters.q.trim() || undefined,
    entity_type: filters.entity_type.trim() || undefined,
    action: filters.action.trim() || undefined,
    actor_type: filters.actor_type || undefined,
    actor_user_id: filters.actor_user_id.trim() || undefined,
    date_from: filters.date_from.trim() || undefined,
    date_to: filters.date_to.trim() || undefined,
    limit,
    offset,
  };
}

export function hasActiveAuditFilters(filters: AuditTrailFilters): boolean {
  return Boolean(
    filters.q.trim() ||
      filters.entity_type.trim() ||
      filters.action.trim() ||
      filters.actor_type ||
      filters.actor_user_id.trim() ||
      filters.date_from.trim() ||
      filters.date_to.trim()
  );
}

export function canRoleInspectFullAuditDiff(role: WorkspaceRole | null | undefined): boolean {
  return role === 'owner' || role === 'accountant' || role === 'reviewer';
}

export function isAuditPayloadRedacted(
  event: AuditEventRecord,
  role?: WorkspaceRole | null
): boolean {
  if (event.payload_redacted) return true;
  if (role === 'viewer') return true;
  return false;
}

export interface AuditActorPresentation {
  primaryLabel: string;
  secondaryLabel: string | null;
  badgeText: string;
  badgeClass: string;
}

export function formatAuditActorPresentation(event: AuditEventRecord): AuditActorPresentation {
  const status =
    event.actor_status ??
    (event.actor_type === 'system' || (!event.actor_user_id && !event.actor_email)
      ? 'system'
      : 'user');

  if (status === 'system') {
    return {
      primaryLabel: event.actor_display || 'System pipeline',
      secondaryLabel: 'Automated worker / system event',
      badgeText: 'System',
      badgeClass: 'border-[#D6C5A5]/25 bg-[#D6C5A5]/10 text-[#D6C5A5]',
    };
  }

  if (status === 'deleted_user') {
    return {
      primaryLabel: event.actor_display || 'Deleted user',
      secondaryLabel: event.actor_user_id ? `Former user ${event.actor_user_id.slice(0, 8)}...` : 'Account removed',
      badgeText: 'Deleted User',
      badgeClass: 'border-[#C79248]/35 bg-[#C79248]/12 text-[#C79248]',
    };
  }

  return {
    primaryLabel: event.actor_email || event.actor_display || 'Workspace user',
    secondaryLabel: event.actor_user_id ? `ID ${event.actor_user_id.slice(0, 8)}...` : null,
    badgeText: 'User',
    badgeClass: 'border-[#4F8A6B]/35 bg-[#4F8A6B]/12 text-[#4F8A6B]',
  };
}

export interface AuditPaginationMeta {
  page: number;
  totalPages: number;
  startRow: number;
  endRow: number;
  hasPrev: boolean;
  hasNext: boolean;
}

export function computeAuditPaginationMeta(
  total: number,
  limit: number,
  offset: number
): AuditPaginationMeta {
  const safeLimit = Math.max(1, Math.trunc(limit || 25));
  const safeOffset = Math.max(0, Math.trunc(offset || 0));
  const safeTotal = Math.max(0, Math.trunc(total || 0));

  const page = Math.floor(safeOffset / safeLimit) + 1;
  const totalPages = safeTotal === 0 ? 1 : Math.ceil(safeTotal / safeLimit);
  const startRow = safeTotal === 0 ? 0 : safeOffset + 1;
  const endRow = safeTotal === 0 ? 0 : Math.min(safeOffset + safeLimit, safeTotal);

  return {
    page,
    totalPages,
    startRow,
    endRow,
    hasPrev: safeOffset > 0,
    hasNext: safeOffset + safeLimit < safeTotal,
  };
}

export function formatAuditTimestamp(isoString: string): string {
  if (!isoString) return '—';
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) return isoString;
  return parsed.toISOString().replace('T', ' ').slice(0, 19) + ' UTC';
}
