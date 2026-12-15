import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { SettingsPage } from '../page';
import { ApiError } from '../../../lib/api';
import { changeAppLanguage, resources } from '../../../i18n';

const apiHandlers = vi.hoisted(() => ({
  getSettings: vi.fn(),
  getMe: vi.fn(),
  listPlugins: vi.fn(),
  listProviders: vi.fn(),
  listMcpServers: vi.fn(),
  listSavedSearches: vi.fn(),
  getSearchStatus: vi.fn(),
  searchJobs: vi.fn(),
  getGmailStatus: vi.fn(),
  getGmailConnectUrl: vi.fn(),
  disconnectGmail: vi.fn(),
  getCalendarStatus: vi.fn(),
  getCalendarConnectUrl: vi.fn(),
  disconnectCalendar: vi.fn(),
  listEmailAccounts: vi.fn(),
  syncEmail: vi.fn(),
  getOutlookConnectUrl: vi.fn(),
  disconnectOutlook: vi.fn(),
  connectImapAccount: vi.fn(),
  testImapAccount: vi.fn(),
  deleteEmailAccount: vi.fn(),
  getAuthProvider: vi.fn(),
  getVoiceStatus: vi.fn(),
  listLearningProviders: vi.fn(),
  getAlertSink: vi.fn(),
  listProfiles: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: Object.fromEntries(
    Object.entries(apiHandlers).map(([k, fn]) => [
      k,
      (...args: unknown[]) => (fn as (...a: unknown[]) => unknown)(...args),
    ]),
  ),
}));

function renderEmailTab(path = '/settings/email') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <SettingsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('EmailTab (/settings/email)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiHandlers.getSettings.mockResolvedValue({
      mode: 'review',
      autoCapPerDay: 10,
      autoAppliedToday: 0,
      autoStopped: false,
      minMatch: null,
      salaryMin: null,
      salaryMustBeDisclosed: false,
      allowAutoApplyUndisclosedSalary: false,
      locations: [],
      jobTypes: ['full-time'],
      notificationPreferences: {},
      currency: 'USD',
      hoursPerWeek: 40,
    });
    apiHandlers.getMe.mockResolvedValue({ id: 'u1', email: 'u@example.com', name: null, createdAt: '2026-01-01' });
    apiHandlers.listPlugins.mockResolvedValue([]);
    apiHandlers.listProviders.mockResolvedValue([]);
    apiHandlers.listMcpServers.mockResolvedValue([]);
    apiHandlers.listSavedSearches.mockResolvedValue([]);
    apiHandlers.getSearchStatus.mockResolvedValue({ sources: [] });
    apiHandlers.searchJobs.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false }, total: 0 });
    apiHandlers.getGmailStatus.mockResolvedValue({ connected: false, syncIntervalMinutes: 15 });
    apiHandlers.getGmailConnectUrl.mockResolvedValue({ authUrl: 'https://accounts.google.com/o/oauth2/auth' });
    apiHandlers.disconnectGmail.mockResolvedValue({ connected: false });
    apiHandlers.getCalendarStatus.mockResolvedValue({ googleConnected: false, mcpConnected: false, connected: false, reminderMinutes: 15 });
    apiHandlers.getCalendarConnectUrl.mockResolvedValue({ authUrl: 'https://accounts.google.com/o/oauth2/auth' });
    apiHandlers.disconnectCalendar.mockResolvedValue({ connected: false });
    apiHandlers.listEmailAccounts.mockResolvedValue({ items: [] });
    apiHandlers.syncEmail.mockResolvedValue({
      syncedAt: '2026-12-06T12:00:00Z',
      emailsProcessed: 4,
      updatesProposed: 1,
      updatesAwaitingConfirmation: 1,
      calendarEventsCreated: 0,
      calendarInvitesUnparsed: 0,
      accountsSynced: 1,
      errors: [],
    });
    apiHandlers.getOutlookConnectUrl.mockResolvedValue({
      authUrl: 'https://login.microsoftonline.com/common/oauth2/v2.0/authorize?state=abc',
    });
    apiHandlers.disconnectOutlook.mockResolvedValue({ disconnected: 1 });
    apiHandlers.connectImapAccount.mockResolvedValue({
      id: 'imap-1',
      provider: 'imap',
      email: 'work@fastmail.com',
      imapHost: 'imap.fastmail.com',
      imapPort: 993,
      useSsl: true,
      mailbox: 'INBOX',
      status: 'connected',
      enabled: true,
      isConnected: true,
      needsReconnect: false,
      lastSynced: null,
      error: null,
    });
    apiHandlers.testImapAccount.mockResolvedValue({ ok: true, status: 'connected', error: null });
    apiHandlers.deleteEmailAccount.mockResolvedValue({ deleted: true });
    apiHandlers.getAuthProvider.mockResolvedValue(null);
    apiHandlers.getVoiceStatus.mockResolvedValue(null);
    apiHandlers.listLearningProviders.mockResolvedValue([]);
    apiHandlers.getAlertSink.mockResolvedValue(null);
    apiHandlers.listProfiles.mockResolvedValue([]);
  });

  it('renders Primary Gmail, Outlook OAuth, IMAP SSL/TLS form, and empty connected accounts state', async () => {
    renderEmailTab();
    expect(await screen.findByRole('heading', { name: 'Gmail' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Secondary Email Inboxes' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Outlook' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'IMAP Inbox (SSL/TLS)' })).toBeTruthy();
    expect(screen.getByText(/TLS\/SSL is required \(port 993 default; plaintext port 143 is blocked\)/i)).toBeTruthy();
    expect((screen.getByLabelText('Port') as HTMLInputElement).value).toBe('993');
    expect((screen.getByLabelText('Mailbox') as HTMLInputElement).value).toBe('INBOX');
    expect((screen.getByLabelText('App Password') as HTMLInputElement).type).toBe('password');
    expect(
      await screen.findByText(/No secondary email accounts connected yet\./),
    ).toBeTruthy();
  });

  it('opens Microsoft OAuth consent URL when Connect Outlook is clicked', async () => {
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null);
    try {
      renderEmailTab();
      const btn = await screen.findByRole('button', { name: 'Connect Outlook' });
      fireEvent.click(btn);
      await waitFor(() => expect(apiHandlers.getOutlookConnectUrl).toHaveBeenCalled());
      expect(openSpy).toHaveBeenCalledWith(
        'https://login.microsoftonline.com/common/oauth2/v2.0/authorize?state=abc',
        '_blank',
        'noopener,noreferrer',
      );
    } finally {
      openSpy.mockRestore();
    }
  });

  it('submits IMAP SSL/TLS connect form and clears write-only App Password immediately on submit', async () => {
    renderEmailTab();
    await screen.findByRole('heading', { name: 'IMAP Inbox (SSL/TLS)' });

    const emailInput = screen.getByLabelText('Email') as HTMLInputElement;
    const hostInput = screen.getByLabelText('IMAP Host') as HTMLInputElement;
    const pwInput = screen.getByLabelText('App Password') as HTMLInputElement;

    fireEvent.change(emailInput, { target: { value: 'work@fastmail.com' } });
    fireEvent.change(hostInput, { target: { value: 'imap.fastmail.com' } });
    fireEvent.change(pwInput, { target: { value: 'app-secret-xyz' } });

    fireEvent.click(screen.getByRole('button', { name: 'Connect IMAP' }));

    expect(pwInput.value).toBe('');
    await waitFor(() =>
      expect(apiHandlers.connectImapAccount).toHaveBeenCalledWith({
        email: 'work@fastmail.com',
        host: 'imap.fastmail.com',
        port: 993,
        useSsl: true,
        mailbox: 'INBOX',
        password: 'app-secret-xyz',
      }),
    );
    expect(await screen.findByText(/Connected work@fastmail\.com via IMAP \(SSL\/TLS\)\./)).toBeTruthy();
  });

  it('displays server 422 SSRF/TLS validation errors cleanly without exposing the password', async () => {
    apiHandlers.connectImapAccount.mockRejectedValueOnce(
      new ApiError('UNPROCESSABLE_ENTITY', 'Private or loopback IMAP hosts are blocked.', 422),
    );
    renderEmailTab();
    await screen.findByRole('heading', { name: 'IMAP Inbox (SSL/TLS)' });

    const pwInput = screen.getByLabelText('App Password') as HTMLInputElement;
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'me@internal.local' } });
    fireEvent.change(screen.getByLabelText('IMAP Host'), { target: { value: '127.0.0.1' } });
    fireEvent.change(pwInput, { target: { value: 'secret-pw-999' } });

    fireEvent.click(screen.getByRole('button', { name: 'Connect IMAP' }));

    expect(pwInput.value).toBe('');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Private or loopback IMAP hosts are blocked.');
    expect(alert.textContent).not.toContain('secret-pw-999');
  });

  it('renders connected Outlook and IMAP accounts with Sync Now, Test Connection (IMAP only), and confirmed Disconnect', async () => {
    apiHandlers.listEmailAccounts.mockResolvedValue({
      items: [
        {
          id: 'out-1',
          provider: 'outlook',
          email: 'alex@outlook.com',
          status: 'connected',
          enabled: true,
          isConnected: true,
          needsReconnect: false,
          lastSynced: '2026-12-06T10:00:00Z',
          error: null,
        },
        {
          id: 'imap-1',
          provider: 'imap',
          email: 'alex@fastmail.com',
          imapHost: 'imap.fastmail.com',
          imapPort: 993,
          useSsl: true,
          mailbox: 'INBOX',
          status: 'reconnect_required',
          enabled: true,
          isConnected: false,
          needsReconnect: true,
          lastSynced: null,
          error: 'Authentication expired',
        },
      ],
    });

    renderEmailTab();
    expect(await screen.findByText('alex@outlook.com')).toBeTruthy();
    expect(screen.getByText('alex@fastmail.com')).toBeTruthy();

    const outlookRow = screen.getByText('alex@outlook.com').closest('li') as HTMLElement;
    const imapRow = screen.getByText('alex@fastmail.com').closest('li') as HTMLElement;

    expect(within(outlookRow).getByText('Outlook')).toBeTruthy();
    expect(within(outlookRow).getByText('Connected')).toBeTruthy();
    expect(within(outlookRow).queryByRole('button', { name: 'Test Connection' })).toBeNull();

    expect(within(imapRow).getByText('IMAP')).toBeTruthy();
    expect(within(imapRow).getByText('Reconnect needed')).toBeTruthy();
    expect(within(imapRow).getByText('Authentication expired')).toBeTruthy();

    fireEvent.click(within(outlookRow).getByRole('button', { name: 'Sync Now' }));
    await waitFor(() => expect(apiHandlers.syncEmail).toHaveBeenCalledWith('out-1'));

    fireEvent.click(within(imapRow).getByRole('button', { name: 'Test Connection' }));
    await waitFor(() => expect(apiHandlers.testImapAccount).toHaveBeenCalledWith('imap-1'));

    fireEvent.click(within(imapRow).getByRole('button', { name: 'Disconnect' }));
    const dialog = screen.getByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Disconnect' }));
    await waitFor(() => expect(apiHandlers.deleteEmailAccount).toHaveBeenCalledWith('imap-1'));
  });

  afterEach(() => {
    changeAppLanguage('en');
  });

  it('renders localized Gmail, Calendar, and Disconnect modal copy in German and Arabic without English leakage', async () => {
    apiHandlers.getGmailStatus.mockResolvedValue({ connected: true, syncIntervalMinutes: 15, sendEnabled: false });
    apiHandlers.getCalendarStatus.mockResolvedValue({ googleConnected: false, mcpConnected: false, connected: false, reminderMinutes: 15 });

    for (const lang of ['de', 'ar'] as const) {
      changeAppLanguage(lang);
      const { container, unmount } = renderEmailTab();
      expect(await screen.findByText(resources[lang].translation.email.sendingNotAllowedTitle)).toBeTruthy();
      expect(container.textContent).toContain(resources[lang].translation.email.calendarNotConnectedDesc);
      expect(container.textContent).not.toContain('Emails are not being read');
      expect(container.textContent).not.toContain('Interview invites are kept in Interviews until you connect a calendar.');
      expect(container.textContent).not.toContain('Sending not allowed yet.');

      fireEvent.click(screen.getByRole('button', { name: resources[lang].translation.email.disconnectGmail }));
      const dialog = screen.getByRole('alertdialog');
      expect(dialog.textContent).toContain(resources[lang].translation.email.disconnectGmailTitle);
      expect(dialog.textContent).not.toContain('Disconnect Gmail?');
      unmount();
    }
  });
});
