import { useState, type CSSProperties, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError, apiRequest } from '../../../lib/api';
import type { AdzunaConfigInput } from '../../../lib/types';
import type { SettingsQueries } from '../hooks/use-settings-queries';
import {
  countJobsBySource,
  disabledSources,
  disabledSourcesWithJobs,
  fetchHasRun,
  formatBlockReason,
  formatList,
  formatSourceTimestamp,
  hasBundledBrandLogo,
  latestFetchNewJobs,
  sourceLabel,
  sourceMonogram,
} from '../../../lib/sources';
import { BrandLogo } from '../../../components/icons/brand-logo';

export type SourcesTabProps = { queries: SettingsQueries };

interface BaytOpenProfileResult {
  status: string;
  message: string;
  profileDir: string;
}

const DEFAULT_ADZUNA_COUNTRIES = [
  'us', 'gb', 'au', 'ca', 'de', 'fr', 'in', 'sg', 'nz',
  'nl', 'at', 'ch', 'es', 'it', 'pl', 'br', 'mx', 'za', 'be',
];

function formatCountryLabel(code: string, locale?: string): string {
  const upper = code.trim().toUpperCase();
  if (!upper) return '';
  try {
    const names = new Intl.DisplayNames(locale ? [locale] : undefined, { type: 'region' });
    const display = names.of(upper);
    if (display && display.toUpperCase() !== upper) {
      return `${upper} — ${display}`;
    }
  } catch {
    // Intl.DisplayNames unavailable for this runtime or region code
  }
  return upper;
}

function statusBadgeStyle(status: string): CSSProperties {
  switch (status.toLowerCase()) {
    case 'ok':
      return { background: 'var(--color-success-bg)', color: 'var(--color-success)' };
    case 'blocked':
      return { background: 'var(--color-warning-bg)', color: 'var(--color-warning)' };
    case 'error':
      return { background: 'var(--color-error-bg)', color: 'var(--color-error)' };
    case 'disabled':
    case 'never-run':
    default:
      return { background: 'var(--color-surface-muted)', color: 'var(--color-muted)' };
  }
}

function breakerPillStyle(breaker: string): CSSProperties {
  switch (breaker.toUpperCase()) {
    case 'OPEN':
      return { background: 'var(--color-error-bg)', color: 'var(--color-error)' };
    case 'HALF_OPEN':
      return { background: 'var(--color-warning-bg)', color: 'var(--color-warning)' };
    case 'CLOSED':
    default:
      return { background: 'var(--color-surface-muted)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' };
  }
}

export function SourcesTab(props: SourcesTabProps) {
  const { t, i18n } = useTranslation();
  const qc = useQueryClient();
  const [discoverMsg, setDiscoverMsg] = useState('');
  const [discoverErr, setDiscoverErr] = useState('');
  const [testingSource, setTestingSource] = useState<string | null>(null);
  const [runningHeadedSource, setRunningHeadedSource] = useState<string | null>(null);
  // 'opening' = the backend accepted the request and the window is still
  // coming up; 'opened' = it has been opened once. Rendered through i18n.
  const [baytProfileState, setBaytProfileState] = useState<'' | 'opening' | 'opened'>('');
  const [baytProfileErr, setBaytProfileErr] = useState('');

  const [adzunaPanelOpen, setAdzunaPanelOpen] = useState(false);
  const [adzunaAppId, setAdzunaAppId] = useState('');
  const [adzunaAppKey, setAdzunaAppKey] = useState('');
  const [adzunaCountryDraft, setAdzunaCountryDraft] = useState<string | null>(null);
  const [adzunaMsg, setAdzunaMsg] = useState('');
  const [adzunaErr, setAdzunaErr] = useState('');

  const adzunaConfigQ = useQuery({
    queryKey: ['adzuna-config'],
    queryFn: () => api.getAdzunaConfig?.() ?? Promise.resolve(null),
    enabled: typeof api.getAdzunaConfig === 'function',
    retry: false,
  });

  const adzunaConfig = adzunaConfigQ.data ?? null;
  const adzunaConfigured = Boolean(adzunaConfig?.configured);
  const adzunaCountry = adzunaCountryDraft ?? (adzunaConfig?.country ?? '');
  const adzunaSupportedCountries = adzunaConfig?.supportedCountries?.length
    ? adzunaConfig.supportedCountries
    : DEFAULT_ADZUNA_COUNTRIES;

  const saveAdzunaMutation = useMutation({
    mutationFn: (body: AdzunaConfigInput) => api.saveAdzunaConfig(body),
    onSuccess: (res) => {
      qc.setQueryData(['adzuna-config'], res);
      setAdzunaAppId('');
      setAdzunaAppKey('');
      setAdzunaCountryDraft(null);
      setAdzunaErr('');
      setAdzunaMsg(t('settings.sources.adzuna.saved'));
      void qc.invalidateQueries({ queryKey: ['search-status'] });
      void qc.invalidateQueries({ queryKey: ['sources'] });
    },
  });

  const testAdzunaMutation = useMutation({
    mutationFn: () => api.testAdzunaConfig(),
    onMutate: () => {
      setAdzunaMsg('');
      setAdzunaErr('');
    },
    onSuccess: (res) => {
      if (res.ok) {
        setAdzunaMsg(res.message || t('settings.sources.adzuna.testSuccess', { count: res.sampleCount }));
      } else {
        setAdzunaErr(res.message || t('settings.sources.adzuna.testFailed'));
      }
      void qc.invalidateQueries({ queryKey: ['search-status'] });
      void qc.invalidateQueries({ queryKey: ['sources'] });
    },
    onError: (e) => {
      setAdzunaErr(e instanceof ApiError ? e.message : t('settings.sources.adzuna.testFailed'));
    },
  });

  const disconnectAdzunaMutation = useMutation({
    mutationFn: () => api.deleteAdzunaConfig(),
    onMutate: () => {
      setAdzunaMsg('');
      setAdzunaErr('');
    },
    onSuccess: (res) => {
      qc.setQueryData(['adzuna-config'], res);
      setAdzunaAppId('');
      setAdzunaAppKey('');
      setAdzunaCountryDraft(null);
      setAdzunaMsg(t('settings.sources.adzuna.disconnected'));
      void qc.invalidateQueries({ queryKey: ['search-status'] });
      void qc.invalidateQueries({ queryKey: ['sources'] });
    },
    onError: (e) => {
      setAdzunaErr(e instanceof ApiError ? e.message : t('settings.sources.adzuna.disconnectFailed'));
    },
  });

  async function handleSaveAdzuna(e: FormEvent) {
    e.preventDefault();
    setAdzunaMsg('');
    setAdzunaErr('');
    const trimmedAppId = adzunaAppId.trim();
    const trimmedAppKey = adzunaAppKey.trim();

    if (!trimmedAppId || !trimmedAppKey) {
      setAdzunaErr(t('settings.sources.adzuna.missingCredentials'));
      return;
    }

    // Write-only secret: clear immediately on submit so it never remains in state.
    setAdzunaAppKey('');

    try {
      await saveAdzunaMutation.mutateAsync({
        appId: trimmedAppId,
        appKey: trimmedAppKey,
        country: adzunaCountry.trim() || null,
      });
    } catch (err) {
      const rawMessage = err instanceof ApiError ? err.message : t('settings.sources.adzuna.saveFailed');
      const safeMessage = trimmedAppKey ? rawMessage.split(trimmedAppKey).join('[redacted]') : rawMessage;
      setAdzunaErr(safeMessage);
    }
  }

  const adzunaBusy =
    saveAdzunaMutation.isPending ||
    testAdzunaMutation.isPending ||
    disconnectAdzunaMutation.isPending;

  const discoverMutation = useMutation({
    mutationFn: () => api.discoverJobs(),
    onMutate: () => { setDiscoverMsg(''); setDiscoverErr(''); },
    onSuccess: (res) => {
      setDiscoverMsg(res.message);
      void qc.invalidateQueries({ queryKey: ['sources'] });
      void qc.invalidateQueries({ queryKey: ['search-status'] });
      void qc.invalidateQueries({ queryKey: ['jobs'] });
    },
    onError: (e) => {
      setDiscoverErr(e instanceof ApiError ? e.message : t('settings.sources.discoverFailed'));
    },
  });

  const testSourceMutation = useMutation({
    mutationFn: (sourceSlug: string) => api.discoverJobs({ sources: [sourceSlug], dryRun: true }),
    onMutate: (sourceSlug) => {
      setTestingSource(sourceSlug);
      setDiscoverMsg('');
      setDiscoverErr('');
    },
    onSuccess: (res) => {
      setDiscoverMsg(res.message);
      void qc.invalidateQueries({ queryKey: ['sources'] });
      void qc.invalidateQueries({ queryKey: ['search-status'] });
    },
    onError: (e) => {
      setDiscoverErr(e instanceof ApiError ? e.message : t('settings.sources.testFailed'));
    },
    onSettled: () => {
      setTestingSource(null);
    },
  });

  const headedSourceMutation = useMutation({
    mutationFn: (sourceSlug: string) => api.discoverJobs({ sources: [sourceSlug], headedSources: [sourceSlug] }),
    onMutate: (sourceSlug) => {
      setRunningHeadedSource(sourceSlug);
      setDiscoverMsg('');
      setDiscoverErr('');
    },
    onSuccess: (res) => {
      setDiscoverMsg(res.message);
      void qc.invalidateQueries({ queryKey: ['sources'] });
      void qc.invalidateQueries({ queryKey: ['search-status'] });
      void qc.invalidateQueries({ queryKey: ['jobs'] });
    },
    onError: (e) => {
      setDiscoverErr(e instanceof ApiError ? e.message : t('settings.sources.headedFailed'));
    },
    onSettled: () => {
      setRunningHeadedSource(null);
    },
  });

  const openBaytProfileMutation = useMutation({
    mutationFn: () =>
      apiRequest<BaytOpenProfileResult>('/api/v1/search/bayt/open-profile', {
        method: 'POST',
        body: {},
      }),
    onMutate: () => {
      setBaytProfileState('');
      setBaytProfileErr('');
    },
    onSuccess: (res) => {
      // The backend answers "opening" while the window is still coming up and
      // "opened" once it was launched; both are surfaced with localised copy
      // instead of echoing the API's English-only message.
      const status = String(res?.status ?? '').toLowerCase();
      setBaytProfileState(status === 'opening' ? 'opening' : 'opened');
    },
    onError: (e) => {
      setBaytProfileErr(
        e instanceof ApiError ? e.message : t('settings.sources.baytOpenFailed'),
      );
    },
  });

  const { searchStatusQ, jobsQ } = props.queries;
  const statuses = searchStatusQ.data?.sources ?? [];
  const jobSources = jobsQ.data?.items.map((j) => j.source) ?? [];
  const jobCounts = countJobsBySource(jobSources);
  const loadedJobCount = jobCounts.reduce((n, c) => n + c.count, 0);
  // The jobs query loads at most 100 jobs: when the database holds
  // more, the counts cover only the loaded ones and the section says
  // so instead of passing partial counts off as the whole database.
  const totalJobs = jobsQ.data?.total ?? loadedJobCount;
  const countsComplete = loadedJobCount >= totalJobs;
  const disabledWithJobs = disabledSourcesWithJobs(searchStatusQ.data?.sources, jobSources);
  const disabledWithoutJobs = disabledSources(searchStatusQ.data?.sources)
    .filter((s) => !disabledWithJobs.includes(s));
  const ranFetch = fetchHasRun(searchStatusQ.data?.sources);
  const latestNewJobs = latestFetchNewJobs(searchStatusQ.data?.sources);

  const hasAdzunaRow = statuses.some((s) => s.source === 'adzuna');
  const adzunaCountryBadgeValue = adzunaConfig?.country
    ? adzunaConfig.country.toUpperCase()
    : t('settings.sources.adzuna.countryAutoShort');

  const adzunaPanel = (
    <div
      id="adzuna-config-panel"
      data-testid="adzuna-config-panel"
      className="mt-3 rounded-lg border border-border p-4"
      style={{ background: 'var(--color-surface-muted)' }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-ink">{t('settings.sources.adzuna.heading')}</h3>
          <span
            className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold"
            style={
              adzunaConfigured
                ? { background: 'var(--color-success-bg)', color: 'var(--color-success)' }
                : { background: 'var(--color-surface)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' }
            }
          >
            {adzunaConfigured ? t('settings.sources.adzuna.connected') : t('settings.sources.adzuna.notConnected')}
          </span>
          {adzunaConfigured && adzunaConfig?.appIdHint && (
            <span
              dir="ltr"
              className="inline-flex items-center rounded-full border border-border px-2 py-0.5 text-xs font-medium text-muted"
              style={{ background: 'var(--color-surface)' }}
            >
              {t('settings.sources.adzuna.appIdHint', { hint: adzunaConfig.appIdHint })}
            </span>
          )}
          {adzunaConfigured && (
            <span
              className="inline-flex items-center rounded-full border border-border px-2 py-0.5 text-xs font-medium text-muted"
              style={{ background: 'var(--color-surface)' }}
            >
              {t('settings.sources.adzuna.countryBadge', { country: adzunaCountryBadgeValue })}
            </span>
          )}
        </div>
        <button
          type="button"
          className="btn-secondary text-xs"
          onClick={() => setAdzunaPanelOpen(false)}
        >
          {t('settings.sources.adzuna.closeButton')}
        </button>
      </div>

      <p className="mt-2 text-xs text-muted">
        {t('settings.sources.adzuna.helper')}{' '}
        <a
          href="https://developer.adzuna.com/"
          target="_blank"
          rel="noopener noreferrer"
          className="font-medium underline"
          style={{ color: 'var(--color-primary)' }}
        >
          {t('settings.sources.adzuna.portalLink')}
        </a>
      </p>

      {adzunaMsg && (
        <p
          role="status"
          className="mt-3 rounded-lg border border-border px-3 py-2 text-xs font-medium text-ink"
          style={{ background: 'var(--color-primary-subtle)' }}
        >
          {adzunaMsg}
        </p>
      )}
      {adzunaErr && (
        <p
          role="alert"
          className="mt-3 rounded-lg border border-border px-3 py-2 text-xs font-medium"
          style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}
        >
          {adzunaErr}
        </p>
      )}

      <form onSubmit={handleSaveAdzuna} noValidate className="mt-3 space-y-3">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="min-w-0">
            <label htmlFor="adzuna-app-id" className="block text-xs font-medium text-ink">
              {t('settings.sources.adzuna.appIdLabel')}
            </label>
            <input
              id="adzuna-app-id"
              type="text"
              dir="ltr"
              autoComplete="off"
              className="input mt-1 w-full min-w-0"
              value={adzunaAppId}
              onChange={(e) => setAdzunaAppId(e.target.value)}
              placeholder={t('settings.sources.adzuna.appIdPlaceholder')}
              disabled={adzunaBusy}
            />
          </div>

          <div className="min-w-0">
            <label htmlFor="adzuna-app-key" className="block text-xs font-medium text-ink">
              {t('settings.sources.adzuna.appKeyLabel')}
            </label>
            <input
              id="adzuna-app-key"
              type="password"
              dir="ltr"
              autoComplete="new-password"
              className="input mt-1 w-full min-w-0"
              value={adzunaAppKey}
              onChange={(e) => setAdzunaAppKey(e.target.value)}
              placeholder={
                adzunaConfigured
                  ? t('settings.sources.adzuna.appKeyStoredPlaceholder')
                  : t('settings.sources.adzuna.appKeyPlaceholder')
              }
              disabled={adzunaBusy}
            />
          </div>

          <div className="min-w-0">
            <label htmlFor="adzuna-country" className="block text-xs font-medium text-ink">
              {t('settings.sources.adzuna.countryLabel')}
            </label>
            <select
              id="adzuna-country"
              className="input mt-1 w-full min-w-0"
              value={adzunaCountry}
              onChange={(e) => setAdzunaCountryDraft(e.target.value)}
              disabled={adzunaBusy}
            >
              <option value="">{t('settings.sources.adzuna.countryAuto')}</option>
              {adzunaSupportedCountries.map((code) => (
                <option key={code} value={code}>
                  {formatCountryLabel(code, i18n.language)}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 pt-1">
          <button
            type="submit"
            className="btn-primary text-xs"
            disabled={adzunaBusy}
          >
            {saveAdzunaMutation.isPending ? t('settings.sources.adzuna.saving') : t('settings.sources.adzuna.saveButton')}
          </button>
          {adzunaConfigured && (
            <>
              <button
                type="button"
                className="btn-secondary text-xs"
                disabled={adzunaBusy}
                onClick={() => testAdzunaMutation.mutate()}
              >
                {testAdzunaMutation.isPending ? t('settings.sources.adzuna.testing') : t('settings.sources.adzuna.testButton')}
              </button>
              <button
                type="button"
                className="btn-secondary text-xs"
                style={{ color: 'var(--color-error)' }}
                disabled={adzunaBusy}
                onClick={() => disconnectAdzunaMutation.mutate()}
              >
                {disconnectAdzunaMutation.isPending ? t('settings.sources.adzuna.disconnecting') : t('settings.sources.adzuna.disconnectButton')}
              </button>
            </>
          )}
        </div>
      </form>
    </div>
  );

  return (
    <section className="card p-5" aria-labelledby="sources">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 id="sources" className="text-lg font-semibold text-ink">{t('settings.sources.heading')}</h2>
          <p className="mt-1 text-sm text-muted">{t('settings.sources.intro')}</p>
        </div>
        <button
          type="button"
          className="btn-primary shrink-0"
          disabled={discoverMutation.isPending || testingSource !== null || runningHeadedSource !== null}
          onClick={() => discoverMutation.mutate()}
        >
          {discoverMutation.isPending ? t('settings.sources.findingJobs') : t('settings.sources.findNewJobs')}
        </button>
      </div>
      {discoverMsg && (
        <p role="status" className="mt-3 rounded-lg border border-border px-3.5 py-2.5 text-sm font-medium text-ink" style={{ background: 'var(--color-primary-subtle)' }}>
          {discoverMsg}
        </p>
      )}
      {discoverErr && (
        <p role="alert" className="mt-3 rounded-lg border border-border px-3.5 py-2.5 text-sm font-medium" style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}>
          {discoverErr}
        </p>
      )}
      {searchStatusQ.isPending || jobsQ.isPending ? <p role="status" className="mt-3 text-sm">{t('settings.sources.loading')}</p>
        : jobCounts.length > 0 ? (
          <>
            <p className="mt-3 text-sm text-muted">
              {t('settings.sources.jobsCameFrom', {
                list: formatList(
                  jobCounts.map((c) => t('settings.sources.sourceJobCount', { source: sourceLabel(c.source), count: c.count })),
                ),
              })}
              {ranFetch
                ? <> {t('settings.sources.latestFetchAdded', { count: latestNewJobs })}</>
                : <> {t('settings.sources.noFetchYet')}</>}
              {!countsComplete && <> {t('settings.sources.countsPartial', { loaded: loadedJobCount, total: totalJobs })}</>}
            </p>
            {disabledWithJobs.length > 0 && (
              <p className="mt-3 text-sm text-muted">
                {t(disabledWithJobs.length === 1 ? 'settings.sources.disabledWithJobsSingle' : 'settings.sources.disabledWithJobsPlural', {
                  names: formatList(disabledWithJobs.map(sourceLabel)),
                })}
              </p>
            )}
            {disabledWithoutJobs.length > 0 && (
              <p className="mt-3 text-sm text-muted">
                {t(disabledWithoutJobs.length === 1 ? 'settings.sources.disabledWithoutJobsSingle' : 'settings.sources.disabledWithoutJobsPlural', {
                  names: formatList(disabledWithoutJobs.map(sourceLabel)),
                })}
              </p>
            )}
          </>
        ) : ranFetch ? (
          <p className="mt-3 text-sm text-muted">
            {t('settings.sources.noSourcesSupplied')}
            {disabledWithoutJobs.length > 0 && (
              <> {t(disabledWithoutJobs.length === 1 ? 'settings.sources.disabledWithoutJobsSingle' : 'settings.sources.disabledWithoutJobsPlural', {
                names: formatList(disabledWithoutJobs.map(sourceLabel)),
              })}</>
            )}
          </p>
        ) : (
          <p className="mt-3 text-sm text-muted">
            {t('settings.sources.noFetchYet')}
            {disabledWithoutJobs.length > 0 && (
              <> {t(disabledWithoutJobs.length === 1 ? 'settings.sources.disabledWithoutJobsSingle' : 'settings.sources.disabledWithoutJobsPlural', {
                names: formatList(disabledWithoutJobs.map(sourceLabel)),
              })}</>
            )}
          </p>
        )}
      {searchStatusQ.isError && <p className="mt-3 text-sm text-muted">{t('settings.sources.loadError')}</p>}

      {!searchStatusQ.isPending && statuses.length > 0 && (
        <ul className="mt-5 divide-y border-y border-subtle" aria-label={t('settings.sources.listAria')}>
          {statuses.map((s) => {
            const badgeStyle = statusBadgeStyle(s.status);
            const breakerState = (s.breaker ?? '').toUpperCase();
            const showBreaker = breakerState === 'OPEN' || breakerState === 'HALF_OPEN';
            const isDisabled = s.status === 'disabled';
            const isAdzuna = s.source === 'adzuna';
            const isBayt = s.source === 'bayt';
            const isHeadedSource = isBayt || Boolean(s.requiresHeadedBrowser);
            const isTestingThis = testingSource === s.source;
            const isRunningHeadedThis = runningHeadedSource === s.source;
            const addedCount = (s.ingestedNew ?? 0) + (s.updated ?? 0);
            const showCounts = s.status !== 'never-run' && !isDisabled;
            const label = sourceLabel(s.source);
            const badgeText = s.status.toLowerCase() === 'ok'
              ? t('common.ok')
              : s.status.toLowerCase() === 'blocked'
                ? t('settings.sources.blocked')
                : s.status.toLowerCase() === 'error'
                  ? t('common.error')
                  : s.status.toLowerCase() === 'disabled'
                    ? t('common.disabled')
                    : t('settings.sources.neverRun');

            const rowHeader = (
              <>
                <div className="flex min-w-0 flex-1 items-start gap-3">
                  <span
                    className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-border"
                    style={{ background: 'var(--color-surface-muted)' }}
                  >
                    {hasBundledBrandLogo(s.source) ? (
                      <BrandLogo name={s.source} size={20} />
                    ) : (
                      <span
                        aria-hidden="true"
                        className="text-xs font-bold tracking-tight"
                        style={{ color: 'var(--color-primary)' }}
                      >
                        {sourceMonogram(s.source)}
                      </span>
                    )}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <strong className="text-sm font-semibold text-ink">{label}</strong>
                      <span
                        className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold"
                        style={badgeStyle}
                      >
                        {badgeText}
                      </span>
                      {isAdzuna && !adzunaPanelOpen && adzunaConfigured && (
                        <span
                          className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold"
                          style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}
                        >
                          {t('settings.sources.adzuna.connected')}
                        </span>
                      )}
                      {isAdzuna && !adzunaPanelOpen && adzunaConfigured && adzunaConfig?.appIdHint && (
                        <span
                          dir="ltr"
                          className="inline-flex items-center rounded-full border border-border px-2 py-0.5 text-xs font-medium text-muted"
                          style={{ background: 'var(--color-surface-muted)' }}
                        >
                          {t('settings.sources.adzuna.appIdHint', { hint: adzunaConfig.appIdHint })}
                        </span>
                      )}
                      {showBreaker && (
                        <span
                          className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold"
                          style={breakerPillStyle(breakerState)}
                        >
                          {breakerState === 'OPEN'
                            ? t('settings.sources.breakerOpen')
                            : t('settings.sources.breakerHalfOpen')}
                        </span>
                      )}
                      {s.blocked && (
                        <span
                          title={s.blocked}
                          data-block-reason={s.blocked}
                          className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold"
                          style={{ background: 'var(--color-warning-bg)', color: 'var(--color-warning)' }}
                        >
                          {formatBlockReason(s.blocked)}
                        </span>
                      )}
                    </div>
                    <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted">
                      <span>{t('settings.sources.lastSuccess', { value: s.lastSuccessAt ? formatSourceTimestamp(s.lastSuccessAt) : t('settings.sources.neverRun') })}</span>
                      {showCounts && (
                        <span>· {t('settings.sources.fetchedSummary', { fetched: s.fetched ?? 0, added: addedCount })}</span>
                      )}
                      {(s.status === 'error' || s.status === 'blocked' || s.status === 'disabled') && s.error && (
                        <span>· {s.error}</span>
                      )}
                    </p>
                    {isHeadedSource && (
                      <p className="mt-1 text-xs text-muted">
                        {t('settings.sources.headedNote')}
                      </p>
                    )}
                    {isBayt && baytProfileState && (
                      <p role="status" className="mt-1 text-xs font-medium text-ink">
                        {baytProfileState === 'opening'
                          ? t('settings.sources.baytOpenStarted')
                          : t('settings.sources.baytOpened')}
                      </p>
                    )}
                    {isBayt && baytProfileErr && (
                      <p
                        role="alert"
                        className="mt-1 text-xs font-medium"
                        style={{ color: 'var(--color-error)' }}
                      >
                        {baytProfileErr}
                      </p>
                    )}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2 sm:shrink-0 sm:justify-end">
                  {isAdzuna && (
                    <button
                      type="button"
                      className="btn-secondary text-xs"
                      aria-expanded={adzunaPanelOpen}
                      aria-controls="adzuna-config-panel"
                      onClick={() => setAdzunaPanelOpen((prev) => !prev)}
                    >
                      {adzunaConfigured
                        ? t('settings.sources.adzuna.configureButton')
                        : t('settings.sources.adzuna.connectButton')}
                    </button>
                  )}
                  {isHeadedSource && (
                    <button
                      type="button"
                      className="btn-secondary text-xs"
                      disabled={discoverMutation.isPending || testingSource !== null || runningHeadedSource !== null}
                      onClick={() => headedSourceMutation.mutate(s.source)}
                    >
                      {isRunningHeadedThis ? t('settings.sources.runningHeaded', { label }) : t('settings.sources.runHeaded', { label })}
                    </button>
                  )}
                  {isBayt && (
                    <button
                      type="button"
                      className="btn-secondary text-xs"
                      disabled={openBaytProfileMutation.isPending || discoverMutation.isPending || testingSource !== null || runningHeadedSource !== null}
                      onClick={() => openBaytProfileMutation.mutate()}
                    >
                      {openBaytProfileMutation.isPending
                        ? t('settings.sources.baytOpening')
                        : t('settings.sources.baytOpenButton')}
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn-secondary shrink-0 text-xs"
                    disabled={isDisabled || discoverMutation.isPending || testingSource !== null || runningHeadedSource !== null}
                    onClick={() => testSourceMutation.mutate(s.source)}
                  >
                    {isTestingThis ? t('common.testing') : t('settings.sources.testSource')}
                  </button>
                </div>
              </>
            );

            if (isAdzuna) {
              return (
                <li
                  key={s.source}
                  data-source-row={s.source}
                  className="flex flex-col py-3"
                >
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                    {rowHeader}
                  </div>
                  {adzunaPanelOpen && adzunaPanel}
                </li>
              );
            }

            return (
              <li
                key={s.source}
                data-source-row={s.source}
                className="flex flex-col gap-3 py-3 sm:flex-row sm:items-center sm:justify-between"
              >
                {rowHeader}
              </li>
            );
          })}
        </ul>
      )}
      {!searchStatusQ.isPending && !hasAdzunaRow && (
        <div
          data-source-fallback="adzuna"
          className="mt-4 rounded-lg border border-border p-3.5"
          style={{ background: 'var(--color-surface)' }}
        >
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex flex-wrap items-center gap-2">
              <strong className="text-sm font-semibold text-ink">{t('settings.sources.adzuna.heading')}</strong>
              <span
                className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold"
                style={
                  adzunaConfigured
                    ? { background: 'var(--color-success-bg)', color: 'var(--color-success)' }
                    : { background: 'var(--color-surface-muted)', color: 'var(--color-muted)' }
                }
              >
                {adzunaConfigured ? t('settings.sources.adzuna.connected') : t('settings.sources.adzuna.notConnected')}
              </span>
              {!adzunaPanelOpen && adzunaConfigured && adzunaConfig?.appIdHint && (
                <span
                  dir="ltr"
                  className="inline-flex items-center rounded-full border border-border px-2 py-0.5 text-xs font-medium text-muted"
                  style={{ background: 'var(--color-surface-muted)' }}
                >
                  {t('settings.sources.adzuna.appIdHint', { hint: adzunaConfig.appIdHint })}
                </span>
              )}
            </div>
            <button
              type="button"
              className="btn-secondary shrink-0 text-xs"
              aria-expanded={adzunaPanelOpen}
              aria-controls="adzuna-config-panel"
              onClick={() => setAdzunaPanelOpen((prev) => !prev)}
            >
              {adzunaConfigured
                ? t('settings.sources.adzuna.configureButton')
                : t('settings.sources.adzuna.connectButton')}
            </button>
          </div>
          {adzunaPanelOpen && adzunaPanel}
        </div>
      )}
    </section>
  );
}
