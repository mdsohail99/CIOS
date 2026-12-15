import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../lib/api';
import { CiosMark } from '../components/icons/cios-mark';
import { clearLegacyJwtTokens, useAppStore } from '../store/app-store';
import type { AuthProviderInfo, AuthSessionResponse, User } from '../lib/types';

export type AuthMode = 'signin' | 'signup';

/** Login / Sign-up page (ADR-027): provider-aware. Local installs offer
 * both Sign in and Create account; an install that chose Clerk or Auth0
 * shows that provider's sign-in button instead, and returns here with a
 * short-lived exchange token that is swapped for an HttpOnly cookie session. */
export function LoginPage({ initialMode = 'signin' }: { initialMode?: AuthMode }) {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const [mode, setMode] = useState<AuthMode>(() => (params.get('mode') === 'signup' ? 'signup' : initialMode));
  const [name, setName] = useState('');
  const [profileName, setProfileName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [provider, setProvider] = useState<AuthProviderInfo | null>(null);
  const [providerError, setProviderError] = useState(false);
  const [showLocalForm, setShowLocalForm] = useState(false);
  const [exchangeState, setExchangeState] = useState<'idle' | 'exchanging' | 'failed'>('idle');
  const [pairState, setPairState] = useState<'idle' | 'pairing' | 'failed'>('idle');
  const pairStartedRef = useRef(false);
  const navigate = useNavigate();
  const setAuthUser = useAppStore((s) => s.setAuthUser);

  const hydrateSession = useCallback(async (res: AuthSessionResponse) => {
    clearLegacyJwtTokens();
    let sessionUser: User | null = res.user
      ? {
          ...res.user,
          onboardingComplete: res.onboardingComplete ?? res.user.onboardingComplete,
          missingProfileFields: res.missingProfileFields ?? res.user.missingProfileFields,
        }
      : null;
    if (!sessionUser && typeof api.getMe === 'function') {
      try {
        sessionUser = await api.getMe();
      } catch { /* RequireAuth will probe /auth/me if needed */ }
    }
    if (sessionUser) {
      setAuthUser(sessionUser);
    } else {
      useAppStore.setState({ user: null, authChecked: false });
    }
  }, [setAuthUser]);

  useEffect(() => {
    let cancelled = false;
    api.getAuthProvider?.()
      .then((info) => { if (!cancelled) setProvider(info); })
      .catch(() => { if (!cancelled) setProviderError(true); });
    return () => { cancelled = true; };
  }, []);

  // Return from the provider's hosted sign-in: swap the exchange
  // token for an HttpOnly cookie session (single-use; a replayed link fails here).
  useEffect(() => {
    const exchange = params.get('exchange');
    const failed = params.get('error');
    if (failed === 'provider_signin_failed') {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- surfaces a redirect-return error from the URL once on arrival
      setError(t('auth.providerSignInFailed'));
      setShowLocalForm(true);
      return;
    }
    if (!exchange || exchangeState !== 'idle') return;
    setExchangeState('exchanging');
    api.exchangeExternalToken?.(exchange)
      .then(async (res) => {
        await hydrateSession(res);
        navigate(res.onboardingComplete === false ? '/?onboarding=1' : '/');
      })
      .catch(() => { setExchangeState('failed'); setError(t('auth.exchangeFailed')); });
  }, [params, exchangeState, navigate, hydrateSession, t]);

  // One-tap phone quick-pair from CIOS Desktop Settings -> Mobile Access QR code.
  // Immediately scrubs ?pair= from browser history before exchanging the single-use token.
  useEffect(() => {
    const pairToken = params.get('pair');
    if (!pairToken || pairStartedRef.current) return;
    pairStartedRef.current = true;
    try {
      window.history.replaceState({}, '', '/login');
    } catch { /* ignore history API restrictions */ }
    setPairState('pairing');
    api.exchangeMobilePairToken?.(pairToken)
      .then(async (res) => {
        await hydrateSession(res);
        navigate(res.onboardingComplete === false ? '/?onboarding=1' : '/', { replace: true });
      })
      .catch(() => {
        setPairState('failed');
        setShowLocalForm(true);
        setError(t('auth.quickPairFailed'));
      });
  }, [params, navigate, hydrateSession, t]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    setPairState('idle');
    if (mode === 'signup' && !name.trim()) {
      setError(t('auth.enterNameError'));
      return;
    }
    if (mode === 'signup' && password.length < 8) {
      setError(t('auth.passwordLengthError'));
      return;
    }
    setPending(true);
    try {
      if (mode === 'signup') {
        const res = await api.register(
          email.trim(),
          password,
          name.trim(),
          profileName.trim() || undefined,
        );
        await hydrateSession(res);
        try { sessionStorage.removeItem('cios-onboarding-dismissed'); } catch { /* ignore */ }
        navigate(res.onboardingComplete === false ? '/?onboarding=1' : '/');
      } else {
        const res = await api.login(email.trim(), password);
        await hydrateSession(res);
        navigate(res.onboardingComplete === false ? '/?onboarding=1' : '/');
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : (mode === 'signup' ? t('auth.couldNotCreateAccount') : t('auth.signInFailed')));
    } finally {
      setPending(false);
    }
  }

  const isExternal = provider !== null && provider.provider !== 'local';
  const providerName = provider?.provider === 'clerk' ? 'Clerk' : provider?.provider === 'auth0' ? 'Auth0' : '';
  const providerReady = isExternal && provider.status === 'configured';
  const showForm = !isExternal || showLocalForm;
  const canCreateLocal = !isExternal;

  function switchMode(next: AuthMode) {
    setMode(next);
    setError('');
    setPairState('idle');
  }

  // Standalone centred sign-in / sign-up card (Wave 5 QA MED-3): no app shell.
  return (
    <div className="flex min-h-screen items-center justify-center px-4 py-12">
      <div className="w-full max-w-md">
        <p className="flex items-center justify-center gap-2 text-xl font-bold text-ink" aria-label={t('auth.brand')}>
          <CiosMark size={36} />
          <span>{t('auth.brand')}</span>
        </p>
        <h1 className="mt-6 text-center text-2xl font-bold text-ink">
          {mode === 'signup' && canCreateLocal ? t('auth.createAccountHeading') : t('auth.signInHeading')}
        </h1>
        {exchangeState === 'exchanging' || pairState === 'pairing' ? (
          <p role="status" className="mt-6 text-center text-sm text-muted">
            {pairState === 'pairing' ? t('auth.quickPairSigningIn') : t('auth.finishingSignIn')}
          </p>
        ) : (
          <>
            {pairState === 'failed' && error && (
              <div
                role="alert"
                className="mt-6 rounded-lg border px-4 py-3 text-sm"
                style={{
                  background: 'var(--color-error-bg)',
                  color: 'var(--color-error)',
                  borderColor: 'var(--color-error)',
                }}
              >
                {error}
              </div>
            )}
            {providerError && <p className="mt-6 text-sm text-muted">{t('auth.providerCheckError')}</p>}
            {isExternal && !providerError && (
              <div className="card mt-6 space-y-4 p-5">
                <p className="text-sm text-muted">{t('auth.externalProviderInfo', { provider: providerName })}</p>
                {!providerReady && (
                  <p role="alert" className="text-sm" style={{ color: 'var(--color-error)' }}>
                    {provider.status === 'not_configured'
                      ? t('auth.providerNotConfigured', { provider: providerName })
                      : t('auth.providerMisconfigured', { provider: providerName, detail: provider.detail })}
                  </p>
                )}
                <button
                  type="button" className="btn-primary w-full" disabled={!providerReady}
                  onClick={() => { if (provider.authorizeUrl) window.location.href = provider.authorizeUrl; }}
                >
                  {t('auth.continueWith', { provider: providerName })}
                </button>
                <button type="button" className="btn-secondary w-full" onClick={() => { setShowLocalForm((v) => !v); setMode('signin'); }}>
                  {showLocalForm ? t('auth.hideLocalForm') : t('auth.useEmailPassword')}
                </button>
              </div>
            )}
            {showForm && (
              <div className="card mt-6 p-5">
                {canCreateLocal && (
                  <div role="tablist" aria-label={t('auth.accountModeLabel')} className="mb-4 grid grid-cols-2 gap-1 rounded-lg p-1" style={{ background: 'var(--color-surface-muted)' }}>
                    <button
                      type="button" role="tab" aria-selected={mode === 'signin'}
                      className="min-h-touch rounded-md px-3 py-2 text-sm font-semibold"
                      style={mode === 'signin' ? { background: 'var(--color-surface)', color: 'var(--color-ink)' } : { color: 'var(--color-muted)' }}
                      onClick={() => switchMode('signin')}
                    >
                      {t('auth.signInTab')}
                    </button>
                    <button
                      type="button" role="tab" aria-selected={mode === 'signup'}
                      className="min-h-touch rounded-md px-3 py-2 text-sm font-semibold"
                      style={mode === 'signup' ? { background: 'var(--color-surface)', color: 'var(--color-ink)' } : { color: 'var(--color-muted)' }}
                      onClick={() => switchMode('signup')}
                    >
                      {t('auth.createAccountTab')}
                    </button>
                  </div>
                )}
                <form onSubmit={submit} className="space-y-4">
                  {mode === 'signup' && canCreateLocal && (
                    <>
                      <div>
                        <label htmlFor="name" className="text-sm font-semibold text-ink">{t('auth.nameLabel')}</label>
                        <input id="name" className="input mt-1" type="text" required autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} placeholder={t('auth.namePlaceholder')} />
                      </div>
                      <div>
                        <label htmlFor="profile-name" className="text-sm font-semibold text-ink">{t('auth.firstProfileLabel')}</label>
                        <input id="profile-name" className="input mt-1" type="text" value={profileName} onChange={(e) => setProfileName(e.target.value)} placeholder={t('auth.firstProfilePlaceholder')} />
                      </div>
                    </>
                  )}
                  <div>
                    <label htmlFor="email" className="text-sm font-semibold text-ink">{t('auth.emailLabel')}</label>
                    <input id="email" dir="ltr" className="input mt-1" type="email" required autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} />
                  </div>
                  <div>
                    <label htmlFor="password" className="text-sm font-semibold text-ink">{t('auth.passwordLabel')}</label>
                    <input
                      id="password" className="input mt-1" type="password" required
                      minLength={mode === 'signup' ? 8 : undefined}
                      autoComplete={mode === 'signup' ? 'new-password' : 'current-password'}
                      value={password} onChange={(e) => setPassword(e.target.value)}
                    />
                    {mode === 'signup' && canCreateLocal && (
                      <p className="mt-1 text-xs text-muted">{t('auth.passwordHint')}</p>
                    )}
                  </div>
                  {error && pairState !== 'failed' && <p role="alert" className="text-sm" style={{ color: 'var(--color-error)' }}>{error}</p>}
                  <button type="submit" className="btn-primary w-full" disabled={pending}>
                    {pending ? (mode === 'signup' ? t('auth.creatingAccount') : t('auth.signingIn')) : (mode === 'signup' && canCreateLocal ? t('auth.createAccountButton') : t('auth.signInButton'))}
                  </button>
                </form>
              </div>
            )}
            {isExternal && !showLocalForm && error && pairState !== 'failed' && <p role="alert" className="mt-3 text-sm" style={{ color: 'var(--color-error)' }}>{error}</p>}
          </>
        )}
      </div>
    </div>
  );
}
