import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { SystemHealthPanel, formatBytes } from './system-health-panel';
import { UpdateModal } from '../../../components/update-modal';
import { UserGuideDrawer } from '../../../components/user-guide-drawer';
import { AppShell } from '../../../components/app-shell';
import type { SystemHealth } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  getSystemHealth: vi.fn(),
  listPlugins: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  api: {
    getSystemHealth: (...args: unknown[]) => mocks.getSystemHealth(...args),
    listPlugins: (...args: unknown[]) => mocks.listPlugins(...args),
  },
}));

const HEALTHY_FIXTURE: SystemHealth = {
  status: 'healthy',
  version: '1.2.3',
  timestamp: '2026-12-10T02:00:00Z',
  database: {
    status: 'ok',
    journalMode: 'WAL',
    integrity: 'ok',
  },
  plugins: {
    loaded: 7,
    enabled: 6,
  },
  search: {
    status: 'ok',
    healthySources: 12,
    totalSources: 17,
  },
  vault: {
    status: 'ok',
    backend: 'dpapi-keyring',
  },
  storage: {
    backend: 'local-fs',
    artifactCount: 14,
    totalBytes: 2_621_440,
  },
};

function renderWithQuery(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe('Phase 11.2 — SystemHealthPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getSystemHealth.mockResolvedValue(HEALTHY_FIXTURE);
  });

  it('formats byte sizes cleanly', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(1536)).toBe('1.5 KB');
    expect(formatBytes(2_621_440)).toBe('2.5 MB');
  });

  it('renders all system health diagnostics, refreshes on click, and opens UpdateModal', async () => {
    renderWithQuery(<SystemHealthPanel />);

    expect(await screen.findByText('v1.2.3')).toBeTruthy();
    expect(screen.getAllByText('Healthy').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('Fast local mode')).toBeTruthy();
    expect(screen.getByText('6 / 7 enabled')).toBeTruthy();
    expect(screen.getByText('12 / 17')).toBeTruthy();
    expect(screen.getByText('dpapi-keyring')).toBeTruthy();
    expect(screen.getByText('local-fs')).toBeTruthy();
    expect(screen.getByText('14')).toBeTruthy();
    expect(screen.getAllByText('2.5 MB').length).toBeGreaterThanOrEqual(1);

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(mocks.getSystemHealth).toHaveBeenCalledTimes(2));

    fireEvent.click(screen.getByRole('button', { name: 'Check for updates' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toBeTruthy();
    expect(within(dialog).getByText('v1.2.3')).toBeTruthy();
  });

  it('renders degraded status and vault unavailable states accurately', async () => {
    mocks.getSystemHealth.mockResolvedValueOnce({
      ...HEALTHY_FIXTURE,
      status: 'degraded',
      search: { status: 'degraded', healthySources: 2, totalSources: 17 },
      vault: { status: 'unavailable', backend: 'none' },
    });

    renderWithQuery(<SystemHealthPanel />);

    expect((await screen.findAllByText('Degraded')).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('Unavailable')).toBeTruthy();
    expect(screen.getByText('2 / 17')).toBeTruthy();
  });

  it('shows an error banner with retry when health fetch fails', async () => {
    mocks.getSystemHealth.mockRejectedValueOnce(new Error('offline'));

    renderWithQuery(<SystemHealthPanel />);

    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText('Could not load system health diagnostics.')).toBeTruthy();

    mocks.getSystemHealth.mockResolvedValueOnce(HEALTHY_FIXTURE);
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('Fast local mode')).toBeTruthy();
  });
});

describe('Phase 11.2 — UpdateModal', () => {
  afterEach(() => {
    delete (window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__;
  });

  it('shows default version and web up-to-date message, and closes on Escape or Close button', () => {
    const onClose = vi.fn();
    render(<UpdateModal open onClose={onClose} />);

    const dialog = screen.getByRole('dialog');
    expect(dialog.getAttribute('aria-modal')).toBe('true');
    expect(within(dialog).getByText('v1.0.0')).toBeTruthy();
    expect(within(dialog).getByText('Web')).toBeTruthy();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Check for updates' }));
    expect(
      within(dialog).getByText(
        'You are running a self-hosted local web build. Check the project releases page for new versions.',
      ),
    ).toBeTruthy();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('detects Desktop platform when __TAURI_INTERNALS__ is present and handles update check safely', async () => {
    const invoke = vi.fn().mockResolvedValue({ available: true, version: '1.3.0' });
    (window as unknown as { __TAURI_INTERNALS__?: { invoke: typeof invoke } }).__TAURI_INTERNALS__ = {
      invoke,
    };

    const onClose = vi.fn();
    render(<UpdateModal open onClose={onClose} currentVersion="1.2.0" />);

    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('Desktop')).toBeTruthy();
    expect(within(dialog).getByText('v1.2.0')).toBeTruthy();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Check for updates' }));
    expect(await within(dialog).findByText('CIOS v1.3.0 is available to install.')).toBeTruthy();
    expect(invoke).toHaveBeenCalledWith('check_for_update');
  });

  it('says updates are disabled on Desktop when the updater check throws, instead of claiming up to date', async () => {
    const invoke = vi.fn().mockRejectedValue(new Error('updater disabled'));
    (window as unknown as { __TAURI_INTERNALS__?: { invoke: typeof invoke } }).__TAURI_INTERNALS__ = {
      invoke,
    };

    render(<UpdateModal open onClose={vi.fn()} currentVersion="1.2.0" />);

    fireEvent.click(screen.getByRole('button', { name: 'Check for updates' }));
    expect(
      await screen.findByText(
        'Automatic updates are disabled in this local build. Check the project releases page to upgrade.',
      ),
    ).toBeTruthy();
    expect(screen.queryByText('You are up to date on CIOS Desktop v1.2.0.')).toBeNull();
  });

  it('reports up to date on Desktop when the updater resolves available: false', async () => {
    const invoke = vi.fn().mockResolvedValue({ available: false });
    (window as unknown as { __TAURI_INTERNALS__?: { invoke: typeof invoke } }).__TAURI_INTERNALS__ = {
      invoke,
    };

    render(<UpdateModal open onClose={vi.fn()} currentVersion="1.2.0" />);

    fireEvent.click(screen.getByRole('button', { name: 'Check for updates' }));
    expect(await screen.findByText('You are up to date on CIOS Desktop v1.2.0.')).toBeTruthy();
  });

  it('says updates are disabled on Desktop when no updater bridge exists', async () => {
    (window as unknown as { __TAURI_INTERNALS__?: Record<string, unknown> }).__TAURI_INTERNALS__ = {};

    render(<UpdateModal open onClose={vi.fn()} currentVersion="1.2.0" />);

    expect(screen.getByText('Desktop')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Check for updates' }));
    expect(
      await screen.findByText(
        'Automatic updates are disabled in this local build. Check the project releases page to upgrade.',
      ),
    ).toBeTruthy();
  });

  it('ignores stale desktop check completion if modal closes mid-invoke', async () => {
    let resolveInvoke!: (v: { available: boolean; version: string }) => void;
    const invoke = vi.fn().mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveInvoke = resolve;
        }),
    );
    (window as unknown as { __TAURI_INTERNALS__?: { invoke: typeof invoke } }).__TAURI_INTERNALS__ = {
      invoke,
    };

    const { rerender } = render(<UpdateModal open onClose={vi.fn()} currentVersion="1.2.0" />);

    fireEvent.click(screen.getByRole('button', { name: 'Check for updates' }));
    expect(screen.getByRole('button', { name: 'Checking…' })).toBeDisabled();

    rerender(<UpdateModal open={false} onClose={vi.fn()} currentVersion="1.2.0" />);
    resolveInvoke({ available: true, version: '9.9.9' });
    await Promise.resolve();

    rerender(<UpdateModal open onClose={vi.fn()} currentVersion="1.2.0" />);
    expect(screen.queryByText('CIOS v9.9.9 is available to install.')).toBeNull();
    expect(screen.getByRole('button', { name: 'Check for updates' })).not.toBeDisabled();
  });
});

describe('Phase 11.2 — UserGuideDrawer & AppShell trigger', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.listPlugins.mockResolvedValue([]);
  });

  it('renders all 8 quickstart sections, expands/collapses and filters interactively, and closes on button and Escape', () => {
    const onClose = vi.fn();
    render(<UserGuideDrawer open onClose={onClose} />);

    const dialog = screen.getByRole('dialog');
    expect(dialog.getAttribute('aria-modal')).toBe('true');
    expect(within(dialog).getByText('CIOS Quickstart Guide')).toBeTruthy();

    const headings = [
      'Getting Started & Resume Auto-Fill',
      'Full-App AI Assistant',
      'Job Search, Matching & Sources',
      'Resume & Cover Letter Studio',
      'Interactive Browser Apply & Take Over',
      'Applications CRM, Interview Prep & Skills',
      'Private Mobile Access (Tailscale + 60s QR)',
      'Remote Channels, Rules, Themes & Privacy',
    ];
    for (const heading of headings) {
      expect(within(dialog).getByText(heading)).toBeTruthy();
    }

    // Section 1 is expanded by default, and later sections start collapsed.
    const gettingStartedBtn = within(dialog).getByRole('button', { name: /Getting Started & Resume Auto-Fill/ });
    const mobileAccessBtn = within(dialog).getByRole('button', { name: /Private Mobile Access \(Tailscale \+ 60s QR\)/ });
    expect(gettingStartedBtn.getAttribute('aria-expanded')).toBe('true');
    expect(mobileAccessBtn.getAttribute('aria-expanded')).toBe('false');
    expect(within(dialog).getByText(/Ask Assistant to fill remaining/)).toBeTruthy();
    expect(within(dialog).queryByText(/60-second Quick-Pair QR/)).toBeNull();

    // Expanding Private Mobile Access reveals Tailscale + 60s QR details, and clicking again collapses it.
    fireEvent.click(mobileAccessBtn);
    expect(mobileAccessBtn.getAttribute('aria-expanded')).toBe('true');
    expect(within(dialog).getByText(/60-second Quick-Pair QR/)).toBeTruthy();

    fireEvent.click(mobileAccessBtn);
    expect(mobileAccessBtn.getAttribute('aria-expanded')).toBe('false');
    expect(within(dialog).queryByText(/60-second Quick-Pair QR/)).toBeNull();

    // Expand all / Collapse all toggles all 8 sections cleanly.
    fireEvent.click(within(dialog).getByRole('button', { name: 'Expand all' }));
    expect(within(dialog).getByText(/Open Bayt in browser/)).toBeTruthy();
    expect(within(dialog).getByText(/Hand back to agent/)).toBeTruthy();
    expect(within(dialog).getByText(/127\.0\.0\.1/)).toBeTruthy();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Collapse all' }));
    expect(within(dialog).queryByText(/Ask Assistant to fill remaining/)).toBeNull();
    expect(within(dialog).queryByText(/Hand back to agent/)).toBeNull();

    // Search filter narrows down topics and handles no matches gracefully.
    const searchInput = within(dialog).getByRole('searchbox', { name: 'Filter guide topics…' });
    fireEvent.change(searchInput, { target: { value: 'Shift+Enter' } });
    expect(within(dialog).getByText('Full-App AI Assistant')).toBeTruthy();
    expect(within(dialog).getByText(/Press Shift\+Enter for multi-line messages/)).toBeTruthy();
    expect(within(dialog).queryByText('Job Search, Matching & Sources')).toBeNull();

    fireEvent.change(searchInput, { target: { value: 'zzzz-no-match' } });
    expect(within(dialog).getByText('No guide topics match your search.')).toBeTruthy();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('opens UserGuideDrawer from the ? Help icon button in AppShell top bar', () => {
    localStorage.setItem('cios-install-token', 'test-token');
    render(
      <MemoryRouter>
        <AppShell />
      </MemoryRouter>,
    );

    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Open user guide' }));
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.getByText('CIOS Quickstart Guide')).toBeTruthy();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
