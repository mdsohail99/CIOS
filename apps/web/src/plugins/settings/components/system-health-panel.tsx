import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, type SystemErrorEntry } from '../../../lib/api';
import type { SystemHealth } from '../../../lib/types';
import { UpdateModal } from '../../../components/update-modal';
import { UiIcon } from '../../../components/icons/ui-icon';

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  if (idx === 0) return `${Math.round(value)} B`;
  const formatted = value >= 10 ? value.toFixed(1) : value.toFixed(2);
  return `${formatted.replace(/\.0+$/, '').replace(/(\.\d*[1-9])0+$/, '$1')} ${units[idx]}`;
}

type Tone = 'success' | 'warning' | 'error' | 'neutral';

const TONE_STYLES: Record<Tone, { bg: string; fg: string }> = {
  success: { bg: 'var(--color-success-bg)', fg: 'var(--color-success)' },
  warning: { bg: 'var(--color-warning-bg)', fg: 'var(--color-warning)' },
  error: { bg: 'var(--color-error-bg)', fg: 'var(--color-error)' },
  neutral: { bg: 'var(--color-surface-muted)', fg: 'var(--color-muted)' },
};

function StatusBadge({ label, tone }: { label: string; tone: Tone }) {
  const s = TONE_STYLES[tone];
  return (
    <span
      className="inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold"
      style={{ background: s.bg, color: s.fg }}
    >
      {label}
    </span>
  );
}

export function SystemHealthPanel() {
  const { t } = useTranslation();
  const [updateOpen, setUpdateOpen] = useState(false);
  const [errorsOpen, setErrorsOpen] = useState(false);
  const [exportingCsv, setExportingCsv] = useState(false);
  const [exportError, setExportError] = useState('');

  const canExportCsv = typeof api.getSystemCostLedgerCsv === 'function';
  const canLoadErrors = typeof api.getSystemErrors === 'function';

  const healthQuery = useQuery<SystemHealth | null>({
    queryKey: ['system-health'],
    enabled: typeof api.getSystemHealth === 'function',
    queryFn: async () => {
      if (typeof api.getSystemHealth !== 'function') return null;
      return api.getSystemHealth();
    },
  });

  const errorsQuery = useQuery<SystemErrorEntry[]>({
    queryKey: ['system-errors', 20],
    enabled: errorsOpen && canLoadErrors,
    retry: false,
    queryFn: async () => api.getSystemErrors(20),
  });

  async function handleExportCostLedger() {
    if (!canExportCsv) return;
    setExportingCsv(true);
    setExportError('');
    try {
      const blob = await api.getSystemCostLedgerCsv();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'cios-cost-ledger.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch {
      setExportError(t('systemHealth.exportCostLedgerError'));
    } finally {
      setExportingCsv(false);
    }
  }

  const health = healthQuery.data;

  const overallTone: Tone = health
    ? health.status === 'healthy'
      ? 'success'
      : 'warning'
    : 'neutral';

  const dbTone: Tone = health?.database.status === 'ok' && health.database.integrity === 'ok'
    ? 'success'
    : 'error';

  const searchTone: Tone = health?.search.status === 'ok'
    ? 'success'
    : health?.search.status === 'degraded'
      ? 'warning'
      : 'neutral';

  const vaultTone: Tone = health?.vault.status === 'ok' ? 'success' : 'warning';

  return (
    <div className="space-y-6">
      <section className="card p-5" aria-labelledby="system-health-heading">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 id="system-health-heading" className="text-lg font-semibold text-ink">
                {t('systemHealth.heading')}
              </h2>
              {health && (
                <StatusBadge
                  label={
                    health.status === 'healthy'
                      ? t('systemHealth.statusHealthy')
                      : t('systemHealth.statusDegraded')
                  }
                  tone={overallTone}
                />
              )}
              {health?.version && (
                <span className="inline-flex items-center rounded-full border border-border bg-surface-muted px-2.5 py-0.5 text-xs font-semibold text-ink">
                  v{health.version}
                </span>
              )}
            </div>
            <p className="mt-1 text-sm text-muted">
              {t('systemHealth.intro')}
            </p>
            {health?.timestamp && (
              <p className="mt-1 text-xs text-muted">
                {t('systemHealth.lastChecked', { time: health.timestamp })}
              </p>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn-secondary"
              disabled={healthQuery.isFetching || typeof api.getSystemHealth !== 'function'}
              onClick={() => {
                void healthQuery.refetch();
              }}
            >
              {healthQuery.isFetching ? t('common.refreshing') : t('common.refresh')}
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={() => setUpdateOpen(true)}
            >
              {t('systemHealth.checkUpdates')}
            </button>
          </div>
        </div>

        {healthQuery.isLoading && (
          <p role="status" className="mt-5 text-sm text-muted">
            {t('systemHealth.loading')}
          </p>
        )}

        {healthQuery.isError && (
          <div
            role="alert"
            className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-lg border px-4 py-3 text-sm"
            style={{
              background: 'var(--color-error-bg)',
              color: 'var(--color-error)',
              borderColor: 'var(--color-error)',
            }}
          >
            <span>{t('systemHealth.loadError')}</span>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => {
                void healthQuery.refetch();
              }}
            >
              {t('common.retry')}
            </button>
          </div>
        )}

        {health && (
          <div className="mt-5 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {/* Database */}
            <article className="rounded-xl border border-border bg-surface-muted p-4">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-ink">{t('systemHealth.databaseTitle')}</h3>
                <StatusBadge
                  label={
                    health.database.status === 'ok'
                      ? t('common.ok')
                      : t('common.error')
                  }
                  tone={dbTone}
                />
              </div>
              <dl className="mt-3 space-y-1.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-muted">{t('systemHealth.journalMode')}</dt>
                  <dd className="font-semibold text-ink" title={health.database.journalMode}>
                    {health.database.journalMode.toLowerCase() === 'wal'
                      ? t('systemHealth.journalModeWal')
                      : health.database.journalMode}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-muted">{t('systemHealth.integrity')}</dt>
                  <dd className="font-semibold text-ink">
                    {health.database.integrity === 'ok' ? t('common.ok') : t('common.error')}
                  </dd>
                </div>
              </dl>
            </article>

            {/* Plugins */}
            <article className="rounded-xl border border-border bg-surface-muted p-4">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-ink">{t('systemHealth.pluginsTitle')}</h3>
                <StatusBadge
                  label={t('systemHealth.enabledCount', {
                    enabled: health.plugins.enabled,
                    loaded: health.plugins.loaded,
                  })}
                  tone="success"
                />
              </div>
              <dl className="mt-3 space-y-1.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-muted">{t('systemHealth.pluginsEnabled')}</dt>
                  <dd className="font-semibold text-ink">{health.plugins.enabled}</dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-muted">{t('systemHealth.pluginsLoaded')}</dt>
                  <dd className="font-semibold text-ink">{health.plugins.loaded}</dd>
                </div>
              </dl>
            </article>

            {/* Search Sources */}
            <article className="rounded-xl border border-border bg-surface-muted p-4">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-ink">{t('systemHealth.searchTitle')}</h3>
                <StatusBadge
                  label={t(`systemHealth.searchStates.${health.search.status}`, {
                    defaultValue: health.search.status,
                  })}
                  tone={searchTone}
                />
              </div>
              <dl className="mt-3 space-y-1.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-muted">{t('systemHealth.healthySources')}</dt>
                  <dd className="font-semibold text-ink">
                    {health.search.healthySources} / {health.search.totalSources}
                  </dd>
                </div>
              </dl>
            </article>

            {/* Secure Vault */}
            <article className="rounded-xl border border-border bg-surface-muted p-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <UiIcon name="shield-check" size={15} className="text-primary" />
                  <h3 className="text-sm font-semibold text-ink">{t('systemHealth.vaultTitle')}</h3>
                </div>
                <StatusBadge
                  label={
                    health.vault.status === 'ok'
                      ? t('common.ok')
                      : t('systemHealth.vaultUnavailable')
                  }
                  tone={vaultTone}
                />
              </div>
              <dl className="mt-3 space-y-1.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-muted">{t('systemHealth.backend')}</dt>
                  <dd className="font-semibold text-ink">{health.vault.backend}</dd>
                </div>
              </dl>
            </article>

            {/* Artifact Storage */}
            <article className="rounded-xl border border-border bg-surface-muted p-4 sm:col-span-2 lg:col-span-2">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-ink">{t('systemHealth.storageTitle')}</h3>
                <StatusBadge label={formatBytes(health.storage.totalBytes)} tone="neutral" />
              </div>
              <dl className="mt-3 grid grid-cols-1 gap-2 text-xs sm:grid-cols-3">
                <div className="flex items-center justify-between gap-2 sm:block">
                  <dt className="text-muted">{t('systemHealth.backend')}</dt>
                  <dd className="font-semibold text-ink sm:mt-0.5">{health.storage.backend}</dd>
                </div>
                <div className="flex items-center justify-between gap-2 sm:block">
                  <dt className="text-muted">{t('systemHealth.artifactCount')}</dt>
                  <dd className="font-semibold text-ink sm:mt-0.5">{health.storage.artifactCount}</dd>
                </div>
                <div className="flex items-center justify-between gap-2 sm:block">
                  <dt className="text-muted">{t('systemHealth.totalSize')}</dt>
                  <dd className="font-semibold text-ink sm:mt-0.5">{formatBytes(health.storage.totalBytes)}</dd>
                </div>
              </dl>
            </article>
          </div>
        )}

        {(canExportCsv || canLoadErrors) && (
          <div className="mt-5 border-t border-border pt-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h3 className="text-sm font-semibold text-ink">{t('systemHealth.operationsHeading')}</h3>
              <div className="flex flex-wrap items-center gap-2">
                {canExportCsv && (
                  <button
                    type="button"
                    className="btn-secondary min-h-touch text-xs"
                    disabled={exportingCsv}
                    onClick={() => void handleExportCostLedger()}
                  >
                    {exportingCsv ? t('systemHealth.exportingCostLedger') : t('systemHealth.exportCostLedger')}
                  </button>
                )}
                {canLoadErrors && (
                  <button
                    type="button"
                    className="btn-secondary min-h-touch text-xs"
                    aria-expanded={errorsOpen}
                    onClick={() => setErrorsOpen((open) => !open)}
                  >
                    {errorsOpen ? t('systemHealth.hideErrors') : t('systemHealth.showErrors')}
                  </button>
                )}
              </div>
            </div>

            {exportError && (
              <p role="alert" className="mt-2 text-xs font-semibold" style={{ color: 'var(--color-error)' }}>
                {exportError}
              </p>
            )}

            {errorsOpen && (
              <div className="mt-3 rounded-lg border border-border bg-surface-muted p-3" data-testid="system-errors-panel">
                {errorsQuery.isPending ? (
                  <p role="status" className="text-xs text-muted">{t('systemHealth.errorsLoading')}</p>
                ) : errorsQuery.isError ? (
                  <p className="text-xs text-muted">{t('systemHealth.errorsLoadError')}</p>
                ) : (errorsQuery.data ?? []).length === 0 ? (
                  <p className="text-xs text-muted">{t('systemHealth.errorsEmpty')}</p>
                ) : (
                  <ul className="space-y-2" aria-label={t('systemHealth.errorsAria')}>
                    {(errorsQuery.data ?? []).map((entry, idx) => {
                      const ts = entry.createdAt ?? '';
                      const label = entry.action ?? entry.actor ?? '';
                      const detailObj = entry.details;
                      const detailSummary = detailObj && typeof detailObj === 'object'
                        ? Object.entries(detailObj)
                            .filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== '')
                            .slice(0, 3)
                            .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
                            .join(' · ')
                        : '';
                      const meta = [entry.actor, entry.entityType].filter(Boolean).join(' · ');
                      const text = detailSummary || meta;
                      return (
                        <li
                          key={entry.id ?? `${ts}-${idx}`}
                          className="rounded border border-border bg-surface px-3 py-2 text-xs"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2 text-muted">
                            {label && <span className="font-semibold text-ink break-words">{label}</span>}
                            {ts && <span className="tabular-nums">{ts}</span>}
                          </div>
                          {text && <p className="mt-1 text-body break-words">{text}</p>}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            )}
          </div>
        )}
      </section>

      <UpdateModal
        open={updateOpen}
        onClose={() => setUpdateOpen(false)}
        currentVersion={health?.version}
      />
    </div>
  );
}
