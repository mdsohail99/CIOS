import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, within, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { JobDetailPage } from './job-detail-page';
import type { Job } from '../../lib/types';

const mocks = vi.hoisted(() => ({
  getJob: vi.fn(),
  getSalaryInsight: vi.fn(),
  applyToJob: vi.fn(),
  submitApplication: vi.fn(),
  tailorResume: vi.fn(),
  setScamOverride: vi.fn(),
  listResumes: vi.fn(),
  listCoverLetters: vi.fn(),
}));

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: {
    getJob: (...args: unknown[]) => mocks.getJob(...args),
    getSalaryInsight: (...args: unknown[]) => mocks.getSalaryInsight(...args),
    applyToJob: (...args: unknown[]) => mocks.applyToJob(...args),
    submitApplication: (...args: unknown[]) => mocks.submitApplication(...args),
    tailorResume: (...args: unknown[]) => mocks.tailorResume(...args),
    setScamOverride: (...args: unknown[]) => mocks.setScamOverride(...args),
    listResumes: (...args: unknown[]) => mocks.listResumes(...args),
    listCoverLetters: (...args: unknown[]) => mocks.listCoverLetters(...args),
  },
}));

function makeJob(over: Partial<Job> = {}): Job {
  return {
    id: 'job-1',
    source: 'greenhouse',
    externalId: 'ext-1',
    contentHash: 'h1',
    title: 'Senior Frontend Engineer',
    company: 'Nordic Tech',
    location: 'Berlin, Germany',
    remote: true,
    jobType: 'full-time',
    salary: { currency: 'EUR', min: 90000, max: 110000, payPeriod: 'year', disclosed: true },
    description: 'Build reliable UI systems.',
    requiredSkills: ['TypeScript', 'React'],
    matchScore: 84,
    matchReasons: ['TypeScript', 'React'],
    scamSignals: [],
    scamScore: 0,
    scamOverride: false,
    duplicateOfJobId: null,
    postedAt: new Date().toISOString(),
    fetchedAt: new Date().toISOString(),
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    ...over,
  };
}

function renderDetail(jobId = 'job-1') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const utils = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/jobs/${jobId}`]}>
        <Routes>
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { qc, ...utils };
}

describe('JobDetailPage match breakdown and language pill', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getSalaryInsight.mockRejectedValue(new Error('no insight'));
    mocks.listResumes.mockResolvedValue([]);
    mocks.listCoverLetters.mockResolvedValue([]);
  });

  it('renders the 5-part Match breakdown card with progress bars and Language pill', async () => {
    mocks.getJob.mockResolvedValue(
      makeJob({
        language: 'en',
        matchBreakdown: {
          titleMatch: 92,
          techStack: 88,
          locationFit: 100,
          salaryFit: 76,
          seniority: 65,
        },
      }),
    );

    renderDetail();

    const card = await screen.findByRole('region', { name: 'Match breakdown' });
    expect(screen.getByTestId('job-language-badge')).toHaveTextContent('Language: EN');

    const bars = within(card).getAllByRole('progressbar');
    expect(bars).toHaveLength(5);

    const expected: Array<[string, number]> = [
      ['Title match', 92],
      ['Tech stack', 88],
      ['Location fit', 100],
      ['Salary fit', 76],
      ['Seniority', 65],
    ];
    for (const [label, value] of expected) {
      const bar = within(card).getByRole('progressbar', { name: label });
      expect(bar).toHaveAttribute('aria-valuenow', String(value));
      expect(bar).toHaveAttribute('aria-valuemin', '0');
      expect(bar).toHaveAttribute('aria-valuemax', '100');
      expect(within(card).getByText(`${value}%`)).toBeTruthy();
    }
  });

  it('renders honest Not disclosed for missing salaryFit when salary is undisclosed, and N/A for other null dimensions', async () => {
    mocks.getJob.mockResolvedValue(
      makeJob({
        language: 'de',
        salary: { currency: null, min: null, max: null, payPeriod: 'year', disclosed: false },
        matchBreakdown: {
          titleMatch: 85,
          techStack: 70,
          locationFit: null,
          salaryFit: null,
          seniority: null,
        },
      }),
    );

    renderDetail();

    const card = await screen.findByRole('region', { name: 'Match breakdown' });
    expect(screen.getByTestId('job-language-badge')).toHaveTextContent('Language: DE');

    // Only the 2 numeric dimensions should render progressbars — never fake 0% or 50%.
    expect(within(card).getAllByRole('progressbar')).toHaveLength(2);
    expect(within(card).getByText('Not disclosed')).toBeTruthy();
    expect(within(card).getAllByText('N/A')).toHaveLength(2);
    expect(within(card).queryByText('0%')).toBeNull();
    expect(within(card).queryByText('50%')).toBeNull();
  });

  it('renders N/A for null salaryFit when salary IS disclosed and omits breakdown/language when absent', async () => {
    mocks.getJob.mockResolvedValue(
      makeJob({
        language: null,
        salary: { currency: 'EUR', min: 90000, max: 110000, payPeriod: 'year', disclosed: true },
        matchBreakdown: {
          titleMatch: 80,
          techStack: 80,
          locationFit: 80,
          salaryFit: null,
          seniority: 80,
        },
      }),
    );

    renderDetail();
    const card = await screen.findByRole('region', { name: 'Match breakdown' });
    expect(within(card).getByText('N/A')).toBeTruthy();
    expect(within(card).queryByText('Not disclosed')).toBeNull();
    expect(screen.queryByTestId('job-language-badge')).toBeNull();
  });

  it('omits the Match breakdown card when matchBreakdown is null', async () => {
    mocks.getJob.mockResolvedValue(makeJob({ matchBreakdown: null, language: null }));
    renderDetail();
    await screen.findByText('Senior Frontend Engineer');
    expect(screen.queryByRole('region', { name: 'Match breakdown' })).toBeNull();
  });
});

describe('JobDetailPage quality warnings and legitimacy override', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getSalaryInsight.mockRejectedValue(new Error('no insight'));
    mocks.listResumes.mockResolvedValue([]);
    mocks.listCoverLetters.mockResolvedValue([]);
  });

  it('shows High quality and no override button for a clean job', async () => {
    mocks.getJob.mockResolvedValue(makeJob({ scamSignals: [], scamScore: 0, scamOverride: false, qualityStatus: 'clean' }));
    renderDetail();
    expect(await screen.findByText('High quality')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Mark as legitimate' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Clear legitimacy override' })).toBeNull();
  });

  it('renders new quality signals and toggles Mark as legitimate / Clear legitimacy override with query invalidations', async () => {
    const flaggedJob = makeJob({
      qualityStatus: 'flagged',
      scamSignals: ['ghost-job', 'visa-mismatch', 'repost-spam', 'boilerplate-description'],
      scamScore: 65,
      scamOverride: false,
    });
    const overriddenJob = { ...flaggedJob, scamOverride: true };

    mocks.getJob.mockResolvedValueOnce(flaggedJob).mockResolvedValueOnce(overriddenJob).mockResolvedValueOnce(flaggedJob);
    mocks.setScamOverride.mockResolvedValueOnce(overriddenJob).mockResolvedValueOnce(flaggedJob);

    const { qc } = renderDetail();
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');

    expect(await screen.findByText(/Flagged — tap to see why/)).toBeTruthy();
    expect(screen.getByText('Ghost job')).toBeTruthy();
    expect(screen.getByText('Visa mismatch')).toBeTruthy();
    expect(screen.getByText('Repost / ghost listing')).toBeTruthy();
    expect(screen.getByText('Boilerplate description')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Mark as legitimate' }));

    await waitFor(() => expect(mocks.setScamOverride).toHaveBeenCalledWith('job-1', true));
    expect(await screen.findByText('Verified legitimate (overridden)')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Clear legitimacy override' })).toBeTruthy();
    expect(screen.getByText('Job marked as legitimate — override saved.')).toBeTruthy();
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['job', 'job-1'] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['jobs'] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['audit-log'] });

    fireEvent.click(screen.getByRole('button', { name: 'Clear legitimacy override' }));
    await waitFor(() => expect(mocks.setScamOverride).toHaveBeenCalledWith('job-1', false));
    expect(await screen.findByRole('button', { name: 'Mark as legitimate' })).toBeTruthy();
    expect(screen.getByText('Legitimacy override cleared.')).toBeTruthy();
  });

  it('renders Expired posting warning for expired jobs and allows override', async () => {
    mocks.getJob.mockResolvedValue(
      makeJob({
        qualityStatus: 'expired',
        scamSignals: ['expired-posting'],
        scamScore: 45,
        scamOverride: false,
      }),
    );

    renderDetail();
    expect(await screen.findByText(/Expired posting — tap to see why/)).toBeTruthy();
    expect(screen.getByText('Expired posting')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Mark as legitimate' })).toBeTruthy();
  });

  it('streams tailoring progress from JobDetailPage and opens DocumentReviewModal via Review & Export trigger', async () => {
    mocks.getJob.mockResolvedValue(makeJob({ language: 'en' }));
    const apiModule = await import('../../lib/api');
    const mutableApi = apiModule.api as unknown as Record<string, unknown>;
    const streamSpy = vi.fn(async (_jobId: string, _opts: unknown, onEvent: (ev: Record<string, unknown>) => void) => {
      onEvent({ stage: 'plan', status: 'running', detail: 'Planning…', progress: 25 });
      const done = {
        stage: 'complete',
        status: 'completed',
        detail: 'Tailored pack ready.',
        progress: 100,
        resumeId: 'res-tail-job-1',
        atsScore: 89,
        atsBefore: 72,
        atsAfter: 89,
        judgeScore: 84,
        judgeStatus: 'deterministic',
        language: 'en',
        groundingReport: { grounded: true, summary: 'Verified.', strippedClaims: [] },
      };
      onEvent(done);
      return done;
    });
    const listResumesSpy = vi.fn().mockResolvedValue([
      {
        id: 'res-tail-job-1',
        userId: 'u1',
        profileId: 'prof-1',
        kind: 'tailored',
        version: 2,
        approved: false,
        jobId: 'job-1',
        content: {
          fullName: 'Ada Lovelace',
          summary: 'Tailored summary for Nordic Tech.',
          highlighted_skills: ['TypeScript', 'React'],
        },
        atsScore: 89,
        createdAt: '2026-12-01T00:00:00Z',
        updatedAt: '2026-12-01T00:00:00Z',
      },
    ]);
    mutableApi.streamTailorJob = streamSpy;
    const originalListResumes = mutableApi.listResumes;
    mutableApi.listResumes = listResumesSpy;

    try {
      renderDetail();
      await screen.findByRole('heading', { name: 'Senior Frontend Engineer' });
      fireEvent.click(screen.getByRole('button', { name: 'Tailor resume for this job' }));

      await waitFor(() =>
        expect(streamSpy).toHaveBeenCalledWith(
          'job-1',
          expect.objectContaining({ includeCoverLetter: true }),
          expect.any(Function),
        ),
      );
      const dialog = await screen.findByRole('dialog', { name: /Review & Export tailored pack/i });
      expect(within(dialog).getByText('ATS 72 -> 89')).toBeTruthy();

      fireEvent.click(within(dialog).getByRole('button', { name: 'Close document review modal' }));
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

      const reopenBtn = screen.getByRole('button', { name: 'Review & Export tailored pack' });
      fireEvent.click(reopenBtn);
      expect(await screen.findByRole('dialog', { name: /Review & Export tailored pack/i })).toBeTruthy();
    } finally {
      delete mutableApi.streamTailorJob;
      mutableApi.listResumes = originalListResumes;
    }
  });

  it('reopens an already-tailored job with its selected document pack loaded from saved versions', async () => {
    mocks.getJob.mockResolvedValue(makeJob({ language: 'en' }));
    const makeDoc = (id: string, version: number, selected: boolean) => ({
      id,
      userId: 'u1',
      profileId: 'prof-1',
      kind: 'tailored',
      version,
      approved: false,
      selected,
      jobId: 'job-1',
      content: { fullName: 'Ada Lovelace', summary: `Summary v${version}` },
      atsScore: 70 + version,
      createdAt: '2026-12-01T00:00:00Z',
      updatedAt: '2026-12-01T00:00:00Z',
    });
    mocks.listResumes.mockResolvedValue([
      makeDoc('res-v1', 1, false),
      makeDoc('res-v2', 2, true),
    ]);
    mocks.listCoverLetters.mockResolvedValue([makeDoc('cov-v1', 1, true)]);

    renderDetail();

    const reviewBtn = await screen.findByRole('button', { name: 'Review & Export tailored pack' });
    expect(mocks.listResumes).toHaveBeenCalledWith(
      expect.objectContaining({ jobId: 'job-1', kind: 'tailored' }),
    );
    expect(mocks.listCoverLetters).toHaveBeenCalledWith(
      expect.objectContaining({ jobId: 'job-1', kind: 'tailored' }),
    );
    fireEvent.click(reviewBtn);
    const dialog = await screen.findByRole('dialog', { name: /Review & Export tailored pack/i });
    expect(within(dialog).getByText(/Summary v2/)).toBeTruthy();
  });
});
