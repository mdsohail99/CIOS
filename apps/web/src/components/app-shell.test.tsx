import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AppShell } from './app-shell';
import { RequireAuth } from '../App';
import { useAppStore } from '../store/app-store';
import { resetPluginEnabledCache } from '../plugins';
import type { Settings, User } from '../lib/types';

const mocks = vi.hoisted(() => ({
  listPlugins: vi.fn(),
  revokeRefreshToken: vi.fn(),
  getMe: vi.fn(),
  listProfiles: vi.fn(),
}));
vi.mock('../lib/api', () => ({
  api: {
    listPlugins: (...args: unknown[]) => mocks.listPlugins(...args),
    revokeRefreshToken: (...args: unknown[]) => mocks.revokeRefreshToken(...args),
    getMe: (...args: unknown[]) => mocks.getMe(...args),
    listProfiles: (...args: unknown[]) => mocks.listProfiles(...args),
  },
}));

const ALL_ENABLED = ['dashboard', 'jobs', 'applications', 'resume', 'interview', 'skills', 'settings', 'activity', 'agent']
  .map((pluginId) => ({ pluginId, enabled: true }));
// Default: every plugin on, so the pre-existing layout tests see the
// full nav exactly as before feature-flag gating landed.
mocks.listPlugins.mockResolvedValue(ALL_ENABLED);
// Default: no career profiles, which is what the shell rendered before the
// /profiles fetch was wired up (no profile switcher, no crash).
mocks.listProfiles.mockResolvedValue([]);

const SETTINGS_BASE: Settings = {
  mode: 'review', autoCapPerDay: 10, autoAppliedToday: 0, autoStopped: false,
  minMatch: null, salaryMin: null, salaryMustBeDisclosed: false,
  allowAutoApplyUndisclosedSalary: false, locations: [], jobTypes: [],
  notificationPreferences: {}, currency: 'USD', currencyOverride: null,
  locale: null, hoursPerWeek: 40,
};

function renderShell() {
  return render(<MemoryRouter><AppShell /></MemoryRouter>);
}

describe('AppShell layout — Option 1 Nordic Slate collapsible rail, 52px top bar & mobile nav', () => {
  beforeEach(() => {
    localStorage.clear();
    useAppStore.setState({ agentOpen: false, settings: null, theme: 'light', palette: 'nordic-slate' });
    // Authenticated: the plugin-enabled fetch is gated on session state (NEW-1).
    localStorage.setItem('cios-install-token', 'test-install-token');
  });

  it('uses distinct Tier 1 Flat Color icons for Jobs and Assistant, and keeps the skip link hidden until focus', () => {
    renderShell();
    const jobsLinks = screen.getAllByRole('link', { name: 'Jobs' });
    expect(jobsLinks.length).toBeGreaterThan(0);
    for (const jobsLink of jobsLinks) {
      const jobsIcon = jobsLink.querySelector('svg[data-icon="jobs"]');
      expect(jobsIcon).not.toBeNull();
      expect(jobsLink.querySelector('svg[data-icon="chat"]')).toBeNull();
    }
    const jobsIcon = jobsLinks[0].querySelector('svg[data-icon="jobs"]');
    // Two Assistant toggles exist (desktop 52px top bar + mobile slim header); both carry the chat/idea icon.
    const agentButtons = screen.getAllByRole('button', { name: /Assistant|Close Assistant/ });
    expect(agentButtons.length).toBe(2);
    for (const agentButton of agentButtons) {
      const chatIcon = agentButton.querySelector('svg[data-icon="chat"]');
      expect(chatIcon).not.toBeNull();
      expect(jobsIcon?.innerHTML).not.toBe(chatIcon?.innerHTML);
    }
    const skip = screen.getByRole('link', { name: 'Skip to main content' });
    expect(skip.classList.contains('skip-link')).toBe(true);
    expect(document.querySelector('header.app-header')).not.toBeNull();
  });

  it('desktop collapsible rail: 214px expanded <-> 64px collapsed persisted in localStorage, zero bulky theme/palette footer', () => {
    renderShell();
    const rail = document.querySelector('aside[aria-label="Sidebar"]');
    expect(rail).not.toBeNull();
    expect(rail?.classList.contains('w-[214px]')).toBe(true);
    expect(rail?.getAttribute('data-collapsed')).toBe('false');
    // Primary nav lives in the rail with all 8 tabs in preserved order.
    const nav = screen.getByRole('navigation', { name: 'Main navigation' });
    expect(rail?.contains(nav)).toBe(true);
    const railLinks = Array.from(nav.querySelectorAll('a')).map((a) => a.textContent?.trim());
    expect(railLinks).toEqual(['Dashboard', 'Jobs', 'Applications', 'Resume', 'Interview', 'Skills', 'Activity', 'Settings']);
    // No bulky 3-button Light|Dark|System bar or palette squares in sidebar footer.
    expect(rail?.textContent).not.toContain('Colour palette');
    expect(screen.queryByRole('button', { name: 'System' })).toBeNull();

    // Collapse toggle shrinks rail to w-16 (64px) and persists cios-sidebar-collapsed=1.
    const collapseBtn = screen.getByRole('button', { name: 'Collapse sidebar' });
    fireEvent.click(collapseBtn);
    expect(rail?.classList.contains('w-16')).toBe(true);
    expect(rail?.getAttribute('data-collapsed')).toBe('true');
    expect(localStorage.getItem('cios-sidebar-collapsed')).toBe('1');
    expect(screen.getByRole('button', { name: 'Expand sidebar' })).toBeTruthy();
  });

  it('desktop 52px global top bar + mobile slim header: compact theme icon, search, notifications & Assistant', () => {
    renderShell();
    const topBar = document.querySelector('header[aria-label="Global top bar"]');
    expect(topBar).not.toBeNull();
    expect(topBar?.classList.contains('h-[52px]')).toBe(true);
    expect(screen.getByLabelText('Search jobs, companies, skills')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Activity notifications' })).toBeTruthy();
    // Compact Sun/Moon theme toggle (one in desktop top bar, one in mobile slim header).
    expect(screen.getAllByRole('button', { name: /Switch to (dark|light) theme/ })).toHaveLength(2);
    const mobileHeader = document.querySelector('header.app-header');
    // Shell chrome collapses below the md (768px) breakpoint so 150%-DPI
    // Windows desktops keep the full sidebar instead of the phone layout.
    expect(mobileHeader?.classList.contains('md:hidden')).toBe(true);
    // No bulky 3-button theme bar in mobile header.
    expect(mobileHeader?.textContent).not.toContain('System');
  });

  it('mobile bottom nav: 5 clean tabs (Home, Jobs, Apps, Resume, More) with real overflow menu', () => {
    renderShell();
    const mobileNav = screen.getByRole('navigation', { name: 'Mobile navigation' });
    expect(mobileNav.classList.contains('md:hidden')).toBe(true);
    for (const label of ['Home', 'Jobs', 'Apps', 'Resume']) {
      expect(mobileNav.textContent).toContain(label);
    }
    const moreBtn = screen.getByRole('button', { name: 'More' });
    fireEvent.click(moreBtn);
    expect(mobileNav.textContent).toContain('Interview');
    expect(mobileNav.textContent).toContain('Settings');
    expect(mobileNav.textContent).toContain('Activity');
  });

  it('survives a non-array /api/v1/profiles response instead of white-screening', async () => {
    // A 200 HTML/JSON-object body (SPA fallback, proxy error page) must not
    // reach .find() and take the whole shell down.
    mocks.listProfiles.mockResolvedValueOnce({ notAnArray: true });
    renderShell();
    expect(await screen.findByRole('navigation', { name: 'Main navigation' })).toBeTruthy();
    expect(screen.getByRole('navigation', { name: 'Mobile navigation' })).toBeTruthy();
    expect(screen.queryByLabelText('Active profile')).toBeNull();
  });
});

describe('AppShell sidebar footer', () => {
  it('no longer carries the apply-mode status (it lives on Applications)', () => {
    localStorage.setItem('cios-install-token', 'test-install-token');
    useAppStore.setState({ agentOpen: false, settings: { ...SETTINGS_BASE, mode: 'review' } });
    renderShell();
    expect(screen.queryByRole('region', { name: 'Apply mode status' })).toBeNull();
    expect(screen.queryByRole('group', { name: 'Apply mode status' })).toBeNull();
  });
});

describe('AppShell plugin feature flags', () => {
  beforeEach(() => {
    resetPluginEnabledCache();
    useAppStore.setState({ agentOpen: false, settings: null });
    localStorage.setItem('cios-install-token', 'test-install-token');
    mocks.listPlugins.mockResolvedValue(ALL_ENABLED);
  });

  it('hides a disabled plugin from the desktop rail and the mobile nav', async () => {
    mocks.listPlugins.mockResolvedValue(
      ALL_ENABLED.map((p) => (p.pluginId === 'skills' ? { ...p, enabled: false } : p)),
    );
    renderShell();
    // The flags load asynchronously; Skills is present until they do.
    await waitFor(() => expect(screen.queryAllByRole('link', { name: 'Skills' })).toHaveLength(0));
    const nav = screen.getByRole('navigation', { name: 'Main navigation' });
    expect(nav.textContent).not.toContain('Skills');
    const mobileNav = screen.getByRole('navigation', { name: 'Mobile navigation' });
    expect(mobileNav.textContent).not.toContain('Skills');
    // Every other tab is untouched.
    for (const label of ['Dashboard', 'Jobs', 'Applications', 'Resume', 'Interview', 'Settings', 'Activity']) {
      expect(screen.getAllByRole('link', { name: label }).length).toBeGreaterThan(0);
    }
  });

  it('hides the Assistant buttons when the agent plugin is disabled', async () => {
    mocks.listPlugins.mockResolvedValue(
      ALL_ENABLED.map((p) => (p.pluginId === 'agent' ? { ...p, enabled: false } : p)),
    );
    renderShell();
    await waitFor(() => expect(screen.queryAllByRole('button', { name: /Assistant|Close Assistant/ })).toHaveLength(0));
    // The nav itself is unaffected by the agent flag (it has no nav entry).
    expect(screen.getAllByRole('link', { name: 'Skills' }).length).toBeGreaterThan(0);
  });
});

const SAMPLE_USER: User = {
  id: 'u1',
  email: 'ada@example.com',
  name: 'Ada',
  createdAt: '2026-12-01T00:00:00Z',
  role: 'owner',
};

describe('AppShell & RequireAuth — /auth/me cookie session', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    resetPluginEnabledCache();
    useAppStore.setState({ agentOpen: false, settings: null, user: null, authChecked: false, activeProfile: null });
    mocks.listPlugins.mockResolvedValue(ALL_ENABLED);
    mocks.revokeRefreshToken.mockResolvedValue(undefined);
    mocks.getMe.mockResolvedValue(SAMPLE_USER);
  });

  afterEach(() => {
    localStorage.clear();
    useAppStore.setState({ agentOpen: false, settings: null, user: null, authChecked: false, activeProfile: null });
  });

  it('AppShell renders Sign out for cookie session, calls /auth/revoke, clears state and cache, and navigates to /login', async () => {
    useAppStore.setState({ user: SAMPLE_USER, authChecked: true, settings: SETTINGS_BASE });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(['jobs'], [{ id: 'j1' }]);

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/']}>
          <Routes>
            <Route path="/" element={<AppShell />} />
            <Route path="/login" element={<p>Login Screen</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const signOutBtn = screen.getByRole('button', { name: 'Sign out' });
    fireEvent.click(signOutBtn);

    await waitFor(() => expect(mocks.revokeRefreshToken).toHaveBeenCalledWith());
    expect(await screen.findByText('Login Screen')).toBeTruthy();
    expect(useAppStore.getState().user).toBeNull();
    expect(useAppStore.getState().settings).toBeNull();
    expect(qc.getQueryData(['jobs'])).toBeUndefined();
    expect(localStorage.getItem('cios-access-token')).toBeNull();
    expect(localStorage.getItem('cios-refresh-token')).toBeNull();
  });

  it('RequireAuth restores cookie session via /auth/me without localStorage JWTs', async () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route path="/" element={<RequireAuth><p>Protected App</p></RequireAuth>} />
          <Route path="/login" element={<p>Login Screen</p>} />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.getByRole('status').textContent).toContain('Checking session');
    expect(await screen.findByText('Protected App')).toBeTruthy();
    expect(mocks.getMe).toHaveBeenCalledTimes(1);
    expect(useAppStore.getState().user).toEqual(SAMPLE_USER);
    expect(localStorage.getItem('cios-access-token')).toBeNull();
  });

  it('RequireAuth redirects to /login when /auth/me fails and no install token is present', async () => {
    mocks.getMe.mockRejectedValue(new Error('401'));
    render(
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route path="/" element={<RequireAuth><p>Protected App</p></RequireAuth>} />
          <Route path="/login" element={<p>Login Screen</p>} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText('Login Screen')).toBeTruthy();
    expect(useAppStore.getState().user).toBeNull();
    expect(useAppStore.getState().authChecked).toBe(true);
  });

  it('RequireAuth allows immediate render when cios-install-token is set (desktop fallback)', () => {
    localStorage.setItem('cios-install-token', 'desktop-install-token');
    render(
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route path="/" element={<RequireAuth><p>Protected App</p></RequireAuth>} />
          <Route path="/login" element={<p>Login Screen</p>} />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.getByText('Protected App')).toBeTruthy();
  });
});
