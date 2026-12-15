import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { AgentChatPanel } from './agent-chat-panel';
import { nextBrowserPollInterval } from '../hooks/use-agent-browser';
import { useAppStore } from '../../../store/app-store';
import type { AgentInputRequest, BrowserSession } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  agentChat: vi.fn(),
  streamAgentChat: vi.fn(),
  getBrowser: vi.fn(),
  takeOver: vi.fn(),
  pause: vi.fn(),
  close: vi.fn(),
  listInputRequests: vi.fn(),
  answerInputRequest: vi.fn(),
  cancelInputRequest: vi.fn(),
  listAgentThreads: vi.fn(),
  getAgentThread: vi.fn(),
  createAgentThread: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  // Section 4.2: the panel streams the turn first and only falls back to
  // the plain POST when the stream is unusable.
  streamAgentChat: (...args: unknown[]) => mocks.streamAgentChat(...args),
  api: {
    agentChat: (...args: unknown[]) => mocks.agentChat(...args),
    getBrowserSession: (...args: unknown[]) => mocks.getBrowser(...args),
    getBrowserSessionById: (...args: unknown[]) => mocks.getBrowser(...args),
    pauseBrowser: (...args: unknown[]) => mocks.pause(...args),
    takeOverBrowser: (...args: unknown[]) => mocks.takeOver(...args),
    handBackBrowser: vi.fn(),
    resumeBrowser: vi.fn(),
    closeBrowser: (...args: unknown[]) => mocks.close(...args),
    submitApplication: vi.fn(),
    listInputRequests: (...args: unknown[]) => mocks.listInputRequests(...args),
    answerInputRequest: (...args: unknown[]) => mocks.answerInputRequest(...args),
    cancelInputRequest: (...args: unknown[]) => mocks.cancelInputRequest(...args),
    listAgentThreads: (...args: unknown[]) => mocks.listAgentThreads(...args),
    getAgentThread: (...args: unknown[]) => mocks.getAgentThread(...args),
    createAgentThread: (...args: unknown[]) => mocks.createAgentThread(...args),
  },
}));

const SESSION: BrowserSession = {
  runId: 'run-1', userId: 'u1', jobId: 'job-1', jobTitle: 'Python Developer',
  applicationId: 'app-1', status: 'filling-form', control: 'agent', paused: false,
  currentUrl: 'https://jobs.lever.co/acme/123', live: true, liveError: null,
  dryRun: true,
  steps: [
    { seq: 1, at: '2026-11-30T00:00:00Z', action: 'navigate', url: 'https://jobs.lever.co/acme/123', detail: '', screenshotId: null },
    { seq: 2, at: '2026-11-30T00:00:01Z', action: 'fill', url: 'https://jobs.lever.co/acme/123', detail: 'selector=input[name="fullName"] value=[REDACTED]', screenshotId: null },
  ],
  latestScreenshotId: 'shot-1', latestScreenshot: 'data:image/png;base64,iVBOR', screenshotCount: 1,
};

function renderPanel() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><AgentChatPanel /></QueryClientProvider>);
}

describe('AgentChatPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ agentOpen: true, settings: null });
    // Authenticated by default: the browser poll is gated on a token
    // (NEW-1), mirroring the e2e fixtures' `cios-install-token`.
    localStorage.setItem('cios-install-token', 'test-install-token');
    mocks.agentChat.mockResolvedValue({
      runId: 'run-1', traceId: 'trace-1', reply: 'Found 2 jobs.',
      cards: [{ title: 'Python Developer', description: 'Acme — Perth' }],
      actionsTaken: ['search_jobs'], browserRunId: 'run-1',
    });
    mocks.getBrowser.mockResolvedValue(SESSION);
    // Default: the stream is unavailable, so every existing test exercises
    // the documented fallback to POST /agent/chat.
    mocks.streamAgentChat.mockRejectedValue(new Error('stream unavailable'));
    mocks.takeOver.mockResolvedValue({ ...SESSION, status: 'user-control', control: 'user' });
    mocks.close.mockResolvedValue({ closed: true, runId: 'run-1' });
    mocks.listInputRequests.mockResolvedValue([]);
    mocks.listAgentThreads.mockResolvedValue({ threads: [], activeThreadId: null });
  });
  afterEach(() => { useAppStore.setState({ agentOpen: false }); localStorage.removeItem('cios-install-token'); });

  it('quick action "Find jobs" triggers real agent work and shows the reply + cards', async () => {
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Find jobs' }));
    await waitFor(() => expect(mocks.agentChat).toHaveBeenCalledWith('Find jobs'));
    expect(await screen.findByText('Found 2 jobs.')).toBeTruthy();
    expect(screen.getByText('Python Developer')).toBeTruthy();
  });

  it('shows the Browser Automation mini-panel with status, job and step log', async () => {
    renderPanel();
    expect(await screen.findByText(/Browser Automation — Filling form/)).toBeTruthy();
    expect(screen.getByText(/Python Developer ·/)).toBeTruthy();
    // Step actions render as plain words, never raw slugs.
    expect(screen.getByText('Opened page')).toBeTruthy();
    expect(screen.queryByText('navigate')).toBeNull();
    expect(screen.getByTestId('browser-viewport-compact')).toBeTruthy();
    expect(screen.getByLabelText(/Browser Viewport preview of/)).toBeTruthy();
    expect(document.querySelector('img')).toBeNull();
    expect(document.body.textContent).not.toContain('LiveCanvas');
    expect(document.body.textContent).not.toContain('Console');
  });

  it('idle panel shows no Browser Automation card and a single Find jobs button', async () => {
    mocks.getBrowser.mockResolvedValue({ session: null });
    renderPanel();
    await waitFor(() => expect(mocks.getBrowser).toHaveBeenCalled());
    expect(screen.queryByRole('region', { name: 'Browser Automation' })).toBeNull();
    expect(screen.queryByText('No browser session is running.')).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Find jobs' })).toHaveLength(1);
  });

  it('End session calls the close endpoint and drops the session from the panel', async () => {
    // Once closed, the server reports no session — the panel must show
    // the idle state, not the ended session.
    mocks.getBrowser.mockImplementation(() =>
      mocks.close.mock.calls.length > 0 ? { session: null } : SESSION);
    renderPanel();
    await screen.findByText(/Browser Automation — Filling form/);
    fireEvent.click(screen.getByRole('button', { name: 'End session' }));
    await waitFor(() => expect(mocks.close).toHaveBeenCalledWith('run-1'));
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Browser Automation' })).toBeNull());
  });

  it('Take over hands control to the user, and full-screen opens the browser view', async () => {
    renderPanel();
    await screen.findByText(/Browser Automation — Filling form/);
    // After take-over the server (mocked here) reports user control on refetch.
    mocks.getBrowser.mockImplementation(() =>
      mocks.takeOver.mock.calls.length > 0
        ? { ...SESSION, status: 'user-control', control: 'user' }
        : SESSION);
    fireEvent.click(screen.getByRole('button', { name: 'Take over' }));
    await waitFor(() => expect(mocks.takeOver).toHaveBeenCalledWith('run-1'));
    // Wait for the control change to reach the panel before expanding.
    await screen.findByRole('button', { name: 'Hand back to assistant' });
    fireEvent.click(screen.getByRole('button', { name: 'Open full-screen' }));
    const dialog = screen.getByRole('dialog', { name: 'Browser Automation' });
    expect(dialog).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: 'Hand back to assistant' })).toBeTruthy();
  });

  it('Recent browser steps never show the raw launch error or internal ids (milestone-QA fix)', async () => {
    // Exact raw Playwright launch error QA quoted from the live panel,
    // plus the run_id / screenshot_id steps the worker writes.
    const rawLaunchError =
      'Waiting for you — Chromium could not be launched: Error: BrowserType.launch: Executable doesn\'t exist at '
      + '/home/hatch/.cache/ms-playwright/chromium_headless_shell-1148/chrome-linux/headless_shell '
      + '╔═══… ║ Looks like Playwright was just installed or updated. ║ Please run the following command to download new browsers: '
      + '║ playwright install ║ <3 Playwright Team ╚═══…';
    mocks.getBrowser.mockResolvedValue({
      ...SESSION, status: 'waiting-for-user', live: false, latestScreenshot: null,
      steps: [
        { seq: 1, at: '2026-11-30T00:00:00Z', action: 'session-started', url: '', detail: 'run_id=a7063965-9530-4fdc-9954-272f183036b8', screenshotId: null },
        { seq: 2, at: '2026-11-30T00:00:01Z', action: 'screenshot', url: '', detail: 'screenshot_id=05452742-1111-2222-3333-444455556666', screenshotId: '05452742-1111-2222-3333-444455556666' },
        { seq: 3, at: '2026-11-30T00:00:02Z', action: 'waiting-for-user', url: '', detail: rawLaunchError, screenshotId: null },
      ],
    });
    const { container } = renderPanel();
    await screen.findByText(/Browser Automation — Waiting for you/);
    // The detail is an inline text node after the step label, so match
    // it as a substring of the list item's own text.
    expect(screen.getByText(/Browser couldn't start — take over to continue\./)).toBeTruthy();
    expect(screen.getByText('Session started')).toBeTruthy();
    const text = container.textContent ?? '';
    for (const banned of ['.cache/ms-playwright', 'playwright install', "Executable doesn't exist",
      'chromium_headless_shell', '╔', '║', '╚', '═', '/home/hatch',
      'a7063965-9530-4fdc-9954-272f183036b8', '05452742-1111-2222-3333-444455556666',
      'run_id=', 'screenshot_id=', 'trace_id=']) {
      expect(text).not.toContain(banned);
    }
  });

  it('does not poll the authenticated browser endpoint with no token (NEW-1: unauthenticated /login)', async () => {
    localStorage.removeItem('cios-install-token');
    localStorage.removeItem('cios-access-token');
    renderPanel();
    // The panel still renders (chat + quick actions); the disabled query
    // never fetches, so the idle section (which needs isFetched) stays
    // hidden and the endpoint is never called.
    await screen.findByRole('button', { name: 'Find jobs' });
    await new Promise((r) => setTimeout(r, 50));
    expect(mocks.getBrowser).not.toHaveBeenCalled();
  });
});

// -- Section 4.2: SSE streaming turn -------------------------------------
// The panel streams POST /agent/chat/stream first. Tokens append to one
// agent message, card frames attach cards, a done frame stops the spinner,
// and any unusable stream falls back to the plain POST so it always answers.
function sseResponse(frames: string[]): Response {
  const body = new ReadableStream({
    start(controller) {
      const enc = new TextEncoder();
      for (const f of frames) controller.enqueue(enc.encode(f));
      controller.close();
    },
  });
  return {
    ok: true, status: 200, body,
    headers: new Headers({ 'content-type': 'text/event-stream' }),
  } as unknown as Response;
}

describe('AgentChatPanel streaming turn (Section 4.2)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ agentOpen: true, settings: null });
    localStorage.setItem('cios-install-token', 'test-install-token');
    mocks.getBrowser.mockResolvedValue({ session: null });
    mocks.listInputRequests.mockResolvedValue([]);
    mocks.listAgentThreads.mockResolvedValue({ threads: [], activeThreadId: null });
    mocks.agentChat.mockResolvedValue({
      runId: 'run-1', traceId: 'trace-1', reply: 'fallback reply', cards: [],
      actionsTaken: [], browserRunId: null,
    });
  });

  it('appends token frames progressively, attaches card frames and stops on done', async () => {
    mocks.streamAgentChat.mockResolvedValue(sseResponse([
      'event: token\ndata: {"text":"Found "}\n\n',
      'event: token\ndata: {"text":"2 jobs."}\n\n',
      'event: card\ndata: {"card":{"title":"Python Developer","description":"Acme — Perth"}}\n\n',
      'event: done\ndata: {}\n\n',
    ]));
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Find jobs' }));

    expect(await screen.findByText('Found 2 jobs.')).toBeTruthy();
    expect(screen.getByText('Python Developer')).toBeTruthy();
    // The stream answered, so the plain POST was never used.
    expect(mocks.agentChat).not.toHaveBeenCalled();
    // done cleared the spinner: the button is back to "Send", not "Sending…".
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy());
    expect(screen.queryByRole('button', { name: 'Sending…' })).toBeNull();
  });

  it('renders a trustScore card line', async () => {
    mocks.streamAgentChat.mockResolvedValue(sseResponse([
      'event: started\ndata: {"runId":"run-1"}\n\n',
      'event: token\ndata: {"text":"Recruiter review."}\n\n',
      'event: card\ndata: {"card":{"title":"Recruiter review","trustScore":72,"verdict":"MAYBE","description":"1 concern."}}\n\n',
      'event: done\ndata: {}\n\n',
    ]));
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Find jobs' }));

    expect(await screen.findByText('Recruiter review.')).toBeTruthy();
    expect(screen.getByText('72/100 · MAYBE')).toBeTruthy();
    expect(mocks.agentChat).not.toHaveBeenCalled();
  });

  it('pins the browserRunId carried by the done frame', async () => {
    // The non-streaming path pins it from res.browserRunId; the stream path
    // must not lose a session the turn started.
    mocks.getBrowser.mockResolvedValue(SESSION);
    mocks.streamAgentChat.mockResolvedValue(sseResponse([
      'event: started\ndata: {"runId":"run-1"}\n\n',
      'event: token\ndata: {"text":"Opened the page."}\n\n',
      'event: done\ndata: {"browserRunId":"browser-9"}\n\n',
    ]));
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Find jobs' }));

    await waitFor(() => expect(mocks.getBrowser).toHaveBeenCalledWith('browser-9'));
    expect(mocks.agentChat).not.toHaveBeenCalled();
  });

  it('does not fall back when only the started handshake arrived', async () => {
    // A started frame means the turn is already running: retrying would
    // run it twice (double write, double audit row, double LLM charge).
    mocks.streamAgentChat.mockResolvedValue(sseResponse([
      'event: started\ndata: {"runId":"run-1"}\n\n',
    ]));
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Find jobs' }));

    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy());
    expect(mocks.agentChat).not.toHaveBeenCalled();
  });

  it('falls back to POST /agent/chat when the response is not an event stream', async () => {
    mocks.streamAgentChat.mockResolvedValue({
      ok: true, status: 200, body: null,
      headers: new Headers({ 'content-type': 'application/json' }),
    } as unknown as Response);
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Find jobs' }));
    expect(await screen.findByText('fallback reply')).toBeTruthy();
    expect(mocks.agentChat).toHaveBeenCalledWith('Find jobs');
  });

  it('surfaces an error frame as the panel error instead of inventing a reply', async () => {
    mocks.streamAgentChat.mockResolvedValue(sseResponse([
      'event: error\ndata: {"message":"Assistant is unavailable."}\n\n',
    ]));
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Find jobs' }));
    expect(await screen.findByText('Assistant is unavailable.')).toBeTruthy();
    expect(mocks.agentChat).not.toHaveBeenCalled();
  });
});

describe('nextBrowserPollInterval (no endless 404 polling while idle)', () => {
  it('never polls with no session, polls every 2s while active, stops at terminal states', () => {
    expect(nextBrowserPollInterval(null)).toBe(false);
    expect(nextBrowserPollInterval(undefined)).toBe(false);
    expect(nextBrowserPollInterval({ ...SESSION, status: 'filling-form' })).toBe(2000);
    expect(nextBrowserPollInterval({ ...SESSION, status: 'ready-to-submit' })).toBe(2000);
    expect(nextBrowserPollInterval({ ...SESSION, status: 'paused' })).toBe(2000);
    expect(nextBrowserPollInterval({ ...SESSION, status: 'completed' })).toBe(false);
    expect(nextBrowserPollInterval({ ...SESSION, status: 'failed' })).toBe(false);
  });
});

describe('AgentChatPanel ready-to-submit gating (milestone-QA HIGH fix)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ agentOpen: true });
    localStorage.setItem('cios-install-token', 'test-install-token');
    mocks.getBrowser.mockResolvedValue(SESSION);
    mocks.listInputRequests.mockResolvedValue([]);
    mocks.listAgentThreads.mockResolvedValue({ threads: [], activeThreadId: null });
    mocks.streamAgentChat.mockRejectedValue(new Error('stream unavailable'));
  });

  it('a "ready-to-submit" session with a navigation error and no fills shows Waiting for you, never Ready to submit', async () => {
    mocks.getBrowser.mockResolvedValue({
      ...SESSION, status: 'ready-to-submit', live: true, latestScreenshot: null,
      steps: [
        { seq: 1, at: '2026-11-30T00:00:00Z', action: 'navigate', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: '', screenshotId: null },
        { seq: 2, at: '2026-11-30T00:00:01Z', action: 'navigation-error', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: 'Error: Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED at https://www.linkedin.com/jobs/view/4242424244 Call log: - navigating to "https://www.linkedin.com/jobs/view/4242424244", waiting until "domcontentloaded"', screenshotId: null },
        { seq: 3, at: '2026-11-30T00:00:02Z', action: 'fill-skipped', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: 'field=fullName no matching input on page', screenshotId: null },
      ],
    });
    renderPanel();
    await screen.findByText(/Browser Automation — Waiting for you/);
    expect(screen.queryByText(/Browser Automation — Ready to submit/)).toBeNull();
    expect(screen.getByText(/Couldn't open the job page, so the form wasn't filled/)).toBeTruthy();
    // The raw navigation error renders as plain words in recent steps.
    expect(screen.getByText(/Couldn't open the page — connection failed\./)).toBeTruthy();
    expect(screen.queryByText(/Page\.goto/)).toBeNull();
  });

  it('shows Needs you notice on waiting-for-user and CAPTCHA/MFA resume banner on user control', async () => {
    mocks.getBrowser.mockResolvedValueOnce({ ...SESSION, status: 'waiting-for-user', control: 'agent' });
    renderPanel();
    expect(await screen.findByText('Needs you — take over the browser to continue.')).toBeTruthy();

    mocks.getBrowser.mockResolvedValue({ ...SESSION, status: 'user-control', control: 'user' });
    mocks.takeOver.mockResolvedValue({ ...SESSION, status: 'user-control', control: 'user' });
    fireEvent.click(screen.getByRole('button', { name: 'Take over' }));

    expect(await screen.findByText('You have control — solve CAPTCHA / MFA or edit fields, then hand back to assistant to resume.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Hand back to assistant' })).toBeTruthy();
  });
});

describe('AgentChatPanel workspace context & dynamic ActionChips (Phase 6.2)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ agentOpen: true, settings: null });
    localStorage.setItem('cios-install-token', 'test-install-token');
    mocks.getBrowser.mockResolvedValue({ session: null });
    mocks.listInputRequests.mockResolvedValue([]);
    mocks.listAgentThreads.mockResolvedValue({ threads: [], activeThreadId: null });
    mocks.streamAgentChat.mockRejectedValue(new Error('stream unavailable'));
    mocks.agentChat.mockResolvedValue({
      runId: 'run-ctx', traceId: 'trace-ctx', reply: 'Context-aware reply.',
      cards: [], actionsTaken: [], browserRunId: null,
    });
  });

  afterEach(() => {
    useAppStore.setState({ agentOpen: false });
    localStorage.removeItem('cios-install-token');
  });

  it('on /jobs/job-42 shows job chips, cached Viewing pill, and forwards workspaceContext', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(['job', 'job-42'], {
      id: 'job-42',
      title: 'Staff Engineer',
      company: 'Canva',
    });

    render(
      <MemoryRouter initialEntries={['/jobs/job-42']}>
        <QueryClientProvider client={qc}>
          <AgentChatPanel />
        </QueryClientProvider>
      </MemoryRouter>,
    );

    expect(screen.getByTestId('workspace-context-pill').textContent).toContain('Viewing: Staff Engineer');
    expect(screen.getByTestId('workspace-context-pill').textContent).toContain('Canva');
    expect(screen.getByRole('button', { name: 'Tailor for this job' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Check skills gap' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Prepare application' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Find jobs' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Tailor for this job' }));

    const expectedCtx = {
      route: '/jobs/job-42',
      section: 'jobs',
      jobId: 'job-42',
      jobTitle: 'Staff Engineer',
      company: 'Canva',
    };
    await waitFor(() =>
      expect(mocks.agentChat).toHaveBeenCalledWith(
        'Tailor my resume for this job',
        undefined,
        undefined,
        undefined,
        expectedCtx,
      ),
    );
    expect(mocks.streamAgentChat).toHaveBeenCalledWith(
      'Tailor my resume for this job',
      undefined,
      undefined,
      undefined,
      expect.any(AbortSignal),
      expectedCtx,
    );
  });

  it('on /applications/app-7 shows application chips, Viewing pill, and forwards workspaceContext', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter initialEntries={['/applications/app-7']}>
        <QueryClientProvider client={qc}>
          <AgentChatPanel />
        </QueryClientProvider>
      </MemoryRouter>,
    );

    expect(screen.getByTestId('workspace-context-pill').textContent).toContain('Viewing: app-7');
    expect(screen.getByRole('button', { name: 'Draft follow-up' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Prep for interview' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Draft follow-up' }));

    await waitFor(() =>
      expect(mocks.agentChat).toHaveBeenCalledWith(
        'Draft a follow-up for this application',
        undefined,
        undefined,
        undefined,
        {
          route: '/applications/app-7',
          section: 'applications',
          applicationId: 'app-7',
        },
      ),
    );
  });

  it('on /resume shows resume chips and forwards section workspaceContext', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter initialEntries={['/resume']}>
        <QueryClientProvider client={qc}>
          <AgentChatPanel />
        </QueryClientProvider>
      </MemoryRouter>,
    );

    expect(screen.queryByTestId('workspace-context-pill')).toBeNull();
    expect(screen.getByRole('button', { name: 'Review like a recruiter' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Check skills gap' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Review like a recruiter' }));

    await waitFor(() =>
      expect(mocks.agentChat).toHaveBeenCalledWith(
        'Review my resume like a recruiter',
        undefined,
        undefined,
        undefined,
        { route: '/resume', section: 'resume' },
      ),
    );
  });

  it('on /interview shows interview chips', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter initialEntries={['/interview']}>
        <QueryClientProvider client={qc}>
          <AgentChatPanel />
        </QueryClientProvider>
      </MemoryRouter>,
    );

    expect(screen.getByRole('button', { name: 'Mock interview prep' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Show my applications' })).toBeTruthy();
  });
});

const PENDING_INPUT_REQUEST: AgentInputRequest = {
  id: 'req-42',
  runId: 'run-1',
  applicationId: 'app-1',
  jobId: 'job-1',
  jobTitle: 'Senior Backend Engineer',
  atsFamily: 'greenhouse',
  status: 'pending',
  questions: [
    {
      fieldKey: 'notice_period',
      label: 'What is your notice period?',
      required: true,
      inputType: 'text',
    },
    {
      fieldKey: 'work_auth',
      label: 'Are you legally authorized to work?',
      required: true,
      options: ['Yes', 'No'],
    },
  ],
};

describe('AgentChatPanel inline screening InputRequestCard (Phase 7.3)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ agentOpen: true, settings: null });
    localStorage.setItem('cios-install-token', 'test-install-token');
    mocks.getBrowser.mockResolvedValue({ ...SESSION, status: 'waiting-for-user' });
    mocks.streamAgentChat.mockRejectedValue(new Error('stream unavailable'));
    mocks.listInputRequests.mockResolvedValue([PENDING_INPUT_REQUEST]);
    mocks.listAgentThreads.mockResolvedValue({ threads: [], activeThreadId: null });
    mocks.answerInputRequest.mockResolvedValue({ ...PENDING_INPUT_REQUEST, status: 'answered' });
    mocks.cancelInputRequest.mockResolvedValue({ ...PENDING_INPUT_REQUEST, status: 'cancelled' });
  });

  afterEach(() => {
    useAppStore.setState({ agentOpen: false });
    localStorage.removeItem('cios-install-token');
  });

  it('renders pending screening questions, fills answers, submits with saveToMemory=true, and invalidates browser queries', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');

    render(
      <QueryClientProvider client={qc}>
        <AgentChatPanel />
      </QueryClientProvider>,
    );

    const card = await screen.findByTestId('input-request-card-req-42');
    expect(within(card).getByText('Senior Backend Engineer')).toBeTruthy();
    expect(within(card).getByText('greenhouse')).toBeTruthy();

    const saveCheckbox = within(card).getByLabelText('Remember my answers for future applications') as HTMLInputElement;
    expect(saveCheckbox.checked).toBe(true);

    // Submitting before answering required questions shows an alert and does not call API.
    fireEvent.click(within(card).getByRole('button', { name: 'Submit & Resume' }));
    expect(within(card).getByRole('alert').textContent).toContain('Please answer all required questions');
    expect(mocks.answerInputRequest).not.toHaveBeenCalled();

    fireEvent.change(within(card).getByLabelText(/What is your notice period\?/), {
      target: { value: '4 weeks' },
    });
    fireEvent.change(within(card).getByLabelText(/Are you legally authorized to work\?/), {
      target: { value: 'Yes' },
    });

    fireEvent.click(within(card).getByRole('button', { name: 'Submit & Resume' }));

    await waitFor(() =>
      expect(mocks.answerInputRequest).toHaveBeenCalledWith(
        'req-42',
        { notice_period: '4 weeks', work_auth: 'Yes' },
        true,
      ),
    );
    await waitFor(() => expect(screen.queryByTestId('input-request-card-req-42')).toBeNull());
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['agent-browser'] });
  });

  it('respects toggling saveToMemory off before submitting and handles { items } list payloads', async () => {
    mocks.listInputRequests.mockResolvedValue({ items: [PENDING_INPUT_REQUEST] });
    renderPanel();

    const card = await screen.findByTestId('input-request-card-req-42');
    const saveCheckbox = within(card).getByLabelText('Remember my answers for future applications') as HTMLInputElement;
    fireEvent.click(saveCheckbox);
    expect(saveCheckbox.checked).toBe(false);

    fireEvent.change(within(card).getByLabelText(/What is your notice period\?/), {
      target: { value: '2 weeks' },
    });
    fireEvent.change(within(card).getByLabelText(/Are you legally authorized to work\?/), {
      target: { value: 'No' },
    });

    fireEvent.click(within(card).getByRole('button', { name: 'Submit & Resume' }));

    await waitFor(() =>
      expect(mocks.answerInputRequest).toHaveBeenCalledWith(
        'req-42',
        { notice_period: '2 weeks', work_auth: 'No' },
        false,
      ),
    );
  });

  it('cancels a pending input request and removes the card', async () => {
    renderPanel();

    const card = await screen.findByTestId('input-request-card-req-42');
    fireEvent.click(within(card).getByRole('button', { name: 'Skip / Cancel' }));

    await waitFor(() => expect(mocks.cancelInputRequest).toHaveBeenCalledWith('req-42'));
    await waitFor(() => expect(screen.queryByTestId('input-request-card-req-42')).toBeNull());
  });
});

describe('AgentChatPanel stream abort & threadBusy guards (HIGH-1 & MEDIUM-4)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ agentOpen: true, settings: null });
    localStorage.setItem('cios-install-token', 'test-install-token');
    mocks.getBrowser.mockResolvedValue({ session: null });
    mocks.listInputRequests.mockResolvedValue([]);
    mocks.listAgentThreads.mockResolvedValue({ threads: [], activeThreadId: null });
    mocks.agentChat.mockResolvedValue({
      runId: 'run-1',
      traceId: 'trace-1',
      reply: 'should not fall back',
      cards: [],
      actionsTaken: [],
      browserRunId: null,
    });
  });

  afterEach(() => {
    useAppStore.setState({ agentOpen: false });
    localStorage.removeItem('cios-install-token');
  });

  it('passes AbortSignal without workspace/thread and Stop before first SSE frame does NOT trigger fallback agentChat POST', async () => {
    let capturedSignal: AbortSignal | undefined;
    mocks.streamAgentChat.mockImplementation(
      async (
        _msg: string,
        _runId?: string,
        _traceId?: string,
        _threadId?: string,
        signal?: AbortSignal,
      ) => {
        capturedSignal = signal;
        const body = new ReadableStream({
          pull() {
            return new Promise((_resolve, reject) => {
              signal?.addEventListener('abort', () => {
                reject(new DOMException('Aborted', 'AbortError'));
              });
            });
          },
        });
        return {
          ok: true,
          status: 200,
          body,
          headers: new Headers({ 'content-type': 'text/event-stream' }),
        } as unknown as Response;
      },
    );

    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Find jobs' }));

    const stopBtn = await screen.findByRole('button', { name: 'Stop assistant run' });
    expect(capturedSignal).toBeInstanceOf(AbortSignal);
    expect(capturedSignal?.aborted).toBe(false);

    fireEvent.click(stopBtn);
    expect(capturedSignal?.aborted).toBe(true);

    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy());
    expect(mocks.agentChat).not.toHaveBeenCalled();
  });

  it('disables ActionChips and #agent-input while threadBusy is true', async () => {
    const thread = {
      id: 'th-1',
      title: 'Primary thread',
      messageCount: 1,
      updatedAt: '2026-12-10T00:00:00Z',
    };
    const detail = {
      thread,
      messages: [{ role: 'user', text: 'Hello' }],
      context: { usedTokens: 100, budgetTokens: 8000, fillPct: 1, messageCount: 1, hasSummary: false },
    };
    mocks.listAgentThreads.mockResolvedValue({ threads: [thread], activeThreadId: 'th-1' });
    mocks.getAgentThread.mockResolvedValue(detail);

    let resolveNewChat!: (value: typeof detail) => void;
    mocks.createAgentThread.mockImplementation(
      () =>
        new Promise<typeof detail>((resolve) => {
          resolveNewChat = resolve;
        }),
    );

    renderPanel();
    const newChatBtn = await screen.findByRole('button', { name: 'Start a new conversation' });
    fireEvent.click(newChatBtn);

    const findJobsBtn = screen.getByRole('button', { name: 'Find jobs' });
    const input = document.getElementById('agent-input') as HTMLInputElement;
    expect(findJobsBtn).toBeDisabled();
    expect(input).toBeDisabled();

    resolveNewChat({
      thread: { ...thread, id: 'th-2', title: 'New chat', messageCount: 0 },
      messages: [],
      context: { usedTokens: 0, budgetTokens: 8000, fillPct: 0, messageCount: 0, hasSummary: false },
    });

    await waitFor(() => expect(findJobsBtn).not.toBeDisabled());
    expect(input).not.toBeDisabled();
  });
});
