import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { JobsPage } from './page';
import { SourcesTab } from '../settings/components/sources-tab';
import type { SettingsQueries } from '../settings/hooks/use-settings-queries';
import type { Job, JobDiscoverResult } from '../../lib/types';

function job(over: Partial<Job>): Job {
  return {
    id: 'job-1', source: 'linkedin', externalId: 'ext-1', contentHash: 'h1',
    title: 'Software Engineer', company: 'Acme', location: 'Perth, WA', remote: false,
    jobType: 'full-time', salary: { currency: 'AUD', min: 120000, max: 140000, payPeriod: 'year', disclosed: true },
    description: 'Build things.', requiredSkills: ['TypeScript'], matchScore: 80,
    matchReasons: ['TypeScript'], scamSignals: [], scamScore: 5, scamOverride: false,
    duplicateOfJobId: null, postedAt: new Date().toISOString(),
    fetchedAt: new Date().toISOString(), createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(), ...over,
  };
}

const RECENT = job({ id: 'job-recent', title: 'Recent Engineer' });
// Mirrors the real database (25 LinkedIn + 3 Greenhouse jobs): the older
// listing is Greenhouse-sourced, so Greenhouse counts as supplying via
// jobs actually present — while Remotive, which fetched 15 but ingested
// none and has no jobs here, must not appear.
const OLD = job({
  id: 'job-old', title: 'Old Engineer', source: 'greenhouse',
  postedAt: new Date(Date.now() - 45 * 86400000).toISOString(),
});

const mocks = vi.hoisted(() => ({ searchJobs: vi.fn(), discoverJobs: vi.fn(), toggleSaveJob: vi.fn(), addSavedSearch: vi.fn(), getSearchStatus: vi.fn(), getPluginConfig: vi.fn(), getSettings: vi.fn(), preflightApplicationBatch: vi.fn(), listApplicationBatches: vi.fn() }));

const SEARCH_STATUS = {
  sources: [
    { source: 'linkedin', status: 'ok', fetched: 70, ingestedNew: 0, updated: 0 },
    { source: 'remotive', status: 'ok', fetched: 15, ingestedNew: 0, updated: 0 },
    { source: 'greenhouse', status: 'ok', fetched: 6, ingestedNew: 0, updated: 0 },
    { source: 'ashby', status: 'ok', fetched: 0, ingestedNew: 0, updated: 0 },
    { source: 'bayt', status: 'disabled', fetched: 0, error: 'headed browser required' },
    { source: 'adzuna', status: 'disabled', fetched: 0, error: 'Adzuna API credentials not configured' },
  ],
};

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    searchJobs: (...args: unknown[]) => mocks.searchJobs(...args),
    discoverJobs: (...args: unknown[]) => mocks.discoverJobs(...args),
    toggleSaveJob: (...args: unknown[]) => mocks.toggleSaveJob(...args),
    addSavedSearch: (...args: unknown[]) => mocks.addSavedSearch(...args),
    getSearchStatus: (...args: unknown[]) => mocks.getSearchStatus(...args),
    getPluginConfig: (...args: unknown[]) => mocks.getPluginConfig(...args),
    getSettings: (...args: unknown[]) => mocks.getSettings(...args),
    preflightApplicationBatch: (...args: unknown[]) => mocks.preflightApplicationBatch(...args),
    listApplicationBatches: (...args: unknown[]) => mocks.listApplicationBatches(...args),
  },
}));

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter><JobsPage /></MemoryRouter></QueryClientProvider>);
}

describe('JobsPage counts and older postings', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.searchJobs.mockResolvedValue({ items: [RECENT, OLD], pagination: { nextCursor: null, hasMore: false }, total: 2 });
    mocks.getSearchStatus.mockResolvedValue(SEARCH_STATUS);
    mocks.getPluginConfig.mockResolvedValue({ pluginId: 'jobs', config: { resultsPerPage: 20 } });
    // The salary filter label uses the user's currency from settings.
    mocks.getSettings.mockResolvedValue({ currency: 'USD', currencyOverride: null, locale: null, hoursPerWeek: 40 });
  });

  it('shows the salary note when the filter left out listings it could not price', async () => {
    mocks.searchJobs.mockResolvedValue({
      items: [RECENT], pagination: { nextCursor: null, hasMore: false }, total: 1,
      salaryNote: 'Some salaries couldn’t be compared against your salary filter — live exchange rates were unavailable — so only salaries already in USD were compared.',
    });
    renderPage();
    expect(await screen.findByText(/live exchange rates were unavailable/)).toBeTruthy();
  });

  it('shows no salary note when every listing could be compared', async () => {
    renderPage();
    await screen.findByText('Recent Engineer');
    expect(screen.queryByText(/live exchange rates were unavailable/)).toBeNull();
    expect(screen.queryByText(/no published exchange rate/)).toBeNull();
  });

  it('counts ALL rendered listings and splits older postings into their own section', async () => {
    renderPage();
    expect(await screen.findByText('2 jobs match your filters, 1 posted over 30 days ago')).toBeTruthy();
    // Both listings render; the older one lives in its own section.
    const older = screen.getByRole('heading', { name: /Older postings — posted over 30 days ago/ });
    expect(within(older.parentElement as HTMLElement).getByText('Old Engineer')).toBeTruthy();
    expect(screen.getByText('Posted 45 days ago — may be closed')).toBeTruthy();
  });

  it('Clear filters is always visible, not only when the list is empty', async () => {
    renderPage();
    expect(await screen.findByRole('button', { name: 'Clear filters' })).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Keyword'), { target: { value: 'engineer' } });
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    await waitFor(() => expect((screen.getByLabelText('Keyword') as HTMLInputElement).value).toBe(''));
  });

  it('counts the API total (not the rendered page) and Load more appends the next page', async () => {
    mocks.searchJobs
      .mockResolvedValueOnce({ items: [RECENT], pagination: { nextCursor: 'c2', hasMore: true }, total: 29 })
      .mockResolvedValueOnce({ items: [OLD], pagination: { nextCursor: null, hasMore: false }, total: 29 });
    renderPage();
    expect(await screen.findByText('29 jobs match your filters — showing 1')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    await waitFor(() => expect(screen.getByText('Old Engineer')).toBeTruthy());
    expect(screen.getByText('29 jobs match your filters, 1 posted over 30 days ago — showing 2')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
    expect(mocks.searchJobs).toHaveBeenCalledTimes(2);
    expect(mocks.searchJobs.mock.calls[1][0]).toMatchObject({ cursor: 'c2' });
  });

  it('shows no source or fetched claim on job cards, even when the row carries them', async () => {
    renderPage();
    await screen.findByText('Recent Engineer');
    expect(screen.queryByText(/Source:/)).toBeNull();
    expect(screen.queryByText(/Fetched/)).toBeNull();
    // Each card still shows its posted date and job type.
    const postedLines = screen.getAllByText((_content, el) =>
      el?.tagName === 'P' && /^Posted .* · full-time$/.test(el.textContent ?? ''));
    expect(postedLines).toHaveLength(2);
  });

  it('Saved only toggle updates the URL so reload keeps the filter and clearing removes it', async () => {
    window.history.replaceState(null, '', '/jobs');
    try {
      renderPage();
      await screen.findByText('Recent Engineer');
      fireEvent.click(screen.getByLabelText('Saved only'));
      await waitFor(() =>
        expect(mocks.searchJobs).toHaveBeenCalledWith(expect.objectContaining({ saved: true })),
      );
      expect(new URLSearchParams(window.location.search).get('saved')).toBe('true');

      fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
      await waitFor(() => expect(new URLSearchParams(window.location.search).get('saved')).toBeNull());
    } finally {
      window.history.replaceState(null, '', '/');
    }
  });

  it('says plainly that radius narrows to the named location only', async () => {
    renderPage();
    await screen.findByText('Recent Engineer');
    fireEvent.click(screen.getByRole('button', { name: 'More filters' }));
    expect(screen.getByText(/Matches the city or area name only/)).toBeTruthy();
  });

  it('shows only the primary filters until More filters is opened', async () => {
    renderPage();
    await screen.findByText('Recent Engineer');
    expect(screen.getByLabelText('Keyword')).toBeTruthy();
    expect(screen.getByLabelText('Location')).toBeTruthy();
    expect(screen.getByLabelText('Minimum match score (%)')).toBeTruthy();
    expect(screen.getByText('Remote only')).toBeTruthy();
    // The rest is behind the disclosure, not a wall of controls on first sight.
    expect(screen.queryByLabelText('Industry')).toBeNull();
    expect(screen.queryByLabelText('Source')).toBeNull();
    expect(screen.queryByLabelText('Minimum salary (USD)')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'More filters' }));
    expect(screen.getByLabelText('Industry')).toBeTruthy();
    expect(screen.getByLabelText('Source')).toBeTruthy();
    expect(screen.getByLabelText('Minimum salary (USD)')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Fewer filters' }));
    expect(screen.queryByLabelText('Industry')).toBeNull();
  });

  it('Source filter lists only sources that actually supplied jobs — no fetched-but-zero sources, no disabled Bayt/Adzuna', async () => {
    renderPage();
    await screen.findByText('Recent Engineer');
    fireEvent.click(screen.getByRole('button', { name: 'More filters' }));
    const select = screen.getByLabelText('Source') as HTMLSelectElement;
    const options = Array.from(select.options).map((o) => o.textContent);
    expect(options).toContain('LinkedIn');
    expect(options).toContain('Greenhouse');
    // Remotive fetched 15 listings but ingested none and has no jobs in
    // the database — fetching alone is not supplying, so it is not listed.
    expect(options).not.toContain('Remotive');
    expect(options).not.toContain('SmartRecruiters');
    expect(options).not.toContain('Remote OK');
    expect(options).not.toContain('Bayt');
    expect(options).not.toContain('Adzuna');
    expect(screen.getByText(/Bayt and Adzuna are not enabled/)).toBeTruthy();
    expect(screen.getByText(/Only sources that supplied jobs are listed — a source that fetched jobs but supplied none is not listed/)).toBeTruthy();
  });

  it('Source filter still hides Adzuna when Adzuna-sourced jobs are loaded on screen while disabled', async () => {
    // Legacy/fixture jobs from a disabled source must not appear in the
    // dropdown while the note beneath it says that source is not enabled.
    mocks.searchJobs.mockResolvedValue({
      items: [RECENT, job({ id: 'job-adzuna', title: 'Adzuna Engineer', source: 'adzuna' })],
      pagination: { nextCursor: null, hasMore: false }, total: 2,
    });
    renderPage();
    await screen.findByText('Adzuna Engineer');
    fireEvent.click(screen.getByRole('button', { name: 'More filters' }));
    const select = screen.getByLabelText('Source') as HTMLSelectElement;
    const options = Array.from(select.options).map((o) => o.textContent);
    expect(options).not.toContain('Adzuna');
    expect(screen.getByText(/Bayt and Adzuna are not enabled/)).toBeTruthy();
  });

  it('Location placeholder is neutral, not a hardcoded Perth example', async () => {
    renderPage();
    await screen.findByText('Recent Engineer');
    expect((screen.getByLabelText('Location') as HTMLInputElement).placeholder).toBe('City, Region, Country');
  });

  it('has no maximum-salary filter — salary is a minimum only', async () => {
    renderPage();
    await screen.findByText('Recent Engineer');
    fireEvent.click(screen.getByRole('button', { name: 'More filters' }));
    expect(screen.queryByLabelText(/Maximum salary/)).toBeNull();
    expect(screen.getByText(/listed pay reaches at least this amount/)).toBeTruthy();
  });

  it('uses the jobs plugin config resultsPerPage as the search limit (H6)', async () => {
    mocks.getPluginConfig.mockResolvedValue({ pluginId: 'jobs', config: { resultsPerPage: 5 } });
    renderPage();
    await screen.findByText('Recent Engineer');
    await waitFor(() =>
      expect(mocks.searchJobs).toHaveBeenCalledWith(expect.objectContaining({ limit: 5 })),
    );
  });

  it('falls back to a limit of 20 when the plugin config has no resultsPerPage (H6)', async () => {
    mocks.getPluginConfig.mockResolvedValue({ pluginId: 'jobs', config: {} });
    renderPage();
    await screen.findByText('Recent Engineer');
    expect(mocks.searchJobs).toHaveBeenCalledWith(expect.objectContaining({ limit: 20 }));
  });

  it('selecting jobs opens the batch flow for exactly those jobs', async () => {
    mocks.preflightApplicationBatch.mockResolvedValue({ ready: true, eligible: 2, blocked: 0, checks: [] });
    mocks.listApplicationBatches.mockResolvedValue([]);
    renderPage();
    await screen.findByText('Recent Engineer');

    fireEvent.click(screen.getByLabelText('Select Recent Engineer for a batch'));
    fireEvent.click(screen.getByLabelText('Select Old Engineer for a batch'));
    expect(screen.getByRole('region', { name: 'Batch apply bar' })).toBeTruthy();
    expect(screen.getByText('2 jobs selected')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Start batch' }));
    const dialog = await screen.findByRole('dialog', { name: 'Apply to 2 selected jobs' });
    await waitFor(() => expect(mocks.preflightApplicationBatch).toHaveBeenCalledWith({
      mode: 'review', jobIds: ['job-recent', 'job-old'],
    }));
    expect(within(dialog).getByRole('button', { name: 'Start batch' })).not.toBeDisabled();
  });

  it('Find new jobs sends current filters to api.discoverJobs, shows loading + honest status banner, and refreshes jobs', async () => {
    let resolveDiscover!: (value: JobDiscoverResult) => void;
    mocks.discoverJobs.mockImplementation(() => new Promise<JobDiscoverResult>((resolve) => { resolveDiscover = resolve; }));

    renderPage();
    await screen.findByText('Recent Engineer');
    const callsBefore = mocks.searchJobs.mock.calls.length;

    fireEvent.change(screen.getByLabelText('Keyword'), { target: { value: 'rust' } });
    fireEvent.change(screen.getByLabelText('Location'), { target: { value: 'Remote' } });

    const btn = screen.getByRole('button', { name: 'Find new jobs' });
    fireEvent.click(btn);

    await waitFor(() => expect(screen.getByRole('button', { name: 'Finding jobs…' })).toBeDisabled());
    expect(mocks.discoverJobs).toHaveBeenCalledWith({ query: 'rust', location: 'Remote' });

    resolveDiscover({
      ingestedNew: 5, updated: 1, skipped: 0, mergedDuplicates: 0,
      sourcesRun: ['remotive', 'greenhouse', 'ashby'], errors: [],
      message: 'Checked 3 sources: 5 new jobs found.',
    });

    expect(await screen.findByText('Checked 3 sources: 5 new jobs found.')).toBeTruthy();
    await waitFor(() => expect(mocks.searchJobs.mock.calls.length).toBeGreaterThan(callsBefore));
    expect(screen.getByRole('button', { name: 'Find new jobs' })).not.toBeDisabled();
  });

  it('Find new jobs forwards remoteOnly when the Remote only filter is checked', async () => {
    mocks.discoverJobs.mockResolvedValue({
      ingestedNew: 3, updated: 0, skipped: 0, mergedDuplicates: 0,
      sourcesRun: ['remotive', 'himalayas'], errors: [],
      message: 'Checked 2 sources: 3 new jobs found.',
    });
    renderPage();
    await screen.findByText('Recent Engineer');
    fireEvent.change(screen.getByLabelText('Keyword'), { target: { value: 'typescript' } });
    fireEvent.click(screen.getByLabelText('Remote only'));
    fireEvent.click(screen.getByRole('button', { name: 'Find new jobs' }));
    await waitFor(() => expect(mocks.discoverJobs).toHaveBeenCalledWith({
      query: 'typescript',
      remoteOnly: true,
    }));
    expect(await screen.findByText('Checked 2 sources: 3 new jobs found.')).toBeTruthy();
  });

  it('Find new jobs shows an accessible alert when discovery fails', async () => {
    mocks.discoverJobs.mockRejectedValue(new Error('network error'));
    renderPage();
    await screen.findByText('Recent Engineer');
    fireEvent.click(screen.getByRole('button', { name: 'Find new jobs' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not fetch new jobs right now.');
  });

  it('Settings -> Sources Find new jobs calls api.discoverJobs and displays honest status message', async () => {
    mocks.discoverJobs.mockResolvedValue({
      ingestedNew: 2, updated: 0, skipped: 1, mergedDuplicates: 0,
      sourcesRun: ['greenhouse'], errors: [],
      message: 'Checked 1 source: 2 new jobs found.',
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    const fakeQueries = {
      searchStatusQ: { isPending: false, isError: false, data: SEARCH_STATUS },
      jobsQ: { isPending: false, isError: false, data: { items: [RECENT], total: 1 } },
    } as unknown as SettingsQueries;

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <SourcesTab queries={fakeQueries} />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Find new jobs' }));
    await waitFor(() => expect(mocks.discoverJobs).toHaveBeenCalledWith());
    expect(await screen.findByText('Checked 1 source: 2 new jobs found.')).toBeTruthy();
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['jobs'] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['sources'] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['search-status'] });
  });

  it('forwards Language filter selection to api.searchJobs and resets it on Clear filters', async () => {
    renderPage();
    await screen.findByText('Recent Engineer');
    expect(screen.queryByLabelText('Language')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'More filters' }));
    const langSelect = screen.getByLabelText('Language') as HTMLSelectElement;
    expect(Array.from(langSelect.options).map((o) => o.textContent)).toEqual([
      'All languages',
      'English (EN)',
      'German (DE)',
      'French (FR)',
      'Spanish (ES)',
      'Arabic (AR)',
    ]);

    fireEvent.change(langSelect, { target: { value: 'de' } });
    await waitFor(() =>
      expect(mocks.searchJobs).toHaveBeenLastCalledWith(expect.objectContaining({ language: 'de' })),
    );

    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    await waitFor(() => expect(langSelect.value).toBe(''));
    await waitFor(() =>
      expect(mocks.searchJobs).toHaveBeenLastCalledWith(expect.objectContaining({ language: undefined })),
    );
  });
});
