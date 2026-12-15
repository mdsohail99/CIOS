import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import type { ChannelStatus, WhatsAppPairState } from '@cios/shared-types';
import { ChannelsTab } from './channels-tab';
import { ApiError } from '../../../lib/api';
import { useAppStore } from '../../../store/app-store';

const mocks = vi.hoisted(() => ({
  getChannelStatus: vi.fn(),
  updateTelegramConfig: vi.fn(),
  deleteTelegramToken: vi.fn(),
  testTelegramChannel: vi.fn(),
  updateWhatsAppConfig: vi.fn(),
  pairWhatsApp: vi.fn(),
  getWhatsAppPairing: vi.fn(),
  disconnectWhatsApp: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: {
    getChannelStatus: (...args: unknown[]) => mocks.getChannelStatus(...args),
    updateTelegramConfig: (...args: unknown[]) => mocks.updateTelegramConfig(...args),
    deleteTelegramToken: (...args: unknown[]) => mocks.deleteTelegramToken(...args),
    testTelegramChannel: (...args: unknown[]) => mocks.testTelegramChannel(...args),
    updateWhatsAppConfig: (...args: unknown[]) => mocks.updateWhatsAppConfig(...args),
    pairWhatsApp: (...args: unknown[]) => mocks.pairWhatsApp(...args),
    getWhatsAppPairing: (...args: unknown[]) => mocks.getWhatsAppPairing(...args),
    disconnectWhatsApp: (...args: unknown[]) => mocks.disconnectWhatsApp(...args),
  },
}));

const UNCONFIGURED_STATUS: ChannelStatus = {
  defaultChannel: 'auto',
  telegram: {
    channel: 'telegram',
    state: 'not_configured',
    configured: false,
    hasToken: false,
    allowedUserId: null,
    chatId: null,
    allowlistConfigured: false,
  },
  whatsapp: {
    channel: 'whatsapp',
    adapter: 'playwright',
    state: 'not_configured',
    configured: false,
    allowedJid: null,
    allowlistConfigured: false,
    pairingSupported: true,
    hasCloudToken: false,
    phoneNumberId: null,
  },
};

function renderTab(qc?: QueryClient) {
  const client = qc ?? new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ChannelsTab />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('ChannelsTab', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ agentOpen: false });
    mocks.getChannelStatus.mockResolvedValue(UNCONFIGURED_STATUS);
    mocks.getWhatsAppPairing.mockResolvedValue({
      state: 'not_configured',
      adapter: 'playwright',
      detail: null,
    });
    mocks.updateTelegramConfig.mockImplementation(async (input: Record<string, unknown>) => ({
      ...UNCONFIGURED_STATUS,
      defaultChannel: (input.defaultChannel as string) ?? 'auto',
      telegram: {
        ...UNCONFIGURED_STATUS.telegram,
        configured: Boolean(input.allowedUserId) && (Boolean(input.botToken) || false),
        hasToken: Boolean(input.botToken),
        allowedUserId: (input.allowedUserId as string | null) ?? null,
        chatId: (input.chatId as string | null) ?? null,
        allowlistConfigured: Boolean(input.allowedUserId),
      },
    }));
    mocks.deleteTelegramToken.mockResolvedValue(UNCONFIGURED_STATUS);
    mocks.testTelegramChannel.mockResolvedValue({ ok: true, action: 'test', detail: 'Test message sent.' });
    mocks.updateWhatsAppConfig.mockImplementation(async (input: Record<string, unknown>) => ({
      ...UNCONFIGURED_STATUS,
      defaultChannel: (input.defaultChannel as string) ?? 'auto',
      whatsapp: {
        ...UNCONFIGURED_STATUS.whatsapp,
        adapter: (input.adapter as string) ?? 'playwright',
        configured: Boolean(input.allowedJid),
        allowedJid: (input.allowedJid as string | null) ?? null,
        allowlistConfigured: Boolean(input.allowedJid),
        phoneNumberId: (input.phoneNumberId as string | null) ?? null,
        hasCloudToken: Boolean(input.accessToken),
      },
    }));
    mocks.pairWhatsApp.mockResolvedValue({
      ok: true,
      state: 'pairing',
      adapter: 'playwright',
      browserRunId: 'run-wa-1',
      targetUrl: 'https://web.whatsapp.com',
      detail: 'Scan the WhatsApp Web QR code in the Browser Viewport to link your phone.',
    } satisfies WhatsAppPairState);
    mocks.disconnectWhatsApp.mockResolvedValue({ ok: true, status: 'disconnected' });
  });

  it('renders Tier-2 Telegram and WhatsApp logos and fail-closed warnings when allowlists are unset', async () => {
    const { container } = renderTab();
    await screen.findByRole('heading', { name: 'Telegram' });

    expect(container.querySelector('[data-brand-logo="telegram"] svg')).not.toBeNull();
    expect(container.querySelector('[data-brand-logo="whatsapp"] svg')).not.toBeNull();

    expect(screen.getByText('Set your Telegram user ID so only your taps are accepted.')).toBeTruthy();
    expect(
      screen.getByText('Set your WhatsApp JID or phone number so only your replies are accepted.'),
    ).toBeTruthy();

    expect(screen.getByRole('button', { name: 'Send test message' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Remove bot token' })).toBeDisabled();

    // No legacy wording anywhere in the UI.
    const text = document.body.textContent ?? '';
    expect(text).not.toMatch(/\b(LiveCanvas|Copilot|Scraper)\b/i);
  });

  it('keeps Telegram bot token write-only, clears it after submit, and supports test + token removal', async () => {
    mocks.getChannelStatus.mockResolvedValue({
      ...UNCONFIGURED_STATUS,
      telegram: {
        channel: 'telegram',
        state: 'configured',
        configured: true,
        hasToken: true,
        allowedUserId: '987654',
        chatId: '987654',
        allowlistConfigured: true,
      },
    });

    renderTab();
    await screen.findByRole('heading', { name: 'Telegram' });
    expect((screen.getByLabelText('Allowed Telegram User ID') as HTMLInputElement).value).toBe('987654');

    // Warning disappears once allowedUserId is set; write-only token input is blank.
    expect(
      screen.queryByText('Set your Telegram user ID so only your taps are accepted.'),
    ).toBeNull();
    const tokenInput = screen.getByLabelText('Bot Token') as HTMLInputElement;
    expect(tokenInput.type).toBe('password');
    expect(tokenInput.value).toBe('');
    expect(screen.getByText('A bot token is stored in the secure vault.')).toBeTruthy();

    // Enter a new token, save, verify input clears and payload carries it.
    fireEvent.change(tokenInput, { target: { value: '123456:ABC-secret-token' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Telegram' }));

    await waitFor(() =>
      expect(mocks.updateTelegramConfig).toHaveBeenCalledWith({
        defaultChannel: 'auto',
        allowedUserId: '987654',
        chatId: '987654',
        botToken: '123456:ABC-secret-token',
      }),
    );
    await waitFor(() => expect((screen.getByLabelText('Bot Token') as HTMLInputElement).value).toBe(''));
    expect(await screen.findByText('Telegram settings saved.')).toBeTruthy();

    // Send test message enabled when configured.
    const testBtn = screen.getByRole('button', { name: 'Send test message' });
    expect(testBtn).not.toBeDisabled();
    fireEvent.click(testBtn);
    await waitFor(() => expect(mocks.testTelegramChannel).toHaveBeenCalled());
    expect(await screen.findByText('Test message sent.')).toBeTruthy();

    // Remove bot token.
    fireEvent.click(screen.getByRole('button', { name: 'Remove bot token' }));
    await waitFor(() => expect(mocks.deleteTelegramToken).toHaveBeenCalled());
    expect(await screen.findByText('Telegram bot token removed from the secure vault.')).toBeTruthy();
  });

  it('opens Assistant Browser Viewport and invalidates agent-browser when starting WhatsApp QR pairing', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');

    renderTab(qc);
    await screen.findByRole('heading', { name: 'WhatsApp' });

    mocks.getWhatsAppPairing.mockResolvedValue({
      ok: true,
      state: 'pairing',
      adapter: 'playwright',
      browserRunId: 'run-wa-1',
      targetUrl: 'https://web.whatsapp.com',
      detail: 'Scan the WhatsApp Web QR code in the Browser Viewport to link your phone.',
    });
    fireEvent.click(screen.getByRole('button', { name: 'Open WhatsApp QR in Browser Viewport' }));
    await waitFor(() => expect(mocks.pairWhatsApp).toHaveBeenCalled());
    await waitFor(() => expect(useAppStore.getState().agentOpen).toBe(true));

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['agent-browser'] });
    expect(await screen.findByText('Pairing')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
    await waitFor(() => expect(mocks.disconnectWhatsApp).toHaveBeenCalled());
  });

  it('switches to Meta Cloud API adapter, clears write-only access token after submit', async () => {
    renderTab();
    await screen.findByRole('heading', { name: 'WhatsApp' });

    act(() => {
      (screen.getByLabelText('Meta Cloud API', { selector: 'input' }) as HTMLInputElement).click();
    });
    fireEvent.change(screen.getByLabelText('Your WhatsApp phone number'), {
      target: { value: '+61400111222' },
    });
    fireEvent.change(screen.getByLabelText('Phone number ID'), {
      target: { value: '100200300' },
    });
    const secretInput = screen.getByLabelText('Cloud API Access Token') as HTMLInputElement;
    expect(secretInput.type).toBe('password');
    fireEvent.change(secretInput, { target: { value: 'EAAB-meta-secret' } });

    mocks.getChannelStatus.mockResolvedValue({
      ...UNCONFIGURED_STATUS,
      whatsapp: {
        ...UNCONFIGURED_STATUS.whatsapp,
        adapter: 'meta_cloud',
        configured: true,
        allowedJid: '+61400111222',
        allowlistConfigured: true,
        phoneNumberId: '100200300',
        hasCloudToken: true,
      },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save WhatsApp' }));

    await waitFor(() =>
      expect(mocks.updateWhatsAppConfig).toHaveBeenCalledWith({
        defaultChannel: 'auto',
        adapter: 'meta_cloud',
        allowedJid: '+61400111222',
        phoneNumberId: '100200300',
        accessToken: 'EAAB-meta-secret',
      }),
    );
    await waitFor(() =>
      expect((screen.getByLabelText('Cloud API Access Token') as HTMLInputElement).value).toBe(''),
    );
    expect(await screen.findByText('An access token is stored in the secure vault.')).toBeTruthy();
  });

  it('updates and saves the default channel selector (auto / telegram / whatsapp)', async () => {
    renderTab();
    await screen.findByRole('heading', { name: 'Telegram' });

    act(() => {
      (screen.getByLabelText('WhatsApp', { selector: 'input' }) as HTMLInputElement).click();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save default' }));
    await waitFor(() =>
      expect(mocks.updateTelegramConfig).toHaveBeenCalledWith({ defaultChannel: 'whatsapp' }),
    );
    expect(await screen.findByText('Default channel updated to whatsapp.')).toBeTruthy();
  });

  it('handles 403 disabled-plugin error gracefully with link to Automation settings', async () => {
    mocks.getChannelStatus.mockRejectedValueOnce(
      new ApiError('PLUGIN_DISABLED', 'Channels plugin is disabled', 403),
    );
    renderTab();
    expect(await screen.findByText('The Channels plugin is turned off.')).toBeTruthy();
    const link = screen.getByRole('link', { name: 'Go to Automation settings' });
    expect(link.getAttribute('href')).toBe('/settings/automation');
  });
});
