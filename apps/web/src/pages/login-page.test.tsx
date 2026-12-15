import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { LoginPage } from './login-page';
import { useAppStore } from '../store/app-store';

const mocks = vi.hoisted(() => ({
  getAuthProvider: vi.fn(), login: vi.fn(), register: vi.fn(), exchangeExternalToken: vi.fn(), exchangeMobilePairToken: vi.fn(), getMe: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    getAuthProvider: (...args: unknown[]) => mocks.getAuthProvider(...args),
    login: (...args: unknown[]) => mocks.login(...args),
    register: (...args: unknown[]) => mocks.register(...args),
    exchangeExternalToken: (...args: unknown[]) => mocks.exchangeExternalToken(...args),
    exchangeMobilePairToken: (...args: unknown[]) => mocks.exchangeMobilePairToken(...args),
    getMe: (...args: unknown[]) => mocks.getMe(...args),
  },
}));

const LOCAL = {
  provider: 'local', source: 'default', status: 'configured',
  detail: 'Email and password sign-in on this install.',
  clerk: { issuer: '', jwksUrl: '', clientId: '', hasSecretKey: false },
  auth0: { domain: '', audience: '', jwksUrl: '', clientId: '', hasClientSecret: false },
  redirectUri: '', authorizeUrl: null,
};
const CLERK = {
  ...LOCAL, provider: 'clerk', source: 'setup', status: 'configured',
  detail: 'Clerk is set up.',
  clerk: { issuer: 'https://fixture.clerk.accounts.dev', jwksUrl: '', clientId: 'fixture-client', hasSecretKey: true },
  authorizeUrl: '/auth/clerk/authorize',
};

function renderLogin(path = '/login') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/" element={<p>Home</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('LoginPage — provider-aware sign-in (ADR-027)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    useAppStore.setState({ user: null, authChecked: false });
    mocks.getAuthProvider.mockResolvedValue(LOCAL);
    mocks.getMe.mockResolvedValue({ id: 'u1', email: 'a@example.com', name: 'Alex', createdAt: '2026-12-01' });
    mocks.login.mockResolvedValue({ accessToken: 'a1', refreshToken: 'r1', expiresInSeconds: 900 });
    mocks.register.mockResolvedValue({
      accessToken: 'a3', refreshToken: 'r3', expiresInSeconds: 900, onboardingComplete: false,
      user: { id: 'u3', email: 'ada@example.com', name: 'Ada', createdAt: '2026-12-01' },
    });
    mocks.exchangeExternalToken.mockResolvedValue({ accessToken: 'a2', refreshToken: 'r2', expiresInSeconds: 900 });
    mocks.exchangeMobilePairToken.mockResolvedValue({
      accessToken: 'a4', refreshToken: 'r4', expiresInSeconds: 900,
      user: { id: 'u4', email: 'mobile@example.com', name: 'Mobile User', createdAt: '2026-12-01' },
    });
  });

  afterEach(() => {
    localStorage.clear();
    useAppStore.setState({ user: null, authChecked: false });
  });

  it('local provider shows the email/password form and signs in without storing JWTs in localStorage', async () => {
    localStorage.setItem('cios-access-token', 'stale-jwt');
    localStorage.setItem('cios-refresh-token', 'stale-rt');
    renderLogin();
    await screen.findByLabelText('Email');
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'a@example.com' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'Password12345' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() => expect(mocks.login).toHaveBeenCalledWith('a@example.com', 'Password12345'));
    expect(await screen.findByText('Home')).toBeTruthy();
    expect(localStorage.getItem('cios-access-token')).toBeNull();
    expect(localStorage.getItem('cios-refresh-token')).toBeNull();
    expect(useAppStore.getState().user?.email).toBe('a@example.com');
  });

  it('external provider shows its sign-in button and hides the form until the fallback is chosen', async () => {
    mocks.getAuthProvider.mockResolvedValue(CLERK);
    renderLogin();
    const button = await screen.findByRole('button', { name: 'Continue with Clerk' });
    expect(button).toBeEnabled();
    expect(screen.queryByLabelText('Email')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Use email and password instead' }));
    expect(await screen.findByLabelText('Email')).toBeTruthy();
  });

  it('external provider that is not set up says so honestly and disables its button', async () => {
    mocks.getAuthProvider.mockResolvedValue({ ...CLERK, status: 'not_configured', detail: 'No Clerk issuer is set.' });
    renderLogin();
    const button = await screen.findByRole('button', { name: 'Continue with Clerk' });
    expect(button).toBeDisabled();
    expect(await screen.findByText(/isn't set up yet/)).toBeTruthy();
  });

  it('an exchange token from the provider callback establishes cookie session without localStorage JWTs', async () => {
    renderLogin('/login?exchange=ex-123');
    await waitFor(() => expect(mocks.exchangeExternalToken).toHaveBeenCalledWith('ex-123'));
    expect(await screen.findByText('Home')).toBeTruthy();
    expect(localStorage.getItem('cios-access-token')).toBeNull();
    expect(localStorage.getItem('cios-refresh-token')).toBeNull();
    expect(useAppStore.getState().user?.email).toBe('a@example.com');
  });

  it('a failed provider sign-in shows the failure and offers email and password', async () => {
    mocks.getAuthProvider.mockResolvedValue(CLERK);
    renderLogin('/login?error=provider_signin_failed');
    expect(await screen.findByText(/Sign-in with the provider failed/)).toBeTruthy();
    expect(await screen.findByLabelText('Email')).toBeTruthy();
  });

  it('local provider allows creating an account with required name and 8+ char password without storing JWTs in localStorage', async () => {
    renderLogin();
    const createTab = await screen.findByRole('tab', { name: 'Create account' });
    fireEvent.click(createTab);
    expect(screen.getByRole('heading', { name: 'Create your account.' })).toBeTruthy();
    expect((screen.getByLabelText('Name') as HTMLInputElement).required).toBe(true);
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'ada@example.com' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'simplepass' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }));
    expect(mocks.register).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }));
    expect(await screen.findByText('Please enter your name.')).toBeTruthy();
    expect(mocks.register).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ada' } });
    fireEvent.change(screen.getByLabelText('First career profile (optional)'), { target: { value: 'Backend' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'short' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }));
    expect(await screen.findByText('Password must be at least 8 characters.')).toBeTruthy();
    expect(mocks.register).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'simplepass' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }));
    await waitFor(() => expect(mocks.register).toHaveBeenCalledWith('ada@example.com', 'simplepass', 'Ada', 'Backend'));
    expect(await screen.findByText('Home')).toBeTruthy();
    expect(localStorage.getItem('cios-access-token')).toBeNull();
    expect(localStorage.getItem('cios-refresh-token')).toBeNull();
    expect(useAppStore.getState().user?.email).toBe('ada@example.com');
  });

  it('external provider does not expose local Create account tab', async () => {
    mocks.getAuthProvider.mockResolvedValue(CLERK);
    renderLogin();
    await screen.findByRole('button', { name: 'Continue with Clerk' });
    expect(screen.queryByRole('tab', { name: 'Create account' })).toBeNull();
  });

  it('quick-pair ?pair=tok-123 scrubs browser URL, exchanges token, sets user, and navigates to /', async () => {
    const replaceStateSpy = vi.spyOn(window.history, 'replaceState');
    renderLogin('/login?pair=tok-123');
    await waitFor(() => expect(replaceStateSpy).toHaveBeenCalledWith({}, '', '/login'));
    await waitFor(() => expect(mocks.exchangeMobilePairToken).toHaveBeenCalledWith('tok-123'));
    expect(await screen.findByText('Home')).toBeTruthy();
    expect(useAppStore.getState().user?.email).toBe('mobile@example.com');
    replaceStateSpy.mockRestore();
  });

  it('expired or invalid quick-pair token shows friendly error banner while keeping standard login form usable', async () => {
    const replaceStateSpy = vi.spyOn(window.history, 'replaceState');
    mocks.exchangeMobilePairToken.mockRejectedValueOnce(new Error('Token expired'));
    renderLogin('/login?pair=expired-tok');
    await waitFor(() => expect(replaceStateSpy).toHaveBeenCalledWith({}, '', '/login'));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('This quick-pair QR code has expired or was already used.');
    // Standard login form remains usable after failed quick-pair
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'a@example.com' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'Password12345' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() => expect(mocks.login).toHaveBeenCalledWith('a@example.com', 'Password12345'));
    expect(await screen.findByText('Home')).toBeTruthy();
    replaceStateSpy.mockRestore();
  });
});
