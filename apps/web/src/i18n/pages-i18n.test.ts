import { createElement, type ComponentType } from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { changeAppLanguage, resources } from './index';
import { DashboardPage } from '../plugins/dashboard/page';
import { JobsPage } from '../plugins/jobs/page';
import { ApplicationsPage } from '../plugins/applications/page';
import { SkillsPage } from '../plugins/skills/page';
import { ActivityPage } from '../plugins/activity/page';
import { JobCard } from '../plugins/jobs/components/job-card';
import type { Job } from '../lib/types';

const mocks = vi.hoisted(() => ({
  getDashboardStats: vi.fn(),
  getApplications: vi.fn(),
  listSavedSearches: vi.fn(),
  getDigest: vi.fn(),
  getBrowserSession: vi.fn(),
  getFunnel: vi.fn(),
  searchJobs: vi.fn(),
  getPluginConfig: vi.fn(),
  getSettings: vi.fn(),
  getSearchStatus: vi.fn(),
  listEmailUpdates: vi.fn(),
  getGmailStatus: vi.fn(),
  listApplicationBatches: vi.fn(),
  listContacts: vi.fn(),
  listRejectionLearning: vi.fn(),
  listOverdueFollowUps: vi.fn(),
  getSkillsGap: vi.fn(),
  listLearningProviders: vi.fn(),
  getLearningPaths: vi.fn(),
  getCareerAdvisor: vi.fn(),
  getAuditLog: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: Object.fromEntries(
    Object.entries(mocks).map(([k, fn]) => [
      k,
      (...args: unknown[]) => (fn as (...a: unknown[]) => unknown)(...args),
    ]),
  ),
}));

const RAW_KEY_PATTERN = /\b(?:dashboard|jobs|applications|resume|interview|skills|activity|common|nav|settings|appearance|email|channels)\.[a-zA-Z0-9_]+\b/;

function renderWithProviders(Component: ComponentType) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    createElement(
      QueryClientProvider,
      { client: qc },
      createElement(MemoryRouter, null, createElement(Component)),
    ),
  );
}

describe('Workspace pages i18n rendering (de & ar)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    mocks.getDashboardStats.mockResolvedValue({
      totalApplied: 0, totalPrepared: 0, interviews: 0, responseRate: 0, savedJobs: 0, savedSearches: 0, byWeek: [], byMonth: [],
    });
    mocks.getApplications.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false } });
    mocks.listSavedSearches.mockResolvedValue([]);
    mocks.getDigest.mockResolvedValue({ digests: [], emailConnected: false, emailNote: '' });
    mocks.getBrowserSession.mockResolvedValue(null);
    mocks.getFunnel.mockResolvedValue({ funnel: [], sources: [], activeBatch: null });
    mocks.searchJobs.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false }, total: 0 });
    mocks.getPluginConfig.mockResolvedValue({ pluginId: 'jobs', config: { resultsPerPage: 20 } });
    mocks.getSettings.mockResolvedValue(null);
    mocks.getSearchStatus.mockResolvedValue({ sources: [] });
    mocks.listEmailUpdates.mockResolvedValue([]);
    mocks.getGmailStatus.mockResolvedValue({ connected: false, syncIntervalMinutes: 15 });
    mocks.listApplicationBatches.mockResolvedValue([]);
    mocks.listContacts.mockResolvedValue([]);
    mocks.listRejectionLearning.mockResolvedValue([]);
    mocks.listOverdueFollowUps.mockResolvedValue([]);
    mocks.getSkillsGap.mockResolvedValue({ jobId: '', matched: [], missing: [], weak: [], marketDemand: [] });
    mocks.listLearningProviders.mockResolvedValue([]);
    mocks.getLearningPaths.mockResolvedValue({ jobId: '', missing: [], providersSearched: [], connectedProviders: [], note: '' });
    mocks.getCareerAdvisor.mockResolvedValue(null);
    mocks.getAuditLog.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false } });
  });

  afterEach(() => {
    localStorage.clear();
    changeAppLanguage('en');
  });

  const PAGES: Array<{
    key: 'dashboard' | 'jobs' | 'applications' | 'skills' | 'activity';
    Component: ComponentType;
  }> = [
    { key: 'dashboard', Component: DashboardPage },
    { key: 'jobs', Component: JobsPage },
    { key: 'applications', Component: ApplicationsPage },
    { key: 'skills', Component: SkillsPage },
    { key: 'activity', Component: ActivityPage },
  ];

  for (const lang of ['de', 'ar'] as const) {
    it(`renders localized non-English headings for Dashboard, Jobs, Applications, Skills, and Activity in ${lang} with zero raw keys`, async () => {
      changeAppLanguage(lang);
      expect(document.documentElement.dir).toBe(lang === 'ar' ? 'rtl' : 'ltr');

      for (const { key, Component } of PAGES) {
        const expectedHeading = resources[lang].translation[key].title;
        expect(expectedHeading).not.toBe(resources.en.translation[key].title);

        const { container, unmount } = renderWithProviders(Component);
        const h1 = await screen.findByRole('heading', { level: 1, name: expectedHeading });
        expect(h1).toBeInTheDocument();
        expect(container.textContent ?? '').not.toMatch(RAW_KEY_PATTERN);
        unmount();
      }
    });

    it(`localizes JobCard and JobsPage matchCount in ${lang} (including undisclosed salary, match band, quality badge, and older warning)`, async () => {
      changeAppLanguage(lang);
      const oldJob: Job = {
        id: 'job-old-1',
        source: 'greenhouse',
        externalId: 'ext-1',
        contentHash: 'h1',
        title: 'Backend Engineer',
        company: 'Nordic Cloud',
        location: 'Berlin',
        remote: false,
        jobType: 'full-time',
        salary: { currency: null, min: null, max: null, payPeriod: 'year', disclosed: false },
        description: 'Build backend APIs.',
        requiredSkills: ['TypeScript'],
        matchScore: 45,
        matchReasons: [],
        scamSignals: ['ghost-job'],
        scamScore: 65,
        scamOverride: false,
        duplicateOfJobId: null,
        postedAt: new Date(Date.now() - 40 * 86400000).toISOString(),
        fetchedAt: new Date().toISOString(),
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
      };
      mocks.searchJobs.mockResolvedValueOnce({
        items: [oldJob],
        pagination: { nextCursor: null, hasMore: false },
        total: 1,
      });

      const { container, unmount } = renderWithProviders(JobsPage);
      expect(await screen.findByText('Backend Engineer')).toBeInTheDocument();
      const text = container.textContent ?? '';
      expect(text).not.toMatch(RAW_KEY_PATTERN);
      expect(text).toContain(resources[lang].translation.jobs.salaryNotDisclosed);
      expect(text).toContain(resources[lang].translation.jobs.matchBands.fair);
      expect(text).toContain(resources[lang].translation.jobs.quality.flagged);
      expect(text).toContain(resources[lang].translation.jobs.matchCount_one.replace('{{count}}', '1'));
      expect(text).not.toContain('Salary not disclosed');
      expect(text).not.toContain('job matches your filters');
      unmount();

      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const cardRender = render(
        createElement(
          QueryClientProvider,
          { client: qc },
          createElement(MemoryRouter, null, createElement(JobCard, { job: { ...oldJob, scamSignals: [], scamScore: 0, qualityStatus: 'clean' } })),
        ),
      );
      expect(cardRender.container.textContent).toContain(resources[lang].translation.jobs.quality.highQuality);
      expect(cardRender.container.textContent).not.toContain('High quality');
      cardRender.unmount();
    });
  }
});
