import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { api, ApiError } from '../../lib/api';
import { useAppStore } from '../../store/app-store';
import { BackendOffline, EmptyState, formatDateTime } from '@cios/design-system';
import { UiIcon } from '../../components/icons/ui-icon';

// Activity rows show date, actor, action and detail only — neutral user
// wording. Raw trace ids, run ids and SHA-256 hashes stay hidden in the
// database; the page surfaces only a plain-SaaS integrity badge.
// Actions and statuses arrive as internal slugs (application.prepared,
// pending-approval) — render plain-word labels, never the raw slug.
function humanizeSlug(value: string): string {
  const words = value.replace(/[-_.]+/g, ' ').trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : value;
}

const KNOWN_STATUS_KEYS = new Set([
  'pending-approval',
  'ready-to-submit',
  'applied',
  'submitted',
  'failed',
  'paused',
  'completed',
  'draft',
  'preparing',
  'waiting-for-user',
  'user-control',
  'searching',
  'opening-job',
  'filling-form',
  'idle',
]);

function statusLabel(value: string, t: TFunction): string {
  if (KNOWN_STATUS_KEYS.has(value)) {
    return t(`activity.statuses.${value}`);
  }
  return humanizeSlug(value);
}

const KNOWN_ACTION_KEYS = new Set([
  'application.prepared',
  'application.submitted',
  'application.status_changed',
  'job.saved',
  'job.scam_override',
  'resume.updated',
  'resume.tailored',
  'settings.updated',
  'settings.mode_changed',
  'provider.security_updated',
  'plugin.toggled',
  'mcp.server_toggled',
  'mcp.call',
  'mcp.call_failed',
  'mcp.server_registered',
  'follow_up.approved',
  'email.update_dismissed',
  'email.update_confirmed',
  'email.transition_applied',
  'document.deleted',
  'browser.pause',
  'browser.resume',
  'browser.take-over',
  'browser.hand-back',
  'browser.user_navigate',
  'browser.user_click',
  'browser.user_fill',
  'agent.chat_run',
  'profile.created',
  'profile.updated',
  'profile.activated',
  'profile.deleted',
  'email.account_connected',
  'email.account_disconnected',
  'batch.started',
  'batch.cancelled',
  'retention.purged',
  'admin.reset',
]);

function actorLabel(actor: string, t: TFunction): string {
  if (actor.startsWith('user:')) return t('activity.actors.you');
  if (actor.startsWith('agent:')) return t('activity.actors.assistant');
  if (actor.startsWith('system')) return t('activity.actors.system');
  // Service actors arrive as slugs ("email-sync") — human label, never raw.
  return humanizeSlug(actor);
}

function actionLabel(action: string, t: TFunction): string {
  if (KNOWN_ACTION_KEYS.has(action)) {
    return t(`activity.actions.${action}`);
  }
  return humanizeSlug(action);
}

const KNOWN_PLUGIN_KEYS = new Set(['jobs', 'resume', 'applications', 'interview', 'skills', 'agent']);

function detailText(
  t: TFunction,
  details: Record<string, unknown>,
  entityType?: string,
  entityId?: string,
  action?: string,
): string | null {
  // Subject (job title — company) comes from the API for application
  // rows, so a change is never subject-less ("Changed to Interview").
  // Snapshot fallback: rows written after the snapshot carry
  // job_title / job_company in details — render those when no subject
  // was composed (the application is gone), instead of a dead row.
  const snapshotSubject = typeof details.job_title === 'string' && details.job_title
    ? (typeof details.job_company === 'string' && details.job_company
      ? `${details.job_title} — ${details.job_company}` : details.job_title)
    : '';
  const subject = typeof details.subject === 'string' && details.subject ? ` — ${details.subject}` : snapshotSubject ? ` — ${snapshotSubject}` : '';
  // LLM outcome is more specific than the run's generic "succeeded" status:
  // a fallback reply must not read "Status: Succeeded".
  if (action === 'agent.chat_run' && details.llmStatus === 'failed') return t('activity.details.assistantFallback');
  if (action === 'agent.chat_run' && details.llmStatus === 'ok') return t('activity.details.assistantCompleted');
  if (typeof details.to === 'string' && details.to) {
    return `${t('activity.details.changedTo', { status: statusLabel(details.to, t) })}${subject}`;
  }
  if (typeof details.status === 'string' && details.status) {
    return `${t('activity.details.statusValue', { status: statusLabel(details.status, t) })}${subject}`;
  }
  if (typeof details.enabled === 'boolean') {
    // Plugin rows: name the plugin ("Turned off — Jobs"), not just the action.
    const pluginName = entityType === 'plugin' && entityId
      ? (KNOWN_PLUGIN_KEYS.has(entityId) ? t(`activity.plugins.${entityId}`) : humanizeSlug(entityId))
      : '';
    const pluginSuffix = pluginName ? ` — ${pluginName}` : '';
    return `${details.enabled ? t('activity.details.turnedOn') : t('activity.details.turnedOff')}${pluginSuffix}`;
  }
  if (typeof details.mode === 'string' && details.mode) {
    return `${t('activity.details.modeValue', { mode: details.mode })}${subject}`;
  }
  // Dismissed email updates carry only a kind — name the proposal
  // ("Interview update — …") so the row is not a bare action (QA round 5).
  // Resume rows carry a different kind namespace ("master" / "tailored"
  // with a version) — name the resume, never an email kind: a
  // "Resume updated" row must not read "Email update".
  if (typeof details.kind === 'string' && details.kind) {
    if ((details.kind === 'master' || details.kind === 'tailored') && action?.startsWith('resume.')) {
      const version = typeof details.version === 'number'
        ? ` — ${t('activity.details.versionNumber', { version: details.version })}`
        : '';
      const base = details.kind === 'master'
        ? t('activity.details.masterResumeUpdated')
        : t('activity.details.tailoredResumeUpdated');
      return `${base}${version}${subject}`;
    }
    if (details.kind === 'interview' || details.kind === 'offer' || details.kind === 'rejection') {
      return `${t(`activity.details.emailKinds.${details.kind}`)}${subject}`;
    }
    // Unknown kind: fall back to the event's own title, never "Email".
    return action ? `${actionLabel(action, t)}${subject}` : null;
  }
  return null;
}

export function ActivityPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const user = useAppStore((s) => s.user);
  const canPurge = !user || user.role === 'owner' || user.role === 'admin' || user.canManageInstall === true;
  const [actor, setActor] = useState('');
  const [action, setAction] = useState('');
  const [notice, setNotice] = useState('');
  const [errorMsg, setErrorMsg] = useState('');
  const [exporting, setExporting] = useState<'csv' | 'json' | null>(null);
  const [liveRefresh, setLiveRefresh] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [confirmPurge, setConfirmPurge] = useState(false);
  const [selectedEntryId, setSelectedEntryId] = useState<string | null>(null);

  const q = useQuery({
    queryKey: ['audit-log', actor, action],
    queryFn: () => api.getAuditLog(50, undefined, actor || undefined, action || undefined),
    retry: false,
    refetchInterval: liveRefresh ? 10000 : false,
  });

  const detailQ = useQuery({
    queryKey: ['audit-log-entry', selectedEntryId],
    queryFn: () => api.getAuditLogEntry(selectedEntryId ?? ''),
    enabled: Boolean(selectedEntryId) && typeof api.getAuditLogEntry === 'function',
    retry: false,
  });

  useEffect(() => {
    if (!selectedEntryId) return undefined;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') setSelectedEntryId(null);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [selectedEntryId]);

  const purgeMut = useMutation({
    mutationFn: () => api.purgeAuditLog(90),
    onSuccess: (res) => {
      setConfirmPurge(false);
      setErrorMsg('');
      const count = typeof res?.purged === 'number' ? res.purged : (typeof res?.deleted === 'number' ? res.deleted : 0);
      setNotice(t('activity.purgeSuccess', { count }));
      void qc.invalidateQueries({ queryKey: ['audit-log'] });
    },
    onError: (err) => {
      setConfirmPurge(false);
      setNotice('');
      if (err instanceof ApiError && err.status === 403) {
        setErrorMsg(t('activity.purgeForbidden'));
      } else {
        setErrorMsg(err instanceof ApiError ? err.message : t('activity.purgeError'));
      }
    },
  });

  async function handleExport(format: 'csv' | 'json') {
    if (typeof api.exportAuditLog !== 'function') return;
    setExporting(format);
    setErrorMsg('');
    setNotice('');
    try {
      const blob = await api.exportAuditLog(format);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `cios-activity-log.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setNotice(t('activity.exportSuccess', { format: format.toUpperCase() }));
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : t('activity.exportError'));
    } finally {
      setExporting(null);
    }
  }

  async function handleStreamRefresh() {
    if (typeof api.fetchAuditLogStream !== 'function') {
      void q.refetch();
      return;
    }
    setStreaming(true);
    setErrorMsg('');
    try {
      const res = await api.fetchAuditLogStream(true);
      await res.text().catch(() => '');
      await q.refetch();
      setNotice(t('activity.streamRefreshed'));
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : t('activity.streamError'));
    } finally {
      setStreaming(false);
    }
  }

  if (q.isError && q.error instanceof ApiError && q.error.code === 'BACKEND_UNAVAILABLE') return <BackendOffline onRetry={() => void q.refetch()} />;
  const chainValid = q.data?.chainValid;
  const fallbackEntry = selectedEntryId ? q.data?.items.find((item) => item.id === selectedEntryId) ?? null : null;
  const detailEntry = detailQ.data ?? fallbackEntry;
  const canOpenDetail = typeof api.getAuditLogEntry === 'function';
  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-ink">{t('activity.title')}</h1>
          <p className="mt-1 text-sm text-muted">{t('activity.subtitle')}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {q.data && (
            <span
              role="status"
              className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold"
              style={
                chainValid === true
                  ? { background: 'var(--color-success-bg)', color: 'var(--color-success)' }
                  : chainValid === false
                    ? { background: 'var(--color-error-bg)', color: 'var(--color-error)' }
                    : { background: 'var(--color-surface-muted)', color: 'var(--color-muted)' }
              }
            >
              <UiIcon name="shield-check" size={14} />
              <span>
                {chainValid === true
                  ? t('activity.logVerified')
                  : chainValid === false
                    ? t('activity.logNeedsReview')
                    : t('activity.integrityUnavailable')}
              </span>
            </span>
          )}
        </div>
      </div>

      <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); void q.refetch(); }}>
          <label htmlFor="actor" className="sr-only">{t('activity.filterActor')}</label>
          <input id="actor" className="input max-w-xs" value={actor} onChange={(e) => setActor(e.target.value)} placeholder={t('activity.filterActivityPlaceholder')} />
          <label htmlFor="action-f" className="sr-only">{t('activity.filterAction')}</label>
          <input id="action-f" className="input max-w-xs" value={action} onChange={(e) => setAction(e.target.value)} placeholder={t('activity.filterAction')} />
          <button type="submit" className="btn-soft">{t('activity.filterButton')}</button>
          {(actor || action) && (
            <button type="button" className="btn-ghost" onClick={() => { setActor(''); setAction(''); }}>
              {t('jobs.clearFilters')}
            </button>
          )}
        </form>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn-soft text-xs"
            aria-pressed={liveRefresh}
            onClick={() => setLiveRefresh((v) => !v)}
          >
            {liveRefresh ? t('activity.liveRefreshOn') : t('activity.liveRefreshOff')}
          </button>
          {typeof api.fetchAuditLogStream === 'function' && (
            <button
              type="button"
              className="btn-soft text-xs"
              disabled={streaming}
              onClick={() => void handleStreamRefresh()}
            >
              {t('activity.streamRefreshButton')}
            </button>
          )}
          {typeof api.exportAuditLog === 'function' && (
            <>
              <button
                type="button"
                className="btn-secondary text-xs"
                disabled={exporting !== null}
                onClick={() => void handleExport('csv')}
              >
                {exporting === 'csv' ? t('activity.exporting') : t('activity.exportCsv')}
              </button>
              <button
                type="button"
                className="btn-secondary text-xs"
                disabled={exporting !== null}
                onClick={() => void handleExport('json')}
              >
                {exporting === 'json' ? t('activity.exporting') : t('activity.exportJson')}
              </button>
            </>
          )}
          {canPurge && typeof api.purgeAuditLog === 'function' && (
            confirmPurge ? (
              <span className="inline-flex flex-wrap items-center gap-2 text-xs">
                <span className="text-muted">{t('activity.purgeConfirmText', { days: 90 })}</span>
                <button
                  type="button"
                  className="btn-primary text-xs"
                  disabled={purgeMut.isPending}
                  onClick={() => purgeMut.mutate()}
                >
                  {purgeMut.isPending ? t('activity.purging') : t('activity.purgeConfirmButton')}
                </button>
                <button
                  type="button"
                  className="btn-ghost text-xs"
                  disabled={purgeMut.isPending}
                  onClick={() => setConfirmPurge(false)}
                >
                  {t('common.cancel')}
                </button>
              </span>
            ) : (
              <button
                type="button"
                className="btn-ghost text-xs"
                onClick={() => { setErrorMsg(''); setNotice(''); setConfirmPurge(true); }}
              >
                {t('activity.purgeButton')}
              </button>
            )
          )}
        </div>
      </div>

      {notice && <p role="status" className="mt-3 text-sm font-semibold text-ink">{notice}</p>}
      {errorMsg && <p role="alert" className="mt-3 text-sm font-semibold" style={{ color: 'var(--color-error)' }}>{errorMsg}</p>}

      <div className="mt-5">
        {q.isPending ? <p role="status">{t('activity.loadingActivity')}</p>
          : !q.data || q.data.items.length === 0 ? <EmptyState title={t('activity.emptyTitle')} body={t('activity.emptyBody')} />
          : (
            <ol className="card divide-y border-subtle">
              {q.data.items.map((e) => {
                const detail = detailText(t, e.details ?? {}, e.entityType, e.entityId, e.action);
                const label = actionLabel(e.action, t);
                return (
                  <li key={e.id}>
                    {canOpenDetail ? (
                      <button
                        type="button"
                        aria-label={t('activity.viewDetailsAria', { action: label })}
                        onClick={() => setSelectedEntryId(e.id)}
                        className="flex w-full flex-wrap items-baseline justify-between gap-2 px-4 py-3 text-start text-sm hover:bg-surface-muted focus:outline-none focus:ring-2 focus:ring-primary"
                      >
                        <div className="min-w-0 flex-1">
                          <p className="font-semibold text-ink">{label}</p>
                          {detail && <p className="mt-0.5 text-muted">{detail}</p>}
                        </div>
                        <p className="shrink-0 text-xs text-muted">{actorLabel(e.actor, t)} · {formatDateTime(e.createdAt)}</p>
                      </button>
                    ) : (
                      <div className="flex flex-wrap items-baseline justify-between gap-2 px-4 py-3 text-sm">
                        <div className="min-w-0 flex-1">
                          <p className="font-semibold text-ink">{label}</p>
                          {detail && <p className="mt-0.5 text-muted">{detail}</p>}
                        </div>
                        <p className="shrink-0 text-xs text-muted">{actorLabel(e.actor, t)} · {formatDateTime(e.createdAt)}</p>
                      </div>
                    )}
                  </li>
                );
              })}
            </ol>
          )}
      </div>

      {selectedEntryId && (
        <div
          className="fixed inset-0 z-50 flex justify-end"
          style={{ background: 'var(--color-overlay)' }}
          role="presentation"
          onClick={(ev) => { if (ev.target === ev.currentTarget) setSelectedEntryId(null); }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="activity-detail-title"
            className="flex h-full w-full max-w-md flex-col overflow-y-auto border-s border-border p-5 shadow-lg"
            style={{ background: 'var(--color-surface)' }}
          >
            <div className="flex items-start justify-between gap-2">
              <h2 id="activity-detail-title" className="text-lg font-bold text-ink">{t('activity.detailDrawerTitle')}</h2>
              <button type="button" className="btn-ghost text-sm" onClick={() => setSelectedEntryId(null)}>
                {t('common.close')}
              </button>
            </div>
            {detailQ.isPending && !detailEntry ? (
              <p role="status" className="mt-4 text-sm text-muted">{t('activity.detailLoading')}</p>
            ) : detailQ.isError && !detailEntry ? (
              <p role="alert" className="mt-4 text-sm" style={{ color: 'var(--color-error)' }}>
                {detailQ.error instanceof ApiError ? detailQ.error.message : t('activity.detailError')}
              </p>
            ) : detailEntry ? (
              <div className="mt-4 space-y-3 text-sm">
                {detailQ.isError && (
                  <p role="alert" className="text-xs" style={{ color: 'var(--color-error)' }}>
                    {t('activity.detailError')}
                  </p>
                )}
                <p className="text-base font-semibold text-ink">{actionLabel(detailEntry.action, t)}</p>
                <dl className="space-y-1.5 border-t border-subtle pt-3 text-xs">
                  <div>
                    <dt className="inline font-semibold text-ink">{t('activity.detailActor')}: </dt>
                    <dd className="inline text-muted">{actorLabel(detailEntry.actor, t)}</dd>
                  </div>
                  <div>
                    <dt className="inline font-semibold text-ink">{t('activity.detailTimestamp')}: </dt>
                    <dd className="inline text-muted">{formatDateTime(detailEntry.createdAt)}</dd>
                  </div>
                  <div>
                    <dt className="inline font-semibold text-ink">{t('activity.detailEntity')}: </dt>
                    <dd className="inline text-muted break-all">{detailEntry.entityType} / {detailEntry.entityId}</dd>
                  </div>
                  {detailEntry.traceId && (
                    <div>
                      <dt className="inline font-semibold text-ink">{t('activity.detailTraceId')}: </dt>
                      <dd className="inline font-mono text-muted break-all">{detailEntry.traceId}</dd>
                    </div>
                  )}
                  {detailEntry.runId && (
                    <div>
                      <dt className="inline font-semibold text-ink">{t('activity.detailRunId')}: </dt>
                      <dd className="inline font-mono text-muted break-all">{detailEntry.runId}</dd>
                    </div>
                  )}
                </dl>
                <div>
                  <h3 className="text-xs font-semibold text-ink">{t('activity.detailPayload')}</h3>
                  <pre
                    dir="ltr"
                    className="mt-1.5 max-h-96 overflow-auto rounded-lg border border-border p-3 text-xs text-ink"
                    style={{ background: 'var(--color-surface-muted)' }}
                  >
                    {JSON.stringify(detailEntry.details ?? {}, null, 2)}
                  </pre>
                </div>
              </div>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
}
