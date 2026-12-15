import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AgentBrowserView, sanitiseStepDetail } from './agent-browser-view';
import type { BrowserSession } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  submit: vi.fn(),
  submitBrowserSession: vi.fn(),
  takeOver: vi.fn(),
  handBack: vi.fn(),
  pause: vi.fn(),
  close: vi.fn(),
  navigate: vi.fn(),
  back: vi.fn(),
  forward: vi.fn(),
  reload: vi.fn(),
  listTabs: vi.fn(),
  activateTab: vi.fn(),
  closeTab: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    submitApplication: (...args: unknown[]) => mocks.submit(...args),
    submitBrowserSession: (...args: unknown[]) => mocks.submitBrowserSession(...args),
    pauseBrowser: (...args: unknown[]) => mocks.pause(...args),
    resumeBrowser: vi.fn(),
    takeOverBrowser: (...args: unknown[]) => mocks.takeOver(...args),
    handBackBrowser: (...args: unknown[]) => mocks.handBack(...args),
    closeBrowser: (...args: unknown[]) => mocks.close(...args),
    navigateBrowser: (...args: unknown[]) => mocks.navigate(...args),
    backBrowser: (...args: unknown[]) => mocks.back(...args),
    forwardBrowser: (...args: unknown[]) => mocks.forward(...args),
    reloadBrowser: (...args: unknown[]) => mocks.reload(...args),
    listBrowserTabs: (...args: unknown[]) => mocks.listTabs(...args),
    activateBrowserTab: (...args: unknown[]) => mocks.activateTab(...args),
    closeBrowserTab: (...args: unknown[]) => mocks.closeTab(...args),
    getBrowserWsUrl: (runId: string) => `ws://localhost/api/v1/agent/browser/${runId}/stream`,
  },
}));

const BASE: BrowserSession = {
  runId: 'run-1', userId: 'u1', jobId: 'job-1', jobTitle: 'Python Developer',
  applicationId: 'app-1', status: 'ready-to-submit', control: 'agent', paused: false,
  currentUrl: 'https://jobs.lever.co/acme/123', live: true, liveError: null,
  dryRun: true,
  steps: [
    { seq: 1, at: '2026-11-30T00:00:00Z', action: 'navigate', url: 'https://jobs.lever.co/acme/123', detail: '', screenshotId: null },
    { seq: 2, at: '2026-11-30T00:00:01Z', action: 'fill', url: 'https://jobs.lever.co/acme/123', detail: 'selector=input[name="fullName"] value=[REDACTED]', screenshotId: null },
    { seq: 3, at: '2026-11-30T00:00:02Z', action: 'ready-to-submit', url: 'https://jobs.lever.co/acme/123', detail: 'Form filled — stopped before Submit.', screenshotId: 's1' },
  ],
  latestScreenshotId: 's1', latestScreenshot: 'data:image/png;base64,iVBOR', screenshotCount: 2,
};

function renderView(session: BrowserSession, opts: { onClose?: () => void; onSessionEnded?: () => void } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><AgentBrowserView session={session}
    onClose={opts.onClose ?? (() => undefined)} onSessionEnded={opts.onSessionEnded} /></QueryClientProvider>);
}

describe('AgentBrowserView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.submit.mockResolvedValue({ id: 'app-1', status: 'applied' });
    mocks.submitBrowserSession.mockResolvedValue({ ok: true, status: 'applied', applicationId: 'app-1' });
    mocks.close.mockResolvedValue({ closed: true, runId: 'run-1' });
    mocks.takeOver.mockResolvedValue({ ...BASE, status: 'user-control', control: 'user' });
    mocks.listTabs.mockResolvedValue({ runId: 'run-1', tabs: [] });
  });

  it('ready-to-submit shows the user Submit button (agent never submits) and the step log', async () => {
    renderView(BASE);
    expect(screen.getByRole('dialog', { name: 'Browser Automation' })).toBeTruthy();
    expect(screen.getByText(/Ready to submit — the form is filled/)).toBeTruthy();
    const viewport = screen.getByRole('application', { name: 'Interactive Browser Viewport' });
    expect(viewport).toBeTruthy();
    expect(viewport.querySelector('img')).toBeNull();
    // ReviewSubmitBar renders a click-to-zoom verification screenshot thumbnail.
    const shotBtn = screen.getByTestId('review-submit-screenshot');
    expect(shotBtn).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(shotBtn);
    expect(shotBtn).toHaveAttribute('aria-pressed', 'true');
    // Single primary Confirm & Submit control in ReviewSubmitBar (no duplicate top banner button).
    expect(screen.queryByRole('button', { name: 'Submit application' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm & Submit' }));
    await waitFor(() => expect(mocks.submitBrowserSession).toHaveBeenCalledWith('run-1'));
    expect(mocks.submit).not.toHaveBeenCalled();
  });

  it('a session that exists but never started shows the failed-launch message, never "No browser session is running"', () => {
    // Regression (MEDIUM, re-QA): this view only renders when a session
    // exists, so a waiting-for-user session with no screenshot is a
    // browser that couldn't start — "No browser session is running."
    // contradicted the header badge and the step log on this screen.
    renderView({ ...BASE, status: 'waiting-for-user', live: false,
                 liveError: 'Chromium could not be launched', latestScreenshot: null });
    expect(screen.getByRole('button', { name: 'Pause' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Take over' })).toBeTruthy();
    expect(screen.getByText(/The browser couldn't start — take over to continue/)).toBeTruthy();
    expect(screen.queryByText(/No browser session is running/)).toBeNull();
    expect(screen.queryByText(/live session/i)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Submit application' })).toBeNull();
  });

  it('a live session with no screenshot yet waits for the next screenshot', () => {
    renderView({ ...BASE, status: 'ready-to-submit', applicationId: null, live: true,
                 latestScreenshot: null, latestScreenshotId: null, screenshotCount: 0 });
    expect(screen.getByText(/Waiting for the next screenshot from the browser/)).toBeTruthy();
    expect(screen.queryByText(/No browser session is running/)).toBeNull();
    expect(screen.queryByText(/The browser couldn't start/)).toBeNull();
  });

  it('a completed session is labelled as recorded, never as a browser in progress', () => {
    renderView({ ...BASE, status: 'completed', live: false, latestScreenshot: null,
                 steps: [{ seq: 1, at: '2026-11-30T00:00:00Z', action: 'ready-to-submit', url: 'https://jobs.lever.co/acme/123', detail: 'Form filled — stopped before Submit.', screenshotId: 's1' }] });
    expect(screen.getByText('Recorded session — completed (recording only)')).toBeTruthy();
    expect(screen.getByText('Recorded page text')).toBeTruthy();
    // The recorded detail appears in the recorded excerpt and in the step log.
    expect(screen.getAllByText('Form filled — stopped before Submit.')).toHaveLength(2);
    expect(screen.queryByText(/No browser session is running/)).toBeNull();
  });

  it('step actions render as plain words, never raw slugs', () => {
    renderView(BASE);
    // 'Ready to submit' appears as the status pill and as the step label.
    expect(screen.getAllByText('Ready to submit').length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText('ready-to-submit')).toBeNull();
  });

  it('paused session offers Resume, user-control offers Hand back', () => {
    renderView({ ...BASE, status: 'paused', paused: true });
    expect(screen.getByRole('button', { name: 'Resume' })).toBeTruthy();
    const { unmount } = renderView({ ...BASE, status: 'user-control', control: 'user' });
    expect(screen.getByRole('button', { name: 'Hand back to assistant' })).toBeTruthy();
    unmount();
  });

  it('user-control enables BrowserViewport navigation and Back/Forward/Reload without legacy selector inputs', async () => {
    mocks.navigate.mockResolvedValue({ ...BASE, control: 'user', status: 'user-control' });
    mocks.back.mockResolvedValue({ ...BASE, control: 'user', status: 'user-control' });
    mocks.forward.mockResolvedValue({ ...BASE, control: 'user', status: 'user-control' });
    mocks.reload.mockResolvedValue({ ...BASE, control: 'user', status: 'user-control' });
    const { container } = renderView({ ...BASE, status: 'user-control', control: 'user', canGoBack: true, canGoForward: true });

    expect(container.querySelector('#drive-selector')).toBeNull();
    expect(container.querySelector('#drive-value')).toBeNull();
    expect(container.textContent).not.toContain('LiveCanvas');
    expect(container.textContent).not.toContain('Console');

    const urlInput = screen.getByLabelText('Page address') as HTMLInputElement;
    fireEvent.focus(urlInput);
    fireEvent.change(urlInput, { target: { value: 'https://example.com/verify' } });
    fireEvent.click(screen.getByRole('button', { name: 'Go' }));
    await waitFor(() => expect(mocks.navigate).toHaveBeenCalledWith('run-1', 'https://example.com/verify'));

    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    await waitFor(() => expect(mocks.back).toHaveBeenCalledWith('run-1'));
    fireEvent.click(screen.getByRole('button', { name: 'Forward' }));
    await waitFor(() => expect(mocks.forward).toHaveBeenCalledWith('run-1'));
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    await waitFor(() => expect(mocks.reload).toHaveBeenCalledWith('run-1'));
  });

  it('agent-control sessions keep BrowserViewport toolbar disabled', () => {
    renderView(BASE);
    expect(screen.getByRole('button', { name: 'Back' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Forward' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Reload' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Go' })).toBeNull();
    expect((screen.getByLabelText('Page address') as HTMLInputElement).readOnly).toBe(true);
  });

  it('End session calls the close endpoint and reports the session ended; Close only leaves the view', async () => {
    const onClose = vi.fn();
    const onSessionEnded = vi.fn();
    const first = renderView(BASE, { onClose, onSessionEnded });
    fireEvent.click(screen.getByRole('button', { name: 'End session' }));
    await waitFor(() => expect(mocks.close).toHaveBeenCalledWith('run-1'));
    await waitFor(() => expect(onSessionEnded).toHaveBeenCalled());
    expect(onClose).toHaveBeenCalled();
    first.unmount();

    vi.clearAllMocks();
    const onClose2 = vi.fn();
    const onSessionEnded2 = vi.fn();
    const { unmount } = renderView(BASE, { onClose: onClose2, onSessionEnded: onSessionEnded2 });
    fireEvent.click(screen.getByRole('button', { name: 'Close browser view' }));
    expect(onClose2).toHaveBeenCalled();
    expect(mocks.close).not.toHaveBeenCalled();
    expect(onSessionEnded2).not.toHaveBeenCalled();
    unmount();
  });

  it('submitting from the view reports the session ended (the server closes it on submit)', async () => {
    const onSessionEnded = vi.fn();
    renderView(BASE, { onSessionEnded });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm & Submit' }));
    await waitFor(() => expect(mocks.submitBrowserSession).toHaveBeenCalledWith('run-1'));
    await waitFor(() => expect(onSessionEnded).toHaveBeenCalled());
  });
});

// -- milestone-QA fix: step log must not leak raw errors or ids --------
// Exact raw Playwright launch error QA quoted from the live panel.
const RAW_LAUNCH_ERROR =
  'Waiting for you — Chromium could not be launched: Error: BrowserType.launch: Executable doesn\'t exist at '
  + '/home/hatch/.cache/ms-playwright/chromium_headless_shell-1148/chrome-linux/headless_shell '
  + '╔═══… ║ Looks like Playwright was just installed or updated. ║ Please run the following command to download new browsers: '
  + '║ playwright install ║ <3 Playwright Team ╚═══…';

const BANNED = ['.cache/ms-playwright', 'playwright install', "Executable doesn't exist",
  'chromium_headless_shell', '╔', '║', '╚', '═', '/home/hatch',
  'a7063965-9530-4fdc-9954-272f183036b8', '05452742-1111-2222-3333-444455556666',
  'run_id=', 'screenshot_id=', 'trace_id='];

describe('sanitiseStepDetail (step-log redaction)', () => {
  it('collapses the raw Playwright launch error to plain words', () => {
    expect(sanitiseStepDetail(RAW_LAUNCH_ERROR)).toBe("Browser couldn't start — take over to continue.");
  });

  it('removes run_id / screenshot_id / trace_id pairs and bare UUIDs', () => {
    expect(sanitiseStepDetail('Session started — run_id=a7063965-9530-4fdc-9954-272f183036b8')).toBe('Session started');
    expect(sanitiseStepDetail('Screenshot — screenshot_id=05452742-1111-2222-3333-444455556666')).toBe('Screenshot');
    expect(sanitiseStepDetail('run_id=a7063965-9530-4fdc-9954-272f183036b8')).toBe('');
    expect(sanitiseStepDetail('failed a7063965-9530-4fdc-9954-272f183036b8')).toBe('failed [redacted]');
  });

  it('passes plain detail through unchanged', () => {
    expect(sanitiseStepDetail('Form filled — stopped before Submit.')).toBe('Form filled — stopped before Submit.');
    expect(sanitiseStepDetail('')).toBe('');
    expect(sanitiseStepDetail(null)).toBe('');
  });

  it('strips a leading exception class name from a step detail', () => {
    expect(sanitiseStepDetail('HTTPException: Application already exists for this job'))
      .toBe('Application already exists for this job');
    expect(sanitiseStepDetail('RuntimeError: boom')).toBe('boom');
    // FastAPI renders an HTTPException as "409: <detail>" — the status
    // code is jargon too, so it is stripped as well.
    expect(sanitiseStepDetail('409: Application already exists for this job'))
      .toBe('Application already exists for this job');
    // Ordinary "Note: ..." prefixes are not exception classes.
    expect(sanitiseStepDetail('Note: check the form')).toBe('Note: check the form');
  });
});

describe('AgentBrowserView step-log redaction', () => {
  it('a failed-launch step renders as plain words in the step log, never the raw error or ids', () => {
    const { container } = renderView({
      ...BASE, status: 'waiting-for-user', live: false, liveError: null, latestScreenshot: null,
      steps: [
        { seq: 1, at: '2026-11-30T00:00:00Z', action: 'session-started', url: '', detail: 'run_id=a7063965-9530-4fdc-9954-272f183036b8', screenshotId: null },
        { seq: 2, at: '2026-11-30T00:00:01Z', action: 'screenshot', url: '', detail: 'screenshot_id=05452742-1111-2222-3333-444455556666', screenshotId: '05452742-1111-2222-3333-444455556666' },
        { seq: 3, at: '2026-11-30T00:00:02Z', action: 'waiting-for-user', url: '', detail: RAW_LAUNCH_ERROR, screenshotId: null },
      ],
    });
    expect(screen.getByText("Browser couldn't start — take over to continue.")).toBeTruthy();
    expect(screen.getByText('Session started')).toBeTruthy();
    expect(screen.getByText('Screenshot')).toBeTruthy();
    const text = container.textContent ?? '';
    for (const banned of BANNED) expect(text).not.toContain(banned);
  });

  it('a completed session shows the same plain words in its recorded page text', () => {
    const { container } = renderView({
      ...BASE, status: 'completed', live: false, latestScreenshot: null,
      steps: [
        { seq: 1, at: '2026-11-30T00:00:00Z', action: 'waiting-for-user', url: '', detail: RAW_LAUNCH_ERROR, screenshotId: null },
      ],
    });
    // The plain message appears in both the recorded excerpt and the step log.
    expect(screen.getAllByText("Browser couldn't start — take over to continue.")).toHaveLength(2);
    const text = container.textContent ?? '';
    for (const banned of BANNED) expect(text).not.toContain(banned);
  });
});

// -- milestone-QA fix: "Ready to submit" must be earned ----------------
// HIGH: the view used to show "Ready to submit — the form is filled"
// with a green Submit button whenever the session status said so —
// even when the step log showed a navigation-error and fill-skipped
// steps above a blank viewport. Now the banner/button are gated on
// the real outcome (page loaded + >= 1 field filled); otherwise the
// view says Waiting for you with honest copy. MEDIUM: the raw
// Page.goto navigation error collapses to plain words and step-log
// text wraps inside the panel instead of running off the edge.

// Exact navigation error QA quoted from the full-screen step log.
const RAW_NAVIGATION_ERROR =
  'Error: Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED at https://www.linkedin.com/jobs/view/4242424244 '
  + 'Call log: - navigating to "https://www.linkedin.com/jobs/view/4242424244", waiting until "domcontentloaded"';
const NAV_BANNED = ['Page.goto', 'ERR_TUNNEL_CONNECTION_FAILED',
  'linkedin.com/jobs/view/4242424244', 'Call log', 'domcontentloaded',
  'https://www.linkedin.com'];

describe('sanitiseStepDetail (navigation errors)', () => {
  it('collapses the exact QA-quoted Page.goto error to plain words', () => {
    expect(sanitiseStepDetail(RAW_NAVIGATION_ERROR)).toBe("Couldn't open the page — connection failed.");
    expect(sanitiseStepDetail(`TimeoutError: ${RAW_NAVIGATION_ERROR}`)).toBe("Couldn't open the page — connection failed.");
    const text = sanitiseStepDetail(RAW_NAVIGATION_ERROR);
    for (const banned of NAV_BANNED) expect(text).not.toContain(banned);
  });

  it('collapses other Page.goto / net::ERR failures and strips stray URLs', () => {
    expect(sanitiseStepDetail(
      'Error: Page.goto: net::ERR_NAME_NOT_RESOLVED at https://example.com/job/1 '
      + 'Call log: - navigating to "https://example.com/job/1"',
    )).toBe("Couldn't open the page — connection failed.");
    expect(sanitiseStepDetail('Opened https://example.com/job/1')).toBe('Opened');
  });
});

describe('AgentBrowserView ready-to-submit gating', () => {
  it('a "ready-to-submit" session with a navigation error and no fills shows Waiting for you, never the Submit button', () => {
    const { container } = renderView({
      ...BASE, status: 'ready-to-submit', live: true, latestScreenshot: null,
      steps: [
        { seq: 1, at: '2026-11-30T00:00:00Z', action: 'navigate', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: '', screenshotId: null },
        { seq: 2, at: '2026-11-30T00:00:01Z', action: 'navigation-error', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: RAW_NAVIGATION_ERROR, screenshotId: null },
        { seq: 3, at: '2026-11-30T00:00:02Z', action: 'fill-skipped', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: 'field=fullName no matching input on page', screenshotId: null },
        { seq: 4, at: '2026-11-30T00:00:03Z', action: 'fill-skipped', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: 'field=email no matching input on page', screenshotId: null },
        { seq: 5, at: '2026-11-30T00:00:04Z', action: 'fill-skipped', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: 'field=phone no matching input on page', screenshotId: null },
        { seq: 6, at: '2026-11-30T00:00:05Z', action: 'ready-to-submit', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: 'Form filled — stopped before Submit.', screenshotId: null },
      ],
    });
    // The stale false status is demoted: pill + banner say Waiting for you.
    expect(screen.getByText('Waiting for you')).toBeTruthy();
    expect(screen.queryByText(/Ready to submit — the form is filled/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Submit application' })).toBeNull();
    expect(screen.getByText(/Couldn't open the job page, so the form wasn't filled/)).toBeTruthy();
    expect(screen.getByText(/Your application is prepared — open the page yourself/)).toBeTruthy();
    // The navigation error itself renders as plain words in the step log.
    expect(screen.getByText("Couldn't open the page — connection failed.")).toBeTruthy();
    // No step *detail* carries the raw error: no "Page.goto", no error
    // code, no URL, no "Call log". (The step's own url field still
    // shows the page URL on its own line — that is the URL column,
    // not the detail text — so the URL is checked per-detail, below.)
    const aside = container.querySelector('aside[aria-label="Browser step log"]');
    const details = aside!.querySelectorAll('li span.block.break-words');
    expect(details.length).toBeGreaterThan(0);
    details.forEach((d) => {
      for (const banned of NAV_BANNED) expect(d.textContent ?? '').not.toContain(banned);
    });
    const text = container.textContent ?? '';
    for (const banned of ['Page.goto', 'ERR_TUNNEL_CONNECTION_FAILED', 'Call log', 'domcontentloaded']) {
      expect(text).not.toContain(banned);
    }
  });

  it('a "ready-to-submit" session whose page loaded but filled nothing shows Waiting for you, never the Submit button', () => {
    renderView({
      ...BASE, status: 'ready-to-submit', live: true, latestScreenshot: null,
      steps: [
        { seq: 1, at: '2026-11-30T00:00:00Z', action: 'navigate', url: 'https://jobs.lever.co/acme/123', detail: '', screenshotId: null },
        { seq: 2, at: '2026-11-30T00:00:01Z', action: 'fill-skipped', url: 'https://jobs.lever.co/acme/123', detail: 'field=fullName no matching input on page', screenshotId: null },
      ],
    });
    expect(screen.getByText('Waiting for you')).toBeTruthy();
    expect(screen.queryByText(/Ready to submit — the form is filled/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Submit application' })).toBeNull();
    expect(screen.getByText(/no application form fields could be filled in/)).toBeTruthy();
  });

  it('step-log text wraps inside the panel instead of running off the edge', () => {
    const { container } = renderView({
      ...BASE, status: 'waiting-for-user', live: true, latestScreenshot: null,
      steps: [
        { seq: 1, at: '2026-11-30T00:00:00Z', action: 'navigation-error', url: 'https://www.linkedin.com/jobs/view/4242424244', detail: RAW_NAVIGATION_ERROR, screenshotId: null },
      ],
    });
    const aside = container.querySelector('aside[aria-label="Browser step log"]');
    expect(aside).toBeTruthy();
    // Every step row and its detail wrap long unbroken text.
    const rows = aside!.querySelectorAll('li');
    expect(rows.length).toBeGreaterThan(0);
    rows.forEach((row) => expect(row.className).toContain('break-words'));
    const detail = aside!.querySelector('li span.block.break-words');
    expect(detail?.className).toContain('break-words');
  });
});

describe('Section 3.2 Take Over, Waiting notice, WS Session sync & Hand Back', () => {
  const originalWebSocket = globalThis.WebSocket;

  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
  });

  it('shows "Needs you — take over the browser to continue." on waiting-for-user and avoids duplicate header control badge when user takes over', async () => {
    mocks.handBack.mockResolvedValue({ ...BASE, status: 'filling-form', control: 'agent' });
    const { rerender } = renderView({ ...BASE, status: 'waiting-for-user', control: 'agent' });

    expect(screen.getByText('Needs you — take over the browser to continue.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Take over' })).toBeTruthy();

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    rerender(
      <QueryClientProvider client={qc}>
        <AgentBrowserView
          session={{ ...BASE, status: 'user-control', control: 'user' }}
          onClose={vi.fn()}
        />
      </QueryClientProvider>,
    );

    expect(screen.queryByText('Needs you — take over the browser to continue.')).toBeNull();
    expect(screen.getByText('You have control — solve CAPTCHA / MFA or edit fields, then hand back to assistant to resume.')).toBeTruthy();
    expect(screen.getAllByText('You have control')).toHaveLength(1);
    const canvas = screen.getByRole('application', { name: 'Interactive Browser Viewport' });
    expect(document.activeElement).toBe(canvas);

    fireEvent.click(screen.getByRole('button', { name: 'Hand back to assistant' }));
    await waitFor(() => expect(mocks.handBack).toHaveBeenCalledWith('run-1'));
  });

  it('syncs WS { type: "session" } updates into the React Query cache cleanly', async () => {
    class MockWs {
      static OPEN = 1;
      static latest: MockWs | null = null;
      readyState = 1;
      onopen: ((ev: Event) => void) | null = null;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onerror: ((ev: Event) => void) | null = null;
      onclose: ((ev: CloseEvent) => void) | null = null;
      send = vi.fn();
      close = vi.fn();
      constructor() {
        MockWs.latest = this;
      }
    }
    globalThis.WebSocket = MockWs as unknown as typeof WebSocket;

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <AgentBrowserView session={BASE} onClose={vi.fn()} />
      </QueryClientProvider>,
    );

    const updated: BrowserSession = {
      ...BASE,
      status: 'waiting-for-user',
      control: 'agent',
      currentUrl: 'https://jobs.lever.co/verify-mfa',
    };
    MockWs.latest?.onmessage?.(new MessageEvent('message', {
      data: JSON.stringify({ type: 'session', session: updated }),
    }));

    await waitFor(() =>
      expect(qc.getQueryData(['agent-browser', 'run-1'])).toEqual(updated),
    );
    expect(qc.getQueryData(['agent-browser', 'latest'])).toEqual(updated);
  });

  it('treats fill-preserved steps as filled so handed-back forms stay ready-to-submit', () => {
    renderView({
      ...BASE,
      status: 'ready-to-submit',
      control: 'agent',
      steps: [
        { seq: 1, at: '2026-11-30T00:00:00Z', action: 'navigate', url: BASE.currentUrl, detail: '', screenshotId: null },
        { seq: 2, at: '2026-11-30T00:00:01Z', action: 'fill-preserved', url: BASE.currentUrl, detail: 'Preserved existing entry for Full name', screenshotId: null },
      ],
    });
    expect(screen.getByText('Ready to submit')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Confirm & Submit' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Submit application' })).toBeNull();
  });
});

describe('Phase 9.2 ChromeTabBar & ReviewSubmitBar in AgentBrowserView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.submit.mockResolvedValue({ id: 'app-1', status: 'applied' });
    mocks.submitBrowserSession.mockResolvedValue({ ok: true, status: 'applied', applicationId: 'app-1' });
    mocks.close.mockResolvedValue({ closed: true, runId: 'run-1' });
    mocks.takeOver.mockResolvedValue({ ...BASE, status: 'user-control', control: 'user' });
    mocks.listTabs.mockResolvedValue({ runId: 'run-1', tabs: [] });
  });

  it('renders ChromeTabBar with hostname fallback, switches tabs, and closes extra tabs', async () => {
    mocks.listTabs.mockResolvedValue({
      runId: 'run-1',
      tabs: [
        { index: 0, title: 'Lever Application', url: 'https://jobs.lever.co/acme/123', active: true },
        { index: 1, title: '', url: 'https://www.greenhouse.io/apply/456', active: false },
      ],
    });
    mocks.activateTab.mockResolvedValue({
      runId: 'run-1',
      tabs: [
        { index: 0, title: 'Lever Application', url: 'https://jobs.lever.co/acme/123', active: false },
        { index: 1, title: '', url: 'https://www.greenhouse.io/apply/456', active: true },
      ],
    });
    mocks.closeTab.mockResolvedValue({
      runId: 'run-1',
      tabs: [
        { index: 0, title: 'Lever Application', url: 'https://jobs.lever.co/acme/123', active: true },
      ],
    });

    renderView(BASE);

    const tablist = await screen.findByRole('tablist', { name: 'Browser tabs' });
    const tabs = within(tablist).getAllByRole('tab');
    expect(tabs).toHaveLength(2);
    expect(tabs[0]).toHaveTextContent('Lever Application');
    expect(tabs[0]).toHaveAttribute('aria-selected', 'true');
    expect(tabs[1]).toHaveTextContent('greenhouse.io');
    expect(tabs[1]).toHaveAttribute('aria-selected', 'false');

    fireEvent.click(tabs[1]);
    await waitFor(() => expect(mocks.activateTab).toHaveBeenCalledWith('run-1', 1));

    const closeBtn = screen.getByRole('button', { name: 'Close tab greenhouse.io' });
    fireEvent.click(closeBtn);
    await waitFor(() => expect(mocks.closeTab).toHaveBeenCalledWith('run-1', 1));
  });

  it('hides the close button when only a single browser tab is open', async () => {
    mocks.listTabs.mockResolvedValue({
      runId: 'run-1',
      tabs: [
        { index: 0, title: 'Lever Application', url: 'https://jobs.lever.co/acme/123', active: true },
      ],
    });

    renderView(BASE);

    const tablist = await screen.findByRole('tablist', { name: 'Browser tabs' });
    expect(within(tablist).getAllByRole('tab')).toHaveLength(1);
    expect(screen.queryByRole('button', { name: /Close tab/ })).toBeNull();
  });

  it('renders sticky ReviewSubmitBar below viewport, submits application, invalidates caches, and shows submitted state', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    const onSessionEnded = vi.fn();

    render(
      <QueryClientProvider client={qc}>
        <AgentBrowserView session={BASE} onClose={vi.fn()} onSessionEnded={onSessionEnded} />
      </QueryClientProvider>,
    );

    const bar = screen.getByTestId('review-submit-bar');
    expect(within(bar).getByText('Form is filled and ready — review before submitting')).toBeTruthy();
    expect(within(bar).getByRole('button', { name: 'Take Over' })).toBeTruthy();
    expect(within(bar).getByRole('button', { name: 'End Session' })).toBeTruthy();

    fireEvent.click(within(bar).getByRole('button', { name: 'Confirm & Submit' }));

    await waitFor(() => expect(mocks.submitBrowserSession).toHaveBeenCalledWith('run-1'));
    expect(mocks.submit).not.toHaveBeenCalled();
    await waitFor(() => expect(within(bar).getByRole('status')).toHaveTextContent('Application submitted.'));
    expect(within(bar).queryByRole('button', { name: 'Confirm & Submit' })).toBeNull();
    expect(onSessionEnded).toHaveBeenCalled();
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['applications'] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['agent-browser'] });
  });

  it('surfaces submit errors in ReviewSubmitBar and supports Take Over and End Session actions', async () => {
    mocks.submitBrowserSession.mockRejectedValueOnce(new Error('Portal validation failed'));
    const onSessionEnded = vi.fn();
    const onClose = vi.fn();
    renderView(BASE, { onSessionEnded, onClose });

    const bar = screen.getByTestId('review-submit-bar');
    fireEvent.click(within(bar).getByRole('button', { name: 'Confirm & Submit' }));

    await waitFor(() => expect(within(bar).getByRole('alert')).toHaveTextContent('Portal validation failed'));
    expect(within(bar).getByRole('button', { name: 'Confirm & Submit' })).not.toBeDisabled();
    expect(within(bar).queryByRole('status')).toBeNull();
    expect(onSessionEnded).not.toHaveBeenCalled();

    fireEvent.click(within(bar).getByRole('button', { name: 'Take Over' }));
    await waitFor(() => expect(mocks.takeOver).toHaveBeenCalledWith('run-1'));

    fireEvent.click(within(bar).getByRole('button', { name: 'End Session' }));
    await waitFor(() => expect(mocks.close).toHaveBeenCalledWith('run-1'));
    await waitFor(() => expect(onSessionEnded).toHaveBeenCalled());
  });

  it('keeps Confirm & Submit visible and surfaces verification failure when submitBrowserSession returns ok: false', async () => {
    mocks.submitBrowserSession.mockResolvedValueOnce({
      ok: false,
      status: 'ready-to-submit',
      applicationId: 'app-1',
      verification: { reason: 'Confirmation text not detected after click.' },
    });
    const onSessionEnded = vi.fn();
    renderView(BASE, { onSessionEnded });

    const bar = screen.getByTestId('review-submit-bar');
    fireEvent.click(within(bar).getByRole('button', { name: 'Confirm & Submit' }));

    await waitFor(() =>
      expect(within(bar).getByRole('alert')).toHaveTextContent('Confirmation text not detected after click.'),
    );
    expect(within(bar).queryByText('Application submitted.')).toBeNull();
    expect(within(bar).getByRole('button', { name: 'Confirm & Submit' })).not.toBeDisabled();
    expect(onSessionEnded).not.toHaveBeenCalled();
  });

  it('hides Take Over in ReviewSubmitBar when user already has control and omits bar when not ready-to-submit', () => {
    const first = renderView({ ...BASE, control: 'user' });
    const bar = screen.getByTestId('review-submit-bar');
    expect(within(bar).queryByRole('button', { name: 'Take Over' })).toBeNull();
    expect(within(bar).getByRole('button', { name: 'Confirm & Submit' })).toBeTruthy();
    first.unmount();

    renderView({ ...BASE, status: 'filling-form' });
    expect(screen.queryByTestId('review-submit-bar')).toBeNull();
  });

  it('ReviewSubmitBar Confirm & Submit prevents double-submit and surfaces errors via role="alert"', async () => {
    let rejectSubmit!: (err: Error) => void;
    mocks.submitBrowserSession.mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectSubmit = reject;
        }),
    );
    const onClose = vi.fn();
    const onSessionEnded = vi.fn();
    renderView(BASE, { onClose, onSessionEnded });

    const bar = screen.getByTestId('review-submit-bar');
    const submitBtn = within(bar).getByRole('button', { name: 'Confirm & Submit' });
    fireEvent.click(submitBtn);
    await waitFor(() => expect(submitBtn).toBeDisabled());
    expect(submitBtn.textContent).toBe('Submitting…');

    fireEvent.click(submitBtn);
    expect(mocks.submitBrowserSession).toHaveBeenCalledTimes(1);

    rejectSubmit(new Error('Submission rejected by server'));

    const alert = await within(bar).findByRole('alert');
    expect(alert.textContent).toContain('Submission rejected by server');
    expect(submitBtn).not.toBeDisabled();
    expect(submitBtn.textContent).toBe('Confirm & Submit');
    expect(within(bar).queryByText('Application submitted.')).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
    expect(onSessionEnded).not.toHaveBeenCalled();
  });
});

