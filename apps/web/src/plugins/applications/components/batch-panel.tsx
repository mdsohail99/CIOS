import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import {
  APPLICATION_STATUSES,
  type ApplicationBatchOut, type ApplicationStatus, type ApplyMode, type BatchStatus,
} from '../../../lib/types';
import { StatusPill, formatDate } from '@cios/design-system';

const MODE_KEYS: ApplyMode[] = ['review', 'hybrid', 'auto'];

const BATCH_STATUS_STYLE: Record<BatchStatus, { bg: string; fg: string }> = {
  queued: { bg: 'var(--color-info-bg)', fg: 'var(--color-info)' },
  running: { bg: 'var(--color-info-bg)', fg: 'var(--color-info)' },
  paused: { bg: 'var(--color-warning-bg)', fg: 'var(--color-warning)' },
  completed: { bg: 'var(--color-success-bg)', fg: 'var(--color-success)' },
  cancelled: { bg: 'var(--color-surface-muted)', fg: 'var(--color-muted)' },
  failed: { bg: 'var(--color-error-bg)', fg: 'var(--color-error)' },
};

const ACTIVE_STATUSES: BatchStatus[] = ['queued', 'running', 'paused'];

/** Server cap (MAX_ITEMS in batch_service.py): the service truncates silently,
 * so the request names the count it will actually run. */
const MAX_BATCH_ITEMS = 100;

function isActive(status: BatchStatus): boolean {
  return ACTIVE_STATUSES.includes(status);
}

function isApplicationStatus(status: string): status is ApplicationStatus {
  return (APPLICATION_STATUSES as string[]).includes(status);
}

interface BatchPanelProps {
  /** Jobs the user picked for a new batch. Omitted on the Applications page,
   * which only shows the latest batch and its controls. */
  jobIds?: string[];
  onStarted?: (batch: ApplicationBatchOut) => void;
}

export function BatchPanel({ jobIds = [], onStarted }: BatchPanelProps) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [mode, setMode] = useState<ApplyMode>('review');
  const [consent, setConsent] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const needsConsent = mode !== 'review';
  // What the batch will actually run, not what the user ticked.
  const runCount = Math.min(jobIds.length, MAX_BATCH_ITEMS);
  const capped = jobIds.length > runCount;

  // The consent dialog takes focus when it opens, so keyboard users land inside it.
  const consentDialogRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (confirming) consentDialogRef.current?.focus();
  }, [confirming]);

  // Preflight is the readiness gate: Start stays disabled until it says ready.
  const preflightQ = useQuery({
    queryKey: ['batch-preflight', mode, jobIds],
    queryFn: () => api.preflightApplicationBatch({ mode, jobIds }),
    enabled: jobIds.length > 0,
    retry: false,
  });

  const batchesQ = useQuery({
    queryKey: ['application-batches'],
    queryFn: () => api.listApplicationBatches(),
    retry: false,
    refetchInterval: (query) =>
      (query.state.data ?? []).some((b) => isActive(b.status)) ? 5000 : false,
  });

  // Active batch first, else the most recently updated one.
  const batch = useMemo(() => {
    const list = batchesQ.data ?? [];
    return list.find((b) => isActive(b.status))
      ?? [...list].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt))[0]
      ?? null;
  }, [batchesQ.data]);
  const batchActive = !!batch && isActive(batch.status);

  const detailQ = useQuery({
    queryKey: ['application-batch', batch?.id],
    queryFn: () => api.getApplicationBatch(batch?.id ?? ''),
    enabled: !!batch?.id,
    retry: false,
    refetchInterval: batchActive ? 4000 : false,
  });

  const start = useMutation({
    mutationFn: () => api.startApplicationBatch({
      mode, jobIds, consentConfirmed: needsConsent ? consent : false, maxItems: runCount,
    }),
    onSuccess: (created) => {
      setConfirming(false);
      setNotice(t('batch.startedNotice', {
        count: created.counts.total,
        mode: t(`batch.modes.${created.mode}.label`),
      }));
      void qc.invalidateQueries({ queryKey: ['application-batches'] });
      void qc.invalidateQueries({ queryKey: ['applications'] });
      onStarted?.(created);
    },
    onError: (e) => {
      setConfirming(false);
      setError(e instanceof ApiError ? e.message : t('batch.startError'));
    },
  });

  const control = useMutation({
    mutationFn: (action: 'pause' | 'resume' | 'cancel') => {
      const id = batch?.id ?? '';
      return action === 'pause' ? api.pauseApplicationBatch(id)
        : action === 'resume' ? api.resumeApplicationBatch(id)
        : api.cancelApplicationBatch(id);
    },
    onSuccess: (_r, action) => {
      setError('');
      setNotice(action === 'pause' ? t('batch.pausedNotice')
        : action === 'resume' ? t('batch.resumedNotice')
        : t('batch.cancelledNotice'));
      void qc.invalidateQueries({ queryKey: ['application-batches'] });
      void qc.invalidateQueries({ queryKey: ['application-batch'] });
    },
    onError: (e) => setError(e instanceof ApiError ? e.message : t('batch.controlError')),
  });

  const itemAction = useMutation({
    mutationFn: ({ itemId, action }: { itemId: string; action: 'approve' | 'skip' | 'retry' }) =>
      api.actOnBatchItem(batch?.id ?? '', itemId, action),
    onSuccess: (_res, vars) => {
      setError('');
      setNotice(t('batch.itemActionSuccess', { action: vars.action }));
      void qc.invalidateQueries({ queryKey: ['application-batches'] });
      void qc.invalidateQueries({ queryKey: ['application-batch'] });
      void qc.invalidateQueries({ queryKey: ['applications'] });
    },
    onError: (e) => {
      setNotice('');
      setError(e instanceof ApiError ? e.message : t('batch.itemActionError'));
    },
  });

  const ready = preflightQ.data?.ready === true;
  const canStart = jobIds.length > 0 && ready && (!needsConsent || consent) && !start.isPending;
  const preflightError = preflightQ.isError
    ? (preflightQ.error instanceof ApiError ? preflightQ.error.message : t('batch.backendNoAnswer'))
    : '';

  const items = detailQ.data?.items ?? batch?.items ?? [];
  const total = batch?.counts.total ?? 0;
  const completed = batch?.counts.completed ?? 0;
  const percent = total > 0 ? Math.round((completed / total) * 100) : 0;

  function handleStartClick() {
    setError('');
    setNotice('');
    if (needsConsent) setConfirming(true);
    else start.mutate();
  }

  if (jobIds.length === 0 && !batch) return null;

  return (
    <>
      {jobIds.length > 0 && (
        <section aria-labelledby="batch-composer-title" className="card p-5">
          <h2 id="batch-composer-title" className="text-lg font-semibold text-ink">
            {t('batch.composerTitle', { count: jobIds.length })}
          </h2>
          {capped && (
            <p role="status" className="mt-1 text-sm font-semibold" style={{ color: 'var(--color-warning)' }}>
              {t('batch.capWarning', { max: MAX_BATCH_ITEMS })}
            </p>
          )}
          <div className="mt-3">
            <label htmlFor="batch-mode" className="text-sm font-semibold text-ink">{t('batch.batchModeLabel')}</label>
            <select
              id="batch-mode" className="input mt-1 max-w-xs" value={mode}
              onChange={(e) => {
                setMode(e.target.value as ApplyMode);
                setConsent(false);
                setConfirming(false);
              }}
            >
              {MODE_KEYS.map((m) => (
                <option key={m} value={m}>{t(`batch.modes.${m}.label`)}</option>
              ))}
            </select>
            <p className="mt-1 text-sm text-muted">{t(`batch.modes.${mode}.copy`)}</p>
          </div>

          <div className="mt-4">
            <h3 className="text-sm font-semibold text-ink">{t('batch.preflightHeading')}</h3>
            {preflightQ.isPending ? (
              <p role="status" className="mt-1 text-sm text-muted">{t('batch.checkingReadiness')}</p>
            ) : preflightError ? (
              <p role="alert" className="mt-1 text-sm" style={{ color: 'var(--color-error)' }}>
                {t('batch.preflightError', { error: preflightError })}
              </p>
            ) : (
              <>
                <ul className="mt-2 space-y-2">
                  {(preflightQ.data?.checks ?? []).map((c) => (
                    <li key={c.key} className="flex items-start gap-2 text-sm">
                      <span
                        aria-hidden="true" className="mt-0.5 shrink-0 font-bold"
                        style={{ color: c.ok ? 'var(--color-success)' : 'var(--color-error)' }}
                      >
                        {c.ok ? '✓' : '✕'}
                      </span>
                      <span className="min-w-0 break-words">
                        <span className="font-semibold text-ink">{c.label}</span>
                        <span className="block text-xs text-muted">{c.ok ? t('batch.passed') : (c.detail ?? t('batch.needsAttention'))}</span>
                      </span>
                    </li>
                  ))}
                </ul>
                <p role="status" className="mt-2 text-sm font-semibold text-ink">
                  {preflightQ.data
                    ? t('batch.eligibilitySummary', {
                      eligible: preflightQ.data.eligible,
                      blocked: preflightQ.data.blocked,
                      readiness: ready ? t('batch.readyToStart') : t('batch.notReadyToStart'),
                    })
                    : ''}
                </p>
              </>
            )}
          </div>

          {needsConsent && (
            <label className="mt-4 flex items-start gap-2 text-sm text-ink">
              <input
                type="checkbox" className="mt-0.5 h-5 w-5 shrink-0"
                checked={consent} onChange={(e) => setConsent(e.target.checked)}
              />
              <span>{t('batch.consentLabel')}</span>
            </label>
          )}

          <div className="mt-4 flex flex-wrap items-center gap-2">
            <button type="button" className="btn-primary" disabled={!canStart} onClick={handleStartClick}>
              {start.isPending ? t('batch.starting') : t('batch.startBatch')}
            </button>
            {preflightQ.data && !ready && <span className="text-xs text-muted">{t('batch.fixChecksHint')}</span>}
          </div>
        </section>
      )}

      {confirming && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: 'var(--color-overlay)' }}>
          <div
            ref={consentDialogRef} tabIndex={-1}
            role="dialog" aria-modal="true" aria-labelledby="batch-consent-title"
            className="card max-h-[90vh] w-full max-w-md overflow-y-auto p-5"
          >
            <h2 id="batch-consent-title" className="text-lg font-bold text-ink">
              {t('batch.confirmDialogTitle', { mode: t(`batch.modes.${mode}.label`).toLowerCase() })}
            </h2>
            <p className="mt-2 text-sm text-ink">
              {capped
                ? t('batch.confirmDialogBodyCapped', { count: runCount, selected: jobIds.length })
                : t('batch.confirmDialogBody', { count: runCount })}
            </p>
            <p className="mt-2 text-sm text-muted">
              {t('batch.confirmDialogConsent', { state: consent ? t('batch.consentConfirmed') : t('batch.consentNotGiven') })}
            </p>
            <div className="mt-4 flex flex-wrap justify-end gap-2">
              <button type="button" className="btn-secondary" onClick={() => setConfirming(false)}>{t('batch.goBack')}</button>
              <button type="button" className="btn-primary" disabled={!consent || start.isPending} onClick={() => start.mutate()}>
                {start.isPending ? t('batch.starting') : t('batch.confirmAndStart')}
              </button>
            </div>
          </div>
        </div>
      )}

      {batch && (
        <section aria-labelledby="batch-progress-title" className="card mt-4 p-5">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0">
              <h2 id="batch-progress-title" className="text-lg font-semibold text-ink">
                {batchActive ? t('batch.activeBatch') : t('batch.latestBatch')}
              </h2>
              <p className="mt-1 text-sm text-muted break-words">
                {t('batch.batchMeta', {
                  mode: t(`batch.modes.${batch.mode}.label`),
                  status: t(`batch.statuses.${batch.status}`),
                  limit: batch.maxItems,
                })}
                {batch.consentConfirmed ? t('batch.batchMetaConsent') : ''}
              </p>
            </div>
            <span
              className="shrink-0 rounded-full px-2.5 py-1 text-xs font-semibold"
              style={{ background: BATCH_STATUS_STYLE[batch.status].bg, color: BATCH_STATUS_STYLE[batch.status].fg }}
            >
              {t(`batch.statuses.${batch.status}`)}
            </span>
          </div>

          <p role="status" className="mt-3 text-sm font-semibold text-ink">
            {t('batch.progressSummary', { completed, total, percent })}
          </p>
          <div
            className="mt-2 h-2 w-full overflow-hidden rounded-full" role="progressbar"
            aria-label={t('batch.progressAria')} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}
            aria-valuetext={t('batch.progressValueText', { completed, total })}
            style={{ background: 'var(--color-surface-muted)' }}
          >
            <div className="h-full rounded-full" style={{ width: `${percent}%`, background: 'var(--color-primary)' }} />
          </div>
          <p className="mt-2 text-xs text-muted break-words">
            {t('batch.countsLine', {
              applied: batch.counts.applied,
              readyToSubmit: batch.counts.readyToSubmit,
              waitingForUser: batch.counts.waitingForUser,
              expired: batch.counts.expired,
              submissionUnknown: batch.counts.submissionUnknown,
              failed: batch.counts.failed,
            })}
          </p>

          <div className="mt-3 flex flex-wrap items-center gap-2">
            <button
              type="button" className="btn-secondary"
              disabled={batch.status !== 'running' || control.isPending}
              onClick={() => control.mutate('pause')}
            >{t('batch.pause')}</button>
            <button
              type="button" className="btn-secondary"
              disabled={batch.status !== 'paused' || control.isPending}
              onClick={() => control.mutate('resume')}
            >{t('batch.resume')}</button>
            <button
              type="button" className="btn-ghost"
              disabled={!isActive(batch.status) || control.isPending}
              onClick={() => control.mutate('cancel')}
            >{t('batch.cancelBatch')}</button>
          </div>

          <h3 className="mt-4 text-sm font-semibold text-ink">{t('batch.applicationsHeading')}</h3>
          {detailQ.isError ? (
            <p role="alert" className="mt-1 text-sm" style={{ color: 'var(--color-error)' }}>
              {t('batch.itemsLoadError')}
            </p>
          ) : detailQ.isPending && batch.items === undefined ? (
            <p role="status" className="mt-1 text-sm text-muted">{t('batch.loadingItems')}</p>
          ) : items.length === 0 ? (
            <p className="mt-1 text-sm text-muted">{t('batch.noItems')}</p>
          ) : (
            <ul className="mt-2 space-y-2">
              {items.map((item) => (
                <li key={item.id} className="rounded-lg border p-3" style={{ borderColor: 'var(--color-border)' }}>
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-semibold text-ink break-words">{t('batch.jobLabel', { id: item.jobId })}</p>
                      {item.detail && <p className="mt-1 text-xs text-muted break-words">{item.detail}</p>}
                      <p className="mt-1 text-xs text-muted">{t('batch.updatedAt', { date: formatDate(item.updatedAt) })}</p>
                    </div>
                    <span className="shrink-0">
                      {isApplicationStatus(item.status)
                        ? <StatusPill status={item.status} />
                        : <span className="text-xs font-semibold text-muted">{item.status}</span>}
                    </span>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    {item.applicationId && (
                      <Link to={`/applications/${item.applicationId}`} className="inline-block text-sm font-semibold underline">
                        {t('batch.openApplication')}
                      </Link>
                    )}
                    {typeof api.actOnBatchItem === 'function' && (
                      <>
                        <button
                          type="button"
                          className="btn-soft px-2.5 py-1 text-xs"
                          aria-label={t('batch.itemActionAria', { action: t('batch.itemApprove'), jobId: item.jobId })}
                          disabled={itemAction.isPending && itemAction.variables?.itemId === item.id}
                          onClick={() => itemAction.mutate({ itemId: item.id, action: 'approve' })}
                        >
                          {t('batch.itemApprove')}
                        </button>
                        <button
                          type="button"
                          className="btn-ghost px-2.5 py-1 text-xs"
                          aria-label={t('batch.itemActionAria', { action: t('batch.itemSkip'), jobId: item.jobId })}
                          disabled={itemAction.isPending && itemAction.variables?.itemId === item.id}
                          onClick={() => itemAction.mutate({ itemId: item.id, action: 'skip' })}
                        >
                          {t('batch.itemSkip')}
                        </button>
                        <button
                          type="button"
                          className="btn-secondary px-2.5 py-1 text-xs"
                          aria-label={t('batch.itemActionAria', { action: t('batch.itemRetry'), jobId: item.jobId })}
                          disabled={itemAction.isPending && itemAction.variables?.itemId === item.id}
                          onClick={() => itemAction.mutate({ itemId: item.id, action: 'retry' })}
                        >
                          {t('batch.itemRetry')}
                        </button>
                      </>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {error && <p role="alert" className="mt-3 text-sm" style={{ color: 'var(--color-error)' }}>{error}</p>}
      {notice && <p role="status" className="mt-3 text-sm font-semibold text-ink">{notice}</p>}
    </>
  );
}
