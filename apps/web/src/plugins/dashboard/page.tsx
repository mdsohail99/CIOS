import { useState } from 'react';
import { useMutation, useQuery, useQueries, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { api, ApiError, type JobFilters } from '../../lib/api';
import { usePluginEnabled } from '../../plugins';
import { ApplicationCard } from './components/application-card';
import { FunnelCard, SourceEffectivenessCard } from './components/funnel-card';
import type { ApplicationStatus, BrowserSession, SavedSearch } from '../../lib/types';
import { useAppStore } from '../../store/app-store';
import { BackendOffline, EmptyState, STATUS_LABEL, StatCard } from '@cios/design-system';

const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;

// -- browser-fill evidence (QA: "Ready to submit" may only be shown
// when the page actually loaded and at least one field was actually
// filled). See applications/application-detail-page.tsx: GET
// /api/v1/agent/browser returns the user's LATEST browser session
// only, and the Application record carries no browser link — so a
// failed chat-prepare is only visible here when the latest session
// belongs to that application and its step log shows a
// `navigation-error` or no `fill` step at all. No session, or a
// session for another application, is no evidence of a failed attempt:
// the direct UI prepare flow (no browser at all) keeps "Ready to
// submit". The Pipeline card itself renders the copy (see
// ./components/application-card.tsx); this page only decides it.
function browserAttemptFilledNothing(session: BrowserSession | null | undefined, applicationId: string): boolean {
  if (!session || session.applicationId !== applicationId || session.steps.length === 0) return false;
  const navigationFailed = session.steps.some((s) => s.action === 'navigation-error');
  const fieldsFilled = session.steps.filter((s) => s.action === 'fill').length;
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
const PIPELINE_ORDER: ApplicationStatus[] = [
  'draft', 'pending-approval', 'ready-to-submit', 'applied',
  'acknowledged', 'shortlisted', 'interview', 'offer',
  'rejected', 'withdrawn', 'no-response',
];

/** Turn a saved search's stored filters into a Jobs URL that actually
 * runs that search (Jobs reads these params on load). */
export function savedSearchJobsLink(search: SavedSearch): string {
  const q = (search.query ?? {}) as Record<string, unknown>;
  const params = new URLSearchParams();
  const set = (key: string, v: unknown) => { if (v !== undefined && v !== null && v !== '') params.set(key, String(v)); };
  set('kw', q.query); set('loc', q.location); set('radius', q.radiusKm); set('jt', q.jobType);
  set('ind', q.industry); set('co', q.company); set('remote', q.remote === true ? 'true' : undefined);
  set('disclosed', q.onlyDisclosed === true ? 'true' : undefined);
  set('salMin', q.salaryMin); set('postedAfter', q.postedAfter);
  set('minMatch', q.minMatch); set('src', q.source);
  const s = params.toString();
  return s ? `/jobs?${s}` : '/jobs';
}

export function DashboardPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [digestStatus, setDigestStatus] = useState('');
  const [digestError, setDigestError] = useState('');
  const runDigestMut = useMutation({
    mutationFn: () => api.runDigest(),
    onSuccess: (res) => {
      setDigestError('');
      const count = res?.digests?.length ?? 0;
      const anyEmailSent = (res?.digests ?? []).some((d) => d?.emailSent === true);
      setDigestStatus(
        anyEmailSent
          ? t('dashboard.digestRunEmailSent', { count })
          : t('dashboard.digestRunDone', { count }),
      );
      void qc.invalidateQueries({ queryKey: ['digest'] });
    },
    onError: (e) => {
      setDigestStatus('');
      setDigestError(e instanceof ApiError ? e.message : t('dashboard.digestRunFailed'));
    },
  });
  const stats = useQuery({ queryKey: ['dashboard-stats'], queryFn: () => api.getDashboardStats(), retry: false });
  // One fetch (up to 100) serves both the pipeline stage counts and the
  // recent cards — the old limit-5 fetch could not count stages, and the
  // overdue follow-up check only ever saw the 5 newest applications.
  const apps = useQuery({ queryKey: ['applications', 'recent'], queryFn: () => api.getApplications(undefined, 100), retry: false });
  const savedSearches = useQuery({ queryKey: ['saved-searches'], queryFn: () => api.listSavedSearches(), retry: false });
  // Email-delivery state for the digest, rendered verbatim below.
  // A failed fetch means no note — the Dashboard still renders.
  const digest = useQuery({ queryKey: ['digest'], queryFn: () => api.getDigest(), retry: false });
  // Latest browser session: the only evidence that a chat-prepared
  // application was (or was not) actually filled in the browser.
  // Fetched once — the failed-attempt case it guards is a settled
  // session, not a live one. A fetch failure leaves no session, so
  // cards keep "Ready to submit" rather than demoting on no data.
  const browserQ = useQuery({ queryKey: ['agent-browser', 'latest'], queryFn: fetchLatestBrowserSession, retry: false });
  const settings = useAppStore((s) => s.settings);
  // N02: page-content links must not point at a disabled section — a
  // Dashboard link to a turned-off plugin would land on that plugin's
  // off state (PluginGate), so the link is not rendered at all. `null`
  // means the flags have not loaded yet: treat as all-enabled, exactly
  // as the nav and PluginGate do, so a failed fetch never hides links.
  const enabled = usePluginEnabled();
  const jobsOn = enabled === null || enabled.jobs !== false;
  const skillsOn = enabled === null || enabled.skills !== false;
  const appsOn = enabled === null || enabled.applications !== false;

  // Match count per saved search, from the same search the digest links to.
  const searches = savedSearches.data ?? [];
  const digestCounts = useQueries({
    queries: searches.map((s) => ({
      queryKey: ['saved-search-count', s.id],
      queryFn: () => api.searchJobs({ ...(s.query as JobFilters), limit: 1 }),
      retry: false,
    })),
  });

  // Captured once per mount so the overdue check stays pure during render.
  const [mountedAt] = useState(() => Date.now());
  if (stats.isError && stats.error instanceof ApiError && stats.error.code === 'BACKEND_UNAVAILABLE') {
    return <BackendOffline onRetry={() => { void stats.refetch(); void apps.refetch(); void savedSearches.refetch(); }} />;
  }
  const s = stats.data;
  const total = s?.totalApplied ?? 0;
  const prepared = s?.totalPrepared ?? 0;
  const interviews = s?.interviews ?? 0;
  const rate = s?.responseRate ?? 0;
  const savedJobs = s?.savedJobs ?? 0;
  const savedSearchCount = searches.length;

  const allApps = apps.data?.items ?? [];
  const recent = allApps.slice(0, 5);
  // Pipeline shows only stages that actually have applications — a
  // zero-count stage is not a stage that matters, so it is not shown.
  const stageCounts = PIPELINE_ORDER
    .map((stage) => ({ stage, count: allApps.filter((a) => a.status === stage).length }))
    .filter((row) => row.count > 0);

  // A follow-up action is only real when an application actually exists
  // that is over 7 days old with no reply yet.
  const overdue = allApps.find((a) =>
    (a.status === 'applied' || a.status === 'no-response') &&
    mountedAt - new Date(a.appliedAt ?? a.createdAt).getTime() > SEVEN_DAYS_MS);
  // N02: the Next actions card is only rendered when at least one of
  // its links points at an enabled section — otherwise it would be an
  // empty card (or a card of dead links to turned-off sections).
  const hasNextActions = jobsOn || skillsOn || (overdue !== undefined && appsOn);

  // The daily cap only means something in Hybrid/Auto, where CIOS
  // prepares applications itself. In Review mode nothing is prepared
  // automatically, so "Prepared today 0/10" would be meaningless —
  // Review shows what is actually true instead.
  const mode = settings?.mode ?? null;
  const capLine = mode === null ? null
    : mode === 'review'
      ? `${t('dashboard.reviewModeCapBase')}${prepared > 0 ? ` ${t('dashboard.reviewModeCapWaiting', { count: prepared })}` : ''}`
      : t('dashboard.preparedTodayCap', {
        applied: settings?.autoAppliedToday ?? 0,
        cap: settings?.autoCapPerDay ?? 10,
        mode,
        tz: settings?.timezone ?? 'UTC',
      });

  // The Interviews hint never says "Scheduled": the API returns only a
  // count — there is no scheduled interview date anywhere on the
  // record — so a count of interviews is "at interview stage", never a
  // claim that one is scheduled.
  return (
    <div>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-ink">{t('dashboard.title')}</h1>
          <p className="mt-1 text-sm text-muted">{t('dashboard.subtitle')}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {appsOn && <Link to="/applications" className="btn-soft">{t('dashboard.applicationsLabel')}</Link>}
          {jobsOn && <Link to="/jobs" className="btn-primary">{t('dashboard.browseJobs')}</Link>}
        </div>
      </div>
      <section aria-label={t('dashboard.statsAriaLabel')} className="mt-6 grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
        <StatCard
          label={t('dashboard.applicationsLabel')}
          value={stats.isPending ? '…' : total}
          hint={prepared > 0 ? t('dashboard.preparedNotSentHint', { count: prepared }) : t('dashboard.sentByYouHint')}
          onClick={appsOn ? () => navigate('/applications?status=applied') : undefined}
        />
        <StatCard
          label={t('dashboard.interviews')}
          value={stats.isPending ? '…' : interviews}
          hint={interviews === 0 ? t('dashboard.noneScheduled') : t('dashboard.atInterviewStage')}
          onClick={appsOn ? () => navigate('/applications?status=interview') : undefined}
        />
        <StatCard
          label={t('dashboard.responseRate')}
          value={stats.isPending ? '…' : `${Math.round(rate)}%`}
          hint={t('dashboard.repliesReceived')}
          onClick={appsOn ? () => navigate('/applications') : undefined}
        />
        <StatCard
          label={t('dashboard.savedJobs')}
          value={stats.isPending ? '…' : savedJobs}
          hint={t('dashboard.savedByYou')}
          onClick={jobsOn ? () => navigate('/jobs?saved=true') : undefined}
        />
      </section>
      {capLine && <p className="mt-3 text-sm text-muted">{capLine}</p>}
      <details className="mt-3 text-sm text-muted">
        <summary className="cursor-pointer font-semibold text-ink">{t('dashboard.howCalculated')}</summary>
        <p className="mt-1">{t('dashboard.howCalculatedBody')}</p>
      </details>

      {/* Conversion Funnel + Next Actions split matching Option 1 Nordic Slate */}
      <div className="mt-6 grid gap-6 lg:grid-cols-2">
        <FunnelCard />

        <section aria-labelledby={hasNextActions ? 'next-actions' : undefined} className="card p-5">
          {hasNextActions && (
            <>
              <div className="flex items-center justify-between gap-2">
                <h2 id="next-actions" className="text-base font-semibold text-ink">{t('dashboard.nextActions')}</h2>
                {appsOn && <Link to="/applications" className="text-xs font-semibold text-primary hover:underline">{t('dashboard.viewAll')} →</Link>}
              </div>
              <ul className="mt-3 divide-y border-t border-subtle">
                {jobsOn && (
                  <li className="flex items-center justify-between gap-3 py-2.5">
                    <span className="min-w-0 text-sm text-ink">{t('dashboard.reviewNewMatches')}</span>
                    <Link
                      to="/jobs"
                      aria-label={t('dashboard.reviewNewMatches')}
                      className="btn-ghost shrink-0 whitespace-nowrap px-2.5 py-1 text-xs font-semibold text-primary"
                    >
                      {t('dashboard.reviewAction')} →
                    </Link>
                  </li>
                )}
                {overdue && appsOn && (
                  <li className="flex items-center justify-between gap-3 py-2.5">
                    <span className="min-w-0 text-sm text-ink">
                      {t('dashboard.followUpOn', { title: overdue.job?.title ?? t('dashboard.anApplication') })}
                    </span>
                    <Link
                      to={`/applications/${overdue.id}`}
                      aria-label={t('dashboard.followUpOn', { title: overdue.job?.title ?? t('dashboard.anApplication') })}
                      className="btn-ghost shrink-0 whitespace-nowrap px-2.5 py-1 text-xs font-semibold text-primary"
                    >
                      {t('dashboard.followUpAction')} →
                    </Link>
                  </li>
                )}
                {skillsOn && (
                  <li className="flex items-center justify-between gap-3 py-2.5">
                    <span className="min-w-0 text-sm text-ink">{t('dashboard.closeMissingSkills')}</span>
                    <Link
                      to="/skills"
                      aria-label={t('dashboard.checkMissingSkillsAria')}
                      className="btn-ghost shrink-0 whitespace-nowrap px-2.5 py-1 text-xs font-semibold text-primary"
                    >
                      {t('dashboard.exploreAction')} →
                    </Link>
                  </li>
                )}
              </ul>
            </>
          )}
        </section>
      </div>

      <SourceEffectivenessCard />

      <div className="mt-6 grid gap-6 lg:grid-cols-2">
        <section aria-labelledby="daily-digest" className="card p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="daily-digest" className="text-base font-semibold text-ink">{t('dashboard.dailyDigest')}</h2>
            {typeof api.runDigest === 'function' && (
              <button
                type="button"
                className="btn-soft px-2.5 py-1 text-xs"
                disabled={runDigestMut.isPending}
                onClick={() => runDigestMut.mutate()}
              >
                {runDigestMut.isPending ? t('dashboard.sendingDigest') : t('dashboard.sendDigestNow')}
              </button>
            )}
          </div>
          {digestStatus && <p role="status" className="mt-2 text-xs font-semibold text-ink">{digestStatus}</p>}
          {digestError && <p role="alert" className="mt-2 text-xs font-semibold" style={{ color: 'var(--color-error)' }}>{digestError}</p>}
          <div className="mt-3 text-sm">
            {digest.data?.emailNote && digest.data.emailNote.trim() ? (
              <p className="mb-3 text-muted">
                {!digest.data.emailConnected && digest.data.emailNote.startsWith('Email delivery needs Gmail connected')
                  ? t('dashboard.emailDeliveryNeedsGmail')
                  : digest.data.emailNote}
              </p>
            ) : null}
            {savedSearches.isPending ? <p>{t('dashboard.loadingDigest')}</p>
              : savedSearchCount === 0 ? (
                <div className="border-t border-subtle pt-3">
                  <p className="text-muted">{t('dashboard.noSavedSearches')}</p>
                  {jobsOn && <Link to="/jobs" className="btn-soft mt-3 inline-flex">{t('dashboard.saveSearchInJobs')}</Link>}
                </div>
              ) : (
                <ul className="divide-y border-t border-subtle">
                  {searches.map((search, i) => {
                    const countQ = digestCounts[i];
                    const count = countQ?.data?.total ?? countQ?.data?.items.length;
                    const resolvedCount = count ?? 0;
                    return (
                      <li key={search.id} className="flex flex-wrap items-center justify-between gap-2 py-3 first:pt-2.5 last:pb-0">
                        <span><strong className="text-ink">{search.name}</strong>
                          <span className="block text-muted">
                            {countQ?.isPending
                              ? t('dashboard.checkingMatches')
                              : countQ?.isError
                                ? t('dashboard.matchCountUnavailable')
                                : resolvedCount === 1
                                  ? t('dashboard.matchCountSingle', { count: resolvedCount })
                                  : t('dashboard.matchCountPlural', { count: resolvedCount })}
                          </span></span>
                        {jobsOn && <Link to={savedSearchJobsLink(search)} className="btn-soft">{t('dashboard.runSearch')}</Link>}
                      </li>
                    );
                  })}
                </ul>
              )}
          </div>
        </section>

        <section aria-labelledby="pipeline" className="card p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="pipeline" className="text-base font-semibold text-ink">{t('dashboard.pipelineTitle')}</h2>
            {appsOn && <Link to="/applications" className="btn-ghost px-2.5 py-1 text-xs font-semibold text-primary">{t('dashboard.viewAllApplications')}</Link>}
          </div>
          {appsOn && stageCounts.length > 0 && (
            <ul className="mt-3 flex flex-wrap gap-1.5" aria-label={t('dashboard.applicationsByStageAria')}>
              {stageCounts.map(({ stage, count }) => (
                <li key={stage}>
                  <Link to={`/applications?status=${stage}`} className="btn-pill">
                    {t(`applications.statuses.${stage}`, { defaultValue: STATUS_LABEL[stage] })} ({count})
                  </Link>
                </li>
              ))}
            </ul>
          )}
          <div className="mt-3 grid grid-cols-1 gap-3">
            {recent.length ? recent.map((a) => <ApplicationCard key={a.id} application={a} browserNotFilled={browserAttemptFilledNothing(browserQ.data, a.id)} />)
              : <EmptyState flat title={t('dashboard.noApplications')} body={t('dashboard.noApplicationsBody')} action={jobsOn ? <Link to="/jobs" className="btn-primary">{t('dashboard.browseJobs')}</Link> : undefined} />}
          </div>
        </section>
      </div>
    </div>
  );
}
