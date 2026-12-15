import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { SettingsLoader } from './settings-loader';
import { useAppStore } from '../store/app-store';
import i18n, { changeAppLanguage } from '../i18n';

vi.mock('../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    getSettings: vi.fn(),
  },
}));

import { api } from '../lib/api';

const SETTINGS = {
  mode: 'auto', autoCapPerDay: 5, autoAppliedToday: 1, autoStopped: true,
  minMatch: 60, salaryMin: 90000, salaryMustBeDisclosed: true,
  allowAutoApplyUndisclosedSalary: false, locations: ['Perth, WA'],
  jobTypes: ['full-time'], notificationPreferences: {},
} as const;

describe('SettingsLoader', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ settings: null, autoStopped: false, user: null, authChecked: false });
    // Authenticated by default: the loader is gated on session state (NEW-1),
    // mirroring the e2e fixtures' `cios-install-token` in localStorage.
    localStorage.setItem('cios-install-token', 'test-install-token');
  });

  afterEach(() => {
    localStorage.removeItem('cios-install-token');
    localStorage.removeItem('cios-language');
    changeAppLanguage('en');
    localStorage.removeItem('cios-language');
    useAppStore.setState({ settings: null, autoStopped: false, user: null, authChecked: false });
  });

  it('loads settings on app load so the apply mode survives a full page load', async () => {
    vi.mocked(api.getSettings).mockResolvedValue(SETTINGS as never);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><SettingsLoader /></QueryClientProvider>);
    await waitFor(() => expect(useAppStore.getState().settings?.mode).toBe('auto'));
    expect(useAppStore.getState().settings?.autoCapPerDay).toBe(5);
    expect(useAppStore.getState().autoStopped).toBe(true);
  });

  it('leaves the store untouched when settings cannot be fetched', async () => {
    vi.mocked(api.getSettings).mockRejectedValue(new Error('offline'));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><SettingsLoader /></QueryClientProvider>);
    await waitFor(() => expect(vi.mocked(api.getSettings)).toHaveBeenCalled());
    expect(useAppStore.getState().settings).toBeNull();
  });

  it('does not call the authenticated settings endpoint with no session (NEW-1: unauthenticated /login)', async () => {
    localStorage.removeItem('cios-install-token');
    localStorage.removeItem('cios-access-token');
    useAppStore.setState({ user: null, authChecked: true });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><SettingsLoader /></QueryClientProvider>);
    await waitFor(() => expect(qc.getQueryState(['settings'])?.status).toBe('pending'));
    expect(vi.mocked(api.getSettings)).not.toHaveBeenCalled();
    expect(useAppStore.getState().settings).toBeNull();
  });

  it('loads settings for a cookie-authenticated session backed by /auth/me state (no localStorage tokens)', async () => {
    localStorage.removeItem('cios-install-token');
    localStorage.removeItem('cios-access-token');
    useAppStore.setState({
      user: { id: 'u1', email: 'a@example.com', name: 'Ada', createdAt: '2026-12-01' },
      authChecked: true,
    });
    vi.mocked(api.getSettings).mockResolvedValue(SETTINGS as never);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><SettingsLoader /></QueryClientProvider>);
    await waitFor(() => expect(useAppStore.getState().settings?.mode).toBe('auto'));
    expect(vi.mocked(api.getSettings)).toHaveBeenCalledTimes(1);
  });

  it('syncs supported backend locale to i18n and sets document dir="rtl" for Arabic', async () => {
    vi.mocked(api.getSettings).mockResolvedValue({ ...SETTINGS, locale: 'ar-SA' } as never);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><SettingsLoader /></QueryClientProvider>);
    await waitFor(() => expect(document.documentElement.dir).toBe('rtl'));
    expect(document.documentElement.lang).toBe('ar');
    expect(i18n.language).toBe('ar');
  });
});
