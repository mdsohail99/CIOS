import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../lib/api';
import { APPLICATION_STATUSES, type ApplicationStatus, type BrowserSession } from '../../lib/types';
import { BackendOffline, EmptyState, STATUS_LABEL, StatusPill, formatDate, formatSalary } from '@cios/design-system';
import { ApplyModeInline } from './components/apply-mode-inline';
import { BatchPanel } from './components/batch-panel';
import { ContactsTab } from './components/contacts-tab';
import { EmailProviderBadge } from './components/email-provider-badge';
import { RejectionLearningCard } from './components/rejection-learning-card';
import { TrashTab } from './components/trash-tab';

const PAGE_SIZE = 20;
const MAX_LIMIT = 100;

// -- browser-fill evidence (QA: "Ready to submit" may only be shown
// when the page actually loaded and at least one field was actually
// filled). See application-detail-page.tsx: GET /api/v1/agent/browser
// returns the user's LATEST browser session only, and the Application
// record carries no browser link — so a failed chat-prepare is only
// visible here when the latest session belongs to this application
// and its step log shows a `navigation-error` or no `fill` step at
// all. No session, or a session for another application, is no
// evidence of a failed attempt: the direct UI prepare flow (no browser
// at all) keeps "Ready to submit".
function browserAttemptFilledNothing(session: BrowserSession | null | undefined, applicationId: string): boolean {
  if (!session || session.applicationId !== applicationId || session.steps.length === 0) return false;
  const navigationFailed = session.steps.some((s) => s.action === 'navigation-error');
  const fieldsFilled = session.steps.filter((s) => s.action === 'fill' || s.action === 'fill-preserved').length;
  return navigationFailed || fieldsFilled === 0;
}

/** Normalise GET /api/v1/agent/browser: the session object itself when
 * there is one, { session: null } when there is none. */
async function fetchLatestBrowserSession(): Promise<BrowserSession | null> {
  const raw = (await api.getBrowserSession()) as unknown;
  if (raw && typeof raw === 'object' && 'session' in (raw as Record<string, unknown>)) {
    return (raw as { session: BrowserSession | null }).session;
  }
  return raw as BrowserSession | null;
}

export function ApplicationsPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const statusFilter = (searchParams.get('status') as ApplicationStatus | null) ?? '';
  // Paging is tied to the filter it was set under: a new filter starts back at the first page.
  const [paging, setPaging] = useState({ filter: statusFilter, limit: PAGE_SIZE });
  const limit = paging.filter === statusFilter ? paging.limit : PAGE_SIZE;
  const loadMore = () => setPaging({ filter: statusFilter, limit: Math.min(MAX_LIMIT, limit + PAGE_SIZE) });
  const [msg, setMsg] = useState('');
  const [gmailBlocked, setGmailBlocked] = useState(false);
  // Section 4.2: Contacts is a sub-tab of /applications, not a new page.
  const [view, setView] = useState<'pipeline' | 'contacts' | 'trash'>('pipeline');

  // Gmail connection state is the only honest basis for the header and
  // for offering a sync: the backend reports connected only when a Gmail
  // OAuth refresh token is actually in the vault (GET /api/v1/email/status).
  const gmailQ = useQuery({ queryKey: ['gmail-status'], queryFn: () => api.getGmailStatus(), retry: false });
  const gmailConnected = gmailQ.data?.connected === true;
  const gmailKnownDisconnected = gmailQ.data?.connected === false;

  // Load more grows the limit (20 → 40 → … → 100): the list endpoint
  // takes a limit but returns no cursor (hasMore is always false), so
  // cursor pagination would silently stop at 20. Growing the limit is
  // the real pagination the API supports, and it can reach the same 100
  // the email-update picker fetches.
  const q = useQuery({
    queryKey: ['applications', statusFilter, limit],
    queryFn: () => api.getApplications(statusFilter || undefined, limit), retry: false,
  });
  const sync = useMutation({
    mutationFn: () => api.syncGmail(),
    onSuccess: (r) => {
      setGmailBlocked(false);
      setMsg(t('applications.gmailSyncResult', { processed: r.emailsProcessed, awaiting: r.updatesAwaitingConfirmation }));
      void qc.invalidateQueries({ queryKey: ['applications'] });
      void qc.invalidateQueries({ queryKey: ['email-updates'] });
    },
    onError: (e) => {
      // The backend 409 is correct and honest — Gmail really is not
      // connected — but its detail names a raw API route. Users get plain
      // words and a button instead; the route never appears in the UI.
      const notConnected = (e instanceof ApiError && (e.status === 409 || /not connected/i.test(e.message)));
      if (notConnected) { setGmailBlocked(true); setMsg(t('applications.gmailNotConnectedSync')); }
      else setMsg(e instanceof ApiError ? e.message : t('applications.emailSyncPaused'));
    },
  });
  const compare = useMutation({
    mutationFn: (ids: string[]) => api.getOfferComparison(ids),
    onSuccess: (c) => setMsg(t('applications.offerComparisonReady', {
      count: c.offers.length,
      salary: formatSalary(c.offers[0]?.salary, undefined, t('jobs.salaryNotDisclosed')),
    })),
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('applications.offerComparisonNeeds')),
  });
  // Email updates awaiting confirmation (QA round 4): Interview / Offer /
  // Rejected proposals from Gmail. Without this queue there was no UI
  // anywhere to confirm or dismiss one — the sync message just said an
  // update was awaiting confirmation, forever.
  const updatesQ = useQuery({ queryKey: ['email-updates'], queryFn: () => api.listEmailUpdates(), retry: false });
  // Latest browser session: the only evidence that a chat-prepared
  // application was (or was not) actually filled in the browser.
  // Fetched once — the failed-attempt case it guards is a settled
  // session, not a live one. A fetch failure leaves no session, so
  // the list keeps "Ready to submit" rather than demoting on no data.
  const browserQ = useQuery({ queryKey: ['agent-browser', 'latest'], queryFn: fetchLatestBrowserSession, retry: false });
  // The picker for an unmatched email must see every application, not
  // just the 20 on the current page (QA round 5: with more than 20
  // applications an older one could not be picked).
  const allAppsQ = useQuery({ queryKey: ['applications', 'all'], queryFn: () => api.getApplications(undefined, 100), retry: false });
  // >7-day no-reply banner (spec §4.2): the server decides which
  // applications are past the window and not yet chased.
  const overdueQ = useQuery({ queryKey: ['follow-ups', 'overdue'], queryFn: () => api.listOverdueFollowUps(), retry: false });
  const [updateApp, setUpdateApp] = useState<Record<string, string>>({});
  const confirmUpdate = useMutation({
    mutationFn: ({ id, confirm, applicationId, status }: { id: string; confirm: boolean; applicationId?: string; status?: ApplicationStatus }) =>
      api.confirmEmailUpdate(id, confirm, applicationId, status),
    onSuccess: (_r, v) => {
      setMsg(v.confirm ? t('applications.emailUpdateConfirmed') : t('applications.emailUpdateDismissed'));
      void qc.invalidateQueries({ queryKey: ['email-updates'] });
      void qc.invalidateQueries({ queryKey: ['applications'] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('applications.emailUpdateFailed')),
  });

  if (q.isError && q.error instanceof ApiError && q.error.code === 'BACKEND_UNAVAILABLE') return <BackendOffline onRetry={() => void q.refetch()} />;
  const apps = q.data?.items ?? [];
  const offers = apps.filter((a) => a.status === 'offer');
  const mayHaveMore = apps.length >= limit && limit < MAX_LIMIT;

  function handleSync() {
    // When the connection state is already known, say so up front instead
    // of calling sync and surfacing the backend's 409 detail.
    if (gmailKnownDisconnected) {
      setGmailBlocked(true);
      setMsg(t('applications.gmailNotConnectedSync'));
      return;
    }
    sync.mutate();
  }

  const statusLabel = (s: ApplicationStatus) => t(`applications.statuses.${s}`, { defaultValue: STATUS_LABEL[s] });

  return (
    <div>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h1 className="text-2xl font-bold text-ink">{t('applications.title')}</h1>
        <ApplyModeInline />
      </div>
      {gmailQ.isPending ? (
        <p className="mt-1 text-sm text-muted">{t('applications.checkingGmail')}</p>
      ) : gmailConnected ? (
        <p className="mt-1 text-sm text-muted">
          {t('applications.gmailConnectedHeader', { minutes: gmailQ.data?.syncIntervalMinutes ?? 15 })}
        </p>
      ) : (
        <p className="mt-1 text-sm text-muted">
          {t('applications.gmailDisconnectedHeader')}{' '}
          <Link to="/settings/email" className="font-semibold text-primary underline underline-offset-2">{t('applications.connectGmail')}</Link>
        </p>
      )}
      <div className="mt-5 flex flex-wrap gap-2 border-b border-border" role="tablist" aria-label={t('applications.viewsAria')}>
        <button type="button" role="tab" id="tab-pipeline" aria-selected={view === 'pipeline'}
          aria-controls="panel-pipeline" onClick={() => setView('pipeline')}
          className={`inline-flex min-h-touch items-center border-b-2 px-3 py-2 text-sm font-semibold transition-colors lg:min-h-0 lg:py-2.5 ${
            view === 'pipeline' ? 'border-primary text-primary' : 'border-transparent text-muted hover:text-ink'
          }`}>{t('applications.pipelineTab')}</button>
        <button type="button" role="tab" id="tab-contacts" aria-selected={view === 'contacts'}
          aria-controls="panel-contacts" onClick={() => setView('contacts')}
          className={`inline-flex min-h-touch items-center border-b-2 px-3 py-2 text-sm font-semibold transition-colors lg:min-h-0 lg:py-2.5 ${
            view === 'contacts' ? 'border-primary text-primary' : 'border-transparent text-muted hover:text-ink'
          }`}>{t('applications.contactsTab')}</button>
        <button type="button" role="tab" id="tab-trash" aria-selected={view === 'trash'}
          aria-controls="panel-trash" onClick={() => setView('trash')}
          className={`inline-flex min-h-touch items-center border-b-2 px-3 py-2 text-sm font-semibold transition-colors lg:min-h-0 lg:py-2.5 ${
            view === 'trash' ? 'border-primary text-primary' : 'border-transparent text-muted hover:text-ink'
          }`}>{t('trash.tab')}</button>
      </div>
      {view === 'contacts' ? (
        <div role="tabpanel" id="panel-contacts" aria-labelledby="tab-contacts"><ContactsTab applications={allAppsQ.data?.items ?? apps} /></div>
      ) : view === 'trash' ? (
        <div role="tabpanel" id="panel-trash" aria-labelledby="tab-trash"><TrashTab /></div>
      ) : (
      <div role="tabpanel" id="panel-pipeline" aria-labelledby="tab-pipeline">
      <div className="mt-5 flex flex-wrap items-center gap-3">
        <label htmlFor="status-filter" className="text-sm font-semibold text-ink">{t('applications.filterByStatus')}</label>
        <select id="status-filter" className="input w-full sm:w-auto sm:min-w-[200px]" value={statusFilter}
          onChange={(e) => { const v = e.target.value; setSearchParams(v ? { status: v } : {}, { replace: true }); }}>
          <option value="">{t('applications.allStatuses')}</option>
          {APPLICATION_STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
        </select>
        <button type="button" className="btn-soft" onClick={handleSync} disabled={sync.isPending}>{sync.isPending ? t('applications.syncing') : t('applications.syncGmailInbox')}</button>
        {offers.length >= 2 && <button type="button" className="btn-soft" onClick={() => compare.mutate(offers.slice(0, 4).map((a) => a.id))}>{t('applications.compareOffers')} ({offers.length})</button>}
      </div>
      {msg && <p role="status" className="mt-3 text-sm font-semibold">{msg}</p>}
      {gmailBlocked && (
        <p className="mt-3"><Link to="/settings/email" className="btn-soft">{t('applications.connectGmailSettings')}</Link></p>
      )}
      <BatchPanel />
      <RejectionLearningCard />
      {(overdueQ.data?.length ?? 0) > 0 && (
        <section aria-labelledby="overdue-follow-ups" className="card mt-6 p-5">
          <h2 id="overdue-follow-ups" className="text-lg font-semibold text-ink">{t('applications.waitingOnReply')}</h2>
          <p className="mt-1 text-sm text-muted">
            {t('applications.waitingOnReplyBody')}
          </p>
          <ul className="mt-3 divide-y border-t border-subtle">
            {(overdueQ.data ?? []).map((a) => (
              <li key={a.id} className="flex items-center justify-between gap-3 py-2.5">
                <span className="min-w-0 text-sm text-ink">
                  {t('applications.overdueNoReplyItem', { title: a.job?.title ?? t('applications.anApplicationFallback') })}
                </span>
                <Link to={`/applications/${a.id}`} className="btn-ghost shrink-0 whitespace-nowrap px-2.5 py-1 text-xs font-semibold text-primary"
                  aria-label={t('applications.draftFollowUpAria', { title: a.job?.title ?? t('applications.anApplicationLowerFallback') })}>
                  {t('applications.draftFollowUpArrow')}
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}
      {(updatesQ.data?.length ?? 0) > 0 && (
        <section aria-labelledby="email-updates" className="card mt-6 p-5">
          <h2 id="email-updates" className="text-lg font-semibold text-ink">{t('applications.emailUpdatesHeading')}</h2>
          <ul className="mt-3 divide-y border-t border-subtle">{(updatesQ.data ?? []).map((u) => {
            const proposed = u.statusProposed
              ? t(`applications.statuses.${u.statusProposed}`, { defaultValue: STATUS_LABEL[u.statusProposed as ApplicationStatus] ?? u.statusProposed })
              : t('applications.noStatusProposed');
            const matchedApp = u.applicationId ?? updateApp[u.id] ?? '';
            return (
              <li key={u.id} className="py-4 first:pt-3 last:pb-0">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="min-w-0 font-semibold text-ink">{u.subject ?? t('applications.emailUpdateFallback')}</p>
                  <EmailProviderBadge provider={u.provider} />
                </div>
                <p className="mt-1 text-sm text-muted"><span dir="ltr">{u.sender ?? ''}</span>{u.jobTitle ? ` · ${u.jobTitle}${u.jobCompany ? ` — ${u.jobCompany}` : ''}` : ''}</p>
                <p className="mt-1 text-sm">{t('applications.proposesLabel')} <strong>{proposed}</strong></p>
                {!u.applicationId && (
                  <label className="mt-2 block text-sm font-semibold text-ink">{t('applications.applicationPickerLabel')}
                    <select className="input mt-1" value={matchedApp} onChange={(e) => setUpdateApp((prev) => ({ ...prev, [u.id]: e.target.value }))}>
                      <option value="">{t('applications.chooseApplicationForEmail')}</option>
                      {((allAppsQ.data?.items ?? apps).map((a) => <option key={a.id} value={a.id}>{a.job?.title ?? a.jobId} — {a.job?.company ?? ''}</option>))}
                    </select>
                  </label>
                )}
                <div className="mt-3 flex flex-wrap gap-2">
                  <button type="button" className="btn-primary" disabled={confirmUpdate.isPending || !matchedApp || !u.statusProposed}
                    onClick={() => confirmUpdate.mutate({ id: u.id, confirm: true, applicationId: matchedApp || undefined, status: u.statusProposed as ApplicationStatus })}>{t('common.confirm')}</button>
                  <button type="button" className="btn-soft" disabled={confirmUpdate.isPending}
                    onClick={() => confirmUpdate.mutate({ id: u.id, confirm: false })}>{t('applications.dismiss')}</button>
                  {matchedApp && <Link to={`/applications/${matchedApp}`} className="btn-ghost">{t('applications.viewApplication')}</Link>}
                </div>
              </li>
            );
          })}</ul>
        </section>
      )}
      <section aria-label={t('applications.applicationListAria')} className="mt-6">
        {q.isPending ? <p role="status">{t('applications.loadingApplications')}</p>
          : apps.length === 0 ? <EmptyState title={t('applications.emptyTitle')} body={t('applications.emptyBodyPage')} action={<div className="flex flex-wrap justify-center gap-2"><Link to="/jobs" className="btn-primary">{t('applications.emptyActionBrowseJobs')}</Link><Link to="/jobs?saved=true" className="btn-secondary">{t('applications.emptyActionViewSavedJobs')}</Link></div>} />
          : (
            <>
              <p role="status" className="text-sm font-semibold text-ink">
                {apps.length === MAX_LIMIT
                  ? t('applications.showingCountMax', { count: apps.length, max: MAX_LIMIT })
                  : t('applications.showingCount', { count: apps.length })}
              </p>
              <ul className="mt-3 space-y-3">{apps.map((a) => {
                const stLabel = statusLabel(a.status);
                const sentDate = a.appliedAt ?? (a.status === 'applied' ? a.createdAt : null);
                return (
                <li key={a.id}>
                  <Link to={`/applications/${a.id}`} className="card block w-full p-4 text-start hover:underline" aria-label={t('applications.rowAriaLabel', { title: a.job?.title ?? a.jobId, status: stLabel })}>
                    <span className="flex flex-wrap items-start justify-between gap-2 sm:gap-3">
                      <span className="min-w-0 flex-1">
                        <span className="block font-semibold text-ink break-words">{a.job?.title ?? a.jobId}</span>
                        <span className="block text-sm break-words">
                          {a.job?.company} · {sentDate ? t('applications.sentByYou', { date: formatDate(sentDate) }) : t('applications.preparedOn', { date: formatDate(a.createdAt) })} · {t('applications.modeSuffix', { mode: a.mode })}
                        </span>
                        {(a.status === 'draft' || a.status === 'pending-approval') && (browserAttemptFilledNothing(browserQ.data, a.id)
                          ? <span className="mt-1 block text-xs font-semibold break-words" style={{ color: 'var(--color-warning)' }}>{t('applications.preparedNotFilledLine')}</span>
                          : <span className="mt-1 block text-xs font-semibold break-words" style={{ color: 'var(--color-success)' }}>{t('applications.readyToSubmitLine')}</span>)}
                        {a.status === 'submission-unknown' && (
                          <span className="mt-1 block text-xs font-semibold break-words" style={{ color: 'var(--color-warning)' }}>
                            {t('applications.submissionUnknownLine')}
                          </span>
                        )}
                        {a.status === 'waiting-for-user' && (
                          <span className="mt-1 block text-xs font-semibold break-words" style={{ color: 'var(--color-warning)' }}>
                            {t('applications.waitingForUserLine')}
                          </span>
                        )}
                        {a.status === 'expired' && (
                          <span className="mt-1 block text-xs text-muted break-words">
                            {t('applications.expiredLine')}
                          </span>
                        )}
                      </span>
                      <span className="shrink-0"><StatusPill status={a.status} label={stLabel} /></span>
                    </span>
                  </Link>
                </li>);
              })}</ul>
              {mayHaveMore && (
                <button type="button" className="btn-secondary mt-4" disabled={q.isFetching} onClick={loadMore}>
                  {q.isFetching ? t('jobs.loadingMore') : t('jobs.loadMore')}
                </button>
              )}
            </>
          )}
      </section>
      </div>
      )}
    </div>
  );
}
