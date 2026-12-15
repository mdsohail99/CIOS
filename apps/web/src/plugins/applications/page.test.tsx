// Applications list: real detail links, Load more past the old silent
// 20-cap, state-aware Gmail header, plain-words Gmail errors, and an
// empty state with a next action.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { ApplicationsPage } from './page';
import { useAppStore } from '../../store/app-store';
import type { Application, BrowserSession, Job } from '../../lib/types';

const JOB: Job = {
  id: 'job-1', source: 'greenhouse', externalId: 'ext-1', contentHash: 'h1',
  title: 'Software Engineer', company: 'Acme', location: 'Austin, TX, US', remote: false,
  jobType: 'full-time', salary: { currency: 'AUD', min: 120000, max: 140000, payPeriod: 'year', disclosed: true },
  description: 'Build things.', requiredSkills: ['TypeScript'], matchScore: 80,
  matchReasons: ['TypeScript'], scamSignals: [], scamScore: 5, scamOverride: false,
  duplicateOfJobId: null, postedAt: new Date().toISOString(),
  fetchedAt: new Date().toISOString(), createdAt: new Date().toISOString(),
  updatedAt: new Date().toISOString(),
};

function makeApp(i: number): Application {
  return {
    id: `app-${i}`, userId: 'u1', jobId: 'job-1', job: { ...JOB, title: `Software Engineer ${i}` },
    status: 'applied', mode: 'review', resumeId: null, coverLetterId: null,
    autoAppliedDate: null, appliedAt: new Date().toISOString(),
    createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
  };
}

const mocks = vi.hoisted(() => ({
  getApplications: vi.fn(), listEmailUpdates: vi.fn(), syncGmail: vi.fn(),
  getGmailStatus: vi.fn(), getOfferComparison: vi.fn(), confirmEmailUpdate: vi.fn(),
  getBrowserSession: vi.fn(),
  // BatchPanel asks for the latest batch; no batch here, so it renders nothing.
  listApplicationBatches: vi.fn(),
  // Section 4.2: the Contacts sub-tab and the Rejection Learning card.
  listContacts: vi.fn(), listRejectionLearning: vi.fn(), listOverdueFollowUps: vi.fn(),
}));

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: Object.fromEntries(Object.entries(mocks).map(([k, fn]) => [k, (...args: unknown[]) => (fn as (...a: unknown[]) => unknown)(...args)])),
}));

function renderPage(initialEntries: string[] = ['/applications']) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={initialEntries}><ApplicationsPage /></MemoryRouter></QueryClientProvider>);
}

describe('Applications list', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ settings: null });
    mocks.listEmailUpdates.mockResolvedValue([]);
    mocks.getBrowserSession.mockResolvedValue(null);
    mocks.listApplicationBatches.mockResolvedValue([]);
    mocks.getGmailStatus.mockResolvedValue({ connected: false, syncIntervalMinutes: 15 });
    mocks.listContacts.mockResolvedValue([]);
    mocks.listRejectionLearning.mockResolvedValue([]);
    mocks.listOverdueFollowUps.mockResolvedValue([]);
    mocks.getApplications.mockImplementation((_status: unknown, limit = 20) =>
      Promise.resolve({
        items: Array.from({ length: limit as number }, (_, i) => makeApp(i + 1)),
        pagination: { nextCursor: null, hasMore: false },
      }));
  });

  it('links each row to its detail record, not the unfiltered list', async () => {
    renderPage();
    const link = await screen.findByRole('link', { name: 'Application for Software Engineer 1 — Applied' });
    expect(link.getAttribute('href')).toBe('/applications/app-1');
  });

  it('Load more grows the list past the old silent 20-cap', async () => {
    renderPage();
    await screen.findByText('Showing 20 applications');
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    await screen.findByText('Showing 40 applications');
    expect(mocks.getApplications).toHaveBeenCalledWith(undefined, 40);
  });

  it('Gmail disconnected: header says so and offers Connect Gmail', async () => {
    renderPage();
    expect(await screen.findByText(/Gmail is not connected — emails are not being checked/)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Connect Gmail' }).getAttribute('href')).toBe('/settings/email');
  });

  it('Gmail connected: header claims regular checking', async () => {
    mocks.getGmailStatus.mockResolvedValue({ connected: true, syncIntervalMinutes: 15 });
    renderPage();
    expect(await screen.findByText(/Gmail is connected — emails are checked every 15 minutes/)).toBeTruthy();
  });

  it('shows the apply mode with a Change link to Settings → Automation', async () => {
    useAppStore.setState({ settings: { mode: 'hybrid', autoAppliedToday: 1, autoCapPerDay: 5, autoStopped: false } as never });
    renderPage();
    const group = await screen.findByRole('group', { name: 'Apply mode status' });
    expect(group.textContent).toContain('Hybrid · 1/5');
    expect(within(group).getByRole('link', { name: 'Change' }).getAttribute('href')).toBe('/settings/automation');
  });

  it('Sync while disconnected shows plain words and a button, never the raw API route', async () => {
    renderPage();
    await screen.findByText(/Gmail is not connected/);
    fireEvent.click(screen.getByRole('button', { name: 'Sync Gmail inbox' }));
    expect(await screen.findByText(/Gmail is not connected — no emails were checked/)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Connect Gmail in Settings' }).getAttribute('href')).toBe('/settings/email');
    expect(mocks.syncGmail).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toContain('/api/v1/email');
  });

  it('A 409 from sync is translated to plain words, never the raw route', async () => {
    mocks.getGmailStatus.mockRejectedValue(new Error('status unavailable'));
    const { ApiError } = await import('../../lib/api');
    mocks.syncGmail.mockRejectedValue(new ApiError('CONFLICT', 'Gmail is not connected — connect Gmail first (GET /api/v1/email/oauth/connect). No sync ran.', 409));
    renderPage();
    await screen.findByRole('button', { name: 'Sync Gmail inbox' });
    fireEvent.click(screen.getByRole('button', { name: 'Sync Gmail inbox' }));
    expect(await screen.findByText(/Gmail is not connected — no emails were checked/)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Connect Gmail in Settings' })).toBeTruthy();
    expect(document.body.textContent).not.toContain('/api/v1/email');
    expect(document.body.textContent).not.toContain('GET /api');
  });

  it('Empty state offers Browse jobs', async () => {
    mocks.getApplications.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false } });
    renderPage();
    expect(await screen.findByText('No applications yet')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Browse jobs' }).getAttribute('href')).toBe('/jobs');
  });

  it('?status= filter deep-links from the Dashboard pipeline', async () => {
    renderPage(['/applications?status=applied']);
    await screen.findByText('Showing 20 applications');
    expect(mocks.getApplications).toHaveBeenCalledWith('applied', 20);
  });
});

// -- "Ready to submit" must be earned (QA MEDIUM): same gating as the
// detail page — a draft / pending-approval row whose chat-prepare
// browser session failed to open the page (or filled nothing) must
// not claim "Ready to submit".
describe('Applications list "Ready to submit" gating', () => {
  const SESSION_BASE: BrowserSession = {
    runId: 'run-1', userId: 'u1', jobId: 'job-1', jobTitle: 'Software Engineer',
    applicationId: 'app-1', status: 'waiting-for-user', control: 'agent', paused: false,
    currentUrl: 'https://example.com/job/1', live: true, liveError: null,
    dryRun: true, steps: [],
    latestScreenshotId: null, latestScreenshot: null, screenshotCount: 0,
  };
  const step = (seq: number, action: string) => ({
    seq, at: '2026-11-30T00:00:00Z', action, url: 'https://example.com/job/1', detail: '', screenshotId: null,
  });
  function pendingApp(): Application {
    return { ...makeApp(1), id: 'app-1', status: 'pending-approval', appliedAt: null };
  }
  function renderPending() {
    mocks.getApplications.mockResolvedValue({
      items: [pendingApp()], pagination: { nextCursor: null, hasMore: false },
    });
    renderPage();
  }

  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ settings: null });
    mocks.listEmailUpdates.mockResolvedValue([]);
    mocks.getBrowserSession.mockResolvedValue(null);
    mocks.listApplicationBatches.mockResolvedValue([]);
    mocks.getGmailStatus.mockResolvedValue({ connected: false, syncIntervalMinutes: 15 });
    mocks.listContacts.mockResolvedValue([]);
    mocks.listRejectionLearning.mockResolvedValue([]);
    mocks.listOverdueFollowUps.mockResolvedValue([]);
  });

  it('(a) no browser session: "Ready to submit" stays', async () => {
    renderPending();
    expect(await screen.findByText('Ready to submit — press Submit to send')).toBeTruthy();
    expect(screen.queryByText(/form not filled/)).toBeNull();
  });

  it('(b) browser filled a field: "Ready to submit" stays', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE, status: 'ready-to-submit',
      steps: [step(1, 'navigate'), step(2, 'fill')],
    });
    renderPending();
    expect(await screen.findByText('Ready to submit — press Submit to send')).toBeTruthy();
  });

  it('(c) browser failed to open the page: "Prepared — form not filled", never "Ready to submit"', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE,
      steps: [step(1, 'navigate'), step(2, 'navigation-error'), step(3, 'fill-skipped')],
    });
    renderPending();
    expect(await screen.findByText('Prepared — form not filled. Open the employer page to fill it in.')).toBeTruthy();
    expect(screen.queryByText('Ready to submit — press Submit to send')).toBeNull();
  });

  it('(c) page opened but no field filled: "Prepared — form not filled"', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE,
      steps: [step(1, 'navigate'), step(2, 'fill-skipped')],
    });
    renderPending();
    expect(await screen.findByText('Prepared — form not filled. Open the employer page to fill it in.')).toBeTruthy();
    expect(screen.queryByText('Ready to submit — press Submit to send')).toBeNull();
  });

  it('treats fill-preserved steps as filled form evidence and renders expired / submission-unknown / waiting-for-user pills cleanly', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE,
      steps: [step(1, 'navigate'), step(2, 'fill-preserved')],
    });
    mocks.getApplications.mockResolvedValue({
      items: [
        { ...makeApp(1), status: 'pending-approval', appliedAt: null },
        { ...makeApp(2), status: 'submission-unknown', appliedAt: null },
        { ...makeApp(3), status: 'waiting-for-user', appliedAt: null },
        { ...makeApp(4), status: 'expired', appliedAt: null },
      ],
      pagination: { nextCursor: null, hasMore: false },
    });

    renderPage();

    const listRegion = screen.getByRole('region', { name: 'Application list' });
    expect(await within(listRegion).findByText('Ready to submit — press Submit to send')).toBeTruthy();
    expect(within(listRegion).getByText('Submission unconfirmed')).toBeTruthy();
    expect(within(listRegion).getByText('Submission unconfirmed — check employer portal before retrying')).toBeTruthy();
    expect(within(listRegion).getByText('Waiting for you')).toBeTruthy();
    expect(within(listRegion).getByText('Expired')).toBeTruthy();
    expect(within(listRegion).getByText('Expired — job posting closed before submission')).toBeTruthy();
  });

  it('shows the >7-day no-reply banner with a draft link', async () => {
    mocks.listOverdueFollowUps.mockResolvedValue([
      { ...makeApp(9), id: 'overdue-1', status: 'applied' },
    ]);
    renderPage();

    expect(await screen.findByRole('heading', { name: 'Waiting on a reply' })).toBeTruthy();
    expect(screen.getByRole('link', { name: /Draft a follow-up/ }).getAttribute('href'))
      .toBe('/applications/overdue-1');
  });

  it('hides the banner when nothing is overdue', async () => {
    renderPage();
    await screen.findByText('Showing 4 applications');
    expect(screen.queryByRole('heading', { name: 'Waiting on a reply' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Email updates awaiting your confirmation' })).toBeNull();
  });

  it('renders provider badges (Gmail default, Outlook, IMAP) on email updates awaiting confirmation', async () => {
    mocks.listEmailUpdates.mockResolvedValue([
      {
        id: 'u-gmail',
        subject: 'Gmail Interview Invite',
        sender: 'recruiter@acme.com',
        kind: 'interview',
        statusProposed: 'interview',
        applicationId: 'app-1',
        jobTitle: 'Software Engineer 1',
        jobCompany: 'Acme',
        receivedAt: new Date().toISOString(),
      },
      {
        id: 'u-outlook',
        subject: 'Outlook Offer Letter',
        sender: 'hr@beta.com',
        kind: 'offer',
        statusProposed: 'offer',
        applicationId: 'app-1',
        jobTitle: 'Software Engineer 1',
        jobCompany: 'Beta',
        receivedAt: new Date().toISOString(),
        provider: 'outlook',
      },
      {
        id: 'u-imap',
        subject: 'IMAP Screening Update',
        sender: 'talent@gamma.com',
        kind: 'acknowledged',
        statusProposed: 'acknowledged',
        applicationId: 'app-1',
        jobTitle: 'Software Engineer 1',
        jobCompany: 'Gamma',
        receivedAt: new Date().toISOString(),
        provider: 'imap',
      },
    ]);
    renderPage();
    const updatesRegion = await screen.findByRole('region', { name: 'Email updates awaiting your confirmation' });
    expect(await within(updatesRegion).findByText('Gmail Interview Invite')).toBeTruthy();
    const gmailItem = within(updatesRegion).getByText('Gmail Interview Invite').closest('li') as HTMLElement;
    const outlookItem = within(updatesRegion).getByText('Outlook Offer Letter').closest('li') as HTMLElement;
    const imapItem = within(updatesRegion).getByText('IMAP Screening Update').closest('li') as HTMLElement;
    expect(within(gmailItem).getByText('Gmail', { selector: 'span' })).toBeTruthy();
    expect(within(outlookItem).getByText('Outlook', { selector: 'span' })).toBeTruthy();
    expect(within(imapItem).getByText('IMAP', { selector: 'span' })).toBeTruthy();
  });
});
