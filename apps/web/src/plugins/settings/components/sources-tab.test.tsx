import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { SourcesTab } from './sources-tab';
import { ApiError } from '../../../lib/api';
import type { SettingsQueries } from '../hooks/use-settings-queries';
import type { AdzunaConfig, AdzunaTestResult, JobDiscoverResult, SourceStatus } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  discoverJobs: vi.fn(),
  apiRequest: vi.fn(),
  getAdzunaConfig: vi.fn(),
  saveAdzunaConfig: vi.fn(),
  deleteAdzunaConfig: vi.fn(),
  testAdzunaConfig: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  apiRequest: (...args: unknown[]) => mocks.apiRequest(...args),
  api: {
    discoverJobs: (...args: unknown[]) => mocks.discoverJobs(...args),
    getAdzunaConfig: (...args: unknown[]) => mocks.getAdzunaConfig(...args),
    saveAdzunaConfig: (...args: unknown[]) => mocks.saveAdzunaConfig(...args),
    deleteAdzunaConfig: (...args: unknown[]) => mocks.deleteAdzunaConfig(...args),
    testAdzunaConfig: (...args: unknown[]) => mocks.testAdzunaConfig(...args),
  },
}));

function makeQueries(sources: SourceStatus[]): SettingsQueries {
  return {
    searchStatusQ: { isPending: false, isError: false, data: { sources } },
    jobsQ: { isPending: false, isError: false, data: { items: [], total: 0 } },
  } as unknown as SettingsQueries;
}

function renderSources(sources: SourceStatus[]) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
  const utils = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <SourcesTab queries={makeQueries(sources)} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { qc, invalidateSpy, ...utils };
}

describe('SourcesTab Bayt headed trigger & honest headless messaging', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getAdzunaConfig.mockResolvedValue({
      configured: false,
      appIdHint: null,
      country: null,
      supportedCountries: ['us', 'gb', 'au', 'ca', 'de'],
    } satisfies AdzunaConfig);
  });

  it('renders Bayt row with Open browser & run Bayt button and plain-language local-window note even when never-run or disabled', () => {
    renderSources([
      { source: 'bayt', status: 'disabled', fetched: 0, requiresHeadedBrowser: true },
      { source: 'adzuna', status: 'disabled', fetched: 0 },
    ]);

    const list = screen.getByRole('list', { name: 'Job search sources' });
    const baytRow = list.querySelector('li[data-source-row="bayt"]') as HTMLElement;
    expect(within(baytRow).getByText(
      'Opens a visible browser window on this computer so you can sign in or complete checks.',
    )).toBeTruthy();

    const headedBtn = within(baytRow).getByRole('button', { name: 'Open browser & run Bayt' });
    expect(headedBtn).not.toBeDisabled();
    expect(within(baytRow).getByRole('button', { name: 'Test source' })).toBeDisabled();

    const adzunaRow = list.querySelector('li[data-source-row="adzuna"]') as HTMLElement;
    expect(within(adzunaRow).queryByRole('button', { name: /Open browser & run/ })).toBeNull();
    expect(within(adzunaRow).getByRole('button', { name: 'Test source' })).toBeDisabled();
    expect(within(adzunaRow).getByRole('button', { name: 'Connect API' })).not.toBeDisabled();
  });

  it('clicking Open browser & run Bayt calls api.discoverJobs({ sources: ["bayt"], headedSources: ["bayt"] }), shows busy state, message, and invalidates queries', async () => {
    let resolveRun!: (v: JobDiscoverResult) => void;
    mocks.discoverJobs.mockImplementation(() => new Promise<JobDiscoverResult>((resolve) => { resolveRun = resolve; }));

    const { invalidateSpy } = renderSources([
      { source: 'bayt', status: 'never-run', fetched: 0, requiresHeadedBrowser: true },
    ]);

    const baytRow = document.querySelector('li[data-source-row="bayt"]') as HTMLElement;
    fireEvent.click(within(baytRow).getByRole('button', { name: 'Open browser & run Bayt' }));

    await waitFor(() =>
      expect(within(baytRow).getByRole('button', { name: 'Opening browser for Bayt…' })).toBeDisabled(),
    );
    expect(mocks.discoverJobs).toHaveBeenCalledWith({
      sources: ['bayt'],
      headedSources: ['bayt'],
    });

    resolveRun({
      ingestedNew: 4,
      updated: 0,
      skipped: 0,
      mergedDuplicates: 0,
      sourcesRun: ['bayt'],
      errors: [],
      message: 'Checked Bayt (headed): 4 new jobs found.',
    });

    expect(await screen.findByText('Checked Bayt (headed): 4 new jobs found.')).toBeTruthy();
    await waitFor(() =>
      expect(within(baytRow).getByRole('button', { name: 'Open browser & run Bayt' })).not.toBeDisabled(),
    );
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['sources'] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['search-status'] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['jobs'] });
  });

  it('renders Headed browser required and Browser unavailable block badges cleanly', () => {
    renderSources([
      {
        source: 'bayt',
        status: 'blocked',
        fetched: 0,
        blocked: 'headed_browser_required',
        error: 'Bayt requires a desktop display when running headless.',
        requiresHeadedBrowser: true,
      },
      {
        source: 'greenhouse',
        status: 'blocked',
        fetched: 0,
        blocked: 'browser_unavailable',
        error: 'Playwright browser binary not installed.',
      },
    ]);

    const baytRow = document.querySelector('li[data-source-row="bayt"]') as HTMLElement;
    expect(within(baytRow).getByText('Blocked')).toBeTruthy();
    expect(within(baytRow).getByText('Headed browser required')).toBeTruthy();
    expect(within(baytRow).getByText(/Bayt requires a desktop display when running headless\./)).toBeTruthy();

    const ghRow = document.querySelector('li[data-source-row="greenhouse"]') as HTMLElement;
    expect(within(ghRow).getByText('Browser unavailable')).toBeTruthy();
  });

  it('clicking Open Bayt in browser calls POST /api/v1/search/bayt/open-profile, shows busy, success, and error feedback', async () => {
    let resolveOpen!: (v: { status: string; message: string; profileDir: string }) => void;
    mocks.apiRequest.mockImplementation(
      () => new Promise<{ status: string; message: string; profileDir: string }>((resolve) => { resolveOpen = resolve; }),
    );

    renderSources([
      { source: 'bayt', status: 'never-run', fetched: 0, requiresHeadedBrowser: true },
    ]);

    const baytRow = document.querySelector('li[data-source-row="bayt"]') as HTMLElement;
    fireEvent.click(
      within(baytRow).getByRole('button', { name: 'Open Bayt in browser (verify/sign in)' }),
    );

    await waitFor(() =>
      expect(within(baytRow).getByRole('button', { name: 'Opening Bayt browser…' })).toBeDisabled(),
    );
    expect(mocks.apiRequest).toHaveBeenCalledWith('/api/v1/search/bayt/open-profile', {
      method: 'POST',
      body: {},
    });

    resolveOpen({
      status: 'opened',
      message: 'Opening Bayt in a browser window on this computer.',
      profileDir: '/tmp/bayt-profile',
    });

    // Localised copy replaces the API's English message; the backend `message`
    // is no longer echoed, so non-English locales read correctly.
    expect(await within(baytRow).findByRole('status')).toHaveTextContent(
      'Bayt browser window opened on this computer. Sign in or verify there, then close the window.',
    );
    await waitFor(() =>
      expect(
        within(baytRow).getByRole('button', { name: 'Open Bayt in browser (verify/sign in)' }),
      ).not.toBeDisabled(),
    );

    mocks.apiRequest.mockRejectedValueOnce(
      new ApiError('HTTP_503', 'A desktop display is required to open the Bayt browser window.', 503),
    );
    fireEvent.click(
      within(baytRow).getByRole('button', { name: 'Open Bayt in browser (verify/sign in)' }),
    );
    expect(await within(baytRow).findByRole('alert')).toHaveTextContent(
      'A desktop display is required to open the Bayt browser window.',
    );
  });

  it('shows the in-progress message when the backend answers status "opening"', async () => {
    mocks.apiRequest.mockResolvedValueOnce({
      status: 'opening',
      message: 'Opening Bayt in a browser window on this computer…',
      profileDir: '/tmp/bayt-profile',
    });

    renderSources([
      { source: 'bayt', status: 'never-run', fetched: 0, requiresHeadedBrowser: true },
    ]);

    const baytRow = document.querySelector('li[data-source-row="bayt"]') as HTMLElement;
    fireEvent.click(
      within(baytRow).getByRole('button', { name: 'Open Bayt in browser (verify/sign in)' }),
    );

    expect(await within(baytRow).findByRole('status')).toHaveTextContent(
      'Opening Bayt in a browser window on this computer. It can take a few seconds to appear.',
    );
    expect(within(baytRow).queryByRole('alert')).toBeNull();
  });

  it('stacks source info above action buttons on narrow mobile viewports and aligns horizontally on sm+', () => {
    renderSources([
      { source: 'bayt', status: 'never-run', fetched: 0, requiresHeadedBrowser: true },
    ]);

    const baytRow = document.querySelector('li[data-source-row="bayt"]') as HTMLElement;
    expect(baytRow.className).toContain('flex-col');
    expect(baytRow.className).toContain('sm:flex-row');
    expect(baytRow.className).not.toContain('flex-wrap items-center justify-between');

    const actions = within(baytRow).getByRole('button', { name: 'Open browser & run Bayt' }).parentElement as HTMLElement;
    expect(actions.className).toContain('flex-wrap');
    expect(actions.className).toContain('sm:shrink-0');
    expect(actions.className).toContain('sm:justify-end');
  });
});

describe('SourcesTab Adzuna API account connection UI', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getAdzunaConfig.mockResolvedValue({
      configured: false,
      appIdHint: null,
      country: null,
      supportedCountries: ['us', 'gb', 'au', 'ca', 'de'],
    } satisfies AdzunaConfig);
    mocks.saveAdzunaConfig.mockResolvedValue({
      configured: true,
      appIdHint: 'ad…89',
      country: 'au',
      supportedCountries: ['us', 'gb', 'au', 'ca', 'de'],
    } satisfies AdzunaConfig);
    mocks.testAdzunaConfig.mockResolvedValue({
      ok: true,
      message: 'Adzuna connection succeeded (5 sample listings).',
      sampleCount: 5,
    } satisfies AdzunaTestResult);
    mocks.deleteAdzunaConfig.mockResolvedValue({
      configured: false,
      appIdHint: null,
      country: null,
      supportedCountries: ['us', 'gb', 'au', 'ca', 'de'],
    } satisfies AdzunaConfig);
  });

  it('opens inline Adzuna panel, saves credentials + country, shows Connected + appIdHint, tests, and disconnects', async () => {
    const { invalidateSpy } = renderSources([
      { source: 'linkedin', status: 'ok', fetched: 10, ingestedNew: 1, updated: 0 },
      { source: 'adzuna', status: 'disabled', fetched: 0, error: 'Connect your Adzuna App ID and App Key below to enable.' },
    ]);

    const adzunaRow = document.querySelector('li[data-source-row="adzuna"]') as HTMLElement;
    const toggleBtn = within(adzunaRow).getByRole('button', { name: 'Connect API' });
    expect(toggleBtn.getAttribute('aria-expanded')).toBe('false');

    fireEvent.click(toggleBtn);
    expect(toggleBtn.getAttribute('aria-expanded')).toBe('true');

    const panel = within(adzunaRow).getByTestId('adzuna-config-panel');
    expect(within(panel).getByText('Not connected')).toBeTruthy();

    const appIdInput = within(panel).getByLabelText('App ID') as HTMLInputElement;
    const appKeyInput = within(panel).getByLabelText('App Key') as HTMLInputElement;
    const countrySelect = within(panel).getByLabelText('Default country') as HTMLSelectElement;
    expect(appIdInput.value).toBe('');
    expect(appKeyInput.value).toBe('');

    // Submitting blank credentials displays an accessible alert and does not call API.
    fireEvent.click(within(panel).getByRole('button', { name: 'Save & Connect' }));
    expect(within(panel).getByRole('alert')).toHaveTextContent(
      'Enter both your Adzuna App ID and App Key before saving.',
    );
    expect(mocks.saveAdzunaConfig).not.toHaveBeenCalled();

    fireEvent.change(appIdInput, { target: { value: 'adzuna-123456789' } });
    fireEvent.change(appKeyInput, { target: { value: 'secret-app-key-999' } });
    fireEvent.change(countrySelect, { target: { value: 'au' } });
    fireEvent.click(within(panel).getByRole('button', { name: 'Save & Connect' }));

    await waitFor(() =>
      expect(mocks.saveAdzunaConfig).toHaveBeenCalledWith({
        appId: 'adzuna-123456789',
        appKey: 'secret-app-key-999',
        country: 'au',
      }),
    );

    // Secret and App ID fields must remain blank after saving.
    expect(appIdInput.value).toBe('');
    expect(appKeyInput.value).toBe('');

    // Connected status, hint, country badge, and Configure button render immediately.
    expect(await within(panel).findByRole('status')).toHaveTextContent(
      'Adzuna API credentials saved and connected.',
    );
    expect(within(panel).getByText('Connected')).toBeTruthy();
    expect(within(panel).getByText('App ID: ad…89')).toBeTruthy();
    expect(within(panel).getByText('Country: AU')).toBeTruthy();
    expect(within(adzunaRow).getByRole('button', { name: 'Configure' })).toBeTruthy();

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['search-status'] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['sources'] });

    // Test connection renders backend sample message.
    fireEvent.click(within(panel).getByRole('button', { name: 'Test connection' }));
    await waitFor(() => expect(mocks.testAdzunaConfig).toHaveBeenCalledTimes(1));
    expect(await within(panel).findByRole('status')).toHaveTextContent(
      'Adzuna connection succeeded (5 sample listings).',
    );

    // Disconnect removes credentials and returns to Not connected state.
    fireEvent.click(within(panel).getByRole('button', { name: 'Disconnect' }));
    await waitFor(() => expect(mocks.deleteAdzunaConfig).toHaveBeenCalledTimes(1));
    expect(await within(panel).findByRole('status')).toHaveTextContent(
      'Adzuna API credentials removed.',
    );
    expect(within(panel).getByText('Not connected')).toBeTruthy();
    expect(within(adzunaRow).getByRole('button', { name: 'Connect API' })).toBeTruthy();
  });

  it('renders Adzuna fallback panel when adzuna row is absent and surfaces failed test messages in alert', async () => {
    mocks.getAdzunaConfig.mockResolvedValue({
      configured: true,
      appIdHint: 'ad…42',
      country: null,
      supportedCountries: ['us', 'gb'],
    } satisfies AdzunaConfig);
    mocks.testAdzunaConfig.mockResolvedValue({
      ok: false,
      message: 'Adzuna returned 401 Unauthorized.',
      sampleCount: 0,
    } satisfies AdzunaTestResult);

    renderSources([{ source: 'linkedin', status: 'ok', fetched: 5, ingestedNew: 1, updated: 0 }]);

    const hint = await screen.findByText('App ID: ad…42');
    const card = hint.closest('[data-source-fallback="adzuna"]') as HTMLElement;
    expect(card).toBeTruthy();

    fireEvent.click(within(card).getByRole('button', { name: 'Configure' }));
    const panel = within(card).getByTestId('adzuna-config-panel');
    expect((within(panel).getByLabelText('App Key') as HTMLInputElement).value).toBe('');

    fireEvent.click(within(panel).getByRole('button', { name: 'Test connection' }));
    expect(await within(panel).findByRole('alert')).toHaveTextContent(
      'Adzuna returned 401 Unauthorized.',
    );

    fireEvent.click(within(panel).getByRole('button', { name: 'Close' }));
    expect(screen.queryByTestId('adzuna-config-panel')).toBeNull();
  });
});
