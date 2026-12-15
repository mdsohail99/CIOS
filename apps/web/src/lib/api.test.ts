import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { buildQuery, newIdempotencyKey, ApiError, apiRequest, api, setToken, clearTokens, getToken } from './api';
import { useAppStore } from '../store/app-store';

describe('api helpers', () => {
  beforeEach(() => {
    localStorage.clear();
    useAppStore.setState({ user: null, authChecked: false, settings: null, activeProfile: null, autoStopped: false });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    useAppStore.setState({ user: null, authChecked: false, settings: null, activeProfile: null, autoStopped: false });
  });

  it('buildQuery omits undefined/empty values', () => {
    expect(buildQuery({ query: 'eng', limit: 20, cursor: undefined, source: '' })).toBe('?query=eng&limit=20');
  });
  it('idempotency keys are unique', () => { expect(newIdempotencyKey()).not.toBe(newIdempotencyKey()); });
  it('throws BACKEND_UNAVAILABLE when fetch fails', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('down'));
    await expect(apiRequest('/api/v1/jobs')).rejects.toMatchObject({ code: 'BACKEND_UNAVAILABLE' });
    expect(fetchSpy).toHaveBeenCalled();
  });
  it('throws the server error code on non-2xx', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ code: 'AUTO_CAP_EXCEEDED', message: 'Cap reached' }), { status: 429 }),
    );
    await expect(apiRequest('/api/v1/jobs/x/apply', { method: 'POST' })).rejects.toBeInstanceOf(ApiError);
  });
  it('submitApplication POSTs to /api/v1/applications/{id}/submit with an Idempotency-Key and credentials include', async () => {
    const app = { id: 'app-1', status: 'applied' };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify(app), { status: 200 }),
    );
    const result = await api.submitApplication('app-1');
    expect(result).toEqual(app);
    expect(fetchSpy).toHaveBeenCalledWith(
      '/api/v1/applications/app-1/submit',
      expect.objectContaining({ method: 'POST', credentials: 'include' }),
    );
    const headers = (fetchSpy.mock.calls[0][1] as RequestInit).headers as Record<string, string>;
    expect(headers['Idempotency-Key']).toBeTruthy();
  });
  it('submitApplication surfaces a 404 from the backend', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ code: 'NOT_FOUND', message: 'Not found' }), { status: 404 }),
    );
    await expect(api.submitApplication('app-1')).rejects.toMatchObject({ code: 'NOT_FOUND', status: 404 });
  });
  it('getAuditLog merges the chain-integrity summary from the integrity endpoint', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      const u = String(url);
      if (u.includes('/audit-log/integrity')) {
        return new Response(JSON.stringify({ auditChainValid: true }), { status: 200 });
      }
      return new Response(JSON.stringify({ items: [], pagination: { nextCursor: null, hasMore: false } }), { status: 200 });
    });
    const page = await api.getAuditLog();
    expect(page.chainValid).toBe(true);
    expect(fetchSpy).toHaveBeenCalledWith(expect.stringContaining('/api/v1/audit-log/integrity'), expect.anything());
  });
  it('getAuditLog leaves chainValid undefined when the integrity endpoint is down', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      const u = String(url);
      if (u.includes('/audit-log/integrity')) return new Response('{}', { status: 500 });
      return new Response(JSON.stringify({ items: [], pagination: { nextCursor: null, hasMore: false } }), { status: 200 });
    });
    const page = await api.getAuditLog();
    expect(page.chainValid).toBeUndefined();
  });

  it('never persists browser JWTs in localStorage and cleans up legacy keys while preserving install token', () => {
    localStorage.setItem('cios-access-token', 'legacy-access');
    localStorage.setItem('cios-refresh-token', 'legacy-refresh');
    localStorage.setItem('cios-install-token', 'desktop-install-token');

    setToken('new-access', 'new-refresh');
    expect(localStorage.getItem('cios-access-token')).toBeNull();
    expect(localStorage.getItem('cios-refresh-token')).toBeNull();
    expect(localStorage.getItem('cios-install-token')).toBe('desktop-install-token');
    expect(getToken()).toBe('desktop-install-token');

    localStorage.setItem('cios-access-token', 'stale');
    clearTokens();
    expect(localStorage.getItem('cios-access-token')).toBeNull();
    expect(localStorage.getItem('cios-refresh-token')).toBeNull();
    expect(localStorage.getItem('cios-install-token')).toBe('desktop-install-token');
  });

  it('sends credentials: include on all 4 fetch paths (apiRequest, speakText, uploadVoiceAnswer, exportMyData)', async () => {
    const createObjectURL = vi.fn(() => 'blob:mock-url');
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, writable: true, value: createObjectURL });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, writable: true, value: revokeObjectURL });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      const u = String(url);
      if (u.includes('/api/v1/voice/speak')) {
        return new Response(new Blob(['audio'], { type: 'audio/mpeg' }), { status: 200 });
      }
      if (u.includes('/api/v1/voice/sessions')) {
        return new Response(JSON.stringify({ id: 'vs-1', wordCount: 10, scorable: true }), { status: 200 });
      }
      if (u.includes('/api/v1/data/export')) {
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { 'Content-Disposition': 'attachment; filename="cios-data-export.json"' },
        });
      }
      return new Response(JSON.stringify({ items: [] }), { status: 200 });
    });

    await apiRequest('/api/v1/jobs');
    await api.speakText('Hello world');
    await api.uploadVoiceAnswer(new Blob(['webm'], { type: 'audio/webm' }), 'Tell me about yourself');
    await api.exportMyData('json');

    expect(fetchSpy).toHaveBeenCalledTimes(4);
    for (const call of fetchSpy.mock.calls) {
      expect((call[1] as RequestInit).credentials).toBe('include');
    }
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock-url');
  });

  it('on 401 triggers one POST /auth/refresh with credentials include and retries the original request once', async () => {
    let jobsCalls = 0;
    let refreshCalls = 0;
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      const u = String(url);
      if (u.endsWith('/auth/refresh')) {
        refreshCalls += 1;
        return new Response(JSON.stringify({ accessToken: 'fresh', refreshToken: 'fresh-r', expiresInSeconds: 900 }), { status: 200 });
      }
      jobsCalls += 1;
      if (jobsCalls === 1) {
        return new Response(JSON.stringify({ code: 'UNAUTHORIZED', message: 'Expired' }), { status: 401 });
      }
      return new Response(JSON.stringify({ items: [{ id: 'j1' }] }), { status: 200 });
    });

    const data = await apiRequest<{ items: Array<{ id: string }> }>('/api/v1/jobs');
    expect(data).toEqual({ items: [{ id: 'j1' }] });
    expect(jobsCalls).toBe(2);
    expect(refreshCalls).toBe(1);
    const refreshCall = fetchSpy.mock.calls.find(([u]) => String(u).endsWith('/auth/refresh'));
    expect(refreshCall?.[1]).toMatchObject({ method: 'POST', credentials: 'include' });
  });

  it('deduplicates concurrent 401 refreshes into a single POST /auth/refresh request', async () => {
    let refreshCalls = 0;
    const attempts: Record<string, number> = {};
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      const u = String(url);
      if (u.endsWith('/auth/refresh')) {
        refreshCalls += 1;
        await new Promise((r) => setTimeout(r, 10));
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      }
      attempts[u] = (attempts[u] ?? 0) + 1;
      if (attempts[u] === 1) {
        return new Response(JSON.stringify({ code: 'UNAUTHORIZED', message: 'Expired' }), { status: 401 });
      }
      return new Response(JSON.stringify({ path: u }), { status: 200 });
    });

    const [a, b, c] = await Promise.all([
      apiRequest<{ path: string }>('/api/v1/jobs'),
      apiRequest<{ path: string }>('/api/v1/settings'),
      apiRequest<{ path: string }>('/api/v1/profiles'),
    ]);
    expect(refreshCalls).toBe(1);
    expect(a.path).toBe('/api/v1/jobs');
    expect(b.path).toBe('/api/v1/settings');
    expect(c.path).toBe('/api/v1/profiles');
  });

  it('clears auth state when 401 refresh fails and throws the 401 ApiError', async () => {
    useAppStore.setState({
      user: { id: 'u1', email: 'a@example.com', name: 'Ada', createdAt: '2026-12-01' },
      authChecked: true,
    });
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      const u = String(url);
      if (u.endsWith('/auth/refresh')) {
        return new Response(JSON.stringify({ code: 'UNAUTHORIZED', message: 'Refresh revoked' }), { status: 401 });
      }
      return new Response(JSON.stringify({ code: 'UNAUTHORIZED', message: 'Expired' }), { status: 401 });
    });

    await expect(apiRequest('/api/v1/jobs')).rejects.toMatchObject({ code: 'UNAUTHORIZED', status: 401 });
    expect(useAppStore.getState().user).toBeNull();
    expect(useAppStore.getState().authChecked).toBe(true);
  });

  it('does not attempt refresh on excluded auth endpoints (/auth/login, /auth/register, /auth/refresh, /auth/revoke, /auth/external-*)', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ code: 'UNAUTHORIZED', message: 'Bad creds' }), { status: 401 }),
    );

    for (const path of ['/auth/login', '/auth/register', '/auth/refresh', '/auth/revoke', '/auth/external-login', '/auth/external-exchange']) {
      fetchSpy.mockClear();
      await expect(apiRequest(path, { method: 'POST', body: {} })).rejects.toMatchObject({ status: 401 });
      expect(fetchSpy).toHaveBeenCalledTimes(1);
    }
  });

  it('supports optional refreshToken on revokeRefreshToken and providerLogout', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      if (String(url).endsWith('/auth/revoke')) return new Response(null, { status: 204 });
      return new Response(JSON.stringify({ provider: 'local', providerSessionRevoked: true, providerLogoutUrl: null }), { status: 200 });
    });

    await api.revokeRefreshToken();
    await api.providerLogout();

    expect(fetchSpy).toHaveBeenNthCalledWith(1, '/auth/revoke', expect.objectContaining({ method: 'POST', credentials: 'include', body: '{}' }));
    expect(fetchSpy).toHaveBeenNthCalledWith(2, '/auth/provider/logout', expect.objectContaining({ method: 'POST', credentials: 'include', body: '{}' }));
  });

  it('supports tailoring endpoints (tailorResume with languageMode, tailorCoverLetter, listCoverLetters, getTailorStreamUrl)', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      const u = String(url);
      if (u.includes('/cover-letters')) {
        return new Response(JSON.stringify([{ id: 'cl-1', kind: 'tailored', version: 1, approved: false, content: { body: 'Hello' } }]), { status: 200 });
      }
      return new Response(JSON.stringify({ id: 'doc-1', kind: 'tailored', version: 1, approved: false, content: {}, diffVsMaster: [] }), { status: 200 });
    });

    await api.tailorResume('job-1', 'res-1', 'prof-1', 'job');
    await api.tailorCoverLetter('job-1', 'res-1', 'prof-1', 'auto');
    const letters = await api.listCoverLetters({ profileId: 'prof-1', kind: 'tailored', jobId: 'job-1' });

    expect(fetchSpy).toHaveBeenNthCalledWith(
      1,
      '/api/v1/jobs/job-1/tailor-resume',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ resumeId: 'res-1', profileId: 'prof-1', languageMode: 'job' }) }),
    );
    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/api/v1/jobs/job-1/tailor-cover-letter',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ resumeId: 'res-1', profileId: 'prof-1', languageMode: 'auto' }) }),
    );
    expect(fetchSpy).toHaveBeenNthCalledWith(
      3,
      '/api/v1/cover-letters?profileId=prof-1&kind=tailored&jobId=job-1',
      expect.objectContaining({ method: 'GET' }),
    );
    expect(letters).toHaveLength(1);
    expect(api.getTailorStreamUrl('job-1', { resumeId: 'res-1', languageMode: 'job', includeCoverLetter: true }))
      .toBe('/api/v1/jobs/job-1/tailor-stream?resumeId=res-1&languageMode=job&includeCoverLetter=true');
  });

  it('uploadResume posts FormData with credentials include (no manual Content-Type) and surfaces 422 errors; downloadDocument triggers Blob download', async () => {
    const createObjectURL = vi.fn(() => 'blob:doc-url');
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, writable: true, value: createObjectURL });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, writable: true, value: revokeObjectURL });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      const u = String(url);
      if (u.includes('/resumes/upload')) {
        return new Response(JSON.stringify({ id: 'res-2', kind: 'master', version: 2, approved: false, content: {} }), { status: 201 });
      }
      return new Response(new Blob(['%PDF-1.4'], { type: 'application/pdf' }), {
        status: 200,
        headers: { 'Content-Disposition': 'attachment; filename="tailored-resume.pdf"' },
      });
    });

    const file = new File(['resume bytes'], 'cv.pdf', { type: 'application/pdf' });
    const uploaded = await api.uploadResume(file, 'prof-1');
    expect(uploaded.id).toBe('res-2');
    expect(fetchSpy).toHaveBeenNthCalledWith(
      1,
      '/api/v1/resumes/upload?profileId=prof-1',
      expect.objectContaining({ method: 'POST', credentials: 'include' }),
    );
    const uploadInit = fetchSpy.mock.calls[0][1] as RequestInit;
    expect(uploadInit.body).toBeInstanceOf(FormData);
    expect((uploadInit.body as FormData).get('file')).toBe(file);
    expect((uploadInit.headers as Record<string, string>)['Content-Type']).toBeUndefined();

    await api.downloadDocument('doc-9', 'pdf');
    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/api/v1/documents/doc-9/export?format=pdf',
      expect.objectContaining({ method: 'GET', credentials: 'include' }),
    );
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:doc-url');

    fetchSpy.mockResolvedValueOnce(
      new Response(JSON.stringify({ code: 'SCAN_REJECTED', message: 'Image-only scanned PDF cannot be parsed.' }), { status: 422 }),
    );
    await expect(api.uploadResume(file)).rejects.toMatchObject({
      code: 'SCAN_REJECTED',
      message: 'Image-only scanned PDF cannot be parsed.',
      status: 422,
    });
  });

  it('streamTailorJob parses SSE frames incrementally and rejects on error stage or non-2xx', async () => {
    const encoder = new TextEncoder();
    const chunks = [
      'data: {"stage":"plan","status":"completed","detail":"Planning…","progress":15}\n\n',
      'data: {"stage":"rewrite","status":"running","detail":"Rewrit',
      'ing summary…","progress":50}\n\n',
      'data: {"stage":"verify","status":"completed","detail":"Verified facts.","progress":75}\n\n',
      'data: {"stage":"judge","status":"deterministic","detail":"Scored 86/100.","progress":90,"judgeScore":86}\n\n',
      'data: {"stage":"complete","status":"completed","detail":"Ready.","progress":100,"resumeId":"res-9","coverLetterId":"cl-9","atsScore":91}\n\n',
    ];
    let idx = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (idx < chunks.length) {
          controller.enqueue(encoder.encode(chunks[idx++]));
        } else {
          controller.close();
        }
      },
    });
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }),
    );

    const events: Array<{ stage: string; progress: number }> = [];
    const terminal = await api.streamTailorJob(
      'job-9',
      { profileId: 'prof-1', languageMode: 'de', includeCoverLetter: true },
      (ev) => events.push({ stage: ev.stage, progress: ev.progress }),
    );

    expect(fetchSpy).toHaveBeenCalledWith(
      '/api/v1/jobs/job-9/tailor-stream?profileId=prof-1&languageMode=de&includeCoverLetter=true',
      expect.objectContaining({
        method: 'GET',
        credentials: 'include',
        headers: expect.objectContaining({ Accept: 'text/event-stream' }),
      }),
    );
    expect(events.map((e) => e.stage)).toEqual(['plan', 'rewrite', 'verify', 'judge', 'complete']);
    expect(terminal).toMatchObject({ stage: 'complete', resumeId: 'res-9', coverLetterId: 'cl-9', atsScore: 91 });

    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response('data: {"stage":"error","status":"failed","detail":"No master resume","progress":0}\n\n', { status: 200 }),
    );
    await expect(api.streamTailorJob('job-9', {}, () => {})).rejects.toMatchObject({
      code: 'TAILOR_STREAM_ERROR',
      message: 'No master resume',
    });

    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ code: 'NOT_FOUND', message: 'Job not found' }), { status: 404 }),
    );
    await expect(api.streamTailorJob('job-404', {}, () => {})).rejects.toMatchObject({
      code: 'NOT_FOUND',
      status: 404,
    });
  });

  it('does not evict the signed-in user session when /auth/refresh fails with a transient 500 error', async () => {
    const { useAppStore } = await import('../store/app-store');
    useAppStore.setState({ user: { id: 'u-1', email: 'alex@example.com', name: 'Alex', createdAt: '' } });
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown) => {
      const target = String(url);
      if (target.endsWith('/auth/refresh')) {
        return new Response(JSON.stringify({ detail: 'database busy' }), { status: 500 });
      }
      return new Response(JSON.stringify({ code: 'UNAUTHORIZED', message: 'Expired' }), { status: 401 });
    });

    await expect(api.searchJobs()).rejects.toMatchObject({ status: 401 });
    expect(useAppStore.getState().user?.id).toBe('u-1');
  });

  it('supports browser toolbar endpoints (backBrowser, forwardBrowser, reloadBrowser) and getBrowserWsUrl', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ runId: 'run-1', status: 'user-control', control: 'user', steps: [] }), { status: 200 }),
    );
    await api.backBrowser('run-1');
    await api.forwardBrowser('run-1');
    await api.reloadBrowser('run-1');

    expect(fetchSpy).toHaveBeenNthCalledWith(1, '/api/v1/agent/browser/run-1/back', expect.objectContaining({ method: 'POST' }));
    expect(fetchSpy).toHaveBeenNthCalledWith(2, '/api/v1/agent/browser/run-1/forward', expect.objectContaining({ method: 'POST' }));
    expect(fetchSpy).toHaveBeenNthCalledWith(3, '/api/v1/agent/browser/run-1/reload', expect.objectContaining({ method: 'POST' }));
    expect(api.getBrowserWsUrl('run-1')).toMatch(/^wss?:\/\/.*\/api\/v1\/agent\/browser\/run-1\/stream$/);
  });

  it('uses in-memory Bearer + runtime WS URL in Tauri desktop runtime without touching localStorage', async () => {
    (globalThis as { __CIOS_RUNTIME__?: { apiUrl: string } }).__CIOS_RUNTIME__ = { apiUrl: 'http://127.0.0.1:54321' };
    clearTokens();
    try {
      const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown, init?: RequestInit) => {
        const u = String(url);
        if (u.endsWith('/auth/login')) {
          return new Response(JSON.stringify({ accessToken: 'atk-1', refreshToken: 'rtk-1', expiresInSeconds: 900, tokenType: 'Bearer' }), { status: 200 });
        }
        if (u.endsWith('/auth/me') && (init?.headers as Record<string, string>)?.Authorization === 'Bearer atk-1') {
          return new Response(JSON.stringify({ id: 'u1', email: 'a@b.com', name: 'A' }), { status: 200 });
        }
        if (u.endsWith('/auth/refresh')) {
          return new Response(JSON.stringify({ accessToken: 'atk-2', refreshToken: 'rtk-2', expiresInSeconds: 900, tokenType: 'Bearer' }), { status: 200 });
        }
        if (u.endsWith('/auth/revoke')) {
          return new Response(null, { status: 204 });
        }
        return new Response('{}', { status: 401 });
      });

      await api.login('a@b.com', 'secret123');
      expect(localStorage.getItem('cios-access-token')).toBeNull();
      expect(localStorage.getItem('cios-refresh-token')).toBeNull();
      expect(api.getBrowserWsUrl('run 1')).toBe('ws://127.0.0.1:54321/api/v1/agent/browser/run%201/stream');
      expect(api.getBrowserWsProtocols()).toEqual(['cios-bearer', 'atk-1']);

      const me = await api.getMe();
      expect(me.email).toBe('a@b.com');

      await api.revokeRefreshToken();
      expect(fetchSpy).toHaveBeenLastCalledWith('/auth/revoke', expect.objectContaining({ body: JSON.stringify({ refreshToken: 'rtk-1' }) }));
      expect(api.getBrowserWsProtocols()).toBeUndefined();
    } finally {
      clearTokens();
      delete (globalThis as { __CIOS_RUNTIME__?: unknown }).__CIOS_RUNTIME__;
    }
  });
});
