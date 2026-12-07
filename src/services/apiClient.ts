import type {
  AIAssistDispatchResponse,
  AISuggestionLogRecord,
  AppVersionResponse,
  AuditEventListParams,
  AuditEventListResponse,
  AuditEventRecord,
  AuthMeResponse,
  BankLine,
  HealthStatusResponse,
  ImportRecord,
  ImportSourceType,
  LedgerEntry,
  LedgerQueryParams,
  MatchQueryParams,
  MatchRecord,
  MatchStatus,
  PaginationParams,
  ReconciliationRun,
  ReconciliationSummary,
  ReportExportParams,
  ReportExportResult,
  ServerCsvPreview,
  SummaryQueryParams,
  TransactionQueryParams,
  UserProfile,
  WorkspaceMembership,
  WorkspaceRole,
  WorkspaceSettings,
} from '../types/reconciliation';
import {
  createEmptySummary,
  normalizeReconciliationSummary,
  parseContentDispositionFilename,
  sanitizeDownloadFilename,
} from './reportingViewModel';
import { parseAiSuggestionLog, parseReconciliationRun } from './runMonitoring';

export interface AuthSession {
  accessToken: string;
  refreshToken: string;
  userId: string;
  userEmail: string;
  userFullName: string;
  workspaceId: string;
  workspaceName: string;
  businessName: string;
  role: WorkspaceRole;
  workspaces: WorkspaceMembership[];
}

export interface BackendConnectionStatus {
  mode: 'phase_2_preview' | 'fastapi_live';
  apiBaseUrl: string | null;
  fastapiConnected: boolean;
  servicesConfigured: {
    postgresql: boolean;
    redisCelery: boolean;
    jwtAuth: boolean;
    geminiStage4: boolean;
  };
  message: string;
}

export type ApiErrorKind =
  | 'unauthorized'
  | 'forbidden'
  | 'conflict'
  | 'validation'
  | 'rate_limited'
  | 'network'
  | 'not_configured'
  | 'server'
  | 'http';

export class ApiError extends Error {
  readonly status: number | null;
  readonly kind: ApiErrorKind;
  readonly detail: unknown;

  constructor(
    message: string,
    options: { status: number | null; kind: ApiErrorKind; detail?: unknown }
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = options.status;
    this.kind = options.kind;
    this.detail = options.detail;
  }
}

interface TokenApiResponse {
  access_token: string;
  refresh_token: string;
  token_type?: string;
  user: UserProfile;
  workspaces: WorkspaceMembership[];
}

interface WorkspaceSettingsApiResponse {
  workspace_id: string;
  name: string;
  business_name: string;
  base_currency: string;
  date_format: string;
  date_window_days: number;
  fuzzy_threshold: number | string;
  auto_match_threshold: number | string;
  ambiguity_gap_threshold?: number | string;
  ai_suggested_threshold?: number | string;
  ai_review_threshold?: number | string;
  require_2fa_for_confirm?: boolean;
}

type SessionListener = (session: AuthSession | null, expiredNotice?: string) => void;

const CONFIGURED_API_BASE =
  (typeof import.meta !== 'undefined' &&
    (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_API_BASE_URL) ||
  null;

export interface FrontendBuildMetadata {
  version: string;
  gitSha: string;
  buildDate: string;
}

export function getBuildMetadata(): FrontendBuildMetadata {
  const env =
    typeof import.meta !== 'undefined'
      ? (import.meta as unknown as { env?: Record<string, string> }).env
      : undefined;
  return {
    version: env?.VITE_APP_VERSION?.trim() || '0.3.0',
    gitSha: env?.VITE_GIT_SHA?.trim() || 'unknown',
    buildDate: env?.VITE_BUILD_DATE?.trim() || 'unknown',
  };
}

const AUTH_EXPIRED_ENDPOINTS = new Set(['/auth/login', '/auth/register', '/auth/refresh']);

function classifyHttpStatus(httpStatus: number): ApiErrorKind {
  if (httpStatus === 401) return 'unauthorized';
  if (httpStatus === 403) return 'forbidden';
  if (httpStatus === 409) return 'conflict';
  if (httpStatus === 422) return 'validation';
  if (httpStatus === 429) return 'rate_limited';
  if (httpStatus >= 500) return 'server';
  return 'http';
}

function extractErrorDetail(body: unknown, fallbackStatus: number): { message: string; detail: unknown } {
  if (!body || typeof body !== 'object') {
    return { message: `Request failed with status ${fallbackStatus}`, detail: body };
  }
  const rawDetail = (body as { detail?: unknown }).detail;
  if (typeof rawDetail === 'string' && rawDetail.trim()) {
    return { message: rawDetail, detail: rawDetail };
  }
  if (Array.isArray(rawDetail)) {
    const messages = rawDetail
      .map((item) => {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object') {
          const msg = (item as { msg?: unknown }).msg;
          const loc = Array.isArray((item as { loc?: unknown }).loc)
            ? ((item as { loc: unknown[] }).loc.slice(1).join('.') || '')
            : '';
          if (typeof msg === 'string') {
            return loc ? `${loc}: ${msg}` : msg;
          }
        }
        return null;
      })
      .filter((v): v is string => Boolean(v));
    if (messages.length > 0) {
      return { message: messages.join('; '), detail: rawDetail };
    }
  }
  if (rawDetail && typeof rawDetail === 'object') {
    const msg = (rawDetail as { message?: unknown }).message;
    if (typeof msg === 'string' && msg.trim()) {
      return { message: msg, detail: rawDetail };
    }
  }
  return { message: `Request failed with status ${fallbackStatus}`, detail: rawDetail ?? body };
}

export function buildQueryString(params: Record<string, string | number | boolean | undefined | null>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    if (typeof value === 'string') {
      const trimmed = value.trim();
      if (!trimmed) continue;
      search.set(key, trimmed);
      continue;
    }
    search.set(key, String(value));
  }
  const encoded = search.toString();
  return encoded ? `?${encoded}` : '';
}

function normalizeMatchRecord(raw: MatchRecord): MatchRecord {
  return {
    ...raw,
    confidence_score: Number(raw.confidence_score),
  };
}

function normalizeAiLog(raw: AISuggestionLogRecord): AISuggestionLogRecord {
  return parseAiSuggestionLog(raw);
}

/**
 * Typed REST client mapped 1:1 to FastAPI `/api/v1/*` routes.
 * Holds any live JWT access/refresh tokens strictly in JS memory (never localStorage/sessionStorage).
 * When `VITE_API_BASE_URL` is unset in preview mode, backend-mutating calls fail explicitly
 * rather than fabricating persisted records.
 */
export class ReconcileApiClient {
  readonly baseUrl: string | null;
  private readonly fetchImpl: typeof fetch;
  private session: AuthSession | null = null;
  private refreshPromise: Promise<AuthSession> | null = null;
  private sessionListener: SessionListener | null = null;
  private latestHealth: HealthStatusResponse | null = null;

  constructor(baseUrl: string | null = CONFIGURED_API_BASE, fetchImpl?: typeof fetch) {
    this.baseUrl = baseUrl && baseUrl.trim().length > 0 ? baseUrl.replace(/\/$/, '') : null;
    this.fetchImpl =
      fetchImpl ??
      ((...args: Parameters<typeof fetch>) => globalThis.fetch(...args));
  }

  get isLiveConfigured(): boolean {
    return this.baseUrl !== null;
  }

  get activeSession(): AuthSession | null {
    return this.session;
  }

  setOnSessionChange(listener: SessionListener | null): void {
    this.sessionListener = listener;
  }

  setSession(session: AuthSession | null): void {
    this.session = session;
    if (!session) {
      this.refreshPromise = null;
    }
  }

  getEnvironmentBoundary(): BackendConnectionStatus {
    const live = this.isLiveConfigured && this.session !== null;
    const configured = this.latestHealth?.backend_configured;
    return {
      mode: this.isLiveConfigured ? 'fastapi_live' : 'phase_2_preview',
      apiBaseUrl: this.baseUrl,
      fastapiConnected: live,
      servicesConfigured: {
        postgresql: configured ? configured.database : this.isLiveConfigured,
        redisCelery: configured ? configured.redis_celery : false,
        jwtAuth: configured ? configured.jwt_auth : this.isLiveConfigured,
        geminiStage4: configured ? configured.gemini : false,
      },
      message: this.isLiveConfigured
        ? `Connected to FastAPI target (${this.baseUrl}).${
            this.session ? '' : ' Sign in to authenticate against PostgreSQL.'
          }`
        : 'AI Studio preview runs without PostgreSQL, Redis, Celery, or JWT secrets. Export to VS Code via docs/PHASE2_VS_CODE_RUNBOOK.md to execute live FastAPI persistence.',
    };
  }

  private buildHeaders(
    extra?: Record<string, string>,
    options?: { includeWorkspaceHeader?: boolean }
  ): Record<string, string> {
    const headers: Record<string, string> = { ...(extra ?? {}) };
    if (this.session) {
      headers.Authorization = `Bearer ${this.session.accessToken}`;
      if (options?.includeWorkspaceHeader !== false) {
        headers['X-Workspace-ID'] = this.session.workspaceId;
      }
    }
    return headers;
  }

  private buildSessionFromTokenResponse(
    data: TokenApiResponse,
    preferredWorkspaceId?: string
  ): AuthSession {
    if (!data.workspaces || data.workspaces.length === 0) {
      throw new ApiError('User has no assigned workspace.', {
        status: 403,
        kind: 'forbidden',
      });
    }
    const chosenWorkspace =
      (preferredWorkspaceId
        ? data.workspaces.find((w) => w.workspace_id === preferredWorkspaceId)
        : undefined) ?? data.workspaces[0];

    return {
      accessToken: data.access_token,
      refreshToken: data.refresh_token,
      userId: data.user.id,
      userEmail: data.user.email,
      userFullName: data.user.full_name,
      workspaceId: chosenWorkspace.workspace_id,
      workspaceName: chosenWorkspace.workspace_name,
      businessName: chosenWorkspace.business_name,
      role: chosenWorkspace.role,
      workspaces: data.workspaces,
    };
  }

  private async parseResponseError(response: Response): Promise<ApiError> {
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    const { message, detail } = extractErrorDetail(body, response.status);
    const retryAfter = response.status === 429 ? response.headers.get('Retry-After') : null;
    const finalMessage =
      retryAfter && !message.toLowerCase().includes('retry')
        ? `${message} Retry after ${retryAfter}s.`
        : message;
    return new ApiError(finalMessage, {
      status: response.status,
      kind: classifyHttpStatus(response.status),
      detail,
    });
  }

  private async performFetch(
    path: string,
    init?: RequestInit,
    options?: { includeWorkspaceHeader?: boolean }
  ): Promise<Response> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Backend API is not configured in this preview environment (VITE_API_BASE_URL is unset).',
        { status: null, kind: 'not_configured' }
      );
    }
    try {
      return await this.fetchImpl(`${this.baseUrl}${path}`, {
        ...init,
        headers: this.buildHeaders(init?.headers as Record<string, string> | undefined, options),
      });
    } catch (err) {
      throw new ApiError(
        err instanceof Error ? `Network error: ${err.message}` : 'Network request failed.',
        { status: null, kind: 'network', detail: err }
      );
    }
  }

  private async requestAuthorizedResponse(
    path: string,
    init?: RequestInit,
    options?: { includeWorkspaceHeader?: boolean; skipAuthRefresh?: boolean },
    hasRetried = false
  ): Promise<Response> {
    const tokenUsedForRequest = this.session?.accessToken ?? null;
    const response = await this.performFetch(path, init, options);

    if (response.status === 401) {
      const canAttemptRefresh =
        !hasRetried &&
        !options?.skipAuthRefresh &&
        !AUTH_EXPIRED_ENDPOINTS.has(path) &&
        this.session !== null &&
        Boolean(this.session.refreshToken);

      if (canAttemptRefresh) {
        if (
          this.session &&
          tokenUsedForRequest &&
          this.session.accessToken !== tokenUsedForRequest
        ) {
          // Another concurrent call already refreshed the in-memory token.
          return this.requestAuthorizedResponse(path, init, options, true);
        }
        await this.refreshAccessToken();
        return this.requestAuthorizedResponse(path, init, options, true);
      }

      const apiErr = await this.parseResponseError(response);
      if (hasRetried && this.session) {
        this.session = null;
        this.sessionListener?.(null, 'Your session expired. Please sign in again.');
      }
      throw apiErr;
    }

    if (!response.ok) {
      throw await this.parseResponseError(response);
    }

    return response;
  }

  private async requestJson<T>(
    path: string,
    init?: RequestInit,
    options?: { includeWorkspaceHeader?: boolean; skipAuthRefresh?: boolean }
  ): Promise<T> {
    const response = await this.requestAuthorizedResponse(path, init, options);
    return (await response.json()) as T;
  }

  async getHealth(): Promise<HealthStatusResponse> {
    const health = await this.requestJson<HealthStatusResponse>(
      '/health',
      undefined,
      { includeWorkspaceHeader: false, skipAuthRefresh: true }
    );
    this.latestHealth = health;
    return health;
  }

  async getVersion(): Promise<AppVersionResponse> {
    return this.requestJson<AppVersionResponse>(
      '/version',
      undefined,
      { includeWorkspaceHeader: false, skipAuthRefresh: true }
    );
  }

  async login(email: string, password: string): Promise<AuthSession> {
    const data = await this.requestJson<TokenApiResponse>(
      '/auth/login',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password }),
      },
      { includeWorkspaceHeader: false, skipAuthRefresh: true }
    );
    const session = this.buildSessionFromTokenResponse(data);
    this.session = session;
    return session;
  }

  async register(payload: {
    email: string;
    fullName: string;
    password: string;
    workspaceName: string;
    businessName?: string;
  }): Promise<AuthSession> {
    const data = await this.requestJson<TokenApiResponse>(
      '/auth/register',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: payload.email,
          full_name: payload.fullName,
          password: payload.password,
          workspace_name: payload.workspaceName,
          ...(payload.businessName ? { business_name: payload.businessName } : {}),
        }),
      },
      { includeWorkspaceHeader: false, skipAuthRefresh: true }
    );
    const session = this.buildSessionFromTokenResponse(data);
    this.session = session;
    return session;
  }

  async refreshAccessToken(): Promise<AuthSession> {
    if (this.refreshPromise) {
      return this.refreshPromise;
    }

    const currentSession = this.session;
    if (!currentSession || !currentSession.refreshToken) {
      const err = new ApiError('No refresh token available.', {
        status: 401,
        kind: 'unauthorized',
      });
      this.session = null;
      this.sessionListener?.(null, 'Your session expired. Please sign in again.');
      throw err;
    }

    const preferredWorkspaceId = currentSession.workspaceId;
    const refreshToken = currentSession.refreshToken;

    this.refreshPromise = (async () => {
      try {
        const response = await this.performFetch(
          '/auth/refresh',
          {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ refresh_token: refreshToken }),
          },
          { includeWorkspaceHeader: false }
        );

        if (!response.ok) {
          throw await this.parseResponseError(response);
        }

        const data = (await response.json()) as TokenApiResponse;
        const nextSession = this.buildSessionFromTokenResponse(data, preferredWorkspaceId);
        this.session = nextSession;
        this.sessionListener?.(nextSession);
        return nextSession;
      } catch (err) {
        this.session = null;
        this.sessionListener?.(null, 'Your session expired. Please sign in again.');
        throw err;
      } finally {
        this.refreshPromise = null;
      }
    })();

    return this.refreshPromise;
  }

  async logout(): Promise<void> {
    const active = this.session;
    this.session = null;
    this.refreshPromise = null;
    if (!active || !this.baseUrl) {
      return;
    }
    try {
      await this.fetchImpl(`${this.baseUrl}/auth/logout`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${active.accessToken}`,
        },
        body: JSON.stringify({
          refresh_token: active.refreshToken || null,
        }),
      });
    } catch {
      // Best-effort server revocation; client memory session is already cleared.
    }
  }

  async getMe(): Promise<AuthMeResponse> {
    if (!this.isLiveConfigured || !this.session) {
      throw new ApiError('Authentication required to load user profile.', {
        status: 401,
        kind: 'unauthorized',
      });
    }
    const me = await this.requestJson<AuthMeResponse>('/auth/me', undefined, {
      includeWorkspaceHeader: false,
    });

    if (this.session) {
      const currentMembership =
        me.workspaces.find((w) => w.workspace_id === this.session?.workspaceId) ?? me.workspaces[0];
      if (currentMembership) {
        this.session = {
          ...this.session,
          userId: me.user.id,
          userEmail: me.user.email,
          userFullName: me.user.full_name,
          workspaceId: currentMembership.workspace_id,
          workspaceName: currentMembership.workspace_name,
          businessName: currentMembership.business_name,
          role: currentMembership.role,
          workspaces: me.workspaces,
        };
      }
    }
    return me;
  }

  switchWorkspace(workspaceId: string): AuthSession {
    if (!this.session) {
      throw new ApiError('Sign in before switching workspaces.', {
        status: 401,
        kind: 'unauthorized',
      });
    }
    const membership = this.session.workspaces.find((w) => w.workspace_id === workspaceId);
    if (!membership) {
      throw new ApiError('User does not have membership in the selected workspace.', {
        status: 403,
        kind: 'forbidden',
      });
    }
    this.session = {
      ...this.session,
      workspaceId: membership.workspace_id,
      workspaceName: membership.workspace_name,
      businessName: membership.business_name,
      role: membership.role,
    };
    return this.session;
  }

  private normalizeSettings(
    raw: WorkspaceSettingsApiResponse,
    fallback?: WorkspaceSettings
  ): WorkspaceSettings {
    return {
      workspace_id: raw.workspace_id,
      name: raw.name,
      business_name: raw.business_name,
      base_currency: raw.base_currency,
      date_format: raw.date_format,
      date_window_days: Number(raw.date_window_days),
      fuzzy_threshold: Number(raw.fuzzy_threshold),
      auto_match_threshold: Number(raw.auto_match_threshold),
      ambiguity_gap_threshold:
        raw.ambiguity_gap_threshold !== undefined
          ? Number(raw.ambiguity_gap_threshold)
          : fallback?.ambiguity_gap_threshold ?? 10,
      ai_suggested_threshold:
        raw.ai_suggested_threshold !== undefined
          ? Number(raw.ai_suggested_threshold)
          : fallback?.ai_suggested_threshold ?? 85,
      ai_review_threshold:
        raw.ai_review_threshold !== undefined
          ? Number(raw.ai_review_threshold)
          : fallback?.ai_review_threshold ?? 60,
      user_full_name: this.session?.userFullName ?? fallback?.user_full_name ?? 'Workspace Accountant',
      user_email: this.session?.userEmail ?? fallback?.user_email ?? 'accountant@workspace.local',
      require_2fa_for_confirm:
        raw.require_2fa_for_confirm ?? fallback?.require_2fa_for_confirm ?? true,
    };
  }

  async getSettings(fallback?: WorkspaceSettings): Promise<WorkspaceSettings> {
    if (!this.isLiveConfigured || !this.session) {
      if (fallback) return fallback;
      throw new ApiError('Sign in to fetch workspace settings.', {
        status: 401,
        kind: 'unauthorized',
      });
    }
    const raw = await this.requestJson<WorkspaceSettingsApiResponse>('/settings');
    return this.normalizeSettings(raw, fallback);
  }

  async updateSettings(settings: WorkspaceSettings): Promise<WorkspaceSettings> {
    if (!this.isLiveConfigured || !this.session) {
      return settings;
    }

    const updated = await this.requestJson<WorkspaceSettingsApiResponse>('/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: settings.name,
        business_name: settings.business_name,
        base_currency: settings.base_currency,
        date_format: settings.date_format,
        date_window_days: settings.date_window_days,
        fuzzy_threshold: settings.fuzzy_threshold,
        auto_match_threshold: settings.auto_match_threshold,
        ambiguity_gap_threshold: settings.ambiguity_gap_threshold ?? 10,
        ai_suggested_threshold: settings.ai_suggested_threshold ?? 85,
        ai_review_threshold: settings.ai_review_threshold ?? 60,
        require_2fa_for_confirm: settings.require_2fa_for_confirm,
      }),
    });

    if (this.session && this.session.workspaceId === updated.workspace_id) {
      const updatedWorkspaces = this.session.workspaces.map((w) =>
        w.workspace_id === updated.workspace_id
          ? { ...w, workspace_name: updated.name, business_name: updated.business_name }
          : w
      );
      this.session = {
        ...this.session,
        workspaceName: updated.name,
        businessName: updated.business_name,
        workspaces: updatedWorkspaces,
      };
    }

    return this.normalizeSettings(updated, settings);
  }

  async getSummary(params?: SummaryQueryParams): Promise<ReconciliationSummary> {
    if (!this.isLiveConfigured || !this.session) {
      return createEmptySummary(this.session?.workspaceId ?? '');
    }

    const qs = buildQueryString({
      date_from: params?.date_from,
      date_to: params?.date_to,
    });
    const raw = await this.requestJson<ReconciliationSummary>(`/reports/summary${qs}`);
    return normalizeReconciliationSummary(raw, this.session.workspaceId);
  }

  async exportReportCsv(params?: ReportExportParams): Promise<ReportExportResult> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Not configured in preview: Streaming CSV report export (GET /api/v1/reports/export.csv) requires VITE_API_BASE_URL.',
        { status: null, kind: 'not_configured' }
      );
    }
    if (!this.session) {
      throw new ApiError('Sign in before exporting reconciliation CSV reports.', {
        status: 401,
        kind: 'unauthorized',
      });
    }

    const scope = params?.scope ?? 'full';
    const qs = buildQueryString({
      scope,
      date_from: params?.date_from,
      date_to: params?.date_to,
    });
    const response = await this.requestAuthorizedResponse(`/reports/export.csv${qs}`, {
      method: 'GET',
      headers: { Accept: 'text/csv, */*' },
    });
    const filename = parseContentDispositionFilename(
      response.headers.get('Content-Disposition'),
      scope,
      params?.date_from,
      params?.date_to
    );
    const contentType = response.headers.get('Content-Type') || 'text/csv; charset=utf-8';
    const blob = await response.blob();
    return { blob, filename, contentType };
  }

  async listImports(params?: PaginationParams): Promise<ImportRecord[]> {
    if (!this.isLiveConfigured || !this.session) return [];
    const qs = buildQueryString({
      limit: params?.limit,
      offset: params?.offset,
    });
    return this.requestJson<ImportRecord[]>(`/imports${qs}`);
  }

  async downloadImportCsv(
    statementId: string,
    fallbackFilename?: string
  ): Promise<ReportExportResult> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Not configured in preview: Raw CSV artifact download (GET /api/v1/imports/{statement_id}/download) requires VITE_API_BASE_URL.',
        { status: null, kind: 'not_configured' }
      );
    }
    if (!this.session) {
      throw new ApiError('Sign in before downloading raw CSV import files.', {
        status: 401,
        kind: 'unauthorized',
      });
    }

    const response = await this.requestAuthorizedResponse(
      `/imports/${encodeURIComponent(statementId)}/download`,
      {
        method: 'GET',
        headers: { Accept: 'text/csv, */*' },
      }
    );
    const headerValue = response.headers.get('Content-Disposition');
    const filename = headerValue
      ? parseContentDispositionFilename(headerValue, 'full')
      : sanitizeDownloadFilename(fallbackFilename || `import-${statementId}.csv`);
    const contentType = response.headers.get('Content-Type') || 'text/csv; charset=utf-8';
    const blob = await response.blob();
    return { blob, filename, contentType };
  }

  async previewImport(sourceType: ImportSourceType, file: File): Promise<ServerCsvPreview> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Not configured in preview: Server-side CSV preview (POST /api/v1/imports/preview) requires VITE_API_BASE_URL.',
        { status: null, kind: 'not_configured' }
      );
    }
    if (!this.session) {
      throw new ApiError('Sign in before previewing CSV files against FastAPI.', {
        status: 401,
        kind: 'unauthorized',
      });
    }

    const formData = new FormData();
    formData.append('source_type', sourceType);
    formData.append('file', file);

    return this.requestJson<ServerCsvPreview>('/imports/preview', {
      method: 'POST',
      body: formData,
    });
  }

  async createImport(
    sourceType: ImportSourceType,
    columnMapping: Record<string, string>,
    file: File,
    sourceStream?: string
  ): Promise<ImportRecord> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Not configured in preview: PostgreSQL & FastAPI ingestion (POST /api/v1/imports) requires VITE_API_BASE_URL in a local VS Code / Docker backend.',
        { status: null, kind: 'not_configured' }
      );
    }
    if (!this.session) {
      throw new ApiError('Sign in before uploading CSV files to PostgreSQL.', {
        status: 401,
        kind: 'unauthorized',
      });
    }

    const formData = new FormData();
    formData.append('source_type', sourceType);
    formData.append('column_mapping_json', JSON.stringify(columnMapping));
    if (sourceStream && sourceStream.trim()) {
      formData.append('source_stream', sourceStream.trim());
    }
    formData.append('file', file);

    return this.requestJson<ImportRecord>('/imports', {
      method: 'POST',
      body: formData,
    });
  }

  async listTransactions(params?: TransactionQueryParams): Promise<BankLine[]> {
    if (!this.isLiveConfigured || !this.session) return [];
    const qs = buildQueryString({
      status: params?.status && params.status !== 'all' ? params.status : undefined,
      direction: params?.direction,
      date_from: params?.date_from,
      date_to: params?.date_to,
      q: params?.q,
      limit: params?.limit,
      offset: params?.offset,
    });
    return this.requestJson<BankLine[]>(`/transactions${qs}`);
  }

  async listLedgerEntries(params?: LedgerQueryParams): Promise<LedgerEntry[]> {
    if (!this.isLiveConfigured || !this.session) return [];
    const qs = buildQueryString({
      payment_status: params?.payment_status,
      is_reconciled: params?.is_reconciled,
      q: params?.q,
      limit: params?.limit,
      offset: params?.offset,
    });
    return this.requestJson<LedgerEntry[]>(`/ledger${qs}`);
  }

  async listMatches(
    statusOrParams?: MatchStatus | 'all' | MatchQueryParams
  ): Promise<MatchRecord[]> {
    if (!this.isLiveConfigured || !this.session) return [];
    const params: MatchQueryParams =
      typeof statusOrParams === 'string'
        ? { status: statusOrParams }
        : (statusOrParams ?? {});
    const qs = buildQueryString({
      status: params.status && params.status !== 'all' ? params.status : undefined,
      stage: params.stage,
      min_confidence: params.min_confidence,
      q: params.q,
      limit: params.limit,
      offset: params.offset,
    });
    const rows = await this.requestJson<MatchRecord[]>(`/matches${qs}`);
    return rows.map(normalizeMatchRecord);
  }

  async getMatchDetail(matchId: string): Promise<MatchRecord> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Backend API is not configured in this preview environment (VITE_API_BASE_URL is unset).',
        { status: null, kind: 'not_configured' }
      );
    }
    if (!this.session) {
      throw new ApiError('Sign in before loading match details.', {
        status: 401,
        kind: 'unauthorized',
      });
    }
    const row = await this.requestJson<MatchRecord>(`/matches/${encodeURIComponent(matchId)}`);
    return normalizeMatchRecord(row);
  }

  async listReconciliationRuns(params?: PaginationParams): Promise<ReconciliationRun[]> {
    if (!this.isLiveConfigured || !this.session) return [];
    const qs = buildQueryString({
      limit: params?.limit,
      offset: params?.offset,
    });
    const rows = await this.requestJson<ReconciliationRun[]>(`/reconciliations${qs}`);
    return rows.map(parseReconciliationRun);
  }

  async getReconciliationRun(runId: string): Promise<ReconciliationRun> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Backend API is not configured in this preview environment (VITE_API_BASE_URL is unset).',
        { status: null, kind: 'not_configured' }
      );
    }
    if (!this.session) {
      throw new ApiError('Sign in before polling reconciliation runs.', {
        status: 401,
        kind: 'unauthorized',
      });
    }
    const raw = await this.requestJson<ReconciliationRun>(
      `/reconciliations/${encodeURIComponent(runId)}`
    );
    return parseReconciliationRun(raw);
  }

  async runReconciliation(idempotencyKey?: string): Promise<ReconciliationRun> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Not configured in preview: Deterministic reconciliation (POST /api/v1/reconciliations/run) requires FastAPI, PostgreSQL, Redis, and Celery in a local VS Code / Docker backend.',
        { status: null, kind: 'not_configured' }
      );
    }
    if (!this.session) {
      throw new ApiError('Sign in before starting a reconciliation run.', {
        status: 401,
        kind: 'unauthorized',
      });
    }
    const raw = await this.requestJson<ReconciliationRun>('/reconciliations/run', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}),
      },
      body: JSON.stringify(idempotencyKey ? { idempotency_key: idempotencyKey } : {}),
    });
    return parseReconciliationRun(raw);
  }

  async runAiAssist(runId: string): Promise<AIAssistDispatchResponse> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Not configured in preview: Stage 4 Gemini AI disambiguation (POST /api/v1/reconciliations/{run_id}/ai-assist) requires FastAPI, Celery, Redis, and server-side GEMINI_API_KEY in a local VS Code / Docker backend.',
        { status: null, kind: 'not_configured' }
      );
    }
    if (!this.session) {
      throw new ApiError('Sign in before dispatching Stage 4 Gemini AI disambiguation.', {
        status: 401,
        kind: 'unauthorized',
      });
    }
    return this.requestJson<AIAssistDispatchResponse>(
      `/reconciliations/${encodeURIComponent(runId)}/ai-assist`,
      {
        method: 'POST',
      }
    );
  }

  async listAiLogs(runId: string, params?: PaginationParams): Promise<AISuggestionLogRecord[]> {
    if (!this.isLiveConfigured || !this.session) return [];
    const qs = buildQueryString({
      limit: params?.limit,
      offset: params?.offset,
    });
    const rows = await this.requestJson<AISuggestionLogRecord[]>(
      `/reconciliations/${encodeURIComponent(runId)}/ai-logs${qs}`
    );
    return rows.map(normalizeAiLog);
  }

  async confirmMatch(matchId: string, reason?: string): Promise<MatchRecord> {
    const res = await this.requestJson<MatchRecord>(
      `/matches/${encodeURIComponent(matchId)}/confirm`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reason: reason?.trim() ? reason.trim() : null }),
      }
    );
    return normalizeMatchRecord(res);
  }

  async rejectMatch(matchId: string, reason?: string): Promise<MatchRecord> {
    const res = await this.requestJson<MatchRecord>(
      `/matches/${encodeURIComponent(matchId)}/reject`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reason: reason?.trim() ? reason.trim() : null }),
      }
    );
    return normalizeMatchRecord(res);
  }

  async createManualMatch(
    bankLineId: string,
    ledgerEntryId: string,
    reason: string
  ): Promise<MatchRecord> {
    if (!this.baseUrl) {
      throw new ApiError(
        'Not configured in preview: Manual match linking (POST /api/v1/matches/manual) requires FastAPI and PostgreSQL in a local VS Code / Docker backend.',
        { status: null, kind: 'not_configured' }
      );
    }
    if (!this.session) {
      throw new ApiError('Sign in before creating a manual match.', {
        status: 401,
        kind: 'unauthorized',
      });
    }
    const res = await this.requestJson<MatchRecord>('/matches/manual', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        bank_line_id: bankLineId,
        ledger_entry_id: ledgerEntryId,
        reason,
      }),
    });
    return normalizeMatchRecord(res);
  }

  async listAuditEvents(params?: AuditEventListParams): Promise<AuditEventListResponse> {
    const limit = Math.min(Math.max(params?.limit ?? 50, 1), 200);
    const offset = Math.max(params?.offset ?? 0, 0);
    if (!this.isLiveConfigured || !this.session) {
      return { items: [], total: 0, limit, offset };
    }

    const qs = buildQueryString({
      entity_type: params?.entity_type,
      action: params?.action,
      actor_user_id: params?.actor_user_id,
      actor_type: params?.actor_type,
      date_from: params?.date_from,
      date_to: params?.date_to,
      q: params?.q,
      limit,
      offset,
    });
    return this.requestJson<AuditEventListResponse>(`/audit-events${qs}`);
  }
}

export const apiClient = new ReconcileApiClient();
