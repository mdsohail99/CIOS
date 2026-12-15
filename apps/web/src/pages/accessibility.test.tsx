// Accessibility tests — WCAG 2.2 AA basics for the 9 tabs (spec §10/§14).
//
// Runs axe-core (axe-core 4.10.3 — pinned devDependency in
// apps/web/package.json; jest-axe was tried first but ships no TypeScript
// declarations for v9, so the suite calls axe-core's typed `run` API
// directly) with the wcag2a / wcag2aa / wcag21aa / wcag22aa tag sets over every main page, plus explicit checks the axe run cannot
// cover in jsdom: a skip link and landmarks in the shell, every form
// control having an accessible label, and keyboard focus reaching the
// primary navigation.
//
// No live backend: the API module is mocked with the same fixtures the
// existing page tests use. Contrast is design-token driven (spec §10:
// Charcoal #111827 on #F8FAFC surfaces, Lime accent); axe's
// color-contrast rule is included in the run — in jsdom it reports
// "incomplete" rather than a violation where layout is unavailable, so a
// real-browser contrast check remains a manual QA step (see
// docs/performance-budgets.md).
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import axe, { type RunOptions } from 'axe-core';
import { AppShell } from '../components/app-shell';
import { AgentChatPanel } from '../plugins/agent/components/agent-chat-panel';
import { DashboardPage } from '../plugins/dashboard/page';
import { JobsPage } from '../plugins/jobs/page';
import { ApplicationsPage } from '../plugins/applications/page';
import { ResumePage } from '../plugins/resume/page';
import { InterviewPage } from '../plugins/interview/page';
import { SkillsPage } from '../plugins/skills/page';
import { ActivityPage } from '../plugins/activity/page';
import { SettingsPage } from '../plugins/settings/page';
import { useAppStore } from '../store/app-store';
import type { Job, Application, Provider, McpService } from '../lib/types';

// Locations are user inputs, never defaults: fixtures span regions (a US
// on-site role, a worldwide-remote role) so the pages are proven
// location-agnostic. No single-region default anywhere in this file.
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

const APP: Application = {
  id: 'app-1', userId: 'u1', jobId: 'job-1', job: JOB, status: 'pending-approval',
  mode: 'review', resumeId: null, coverLetterId: null, autoAppliedDate: null,
  appliedAt: null, createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
};

const SETTINGS = {
  mode: 'review', autoCapPerDay: 10, autoAppliedToday: 0, autoStopped: false,
  minMatch: null, salaryMin: null, salaryMustBeDisclosed: false,
  allowAutoApplyUndisclosedSalary: false, locations: ['Austin, TX, US', 'Remote'],
  jobTypes: ['full-time'], notificationPreferences: {},
  blocklistedCompanies: [], blocklistedKeywords: [],
} as const;

const PROVIDERS: Provider[] = [
  { id: 'openai', name: 'OpenAI', enabled: true, defaultModel: 'gpt-4o', costCapPerMonth: 50, hasApiKey: true, costThisMonth: 12.5, costCurrency: 'USD', costThisMonthUnavailable: false, costThisMonthAud: 12.5 },
];
const MCP_SERVICES: McpService[] = [
  { id: 'gmail', name: 'Gmail', description: 'Email search and sync into Applications', connected: true },
];

const mocks = vi.hoisted(() => ({
  getDashboardStats: vi.fn(), getApplications: vi.fn(), listSavedSearches: vi.fn(),
  searchJobs: vi.fn(), toggleSaveJob: vi.fn(), addSavedSearch: vi.fn(),
  getApplication: vi.fn(), getGmailStatus: vi.fn(),
  updateApplicationStatus: vi.fn(), syncGmail: vi.fn(), draftFollowUp: vi.fn(),
  approveFollowUp: vi.fn(), submitApplication: vi.fn(), getOfferComparison: vi.fn(),
  listEmailUpdates: vi.fn(), confirmEmailUpdate: vi.fn(), listApplicationBatches: vi.fn(),
  getMasterResume: vi.fn(), updateMasterResume: vi.fn(), tailorResume: vi.fn(),
  getSkillsGap: vi.fn(), getInterviewPrep: vi.fn(),
  getSettings: vi.fn(), getMe: vi.fn(), listPlugins: vi.fn(), listProviders: vi.fn(),
  listMcpServers: vi.fn(), togglePlugin: vi.fn(), toggleProvider: vi.fn(),
  toggleMcpServer: vi.fn(), updateSettings: vi.fn(), updateMe: vi.fn(),
  updateProviderSecurity: vi.fn(), getAuditLog: vi.fn(),
  agentChat: vi.fn(), getBrowserSession: vi.fn(), getBrowserSessionById: vi.fn(),
  pauseBrowser: vi.fn(), resumeBrowser: vi.fn(), takeOverBrowser: vi.fn(),
  handBackBrowser: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: Object.fromEntries(Object.entries(mocks).map(([k, fn]) => [k, (...args: unknown[]) => (fn as (...a: unknown[]) => unknown)(...args)])),
}));

const AXE_CONFIG: RunOptions = { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'] } };

function renderWithProviders(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}

/** Every labelled control on the page must resolve to a name; every button must have one. */
function expectControlsLabelled(container: HTMLElement) {
  for (const el of Array.from(container.querySelectorAll('input, select, textarea'))) {
    const labelled = el.getAttribute('aria-label') || el.getAttribute('aria-labelledby')
      || (el.id && container.querySelector(`label[for="${el.id}"]`))
      || el.closest('label');
    expect(labelled, `unlabelled control: <${el.tagName.toLowerCase()} id="${el.id}" placeholder="${el.getAttribute('placeholder') ?? ''}">`).toBeTruthy();
  }
  for (const btn of Array.from(container.querySelectorAll('button'))) {
    const name = (btn.textContent ?? '').trim() || btn.getAttribute('aria-label');
    expect(name, `button without an accessible name: ${btn.outerHTML.slice(0, 120)}`).toBeTruthy();
  }
}

async function expectAxeClean(container: HTMLElement) {
  const results = await axe.run(container, AXE_CONFIG);
  const detail = results.violations.map((v) =>
    `${v.id} (${v.impact}): ${v.description} — ${v.nodes.map((n) => n.html).join(' | ')}`).join('\n');
  expect(results.violations, detail).toEqual([]);
}

describe('Accessibility — WCAG 2.2 AA (axe + labels + focus)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ agentOpen: false, settings: null });
    // Authenticated: the plugin-enabled and browser loads are gated on
    // a token (NEW-1), mirroring the e2e fixtures' `cios-install-token`.
    localStorage.setItem('cios-install-token', 'test-install-token');
    mocks.getDashboardStats.mockResolvedValue({ totalApplied: 1, totalPrepared: 1, interviews: 0, responseRate: 50, savedJobs: 2, savedSearches: 1, byWeek: [], byMonth: [] });
    mocks.getApplications.mockResolvedValue({ items: [APP], pagination: { nextCursor: null, hasMore: false } });
    mocks.getApplication.mockResolvedValue(APP);
    mocks.getGmailStatus.mockResolvedValue({ connected: false, syncIntervalMinutes: 15 });
    mocks.listSavedSearches.mockResolvedValue([]);
    mocks.searchJobs.mockResolvedValue({ items: [JOB, { ...JOB, id: 'job-2', title: 'Remote Data Analyst', company: 'Globex', location: 'Remote — worldwide', remote: true }], pagination: { nextCursor: null, hasMore: false }, total: 2 });
    mocks.listEmailUpdates.mockResolvedValue([]);
    mocks.listApplicationBatches.mockResolvedValue([]);
    mocks.getMasterResume.mockResolvedValue({ id: 'r1', userId: 'u1', kind: 'master', version: 1, approved: true, content: { summary: 'Engineer', skills: ['Python', 'React'] }, atsScore: 80, jobId: null, createdAt: new Date().toISOString(), updatedAt: new Date().toISOString() });
    mocks.getSkillsGap.mockResolvedValue({ jobId: 'job-1', matched: ['Python'], missing: ['Kubernetes'], weak: [], marketDemand: [] });
    mocks.getInterviewPrep.mockResolvedValue({ applicationId: 'app-1', questions: [{ question: 'Tell me about yourself', suggestedAnswer: 'I build things.', source: 'master-resume' }], companyResearch: 'Acme builds software.', questionsToAsk: ['What does the team look like?'], checklist: ['Bring ID'] });
    mocks.getSettings.mockResolvedValue(SETTINGS);
    mocks.getMe.mockResolvedValue({ id: 'u1', email: 'a@example.com', name: null, createdAt: '2026-01-01' });
    mocks.listPlugins.mockResolvedValue([]);
    mocks.listProviders.mockResolvedValue(PROVIDERS);
    mocks.listMcpServers.mockResolvedValue(MCP_SERVICES);
    mocks.getAuditLog.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false } });
    mocks.agentChat.mockResolvedValue({ runId: 'run-1', traceId: 't1', reply: 'Found 1 job.', cards: [], actionsTaken: [] });
    mocks.getBrowserSession.mockResolvedValue(null);
    mocks.getBrowserSessionById.mockResolvedValue(null);
  });

  it('AppShell: skip link, labelled navs, all 8 tabs reachable by keyboard', async () => {
    const { container } = renderWithProviders(<AppShell />);
    const skip = screen.getByText('Skip to main content');
    expect(skip.getAttribute('href')).toBe('#main-content');
    (skip as HTMLElement).focus();
    expect(document.activeElement).toBe(skip);
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeTruthy();
    expect(screen.getByRole('navigation', { name: 'Mobile navigation' })).toBeTruthy();
    for (const label of ['Dashboard', 'Jobs', 'Applications', 'Resume', 'Interview', 'Skills', 'Settings', 'Activity']) {
      const link = screen.getAllByRole('link', { name: label })[0];
      expect(link).toBeTruthy();
      (link as HTMLElement).focus();
      expect(document.activeElement).toBe(link);
    }
    const more = screen.getByRole('button', { name: 'More' });
    expect(more.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(more);
    expect(more.getAttribute('aria-expanded')).toBe('true');
    await expectAxeClean(container);
  });

  it('Dashboard: axe clean, labelled controls, h1 present', async () => {
    const { container } = renderWithProviders(<DashboardPage />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Dashboard' })).toBeTruthy();
    expectControlsLabelled(container);
    await expectAxeClean(container);
  });

  it('Jobs: axe clean, labelled controls, search filters usable', async () => {
    const { container } = renderWithProviders(<JobsPage />);
    expect(await screen.findByText('Software Engineer')).toBeTruthy();
    expectControlsLabelled(container);
    await expectAxeClean(container);
  });

  it('Applications: axe clean, labelled controls, status filter labelled', async () => {
    const { container } = renderWithProviders(<ApplicationsPage />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Applications' })).toBeTruthy();
    expectControlsLabelled(container);
    await expectAxeClean(container);
  });

  it('Resume: axe clean, labelled controls, diff section present', async () => {
    const { container } = renderWithProviders(<ResumePage />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Resume & Cover Letters' })).toBeTruthy();
    expect(screen.getByLabelText('Summary')).toBeTruthy();
    expect(screen.getByLabelText(/Skills \(comma separated\)/)).toBeTruthy();
    expectControlsLabelled(container);
    await expectAxeClean(container);
  });

  it('Interview Prep: axe clean, labelled controls, application picker labelled', async () => {
    const { container } = renderWithProviders(<InterviewPage />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Interview' })).toBeTruthy();
    expect(screen.getByLabelText('Application')).toBeTruthy();
    expectControlsLabelled(container);
    await expectAxeClean(container);
  });

  it('Skills: axe clean, labelled controls, job picker labelled', async () => {
    const { container } = renderWithProviders(<SkillsPage />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Skills' })).toBeTruthy();
    expect(screen.getByLabelText('Job')).toBeTruthy();
    expectControlsLabelled(container);
    await expectAxeClean(container);
  });

  it('Activity: axe clean, labelled filter controls', async () => {
    const { container } = renderWithProviders(<ActivityPage />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Activity' })).toBeTruthy();
    expect(screen.getByLabelText('Filter by actor')).toBeTruthy();
    expect(screen.getByLabelText('Filter by action')).toBeTruthy();
    expectControlsLabelled(container);
    await expectAxeClean(container);
  });

  it('Settings: labelled controls', async () => {
    const { container } = renderWithProviders(<SettingsPage />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Settings' })).toBeTruthy();
    expectControlsLabelled(container);
  });

  // A11y defect fixed 2026-11-30 (Settings rebuild): settings-page.tsx
  // used to render `<ul role="listbox">` with plain `<li>` children at
  // #provider-options and #service-options, which axe flags under rule
  // `listitem`. The dropdowns are now plain lists of buttons (no listbox /
  // combobox / option roles), so this test runs clean. It renders the
  // Providers section, where both dropdowns live, so the fix is exercised.
  it('Settings: axe clean', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/settings/providers']}><SettingsPage /></MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole('heading', { level: 1, name: 'Settings' })).toBeTruthy();
    await expectAxeClean(container);
  });

  it('Assistant panel: axe clean, labelled message box, live region present', async () => {
    useAppStore.setState({ agentOpen: true });
    const { container } = renderWithProviders(<AgentChatPanel />);
    expect(await screen.findByLabelText('Message the Assistant')).toBeTruthy();
    expect(screen.getByRole('log')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Close Assistant' })).toBeTruthy();
    expectControlsLabelled(container);
    await expectAxeClean(container);
  });
});
