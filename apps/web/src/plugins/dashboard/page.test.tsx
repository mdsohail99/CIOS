// Dashboard honesty: pipeline collapses zero-count stages, next actions
// and cards deep-link to the record, the daily cap is only shown where
// it means something, and the digest shows match counts with a link
// that runs the search.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { DashboardPage } from './page';
import { useAppStore } from '../../store/app-store';
import type { Application, BrowserSession, Job, Settings } from '../../lib/types';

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

const TEN_DAYS_AGO = new Date(Date.now() - 10 * 24 * 60 * 60 * 1000).toISOString();
function makeApp(id: string, status: Application['status'], appliedAt: string | null = null): Application {
  return {
    id, userId: 'u1', jobId: 'job-1', job: JOB, status, mode: 'review',
    resumeId: null, coverLetterId: null, autoAppliedDate: null, appliedAt,
    createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
  };
}

const SETTINGS_BASE = {
  autoCapPerDay: 10, autoAppliedToday: 0, autoStopped: false, minMatch: null,
  salaryMin: null, salaryMustBeDisclosed: false, allowAutoApplyUndisclosedSalary: false,
  locations: [], jobTypes: ['full-time'], notificationPreferences: {},
} as unknown as Settings;

const mocks = vi.hoisted(() => ({
  getDashboardStats: vi.fn(), getApplications: vi.fn(), listSavedSearches: vi.fn(),
  searchJobs: vi.fn(), getDigest: vi.fn(), getBrowserSession: vi.fn(),
  // Section 4.2: the funnel card. Default: an empty funnel.
  getFunnel: vi.fn(),
}));

// Section 4.2: an empty funnel — no sent applications, no per-source rows,
// no running batch. The Funnel section still renders its truthful empty copy.
const EMPTY_FUNNEL = {
  funnel: [
    { stage: 'Applied', count: 0, rate: 0 },
    { stage: 'Shortlisted', count: 0, rate: 0 },
    { stage: 'Interview', count: 0, rate: 0 },
    { stage: 'Offer', count: 0, rate: 0 },
  ],
  sources: [],
  activeBatch: null,
};

// The API's email-delivery note, used verbatim — the test asserts the
// Dashboard renders exactly what GET /api/v1/digest returns, unedited.
const EMAIL_NOTE = 'Email delivery needs Gmail connected — connect Gmail in Settings. Digests are shown here in-app until then; no email has been sent.';

const pluginEnabledState = vi.hoisted(() => ({ value: null as Record<string, boolean> | null }));

// The Dashboard reads the plugin toggle state through usePluginEnabled
// (same hook the nav and PluginGate use). The mock lets tests pin the
// flags; `null` (default) means "not loaded yet" — all-enabled, exactly
// as the real hook behaves before the flags arrive.
vi.mock('../../plugins', () => ({
  usePluginEnabled: () => pluginEnabledState.value,
}));
vi.mock('../../../plugins', () => ({
  usePluginEnabled: () => pluginEnabledState.value,
}));

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: Object.fromEntries(Object.entries(mocks).map(([k, fn]) => [k, (...args: unknown[]) => (fn as (...a: unknown[]) => unknown)(...args)])),
}));

function renderDashboard() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter><DashboardPage /></MemoryRouter></QueryClientProvider>);
}

describe('Dashboard honesty', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ settings: { ...SETTINGS_BASE, mode: 'review' } });
    mocks.getDashboardStats.mockResolvedValue({ totalApplied: 2, totalPrepared: 1, interviews: 1, responseRate: 50, savedJobs: 0, savedSearches: 0, byWeek: [], byMonth: [] });
    mocks.listSavedSearches.mockResolvedValue([]);
    mocks.getBrowserSession.mockResolvedValue(null);
    mocks.getDigest.mockResolvedValue({ digests: [], emailConnected: false, emailNote: EMAIL_NOTE });
    mocks.searchJobs.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false }, total: 0 });
    mocks.getFunnel.mockResolvedValue(EMPTY_FUNNEL);
    mocks.getApplications.mockResolvedValue({
      items: [makeApp('app-old', 'applied', TEN_DAYS_AGO), makeApp('app-new', 'interview')],
      pagination: { nextCursor: null, hasMore: false },
    });
  });

  it('pipeline shows only stages with applications, each linking to the filtered list', async () => {
    renderDashboard();
    const applied = await screen.findByRole('link', { name: 'Applied (1)' });
    expect(applied.getAttribute('href')).toBe('/applications?status=applied');
    expect(screen.getByRole('link', { name: 'Interview (1)' }).getAttribute('href')).toBe('/applications?status=interview');
    expect(screen.queryByText(/Offer \(0\)/)).toBeNull();
    expect(screen.queryByText(/Rejected \(0\)/)).toBeNull();
  });

  it('pipeline cards stack full-width on mobile — single column, never a squeezed 2-up grid', async () => {
    // QA (mobile, 390px): the 2-column pipeline grid squeezed cards and
    // clipped the "Pending approval" badge at the card's right edge.
    mocks.getApplications.mockResolvedValue({
      items: [makeApp('app-pending', 'pending-approval'), makeApp('app-new', 'interview')],
      pagination: { nextCursor: null, hasMore: false },
    });
    const { container } = renderDashboard();
    expect(await screen.findByText('Pending approval')).toBeTruthy();
    const grid = container.querySelector('section[aria-labelledby="pipeline"] > div.mt-3');
    expect(grid).toBeTruthy();
    expect(grid!.className).toContain('grid-cols-1');
    expect(grid!.className).not.toContain('grid-cols-2');
  });

  it('"View application" on a pipeline card links to the detail record', async () => {
    renderDashboard();
    const links = await screen.findAllByRole('link', { name: 'View application' });
    expect(links[0].getAttribute('href')).toBe('/applications/app-old');
  });

  it('overdue follow-up deep-links to that application', async () => {
    renderDashboard();
    const link = await screen.findByRole('link', { name: /Follow up on Software Engineer — over 7 days old/ });
    expect(link.getAttribute('href')).toBe('/applications/app-old');
  });

  it('Review mode never shows a meaningless "Prepared today 0/10"', async () => {
    renderDashboard();
    await screen.findByRole('heading', { level: 1, name: 'Dashboard' });
    expect(document.body.textContent).not.toContain('Prepared today');
    expect(screen.getByText(/Review mode — nothing is prepared automatically/)).toBeTruthy();
    // Stats resolve asynchronously — wait for the prepared count to land.
    expect(await screen.findByText(/1 prepared — waiting for your review/)).toBeTruthy();
  });

  it('Auto mode shows the daily cap, where it means something', async () => {
    useAppStore.setState({ settings: { ...SETTINGS_BASE, mode: 'auto', autoAppliedToday: 3, autoCapPerDay: 10 } });
    renderDashboard();
    expect(await screen.findByText(/Prepared today: 3 \/ 10 \(auto mode/)).toBeTruthy();
  });

  it('cap-day label follows the user timezone, UTC when none is set', async () => {
    useAppStore.setState({ settings: { ...SETTINGS_BASE, mode: 'auto', autoAppliedToday: 3, autoCapPerDay: 10 } });
    renderDashboard();
    expect(await screen.findByText(/Prepared today: 3 \/ 10 \(auto mode, UTC day\)/)).toBeTruthy();
  });

  it('cap-day label shows the set timezone instead of UTC', async () => {
    useAppStore.setState({ settings: { ...SETTINGS_BASE, mode: 'auto', autoAppliedToday: 3, autoCapPerDay: 10, timezone: 'Australia/Sydney' } });
    renderDashboard();
    expect(await screen.findByText(/Prepared today: 3 \/ 10 \(auto mode, Australia\/Sydney day\)/)).toBeTruthy();
  });

  it('Interviews hint never claims "Scheduled" — there is no scheduled interview date on the record', async () => {
    // QA: the count was 1 with no interview date anywhere, yet the hint
    // said "Scheduled". The API returns only a count, so the hint is
    // neutral: at interview stage, with no date claimed.
    renderDashboard();
    await screen.findByRole('heading', { level: 1, name: 'Dashboard' });
    expect(await screen.findByText('At interview stage')).toBeTruthy();
    expect(document.body.textContent).not.toContain('Scheduled');
  });

  it('Interviews hint is "None scheduled" when the count is zero', async () => {
    mocks.getDashboardStats.mockResolvedValue({ totalApplied: 2, totalPrepared: 1, interviews: 0, responseRate: 50, savedJobs: 0, savedSearches: 0, byWeek: [], byMonth: [] });
    mocks.getApplications.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false } });
    renderDashboard();
    expect(await screen.findByText('None scheduled')).toBeTruthy();
    expect(document.body.textContent).not.toContain('Scheduled');
  });

  it('digest shows match counts and a link that runs the search', async () => {
    mocks.listSavedSearches.mockResolvedValue([
      { id: 's1', userId: 'u1', name: 'Engineer search', query: { query: 'engineer', location: 'Austin, TX, US' }, digestEnabled: true, createdAt: new Date().toISOString() },
    ]);
    mocks.searchJobs.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false }, total: 7 });
    renderDashboard();
    expect(await screen.findByText('7 jobs match your filters')).toBeTruthy();
    const link = screen.getByRole('link', { name: 'Run this search' });
    expect(link.getAttribute('href')).toBe('/jobs?kw=engineer&loc=Austin%2C+TX%2C+US');
  });

  it('digest renders the email-delivery note verbatim from the digest API', async () => {
    renderDashboard();
    expect(await screen.findByText(EMAIL_NOTE)).toBeTruthy();
    expect(mocks.getDigest).toHaveBeenCalled();
  });

  it('digest renders no note when emailNote is empty', async () => {
    mocks.getDigest.mockResolvedValue({ digests: [], emailConnected: false, emailNote: '' });
    renderDashboard();
    await screen.findByRole('heading', { level: 1, name: 'Dashboard' });
    expect(document.body.textContent).not.toContain('Email delivery needs Gmail connected');
  });

  it('dashboard still renders when the digest fetch fails — no note, no crash', async () => {
    mocks.getDigest.mockRejectedValue(new Error('digest unavailable'));
    renderDashboard();
    expect(await screen.findByRole('heading', { level: 1, name: 'Dashboard' })).toBeTruthy();
    expect(document.body.textContent).not.toContain('Email delivery needs Gmail connected');
    expect(await screen.findByText('No saved searches yet — save a search to get a daily digest.')).toBeTruthy();
  });
});

// -- Pipeline card "Ready to submit" must be earned (QA MEDIUM) ------
// Same gating as the detail page: a pending-approval card whose
// chat-prepare browser session failed to open the page (or filled
// nothing) must not claim "Ready to submit".
describe('Dashboard pipeline card "Ready to submit" gating', () => {
  const SESSION_BASE: BrowserSession = {
    runId: 'run-1', userId: 'u1', jobId: 'job-1', jobTitle: 'Software Engineer',
    applicationId: 'app-pending', status: 'waiting-for-user', control: 'agent', paused: false,
    currentUrl: 'https://example.com/job/1', live: true, liveError: null,
    dryRun: true, steps: [],
    latestScreenshotId: null, latestScreenshot: null, screenshotCount: 0,
  };
  const step = (seq: number, action: string) => ({
    seq, at: '2026-11-30T00:00:00Z', action, url: 'https://example.com/job/1', detail: '', screenshotId: null,
  });
  function renderPendingCard() {
    mocks.getApplications.mockResolvedValue({
      items: [makeApp('app-pending', 'pending-approval')],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderDashboard();
  }

  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ settings: { ...SETTINGS_BASE, mode: 'review' } });
    mocks.getDashboardStats.mockResolvedValue({ totalApplied: 2, totalPrepared: 1, interviews: 1, responseRate: 50, savedJobs: 0, savedSearches: 0, byWeek: [], byMonth: [] });
    mocks.listSavedSearches.mockResolvedValue([]);
    mocks.getBrowserSession.mockResolvedValue(null);
    mocks.getDigest.mockResolvedValue({ digests: [], emailConnected: false, emailNote: EMAIL_NOTE });
    mocks.searchJobs.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false }, total: 0 });
    mocks.getFunnel.mockResolvedValue(EMPTY_FUNNEL);
  });

  it('(a) no browser session: "Ready to submit" stays', async () => {
    renderPendingCard();
    expect(await screen.findByText('Ready to submit — press Submit to send')).toBeTruthy();
    expect(screen.queryByText(/form not filled/)).toBeNull();
  });

  it('(b) browser filled a field: "Ready to submit" stays', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE, status: 'ready-to-submit',
      steps: [step(1, 'navigate'), step(2, 'fill')],
    });
    renderPendingCard();
    expect(await screen.findByText('Ready to submit — press Submit to send')).toBeTruthy();
  });

  it('(c) browser failed to open the page: "Prepared — form not filled", never "Ready to submit"', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE,
      steps: [step(1, 'navigate'), step(2, 'navigation-error'), step(3, 'fill-skipped')],
    });
    renderPendingCard();
    expect(await screen.findByText('Prepared — form not filled. Open the employer page to fill it in.')).toBeTruthy();
    expect(screen.queryByText('Ready to submit — press Submit to send')).toBeNull();
  });

  it('(c) page opened but no field filled: "Prepared — form not filled"', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE,
      steps: [step(1, 'navigate'), step(2, 'fill-skipped')],
    });
    renderPendingCard();
    expect(await screen.findByText('Prepared — form not filled. Open the employer page to fill it in.')).toBeTruthy();
    expect(screen.queryByText('Ready to submit — press Submit to send')).toBeNull();
  });
});

// -- Dashboard links to a disabled section (N02) --------------------------
// A Dashboard link whose target plugin is turned off would land on that
// plugin's off state (PluginGate), so the link must not render at all.
// `null` flags (not loaded yet) mean all-enabled, as in the real hook.
describe('Dashboard links to disabled sections (N02)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    pluginEnabledState.value = null;
    useAppStore.setState({ settings: { ...SETTINGS_BASE, mode: 'review' } });
    mocks.getDashboardStats.mockResolvedValue({ totalApplied: 2, totalPrepared: 1, interviews: 1, responseRate: 50, savedJobs: 0, savedSearches: 0, byWeek: [], byMonth: [] });
    mocks.listSavedSearches.mockResolvedValue([]);
    mocks.getBrowserSession.mockResolvedValue(null);
    mocks.getDigest.mockResolvedValue({ digests: [], emailConnected: false, emailNote: EMAIL_NOTE });
    mocks.searchJobs.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false }, total: 0 });
    mocks.getFunnel.mockResolvedValue(EMPTY_FUNNEL);
    mocks.getApplications.mockResolvedValue({
      items: [makeApp('app-old', 'applied', TEN_DAYS_AGO), makeApp('app-new', 'interview')],
      pagination: { nextCursor: null, hasMore: false },
    });
  });

  function jobsLinks(): HTMLAnchorElement[] {
    return Array.from(document.querySelectorAll('a[href^="/jobs"]'));
  }

  it('jobs off hides every Jobs link, applications links stay', async () => {
    pluginEnabledState.value = { jobs: false };
    renderDashboard();
    await screen.findByRole('heading', { level: 1, name: 'Dashboard' });
    // Wait for the applications data to land before asserting absence —
    // the pipeline links only render once the queries resolve.
    await screen.findByRole('link', { name: 'Applied (1)' });
    expect(screen.queryByRole('link', { name: 'Review new matches in Jobs' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Save a search in Jobs' })).toBeNull();
    expect(jobsLinks()).toHaveLength(0);
    // The card still shows the job title as plain text, not a link.
    expect(await screen.findAllByText('Software Engineer')).not.toHaveLength(0);
    // Applications links are untouched.
    expect(screen.getByRole('link', { name: 'Applied (1)' }).getAttribute('href')).toBe('/applications?status=applied');
    expect(screen.getByRole('link', { name: 'View all applications' })).toBeTruthy();
  });

  it('applications off hides every Applications link, jobs links stay', async () => {
    pluginEnabledState.value = { applications: false };
    renderDashboard();
    await screen.findByRole('heading', { level: 1, name: 'Dashboard' });
    // Wait for the pipeline cards to land before asserting absence.
    await screen.findByRole('link', { name: 'Interview prep' });
    expect(screen.queryByRole('link', { name: /Follow up on Software Engineer/ })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Applied (1)' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Interview (1)' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'View application' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'View all applications' })).toBeNull();
    expect(document.querySelectorAll('a[href^="/applications"]')).toHaveLength(0);
    // Jobs links and the Interview prep link (interview is still on) stay.
    expect(screen.getByRole('link', { name: 'Review new matches in Jobs' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Interview prep' })).toBeTruthy();
  });

  it('skills off hides only the skills link', async () => {
    pluginEnabledState.value = { skills: false };
    renderDashboard();
    await screen.findByRole('heading', { level: 1, name: 'Dashboard' });
    expect((await screen.findAllByText('Software Engineer')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('link', { name: 'Check missing skills' })).toBeNull();
    expect(screen.getByRole('link', { name: 'Review new matches in Jobs' })).toBeTruthy();
  });

  it('jobs, skills, applications and interview off hide the Next actions card and every section link', async () => {
    pluginEnabledState.value = { jobs: false, skills: false, applications: false, interview: false };
    renderDashboard();
    await screen.findByRole('heading', { level: 1, name: 'Dashboard' });
    expect(screen.queryByRole('heading', { name: 'Next actions' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Save a search in Jobs' })).toBeNull();
    expect(await screen.findByText('No saved searches yet — save a search to get a daily digest.')).toBeTruthy();
    // Pipeline cards still render their data, with no links at all.
    expect(await screen.findAllByText('Software Engineer')).not.toHaveLength(0);
    expect(document.querySelectorAll('a[href^="/jobs"], a[href^="/applications"], a[href^="/skills"], a[href^="/interview"]')).toHaveLength(0);
  });

  it('interview off hides Interview prep on the card, View application stays', async () => {
    pluginEnabledState.value = { interview: false };
    renderDashboard();
    await screen.findByRole('heading', { level: 1, name: 'Dashboard' });
    expect((await screen.findAllByRole('link', { name: 'View application' })).length).toBe(2);
    expect(screen.queryByRole('link', { name: 'Interview prep' })).toBeNull();
  });

  it('jobs off hides "Run this search" but keeps the digest match count', async () => {
    pluginEnabledState.value = { jobs: false };
    mocks.listSavedSearches.mockResolvedValue([
      { id: 's1', userId: 'u1', name: 'Engineer search', query: { query: 'engineer', location: 'Austin, TX, US' }, digestEnabled: true, createdAt: new Date().toISOString() },
    ]);
    mocks.searchJobs.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false }, total: 7 });
    renderDashboard();
    expect(await screen.findByText('7 jobs match your filters')).toBeTruthy();
    expect(screen.queryByRole('link', { name: 'Run this search' })).toBeNull();
  });

  it('empty pipeline with jobs off shows no "Browse jobs" action', async () => {
    pluginEnabledState.value = { jobs: false };
    mocks.getApplications.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false } });
    renderDashboard();
    expect(await screen.findByText('No applications yet')).toBeTruthy();
    expect(screen.queryByRole('link', { name: 'Browse jobs' })).toBeNull();
  });
});
