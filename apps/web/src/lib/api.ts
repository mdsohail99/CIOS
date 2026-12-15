// Typed API client — docs/api/openapi.yaml. Bearer (cloud) + local install token (Tauri, 127.0.0.1).
// Base URL: VITE_API_URL, else same-origin /api (Vite dev proxy -> 127.0.0.1:8000).
// If the backend is not running, requests throw ApiError('BACKEND_UNAVAILABLE');
// pages show an offline/empty state — they NEVER fall back to dev seed jobs in production.
// Dev-only seed data is used only when the dev-data flag is on AND import.meta.env.DEV
// (see lib/dev-data.ts). It is never shown in production builds.
import type {
  AdzunaConfig, AdzunaConfigInput, AdzunaTestResult,
  AgentChatResponse, AgentInputRequest, AgentPlaybookRule, AgentRunStatus, AgentThreadDetail, AgentThreadList, Application, ApplicationBatchOut, ApplicationBatchPreflight, ApplicationNote, ApplicationPage, ApplicationStatus,
  ApplyMode, AuditLogEntry, AuditLogPage, AutomationRule, AutomationRuleCreate, AutomationRuleUpdate,
  AuthProviderInfo, AuthProviderSetInput, AuthSessionResponse,
  BrowserSession, BrowserTabsResponse, CalendarEvent, CalendarStatus, CareerAdvisor, ChannelActionResult, ChannelProposeInput, ChannelStatus, ConfigSnapshot, Contact, ContactInput, CoverLetter, CoverLetterContent, CustomJobDocumentOut, DashboardStats, DigestView, DiscoverJobsInput, EmailAccount, EmailAccountsResponse, EmailSyncResult, EmailUpdate, ExtractProfileFromResumeOut, FollowUp, FollowUpTemplate, FollowUpTemplateCreate, FollowUpTemplateRender, FollowUpTemplateUpdate, Funnel, GenerateMasterCoverIn, GenerateMasterCoverOut, GenerateMasterResumeIn, GenerateMasterResumeOut, ImapConnectInput, ImapTestResult, InterviewPrep, Job,
  JobDiscoverResult, JobPage, LearningPaths, LearningProvider, LlmRoutingConfig, McpService, MobileAccessStatus, MobilePairTokenOut, OfferComparison, OnboardingInput, OnboardingStatus,
  Profile, ProfileInput, ProfileUpdateInput, Provider, ProviderModelsOut, ProviderTestOut, QaMemoryEntry, RejectionLearning, RecruiterReviewReport, Resume, SalaryInsight, SavedSearch, SavedSearchInput, Settings,
  SettingsInput, SkillsGap, SystemHealth, TailoredCoverLetter, TailoredResume, TailorLanguageMode, TailorProgressEvent, TelegramConfigInput, User, VoiceSession, VoiceStatus, WhatsAppConfigInput, WhatsAppPairState, WorkspaceContext, SelectDocumentResult,
} from './types';
import type { SourceStatus } from './sources';
import { clearLegacyJwtTokens, useAppStore } from '../store/app-store';

export class ApiError extends Error {
  constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
}

const API_BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? '';

let desktopAccessToken: string | null = null;
let desktopRefreshToken: string | null = null;

function getDesktopRuntime(): { apiUrl?: string; backendDetail?: string } | undefined {
  return (globalThis as { __CIOS_RUNTIME__?: { apiUrl?: string; backendDetail?: string } }).__CIOS_RUNTIME__;
}

function isDesktopRuntime(): boolean {
  return Boolean(getDesktopRuntime()?.apiUrl);
}

function storeDesktopSession(session: { accessToken?: string; refreshToken?: string }): void {
  if (!isDesktopRuntime()) return;
  desktopAccessToken = session.accessToken || null;
  desktopRefreshToken = session.refreshToken || null;
}

const NO_REFRESH_PATHS = new Set([
  '/auth/login',
  '/auth/register',
  '/auth/refresh',
  '/auth/revoke',
  '/auth/provider/logout',
  '/api/v1/mobile-access/pair-exchange',
]);

function shouldAttemptRefresh(path: string): boolean {
  const pathname = path.split('?')[0];
  if (NO_REFRESH_PATHS.has(pathname)) return false;
  if (pathname.startsWith('/auth/external-')) return false;
  return true;
}

function getInstallToken(): string | null {
  if (!import.meta.env.DEV) return null;
  try {
    return localStorage.getItem('cios-install-token');
  } catch {
    return null;
  }
}

export function getToken(): string | null {
  return getInstallToken();
}
export function setToken(token?: string, refreshToken?: string): void {
  // Browser sessions authenticate via HttpOnly cookies set by the API; never
  // persist JWTs in localStorage. Clear any legacy stored tokens instead.
  void token;
  void refreshToken;
  clearTokens();
}
export function clearTokens(): void {
  desktopAccessToken = null;
  desktopRefreshToken = null;
  clearLegacyJwtTokens();
}
export function newIdempotencyKey(): string {
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

type RefreshOutcome = 'ok' | 'unauthorized' | 'transient';
let refreshInFlight: Promise<RefreshOutcome> | null = null;

async function refreshSession(): Promise<RefreshOutcome> {
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = (async (): Promise<RefreshOutcome> => {
    try {
      const headers: Record<string, string> = { 'Content-Type': 'application/json' };
      const installToken = getInstallToken();
      if (installToken) headers['X-CIOS-Install-Token'] = installToken;
      const bodyPayload = isDesktopRuntime() && desktopRefreshToken ? { refreshToken: desktopRefreshToken } : {};
      const res = await fetch(`${API_BASE}/auth/refresh`, {
        method: 'POST',
        headers,
        credentials: 'include',
        body: JSON.stringify(bodyPayload),
      });
      if (res.status === 401 || res.status === 403) return 'unauthorized';
      if (!res.ok) return 'transient';
      if (isDesktopRuntime()) {
        try {
          const data = (await res.json()) as { accessToken?: string; refreshToken?: string };
          storeDesktopSession(data);
        } catch { /* keep current tokens if body is empty */ }
      }
      return 'ok';
    } catch {
      return 'transient';
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

type FetchInit = Omit<RequestInit, 'headers'> & { headers?: Record<string, string> };

async function fetchWithAuth(path: string, init: FetchInit): Promise<Response> {
  const doFetch = async (): Promise<Response> => {
    const headers: Record<string, string> = { ...(init.headers ?? {}) };
    const installToken = getInstallToken();
    if (installToken) headers['X-CIOS-Install-Token'] = installToken;
    else if (!headers['Authorization'] && !headers['authorization'] && isDesktopRuntime() && desktopAccessToken) {
      // Tauri (tauri.localhost -> 127.0.0.1) is cross-site for SameSite=Lax cookies; keep Bearer strictly in memory.
      headers['Authorization'] = `Bearer ${desktopAccessToken}`;
    }
    try {
      return await fetch(`${API_BASE}${path}`, {
        ...init,
        headers,
        credentials: 'include',
      });
    } catch (err) {
      if (init.signal?.aborted || (err instanceof Error && err.name === 'AbortError')) throw err;
      // The desktop shell publishes its own diagnosis (e.g. the port-conflict
      // remedy) before the app boots; prefer it over generic advice.
      const detail = (globalThis as { __CIOS_RUNTIME__?: { backendDetail?: string } })
        .__CIOS_RUNTIME__?.backendDetail;
      throw new ApiError(
        'BACKEND_UNAVAILABLE',
        detail || 'CIOS backend is not reachable. Start the backend (http://127.0.0.1:8000) and try again.',
      );
    }
  };

  const res = await doFetch();
  if (res.status === 401 && shouldAttemptRefresh(path)) {
    const outcome = await refreshSession();
    if (outcome === 'ok') {
      return doFetch();
    }
    if (outcome === 'unauthorized') {
      clearTokens();
      useAppStore.getState().clearAuth();
    }
  }
  return res;
}

interface RequestOptions { method?: string; body?: unknown; idempotencyKey?: string; signal?: AbortSignal }

export async function apiRequest<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (opts.idempotencyKey) headers['Idempotency-Key'] = opts.idempotencyKey;
  const res = await fetchWithAuth(path, {
    method: opts.method ?? 'GET',
    headers,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    signal: opts.signal,
  });
  if (res.status === 204) return undefined as T;
  let data: unknown = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    const body = data as { code?: string; message?: string; detail?: string } | null;
    const detailMsg = typeof body?.detail === 'string' && body.detail.trim() ? body.detail : undefined;
    throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? detailMsg ?? `Request failed (${res.status})`, res.status);
  }
  return data as T;
}

/** POST /api/v1/agent/chat/stream, returning the raw Response so the
 * caller can read the body as it arrives. A non-2xx or a non
 * ``text/event-stream`` content type is the caller's cue to fall back to
 * the non-streaming :func:`api.agentChat`. */
export async function streamAgentChat(
  message: string,
  runId?: string,
  traceId?: string,
  threadId?: string,
  signal?: AbortSignal,
  workspaceContext?: WorkspaceContext,
): Promise<Response> {
  return fetchWithAuth('/api/v1/agent/chat/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify({
      message,
      runId,
      traceId,
      threadId,
      ...(workspaceContext ? { workspaceContext } : {}),
    }),
    signal,
  });
}

export function buildQuery(params: Record<string, string | number | boolean | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== '') q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : '';
}

export interface GmailStatus { connected: boolean; sendEnabled?: boolean; syncIntervalMinutes: number }

export interface AlertSink { sink: 'none' | 'email' | 'webhook' | 'slack'; webhookUrl: string | null; email: string | null; note: string }

export interface MyMcpServer { serverId: string; name: string; transport: string; url: string | null; enabled: boolean; hasApiKey: boolean; scope: 'user' }

export interface DataDeleteResult {
  deleted: Record<string, number>;
  alreadyDeleted: boolean;
  jobsIntact: number;
  vaultKeysRemoved: number;
  retained: Record<string, string>;
  message: string;
}

export interface DocumentPdfWithMeta {
  blob: Blob;
  pageCount: number | null;
}

export interface SystemPluginEntry {
  id: string;
  enabled: boolean;
  loaded?: boolean;
  routesCount?: number;
}

export interface SystemErrorEntry {
  id?: string;
  seq?: number;
  action?: string;
  actor?: string;
  entityType?: string;
  entityId?: string;
  traceId?: string | null;
  runId?: string | null;
  details?: Record<string, unknown>;
  createdAt?: string | null;
}

export interface JobTailoringRun {
  id: string;
  jobId?: string;
  resumeId?: string | null;
  coverLetterId?: string | null;
  status?: string;
  atsBefore?: number | null;
  atsAfter?: number | null;
  judgeScore?: number | null;
  language?: string | null;
  createdAt?: string | null;
  [key: string]: unknown;
}

export interface ContactActivityItem {
  id: string;
  contactId?: string;
  type?: string;
  kind?: string;
  action?: string;
  summary?: string | null;
  detail?: string | null;
  note?: string | null;
  createdAt?: string | null;
  [key: string]: unknown;
}

export interface ContactProposal {
  id: string;
  name?: string;
  role?: string | null;
  company?: string | null;
  email?: string | null;
  linkedinUrl?: string | null;
  source?: string | null;
  status?: string;
  applicationId?: string | null;
  createdAt?: string | null;
  [key: string]: unknown;
}

export interface AuditLogPurgeResult {
  deleted?: number;
  purged?: number;
  olderThanDays?: number;
  message?: string;
  [key: string]: unknown;
}

export interface JobFilters {
  query?: string; location?: string; radiusKm?: number; jobType?: string; industry?: string;
  company?: string; remote?: boolean; saved?: boolean; onlyDisclosed?: boolean; salaryMin?: number;
  salaryMax?: number; minMatch?: number; source?: string; language?: string; postedAfter?: string;
  postedBefore?: string; limit?: number; cursor?: string;
}

export type DiscoverJobsRequest = DiscoverJobsInput & { headedSources?: string[]; dryRun?: boolean };

export const api = {
  getDashboardStats: () => apiRequest<DashboardStats>('/api/v1/dashboard/stats'),
  searchJobs: (f: JobFilters = {}) => apiRequest<JobPage>(`/api/v1/jobs${buildQuery({ ...f, remote: f.remote, saved: f.saved || undefined })}`),
  discoverJobs: (opts: DiscoverJobsRequest = {}) =>
    apiRequest<JobDiscoverResult>('/api/v1/jobs/discover', { method: 'POST', body: opts }),
  getJob: (jobId: string) => apiRequest<Job>(`/api/v1/jobs/${jobId}`),
  /** Salary insight for a job, computed from live listings. When
   * reliable is false the salary fields are null — the UI shows the
   * note ("not enough listings") instead of numbers. */
  getSalaryInsight: (jobId: string) => apiRequest<SalaryInsight>(`/api/v1/jobs/${jobId}/salary-insight`),
  getDigest: () => apiRequest<DigestView>('/api/v1/digest'),
  runDigest: () => apiRequest<{ userId: string; digests: Array<Record<string, unknown>> }>('/api/v1/digest/run', { method: 'POST' }),
  toggleSaveJob: (jobId: string) => apiRequest<{ jobId: string; saved: boolean }>(`/api/v1/jobs/${jobId}/save`, { method: 'POST' }),
  setScamOverride: (jobId: string, override: boolean, reason?: string) =>
    apiRequest<Job>(`/api/v1/jobs/${jobId}/scam-override`, { method: 'POST', body: { override, ...(reason ? { reason } : {}) } }),
  // Prepare an application: the agent fills the form and tailors the documents.
  // In Auto/Hybrid mode a rule-matching prepare is submitted by the agent
  // itself, server-side. In Review mode nothing is sent until the user
  // presses Submit, which calls submitApplication() below.
  applyToJob: (jobId: string, mode: string, resumeId?: string, coverLetterId?: string) =>
    apiRequest<Application>(`/api/v1/jobs/${jobId}/apply`, {
      method: 'POST', body: { mode, resumeId, coverLetterId }, idempotencyKey: newIdempotencyKey(),
    }),
  // Submit a prepared application. Called ONLY from the user's own Submit button
  // (job detail / Applications). The agent never calls this endpoint: agent
  // submission in Auto/Hybrid happens server-side, through the same single
  // submit function — never through this endpoint.
  submitApplication: (id: string) =>
    apiRequest<Application>(`/api/v1/applications/${id}/submit`, {
      method: 'POST', body: {}, idempotencyKey: newIdempotencyKey(),
    }),
  getApplications: (status?: ApplicationStatus, limit = 20, cursor?: string) =>
    apiRequest<ApplicationPage>(`/api/v1/applications${buildQuery({ status, limit, cursor })}`),
  getApplication: (id: string) => apiRequest<Application>(`/api/v1/applications/${id}`),
  getConfirmationScreenshotBlob: async (id: string): Promise<Blob> => {
    const res = await fetchWithAuth(`/api/v1/applications/${id}/confirmation-screenshot`, { method: 'GET' });
    if (!res.ok) throw new ApiError(`HTTP_${res.status}`, `Screenshot failed (${res.status})`, res.status);
    return res.blob();
  },
  // Bounded batch applying (spec §4.5): preflight is the readiness gate;
  // starting in Hybrid/Auto requires the user's explicit consent flag.
  preflightApplicationBatch: (body: { mode: ApplyMode; jobIds: string[] }) =>
    apiRequest<ApplicationBatchPreflight>('/api/v1/applications/batches/preflight', { method: 'POST', body }),
  startApplicationBatch: (body: { mode: ApplyMode; jobIds: string[]; consentConfirmed: boolean; maxItems?: number }) =>
    apiRequest<ApplicationBatchOut>('/api/v1/applications/batches', {
      method: 'POST', body, idempotencyKey: newIdempotencyKey(),
    }),
  listApplicationBatches: () => apiRequest<ApplicationBatchOut[]>('/api/v1/applications/batches'),
  getApplicationBatch: (id: string) => apiRequest<ApplicationBatchOut>(`/api/v1/applications/batches/${id}`),
  pauseApplicationBatch: (id: string) =>
    apiRequest<ApplicationBatchOut>(`/api/v1/applications/batches/${id}/pause`, { method: 'POST', body: {} }),
  resumeApplicationBatch: (id: string) =>
    apiRequest<ApplicationBatchOut>(`/api/v1/applications/batches/${id}/resume`, { method: 'POST', body: {} }),
  cancelApplicationBatch: (id: string) =>
    apiRequest<ApplicationBatchOut>(`/api/v1/applications/batches/${id}/cancel`, { method: 'POST', body: {} }),
  actOnBatchItem: (batchId: string, itemId: string, action: 'approve' | 'skip' | 'retry') =>
    apiRequest<ApplicationBatchOut>(
      `/api/v1/applications/batches/${encodeURIComponent(batchId)}/items/${encodeURIComponent(itemId)}/${action}`,
      { method: 'POST', body: {} },
    ),
  getJobTailoringRuns: (jobId: string) =>
    apiRequest<JobTailoringRun[]>(`/api/v1/jobs/${encodeURIComponent(jobId)}/tailoring-runs`),
  // CRM contacts (Section 4.2) — a sub-tab inside /applications, not a new page.
  listContacts: (applicationId?: string) =>
    apiRequest<Contact[]>(`/api/v1/contacts${buildQuery({ applicationId })}`),
  createContact: (body: ContactInput) =>
    apiRequest<Contact>('/api/v1/contacts', { method: 'POST', body }),
  updateContact: (id: string, body: Partial<ContactInput>) =>
    apiRequest<Contact>(`/api/v1/contacts/${id}`, { method: 'PATCH', body }),
  deleteContact: (id: string) =>
    apiRequest<void>(`/api/v1/contacts/${id}`, { method: 'DELETE' }),
  getContactActivity: (contactId: string) =>
    apiRequest<ContactActivityItem[]>(`/api/v1/contacts/${encodeURIComponent(contactId)}/activity`),
  listContactProposals: (status?: string) =>
    apiRequest<ContactProposal[]>(`/api/v1/contacts/proposals${buildQuery({ status })}`),
  confirmContactProposal: (proposalId: string) =>
    apiRequest<Contact>(`/api/v1/contacts/proposals/${encodeURIComponent(proposalId)}/confirm`, { method: 'POST', body: {} }),
  dismissContactProposal: (proposalId: string) =>
    apiRequest<ContactProposal>(`/api/v1/contacts/proposals/${encodeURIComponent(proposalId)}/dismiss`, { method: 'POST', body: {} }),
  // Rejection learning: a proposal is inert until the user accepts it.
  listRejectionLearning: () =>
    apiRequest<RejectionLearning[]>('/api/v1/applications/rejection-learning'),
  acceptRejectionLearning: (id: string) =>
    apiRequest<RejectionLearning>(`/api/v1/applications/rejection-learning/${id}/accept`, { method: 'POST', body: {} }),
  dismissRejectionLearning: (id: string) =>
    apiRequest<RejectionLearning>(`/api/v1/applications/rejection-learning/${id}/dismiss`, { method: 'POST', body: {} }),
  // Career advisor growth roadmap, rendered inside the existing /skills page.
  getCareerAdvisor: () => apiRequest<CareerAdvisor>('/api/v1/skills/career-advisor'),
  // Dashboard funnel + source effectiveness + active batch card.
  getFunnel: () => apiRequest<Funnel>('/api/v1/dashboard/funnel'),
  // >7-day no-reply applications with no follow-up sent yet.
  listOverdueFollowUps: () =>
    apiRequest<Application[]>('/api/v1/applications/follow-ups/overdue'),
  updateApplicationStatus: (id: string, status: ApplicationStatus, note?: string, confirmed?: boolean) =>
    apiRequest<Application>(`/api/v1/applications/${id}/status`, { method: 'PATCH', body: { status, note, confirmed } }),
  draftFollowUp: (applicationId: string) =>
    apiRequest<FollowUp>(`/api/v1/applications/${applicationId}/follow-up/draft`, { method: 'POST' }),
  approveFollowUp: (followUpId: string, to?: string) =>
    apiRequest<FollowUp>(`/api/v1/follow-ups/${followUpId}/approve`, { method: 'POST', body: to ? { to } : {} }),
  listResumes: (params?: { profileId?: string; kind?: string; jobId?: string }) =>
    apiRequest<Resume[]>(`/api/v1/resumes${buildQuery({ ...(params ?? {}) })}`),
  getMasterResume: (profileId?: string) =>
    apiRequest<Resume>(`/api/v1/resumes/master${buildQuery({ profileId })}`),
  updateMasterResume: (content: Record<string, unknown>, opts?: { profileId?: string; approved?: boolean }) =>
    apiRequest<Resume>('/api/v1/resumes/master', { method: 'PUT', body: { content, ...opts } }),
  updateResume: (resumeId: string, content: Record<string, unknown>) =>
    apiRequest<Resume>(`/api/v1/resumes/${encodeURIComponent(resumeId)}`, { method: 'PATCH', body: { content } }),
  approveResume: (resumeId: string) =>
    apiRequest<Resume>(`/api/v1/resumes/${resumeId}/approve`, { method: 'POST' }),
  tailorResume: (jobId: string, resumeId?: string, profileId?: string, languageMode?: TailorLanguageMode) =>
    apiRequest<TailoredResume>(`/api/v1/jobs/${jobId}/tailor-resume`, {
      method: 'POST',
      body: { resumeId, profileId, ...(languageMode ? { languageMode } : {}) },
    }),
  tailorCoverLetter: (jobId: string, resumeId?: string, profileId?: string, languageMode?: TailorLanguageMode) =>
    apiRequest<TailoredCoverLetter>(`/api/v1/jobs/${jobId}/tailor-cover-letter`, {
      method: 'POST',
      body: { resumeId, profileId, ...(languageMode ? { languageMode } : {}) },
    }),
  listCoverLetters: (params?: { profileId?: string; kind?: string; jobId?: string }) =>
    apiRequest<CoverLetter[]>(`/api/v1/cover-letters${buildQuery({ ...(params ?? {}) })}`),
  getMasterCoverLetter: (profileId?: string) =>
    apiRequest<CoverLetter>(`/api/v1/cover-letters/master${buildQuery({ profileId })}`),
  saveMasterCoverLetter: (content: CoverLetterContent | Record<string, unknown>, profileId?: string) =>
    apiRequest<CoverLetter>('/api/v1/cover-letters/master', {
      method: 'PUT',
      body: { content, ...(profileId ? { profileId } : {}) },
    }),
  updateCoverLetter: (coverId: string, content: CoverLetterContent | Record<string, unknown>) =>
    apiRequest<CoverLetter>(`/api/v1/cover-letters/${encodeURIComponent(coverId)}`, {
      method: 'PATCH',
      body: { content },
    }),
  getTailorStreamUrl: (
    jobId: string,
    params?: {
      resumeId?: string;
      profileId?: string;
      languageMode?: TailorLanguageMode;
      includeCoverLetter?: boolean;
    },
  ) => `${API_BASE}/api/v1/jobs/${jobId}/tailor-stream${buildQuery({ ...(params ?? {}) })}`,
  streamTailorJob: async (
    jobId: string,
    opts: {
      resumeId?: string;
      profileId?: string;
      languageMode?: TailorLanguageMode;
      includeCoverLetter?: boolean;
      signal?: AbortSignal;
    },
    onEvent: (ev: TailorProgressEvent) => void,
  ): Promise<TailorProgressEvent> => {
    const query = buildQuery({
      resumeId: opts.resumeId,
      profileId: opts.profileId,
      languageMode: opts.languageMode,
      includeCoverLetter: opts.includeCoverLetter,
    });
    const res = await fetchWithAuth(`/api/v1/jobs/${encodeURIComponent(jobId)}/tailor-stream${query}`, {
      method: 'GET',
      headers: { Accept: 'text/event-stream' },
      signal: opts.signal,
    });
    if (!res.ok) {
      let data: unknown = null;
      try { data = await res.json(); } catch { /* empty body */ }
      const body = data as { code?: string; message?: string; detail?: string } | null;
      throw new ApiError(
        body?.code ?? `HTTP_${res.status}`,
        body?.message ?? body?.detail ?? `Tailoring stream failed (${res.status})`,
        res.status,
      );
    }
    if (!res.body) {
      throw new ApiError('TAILOR_STREAM_ERROR', 'Tailoring stream did not return a response body.');
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let lastEvent: TailorProgressEvent | null = null;
    let completeEvent: TailorProgressEvent | null = null;

    const processBlock = (rawBlock: string) => {
      const normalized = rawBlock.replace(/\r\n/g, '\n');
      const dataLines = normalized
        .split('\n')
        .filter((line) => line.startsWith('data:'))
        .map((line) => line.slice(5).trimStart());
      if (dataLines.length === 0) return;
      const payloadText = dataLines.join('\n').trim();
      if (!payloadText) return;
      let parsed: TailorProgressEvent;
      try {
        parsed = JSON.parse(payloadText) as TailorProgressEvent;
      } catch {
        return;
      }
      lastEvent = parsed;
      onEvent(parsed);
      if (parsed.stage === 'error') {
        throw new ApiError('TAILOR_STREAM_ERROR', parsed.detail || 'Tailoring failed.');
      }
      if (parsed.stage === 'complete') {
        completeEvent = parsed;
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (value) {
        buffer += decoder.decode(value, { stream: !done });
      } else if (done) {
        buffer += decoder.decode();
      }
      buffer = buffer.replace(/\r\n/g, '\n');
      let sepIndex = buffer.indexOf('\n\n');
      while (sepIndex !== -1) {
        const block = buffer.slice(0, sepIndex);
        buffer = buffer.slice(sepIndex + 2);
        processBlock(block);
        sepIndex = buffer.indexOf('\n\n');
      }
      if (done) break;
    }

    if (buffer.trim()) {
      processBlock(buffer);
    }
    if (completeEvent) return completeEvent;
    if (lastEvent) return lastEvent;
    throw new ApiError('TAILOR_STREAM_ERROR', 'Tailoring stream ended without any progress events.');
  },
  getSkillsGap: (jobId?: string) => apiRequest<SkillsGap>(`/api/v1/skills/gap${buildQuery({ jobId })}`),
  getInterviewPrep: (applicationId: string, refresh?: boolean) =>
    apiRequest<InterviewPrep>(
      `/api/v1/interviews/prep${buildQuery({ applicationId, ...(refresh ? { refresh: true } : {}) })}`,
    ),
  runRecruiterReview: (resumeId: string, jobId?: string) =>
    apiRequest<RecruiterReviewReport>(`/api/v1/resumes/${resumeId}/recruiter-review`, {
      method: 'POST',
      body: jobId ? { jobId } : {},
    }),
  // Learning paths: courses come only from a connected provider.
  listLearningProviders: () => apiRequest<LearningProvider[]>('/api/v1/learning/providers'),
  toggleLearningProvider: (providerId: string, enabled: boolean) =>
    apiRequest<LearningProvider>(`/api/v1/learning/providers/${providerId}/toggle`, { method: 'POST', body: { enabled } }),
  storeLearningProviderKey: (providerId: string, body: { apiKey?: string; clientId?: string; clientSecret?: string }) =>
    apiRequest<LearningProvider>(`/api/v1/learning/providers/${providerId}/key`, { method: 'POST', body }),
  revokeLearningProviderKey: (providerId: string) =>
    apiRequest<LearningProvider>(`/api/v1/learning/providers/${providerId}/key`, { method: 'DELETE' }),
  getLearningPaths: (jobId?: string) =>
    apiRequest<LearningPaths>(`/api/v1/learning/paths${buildQuery({ jobId })}`),
  // Voice interview: the recorder is shown only when status.ready is true.
  getVoiceStatus: () => apiRequest<VoiceStatus>('/api/v1/voice/status'),
  storeSttKey: (providerId: string, apiKey: string) =>
    apiRequest<{ providerId: string; hasApiKey: boolean }>(`/api/v1/voice/stt/${providerId}/key`, { method: 'POST', body: { apiKey } }),
  revokeSttKey: (providerId: string) =>
    apiRequest<{ providerId: string; hasApiKey: boolean }>(`/api/v1/voice/stt/${providerId}/key`, { method: 'DELETE' }),
  // Voice text-to-speech: the agent asks the question out loud. The
  // key is per-user (same rule as STT) and the audio is per-session
  // — returned as a blob for immediate playback, never stored.
  storeTtsKey: (providerId: string, apiKey: string) =>
    apiRequest<{ providerId: string; hasApiKey: boolean }>(`/api/v1/voice/tts/${providerId}/key`, { method: 'POST', body: { apiKey } }),
  revokeTtsKey: (providerId: string) =>
    apiRequest<{ providerId: string; hasApiKey: boolean }>(`/api/v1/voice/tts/${providerId}/key`, { method: 'DELETE' }),
  speakText: async (text: string, providerId?: string): Promise<Blob> => {
    const res = await fetchWithAuth('/api/v1/voice/speak', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, ...(providerId ? { providerId } : {}) }),
    });
    if (!res.ok) {
      let data: unknown = null;
      try { data = await res.json(); } catch { /* empty body */ }
      const body = data as { code?: string; message?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? `Request failed (${res.status})`, res.status);
    }
    return res.blob();
  },
  // Calendar (spec §16.8): interview invites from Gmail become
  // calendar events for this user, with a reminder. The Google
  // Calendar connection is the user's own OAuth — never a shared one.
  getCalendarStatus: () => apiRequest<CalendarStatus>('/api/v1/calendar/status'),
  listCalendarEvents: () => apiRequest<CalendarEvent[]>('/api/v1/calendar/events'),
  getCalendarConnectUrl: () => apiRequest<{ authUrl: string }>('/api/v1/calendar/oauth/connect?format=json'),
  disconnectCalendar: () => apiRequest<{ connected: boolean }>('/api/v1/calendar/oauth/disconnect', { method: 'POST' }),
  pushCalendarEvent: (eventId: string) =>
    apiRequest<{ eventId: string; created: boolean; status: string; provider: string; reason: string }>(`/api/v1/calendar/events/${eventId}/push`, { method: 'POST' }),
  createCalendarFromEmail: (emailId: string) =>
    apiRequest<{ emailId: string; created: boolean; status: string; provider: string; reason: string }>(`/api/v1/calendar/from-email/${emailId}`, { method: 'POST' }),
  listVoiceSessions: () => apiRequest<VoiceSession[]>('/api/v1/voice/sessions'),
  uploadVoiceAnswer: async (audio: Blob, question?: string, applicationId?: string): Promise<VoiceSession> => {
    const form = new FormData();
    form.append('audio', audio, 'answer.webm');
    if (question) form.append('question', question);
    if (applicationId) form.append('applicationId', applicationId);
    const res = await fetchWithAuth('/api/v1/voice/sessions', {
      method: 'POST',
      body: form,
    });
    let data: unknown = null;
    try { data = await res.json(); } catch { /* empty body */ }
    if (!res.ok) {
      const body = data as { code?: string; message?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? `Request failed (${res.status})`, res.status);
    }
    return data as VoiceSession;
  },
  getApplicationOffer: (applicationId: string) =>
    apiRequest<OfferComparison['offers'][number]>(`/api/v1/applications/${applicationId}/offer`),
  upsertApplicationOffer: (
    applicationId: string,
    body: {
      currency?: string | null;
      min?: number | null;
      max?: number | null;
      payPeriod?: string | null;
      leaveDays?: number | null;
      remote?: boolean;
      growthNotes?: string;
    },
  ) => apiRequest<OfferComparison['offers'][number]>(`/api/v1/applications/${applicationId}/offer`, { method: 'PUT', body }),
  getOfferComparison: (offerIds: string[]) =>
    apiRequest<OfferComparison>(`/api/v1/offers/compare${buildQuery({ offerIds: offerIds.join(',') })}`),
  compareOffers: (offerIds?: string[]) =>
    apiRequest<OfferComparison>(`/api/v1/offers/compare${offerIds && offerIds.length > 0 ? buildQuery({ offerIds: offerIds.join(',') }) : ''}`),
  syncGmail: () => apiRequest<EmailSyncResult>('/api/v1/email/sync', { method: 'POST' }),
  /** Honest Gmail connection state (GET /api/v1/email/status): whether a
   * Gmail account is actually connected and how often it is checked.
   * The UI must never claim emails are checked regularly until this
   * says connected. */
  getGmailStatus: () => apiRequest<GmailStatus>('/api/v1/email/status'),
  /** Start the real Google OAuth connect: returns the Google consent
   * URL, which the Settings Gmail section opens in a new tab. The
   * user signs in to THEIR OWN Gmail account there; the callback
   * stores that account's token in the vault under their user id. */
  getGmailConnectUrl: () => apiRequest<{ authUrl: string }>('/api/v1/email/oauth/connect?format=json'),
  /** Revoke the current user's Gmail token at Google and remove it
   * from the vault. Other users' Gmail connections are untouched. */
  disconnectGmail: () => apiRequest<{ connected: boolean }>('/api/v1/email/oauth/disconnect', { method: 'POST' }),
  listEmailUpdates: () => apiRequest<EmailUpdate[]>('/api/v1/email/updates'),
  confirmEmailUpdate: (emailId: string, confirm: boolean, applicationId?: string, status?: ApplicationStatus) =>
    apiRequest<{ emailId: string; confirmed: boolean; status?: ApplicationStatus }>(
      `/api/v1/email/updates/${emailId}/confirm`, { method: 'POST', body: { confirm, applicationId, status } }),
  listEmailAccounts: () => apiRequest<EmailAccountsResponse>('/api/v1/email/accounts'),
  syncEmail: (accountId?: string) =>
    apiRequest<EmailSyncResult>(
      `/api/v1/email/sync${accountId ? `?account_id=${encodeURIComponent(accountId)}` : ''}`,
      { method: 'POST' },
    ),
  getOutlookConnectUrl: () => apiRequest<{ authUrl: string }>('/api/v1/email/outlook/oauth/connect'),
  disconnectOutlook: (accountId?: string) =>
    apiRequest<{ disconnected: number }>(
      `/api/v1/email/outlook/disconnect${accountId ? `?account_id=${encodeURIComponent(accountId)}` : ''}`,
      { method: 'POST' },
    ),
  connectImapAccount: (input: ImapConnectInput) =>
    apiRequest<EmailAccount>('/api/v1/email/imap/connect', { method: 'POST', body: input }),
  testImapAccount: (accountId: string) =>
    apiRequest<ImapTestResult>(`/api/v1/email/imap/${encodeURIComponent(accountId)}/test`, { method: 'POST' }),
  deleteEmailAccount: (accountId: string) =>
    apiRequest<{ deleted: boolean }>(`/api/v1/email/accounts/${encodeURIComponent(accountId)}`, { method: 'DELETE' }),
  listSavedSearches: () => apiRequest<SavedSearch[]>('/api/v1/saved-searches'),
  addSavedSearch: (input: SavedSearchInput) =>
    apiRequest<SavedSearch>('/api/v1/saved-searches', { method: 'POST', body: input }),
  getSettings: () => apiRequest<Settings>('/api/v1/settings'),
  updateSettings: (input: SettingsInput) => apiRequest<Settings>('/api/v1/settings', { method: 'PATCH', body: input }),
  togglePlugin: (pluginId: string, enabled: boolean) =>
    apiRequest<{ pluginId: string; enabled: boolean }>(`/api/v1/plugins/${pluginId}/toggle`, { method: 'POST', body: { enabled } }),
  listPlugins: () =>
    apiRequest<{ pluginId: string; enabled: boolean }[]>('/api/v1/plugins'),
  getPluginConfig: (pluginId: string) =>
    apiRequest<{ pluginId: string; config: Record<string, unknown> }>(`/api/v1/plugins/${pluginId}/config`),
  // Live Job Search status (read-only): per-source last run, outcome and counts
  // fetched. The Jobs Source filter and Settings Sources section are driven
  // by this, never by a hardcoded source list.
  getSearchStatus: () => apiRequest<{ sources: SourceStatus[] }>('/api/v1/search/status'),
  getAdzunaConfig: () => apiRequest<AdzunaConfig>('/api/v1/search/adzuna/config'),
  saveAdzunaConfig: (body: AdzunaConfigInput) =>
    apiRequest<AdzunaConfig>('/api/v1/search/adzuna/config', { method: 'PUT', body }),
  deleteAdzunaConfig: () =>
    apiRequest<AdzunaConfig>('/api/v1/search/adzuna/config', { method: 'DELETE' }),
  testAdzunaConfig: () =>
    apiRequest<AdzunaTestResult>('/api/v1/search/adzuna/test', { method: 'POST' }),
  toggleProvider: (providerId: string, enabled: boolean) =>
    apiRequest<Provider>(`/api/v1/providers/${providerId}/toggle`, { method: 'POST', body: { enabled } }),
  listProviders: () => apiRequest<Provider[]>('/api/v1/providers'),
  updateProviderSecurity: (
    providerId: string,
    body: {
      defaultModel?: string;
      costCapPerMonth?: number;
      enabled?: boolean;
      resumeConsent?: boolean;
      reasoningEffort?: string | null;
      baseUrl?: string | null;
    },
  ) => apiRequest<Provider>(`/api/v1/providers/${providerId}/security`, { method: 'PUT', body }),
  getProviderModels: (providerId: string, refresh = false, baseUrl?: string) =>
    apiRequest<ProviderModelsOut>(`/api/v1/providers/${providerId}/models${buildQuery({ refresh: refresh ? true : undefined, baseUrl: baseUrl?.trim() || undefined })}`),
  testProvider: (providerId: string, body?: { model?: string; baseUrl?: string }) =>
    apiRequest<ProviderTestOut>(`/api/v1/providers/${providerId}/test`, { method: 'POST', body: body ?? {} }),
  getLlmRouting: () => apiRequest<LlmRoutingConfig>('/api/v1/providers/routing'),
  updateLlmRouting: (body: Partial<LlmRoutingConfig>) =>
    apiRequest<LlmRoutingConfig>('/api/v1/providers/routing', { method: 'PUT', body }),
  listMcpServers: () => apiRequest<McpService[]>('/api/v1/mcp/servers'),
  toggleMcpServer: (serverId: string, connected: boolean) =>
    apiRequest<McpService>(`/api/v1/mcp/servers/${serverId}/toggle`, { method: 'POST', body: { enabled: connected } }),
  // The user's own MCP servers (own URL + own credential, no admin needed).
  listMyMcpServers: () => apiRequest<MyMcpServer[]>('/api/v1/mcp/my-servers'),
  addMyMcpServer: (body: { serverId: string; name?: string; url?: string; apiKey?: string }) =>
    apiRequest<MyMcpServer>('/api/v1/mcp/my-servers', { method: 'POST', body }),
  deleteMyMcpServer: (serverId: string) =>
    apiRequest<{ serverId: string; removed: boolean }>(`/api/v1/mcp/my-servers/${serverId}`, { method: 'DELETE' }),
  /** Remove only the stored credential for the user's own MCP server.
   * The server itself stays. */
  revokeMyMcpServerKey: (serverId: string) =>
    apiRequest<{ serverId: string; hasApiKey: boolean }>(`/api/v1/mcp/my-servers/${serverId}/key`, { method: 'DELETE' }),
  // This user's alerting sink: in-app only ("none") unless they point
  // alerts at their own email / webhook / Slack destination.
  getAlertSink: () => apiRequest<AlertSink>('/api/v1/alerts/sink'),
  putAlertSink: (body: { sink: string; webhookUrl?: string; email?: string }) =>
    apiRequest<AlertSink>('/api/v1/alerts/sink', { method: 'PUT', body }),
  getMe: () => apiRequest<User>('/auth/me'),
  updateMe: (name: string | null) => apiRequest<User>('/auth/me', { method: 'PATCH', body: { name } }),
  // Sign-in provider (ADR-027): local / Clerk / Auth0, chosen by the
  // person setting up the install. GET is public (the login page
  // needs it before anyone signs in); changing it is owner-only.
  // Secrets are never returned — status reports only whether one is stored.
  getAuthProvider: () => apiRequest<AuthProviderInfo>('/auth/provider'),
  setAuthProvider: (input: AuthProviderSetInput) =>
    apiRequest<AuthProviderInfo>('/auth/provider', { method: 'POST', body: input }),
  testAuthProvider: () =>
    apiRequest<AuthProviderInfo>('/auth/provider/test', { method: 'POST' }),
  /** Remove the stored secret for an external sign-in provider
   * (Clerk secret key / Auth0 client secret). Owner only. Saving
   * with an empty secret field leaves the stored secret alone, so
   * this is the only way to remove one. */
  revokeAuthProviderSecret: (provider: string) =>
    apiRequest<AuthProviderInfo>(`/auth/provider/${provider}/secret`, { method: 'DELETE' }),
  /** Sign in with a provider-issued ID token (provider SDK flow). */
  externalLogin: async (provider: string, token: string) => {
    const res = await apiRequest<AuthSessionResponse>('/auth/external-login', { method: 'POST', body: { provider, token } });
    storeDesktopSession(res);
    return res;
  },
  /** Swap the short-lived exchange token from the provider callback for CIOS tokens. Single-use. */
  exchangeExternalToken: async (exchangeToken: string) => {
    const res = await apiRequest<AuthSessionResponse>('/auth/external-exchange', { method: 'POST', body: { exchangeToken } });
    storeDesktopSession(res);
    return res;
  },
  /** Sign out of CIOS and the external provider. Returns the
   * provider's hosted logout URL when it has one (Auth0). */
  providerLogout: async (refreshToken?: string) => {
    const rt = refreshToken ?? (isDesktopRuntime() ? desktopRefreshToken ?? undefined : undefined);
    try {
      return await apiRequest<{ provider: string; providerSessionRevoked: boolean; providerLogoutUrl: string | null }>(
        '/auth/provider/logout',
        { method: 'POST', body: rt ? { refreshToken: rt } : {} },
      );
    } finally {
      clearTokens();
    }
  },
  /** Download all of the requesting user's data (GET /api/v1/data/export).
   * A real file download, not JSON-in-chat: the response body is the
   * export file itself. Never includes secrets or another user's data. */
  exportMyData: async (format: 'json' | 'csv' = 'json'): Promise<void> => {
    const res = await fetchWithAuth(`/api/v1/data/export?format=${format}`, {
      method: 'GET',
    });
    if (!res.ok) {
      let data: unknown = null;
      try { data = await res.json(); } catch { /* empty body */ }
      const body = data as { code?: string; message?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? `Request failed (${res.status})`, res.status);
    }
    const blob = await res.blob();
    const disposition = res.headers.get('Content-Disposition') ?? '';
    const filename = disposition.match(/filename="([^"]+)"/)?.[1]
      ?? (format === 'csv' ? 'cios-data-export.zip' : 'cios-data-export.json');
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },
  /** Delete all of the requesting user's data (POST /api/v1/data/delete).
   * Requires explicit confirmation server-side. Shared job listings are
   * never deleted; audit log entries are retained as accountability
   * records — the response says exactly what was deleted and kept. */
  deleteAllMyData: () =>
    apiRequest<DataDeleteResult>('/api/v1/data/delete', { method: 'POST', body: { confirm: true } }),
  agentChat: (
    message: string,
    runId?: string,
    traceId?: string,
    threadId?: string,
    workspaceContext?: WorkspaceContext,
  ) =>
    apiRequest<AgentChatResponse>('/api/v1/agent/chat', {
      method: 'POST',
      body: {
        message,
        runId,
        traceId,
        threadId,
        ...(workspaceContext ? { workspaceContext } : {}),
      },
    }),
  listAgentThreads: () => apiRequest<AgentThreadList>('/api/v1/agent/threads'),
  createAgentThread: (title?: string) =>
    apiRequest<AgentThreadDetail>('/api/v1/agent/threads', { method: 'POST', body: title ? { title } : {} }),
  getAgentThread: (threadId: string) =>
    apiRequest<AgentThreadDetail>(`/api/v1/agent/threads/${threadId}`),
  activateAgentThread: (threadId: string) =>
    apiRequest<AgentThreadDetail>(`/api/v1/agent/threads/${threadId}/activate`, { method: 'POST' }),
  clearAgentThread: (threadId: string) =>
    apiRequest<AgentThreadDetail>(`/api/v1/agent/threads/${threadId}/clear`, { method: 'POST' }),
  compactAgentThread: (threadId: string) =>
    apiRequest<AgentThreadDetail>(`/api/v1/agent/threads/${threadId}/compact`, { method: 'POST' }),
  deleteAgentThread: (threadId: string) =>
    apiRequest<AgentThreadList>(`/api/v1/agent/threads/${threadId}`, { method: 'DELETE' }),
  // Live browser session (spec §20): the agent's current page, status,
  // latest screenshot and step log. Poll while a session is active.
  getBrowserSession: () => apiRequest<BrowserSession>('/api/v1/agent/browser'),
  getBrowserSessionById: (runId: string) => apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}`),
  pauseBrowser: (runId: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/pause`, { method: 'POST' }),
  resumeBrowser: (runId: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/resume`, { method: 'POST' }),
  takeOverBrowser: (runId: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/take-over`, { method: 'POST' }),
  handBackBrowser: (runId: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/hand-back`, { method: 'POST' }),
  closeBrowser: (runId: string) =>
    apiRequest<{ closed: boolean; runId: string }>(`/api/v1/agent/browser/${runId}/close`, { method: 'POST' }),
  submitBrowserSession: (runId: string) =>
    apiRequest<{ ok: boolean; status: string; appliedAt?: string | null; verification?: unknown; applicationId: string }>(
      `/api/v1/agent/browser/${encodeURIComponent(runId)}/submit`,
      { method: 'POST', body: {}, idempotencyKey: newIdempotencyKey() },
    ),
  navigateBrowser: (runId: string, url: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/navigate`, { method: 'POST', body: { url } }),
  backBrowser: (runId: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/back`, { method: 'POST' }),
  forwardBrowser: (runId: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/forward`, { method: 'POST' }),
  reloadBrowser: (runId: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/reload`, { method: 'POST' }),
  listBrowserTabs: (runId: string) =>
    apiRequest<BrowserTabsResponse>(`/api/v1/agent/browser/${encodeURIComponent(runId)}/tabs`),
  activateBrowserTab: (runId: string, index: number) =>
    apiRequest<BrowserTabsResponse>(`/api/v1/agent/browser/${encodeURIComponent(runId)}/tabs/${index}/activate`, { method: 'POST' }),
  closeBrowserTab: (runId: string, index: number) =>
    apiRequest<BrowserTabsResponse>(`/api/v1/agent/browser/${encodeURIComponent(runId)}/tabs/${index}`, { method: 'DELETE' }),
  getBrowserWsUrl: (runId: string): string => {
    const encoded = encodeURIComponent(runId);
    const base = API_BASE && /^https?:\/\//i.test(API_BASE) ? API_BASE : getDesktopRuntime()?.apiUrl;
    if (base && /^https?:\/\//i.test(base)) {
      const parsed = new URL(base);
      const proto = parsed.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${proto}//${parsed.host}/api/v1/agent/browser/${encoded}/stream`;
    }
    if (typeof window !== 'undefined' && window.location?.host) {
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${proto}//${window.location.host}/api/v1/agent/browser/${encoded}/stream`;
    }
    return `/api/v1/agent/browser/${encoded}/stream`;
  },
  getBrowserWsProtocols: (): string[] | undefined =>
    isDesktopRuntime() && desktopAccessToken ? ['cios-bearer', desktopAccessToken] : undefined,
  clickBrowser: (runId: string, selector: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/click`, { method: 'POST', body: { selector } }),
  fillBrowser: (runId: string, selector: string, value: string) =>
    apiRequest<BrowserSession>(`/api/v1/agent/browser/${runId}/fill`, { method: 'POST', body: { selector, value } }),
  getAgentRun: (runId: string) => apiRequest<AgentRunStatus>(`/api/v1/agent/runs/${runId}`),
  listInputRequests: async (status?: string): Promise<AgentInputRequest[]> => {
    const res = await apiRequest<AgentInputRequest[] | { items?: AgentInputRequest[] }>(
      `/api/v1/agent/input-requests${buildQuery({ status })}`,
    );
    return Array.isArray(res) ? res : (res?.items ?? []);
  },
  answerInputRequest: (requestId: string, answers: Record<string, string>, saveToMemory = true) =>
    apiRequest<AgentInputRequest>(`/api/v1/agent/input-requests/${encodeURIComponent(requestId)}/answer`, {
      method: 'POST',
      body: { answers, saveToMemory },
    }),
  cancelInputRequest: (requestId: string) =>
    apiRequest<AgentInputRequest>(`/api/v1/agent/input-requests/${encodeURIComponent(requestId)}/cancel`, {
      method: 'POST',
      body: {},
    }),
  listQaMemories: (profileId?: string) =>
    apiRequest<QaMemoryEntry[]>(`/api/v1/agent/qa-memory${buildQuery({ profileId })}`),
  createQaMemory: (body: { questionText: string; answerText: string; fieldCategory?: string; profileId?: string | null }) =>
    apiRequest<QaMemoryEntry>('/api/v1/agent/qa-memory', { method: 'POST', body }),
  updateQaMemory: (memoryId: string, body: { answerText?: string; fieldCategory?: string; questionText?: string }) =>
    apiRequest<QaMemoryEntry>(`/api/v1/agent/qa-memory/${encodeURIComponent(memoryId)}`, { method: 'PATCH', body }),
  deleteQaMemory: (memoryId: string) =>
    apiRequest<{ deleted: boolean; id: string }>(`/api/v1/agent/qa-memory/${encodeURIComponent(memoryId)}`, { method: 'DELETE' }),
  listPlaybooks: (profileId?: string) =>
    apiRequest<AgentPlaybookRule[]>(`/api/v1/agent/playbooks${buildQuery({ profileId })}`),
  deletePlaybook: (ruleId: string) =>
    apiRequest<{ deleted: boolean; id: string }>(`/api/v1/agent/playbooks/${encodeURIComponent(ruleId)}`, { method: 'DELETE' }),
  getConfig: () => apiRequest<ConfigSnapshot>('/api/v1/config'),
  getAuditLog: async (limit = 50, cursor?: string, actor?: string, action?: string) => {
    // The list endpoint returns date/actor/action/detail only (no trace ids,
    // run ids or hashes — those stay in the DB). Chain integrity comes from
    // the dedicated summary endpoint; a failed integrity read leaves
    // chainValid undefined and the UI shows no integrity line.
    const page = await apiRequest<AuditLogPage>(`/api/v1/audit-log${buildQuery({ limit, cursor, actor, action })}`);
    let chainValid: boolean | undefined;
    try {
      const integrity = await apiRequest<{ auditChainValid: boolean }>('/api/v1/audit-log/integrity');
      chainValid = integrity.auditChainValid;
    } catch { /* integrity unavailable — show no line rather than a wrong one */ }
    return { ...page, chainValid };
  },
  getAuditLogEntry: (entryId: string) =>
    apiRequest<AuditLogEntry>(`/api/v1/audit-log/${encodeURIComponent(entryId)}`),
  exportAuditLog: async (format: 'json' | 'csv' = 'json'): Promise<Blob> => {
    const res = await fetchWithAuth(`/api/v1/audit-log/export${buildQuery({ format })}`, { method: 'GET' });
    if (!res.ok) {
      let data: unknown = null;
      try { data = await res.json(); } catch { /* empty body */ }
      const body = data as { code?: string; message?: string; detail?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? body?.detail ?? `Export failed (${res.status})`, res.status);
    }
    return res.blob();
  },
  purgeAuditLog: (olderThanDays: number) =>
    apiRequest<AuditLogPurgeResult>('/api/v1/audit-log/purge', { method: 'POST', body: { olderThanDays } }),
  fetchAuditLogStream: async (once = true, signal?: AbortSignal): Promise<Response> => {
    const res = await fetchWithAuth(`/api/v1/audit-log/stream${buildQuery({ once })}`, {
      method: 'GET',
      headers: { Accept: 'text/event-stream' },
      signal,
    });
    if (!res.ok) {
      let data: unknown = null;
      try { data = await res.json(); } catch { /* empty body */ }
      const body = data as { code?: string; message?: string; detail?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? body?.detail ?? `Stream failed (${res.status})`, res.status);
    }
    return res;
  },
  login: async (email: string, password: string) => {
    const res = await apiRequest<AuthSessionResponse>('/auth/login', { method: 'POST', body: { email, password } });
    storeDesktopSession(res);
    return res;
  },
  register: async (email: string, password: string, name?: string, profileName?: string) => {
    const res = await apiRequest<AuthSessionResponse>('/auth/register', { method: 'POST', body: { email, password, name, profileName } });
    storeDesktopSession(res);
    return res;
  },
  getOnboarding: () => apiRequest<OnboardingStatus>('/auth/onboarding'),
  completeOnboarding: (input: OnboardingInput) =>
    apiRequest<OnboardingStatus>('/auth/onboarding', { method: 'POST', body: input }),
  revokeRefreshToken: async (refreshToken?: string) => {
    const rt = refreshToken ?? (isDesktopRuntime() ? desktopRefreshToken ?? undefined : undefined);
    try {
      await apiRequest<void>('/auth/revoke', { method: 'POST', body: rt ? { refreshToken: rt } : {} });
    } finally {
      clearTokens();
    }
  },
  listProfiles: () => apiRequest<Profile[]>('/api/v1/profiles'),
  createProfile: (input: ProfileInput) =>
    apiRequest<Profile>('/api/v1/profiles', { method: 'POST', body: input }),
  updateProfile: (profileId: string, input: ProfileUpdateInput) =>
    apiRequest<Profile>(`/api/v1/profiles/${profileId}`, { method: 'PATCH', body: input }),
  activateProfile: (profileId: string) =>
    apiRequest<Profile>(`/api/v1/profiles/${profileId}/activate`, { method: 'POST' }),
  deleteProfile: (profileId: string) =>
    apiRequest<{ deleted: boolean; profileId: string; activeProfileId: string | null }>(`/api/v1/profiles/${profileId}`, { method: 'DELETE' }),
  extractProfileFromResume: async (file: File, profileId?: string): Promise<ExtractProfileFromResumeOut> => {
    const form = new FormData();
    form.append('file', file);
    const qs = buildQuery({ profileId });
    const res = await fetchWithAuth(`/api/v1/profiles/extract-resume${qs}`, {
      method: 'POST',
      body: form,
    });
    let data: unknown = null;
    try { data = await res.json(); } catch { /* empty body */ }
    if (!res.ok) {
      const body = data as { code?: string; message?: string; detail?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? body?.detail ?? `Extraction failed (${res.status})`, res.status);
    }
    return data as ExtractProfileFromResumeOut;
  },
  uploadResume: async (file: File, profileId?: string): Promise<Resume> => {
    const form = new FormData();
    form.append('file', file);
    const qs = buildQuery({ profileId });
    const res = await fetchWithAuth(`/api/v1/resumes/upload${qs}`, {
      method: 'POST',
      body: form,
    });
    let data: unknown = null;
    try { data = await res.json(); } catch { /* empty body */ }
    if (!res.ok) {
      const body = data as { code?: string; message?: string; detail?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? body?.detail ?? `Upload failed (${res.status})`, res.status);
    }
    return data as Resume;
  },
  downloadDocument: async (documentId: string, format: 'pdf' | 'docx', fallbackName?: string): Promise<void> => {
    const res = await fetchWithAuth(`/api/v1/documents/${encodeURIComponent(documentId)}/export${buildQuery({ format })}`, {
      method: 'GET',
    });
    if (!res.ok) {
      let data: unknown = null;
      try { data = await res.json(); } catch { /* empty body */ }
      const body = data as { code?: string; message?: string; detail?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? body?.detail ?? `Export failed (${res.status})`, res.status);
    }
    const blob = await res.blob();
    const disposition = res.headers.get('Content-Disposition') ?? '';
    const filename = disposition.match(/filename="?([^";]+)"?/)?.[1]
      ?? fallbackName
      ?? `document.${format}`;
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },
  fetchDocumentPdfWithMeta: async (documentId: string): Promise<DocumentPdfWithMeta> => {
    const res = await fetchWithAuth(`/api/v1/documents/${encodeURIComponent(documentId)}/export?format=pdf`, {
      method: 'GET',
    });
    if (!res.ok) {
      let data: unknown = null;
      try { data = await res.json(); } catch { /* empty body */ }
      const body = data as { code?: string; message?: string; detail?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? body?.detail ?? `Preview failed (${res.status})`, res.status);
    }
    const rawCount = res.headers?.get?.('X-Page-Count');
    const parsed = rawCount ? Number.parseInt(rawCount, 10) : NaN;
    const pageCount = Number.isFinite(parsed) && parsed > 0 ? parsed : null;
    const blob = await res.blob();
    return { blob, pageCount };
  },
  fetchDocumentPdfBlob: async (documentId: string): Promise<Blob> => {
    const { blob } = await api.fetchDocumentPdfWithMeta(documentId);
    return blob;
  },
  uploadJobDocument: async (jobId: string, file: File, kind: 'resume' | 'cover_letter'): Promise<CustomJobDocumentOut> => {
    const form = new FormData();
    form.append('file', file);
    form.append('kind', kind);
    const res = await fetchWithAuth(`/api/v1/jobs/${encodeURIComponent(jobId)}/documents/upload`, {
      method: 'POST',
      body: form,
    });
    let data: unknown = null;
    try { data = await res.json(); } catch { /* empty body */ }
    if (!res.ok) {
      const body = data as { code?: string; message?: string; detail?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? body?.detail ?? `Upload failed (${res.status})`, res.status);
    }
    return data as CustomJobDocumentOut;
  },
  generateMasterResume: (body: GenerateMasterResumeIn) =>
    apiRequest<GenerateMasterResumeOut>('/api/v1/resumes/generate-master', { method: 'POST', body }),
  generateMasterCoverLetter: (body: GenerateMasterCoverIn) =>
    apiRequest<GenerateMasterCoverOut>('/api/v1/cover-letters/generate-master', { method: 'POST', body }),
  deleteDocument: (documentId: string) => apiRequest<void>(`/api/v1/documents/${documentId}`, { method: 'DELETE' }),
  selectDocument: (documentId: string, opts?: { pruneOthers?: boolean }) =>
    apiRequest<SelectDocumentResult>(`/api/v1/documents/${encodeURIComponent(documentId)}/select`, {
      method: 'POST',
      body: { pruneOthers: opts?.pruneOthers ?? false },
    }),
  // Messaging channels (Section 4.3): Telegram & WhatsApp approval cards and remote decisions.
  getChannelStatus: () => apiRequest<ChannelStatus>('/api/v1/channels/status'),
  updateTelegramConfig: (input: TelegramConfigInput) =>
    apiRequest<ChannelStatus>('/api/v1/channels/telegram/config', { method: 'POST', body: input }),
  deleteTelegramToken: () =>
    apiRequest<ChannelStatus>('/api/v1/channels/telegram/token', { method: 'DELETE' }),
  testTelegramChannel: () =>
    apiRequest<ChannelActionResult>('/api/v1/channels/telegram/test', { method: 'POST', body: {} }),
  pollTelegramChannel: () =>
    apiRequest<ChannelActionResult>('/api/v1/channels/telegram/poll', { method: 'POST', body: {} }),
  updateWhatsAppConfig: (input: WhatsAppConfigInput) =>
    apiRequest<ChannelStatus>('/api/v1/channels/whatsapp/config', { method: 'POST', body: input }),
  pairWhatsApp: () =>
    apiRequest<WhatsAppPairState>('/api/v1/channels/whatsapp/pair', { method: 'POST', body: {} }),
  getWhatsAppPairing: () => apiRequest<WhatsAppPairState>('/api/v1/channels/whatsapp/pairing'),
  disconnectWhatsApp: () =>
    apiRequest<ChannelActionResult>('/api/v1/channels/whatsapp/disconnect', { method: 'POST', body: {} }),
  proposeChannelCard: (input: ChannelProposeInput) =>
    apiRequest<ChannelActionResult>('/api/v1/channels/propose', { method: 'POST', body: input }),
  // Phase 10.1: Automation rules engine.
  listRules: () => apiRequest<AutomationRule[]>('/api/v1/rules'),
  createRule: (body: AutomationRuleCreate) =>
    apiRequest<AutomationRule>('/api/v1/rules', { method: 'POST', body }),
  updateRule: (ruleId: string, body: AutomationRuleUpdate) =>
    apiRequest<AutomationRule>(`/api/v1/rules/${encodeURIComponent(ruleId)}`, { method: 'PATCH', body }),
  deleteRule: (ruleId: string) =>
    apiRequest<{ deleted: boolean; id: string }>(`/api/v1/rules/${encodeURIComponent(ruleId)}`, { method: 'DELETE' }),
  // Phase 10.2 & 10.3: Soft-delete trash, restore, and application notes/tags.
  listTrashedApplications: () => apiRequest<Application[]>('/api/v1/applications/trash'),
  deleteApplication: (id: string, opts?: { permanent?: boolean }) =>
    apiRequest<{ deleted: boolean; id: string; permanent?: boolean }>(
      `/api/v1/applications/${encodeURIComponent(id)}${opts?.permanent ? '?permanent=true' : ''}`,
      { method: 'DELETE' },
    ),
  restoreApplication: (id: string) =>
    apiRequest<Application>(`/api/v1/applications/${encodeURIComponent(id)}/restore`, { method: 'POST' }),
  updateApplicationMeta: (id: string, body: { notes?: ApplicationNote[]; tags?: string[] }) =>
    apiRequest<Application>(`/api/v1/applications/${encodeURIComponent(id)}`, { method: 'PATCH', body }),
  // Phase 10.3: Follow-up templates.
  listFollowUpTemplates: () => apiRequest<FollowUpTemplate[]>('/api/v1/follow-up-templates'),
  createFollowUpTemplate: (body: FollowUpTemplateCreate) =>
    apiRequest<FollowUpTemplate>('/api/v1/follow-up-templates', { method: 'POST', body }),
  updateFollowUpTemplate: (id: string, body: FollowUpTemplateUpdate) =>
    apiRequest<FollowUpTemplate>(`/api/v1/follow-up-templates/${encodeURIComponent(id)}`, { method: 'PATCH', body }),
  deleteFollowUpTemplate: (id: string) =>
    apiRequest<{ deleted: boolean; id: string }>(`/api/v1/follow-up-templates/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  renderFollowUpTemplate: (
    id: string,
    vars: { company?: string; role?: string; contactName?: string; appliedDate?: string },
  ) =>
    apiRequest<FollowUpTemplateRender>(`/api/v1/follow-up-templates/${encodeURIComponent(id)}/render`, {
      method: 'POST',
      body: vars,
    }),
  // Phase 11.1: System health diagnostics & operations.
  getSystemHealth: () => apiRequest<SystemHealth>('/api/v1/system/health'),
  getSystemPlugins: async (): Promise<SystemPluginEntry[]> => {
    const res = await apiRequest<SystemPluginEntry[] | { plugins?: SystemPluginEntry[]; items?: SystemPluginEntry[] }>(
      '/api/v1/system/plugins',
    );
    return Array.isArray(res) ? res : (res?.plugins ?? res?.items ?? []);
  },
  getSystemCostLedgerCsv: async (): Promise<Blob> => {
    const res = await fetchWithAuth('/api/v1/system/cost-ledger?format=csv', { method: 'GET' });
    if (!res.ok) {
      let data: unknown = null;
      try { data = await res.json(); } catch { /* empty body */ }
      const body = data as { code?: string; message?: string; detail?: string } | null;
      throw new ApiError(body?.code ?? `HTTP_${res.status}`, body?.message ?? body?.detail ?? `Export failed (${res.status})`, res.status);
    }
    return res.blob();
  },
  getSystemErrors: async (limit = 20): Promise<SystemErrorEntry[]> => {
    const res = await apiRequest<SystemErrorEntry[] | { errors?: SystemErrorEntry[]; items?: SystemErrorEntry[] }>(
      `/api/v1/system/errors${buildQuery({ limit })}`,
    );
    return Array.isArray(res) ? res : (res?.errors ?? res?.items ?? []);
  },
  // Mobile Access: private Tailnet remote access & 60s quick-pair QR flow.
  getMobileAccessStatus: () => apiRequest<MobileAccessStatus>('/api/v1/mobile-access/status'),
  enableMobileAccess: (hostname?: string) =>
    apiRequest<MobileAccessStatus>('/api/v1/mobile-access/enable', {
      method: 'POST',
      body: hostname ? { hostname } : {},
    }),
  disableMobileAccess: () =>
    apiRequest<MobileAccessStatus>('/api/v1/mobile-access/disable', { method: 'POST', body: {} }),
  createMobilePairToken: () =>
    apiRequest<MobilePairTokenOut>('/api/v1/mobile-access/pair-token', { method: 'POST', body: {} }),
  exchangeMobilePairToken: async (token: string) => {
    const res = await apiRequest<AuthSessionResponse>('/api/v1/mobile-access/pair-exchange', {
      method: 'POST',
      body: { token },
    });
    storeDesktopSession(res);
    return res;
  },
};
