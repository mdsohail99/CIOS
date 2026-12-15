import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MobileAccessTab } from './mobile-access-tab';
import { encodeQrMatrix, QrCodeSvg } from '../../../components/qr-code-svg';
import type { MobileAccessStatus } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  getMobileAccessStatus: vi.fn(),
  enableMobileAccess: vi.fn(),
  disableMobileAccess: vi.fn(),
  createMobilePairToken: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: {
    getMobileAccessStatus: (...args: unknown[]) => mocks.getMobileAccessStatus(...args),
    enableMobileAccess: (...args: unknown[]) => mocks.enableMobileAccess(...args),
    disableMobileAccess: (...args: unknown[]) => mocks.disableMobileAccess(...args),
    createMobilePairToken: (...args: unknown[]) => mocks.createMobilePairToken(...args),
  },
}));

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MobileAccessTab />
    </QueryClientProvider>,
  );
}

const DISABLED_STATUS: MobileAccessStatus = {
  enabled: false,
  state: 'disabled',
  binaryAvailable: true,
  transport: 'embedded',
  systemTailscaleAvailable: false,
  tailnetUrl: null,
  authUrl: null,
  hostname: 'cios',
  error: null,
};

const NEEDS_AUTH_STATUS: MobileAccessStatus = {
  enabled: true,
  state: 'needs_auth',
  binaryAvailable: true,
  transport: 'embedded',
  tailnetUrl: null,
  authUrl: 'https://login.tailscale.com/a/example-auth-123',
  hostname: 'cios',
  error: null,
};

const CONNECTED_STATUS: MobileAccessStatus = {
  enabled: true,
  state: 'connected',
  binaryAvailable: true,
  transport: 'embedded',
  tailnetUrl: 'https://cios.tail12345.ts.net',
  authUrl: null,
  hostname: 'cios',
  error: null,
};

const UNAVAILABLE_STATUS: MobileAccessStatus = {
  enabled: false,
  state: 'unavailable',
  binaryAvailable: false,
  transport: 'none',
  systemTailscaleAvailable: false,
  tailnetUrl: null,
  authUrl: null,
  hostname: 'cios',
  error: null,
};

describe('MobileAccessTab', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('renders disabled state with 3-step stepper and enables Mobile Access when clicked', async () => {
    mocks.getMobileAccessStatus.mockResolvedValue(DISABLED_STATUS);
    mocks.enableMobileAccess.mockResolvedValue({ ...DISABLED_STATUS, enabled: true, state: 'starting' });

    renderTab();
    expect(await screen.findByText('Off')).toBeTruthy();
    expect(screen.getByText(/private, encrypted connection/i)).toBeTruthy();
    expect(screen.getByText('Turn on private tunnel')).toBeTruthy();
    expect(screen.getByText('Sign in to Tailscale')).toBeTruthy();
    expect(screen.getByText('Scan QR on your phone')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Enable Mobile Access' }));
    await waitFor(() => expect(mocks.enableMobileAccess).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('Connecting…')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Turn Off' })).toBeTruthy();
  });

  it('allows enabling when system Tailscale is available even if embedded binary is absent', async () => {
    mocks.getMobileAccessStatus.mockResolvedValue({
      ...DISABLED_STATUS,
      binaryAvailable: false,
      systemTailscaleAvailable: true,
      transport: 'system',
    });
    mocks.enableMobileAccess.mockResolvedValue({
      ...CONNECTED_STATUS,
      binaryAvailable: false,
      systemTailscaleAvailable: true,
      transport: 'system',
    });

    renderTab();
    const enableBtn = await screen.findByRole('button', { name: 'Enable Mobile Access' });
    expect((enableBtn as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(enableBtn);
    await waitFor(() => expect(mocks.enableMobileAccess).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('System Tailscale')).toBeTruthy();
  });

  it('renders needs_auth state with Sign in to Tailscale link and Copy link inside active Step 2', async () => {
    mocks.getMobileAccessStatus.mockResolvedValue(NEEDS_AUTH_STATUS);
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });

    renderTab();
    expect(await screen.findByText('Sign in required')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Turn Off' })).toBeTruthy();

    const link = screen.getByRole('link', { name: 'Sign in to Tailscale' });
    expect(link.getAttribute('href')).toBe('https://login.tailscale.com/a/example-auth-123');
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toContain('noopener');

    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('https://login.tailscale.com/a/example-auth-123'));
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeTruthy();
  });

  it('renders connected two-column workspace, copies private URL, shows 60s QR, and supports Turn Off', async () => {
    mocks.getMobileAccessStatus.mockResolvedValue(CONNECTED_STATUS);
    mocks.createMobilePairToken.mockResolvedValue({
      pairUrl: 'https://cios.tail12345.ts.net/login?pair=tok-abc-1234567890',
      expiresInSeconds: 60,
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    });
    mocks.disableMobileAccess.mockResolvedValue(DISABLED_STATUS);
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });

    renderTab();
    expect(await screen.findByText('Connected')).toBeTruthy();
    expect(screen.getByText('https://cios.tail12345.ts.net')).toBeTruthy();
    expect(screen.getByText('Built-in private tunnel')).toBeTruthy();
    expect(screen.getByText('Encrypted end-to-end')).toBeTruthy();
    expect(screen.getByText('Private to your signed-in devices only')).toBeTruthy();
    expect(screen.getByText('Stops automatically when CIOS closes')).toBeTruthy();
    expect(screen.getByText(/Add to Home Screen/i)).toBeTruthy();

    // Copy private URL
    fireEvent.click(screen.getByRole('button', { name: 'Copy URL' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('https://cios.tail12345.ts.net'));
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeTruthy();

    // Generate 60-second Quick-Pair QR
    fireEvent.click(screen.getByRole('button', { name: 'Show Quick-Pair QR' }));
    await waitFor(() => expect(mocks.createMobilePairToken).toHaveBeenCalledTimes(1));

    const qrImg = await screen.findByRole('img', { name: 'CIOS Mobile Access Quick-Pair QR code' });
    expect(qrImg.tagName.toLowerCase()).toBe('svg');
    expect(qrImg.getAttribute('width')).toBe('184');
    expect(screen.getByText('60s remaining')).toBeTruthy();
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('60');

    // Turn Off kill switch hides QR and returns to Off
    fireEvent.click(screen.getByRole('button', { name: 'Turn Off' }));
    await waitFor(() => expect(mocks.disableMobileAccess).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('Off')).toBeTruthy();
    expect(screen.queryByRole('img', { name: 'CIOS Mobile Access Quick-Pair QR code' })).toBeNull();
  });

  it('counts down the Quick-Pair QR progress bar and swaps to QR expired / Generate new QR at 0s', async () => {
    mocks.getMobileAccessStatus.mockResolvedValue(CONNECTED_STATUS);
    mocks.createMobilePairToken.mockResolvedValue({
      pairUrl: 'https://cios.tail12345.ts.net/login?pair=tok-countdown-test',
      expiresInSeconds: 3,
      expiresAt: new Date(Date.now() + 3000).toISOString(),
    });

    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderTab();
    expect(await screen.findByText('Connected')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Show Quick-Pair QR' }));
    expect(await screen.findByRole('img', { name: 'CIOS Mobile Access Quick-Pair QR code' })).toBeTruthy();
    expect(screen.getByText('3s remaining')).toBeTruthy();
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('3');

    await act(async () => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText('2s remaining')).toBeTruthy();
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('2');

    await act(async () => {
      vi.advanceTimersByTime(2000);
    });
    expect(screen.queryByRole('img', { name: 'CIOS Mobile Access Quick-Pair QR code' })).toBeNull();
    expect(screen.getByText('QR expired')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Generate new QR' })).toBeTruthy();
  });

  it('renders friendly Setup needed state with Download Tailscale + Check again and zero developer jargon', async () => {
    mocks.getMobileAccessStatus.mockResolvedValue(UNAVAILABLE_STATUS);

    const { container } = renderTab();
    expect(await screen.findByText('Setup needed')).toBeTruthy();
    expect(screen.getByText(/install the free Tailscale app on this computer/i)).toBeTruthy();

    const downloadLink = screen.getByRole('link', { name: 'Download Tailscale' });
    expect(downloadLink.getAttribute('href')).toBe('https://tailscale.com/download');
    expect(downloadLink.getAttribute('target')).toBe('_blank');
    expect(downloadLink.getAttribute('rel')).toContain('noopener');

    expect(screen.queryByRole('button', { name: 'Enable Mobile Access' })).toBeNull();

    // Consumer UX invariant: zero developer jargon anywhere on screen
    const pageText = (container.textContent ?? '').toLowerCase();
    expect(pageText).not.toContain('npm run');
    expect(pageText).not.toContain('development checkout');
    expect(pageText).not.toContain('cios-tailnet');

    // Check again refetches status
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await waitFor(() => expect(mocks.getMobileAccessStatus).toHaveBeenCalledTimes(2));
  });
});

describe('QrCodeSvg & QR encoder', () => {
  it('generates a valid QR matrix with 3 finder patterns, timing patterns, and dark module', () => {
    const url = 'https://cios-dev.tail12345.ts.net/login?pair=0123456789abcdef0123456789abcdef';
    const { version, size, modules } = encodeQrMatrix(url);

    expect(version).toBeGreaterThanOrEqual(4);
    expect(version).toBeLessThanOrEqual(8);
    expect(size).toBe(version * 4 + 17);
    expect(modules.length).toBe(size * size);

    const at = (r: number, c: number) => modules[r * size + c];

    // Check all three 7x7 finder patterns (top-left, top-right, bottom-left)
    const finderOrigins: Array<[number, number]> = [
      [0, 0],
      [0, size - 7],
      [size - 7, 0],
    ];
    for (const [top, left] of finderOrigins) {
      for (let dr = 0; dr < 7; dr += 1) {
        for (let dc = 0; dc < 7; dc += 1) {
          const onBorder = dr === 0 || dr === 6 || dc === 0 || dc === 6;
          const inCenter = dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4;
          const expected = onBorder || inCenter ? 1 : 0;
          expect(at(top + dr, left + dc)).toBe(expected);
        }
      }
    }

    // Check 1-module white separator adjacent to top-left finder
    for (let i = 0; i <= 7; i += 1) {
      expect(at(7, i)).toBe(0);
      expect(at(i, 7)).toBe(0);
    }

    // Check alternating timing patterns on row 6 and col 6
    for (let i = 8; i < size - 8; i += 1) {
      expect(at(6, i)).toBe(i % 2 === 0 ? 1 : 0);
      expect(at(i, 6)).toBe(i % 2 === 0 ? 1 : 0);
    }

    // Check mandatory dark module at (size - 8, 8)
    expect(at(size - 8, 8)).toBe(1);
  });

  it('renders an accessible SVG with crisp black path over a white quiet zone', () => {
    const { container } = render(
      <QrCodeSvg
        value="https://cios.tail12345.ts.net/login?pair=tok-123"
        size={200}
        label="Quick-pair QR"
      />,
    );
    const svg = screen.getByRole('img', { name: 'Quick-pair QR' });
    expect(svg.getAttribute('width')).toBe('200');
    expect(svg.getAttribute('height')).toBe('200');
    const bgRect = container.querySelector('rect');
    expect(bgRect?.getAttribute('fill')).toBe('#FFFFFF');
    const path = container.querySelector('path');
    expect(path?.getAttribute('fill')).toBe('#000000');
    expect((path?.getAttribute('d') ?? '').length).toBeGreaterThan(100);
  });
});
