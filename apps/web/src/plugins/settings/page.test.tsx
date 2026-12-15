import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { SettingsPage, GMAIL_NOT_SET_UP_MESSAGE } from './page';
import { ApiError } from '../../lib/api';
import type { Provider, McpService } from '../../lib/types';

const PROVIDERS: Provider[] = [
  { id: 'openai', name: 'OpenAI', enabled: true, defaultModel: 'gpt-4o', costCapPerMonth: 50, hasApiKey: true, costThisMonth: 12.5, costCurrency: 'USD', costThisMonthUnavailable: false, costThisMonthAud: 12.5 },
  { id: 'anthropic', name: 'Anthropic', enabled: false, defaultModel: null, costCapPerMonth: null, hasApiKey: false, costThisMonth: null, costCurrency: 'USD', costThisMonthUnavailable: false, costThisMonthAud: null },
  { id: 'groq', name: 'Groq', enabled: false, defaultModel: null, costCapPerMonth: null, hasApiKey: false, costThisMonth: null, costCurrency: 'USD', costThisMonthUnavailable: false, costThisMonthAud: null },
];
const SERVICES: McpService[] = [
  { id: 'gmail', name: 'Gmail', description: 'Email search and sync into Applications', connected: true },
  { id: 'google-calendar', name: 'Google Calendar', description: 'Interview invites and reminders', connected: false },
];
const SETTINGS = {
  mode: 'review', autoCapPerDay: 10, autoAppliedToday: 0, autoStopped: false,
  minMatch: null, salaryMin: null, salaryMustBeDisclosed: false,
  allowAutoApplyUndisclosedSalary: false, locations: ['Perth, WA'],
  jobTypes: ['full-time'], notificationPreferences: {},
  currency: 'USD', currencyOverride: null, locale: null, hoursPerWeek: 40,
  blocklistedCompanies: [], blocklistedKeywords: [],
} as const;
// Live Job Search status (mirrors the real services/search/status.json shape):
// LinkedIn supplies most jobs; Bayt and Adzuna are disabled.
const SEARCH_STATUS = {
  sources: [
    { source: 'linkedin', status: 'ok', fetched: 70, ingestedNew: 0, updated: 0 },
    { source: 'remotive', status: 'ok', fetched: 15, ingestedNew: 0, updated: 0 },
    { source: 'greenhouse', status: 'ok', fetched: 6, ingestedNew: 0, updated: 0 },
    { source: 'ashby', status: 'ok', fetched: 0, ingestedNew: 0, updated: 0 },
    { source: 'bayt', status: 'disabled', fetched: 0, error: 'headed browser required', requiresHeadedBrowser: true },
    { source: 'adzuna', status: 'disabled', fetched: 0, error: 'Adzuna API credentials not configured' },
  ],
};

const mocks = vi.hoisted(() => ({
  getSettings: vi.fn(), getMe: vi.fn(), listPlugins: vi.fn(), listProviders: vi.fn(), listMcpServers: vi.fn(),
  listSavedSearches: vi.fn(), getSearchStatus: vi.fn(), discoverJobs: vi.fn(), searchJobs: vi.fn(), toggleProvider: vi.fn(), updateProviderSecurity: vi.fn(),
  getAdzunaConfig: vi.fn(), saveAdzunaConfig: vi.fn(), deleteAdzunaConfig: vi.fn(), testAdzunaConfig: vi.fn(),
  toggleMcpServer: vi.fn(), togglePlugin: vi.fn(), updateSettings: vi.fn(), updateMe: vi.fn(),
  exportMyData: vi.fn(), deleteAllMyData: vi.fn(),
  getGmailStatus: vi.fn(), getGmailConnectUrl: vi.fn(), disconnectGmail: vi.fn(),
  listEmailAccounts: vi.fn(), syncEmail: vi.fn(), getOutlookConnectUrl: vi.fn(), disconnectOutlook: vi.fn(),
  connectImapAccount: vi.fn(), testImapAccount: vi.fn(), deleteEmailAccount: vi.fn(),
  getAuthProvider: vi.fn(), setAuthProvider: vi.fn(), testAuthProvider: vi.fn(), revokeAuthProviderSecret: vi.fn(),
  getVoiceStatus: vi.fn(), listLearningProviders: vi.fn(), storeLearningProviderKey: vi.fn(), revokeLearningProviderKey: vi.fn(),
  deleteMyMcpServer: vi.fn(), revokeMyMcpServerKey: vi.fn(),
  listProfiles: vi.fn(), updateProfile: vi.fn(), activateProfile: vi.fn(),
  listQaMemories: vi.fn(), createQaMemory: vi.fn(), updateQaMemory: vi.fn(), deleteQaMemory: vi.fn(),
  listPlaybooks: vi.fn(), deletePlaybook: vi.fn(),
  getChannelStatus: vi.fn(), updateTelegramConfig: vi.fn(), deleteTelegramToken: vi.fn(), testTelegramChannel: vi.fn(),
  updateWhatsAppConfig: vi.fn(), pairWhatsApp: vi.fn(), getWhatsAppPairing: vi.fn(), disconnectWhatsApp: vi.fn(),
}));

// Sign-in provider (ADR-027): local by default, configured.
const AUTH_PROVIDER_LOCAL = {
  provider: 'local', source: 'default', status: 'configured',
  detail: 'Email and password sign-in on this install.',
  clerk: { issuer: '', jwksUrl: '', clientId: '', hasSecretKey: false },
  auth0: { domain: '', audience: '', jwksUrl: '', clientId: '', hasClientSecret: false },
  redirectUri: '', authorizeUrl: null,
};

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    getSettings: (...args: unknown[]) => mocks.getSettings(...args),
    getMe: (...args: unknown[]) => mocks.getMe(...args),
    listPlugins: (...args: unknown[]) => mocks.listPlugins(...args),
    listProviders: (...args: unknown[]) => mocks.listProviders(...args),
    listMcpServers: (...args: unknown[]) => mocks.listMcpServers(...args),
    listSavedSearches: (...args: unknown[]) => mocks.listSavedSearches(...args),
    getSearchStatus: (...args: unknown[]) => mocks.getSearchStatus(...args),
    discoverJobs: (...args: unknown[]) => mocks.discoverJobs(...args),
    searchJobs: (...args: unknown[]) => mocks.searchJobs(...args),
    getAdzunaConfig: (...args: unknown[]) => mocks.getAdzunaConfig(...args),
    saveAdzunaConfig: (...args: unknown[]) => mocks.saveAdzunaConfig(...args),
    deleteAdzunaConfig: (...args: unknown[]) => mocks.deleteAdzunaConfig(...args),
    testAdzunaConfig: (...args: unknown[]) => mocks.testAdzunaConfig(...args),
    toggleProvider: (...args: unknown[]) => mocks.toggleProvider(...args),
    updateProviderSecurity: (...args: unknown[]) => mocks.updateProviderSecurity(...args),
    toggleMcpServer: (...args: unknown[]) => mocks.toggleMcpServer(...args),
    togglePlugin: (...args: unknown[]) => mocks.togglePlugin(...args),
    updateSettings: (...args: unknown[]) => mocks.updateSettings(...args),
    updateMe: (...args: unknown[]) => mocks.updateMe(...args),
    exportMyData: (...args: unknown[]) => mocks.exportMyData(...args),
    deleteAllMyData: (...args: unknown[]) => mocks.deleteAllMyData(...args),
    getGmailStatus: (...args: unknown[]) => mocks.getGmailStatus(...args),
    getGmailConnectUrl: (...args: unknown[]) => mocks.getGmailConnectUrl(...args),
    disconnectGmail: (...args: unknown[]) => mocks.disconnectGmail(...args),
    listEmailAccounts: (...args: unknown[]) => mocks.listEmailAccounts(...args),
    syncEmail: (...args: unknown[]) => mocks.syncEmail(...args),
    getOutlookConnectUrl: (...args: unknown[]) => mocks.getOutlookConnectUrl(...args),
    disconnectOutlook: (...args: unknown[]) => mocks.disconnectOutlook(...args),
    connectImapAccount: (...args: unknown[]) => mocks.connectImapAccount(...args),
    testImapAccount: (...args: unknown[]) => mocks.testImapAccount(...args),
    deleteEmailAccount: (...args: unknown[]) => mocks.deleteEmailAccount(...args),
    getAuthProvider: (...args: unknown[]) => mocks.getAuthProvider(...args),
    setAuthProvider: (...args: unknown[]) => mocks.setAuthProvider(...args),
    testAuthProvider: (...args: unknown[]) => mocks.testAuthProvider(...args),
    revokeAuthProviderSecret: (...args: unknown[]) => mocks.revokeAuthProviderSecret(...args),
    getVoiceStatus: (...args: unknown[]) => mocks.getVoiceStatus(...args),
    listLearningProviders: (...args: unknown[]) => mocks.listLearningProviders(...args),
    storeLearningProviderKey: (...args: unknown[]) => mocks.storeLearningProviderKey(...args),
    revokeLearningProviderKey: (...args: unknown[]) => mocks.revokeLearningProviderKey(...args),
    deleteMyMcpServer: (...args: unknown[]) => mocks.deleteMyMcpServer(...args),
    revokeMyMcpServerKey: (...args: unknown[]) => mocks.revokeMyMcpServerKey(...args),
    listProfiles: (...args: unknown[]) => mocks.listProfiles(...args),
    updateProfile: (...args: unknown[]) => mocks.updateProfile(...args),
    activateProfile: (...args: unknown[]) => mocks.activateProfile(...args),
    listQaMemories: (...args: unknown[]) => mocks.listQaMemories(...args),
    createQaMemory: (...args: unknown[]) => mocks.createQaMemory(...args),
    updateQaMemory: (...args: unknown[]) => mocks.updateQaMemory(...args),
    deleteQaMemory: (...args: unknown[]) => mocks.deleteQaMemory(...args),
    listPlaybooks: (...args: unknown[]) => mocks.listPlaybooks(...args),
    deletePlaybook: (...args: unknown[]) => mocks.deletePlaybook(...args),
    getChannelStatus: (...args: unknown[]) => mocks.getChannelStatus(...args),
    updateTelegramConfig: (...args: unknown[]) => mocks.updateTelegramConfig(...args),
    deleteTelegramToken: (...args: unknown[]) => mocks.deleteTelegramToken(...args),
    testTelegramChannel: (...args: unknown[]) => mocks.testTelegramChannel(...args),
    updateWhatsAppConfig: (...args: unknown[]) => mocks.updateWhatsAppConfig(...args),
    pairWhatsApp: (...args: unknown[]) => mocks.pairWhatsApp(...args),
    getWhatsAppPairing: (...args: unknown[]) => mocks.getWhatsAppPairing(...args),
    disconnectWhatsApp: (...args: unknown[]) => mocks.disconnectWhatsApp(...args),
  },
  apiRequest: vi.fn(),
}));

function renderPage(path = '/settings/profile') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}><SettingsPage /></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('SettingsPage — navigable sections', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getSettings.mockResolvedValue(SETTINGS);
    mocks.getMe.mockResolvedValue({ id: 'u1', email: 'a@example.com', name: null, createdAt: '2026-01-01' });
    mocks.listPlugins.mockResolvedValue([
      { pluginId: 'jobs', enabled: true }, { pluginId: 'resume', enabled: true },
      { pluginId: 'applications', enabled: true }, { pluginId: 'interview', enabled: true },
      { pluginId: 'skills', enabled: true }, { pluginId: 'agent', enabled: true },
      { pluginId: 'channels', enabled: true },
    ]);
    mocks.listProviders.mockResolvedValue(PROVIDERS);
    mocks.listMcpServers.mockResolvedValue(SERVICES);
    mocks.listSavedSearches.mockResolvedValue([]);
    mocks.getSearchStatus.mockResolvedValue(SEARCH_STATUS);
    mocks.getAdzunaConfig.mockResolvedValue({
      configured: false, appIdHint: null, country: null, supportedCountries: ['us', 'gb', 'au', 'ca', 'de'],
    });
    mocks.saveAdzunaConfig.mockResolvedValue({
      configured: true, appIdHint: 'ad…89', country: 'au', supportedCountries: ['us', 'gb', 'au', 'ca', 'de'],
    });
    mocks.testAdzunaConfig.mockResolvedValue({
      ok: true, message: 'Adzuna connection succeeded (5 sample listings).', sampleCount: 5,
    });
    mocks.deleteAdzunaConfig.mockResolvedValue({
      configured: false, appIdHint: null, country: null, supportedCountries: ['us', 'gb', 'au', 'ca', 'de'],
    });
    // Jobs actually present in the database (mirrors the real DB: LinkedIn
    // and Greenhouse jobs) — the Sources section counts these as supplied.
    mocks.searchJobs.mockResolvedValue({
      items: [{ id: 'j1', source: 'linkedin' }, { id: 'j2', source: 'greenhouse' }],
      pagination: { nextCursor: null, hasMore: false }, total: 2,
    });
    mocks.toggleProvider.mockImplementation(async (_id: string, enabled: boolean) => ({ ...PROVIDERS[0], enabled }));
    mocks.updateProviderSecurity.mockImplementation(async () => ({ ...PROVIDERS[2], enabled: true }));
    mocks.toggleMcpServer.mockImplementation(async (id: string, connected: boolean) => ({ ...SERVICES[0], id, connected }));
    mocks.updateSettings.mockImplementation(async (input: unknown) => ({ ...SETTINGS, ...(input as object) }));
    mocks.updateMe.mockImplementation(async (name: string) => ({ id: 'u1', email: 'a@example.com', name, createdAt: '2026-01-01' }));
    mocks.getGmailStatus.mockResolvedValue({ connected: false, syncIntervalMinutes: 15 });
    mocks.getGmailConnectUrl.mockResolvedValue({ authUrl: 'https://accounts.google.com/o/oauth2/auth?client_id=x' });
    mocks.disconnectGmail.mockResolvedValue({ connected: false });
    mocks.listEmailAccounts.mockResolvedValue({ items: [] });
    mocks.syncEmail.mockResolvedValue({ syncedAt: '2026-12-06T00:00:00Z', emailsProcessed: 0, updatesProposed: 0, updatesAwaitingConfirmation: 0, calendarEventsCreated: 0, calendarInvitesUnparsed: 0 });
    mocks.getOutlookConnectUrl.mockResolvedValue({ authUrl: 'https://login.microsoftonline.com/common/oauth2/v2.0/authorize?client_id=x' });
    mocks.disconnectOutlook.mockResolvedValue({ disconnected: 1 });
    mocks.connectImapAccount.mockResolvedValue({ id: 'acc-1', provider: 'imap', email: 'me@fastmail.com', status: 'connected', enabled: true, isConnected: true, needsReconnect: false, lastSynced: null });
    mocks.testImapAccount.mockResolvedValue({ ok: true, status: 'connected', error: null });
    mocks.deleteEmailAccount.mockResolvedValue({ deleted: true });
    mocks.listQaMemories.mockResolvedValue([]);
    mocks.listPlaybooks.mockResolvedValue([]);
    mocks.getAuthProvider.mockResolvedValue(AUTH_PROVIDER_LOCAL);
    mocks.setAuthProvider.mockImplementation(async (input: unknown) => ({ ...AUTH_PROVIDER_LOCAL, ...(input as object), status: 'configured', detail: 'Saved.' }));
    mocks.testAuthProvider.mockResolvedValue({ ...AUTH_PROVIDER_LOCAL, provider: 'clerk', status: 'configured', detail: 'Reached the provider.', jwksKeys: 2 });
    // Secret removal (F6): the mocks resolve with the post-removal state.
    mocks.revokeAuthProviderSecret.mockImplementation(async (provider: string) => ({
      ...AUTH_PROVIDER_LOCAL, provider, status: 'configured', detail: 'Saved.',
      clerk: { issuer: '', jwksUrl: '', clientId: '', hasSecretKey: false },
      auth0: { domain: '', audience: '', jwksUrl: '', clientId: '', hasClientSecret: false },
    }));
    mocks.getVoiceStatus.mockResolvedValue(null);
    mocks.listLearningProviders.mockResolvedValue([]);
    mocks.revokeLearningProviderKey.mockImplementation(async (providerId: string) => ({
      id: providerId, name: 'Udemy', requiresKey: true, authDescription: '', enabled: false, hasApiKey: false,
    }));
    mocks.revokeMyMcpServerKey.mockImplementation(async (serverId: string) => ({ serverId, hasApiKey: false }));
    mocks.listProfiles.mockResolvedValue([]);
    mocks.getChannelStatus.mockResolvedValue({
      defaultChannel: 'auto',
      telegram: {
        channel: 'telegram', state: 'not_configured', configured: false,
        hasToken: false, allowedUserId: null, chatId: null, allowlistConfigured: false,
      },
      whatsapp: {
        channel: 'whatsapp', adapter: 'playwright', state: 'not_configured', configured: false,
        allowedJid: null, allowlistConfigured: false, pairingSupported: true, hasCloudToken: false, phoneNumberId: null,
      },
    });
    mocks.getWhatsAppPairing.mockResolvedValue({ state: 'not_configured', adapter: 'playwright', detail: null });
    mocks.updateTelegramConfig.mockResolvedValue({});
    mocks.deleteTelegramToken.mockResolvedValue({});
    mocks.testTelegramChannel.mockResolvedValue({ ok: true });
    mocks.updateWhatsAppConfig.mockResolvedValue({});
    mocks.pairWhatsApp.mockResolvedValue({ ok: true, state: 'pairing', adapter: 'playwright', browserRunId: 'run-1' });
    mocks.disconnectWhatsApp.mockResolvedValue({ ok: true });
  });

  it('has the nine section nav links, shows only the active section, and marks it current', async () => {
    renderPage('/settings/profile');
    await screen.findByRole('heading', { name: 'Profile' });
    const nav = screen.getByRole('navigation', { name: 'Settings sections' });
    for (const label of ['Profile', 'Sign-in', 'Automation', 'Providers', 'Sources', 'Email', 'Channels', 'Privacy', 'Appearance']) {
      expect(nav.querySelector(`a[href="/settings/${label.toLowerCase()}"]`)).toBeTruthy();
    }
    expect(screen.getByRole('link', { name: 'Profile' }).getAttribute('aria-current')).toBe('page');
    // Only the Profile section's controls are rendered — no stacked dump.
    expect(screen.queryByRole('heading', { name: 'Apply modes & cap' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Providers' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Gmail' })).toBeNull();
    // Navigating switches the section (URL reflects it).
    fireEvent.click(screen.getByRole('link', { name: 'Automation' }));
    expect(await screen.findByRole('heading', { name: 'Apply modes & cap' })).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Profile' })).toBeNull();
    expect(screen.getByRole('link', { name: 'Automation' }).getAttribute('aria-current')).toBe('page');
  });

  it('redirects an unknown section to Profile', async () => {
    renderPage('/settings/bogus');
    expect(await screen.findByRole('heading', { name: 'Profile' })).toBeTruthy();
  });

  it('profile save persists name + blocklist and shows a visible Saved confirmation', async () => {
    mocks.getMe.mockResolvedValueOnce({ id: 'u1', email: 'a@example.com', name: 'Ada Lovelace', createdAt: '2026-01-01' });
    mocks.getSettings.mockResolvedValue({ ...SETTINGS, blocklistedCompanies: ['Acme Pty Ltd'], blocklistedKeywords: ['crypto'] });
    renderPage();
    expect(await screen.findByDisplayValue('Ada Lovelace')).toBeTruthy();
    expect(await screen.findByDisplayValue('Acme Pty Ltd')).toBeTruthy();
    expect(screen.getByDisplayValue('crypto')).toBeTruthy();
    // Save is disabled until something changes — no silent no-op save.
    expect(screen.getByRole('button', { name: 'Save profile' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Blocklisted companies (comma separated)'), { target: { value: 'Acme Pty Ltd, Beta Ltd' } });
    fireEvent.change(screen.getByLabelText('Your name'), { target: { value: 'Ada Byron' } });
    expect(screen.getByText('You have unsaved changes.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
    await waitFor(() => expect(mocks.updateSettings).toHaveBeenCalledWith(expect.objectContaining({
      blocklistedCompanies: ['Acme Pty Ltd', 'Beta Ltd'],
      blocklistedKeywords: ['crypto'],
    })));
    expect(mocks.updateMe).toHaveBeenCalledWith('Ada Byron');
    await waitFor(() => expect(screen.getByText('Saved')).toBeTruthy());
    expect(screen.getByText('Profile saved.')).toBeTruthy();
  });

  it('timezone field defaults to blank (UTC) and is saved with the profile', async () => {
    renderPage();
    const tz = await screen.findByLabelText('Timezone');
    expect((tz as HTMLInputElement).value).toBe('');
    expect(screen.getByText(/Leave blank for UTC/)).toBeTruthy();
    fireEvent.change(tz, { target: { value: 'Australia/Sydney' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
    await waitFor(() => expect(mocks.updateSettings).toHaveBeenCalledWith(
      expect.objectContaining({ timezone: 'Australia/Sydney' })));
  });

  it('timezone from the server pre-fills the field and the automation label', async () => {
    mocks.getSettings.mockResolvedValue({ ...SETTINGS, timezone: 'Australia/Sydney', mode: 'auto', autoAppliedToday: 2 });
    renderPage();
    // Wait for the server value to land in the field, not just the input to mount.
    expect(await screen.findByDisplayValue('Australia/Sydney')).toBeTruthy();
    fireEvent.click(screen.getByRole('link', { name: 'Automation' }));
    expect(await screen.findByText(/Prepared today: 2 \/ 10 \(Australia\/Sydney day\)\./)).toBeTruthy();
  });

  it('automation label says UTC day when no timezone is set', async () => {
    renderPage('/settings/automation');
    await screen.findByRole('heading', { name: 'Apply modes & cap' });
    expect(screen.getByText(/Prepared today: 0 \/ 10 \(UTC day\)\./)).toBeTruthy();
  });

  it('currency, locale and hours-per-week fields pre-fill from settings and save with the profile', async () => {
    renderPage();
    // Effective currency from settings labels the minimum-salary field.
    expect(await screen.findByLabelText('Minimum salary (USD)')).toBeTruthy();
    const currency = screen.getByLabelText('Currency') as HTMLInputElement;
    const locale = screen.getByLabelText('Locale') as HTMLInputElement;
    const hours = screen.getByLabelText('Hours per week') as HTMLInputElement;
    expect(currency.value).toBe('');
    expect(locale.value).toBe('');
    expect(hours.value).toBe('40');
    fireEvent.change(currency, { target: { value: 'EUR' } });
    fireEvent.change(locale, { target: { value: 'de-DE' } });
    fireEvent.change(hours, { target: { value: '38' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
    await waitFor(() => expect(mocks.updateSettings).toHaveBeenCalledWith(
      expect.objectContaining({ currencyOverride: 'EUR', locale: 'de-DE', hoursPerWeek: 38 })));
  });

  it('profile reset restores the saved values instead of saving the edits', async () => {
    renderPage();
    expect(await screen.findByDisplayValue('Perth, WA')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Locations (comma separated)'), { target: { value: 'Sydney, NSW' } });
    fireEvent.click(screen.getByRole('button', { name: 'Reset to saved values' }));
    expect(screen.getByDisplayValue('Perth, WA')).toBeTruthy();
    expect(mocks.updateSettings).not.toHaveBeenCalled();
  });

  it('Profile Q&A defaults default EEO to Prefer not to say, save via PATCH /profiles/{id}, and reload cleanly when switching profile', async () => {
    const profileA = {
      id: 'prof-a', userId: 'u1', name: 'Backend Track', isActive: true,
      locations: ['Berlin'], remotePreference: 'remote', jobTypes: ['full-time'],
      industries: ['Software'], roles: ['Backend Engineer'],
      salaryMin: 100000, minMatch: 70, salaryMustBeDisclosed: false, allowAutoApplyUndisclosedSalary: false,
      experienceYears: 5, blocklistedCompanies: [], blocklistedKeywords: [],
      workAuthorization: 'Citizen', requiresSponsorship: false, noticePeriod: '2 weeks', willingToRelocate: true,
      phone: '+49 170 000000', linkedinUrl: 'https://www.linkedin.com/in/ada', portfolioUrl: 'https://github.com/ada',
      eeoDefaults: null,
      hasMasterResume: true, masterResumeId: 'r1', masterResumeVersion: 1, masterResumeApproved: true,
      createdAt: null, updatedAt: null,
    };
    const profileB = {
      ...profileA,
      id: 'prof-b', name: 'ML Track', isActive: false,
      workAuthorization: 'Work Visa', requiresSponsorship: true, noticePeriod: '1 month', willingToRelocate: false,
      phone: '+1 415 555 0199', linkedinUrl: 'https://www.linkedin.com/in/ada-ml', portfolioUrl: 'https://ada.dev',
      eeoDefaults: { gender: 'Female', veteranStatus: 'Not a veteran' },
    };

    let currentProfiles = [profileA, profileB];
    mocks.listProfiles.mockImplementation(async () => currentProfiles);
    mocks.updateProfile.mockImplementation(async (id: string, patch: Record<string, unknown>) => {
      currentProfiles = currentProfiles.map((p) => (p.id === id ? { ...p, ...patch } : p));
      return currentProfiles.find((p) => p.id === id);
    });
    mocks.activateProfile.mockImplementation(async (id: string) => {
      currentProfiles = currentProfiles.map((p) => ({ ...p, isActive: p.id === id }));
      return currentProfiles.find((p) => p.id === id);
    });

    renderPage('/settings/profile');

    expect(await screen.findByDisplayValue('Citizen')).toBeTruthy();
    expect((screen.getByLabelText('Requires visa sponsorship') as HTMLSelectElement).value).toBe('false');
    expect((screen.getByLabelText('Notice period') as HTMLInputElement).value).toBe('2 weeks');
    expect((screen.getByLabelText('Willing to relocate') as HTMLSelectElement).value).toBe('true');
    expect((screen.getByLabelText('Phone') as HTMLInputElement).value).toBe('+49 170 000000');
    // Voluntary EEO defaults start empty ("Prefer not to say") — never pre-selected.
    expect((screen.getByLabelText('Gender') as HTMLSelectElement).value).toBe('');
    expect((screen.getByLabelText('Race / ethnicity') as HTMLSelectElement).value).toBe('');
    expect((screen.getByLabelText('Veteran status') as HTMLSelectElement).value).toBe('');
    expect((screen.getByLabelText('Disability status') as HTMLSelectElement).value).toBe('');

    fireEvent.change(screen.getByLabelText('Notice period'), { target: { value: 'Immediate' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));

    await waitFor(() =>
      expect(mocks.updateProfile).toHaveBeenCalledWith(
        'prof-a',
        expect.objectContaining({
          workAuthorization: 'Citizen',
          requiresSponsorship: false,
          noticePeriod: 'Immediate',
          willingToRelocate: true,
          phone: '+49 170 000000',
          linkedinUrl: 'https://www.linkedin.com/in/ada',
          portfolioUrl: 'https://github.com/ada',
          eeoDefaults: null,
        }),
      ),
    );

    // Switch to Profile B -> Q&A fields reload from Profile B without stale dirty edits.
    fireEvent.click(screen.getByRole('button', { name: 'Switch' }));
    await waitFor(() => expect(mocks.activateProfile).toHaveBeenCalledWith('prof-b'));
    expect(await screen.findByDisplayValue('Work Visa')).toBeTruthy();
    expect((screen.getByLabelText('Requires visa sponsorship') as HTMLSelectElement).value).toBe('true');
    expect((screen.getByLabelText('Notice period') as HTMLInputElement).value).toBe('1 month');
    expect((screen.getByLabelText('Willing to relocate') as HTMLSelectElement).value).toBe('false');
    expect((screen.getByLabelText('Gender') as HTMLSelectElement).value).toBe('Female');
    expect((screen.getByLabelText('Veteran status') as HTMLSelectElement).value).toBe('Not a veteran');
  });

  it('automation save persists mode + cap and shows Saved; profile save does not touch mode', async () => {
    renderPage('/settings/automation');
    await screen.findByRole('heading', { name: 'Apply modes & cap' });
    // Native .click(): jsdom runs no activation behaviour for a synthetic
    // fireEvent.click on a radio, so the controlled input never changes.
    (screen.getByLabelText('auto', { selector: 'input' }) as HTMLInputElement).click();
    fireEvent.change(screen.getByLabelText(/Applications prepared per day/), { target: { value: '5' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save automation' }));
    await waitFor(() => expect(mocks.updateSettings).toHaveBeenCalledWith(expect.objectContaining({
      mode: 'auto', autoCapPerDay: 5,
    })));
    await waitFor(() => expect(screen.getByText('Saved')).toBeTruthy());
    // One canonical mode line, once.
    expect(screen.getAllByText('Review: you review and submit every application. Hybrid/Auto: CIOS submits rule-matching applications itself; the rest wait for your review.')).toHaveLength(1);
    // No Real submission section: the flag was removed by owner decision
    // 2026-12-01 (ADR-026); submission is decided by mode and approvals.
    expect(screen.queryByRole('heading', { name: /Real submission/ })).toBeNull();
    expect(screen.queryByText(/restart the server/i)).toBeNull();
  });

  it('shows connected providers as compact rows, one vault note, and a searchable 14-provider AI combobox dropdown', async () => {
    renderPage('/settings/providers');
    // Connected row: name, model, cost this month, Disconnect/Manage.
    expect(await screen.findByText((_c, el) => el?.tagName === 'SPAN' && el?.textContent === 'gpt-4o · API key stored · Cost this month: 12.50 USD')).toBeTruthy();
    // Vault note appears exactly once on the whole page (Providers section).
    expect(screen.getAllByText('API keys are stored in the secure vault and never shown in the app.')).toHaveLength(1);
    // Searchable AI Provider Combobox covers all 14 catalog providers with Tier 2 official SVGs.
    const combo = screen.getByRole('combobox', { name: 'Add or configure AI provider' });
    fireEvent.focus(combo);
    const listbox = document.getElementById('provider-options');
    expect(listbox?.getAttribute('role')).toBe('listbox');
    expect(listbox?.querySelectorAll('[role="option"]')).toHaveLength(14);
    expect(listbox?.querySelector('[data-brand-logo="openai"] svg')).not.toBeNull();
    // Typing filters the combobox options cleanly.
    fireEvent.change(combo, { target: { value: 'groq' } });
    expect(screen.getByRole('option', { name: /Groq/ })).toBeTruthy();
    expect(screen.queryByRole('option', { name: /Anthropic/ })).toBeNull();
  });

  it('shows an honest message when provider spend could not be converted (rates unavailable)', async () => {
    mocks.listProviders.mockResolvedValue([
      { ...PROVIDERS[0], costThisMonth: null, costCurrency: 'EUR', costThisMonthUnavailable: true, costThisMonthAud: null },
    ]);
    renderPage('/settings/providers');
    expect(await screen.findByText((_c, el) => el?.tagName === 'SPAN' && el?.textContent === 'gpt-4o · API key stored · Cost this month: Unavailable — exchange rates could not be fetched')).toBeTruthy();
  });

  it('selecting a provider opens only that entry’s compact connect form and the cost cap persists', async () => {
    renderPage('/settings/providers');
    await screen.findByText('OpenAI');
    const combo = screen.getByRole('combobox', { name: 'Add or configure AI provider' });
    fireEvent.focus(combo);
    fireEvent.change(combo, { target: { value: 'groq' } });
    fireEvent.click(screen.getByRole('option', { name: /Groq/ }));
    expect(screen.getByRole('heading', { name: 'Connect Groq' })).toBeTruthy();
    expect(screen.getByLabelText('Model')).toBeTruthy();
    expect(screen.getByLabelText('Cost cap (USD/month)')).toBeTruthy();
    expect(screen.getByLabelText('Allow this provider to use my resume for tailoring')).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Connect Anthropic' })).toBeNull();
    fireEvent.change(screen.getByLabelText('Reasoning effort'), { target: { value: 'none' } });
    fireEvent.change(screen.getByLabelText('Cost cap (USD/month)'), { target: { value: '25' } });
    fireEvent.click(screen.getByRole('button', { name: 'Connect Groq' }));
    await waitFor(() => expect(mocks.updateProviderSecurity).toHaveBeenCalledWith(
      'groq', expect.objectContaining({ enabled: true, costCapPerMonth: 25, reasoningEffort: 'none' }),
    ));
  });

  it('disconnecting a provider requires confirmation; cancelling disconnects nothing', async () => {
    renderPage('/settings/providers');
    // Wait for the connected row, not just the name: while providers are
    // loading, "OpenAI" already appears as an Add-provider option.
    await screen.findByRole('button', { name: 'Disconnect' });
    const disconnects = screen.getAllByRole('button', { name: 'Disconnect' });
    fireEvent.click(disconnects[0]);
    expect(screen.getByRole('alertdialog')).toBeTruthy();
    expect(screen.getByText(/will stop being used for tailoring/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(mocks.toggleProvider).not.toHaveBeenCalled();
    expect(screen.queryByRole('alertdialog')).toBeNull();
    fireEvent.click(screen.getAllByRole('button', { name: 'Disconnect' })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Disconnect OpenAI' }));
    await waitFor(() => expect(mocks.toggleProvider).toHaveBeenCalledWith('openai', false));
  });

  it('sources section lists only sources that actually supplied jobs, most-fetched first, and names disabled ones only in the note', async () => {
    renderPage('/settings/sources');
    await screen.findByRole('heading', { name: 'Sources' });
    // Per-source counts from the jobs actually in the database, never
    // hardcoded. The latest run ingested zero new jobs everywhere, so
    // only LinkedIn and Greenhouse count — via jobs present in the
    // database. Remotive fetched 15 but ingested none and has no jobs
    // here, so it is not named as a source jobs came from.
    const summary = await screen.findByText(/Jobs came from Greenhouse \(1 job\) and LinkedIn \(1 job\)\./);
    expect(summary).toBeTruthy();
    expect(screen.getByText(/The latest fetch added 0 new jobs\./)).toBeTruthy();
    expect(summary.textContent).not.toMatch(/Remotive/);
    // Disabled sources are named only in the explanatory note, never as
    // sources jobs come from.
    expect(screen.getByText(/Bayt and Adzuna are not enabled\./)).toBeTruthy();
    expect(screen.queryByText(/Browser Automation only visits these sources/)).toBeNull();
    expect(screen.queryByLabelText('Browser allowlist (comma separated)')).toBeNull();
  });

  it('renders all 17 search plugin health cards with Tier 2 LinkedIn logo, honest badges, breaker/block pills, and per-source Test source trigger', async () => {
    let resolveTest!: (v: unknown) => void;
    mocks.discoverJobs.mockImplementation(() => new Promise((resolve) => { resolveTest = resolve; }));
    const seventeenPlugins = [
      { source: 'linkedin', status: 'ok', fetched: 70, ingestedNew: 5, updated: 1, breaker: 'CLOSED', lastSuccessAt: '2026-12-03T10:00:00Z' },
      { source: 'greenhouse', status: 'ok', fetched: 12, ingestedNew: 2, updated: 0, breaker: 'CLOSED', lastSuccessAt: '2026-12-03T09:30:00Z' },
      { source: 'lever', status: 'never-run', fetched: 0, ingestedNew: 0, updated: 0 },
      { source: 'ashby', status: 'ok', fetched: 4, ingestedNew: 1, updated: 0, breaker: 'CLOSED' },
      { source: 'smartrecruiters', status: 'ok', fetched: 9, ingestedNew: 0, updated: 0, breaker: 'HALF_OPEN' },
      { source: 'direct', status: 'never-run', fetched: 0, ingestedNew: 0, updated: 0 },
      { source: 'remotive', status: 'ok', fetched: 15, ingestedNew: 3, updated: 0, breaker: 'CLOSED' },
      { source: 'himalayas', status: 'ok', fetched: 8, ingestedNew: 0, updated: 0, breaker: 'CLOSED' },
      { source: 'remoteok', status: 'blocked', fetched: 0, ingestedNew: 0, updated: 0, breaker: 'OPEN', blocked: 'cloudflare_blocked' },
      { source: 'arbeitnow', status: 'ok', fetched: 10, ingestedNew: 1, updated: 0, breaker: 'CLOSED' },
      { source: 'hackernews', status: 'ok', fetched: 20, ingestedNew: 2, updated: 0, breaker: 'CLOSED' },
      { source: 'idealist', status: 'never-run', fetched: 0, ingestedNew: 0, updated: 0 },
      { source: 'themuse', status: 'error', fetched: 0, ingestedNew: 0, updated: 0, error: 'HTTP 502 from upstream' },
      { source: 'builtin', status: 'blocked', fetched: 0, ingestedNew: 0, updated: 0, blocked: 'recaptcha_required' },
      { source: 'ycombinator', status: 'ok', fetched: 6, ingestedNew: 1, updated: 0, breaker: 'CLOSED' },
      { source: 'bayt', status: 'never-run', fetched: 0, ingestedNew: 0, updated: 0 },
      { source: 'adzuna', status: 'disabled', fetched: 0, ingestedNew: 0, updated: 0 },
    ];
    mocks.getSearchStatus.mockResolvedValueOnce({ sources: seventeenPlugins });
    renderPage('/settings/sources');

    const list = await screen.findByRole('list', { name: 'Job search sources' });
    expect(list.querySelectorAll('li[data-source-row]')).toHaveLength(17);

    // LinkedIn renders the bundled Tier 2 SVG mark; healthy CLOSED breaker is hidden.
    const linkedinRow = list.querySelector('li[data-source-row="linkedin"]') as HTMLElement;
    expect(linkedinRow.querySelector('[data-brand-logo="linkedin"] svg')).not.toBeNull();
    expect(within(linkedinRow).getByText('OK')).toBeTruthy();
    expect(within(linkedinRow).queryByText(/Breaker:/)).toBeNull();
    expect(within(linkedinRow).getByText(/Fetched 70 · 6 new/)).toBeTruthy();

    // Blocked source renders amber Blocked badge, Paused temporarily pill (OPEN), and plain block reason pill.
    const remoteOkRow = list.querySelector('li[data-source-row="remoteok"]') as HTMLElement;
    expect(within(remoteOkRow).getByText('Blocked')).toBeTruthy();
    expect(within(remoteOkRow).getByText('Paused temporarily')).toBeTruthy();
    expect(within(remoteOkRow).getByText('Cloudflare blocked')).toBeTruthy();

    // HALF_OPEN breaker (Testing), Error, Never run, and reCAPTCHA pills render honestly.
    const srRow = list.querySelector('li[data-source-row="smartrecruiters"]') as HTMLElement;
    expect(within(srRow).getByText('Testing')).toBeTruthy();
    const museRow = list.querySelector('li[data-source-row="themuse"]') as HTMLElement;
    expect(within(museRow).getByText('Error')).toBeTruthy();
    expect(within(museRow).getByText(/HTTP 502 from upstream/)).toBeTruthy();
    const builtInRow = list.querySelector('li[data-source-row="builtin"]') as HTMLElement;
    expect(within(builtInRow).getByText('reCAPTCHA required')).toBeTruthy();
    const leverRow = list.querySelector('li[data-source-row="lever"]') as HTMLElement;
    expect(within(leverRow).getByText('Never run')).toBeTruthy();
    expect(within(leverRow).getByText(/Last success: Never run/)).toBeTruthy();

    // Disabled Adzuna source keeps its Test source button disabled while Connect API remains enabled.
    const adzunaRow = list.querySelector('li[data-source-row="adzuna"]') as HTMLElement;
    expect(within(adzunaRow).getByText('Disabled')).toBeTruthy();
    expect(within(adzunaRow).getByRole('button', { name: 'Test source' })).toBeDisabled();
    expect(within(adzunaRow).getByRole('button', { name: 'Connect API' })).not.toBeDisabled();

    // Removed sources are absent.
    for (const removed of ['naukri', 'seek', 'indeed', 'jora']) {
      expect(list.querySelector(`li[data-source-row="${removed}"]`)).toBeNull();
    }

    // Per-source Test source calls api.discoverJobs({ sources: ['greenhouse'], dryRun: true }) with per-row busy state.
    const ghRow = list.querySelector('li[data-source-row="greenhouse"]') as HTMLElement;
    fireEvent.click(within(ghRow).getByRole('button', { name: 'Test source' }));
    await waitFor(() => expect(within(ghRow).getByRole('button', { name: 'Testing…' })).toBeDisabled());
    expect(mocks.discoverJobs).toHaveBeenCalledWith({ sources: ['greenhouse'], dryRun: true });

    resolveTest({
      ingestedNew: 2, updated: 0, skipped: 0, mergedDuplicates: 0,
      sourcesRun: ['greenhouse'], errors: [],
      message: 'Checked Greenhouse: 2 new jobs found.',
    });
    expect(await screen.findByText('Checked Greenhouse: 2 new jobs found.')).toBeTruthy();
    await waitFor(() => expect(within(ghRow).getByRole('button', { name: 'Test source' })).not.toBeDisabled());
  });

  it('sources section connects, tests, and disconnects Adzuna API credentials', async () => {
    renderPage('/settings/sources');
    const list = await screen.findByRole('list', { name: 'Job search sources' });
    const adzunaRow = list.querySelector('li[data-source-row="adzuna"]') as HTMLElement;
    fireEvent.click(within(adzunaRow).getByRole('button', { name: 'Connect API' }));

    const panel = within(adzunaRow).getByTestId('adzuna-config-panel');
    fireEvent.change(within(panel).getByLabelText('App ID'), { target: { value: 'ad-id-123456789' } });
    fireEvent.change(within(panel).getByLabelText('App Key'), { target: { value: 'ad-key-secret' } });
    fireEvent.change(within(panel).getByLabelText('Default country'), { target: { value: 'au' } });
    fireEvent.click(within(panel).getByRole('button', { name: 'Save & Connect' }));

    await waitFor(() =>
      expect(mocks.saveAdzunaConfig).toHaveBeenCalledWith({
        appId: 'ad-id-123456789',
        appKey: 'ad-key-secret',
        country: 'au',
      }),
    );
    expect(await within(panel).findByText('Connected')).toBeTruthy();
    expect(within(panel).getByText('App ID: ad…89')).toBeTruthy();

    fireEvent.click(within(panel).getByRole('button', { name: 'Test connection' }));
    await waitFor(() => expect(mocks.testAdzunaConfig).toHaveBeenCalled());
    expect(await within(panel).findByText('Adzuna connection succeeded (5 sample listings).')).toBeTruthy();

    fireEvent.click(within(panel).getByRole('button', { name: 'Disconnect' }));
    await waitFor(() => expect(mocks.deleteAdzunaConfig).toHaveBeenCalled());
    expect(await within(panel).findByText('Adzuna API credentials removed.')).toBeTruthy();
  });

  it('sources section says so plainly when no source supplied jobs', async () => {
    mocks.getSearchStatus.mockResolvedValueOnce({
      sources: [
        { source: 'linkedin', status: 'ok', fetched: 0, ingestedNew: 0, updated: 0 },
        { source: 'adzuna', status: 'disabled', fetched: 0 },
      ],
    });
    mocks.searchJobs.mockResolvedValueOnce({ items: [], pagination: { nextCursor: null, hasMore: false }, total: 0 });
    renderPage('/settings/sources');
    expect(await screen.findByText(/No sources supplied jobs in the latest fetch\./)).toBeTruthy();
    expect(screen.getByText(/Adzuna is not enabled\./)).toBeTruthy();
  });

  it('MED-1: a disabled source with jobs in the database is reconciled, never claimed to have supplied nothing', async () => {
    // 29 Adzuna jobs in the database while Adzuna is disabled.
    // Sources must show the count and name Adzuna as disabled with its
    // jobs staying listed — never "No sources supplied jobs".
    mocks.getSearchStatus.mockResolvedValueOnce({
      sources: [
        { source: 'linkedin', status: 'ok', fetched: 70, ingestedNew: 0, updated: 0 },
        { source: 'adzuna', status: 'disabled', fetched: 0 },
      ],
    });
    mocks.searchJobs.mockResolvedValueOnce({
      items: Array.from({ length: 29 }, (_v, i) => ({ id: `j${i}`, source: 'adzuna' })),
      pagination: { nextCursor: null, hasMore: false }, total: 29,
    });
    renderPage('/settings/sources');
    expect(await screen.findByText(/Jobs came from Adzuna \(29 jobs\)\./)).toBeTruthy();
    expect(screen.getByText(/The latest fetch added 0 new jobs\./)).toBeTruthy();
    expect(screen.getByText(/Adzuna is not enabled — the jobs from it already in the database stay listed\./)).toBeTruthy();
    expect(screen.queryByText(/No sources supplied jobs in the latest fetch\./)).toBeNull();
  });

  it('says no fetch has run yet when jobs are present but no fetch ever ran', async () => {
    mocks.getSearchStatus.mockResolvedValueOnce({
      sources: [
        { source: 'linkedin', status: 'never-run', fetched: 0, ingestedNew: 0, updated: 0 },
        { source: 'adzuna', status: 'never-run', fetched: 0 },
      ],
    });
    mocks.searchJobs.mockResolvedValueOnce({
      items: Array.from({ length: 29 }, (_v, i) => ({ id: `j${i}`, source: 'adzuna' })),
      pagination: { nextCursor: null, hasMore: false }, total: 29,
    });
    renderPage('/settings/sources');
    expect(await screen.findByText(/Jobs came from Adzuna \(29 jobs\)\./)).toBeTruthy();
    expect(screen.getByText(/No fetch has run yet\./)).toBeTruthy();
    expect(screen.queryByText(/No sources supplied jobs in the latest fetch\./)).toBeNull();
  });

  it('says no fetch has run yet when the database is empty and no fetch ever ran', async () => {
    mocks.getSearchStatus.mockResolvedValueOnce({
      sources: [
        { source: 'linkedin', status: 'never-run', fetched: 0, ingestedNew: 0, updated: 0 },
        { source: 'adzuna', status: 'never-run', fetched: 0 },
      ],
    });
    mocks.searchJobs.mockResolvedValueOnce({ items: [], pagination: { nextCursor: null, hasMore: false }, total: 0 });
    renderPage('/settings/sources');
    expect(await screen.findByText(/No fetch has run yet\./)).toBeTruthy();
    expect(screen.queryByText(/No sources supplied jobs in the latest fetch\./)).toBeNull();
  });

  it('gmail section shows Not connected honestly and Connect Gmail opens the Google consent URL', async () => {
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null);
    try {
      renderPage('/settings/gmail');
      await screen.findByRole('heading', { name: 'Gmail' });
      // findByText, not getByText: the heading renders before the Gmail
      // status query resolves.
      expect(await screen.findByText('Not connected.')).toBeTruthy();
      expect(screen.getByText(/Emails are not being read/)).toBeTruthy();
      expect(screen.getByText(/not checked regularly while it is disconnected/)).toBeTruthy();
      // Gmail appears in the Gmail section only — not in Providers.
      // Connect fetches the real Google consent URL and opens it in a
      // new tab (the user signs in to their own Gmail account there).
      fireEvent.click(screen.getByRole('button', { name: 'Connect Gmail' }));
      await waitFor(() => expect(mocks.getGmailConnectUrl).toHaveBeenCalled());
      expect(openSpy).toHaveBeenCalledWith(
        'https://accounts.google.com/o/oauth2/auth?client_id=x', '_blank', 'noopener,noreferrer');
    } finally {
      openSpy.mockRestore();
    }
  });

  it('gmail connect failure shows plain words, never the raw backend setup detail', async () => {
    // QA: the raw backend 409 detail named the env var and the vault
    // secret. The user must only ever see the plain-words message.
    mocks.getGmailConnectUrl.mockRejectedValueOnce(new ApiError(
      'GMAIL_NOT_CONFIGURED',
      'Gmail OAuth is not configured: set the GMAIL_CLIENT_ID environment variable and store the client secret gmail-oauth-client-secret in the vault',
      409,
    ));
    renderPage('/settings/gmail');
    await screen.findByRole('heading', { name: 'Gmail' });
    fireEvent.click(await screen.findByRole('button', { name: 'Connect Gmail' }));
    expect(await screen.findByText(GMAIL_NOT_SET_UP_MESSAGE)).toBeTruthy();
    // The raw names must not appear in the message shown to the user.
    const statusMsg = screen.getByText(GMAIL_NOT_SET_UP_MESSAGE);
    expect(statusMsg.textContent).not.toContain('GMAIL_CLIENT_ID');
    expect(statusMsg.textContent).not.toContain('gmail-oauth-client-secret');
    expect(statusMsg.textContent).not.toContain('environment variable');
    expect(statusMsg.textContent).not.toContain('vault');
  });

  it('gmail connect renders a backend message that is already plain words as it came back', async () => {
    mocks.getGmailConnectUrl.mockRejectedValueOnce(new ApiError(
      'GMAIL_NOT_CONFIGURED', 'Gmail connection is not available right now — try again later.', 409,
    ));
    renderPage('/settings/gmail');
    await screen.findByRole('heading', { name: 'Gmail' });
    fireEvent.click(await screen.findByRole('button', { name: 'Connect Gmail' }));
    expect(await screen.findByText('Gmail connection is not available right now — try again later.')).toBeTruthy();
  });

  it('automation calls the toggles Features, not Plugins, and Review only prepares when you ask', async () => {
    renderPage('/settings/automation');
    await screen.findByRole('heading', { name: 'Apply modes & cap' });
    expect(screen.getByRole('heading', { name: 'Features' })).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Plugins' })).toBeNull();
    expect(document.body.textContent).not.toContain('Plugins');
    expect(screen.getByText(/CIOS prepares and fills an application for your review when you ask/)).toBeTruthy();
  });

  it('gmail section shows Connected state with a confirmed disconnect that revokes the OAuth token', async () => {
    mocks.getGmailStatus.mockResolvedValue({ connected: true, syncIntervalMinutes: 15 });
    renderPage('/settings/gmail');
    await screen.findByRole('heading', { name: 'Gmail' });
    expect(await screen.findByText('Connected.')).toBeTruthy();
    expect(screen.getByText(/checked every 15 minutes/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Disconnect Gmail' }));
    const dialog = screen.getByRole('alertdialog');
    expect(dialog).toBeTruthy();
    // The dialog confirm shares its name with the section button — scope it.
    fireEvent.click(within(dialog).getByRole('button', { name: 'Disconnect Gmail' }));
    await waitFor(() => expect(mocks.disconnectGmail).toHaveBeenCalled());
    // Disconnect is a real OAuth revoke, not the MCP directory toggle.
    expect(mocks.toggleMcpServer).not.toHaveBeenCalledWith('gmail', false);
  });

  it('redirects legacy /settings/gmail?gmail=connected to /settings/email and shows confirmation', async () => {
    renderPage('/settings/gmail?gmail=connected');
    expect(await screen.findByRole('heading', { name: 'Gmail' })).toBeTruthy();
    expect(await screen.findByText(/Gmail connected — your emails will now be checked regularly\./)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Email' }).getAttribute('aria-current')).toBe('page');
  });

  it('shows Outlook connected confirmation banner on /settings/email?outlook=connected', async () => {
    renderPage('/settings/email?outlook=connected');
    expect(await screen.findByRole('heading', { name: 'Secondary Email Inboxes' })).toBeTruthy();
    expect(await screen.findByText(/Outlook connected — your emails will now be checked regularly\./)).toBeTruthy();
  });

  it('privacy delete requires confirmation and then deletes via the endpoint; export downloads', async () => {
    mocks.deleteAllMyData.mockResolvedValueOnce({
      deleted: { resumes: 1, applications: 1 }, alreadyDeleted: false,
      jobsIntact: 3, vaultKeysRemoved: 0, retained: {},
      message: 'All your data was deleted.',
    });
    mocks.exportMyData.mockResolvedValueOnce(undefined);
    renderPage('/settings/privacy');
    await screen.findByRole('heading', { name: 'Privacy & retention' });
    fireEvent.click(screen.getByRole('button', { name: 'Delete all my data' }));
    const dialog = screen.getByRole('alertdialog');
    expect(dialog).toBeTruthy();
    expect(screen.getByText(/cannot be undone/)).toBeTruthy();
    // The dialog confirm shares its name with the section button — scope it.
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete all my data' }));
    await waitFor(() => expect(mocks.deleteAllMyData).toHaveBeenCalled());
    expect(await screen.findByText(/All your data was deleted\. Shared jobs were not deleted/)).toBeTruthy();
    expect(screen.getByText(/a record of the deletion was kept so it can be checked later/)).toBeTruthy();
    expect(document.body.textContent).not.toContain('audit log');
    // Export calls the real endpoint and reports the download.
    fireEvent.click(screen.getByRole('button', { name: 'Export all my data' }));
    await waitFor(() => expect(mocks.exportMyData).toHaveBeenCalled());
    expect(await screen.findByText(/Your data export downloaded/)).toBeTruthy();
  });

  it('has no About card and no hot/cold storage jargon', async () => {
    renderPage('/settings/automation');
    await screen.findByRole('heading', { name: 'Apply modes & cap' });
    expect(screen.queryByRole('heading', { name: 'About' })).toBeNull();
    expect(screen.queryByText(/hot \/ 1 year cold/)).toBeNull();
  });

  it('sign-in section shows local as the default with SSO coming soon and no Clerk/Auth0 options', async () => {
    renderPage('/settings/sign-in');
    await screen.findByRole('heading', { name: 'Sign-in' });
    expect(await screen.findByText(/Status: Configured\./)).toBeTruthy();
    expect(screen.getByText(/Email and password accounts on this install/)).toBeTruthy();
    expect(screen.getByText('Enterprise sign-in (SSO) — coming soon.')).toBeTruthy();
    expect(screen.queryByRole('radio', { name: 'Clerk' })).toBeNull();
    expect(screen.queryByRole('radio', { name: 'Auth0' })).toBeNull();
    expect(screen.queryByLabelText(/Clerk issuer/)).toBeNull();
    expect(screen.queryByLabelText(/Auth0 domain/)).toBeNull();
    expect(screen.getByRole('radio', { name: /Local \(default\)/ })).toBeChecked();
  });

  it('sign-in section allows switching back to local when saved provider is external', async () => {
    mocks.getAuthProvider.mockResolvedValue({
      ...AUTH_PROVIDER_LOCAL, provider: 'clerk', source: 'setup', status: 'configured',
      detail: 'External provider active.',
      clerk: { issuer: 'https://fixture.clerk.accounts.dev', jwksUrl: '', clientId: 'fixture-client', hasSecretKey: true },
    });
    renderPage('/settings/sign-in');
    await screen.findByRole('heading', { name: 'Sign-in' });
    fireEvent.click(await screen.findByRole('radio', { name: /Local \(default\)/ }));
    expect(screen.queryByLabelText(/Clerk issuer/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Test connection' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Save sign-in' }));
    await waitFor(() => expect(mocks.setAuthProvider).toHaveBeenCalledWith(expect.objectContaining({
      provider: 'local',
    })));
    await waitFor(() => expect(screen.getByText('Saved')).toBeTruthy());
  });

  it('sign-in section is read-only for a user who did not set up the install', async () => {
    mocks.getMe.mockResolvedValue({ id: 'u1', email: 'a@example.com', name: null, createdAt: '2026-01-01', canManageInstall: false });
    renderPage('/settings/sign-in');
    await screen.findByRole('heading', { name: 'Sign-in' });
    expect(await screen.findByText(/Only the person who set up this install can change the sign-in provider/)).toBeTruthy();
    expect(screen.getByRole('radio', { name: /Local \(default\)/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Save sign-in' })).toBeDisabled();
  });

  it('providers section removes stored learning credentials only after confirmation', async () => {
    mocks.listLearningProviders.mockResolvedValue([
      { id: 'udemy', name: 'Udemy', requiresKey: true, authDescription: 'Your own Udemy API client id and client secret.', enabled: true, hasApiKey: true },
    ]);
    renderPage('/settings/providers');
    await screen.findByText('Udemy');
    expect(screen.getByText(/Credentials stored\./)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Remove credentials' }));
    const dialog = screen.getByRole('alertdialog');
    expect(dialog).toBeTruthy();
    expect(screen.getByText(/will be disconnected\. Courses from Udemy will no longer be shown/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(mocks.revokeLearningProviderKey).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Remove credentials' }));
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Remove credentials' }));
    await waitFor(() => expect(mocks.revokeLearningProviderKey).toHaveBeenCalledWith('udemy'));
    expect(await screen.findByText(/Learning credentials removed\. No credentials are stored for this provider now\./)).toBeTruthy();
  });

  it('providers section shows Connected apps, Course platforms, and collapses custom app form under Advanced', async () => {
    renderPage('/settings/providers');
    expect(await screen.findByRole('heading', { name: 'Connected apps' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Course platforms' })).toBeTruthy();
    expect(screen.queryByLabelText('Server URL')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Advanced: add a custom app' }));
    expect(await screen.findByLabelText('Server URL')).toBeTruthy();
  });

  it('providers section removes only the stored credential for your own MCP server, not the server', async () => {
    mocks.listMcpServers.mockResolvedValue([
      ...SERVICES,
      { id: 'my-calendar', name: 'My Calendar', description: 'Your own MCP server — added by you in Settings.', connected: true, custom: true, url: 'https://example.com/mcp', hasApiKey: true },
    ]);
    renderPage('/settings/providers');
    await screen.findByText('My Calendar');
    const row = screen.getByText('My Calendar').closest('li');
    expect(row).toBeTruthy();
    fireEvent.click(within(row as HTMLElement).getByRole('button', { name: 'Manage' }));
    expect(await screen.findByRole('heading', { name: 'Connect My Calendar' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Remove stored credential' }));
    const dialog = screen.getByRole('alertdialog');
    expect(dialog).toBeTruthy();
    expect(screen.getByText(/Only the stored credential will be removed — the server itself stays/)).toBeTruthy();
    // The Manage panel has its own Cancel button — scope to the dialog.
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(mocks.revokeMyMcpServerKey).not.toHaveBeenCalled();
    // Removing the whole server is a different button and is not called.
    expect(mocks.deleteMyMcpServer).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Remove stored credential' }));
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Remove stored credential' }));
    await waitFor(() => expect(mocks.revokeMyMcpServerKey).toHaveBeenCalledWith('my-calendar'));
    expect(await screen.findByText(/Server credential removed\. The server was not removed\./)).toBeTruthy();
  });

  it('automation section exposes Learned Q&A Memory and ATS Playbook Patterns inside a collapsible section', async () => {
    renderPage('/settings/automation');
    expect(await screen.findByRole('heading', { name: 'Features' })).toBeTruthy();
    const details = screen.getByTestId('qa-memory-details') as HTMLDetailsElement;
    expect(details.open).toBe(false);
    fireEvent.click(within(details).getByText('Learned Q&A Memory & ATS Playbook Patterns'));
    expect(await within(details).findByRole('heading', { name: 'Learned Q&A Memory' })).toBeTruthy();
    expect(within(details).getByRole('heading', { name: 'Saved Site Shortcuts' })).toBeTruthy();
  });

  it('renders /settings/channels with fail-closed warnings and Channels feature toggle in Automation', async () => {
    renderPage('/settings/channels');
    expect(await screen.findByRole('heading', { name: 'Telegram' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Channels' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'WhatsApp' })).toBeTruthy();
    expect(screen.getByText('Set your Telegram user ID so only your taps are accepted.')).toBeTruthy();
    expect(screen.getByText('Set your WhatsApp JID or phone number so only your replies are accepted.')).toBeTruthy();

    fireEvent.click(screen.getByRole('link', { name: 'Automation' }));
    expect(await screen.findByRole('heading', { name: 'Features' })).toBeTruthy();
    expect(screen.getByText('Telegram & WhatsApp approval cards and remote decisions')).toBeTruthy();
  });

  it('overflows excess settings tabs into More dropdown on narrower desktop widths', async () => {
    const origInnerWidth = window.innerWidth;
    const origClientWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth');
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1280 });
    Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, value: 640 });
    try {
      renderPage('/settings/profile');
      await screen.findByRole('heading', { name: 'Profile' });
      const moreBtn = await screen.findByRole('button', { name: 'More' });
      fireEvent.click(moreBtn);
      const menu = await screen.findByRole('menu', { name: 'More settings sections' });
      expect(within(menu).getByRole('menuitem', { name: 'Messaging' })).toBeTruthy();
      expect(within(menu).getByRole('menuitem', { name: 'Privacy' })).toBeTruthy();
      expect(within(menu).getByRole('menuitem', { name: 'Appearance' })).toBeTruthy();
      expect(within(menu).getByRole('menuitem', { name: 'Sign-in' })).toBeTruthy();
      expect(within(menu).getByRole('menuitem', { name: 'System' })).toBeTruthy();
    } finally {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: origInnerWidth });
      if (origClientWidth) {
        Object.defineProperty(HTMLElement.prototype, 'clientWidth', origClientWidth);
      } else {
        delete (HTMLElement.prototype as { clientWidth?: unknown }).clientWidth;
      }
    }
  });

  it('activates More overflow after /settings/gmail redirect on narrow desktop widths', async () => {
    const origInnerWidth = window.innerWidth;
    const origClientWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth');
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1280 });
    Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, value: 640 });
    try {
      renderPage('/settings/gmail');
      await screen.findByRole('heading', { name: 'Gmail' });
      const moreBtn = await screen.findByRole('button', { name: 'More' });
      fireEvent.click(moreBtn);
      const menu = await screen.findByRole('menu', { name: 'More settings sections' });
      expect(within(menu).getByRole('menuitem', { name: 'Messaging' })).toBeTruthy();
      expect(within(menu).getByRole('menuitem', { name: 'Privacy' })).toBeTruthy();
      expect(within(menu).getByRole('menuitem', { name: 'Appearance' })).toBeTruthy();
      expect(within(menu).getByRole('menuitem', { name: 'Sign-in' })).toBeTruthy();
    } finally {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: origInnerWidth });
      if (origClientWidth) {
        Object.defineProperty(HTMLElement.prototype, 'clientWidth', origClientWidth);
      } else {
        delete (HTMLElement.prototype as { clientWidth?: unknown }).clientWidth;
      }
    }
  });
});
