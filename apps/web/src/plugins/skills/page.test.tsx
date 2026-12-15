import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { SkillsPage } from './page';

const JOB = {
  id: 'job-1', source: 'adzuna', externalId: 'ext-1', contentHash: 'h',
  title: 'Software Engineer', company: 'Acme', location: 'Remote', remote: true,
  jobType: 'full-time', salary: { currency: 'AUD', min: 90000, max: 120000, payPeriod: 'year', disclosed: true },
  description: 'Build software with Python and React.', requiredSkills: ['python', 'react'],
  matchScore: 50, matchReasons: [], scamSignals: [], scamScore: 0, scamOverride: false,
  duplicateOfJobId: null, postedAt: '2026-11-01', fetchedAt: null, createdAt: '2026-11-01', updatedAt: '2026-11-01',
};
const GAP = { jobId: 'job-1', matched: ['python'], missing: ['react'], weak: [], marketDemand: [] };
const FREE_PROVIDER = {
  id: 'free-catalogue', name: 'Free course catalogue', requiresKey: false,
  authDescription: 'No key needed — a built-in catalogue of well-known free courses.',
  enabled: false, hasApiKey: false,
};
const PATHS_EMPTY = {
  jobId: 'job-1', missing: [], providersSearched: [], connectedProviders: [],
  note: 'No learning provider is connected yet. Connect the free course catalogue to see courses.',
};

const ADVISOR_EMPTY = {
  readinessScore: 0, coverage: 0, matched: [], missing: [], roadmap: [],
  summary: 'No market skill data has been collected yet — run a search so the advisor can measure demand.',
};

const mocks = vi.hoisted(() => ({
  searchJobs: vi.fn(), getSkillsGap: vi.fn(), listLearningProviders: vi.fn(),
  getLearningPaths: vi.fn(), toggleLearningProvider: vi.fn(),
  // Section 4.2: the career advisor roadmap. Default: nothing measured yet.
  getCareerAdvisor: vi.fn(),
}));

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    searchJobs: (...args: unknown[]) => mocks.searchJobs(...args),
    getSkillsGap: (...args: unknown[]) => mocks.getSkillsGap(...args),
    listLearningProviders: (...args: unknown[]) => mocks.listLearningProviders(...args),
    getLearningPaths: (...args: unknown[]) => mocks.getLearningPaths(...args),
    toggleLearningProvider: (...args: unknown[]) => mocks.toggleLearningProvider(...args),
    getCareerAdvisor: (...args: unknown[]) => mocks.getCareerAdvisor(...args),
  },
}));

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter><SkillsPage /></MemoryRouter>
    </QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.searchJobs.mockResolvedValue({ items: [JOB], pagination: { nextCursor: null, hasMore: false }, total: 1 });
  mocks.getSkillsGap.mockResolvedValue(GAP);
  mocks.getLearningPaths.mockResolvedValue(PATHS_EMPTY);
  mocks.toggleLearningProvider.mockImplementation(async (_id: string, enabled: boolean) => ({ ...FREE_PROVIDER, enabled }));
  mocks.getCareerAdvisor.mockResolvedValue(ADVISOR_EMPTY);
});

describe('Skills page matched list', () => {
  it('renders matched skills with an SVG check icon, never a ✓ text glyph', async () => {
    mocks.listLearningProviders.mockResolvedValue([FREE_PROVIDER]);
    const { container } = renderPage();
    expect(await screen.findByText('python')).toBeTruthy();
    expect(document.body.textContent).not.toContain('✓');
    const matched = container.querySelector('section[aria-labelledby="matched"]');
    expect(matched?.querySelector('svg')).not.toBeNull();
  });
});

describe('Skills page salary insights', () => {
  it('empty state offers a Find jobs action that navigates to /jobs', async () => {
    renderPage();
    await screen.findByText('Salary insights');
    expect(screen.getByText(/Salary insights appear here once enough jobs/)).toBeInTheDocument();
    const findJobs = screen.getByRole('link', { name: 'Find jobs' });
    expect(findJobs).toBeInTheDocument();
    expect(findJobs.getAttribute('href')).toBe('/jobs');
  });
});

describe('Skills page learning paths', () => {
  it('market demand counts jobs without calling them "live"', async () => {
    renderPage();
    expect(await screen.findByText('How many of the 1 jobs list each missing skill.')).toBeTruthy();
    expect(screen.getByText('1 of 1 jobs')).toBeTruthy();
    expect(document.body.textContent).not.toContain('live jobs');
    expect(document.body.textContent).not.toContain('live job');
  });

  it('shows the honest empty state and a Connect action when no provider is connected', async () => {
    mocks.listLearningProviders.mockResolvedValue([FREE_PROVIDER]);
    renderPage();
    await waitFor(() => expect(screen.getByText('Free course catalogue')).toBeInTheDocument());
    expect(screen.getByText(/Not connected/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect a provider' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/No learning provider is connected yet/)).toBeInTheDocument());
    // No course is shown before a provider is connected.
    expect(screen.queryByRole('link', { name: /Front End Development Libraries/ })).not.toBeInTheDocument();
  });

  it('connecting the provider shows real courses with the honest lift', async () => {
    // State-based mocks: courses appear only once the provider is connected.
    let connected = false;
    mocks.listLearningProviders.mockImplementation(async () => [{ ...FREE_PROVIDER, enabled: connected }]);
    mocks.getLearningPaths.mockImplementation(async () => (connected ? {
      jobId: 'job-1',
      missing: [{
        skill: 'react',
        courses: [{
          title: 'Front End Development Libraries', provider: 'freeCodeCamp',
          providerId: 'free-catalogue', skill: 'react',
          url: 'https://www.freecodecamp.org/learn/front-end-development-libraries/',
          costAmount: 0, costCurrency: null, costLabel: 'Free',
          durationHours: null, durationLabel: 'Self-paced',
          expectedLiftPoints: 50,
          liftExplanation: 'This job lists 2 required skills and your resume matches 1 of them (50%).',
        }],
        expectedLiftPoints: 50,
        liftExplanation: 'This job lists 2 required skills and your resume matches 1 of them (50%).',
      }],
      providersSearched: ['free-catalogue'], connectedProviders: ['free-catalogue'], note: '',
    } : PATHS_EMPTY));
    mocks.toggleLearningProvider.mockImplementation(async (_id: string, enabled: boolean) => {
      connected = enabled;
      return { ...FREE_PROVIDER, enabled };
    });
    renderPage();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Connect a provider' })).toBeInTheDocument());
    await waitFor(() => expect(screen.getByText(/No learning provider is connected yet/)).toBeInTheDocument());
    expect(screen.queryByRole('link', { name: 'Front End Development Libraries' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Connect a provider' }));
    await waitFor(() => expect(mocks.toggleLearningProvider).toHaveBeenCalledWith('free-catalogue', true));
    await waitFor(() => expect(screen.getByRole('link', { name: 'Front End Development Libraries' })).toBeInTheDocument());
    expect(screen.getByText(/about \+50 match points/)).toBeInTheDocument();
    expect(screen.getByText(/This job lists 2 required skills/)).toBeInTheDocument();
  });
});
