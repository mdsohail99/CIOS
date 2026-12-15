import { useEffect, useState } from 'react';
import { useParams, Link, useNavigate } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../lib/api';
import { APPLICATION_STATUSES, type ApplicationStatus, type BrowserSession, type OfferComparison } from '../../lib/types';
import { BackendOffline, STATUS_LABEL, StatusPill, formatDate, formatDateTime, formatJobLocation, formatSalary } from '@cios/design-system';
import { EmailProviderBadge } from './components/email-provider-badge';
import { FollowUpTemplates } from './components/follow-up-templates';
import { NotesTagsPanel } from './components/notes-tags-panel';

const NEEDS_CONFIRM: ApplicationStatus[] = ['interview', 'offer', 'rejected'];
/** Main pipeline order. Terminal states (rejected / withdrawn /
 * no-response) are shown separately — they end a pipeline, they are not
 * a step after Offer. */
const PIPELINE: ApplicationStatus[] = [
  'draft', 'pending-approval', 'ready-to-submit', 'applied',
  'acknowledged', 'shortlisted', 'interview', 'offer',
];
const TERMINAL: ApplicationStatus[] = ['rejected', 'withdrawn', 'no-response', 'expired'];

function isFollowUpEligible(a: { status: ApplicationStatus; appliedAt: string | null; createdAt: string }): boolean {
  return (a.status === 'applied' || a.status === 'no-response' || a.status === 'acknowledged')
    && Date.now() - new Date(a.appliedAt ?? a.createdAt).getTime() > 7 * 24 * 60 * 60 * 1000;
}

// -- browser-fill evidence (QA: "Ready to submit" may only be shown
// when the page actually loaded and at least one field was actually
// filled) ------------------------------------------------------------
// GET /api/v1/agent/browser returns the user's LATEST browser session
// only (or { session: null } when there is none), and the Application
// record carries no browser link at all — so the only case-(c) evidence
// the frontend already has is a latest session whose applicationId is
// this application and whose step log shows the page never loaded
// (a `navigation-error` step) or no field actually filled (`fill`
// steps are the fields filled; `fill-skipped` steps are not). No
// session, or a session for another application, is no evidence of a
// failed attempt: the direct UI prepare flow (no browser at all) keeps
// "Ready to submit". Mirror of browserFormFilled in the agent browser
// view (and of browser_fill_outcome in the backend runner).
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

export function ApplicationDetailPage() {
  const { t } = useTranslation();
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [msg, setMsg] = useState('');
  const [confirmTrash, setConfirmTrash] = useState(false);
  const [followUp, setFollowUp] = useState<{ subject: string; body: string; id: string } | null>(null);
  // Recipient for the follow-up email. When left blank, the server
  // uses the sender of the most recent employer email for this
  // application; when no address is known, approval happens but
  // nothing is sent (the message below says so).
  const [followUpTo, setFollowUpTo] = useState('');
  const [offerFormOpen, setOfferFormOpen] = useState(false);
  const [offerCurrency, setOfferCurrency] = useState('USD');
  const [offerMin, setOfferMin] = useState('');
  const [offerMax, setOfferMax] = useState('');
  const [offerPayPeriod, setOfferPayPeriod] = useState('year');
  const [offerLeaveDays, setOfferLeaveDays] = useState('');
  const [offerRemote, setOfferRemote] = useState(false);
  const [offerGrowthNotes, setOfferGrowthNotes] = useState('');
  const [comparedOffers, setComparedOffers] = useState<OfferComparison['offers'] | null>(null);

  const q = useQuery({ queryKey: ['application', id], queryFn: () => api.getApplication(id ?? ''), retry: false, enabled: !!id });
  const app = q.data;
  // Latest browser session, only while this application is still
  // unsent: the only evidence that a chat-prepared application was
  // (or was not) actually filled in the browser. Fetched once — the
  // failed-attempt case it guards is a settled session, not a live one.
  const browserQ = useQuery({
    queryKey: ['agent-browser', 'latest'],
    queryFn: fetchLatestBrowserSession, retry: false,
    enabled: app?.status === 'draft' || app?.status === 'pending-approval' || app?.status === 'ready-to-submit',
  });
  const [desktopShotUrl, setDesktopShotUrl] = useState<string | null>(null);
  useEffect(() => {
    const rawUrl = app?.confirmationScreenshotUrl;
    const isDesktop = Boolean((globalThis as { __CIOS_RUNTIME__?: { apiUrl?: string } }).__CIOS_RUNTIME__?.apiUrl);
    if (!rawUrl || !rawUrl.startsWith('/') || !isDesktop || typeof api.getConfirmationScreenshotBlob !== 'function' || !id) {
      return undefined;
    }
    let revoked = false;
    let objUrl: string | null = null;
    void api.getConfirmationScreenshotBlob(id).then((blob) => {
      if (revoked) return;
      objUrl = URL.createObjectURL(blob);
      setDesktopShotUrl(objUrl);
    }).catch(() => {
      if (!revoked) setDesktopShotUrl(null);
    });
    return () => {
      revoked = true;
      setDesktopShotUrl(null);
      if (objUrl) URL.revokeObjectURL(objUrl);
    };
  }, [app?.confirmationScreenshotUrl, id]);
  const browserNotFilled = browserAttemptFilledNothing(browserQ.data, app?.id ?? '');
  // Offer details and interview prep only exist for those stages — the
  // queries stay disabled otherwise so no empty section is ever shown.
  const offerQ = useQuery({
    queryKey: ['offer-detail', id],
    queryFn: async () => {
      if (typeof api.getApplicationOffer === 'function') {
        const single = await api.getApplicationOffer(id ?? '');
        return { offers: single ? [single] : [] };
      }
      return api.getOfferComparison([id ?? '']);
    },
    retry: false,
    enabled: app?.status === 'offer',
  });
  const prepQ = useQuery({
    queryKey: ['interview-prep', id], queryFn: () => api.getInterviewPrep(id ?? ''), retry: false,
    enabled: app?.status === 'interview' || app?.status === 'shortlisted',
  });
  const calendarQ = useQuery({
    queryKey: ['calendar-events'],
    queryFn: () => api.listCalendarEvents(),
    retry: false,
    enabled: (app?.status === 'interview' || app?.status === 'shortlisted') && typeof api.listCalendarEvents === 'function',
  });
  const updatesQ = useQuery({ queryKey: ['email-updates'], queryFn: () => api.listEmailUpdates(), retry: false });
  const statusLabel = (s: ApplicationStatus) => t(`applications.statuses.${s}`, { defaultValue: STATUS_LABEL[s] });
  const updateStatus = useMutation({
    mutationFn: ({ status }: { status: ApplicationStatus }) =>
      api.updateApplicationStatus(id ?? '', status, undefined, NEEDS_CONFIRM.includes(status) || undefined),
    onSuccess: (a) => { setMsg(t('applicationsDetail.statusUpdated', { status: statusLabel(a.status) })); void qc.invalidateQueries({ queryKey: ['application', id] }); void qc.invalidateQueries({ queryKey: ['applications'] }); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('applicationsDetail.statusUpdateFailed')),
  });
  const submit = useMutation({
    mutationFn: () => api.submitApplication(id ?? ''),
    onSuccess: () => { setMsg(t('applicationsDetail.applicationSent')); void qc.invalidateQueries({ queryKey: ['application', id] }); void qc.invalidateQueries({ queryKey: ['applications'] }); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('applicationsDetail.submitFailed')),
  });
  const draft = useMutation({
    mutationFn: () => api.draftFollowUp(id ?? ''),
    onSuccess: (f) => setFollowUp({ subject: f.subject, body: f.body, id: f.id }),
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('applicationsDetail.draftFollowUpFailed')),
  });
  const approve = useMutation({
    mutationFn: (followUpId: string) => api.approveFollowUp(followUpId, followUpTo.trim() || undefined),
    onSuccess: (f) => {
      setMsg(f.sent
        ? t('applicationsDetail.followUpSent', { recipient: f.sentTo ?? t('applicationsDetail.theEmployer') })
        : t('applicationsDetail.followUpNotSent'));
      setFollowUp(null); setFollowUpTo('');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('applicationsDetail.approvalFailed')),
  });
  const confirmUpdate = useMutation({
    mutationFn: ({ updateId, confirm, statusProposed }: { updateId: string; confirm: boolean; statusProposed?: ApplicationStatus | null }) =>
      api.confirmEmailUpdate(
        updateId,
        confirm,
        confirm ? id : undefined,
        confirm ? (statusProposed ?? undefined) : undefined,
      ),
    onSuccess: (_r, v) => {
      setMsg(v.confirm ? t('applications.emailUpdateConfirmed') : t('applications.emailUpdateDismissed'));
      void qc.invalidateQueries({ queryKey: ['email-updates'] });
      void qc.invalidateQueries({ queryKey: ['application', id] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('applications.emailUpdateFailed')),
  });
  const moveToTrash = useMutation({
    mutationFn: () => api.deleteApplication(id ?? ''),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['applications'] });
      void qc.invalidateQueries({ queryKey: ['applications-trash'] });
      void qc.invalidateQueries({ queryKey: ['dashboard'] });
      qc.removeQueries({ queryKey: ['application', id] });
      navigate('/applications');
    },
    onError: (e) => {
      setConfirmTrash(false);
      setMsg(e instanceof ApiError ? e.message : t('applicationsDetail.moveToTrashFailed'));
    },
  });
  const saveOffer = useMutation({
    mutationFn: () => api.upsertApplicationOffer(id ?? '', {
      currency: offerCurrency.trim() || null,
      min: offerMin.trim() ? Number(offerMin) : null,
      max: offerMax.trim() ? Number(offerMax) : null,
      payPeriod: offerPayPeriod.trim() || null,
      leaveDays: offerLeaveDays.trim() ? Number(offerLeaveDays) : null,
      remote: offerRemote,
      growthNotes: offerGrowthNotes.trim(),
    }),
    onSuccess: () => {
      setOfferFormOpen(false);
      setMsg(t('applicationsDetail.offerSaved'));
      void qc.invalidateQueries({ queryKey: ['offer-detail', id] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('applicationsDetail.offerSaveFailed')),
  });
  const compareOffersMut = useMutation({
    mutationFn: async () => {
      if (typeof api.getApplications === 'function') {
        const page = await api.getApplications('offer', 4);
        const ids = Array.from(new Set([...(page?.items ?? []).map((a) => a.id), ...(id ? [id] : [])])).slice(0, 4);
        if (ids.length >= 2) return api.compareOffers(ids);
        return api.compareOffers();
      }
      return api.compareOffers();
    },
    onSuccess: (res) => {
      setComparedOffers(res.offers ?? []);
      setMsg(t('applicationsDetail.compareOffersSummary', { count: res.offers?.length ?? 0 }));
    },
    onError: (e) => {
      if (e instanceof ApiError && e.status === 422) {
        setMsg(t('applicationsDetail.compareOffersNeedsTwo'));
      } else {
        setMsg(e instanceof ApiError ? e.message : t('applicationsDetail.compareOffersFailed'));
      }
    },
  });
  const pushCalendarMut = useMutation({
    mutationFn: (eventId: string) => api.pushCalendarEvent(eventId),
    onSuccess: () => {
      setMsg(t('applicationsDetail.calendarPushed'));
      void qc.invalidateQueries({ queryKey: ['calendar-events'] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('applicationsDetail.calendarPushFailed')),
  });

  if (q.isError && q.error instanceof ApiError && q.error.code === 'BACKEND_UNAVAILABLE') return <BackendOffline onRetry={() => void q.refetch()} />;
  if (q.isPending) return <p role="status">{t('applications.loadingApplication')}</p>;
  if (!app) return <p role="alert">{t('applications.notFound')}</p>;

  // Sent date: appliedAt only. There is no fallback to createdAt — the
  // created date is when the application was prepared, not sent, so
  // using it here would invent a sent date for a prepared-but-unsent
  // application. The API returns no per-stage timestamps and no
  // status-change events, so appliedAt (set only by the submit path)
  // and createdAt (the preparation event) are the only dated events
  // the timeline can honestly claim.
  const sentAt = app.appliedAt;
  const currentIdx = PIPELINE.indexOf(app.status);
  const isTerminal = TERMINAL.includes(app.status);
  // A stage counts as Done only when the record has a dated event for
  // it: Draft was prepared (createdAt) and Applied was sent
  // (appliedAt). Any other stage shows as the current stage, as
  // "No date recorded" when the application has moved past it without
  // a dated record, or as "Not reached yet" — never "Done" by status
  // index alone, so a prepared-but-unsent application can never show
  // "Applied — Done".
  const stageState = (stage: ApplicationStatus, i: number): { state: string; date: string | null } => {
    const date = stage === 'draft' ? app.createdAt : stage === 'applied' ? app.appliedAt : null;
    if (i === currentIdx) return { state: t('applicationsDetail.stageCurrent'), date };
    if (stage === 'draft' && app.createdAt) return { state: t('applicationsDetail.stageDone'), date };
    if (stage === 'applied' && app.appliedAt) return { state: t('applicationsDetail.stageDone'), date };
    if (i < currentIdx) return { state: t('applicationsDetail.stageNoDate'), date: null };
    return { state: t('applicationsDetail.stageNotReached'), date: null };
  };
  const myUpdates = (updatesQ.data ?? []).filter((u) => u.applicationId === app.id);
  const offer = offerQ.data?.offers.find((o) => o.applicationId === app.id) ?? offerQ.data?.offers[0];
  const eligible = isFollowUpEligible(app);
  const matchingCalendarEvent = (calendarQ.data ?? []).find((ev) => {
    const company = app.job?.company?.toLowerCase() ?? '';
    const title = (ev.title ?? '').toLowerCase();
    return Boolean(ev.id) && (company ? title.includes(company) : true);
  }) ?? (calendarQ.data ?? [])[0] ?? null;

  function openOfferForm() {
    setOfferCurrency(offer?.salary?.currency ?? 'USD');
    setOfferMin(offer?.salary?.min != null ? String(offer.salary.min) : '');
    setOfferMax(offer?.salary?.max != null ? String(offer.salary.max) : '');
    setOfferPayPeriod(offer?.salary?.payPeriod ?? 'year');
    setOfferLeaveDays(offer?.leaveDays != null ? String(offer.leaveDays) : '');
    setOfferRemote(Boolean(offer?.remote));
    setOfferGrowthNotes(offer?.growthNotes ?? '');
    setOfferFormOpen(true);
  }

  return (
    <div>
      <Link to="/applications" className="text-sm font-semibold underline">{t('applications.backToApplications')}</Link>
      <h1 className="mt-3 text-2xl font-bold text-ink">{app.job?.title ?? t('applicationsDetail.applicationFallback')}</h1>
      <p className="mt-1 text-sm">
        {app.job ? <Link to={`/jobs/${app.job.id}`} className="hover:underline">{app.job.company} · {formatJobLocation(app.job)}</Link> : ''}
        {` · ${t('applications.modeSuffix', { mode: app.mode })} · ${t('applications.preparedOn', { date: formatDate(app.createdAt) })}`}
        {sentAt ? ` · ${t('applications.sentByYou', { date: formatDate(sentAt) })}` : t('applicationsDetail.nothingSentYet')}
      </p>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
        <StatusPill status={app.status} />
        <div className="flex flex-wrap items-center gap-2">
          {!confirmTrash ? (
            <button
              type="button"
              className="btn-secondary text-sm"
              onClick={() => setConfirmTrash(true)}
            >
              {t('applicationsDetail.moveToTrash')}
            </button>
          ) : (
            <>
              <button
                type="button"
                className="btn-secondary text-sm"
                style={{ borderColor: 'var(--color-danger)', color: 'var(--color-danger)' }}
                disabled={moveToTrash.isPending}
                onClick={() => moveToTrash.mutate()}
              >
                {moveToTrash.isPending ? t('applicationsDetail.movingToTrash') : t('applicationsDetail.confirmMoveToTrash')}
              </button>
              <button
                type="button"
                className="btn-secondary text-sm"
                disabled={moveToTrash.isPending}
                onClick={() => setConfirmTrash(false)}
              >
                {t('common.cancel')}
              </button>
            </>
          )}
        </div>
      </div>
      {msg && <p role="status" className="mt-3 text-sm font-semibold">{msg}</p>}

      {(app.status === 'draft' || app.status === 'pending-approval' || app.status === 'ready-to-submit') && (
        <section className="card mt-6 p-5" aria-labelledby={browserNotFilled ? 'prepared-not-filled' : 'ready-to-submit'} style={{ borderColor: 'var(--color-accent)' }}>
          {browserNotFilled ? (
            <>
              <h2 id="prepared-not-filled" className="text-lg font-semibold text-ink">{t('applications.preparedNotFilledHeading')}</h2>
              <p className="mt-1 text-sm">{t('applications.preparedNotFilledBody')}</p>
            </>
          ) : (
            <>
              <h2 id="ready-to-submit" className="text-lg font-semibold text-ink">{t('applications.readyToSubmitHeading')}</h2>
              <p className="mt-1 text-sm">{t('applications.readyToSubmitBody')}</p>
            </>
          )}
          <button type="button" className="btn-primary mt-3 w-full sm:w-auto" onClick={() => submit.mutate()} disabled={submit.isPending}>
            {submit.isPending ? t('applications.submitting') : t('applications.submitApplication')}
          </button>
        </section>
      )}

      {app.status === 'submission-unknown' && (() => {
        const receipt = (app.submissionReceipt ?? {}) as Record<string, unknown>;
        const observedUrl = typeof receipt.url === 'string'
          ? receipt.url
          : typeof receipt.observedUrl === 'string'
            ? receipt.observedUrl
            : null;
        const reference = typeof receipt.reference === 'string'
          ? receipt.reference
          : typeof receipt.reference_number === 'string'
            ? receipt.reference_number
            : typeof receipt.referenceId === 'string'
              ? receipt.referenceId
              : typeof receipt.confirmationText === 'string'
                ? receipt.confirmationText
                : typeof receipt.confirmation_text === 'string'
                  ? receipt.confirmation_text
                  : null;
        return (
          <section
            className="card mt-6 p-5"
            aria-labelledby="submission-unknown-heading"
            style={{ background: 'var(--color-warning-bg)', color: 'var(--color-warning)', borderColor: 'var(--color-warning)' }}
          >
            <h2 id="submission-unknown-heading" className="text-lg font-semibold">
              {t('applications.submissionUnknownHeading')}
            </h2>
            <p className="mt-1 text-sm text-ink break-words">
              {t('applicationsDetail.submissionUnknownBody')}
            </p>
            {(observedUrl || reference || app.job?.source) && (
              <dl className="mt-3 space-y-1 text-xs text-ink">
                {observedUrl && (
                  <div className="break-words"><dt className="inline font-semibold">{t('applicationsDetail.lastObservedUrl')}</dt><dd className="inline" dir="ltr">{observedUrl}</dd></div>
                )}
                {!observedUrl && app.job?.source && (
                  <div className="break-words"><dt className="inline font-semibold">{t('applicationsDetail.sourceLabel')}</dt><dd className="inline">{app.job.source}</dd></div>
                )}
                {reference && (
                  <div className="break-words"><dt className="inline font-semibold">{t('applicationsDetail.referenceLabel')}</dt><dd className="inline" dir="ltr">{reference}</dd></div>
                )}
              </dl>
            )}
            <button
              type="button"
              className="btn-primary min-h-touch mt-4 w-full sm:w-auto"
              onClick={() => submit.mutate()}
              disabled={submit.isPending}
            >
              {submit.isPending ? t('applications.confirming') : t('applications.confirmSentManually')}
            </button>
          </section>
        );
      })()}

      {app.status === 'expired' && (
        <section
          className="card mt-6 p-5"
          aria-labelledby="expired-posting-heading"
          style={{ background: 'var(--color-surface-muted)' }}
        >
          <h2 id="expired-posting-heading" className="text-lg font-semibold text-ink">
            {t('applications.expiredHeading')}
          </h2>
          <p className="mt-1 text-sm text-muted break-words">
            {t('applicationsDetail.expiredBody')}
          </p>
        </section>
      )}

      {app.status === 'waiting-for-user' && (
        <section
          className="card mt-6 p-5"
          aria-labelledby="waiting-for-user-heading"
          style={{ background: 'var(--color-warning-bg)', borderColor: 'var(--color-warning)' }}
        >
          <h2 id="waiting-for-user-heading" className="text-lg font-semibold" style={{ color: 'var(--color-warning)' }}>
            {t('applications.waitingForYouHeading')}
          </h2>
          <p className="mt-1 text-sm text-ink break-words">
            {t('applicationsDetail.waitingForUserBody')}
          </p>
        </section>
      )}

      {(app.confirmationScreenshotUrl || (app.submissionReceipt && app.status === 'applied')) && (app.status === 'applied' || app.status === 'submission-unknown' || app.status === 'ready-to-submit') && (() => {
        const receipt = (app.submissionReceipt ?? {}) as Record<string, unknown>;
        const confirmedUrl = typeof receipt.url === 'string'
          ? receipt.url
          : typeof receipt.observedUrl === 'string'
            ? receipt.observedUrl
            : null;
        const reference = typeof receipt.reference === 'string'
          ? receipt.reference
          : typeof receipt.reference_number === 'string'
            ? receipt.reference_number
            : typeof receipt.referenceId === 'string'
              ? receipt.referenceId
              : typeof receipt.confirmationText === 'string'
                ? receipt.confirmationText
                : typeof receipt.confirmation_text === 'string'
                  ? receipt.confirmation_text
                  : null;
        const recordedAt = typeof receipt.confirmedAt === 'string'
          ? receipt.confirmedAt
          : typeof receipt.confirmed_at === 'string'
            ? receipt.confirmed_at
            : typeof receipt.timestamp === 'string'
              ? receipt.timestamp
              : null;
        return (
          <section className="card mt-6 p-5" aria-labelledby="confirmation-proof-heading">
            <h2 id="confirmation-proof-heading" className="text-lg font-semibold text-ink">
              {t('applications.confirmationProofHeading')}
            </h2>
            {(reference || confirmedUrl || recordedAt) && (
              <dl className="mt-2 space-y-1 text-sm">
                {reference && (
                  <div className="break-words"><dt className="inline font-semibold text-ink">{t('applicationsDetail.confirmationRef')}</dt><dd className="inline text-body" dir="ltr">{reference}</dd></div>
                )}
                {confirmedUrl && (
                  <div className="break-words"><dt className="inline font-semibold text-ink">{t('applicationsDetail.confirmedUrl')}</dt><dd className="inline text-body" dir="ltr">{confirmedUrl}</dd></div>
                )}
                {recordedAt && (
                  <div className="break-words"><dt className="inline font-semibold text-ink">{t('applicationsDetail.recordedLabel')}</dt><dd className="inline text-muted">{formatDate(recordedAt)}</dd></div>
                )}
              </dl>
            )}
            {app.confirmationScreenshotUrl && (
              <img
                src={desktopShotUrl ?? app.confirmationScreenshotUrl}
                alt={t('applicationsDetail.screenshotAlt')}
                className="mt-3 max-w-full rounded border border-border"
              />
            )}
          </section>
        );
      })()}

      <section className="card mt-6 p-5" aria-labelledby="timeline">
        <h2 id="timeline" className="text-lg font-semibold text-ink">{t('applications.statusTimeline')}</h2>
        {/* Visual Application Progress Stepper: Prepared -> Submitted -> Screening -> Interview -> Offer */}
        {(() => {
          const steps: Array<{ id: string; label: string; reached: boolean; current: boolean }> = [
            { id: 'prepared', label: t('applicationsDetail.stepperPrepared'), reached: Boolean(app.createdAt), current: app.status === 'draft' || app.status === 'pending-approval' || app.status === 'ready-to-submit' },
            { id: 'submitted', label: t('applicationsDetail.stepperSubmitted'), reached: Boolean(app.appliedAt) || currentIdx >= PIPELINE.indexOf('applied'), current: app.status === 'applied' },
            { id: 'screening', label: t('applicationsDetail.stepperScreening'), reached: currentIdx >= PIPELINE.indexOf('acknowledged'), current: app.status === 'acknowledged' || app.status === 'shortlisted' },
            { id: 'interview', label: t('applicationsDetail.stepperInterview'), reached: currentIdx >= PIPELINE.indexOf('interview'), current: app.status === 'interview' },
            { id: 'offer', label: t('applicationsDetail.stepperOffer'), reached: app.status === 'offer', current: app.status === 'offer' },
          ];
          return (
            <ol aria-label={t('applicationsDetail.progressAria')} className="mt-4 grid grid-cols-5 gap-2">
              {steps.map((step, idx) => (
                <li key={step.id} className="flex flex-col items-center text-center">
                  <div className="flex w-full items-center">
                    <span
                      aria-hidden="true"
                      className="h-0.5 flex-1"
                      style={{ background: idx === 0 ? 'transparent' : step.reached ? 'var(--color-primary)' : 'var(--color-border)' }}
                    />
                    <span
                      aria-current={step.current ? 'step' : undefined}
                      className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-bold"
                      style={{
                        background: step.current || step.reached ? 'var(--color-primary)' : 'var(--color-surface-muted)',
                        color: step.current || step.reached ? 'var(--color-on-primary)' : 'var(--color-muted)',
                        border: step.current ? '2px solid var(--color-primary-border)' : '1px solid var(--color-border)',
                      }}
                    >
                      {idx + 1}
                    </span>
                    <span
                      aria-hidden="true"
                      className="h-0.5 flex-1"
                      style={{ background: idx === steps.length - 1 ? 'transparent' : steps[idx + 1]?.reached ? 'var(--color-primary)' : 'var(--color-border)' }}
                    />
                  </div>
                  <span className={`mt-1.5 text-xs ${step.current ? 'font-bold text-ink' : step.reached ? 'font-medium text-ink' : 'text-muted'}`}>
                    {step.label}
                  </span>
                </li>
              ))}
            </ol>
          );
        })()}
        {isTerminal ? (
          <p className="mt-4 border-t border-subtle pt-3 text-sm">{t('applicationsDetail.endedAs')}<strong>{statusLabel(app.status)}</strong>.{sentAt ? t('applicationsDetail.endedSentByYou', { date: formatDate(sentAt) }) : ''}</p>
        ) : (
          <ol className="mt-4 divide-y border-t border-subtle">
            {PIPELINE.map((stage, i) => {
              const { state, date } = stageState(stage, i);
              return (
                <li key={stage} className="flex flex-wrap items-baseline justify-between gap-2 py-2 text-sm">
                  <span className="font-semibold text-ink">{statusLabel(stage)}</span>
                  <span className="text-muted">{state}{date ? ` · ${formatDate(date)}` : ''}</span>
                </li>
              );
            })}
          </ol>
        )}
        <p className="mt-3 text-xs text-muted">{t('applicationsDetail.timelineFootnote')}</p>
      </section>

      <section className="card mt-6 p-5" aria-labelledby="pack">
        <h2 id="pack" className="text-lg font-semibold text-ink">{t('applications.applicationPack')}</h2>
        <h3 className="mt-3 text-sm font-semibold text-ink">{t('applications.applicationSummary')}</h3>
        <p className="mt-1 text-sm">{t('applicationsDetail.summaryBase')}{app.resumeId ? t('applicationsDetail.tailoredAttached') : t('applicationsDetail.noTailoredAttached')}{app.coverLetterId ? t('applicationsDetail.coverAttached') : t('applicationsDetail.noCoverAttached')}</p>
        <div className="mt-3 flex flex-wrap gap-2">
          <Link to="/resume" className="btn-secondary">{t('applicationsDetail.viewResumeAndCovers')}</Link>
          {app.job && <Link to={`/jobs/${app.job.id}`} className="btn-secondary">{t('applicationsDetail.viewJob')}</Link>}
        </div>
        <label htmlFor="change-status" className="mt-4 block text-sm font-semibold text-ink">{t('applications.changeStatus')}</label>
        <select id="change-status" className="input mt-1 max-w-xs" value={app.status}
          onChange={(e) => updateStatus.mutate({ status: e.target.value as ApplicationStatus })}>
          {APPLICATION_STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
        </select>
        {NEEDS_CONFIRM.includes(app.status) && <p className="mt-2 text-xs text-muted">{t('applicationsDetail.emailTransitionHint')}</p>}
      </section>

      {app.status === 'offer' && (
        <section className="card mt-6 p-5" aria-labelledby="offer">
          <h2 id="offer" className="text-lg font-semibold text-ink">{t('applications.offerHeading')}</h2>
          {offerQ.isPending ? <p role="status" className="mt-2 text-sm">{t('applicationsDetail.loadingOffer')}</p>
            : offer ? (
              <ul className="mt-2 space-y-1 text-sm">
                <li><strong>{t('applicationsDetail.salaryLabel')}</strong> {formatSalary(offer.salary)}</li>
                <li><strong>{t('applicationsDetail.leaveLabel')}</strong> {offer.leaveDays != null ? t('applicationsDetail.leaveDays', { count: offer.leaveDays }) : t('applicationsDetail.notRecorded')}</li>
                <li><strong>{t('applicationsDetail.remoteLabel')}</strong> {offer.remote ? t('common.yes') : t('common.no')}</li>
                {offer.growthNotes && <li><strong>{t('applicationsDetail.growthNotesLabel')}</strong> {offer.growthNotes}</li>}
              </ul>
            ) : <p className="mt-2 text-sm text-muted">{t('applicationsDetail.noOfferDetails')}</p>}
          <div className="mt-3 flex flex-wrap gap-2">
            {typeof api.upsertApplicationOffer === 'function' && !offerFormOpen && (
              <button type="button" className="btn-primary" onClick={openOfferForm}>
                {offer ? t('applicationsDetail.editOfferButton') : t('applicationsDetail.addOfferButton')}
              </button>
            )}
            {typeof api.compareOffers === 'function' && (
              <button
                type="button"
                className="btn-secondary"
                disabled={compareOffersMut.isPending}
                onClick={() => compareOffersMut.mutate()}
              >
                {t('applicationsDetail.compareOffersNow')}
              </button>
            )}
            <Link to="/applications" className="btn-secondary inline-block">{t('applicationsDetail.compareOffersLink')}</Link>
          </div>
          {offerFormOpen && (
            <form
              className="mt-4 grid gap-3 rounded-lg border border-border p-4 sm:grid-cols-2"
              onSubmit={(e) => { e.preventDefault(); saveOffer.mutate(); }}
            >
              <label className="block text-xs font-semibold text-ink">
                {t('applicationsDetail.offerCurrencyLabel')}
                <input className="input mt-1 font-normal" value={offerCurrency} onChange={(e) => setOfferCurrency(e.target.value)} />
              </label>
              <label className="block text-xs font-semibold text-ink">
                {t('applicationsDetail.offerPayPeriodLabel')}
                <select className="input mt-1 font-normal" value={offerPayPeriod} onChange={(e) => setOfferPayPeriod(e.target.value)}>
                  <option value="year">year</option>
                  <option value="month">month</option>
                  <option value="hour">hour</option>
                </select>
              </label>
              <label className="block text-xs font-semibold text-ink">
                {t('applicationsDetail.offerMinLabel')}
                <input type="number" className="input mt-1 font-normal" value={offerMin} onChange={(e) => setOfferMin(e.target.value)} />
              </label>
              <label className="block text-xs font-semibold text-ink">
                {t('applicationsDetail.offerMaxLabel')}
                <input type="number" className="input mt-1 font-normal" value={offerMax} onChange={(e) => setOfferMax(e.target.value)} />
              </label>
              <label className="block text-xs font-semibold text-ink">
                {t('applicationsDetail.offerLeaveDaysLabel')}
                <input type="number" className="input mt-1 font-normal" value={offerLeaveDays} onChange={(e) => setOfferLeaveDays(e.target.value)} />
              </label>
              <label className="flex items-center gap-2 text-xs font-semibold text-ink">
                <input type="checkbox" checked={offerRemote} onChange={(e) => setOfferRemote(e.target.checked)} />
                <span>{t('applicationsDetail.offerRemoteLabel')}</span>
              </label>
              <label className="block text-xs font-semibold text-ink sm:col-span-2">
                {t('applicationsDetail.offerGrowthNotesLabel')}
                <textarea rows={2} className="input mt-1 font-normal" value={offerGrowthNotes} onChange={(e) => setOfferGrowthNotes(e.target.value)} />
              </label>
              <div className="flex flex-wrap gap-2 sm:col-span-2">
                <button type="submit" className="btn-primary text-xs" disabled={saveOffer.isPending}>
                  {saveOffer.isPending ? t('applicationsDetail.savingOffer') : t('applicationsDetail.saveOfferButton')}
                </button>
                <button type="button" className="btn-ghost text-xs" onClick={() => setOfferFormOpen(false)}>
                  {t('common.cancel')}
                </button>
              </div>
            </form>
          )}
          {comparedOffers && comparedOffers.length > 0 && (
            <ul className="mt-4 divide-y rounded-lg border border-border px-3 text-sm">
              {comparedOffers.map((item) => (
                <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                  <span className="font-semibold text-ink">{formatSalary(item.salary)}</span>
                  <span className="text-xs text-muted">
                    {item.leaveDays != null ? t('applicationsDetail.leaveDays', { count: item.leaveDays }) : t('applicationsDetail.notRecorded')}
                    {' · '}
                    {item.remote ? t('common.yes') : t('common.no')}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {(app.status === 'interview' || app.status === 'shortlisted') && (
        <section className="card mt-6 p-5" aria-labelledby="interview-prep">
          <h2 id="interview-prep" className="text-lg font-semibold text-ink">{t('applications.interviewPrepHeading')}</h2>
          {prepQ.isPending ? <p role="status" className="mt-2 text-sm">{t('applicationsDetail.loadingInterviewPrep')}</p>
            : prepQ.data ? (
              <>
                {prepQ.data.companyResearch && <p className="mt-2 text-sm">{prepQ.data.companyResearch}</p>}
                {prepQ.data.questions.length > 0 && (
                  <><h3 className="mt-3 text-sm font-semibold text-ink">{t('applications.likelyQuestionsHeading')}</h3>
                  <ul className="mt-1 list-disc space-y-1 ps-5 text-sm">{prepQ.data.questions.map((qq, i) => <li key={i}>{qq.question}</li>)}</ul></>
                )}
                <Link to="/interview" className="btn-secondary mt-3 inline-block">{t('applicationsDetail.openFullInterviewPrep')}</Link>
              </>
            ) : <p className="mt-2 text-sm text-muted">{t('applicationsDetail.noInterviewPrep')}</p>}
          {matchingCalendarEvent && typeof api.pushCalendarEvent === 'function' && (
            <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border p-3 text-sm">
              <div className="min-w-0">
                <p className="font-semibold text-ink">{t('applicationsDetail.scheduledInterviewHeading')}</p>
                <p className="text-xs text-muted">
                  {matchingCalendarEvent.title ?? app.job?.title ?? ''}
                  {matchingCalendarEvent.startsAt ? ` · ${formatDateTime(matchingCalendarEvent.startsAt)}` : ''}
                </p>
              </div>
              <button
                type="button"
                className="btn-secondary text-xs"
                disabled={pushCalendarMut.isPending}
                onClick={() => pushCalendarMut.mutate(matchingCalendarEvent.id)}
              >
                {pushCalendarMut.isPending ? t('applicationsDetail.pushingToCalendar') : t('applicationsDetail.pushToCalendar')}
              </button>
            </div>
          )}
        </section>
      )}

      <section className="card mt-6 p-5" aria-labelledby="follow-up">
        <h2 id="follow-up" className="text-lg font-semibold text-ink">{t('applications.followUpHeading')}</h2>
        <button type="button" className="btn-secondary mt-3" onClick={() => draft.mutate()} disabled={draft.isPending || !eligible}>
          {draft.isPending ? t('applications.drafting') : t('applications.draftFollowUpButton')}
        </button>
        {!eligible && <p className="mt-2 text-xs text-muted">{t('applicationsDetail.followUpWaitHint')}</p>}
        {followUp && (
          <div className="mt-4 rounded-lg border border-border p-4">
            <h3 className="font-semibold text-ink">{t('applicationsDetail.followUpDraftHeading')}</h3>
            <p className="mt-1 text-sm font-semibold">{followUp.subject}</p>
            <p className="mt-1 whitespace-pre-wrap text-sm">{followUp.body}</p>
            <div className="mt-3">
              <label htmlFor="follow-up-to" className="text-sm font-semibold text-ink">{t('applicationsDetail.sendToLabel')}</label>
              <input id="follow-up-to" dir="ltr" className="input mt-1 max-w-md" type="email" value={followUpTo} onChange={(e) => setFollowUpTo(e.target.value)} placeholder="hiring@example.com" autoComplete="email" />
              <p className="mt-1 text-sm text-muted">{t('applicationsDetail.sendToHint')}</p>
            </div>
            <button type="button" className="btn-primary mt-3" onClick={() => approve.mutate(followUp.id)}>{t('applicationsDetail.approveAndSend')}</button>
          </div>
        )}
      </section>

      <NotesTagsPanel
        applicationId={app.id}
        initialNotes={app.notes ?? []}
        initialTags={app.tags ?? []}
      />

      <FollowUpTemplates
        company={app.job?.company}
        jobRole={app.job?.title}
        appliedDate={app.appliedAt}
      />

      <section className="card mt-6 p-5" aria-labelledby="email-updates-detail">
        <h2 id="email-updates-detail" className="text-lg font-semibold text-ink">{t('applications.emailUpdatesDetailHeading')}</h2>
        {updatesQ.isPending ? <p role="status" className="mt-2 text-sm">{t('applications.loadingEmailUpdates')}</p>
          : myUpdates.length === 0 ? <p className="mt-2 text-sm text-muted">{t('applicationsDetail.noEmailUpdatesDetail')}</p>
          : <ul className="mt-3 space-y-3">{myUpdates.map((u) => (
            <li key={u.id} className="rounded-lg border border-border p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="min-w-0 font-semibold text-ink">{u.subject ?? t('applications.emailUpdateFallback')}</p>
                <EmailProviderBadge provider={u.provider} />
              </div>
              <p className="mt-1 text-sm text-muted" dir="ltr">{u.sender ?? ''}</p>
              <p className="mt-1 text-sm">{t('applications.proposesLabel')} <strong>{u.statusProposed ? statusLabel(u.statusProposed as ApplicationStatus) : t('applications.noStatusProposed')}</strong></p>
              <div className="mt-3 flex flex-wrap gap-2">
                <button type="button" className="btn-primary" disabled={confirmUpdate.isPending || !u.statusProposed}
                  onClick={() => confirmUpdate.mutate({ updateId: u.id, confirm: true, statusProposed: u.statusProposed as ApplicationStatus | null })}>{t('common.confirm')}</button>
                <button type="button" className="btn-secondary" disabled={confirmUpdate.isPending}
                  onClick={() => confirmUpdate.mutate({ updateId: u.id, confirm: false })}>{t('applications.dismiss')}</button>
              </div>
            </li>))}</ul>}
      </section>
    </div>
  );
}
