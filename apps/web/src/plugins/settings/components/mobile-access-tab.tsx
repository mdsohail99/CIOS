import { useCallback, useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import { safeHttpUrl } from '../../../lib/safe-url';
import type { MobileAccessState, MobileAccessStatus, MobilePairTokenOut } from '../../../lib/types';
import { UiIcon } from '../../../components/icons/ui-icon';
import { QrCodeSvg } from '../../../components/qr-code-svg';

const TAILSCALE_DOWNLOAD_URL = 'https://tailscale.com/download';

type Tone = 'success' | 'warning' | 'error' | 'neutral';
type StepStatus = 'done' | 'active' | 'upcoming';

const TONE_STYLES: Record<Tone, { bg: string; fg: string; dot: string }> = {
  success: { bg: 'var(--color-success-bg)', fg: 'var(--color-success)', dot: 'var(--color-success)' },
  warning: { bg: 'var(--color-warning-bg)', fg: 'var(--color-warning)', dot: 'var(--color-warning)' },
  error: { bg: 'var(--color-error-bg)', fg: 'var(--color-error)', dot: 'var(--color-error)' },
  neutral: { bg: 'var(--color-surface-muted)', fg: 'var(--color-muted)', dot: 'var(--color-muted)' },
};

function stateTone(state: MobileAccessState): Tone {
  switch (state) {
    case 'connected':
      return 'success';
    case 'starting':
    case 'needs_auth':
    case 'unavailable':
      return 'warning';
    case 'error':
      return 'error';
    case 'disabled':
    default:
      return 'neutral';
  }
}

function StatusPill({ label, tone }: { label: string; tone: Tone }) {
  const s = TONE_STYLES[tone];
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold"
      style={{ background: s.bg, color: s.fg }}
    >
      <span
        aria-hidden="true"
        className="rounded-full"
        style={{ width: 6, height: 6, background: s.dot }}
      />
      {label}
    </span>
  );
}

function SmartphoneIcon() {
  return (
    <svg width={20} height={20} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <rect x="6" y="2" width="12" height="20" rx="2.5" />
      <path d="M11 18h2" />
    </svg>
  );
}

function LockIcon() {
  return (
    <svg width={15} height={15} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.85} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" className="shrink-0">
      <rect x="5" y="11" width="14" height="10" rx="2" />
      <path d="M8 11V7a4 4 0 0 1 8 0v4" />
    </svg>
  );
}

function PowerIcon() {
  return (
    <svg width={15} height={15} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.85} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" className="shrink-0">
      <path d="M12 3v8" />
      <path d="M18.36 6.64a9 9 0 1 1-12.73 0" />
    </svg>
  );
}

function ExternalLinkIcon() {
  return (
    <svg width={14} height={14} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.9} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" className="shrink-0">
      <path d="M14 5h5v5" />
      <path d="M10 14L19 5" />
      <path d="M19 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h4" />
    </svg>
  );
}

function CopyIcon() {
  return (
    <svg width={14} height={14} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.9} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" className="shrink-0">
      <rect x="9" y="9" width="11" height="11" rx="2" />
      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
    </svg>
  );
}

function RefreshIcon() {
  return (
    <svg width={14} height={14} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.9} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" className="shrink-0">
      <path d="M21 12a9 9 0 1 1-2.64-6.36" />
      <path d="M21 3v6h-6" />
    </svg>
  );
}

function QrGlyphIcon() {
  return (
    <svg width={28} height={28} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" className="shrink-0">
      <rect x="3" y="3" width="7" height="7" rx="1" />
      <rect x="14" y="3" width="7" height="7" rx="1" />
      <rect x="3" y="14" width="7" height="7" rx="1" />
      <path d="M14 14h3v3h-3zM19 19h2v2h-2zM14 20h2M20 14v2" />
    </svg>
  );
}

function StepCircle({ stepNumber, status }: { stepNumber: number; status: StepStatus }) {
  const style =
    status === 'done'
      ? { background: 'var(--color-success)', color: '#ffffff' }
      : status === 'active'
        ? { background: 'var(--color-primary-fill, var(--color-primary))', color: 'var(--color-on-primary-fill, var(--color-on-primary))' }
        : { background: 'var(--color-surface-muted)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' };

  return (
    <span
      aria-hidden="true"
      className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold"
      style={style}
    >
      {status === 'done' ? <UiIcon name="check" size={14} /> : stepNumber}
    </span>
  );
}

export function MobileAccessTab() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [actionError, setActionError] = useState('');
  const [copiedTarget, setCopiedTarget] = useState<'auth' | 'url' | null>(null);
  const [pairToken, setPairToken] = useState<MobilePairTokenOut | null>(null);
  const [pairDuration, setPairDuration] = useState(60);
  const [remainingSeconds, setRemainingSeconds] = useState(0);

  const statusQuery = useQuery<MobileAccessStatus | null>({
    queryKey: ['mobile-access-status'],
    enabled: typeof api.getMobileAccessStatus === 'function',
    queryFn: async () => {
      if (typeof api.getMobileAccessStatus !== 'function') return null;
      return api.getMobileAccessStatus();
    },
    refetchInterval: (query) => {
      const st = query.state.data?.state;
      return st === 'starting' || st === 'needs_auth' ? 2000 : false;
    },
  });

  const status = statusQuery.data;
  const activePairToken = status?.state === 'connected' ? pairToken : null;

  // Live 1-second countdown while a Quick-Pair QR is active.
  useEffect(() => {
    if (!activePairToken || remainingSeconds <= 0) return;
    const timer = window.setInterval(() => {
      setRemainingSeconds((prev) => (prev <= 1 ? 0 : prev - 1));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [activePairToken, remainingSeconds]);

  // Reset "Copied" button feedback after 2 seconds.
  useEffect(() => {
    if (!copiedTarget) return;
    const timer = window.setTimeout(() => setCopiedTarget(null), 2000);
    return () => window.clearTimeout(timer);
  }, [copiedTarget]);

  const enableMutation = useMutation({
    mutationFn: () => api.enableMobileAccess(),
    onSuccess: (next) => {
      setActionError('');
      qc.setQueryData(['mobile-access-status'], next);
    },
    onError: (err) => {
      setActionError(err instanceof ApiError ? err.message : t('settings.mobile.enableError'));
    },
  });

  const disableMutation = useMutation({
    mutationFn: () => api.disableMobileAccess(),
    onSuccess: (next) => {
      setActionError('');
      setPairToken(null);
      setRemainingSeconds(0);
      qc.setQueryData(['mobile-access-status'], next);
    },
    onError: (err) => {
      setActionError(err instanceof ApiError ? err.message : t('settings.mobile.disableError'));
    },
  });

  const pairMutation = useMutation({
    mutationFn: () => api.createMobilePairToken(),
    onSuccess: (res) => {
      setActionError('');
      const duration = Math.max(1, Math.round(res.expiresInSeconds || 60));
      setPairToken(res);
      setPairDuration(duration);
      setRemainingSeconds(duration);
    },
    onError: (err) => {
      setActionError(err instanceof ApiError ? err.message : t('settings.mobile.pairError'));
    },
  });

  const copyText = useCallback(async (text: string, target: 'auth' | 'url') => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedTarget(target);
    } catch {
      setActionError(t('settings.mobile.copyError'));
    }
  }, [t]);

  const isBusy = enableMutation.isPending || disableMutation.isPending;
  const isActiveState = status?.state === 'starting' || status?.state === 'needs_auth' || status?.state === 'connected';
  const canEnable = Boolean(status && (status.binaryAvailable || status.systemTailscaleAvailable));
  const qrExpired = activePairToken !== null && remainingSeconds <= 0;
  const qrProgressPct = Math.max(0, Math.min(100, Math.round((remainingSeconds / Math.max(1, pairDuration)) * 100)));

  const step1Status: StepStatus =
    status?.state === 'needs_auth' || status?.state === 'connected' ? 'done' : 'active';
  const step2Status: StepStatus =
    status?.state === 'connected' ? 'done' : status?.state === 'needs_auth' ? 'active' : 'upcoming';
  const step3Status: StepStatus =
    status?.state === 'connected' ? 'active' : 'upcoming';

  const transportLabel =
    status?.transport === 'embedded'
      ? t('settings.mobile.transportEmbedded')
      : status?.transport === 'system'
        ? t('settings.mobile.transportSystem')
        : null;

  return (
    <div className="space-y-5">
      {/* 1. Hero Header Card */}
      <section className="card p-5" aria-labelledby="mobile-access-heading">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex min-w-0 flex-1 items-start gap-3.5">
            <div
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border"
              style={{
                background: 'var(--color-primary-subtle)',
                borderColor: 'var(--color-primary-border)',
                color: 'var(--color-primary)',
              }}
            >
              <SmartphoneIcon />
            </div>

            <div className="min-w-0 max-w-2xl">
              <div className="flex flex-wrap items-center gap-2.5">
                <h2 id="mobile-access-heading" className="text-lg font-semibold text-ink">
                  {t('settings.mobile.heading')}
                </h2>
                {status && (
                  <StatusPill
                    label={t(`settings.mobile.states.${status.state}`, { defaultValue: status.state })}
                    tone={stateTone(status.state)}
                  />
                )}
              </div>
              <p className="mt-1 text-sm text-muted">
                {t('settings.mobile.intro')}
              </p>
            </div>
          </div>

          {status && (
            <div className="flex shrink-0 flex-wrap items-center gap-2">
              {status.state === 'unavailable' ? (
                <>
                  <a
                    href={TAILSCALE_DOWNLOAD_URL}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="btn-primary min-h-touch"
                  >
                    <span>{t('settings.mobile.downloadTailscaleButton')}</span>
                    <ExternalLinkIcon />
                  </a>
                  <button
                    type="button"
                    className="btn-secondary min-h-touch"
                    disabled={statusQuery.isFetching}
                    onClick={() => { void statusQuery.refetch(); }}
                  >
                    <RefreshIcon />
                    <span>
                      {statusQuery.isFetching
                        ? t('settings.mobile.checkingAgain')
                        : t('settings.mobile.checkAgainButton')}
                    </span>
                  </button>
                </>
              ) : isActiveState ? (
                <button
                  type="button"
                  className="btn-secondary min-h-touch"
                  style={{
                    borderColor: 'var(--color-error)',
                    color: 'var(--color-error)',
                  }}
                  disabled={isBusy}
                  onClick={() => disableMutation.mutate()}
                >
                  {disableMutation.isPending ? t('settings.mobile.turningOff') : t('settings.mobile.turnOffButton')}
                </button>
              ) : (
                <button
                  type="button"
                  className="btn-primary min-h-touch"
                  disabled={isBusy || !canEnable}
                  onClick={() => enableMutation.mutate()}
                >
                  {enableMutation.isPending ? t('settings.mobile.enabling') : t('settings.mobile.enableButton')}
                </button>
              )}
            </div>
          )}
        </div>

        {statusQuery.isLoading && (
          <p role="status" className="mt-4 text-sm text-muted">
            {t('settings.mobile.loading')}
          </p>
        )}

        {statusQuery.isError && (
          <div
            role="alert"
            className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border px-4 py-3 text-sm"
            style={{
              background: 'var(--color-error-bg)',
              color: 'var(--color-error)',
              borderColor: 'var(--color-error)',
            }}
          >
            <span>{t('settings.mobile.loadError')}</span>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => { void statusQuery.refetch(); }}
            >
              {t('common.retry')}
            </button>
          </div>
        )}

        {actionError && (
          <p
            role="alert"
            className="mt-4 rounded-lg border px-4 py-3 text-sm"
            style={{
              background: 'var(--color-error-bg)',
              color: 'var(--color-error)',
              borderColor: 'var(--color-error)',
            }}
          >
            {actionError}
          </p>
        )}

        {status?.state === 'error' && (
          <div
            role="alert"
            className="mt-4 rounded-lg border px-4 py-3 text-sm"
            style={{
              background: 'var(--color-error-bg)',
              color: 'var(--color-error)',
              borderColor: 'var(--color-error)',
            }}
          >
            {status.error || t('settings.mobile.genericError')}
          </div>
        )}

        {/* Friendly Setup State (state === 'unavailable') */}
        {status?.state === 'unavailable' && (
          <div className="mt-5 border-t border-border pt-4">
            <div className="rounded-xl border border-border bg-surface-muted p-4">
              <h3 className="text-sm font-semibold text-ink">
                {t('settings.mobile.unavailableTitle')}
              </h3>
              <p className="mt-1.5 text-sm text-muted">
                {t('settings.mobile.unavailableBody')}
              </p>
            </div>
          </div>
        )}
      </section>

      {/* 2. Clean 3-Step Visual Stepper */}
      {status && status.state !== 'unavailable' && (
        <ol
          aria-label={t('settings.mobile.stepsAriaLabel')}
          className="grid gap-3 md:grid-cols-3"
        >
          {/* Step 1 — Turn on private tunnel */}
          <li
            aria-current={step1Status === 'active' ? 'step' : undefined}
            className="card flex flex-col gap-2 p-4"
            style={
              step1Status === 'active'
                ? { borderColor: 'var(--color-primary-border)', background: 'var(--color-surface)' }
                : undefined
            }
          >
            <div className="flex items-center gap-2.5">
              <StepCircle stepNumber={1} status={step1Status} />
              <span className="text-sm font-semibold text-ink">
                {t('settings.mobile.step1Title')}
              </span>
            </div>
            <p
              role={status.state === 'starting' ? 'status' : undefined}
              className="text-xs text-muted"
            >
              {status.state === 'starting'
                ? t('settings.mobile.step1Starting')
                : t('settings.mobile.step1Desc')}
            </p>
          </li>

          {/* Step 2 — Sign in to Tailscale */}
          <li
            aria-current={step2Status === 'active' ? 'step' : undefined}
            className="card flex flex-col gap-2 p-4"
            style={
              step2Status === 'active'
                ? { borderColor: 'var(--color-warning)', background: 'var(--color-warning-bg)' }
                : undefined
            }
          >
            <div className="flex items-center gap-2.5">
              <StepCircle stepNumber={2} status={step2Status} />
              <span className="text-sm font-semibold text-ink">
                {t('settings.mobile.step2Title')}
              </span>
            </div>
            <p className="text-xs text-muted">
              {status.state === 'needs_auth'
                ? t('settings.mobile.step2ActiveDesc')
                : t('settings.mobile.step2Desc')}
            </p>

            {status.state === 'needs_auth' && (
              <div className="mt-1 flex flex-wrap items-center gap-2 pt-1">
                {safeHttpUrl(status.authUrl) ? (
                  <>
                    <a
                      href={safeHttpUrl(status.authUrl)!}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn-primary min-h-touch"
                    >
                      <span>{t('settings.mobile.signInTailscale')}</span>
                      <ExternalLinkIcon />
                    </a>
                    <button
                      type="button"
                      className="btn-secondary min-h-touch"
                      onClick={() => { void copyText(status.authUrl!, 'auth'); }}
                    >
                      {copiedTarget === 'auth' ? <UiIcon name="check" size={14} /> : <CopyIcon />}
                      <span>{copiedTarget === 'auth' ? t('settings.mobile.copied') : t('settings.mobile.copyLink')}</span>
                    </button>
                  </>
                ) : (
                  <p role="status" className="text-xs font-medium text-ink">
                    {t('settings.mobile.step2WaitingLink')}
                  </p>
                )}
              </div>
            )}
          </li>

          {/* Step 3 — Scan QR on your phone */}
          <li
            aria-current={step3Status === 'active' ? 'step' : undefined}
            className="card flex flex-col gap-2 p-4"
            style={
              step3Status === 'active'
                ? { borderColor: 'var(--color-primary-border)', background: 'var(--color-surface)' }
                : undefined
            }
          >
            <div className="flex items-center gap-2.5">
              <StepCircle stepNumber={3} status={step3Status} />
              <span className="text-sm font-semibold text-ink">
                {t('settings.mobile.step3Title')}
              </span>
            </div>
            <p className="text-xs text-muted">
              {status.state === 'connected'
                ? t('settings.mobile.step3ActiveDesc')
                : t('settings.mobile.step3Desc')}
            </p>
          </li>
        </ol>
      )}

      {/* 3. Connected Two-Column Workspace */}
      {status?.state === 'connected' && (
        <div className="grid gap-5 md:grid-cols-2">
          {/* Left column — Connection & Privacy Details */}
          <section className="card flex flex-col justify-between gap-4 p-5" aria-labelledby="mobile-connection-heading">
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 id="mobile-connection-heading" className="text-sm font-semibold text-ink">
                  {t('settings.mobile.connectionTitle')}
                </h3>
                {transportLabel && (
                  <span
                    className="inline-flex items-center rounded-full border border-border px-2.5 py-0.5 text-xs font-medium text-muted"
                    style={{ background: 'var(--color-surface-muted)' }}
                  >
                    {transportLabel}
                  </span>
                )}
              </div>

              {status.tailnetUrl && (
                <div>
                  <p className="text-xs font-semibold uppercase text-muted">
                    {t('settings.mobile.tailnetUrlLabel')}
                  </p>
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <code
                      dir="ltr"
                      className="min-w-0 flex-1 break-all rounded-lg border border-border bg-surface-muted px-3 py-2 text-xs font-semibold text-ink"
                    >
                      {status.tailnetUrl}
                    </code>
                    <button
                      type="button"
                      className="btn-secondary min-h-touch shrink-0"
                      onClick={() => { void copyText(status.tailnetUrl!, 'url'); }}
                    >
                      {copiedTarget === 'url' ? <UiIcon name="check" size={14} /> : <CopyIcon />}
                      <span>{copiedTarget === 'url' ? t('settings.mobile.copied') : t('settings.mobile.copyUrl')}</span>
                    </button>
                  </div>
                </div>
              )}

              <ul className="space-y-2.5 text-xs text-ink">
                <li className="flex items-center gap-2.5">
                  <span className="text-primary"><LockIcon /></span>
                  <span>{t('settings.mobile.securityEncrypted')}</span>
                </li>
                <li className="flex items-center gap-2.5">
                  <UiIcon name="shield-check" size={15} className="text-primary" />
                  <span>{t('settings.mobile.securityPrivate')}</span>
                </li>
                <li className="flex items-center gap-2.5">
                  <span className="text-primary"><PowerIcon /></span>
                  <span>{t('settings.mobile.securityAutoStop')}</span>
                </li>
              </ul>
            </div>

            <div
              className="rounded-lg border px-3.5 py-3 text-xs text-ink"
              style={{
                background: 'var(--color-primary-subtle)',
                borderColor: 'var(--color-primary-border)',
              }}
            >
              {t('settings.mobile.phoneTip')}
            </div>
          </section>

          {/* Right column — 60-Second Quick-Pair QR Card */}
          <section className="card flex flex-col justify-between gap-4 p-5" aria-labelledby="mobile-quick-pair-heading">
            <div>
              <h3 id="mobile-quick-pair-heading" className="text-sm font-semibold text-ink">
                {t('settings.mobile.quickPairTitle')}
              </h3>
              <p className="mt-1 text-xs text-muted">
                {t('settings.mobile.quickPairBody')}
              </p>
            </div>

            {!activePairToken && (
              <div className="flex flex-1 flex-col items-center justify-center gap-3 rounded-xl border border-border bg-surface-muted p-5 text-center">
                <div
                  className="flex h-12 w-12 items-center justify-center rounded-xl border border-border text-primary"
                  style={{ background: 'var(--color-surface)' }}
                >
                  <QrGlyphIcon />
                </div>
                <button
                  type="button"
                  className="btn-primary min-h-touch"
                  disabled={pairMutation.isPending}
                  onClick={() => pairMutation.mutate()}
                >
                  {pairMutation.isPending
                    ? t('settings.mobile.generatingQr')
                    : t('settings.mobile.showQrButton')}
                </button>
              </div>
            )}

            {activePairToken && !qrExpired && (
              <div className="flex flex-col items-center gap-3.5 rounded-xl border border-border bg-surface-muted p-4 text-center">
                <div className="rounded-xl border border-border bg-white p-3 shadow-sm">
                  <QrCodeSvg
                    value={activePairToken.pairUrl}
                    size={184}
                    label={t('settings.mobile.qrAriaLabel')}
                  />
                </div>

                <div className="w-full space-y-2">
                  <div className="flex items-center justify-between gap-2 text-xs font-semibold">
                    <span
                      role="status"
                      aria-live="polite"
                      style={{
                        color: remainingSeconds <= 15 ? 'var(--color-warning)' : 'var(--color-success)',
                      }}
                    >
                      {t('settings.mobile.qrRemaining', { seconds: remainingSeconds })}
                    </span>
                  </div>
                  <div
                    role="progressbar"
                    aria-label={t('settings.mobile.qrRemaining', { seconds: remainingSeconds })}
                    aria-valuemin={0}
                    aria-valuemax={pairDuration}
                    aria-valuenow={remainingSeconds}
                    className="h-2 w-full overflow-hidden rounded-full"
                    style={{ background: 'var(--color-border)' }}
                  >
                    <div
                      className="h-full rounded-full"
                      style={{
                        width: `${qrProgressPct}%`,
                        background: remainingSeconds <= 15 ? 'var(--color-warning)' : 'var(--color-success)',
                        transition: 'width 300ms linear',
                      }}
                    />
                  </div>
                  <p className="text-xs text-ink">
                    {t('settings.mobile.qrScanInstructions')}
                  </p>
                  <p className="text-xs text-muted">
                    {t('settings.mobile.qrSingleUseNote')}
                  </p>
                </div>
              </div>
            )}

            {qrExpired && (
              <div className="flex flex-1 flex-col items-center justify-center gap-3 rounded-xl border border-border bg-surface-muted p-5 text-center">
                <p role="status" className="text-sm font-semibold text-ink">
                  {t('settings.mobile.qrExpired')}
                </p>
                <button
                  type="button"
                  className="btn-primary min-h-touch"
                  disabled={pairMutation.isPending}
                  onClick={() => pairMutation.mutate()}
                >
                  {pairMutation.isPending
                    ? t('settings.mobile.generatingQr')
                    : t('settings.mobile.generateNewQrButton')}
                </button>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
