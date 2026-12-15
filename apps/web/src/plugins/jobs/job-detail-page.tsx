import { useParams, Link } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../lib/api';
import { DEV_JOBS, USE_DEV_DATA } from '../../lib/dev-data';
import { sourceLabel } from '../../lib/sources';
import { useAppStore } from '../../store/app-store';
import { useEffect, useRef, useState } from 'react';
import type { CoverLetter, MatchBreakdown, TailoredResume, TailorProgressEvent } from '../../lib/types';
import { BackendOffline, MatchScore, SalaryDisplay, ScamSignals, formatDate, formatJobLocation, formatMoney } from '@cios/design-system';
import { buildMatchScoreLabels, buildScamSignalsLabels, formatJobTypeLabel } from './components/job-labels';
import { TailoringProgressView } from '../resume/components/tailoring-progress-view';
import { DocumentReviewModal } from '../resume/components/document-review-modal';
import { runTailorSession } from '../resume/utils/tailor-session';

const BREAKDOWN_DIMENSIONS: Array<{ key: keyof MatchBreakdown; labelKey: string }> = [
  { key: 'titleMatch', labelKey: 'jobs.titleMatch' },
  { key: 'techStack', labelKey: 'jobs.techStack' },
  { key: 'locationFit', labelKey: 'jobs.locationFit' },
  { key: 'salaryFit', labelKey: 'jobs.salaryFit' },
  { key: 'seniority', labelKey: 'jobs.seniority' },
];

function breakdownBarColor(score: number): string {
  if (score >= 80) return 'var(--color-success)';
  if (score >= 60) return 'var(--color-primary)';
  if (score >= 40) return 'var(--color-warning)';
  return 'var(--color-error)';
}

export function JobDetailPage() {
  const { t } = useTranslation();
  const { jobId } = useParams<{ jobId: string }>();
  const [msg, setMsg] = useState('');
  const [prepared, setPrepared] = useState<{ id: string; status: string } | null>(null);
  const [submitted, setSubmitted] = useState(false);
  const [submittedMsg, setSubmittedMsg] = useState(() => t('jobs.detail.sentByYouMsg'));
  const [tailoredOverride, setTailoredOverride] = useState<TailoredResume | null>(null);
  const [tailoredCoverOverride, setTailoredCoverOverride] = useState<CoverLetter | null>(null);
  const [progressEvent, setProgressEvent] = useState<TailorProgressEvent | null>(null);
  const [tailorStreamError, setTailorStreamError] = useState('');
  const [reviewOpen, setReviewOpen] = useState(false);
  const tailorAbortRef = useRef<AbortController | null>(null);
  const tailorBtnRef = useRef<HTMLButtonElement | null>(null);
  const reviewBtnRef = useRef<HTMLButtonElement | null>(null);
  const modalReturnFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => () => {
    tailorAbortRef.current?.abort();
  }, []);

  const settings = useAppStore((s) => s.settings);
  const activeProfile = useAppStore((s) => s.activeProfile);
  const locale = settings?.locale ?? undefined;
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ['job', jobId], queryFn: () => api.getJob(jobId ?? ''), retry: false, enabled: !!jobId,
  });
  const masterQ = useQuery({
    queryKey: ['master-resume', activeProfile?.id ?? 'active'],
    queryFn: () => api.getMasterResume(activeProfile?.id),
    retry: false,
    enabled: typeof api.getMasterResume === 'function',
  });
  // Reopening an already-tailored job must expose its existing pack so the
  // user can review/select an earlier version without re-tailoring first.
  const jobResumesQ = useQuery({
    queryKey: ['resumes', 'job-detail', jobId, activeProfile?.id ?? 'active'],
    queryFn: () => api.listResumes({
      ...(activeProfile?.id ? { profileId: activeProfile.id } : {}),
      jobId: jobId ?? '',
      kind: 'tailored',
    }),
    retry: false,
    enabled: !!jobId && typeof api.listResumes === 'function',
  });
  const jobCoversQ = useQuery({
    queryKey: ['cover-letters', 'job-detail', jobId, activeProfile?.id ?? 'active'],
    queryFn: () => api.listCoverLetters({
      ...(activeProfile?.id ? { profileId: activeProfile.id } : {}),
      jobId: jobId ?? '',
      kind: 'tailored',
    }),
    retry: false,
    enabled: !!jobId && typeof api.listCoverLetters === 'function',
  });
  const jobResumeRows = jobResumesQ.data ?? [];
  const jobCoverRows = jobCoversQ.data ?? [];
  // Prefer the explicit in-session override (tailor/select callbacks), else
  // the saved selected version for this job, else its newest version.
  const tailored: TailoredResume | null = tailoredOverride
    ?? ((jobResumeRows.find((r) => r.selected)
      ?? [...jobResumeRows].sort((a, b) => (b.version ?? 0) - (a.version ?? 0))[0]) as unknown as TailoredResume | undefined)
    ?? null;
  const tailoredCover: CoverLetter | null = tailoredCoverOverride
    ?? jobCoverRows.find((r) => r.selected)
    ?? [...jobCoverRows].sort((a, b) => (b.version ?? 0) - (a.version ?? 0))[0]
    ?? null;
  // Salary insight from live listings for this role + location.
  // retry: false and silent on error — the insight is supplementary;
  // a failed fetch must never break the job page.
  const insightQ = useQuery({
    queryKey: ['job-salary-insight', jobId], queryFn: () => api.getSalaryInsight(jobId ?? ''),
    retry: false, enabled: !!jobId,
  });
  const insight = insightQ.data;
  // Insight amounts are in the cohort's own currency (insight.currency),
  // formatted in the user's locale — never a hardcoded locale/currency.
  const fmtInsight = (n: number) => formatMoney(n, insight?.currency ?? null, locale);
  // Prepare: the agent fills the form and tailors the documents. In
  // Auto/Hybrid mode a rule-matching prepare is submitted by the agent
  // itself (server-side, apply.py); in Review mode it stops before
  // Submit and the user presses Submit.
  const prepare = useMutation({
    mutationFn: () =>
      tailored || tailoredCover
        ? api.applyToJob(jobId ?? '', settings?.mode ?? 'review', tailored?.id, tailoredCover?.id)
        : api.applyToJob(jobId ?? '', settings?.mode ?? 'review'),
    onSuccess: (a) => {
      setPrepared({ id: a.id, status: a.status });
      if (a.status === 'applied') {
        // Auto/Hybrid agent submit: no form left to send.
        setSubmitted(true);
        setSubmittedMsg(t('jobs.detail.submittedMsg'));
        setMsg(t('jobs.detail.submittedMsg'));
      } else {
        setSubmitted(false);
        setMsg(t('jobs.detail.readyToSubmitMsg'));
      }
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('jobs.detail.prepareFailed')),
  });
  // The ONLY user submit path: this button, pressed by the user.
  const submit = useMutation({
    mutationFn: () => api.submitApplication(prepared?.id ?? ''),
    onSuccess: () => { setSubmitted(true); setSubmittedMsg(t('jobs.detail.sentByYouMsg')); setMsg(t('jobs.detail.sentByYouShort')); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('jobs.detail.submitFailed')),
  });
  const tailor = useMutation({
    mutationFn: async () => {
      tailorAbortRef.current?.abort();
      const ctrl = new AbortController();
      tailorAbortRef.current = ctrl;
      setTailorStreamError('');
      setTailoredCoverOverride(null);
      if (typeof api.streamTailorJob === 'function') {
        setProgressEvent({ stage: 'plan', status: 'running', detail: t('jobs.detail.startingTailor'), progress: 5 });
      } else {
        setProgressEvent(null);
      }
      return runTailorSession(
        {
          jobId: jobId ?? '',
          profileId: activeProfile?.id,
          includeCoverLetter: true,
          masterResume: masterQ.data,
          signal: ctrl.signal,
        },
        (ev) => setProgressEvent(ev),
      );
    },
    onSuccess: (res) => {
      setTailoredOverride(res.tailoredResume);
      setTailoredCoverOverride(res.coverLetter);
      setMsg(t('jobs.detail.tailoredCreated'));
      void qc.invalidateQueries({ queryKey: ['resumes'] });
      void qc.invalidateQueries({ queryKey: ['cover-letters'] });
      if (res.streamed) {
        modalReturnFocusRef.current = reviewBtnRef.current ?? tailorBtnRef.current;
        setReviewOpen(true);
      }
    },
    onError: (e) => {
      if (e instanceof Error && e.name === 'AbortError') {
        setProgressEvent(null);
        setMsg(t('jobs.detail.tailoringCancelled'));
        return;
      }
      const errMsg = e instanceof ApiError ? e.message : t('jobs.detail.tailoringFailed');
      setTailorStreamError(errMsg);
      setMsg(errMsg);
    },
  });
  const job = q.data ?? (USE_DEV_DATA ? DEV_JOBS.find((j) => j.id === jobId) : undefined);
  const scamOverrideMutation = useMutation({
    mutationFn: (override: boolean) => api.setScamOverride(job?.id ?? jobId ?? '', override),
    onSuccess: (updated, override) => {
      if (updated) qc.setQueryData(['job', jobId], updated);
      void qc.invalidateQueries({ queryKey: ['job', jobId] });
      void qc.invalidateQueries({ queryKey: ['jobs'] });
      void qc.invalidateQueries({ queryKey: ['audit-log'] });
      const nextOverride = updated?.scamOverride ?? override;
      setMsg(nextOverride ? t('jobs.detail.overrideSaved') : t('jobs.detail.overrideCleared'));
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('jobs.detail.overrideFailed')),
  });
  const saveJobMutation = useMutation({
    mutationFn: () => api.toggleSaveJob(jobId ?? ''),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['job', jobId] });
      void qc.invalidateQueries({ queryKey: ['jobs'] });
      void qc.invalidateQueries({ queryKey: ['dashboard-stats'] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('jobs.saveJobFailed')),
  });
  if (q.isError && q.error instanceof ApiError && q.error.code === 'BACKEND_UNAVAILABLE' && !USE_DEV_DATA) return <BackendOffline onRetry={() => void q.refetch()} />;
  if (q.isPending) return <p role="status">{t('jobs.loadingJob')}</p>;
  if (!job) return <p role="alert">{t('jobs.jobNotFound')}</p>;
  const languageCode = job.language?.trim().toUpperCase();
  const jobTypeLabel = formatJobTypeLabel(t, job.jobType);
  return (
    <article>
      <Link to="/jobs" className="text-sm font-semibold underline">{t('jobs.backToJobs')}</Link>
      <h1 className="mt-3 text-2xl font-bold text-ink">{job.title}</h1>
      <p className="mt-1">
        {jobTypeLabel
          ? t('jobs.detail.headerMeta', {
              company: job.company,
              location: formatJobLocation(job),
              jobType: jobTypeLabel,
              date: formatDate(job.postedAt, locale),
            })
          : t('jobs.detail.headerMetaNoType', {
              company: job.company,
              location: formatJobLocation(job),
              date: formatDate(job.postedAt, locale),
            })}
      </p>
      {/* Provenance lives here, on the detail page only — never as a chip on job cards. */}
      <p className="mt-1 text-sm text-muted">
        {t('jobs.detail.provenance', { source: sourceLabel(job.source), date: formatDate(job.fetchedAt, locale) })}
      </p>
      <div className="mt-4 flex flex-wrap items-center gap-4">
        {typeof api.toggleSaveJob === 'function' && (
          <button
            type="button"
            className="btn-secondary min-h-touch"
            aria-pressed={Boolean(job.saved)}
            disabled={saveJobMutation.isPending}
            onClick={() => saveJobMutation.mutate()}
          >
            {job.saved ? t('jobs.savedJob') : t('jobs.saveJobCard')}
          </button>
        )}
        <MatchScore score={job.matchScore} labels={buildMatchScoreLabels(t, job.matchScore)} />
        <SalaryDisplay salary={job.salary} locale={locale} undisclosedLabel={t('jobs.salaryNotDisclosed')} />
        {languageCode && (
          <span
            data-testid="job-language-badge"
            className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold uppercase tracking-wide"
            style={{
              background: 'var(--color-surface-muted)',
              color: 'var(--color-ink)',
              borderColor: 'var(--color-border)',
            }}
          >
            {t('jobs.languageBadgePrefix')}{' '}<span dir="ltr">{languageCode}</span>
          </span>
        )}
      </div>
      {job.matchReasons.length > 0 && (
        <p className="mt-2 text-sm">{t('jobs.detail.whyMatches', { reasons: job.matchReasons.join(', ') })}</p>
      )}
      {job.matchBreakdown && (
        <section className="card mt-4 p-5" aria-label={t('jobs.matchBreakdown')}>
          <h2 className="text-lg font-semibold text-ink">{t('jobs.matchBreakdown')}</h2>
          <ul className="mt-3 space-y-3">
            {BREAKDOWN_DIMENSIONS.map(({ key, labelKey }) => {
              const label = t(labelKey);
              const raw = job.matchBreakdown?.[key];
              const numeric = typeof raw === 'number' && Number.isFinite(raw)
                ? Math.max(0, Math.min(100, Math.round(raw)))
                : null;
              const missingText = key === 'salaryFit' && !job.salary.disclosed ? t('jobs.notDisclosed') : t('jobs.na');
              return (
                <li key={key} className="grid grid-cols-[7.5rem_1fr_auto] items-center gap-3">
                  <span className="text-sm font-medium text-ink">{label}</span>
                  <div
                    className="h-2 w-full overflow-hidden rounded-full"
                    style={{ background: 'var(--color-surface-muted)' }}
                  >
                    {numeric != null && (
                      <div
                        role="progressbar"
                        aria-label={label}
                        aria-valuenow={numeric}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        className="h-full rounded-full transition-all duration-200"
                        style={{ width: `${numeric}%`, background: breakdownBarColor(numeric) }}
                      />
                    )}
                  </div>
                  <span className={`min-w-[5.5rem] text-end text-xs font-semibold ${numeric == null ? 'text-muted' : 'text-ink'}`}>
                    {numeric != null ? `${numeric}%` : missingText}
                  </span>
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {insight && (
        <section className="card mt-4 p-5" aria-labelledby="salary-insight">
          <h2 id="salary-insight" className="text-lg font-semibold text-ink">{t('jobs.salaryInsight')}</h2>
          {insight.reliable && insight.median != null ? (
            <p className="mt-2 text-sm">
              {t('jobs.detail.salaryMedian', { median: fmtInsight(insight.median) })}
              {insight.min != null && insight.max != null && (
                <> {t('jobs.detail.salaryRange', { min: fmtInsight(insight.min), max: fmtInsight(insight.max) })}</>
              )}
              {' '}{t('jobs.detail.salaryCohortNote', { note: insight.note, role: insight.role, location: insight.location })}
            </p>
          ) : (
            <p className="mt-2 text-sm text-muted">{insight.note}</p>
          )}
        </section>
      )}
      <div className="mt-2 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <ScamSignals
            signals={job.scamSignals}
            score={job.scamScore}
            qualityStatus={job.qualityStatus}
            override={job.scamOverride}
            labels={buildScamSignalsLabels(t)}
          />
        </div>
        {(job.scamSignals.length > 0 || job.scamScore > 0 || job.qualityStatus === 'warning' || job.qualityStatus === 'flagged' || job.qualityStatus === 'expired' || job.scamOverride) && (
          <button
            type="button"
            className="btn-secondary mt-2 shrink-0"
            disabled={scamOverrideMutation.isPending}
            onClick={() => scamOverrideMutation.mutate(!job.scamOverride)}
          >
            {scamOverrideMutation.isPending
              ? t('jobs.updatingOverride')
              : job.scamOverride
                ? t('jobs.clearOverride')
                : t('jobs.markLegitimate')}
          </button>
        )}
      </div>
      {job.duplicateOfJobId && <p className="mt-2 text-sm font-semibold" style={{ color: 'var(--color-warning)' }}>{t('jobs.duplicateJobWarning')}</p>}
      <section className="card mt-6 p-5"><h2 className="text-lg font-semibold text-ink">{t('jobs.descriptionHeading')}</h2><p className="mt-2 whitespace-pre-wrap text-sm">{job.description}</p></section>
      <section className="card mt-4 p-5"><h2 className="text-lg font-semibold text-ink">{t('jobs.requiredSkillsHeading')}</h2><ul className="mt-2 flex flex-wrap gap-2">{job.requiredSkills.map((s) => <li key={s} className="rounded-full px-2 py-1 text-xs font-medium" style={{ background: 'var(--color-surface-muted)' }}>{s}</li>)}</ul></section>
      <div className="mt-6 flex flex-wrap gap-3">
        {/* The page's main CTA uses .btn-accent: the orange CTA in Cobalt
            Orange (blue in Blue Slate, lime in Classic). This is the
            single .btn-accent usage in the app — no other primary button
            is converted. */}
        <button type="button" className="btn-accent" onClick={() => prepare.mutate()} disabled={prepare.isPending}>{prepare.isPending ? t('jobs.preparing') : t('jobs.prepareApplication', { mode: settings?.mode ?? 'review' })}</button>
        <button ref={tailorBtnRef} type="button" className="btn-secondary min-h-touch" onClick={() => tailor.mutate()} disabled={tailor.isPending}>
          {tailor.isPending ? t('jobs.tailoring') : t('jobs.tailorForThisJob')}
        </button>
        {tailored && (
          <button
            ref={reviewBtnRef}
            type="button"
            className="btn-primary min-h-touch"
            onClick={() => {
              modalReturnFocusRef.current = reviewBtnRef.current;
              setReviewOpen(true);
            }}
          >
            {t('jobs.reviewExportPack')}
          </button>
        )}
      </div>
      {(progressEvent || tailorStreamError) && (
        <div className="mt-4">
          <TailoringProgressView
            event={progressEvent}
            error={tailorStreamError || null}
            jobLabel={`${job.title} — ${job.company}`}
            onRetry={() => tailor.mutate()}
            onClose={() => {
              setProgressEvent(null);
              setTailorStreamError('');
            }}
            onCancel={tailor.isPending ? () => tailorAbortRef.current?.abort() : undefined}
          />
        </div>
      )}
      {msg && <p role="status" className="mt-3 text-sm font-semibold">{msg}</p>}
      {prepared && !submitted && (
        <section className="card mt-6 p-5" aria-labelledby="ready-to-submit" style={{ borderColor: 'var(--color-accent)' }}>
          <h2 id="ready-to-submit" className="text-lg font-semibold text-ink">{t('jobs.readyToSubmitHeading')}</h2>
          <ul className="mt-3 space-y-1 text-sm">
            <li><strong>{t('jobs.detail.jobFieldLabel')}</strong> {t('jobs.detail.jobAtCompany', { title: job.title, company: job.company })}</li>
            <li><strong>{t('jobs.detail.formSummaryLabel')}</strong> {t('jobs.detail.formSummaryBody')}</li>
            <li><strong>{t('jobs.detail.tailoredDocsLabel')}</strong> {t('jobs.detail.tailoredDocsBody')}</li>
            <li><strong>{t('jobs.detail.statusLabel')}</strong> {prepared.status}</li>
          </ul>
          <button type="button" className="btn-primary mt-4 w-full sm:w-auto" onClick={() => submit.mutate()} disabled={submit.isPending}>
            {submit.isPending ? t('jobs.submitting') : t('jobs.submitApplication')}
          </button>
          <p className="mt-2 text-xs text-muted">{t('jobs.detail.submitDisclaimer')}</p>
        </section>
      )}
      {submitted && (
        <p role="status" className="mt-6 text-sm font-semibold" style={{ color: 'var(--color-success)' }}>{submittedMsg}</p>
      )}
      {tailored && (
        <DocumentReviewModal
          open={reviewOpen}
          onClose={() => setReviewOpen(false)}
          returnFocusRef={modalReturnFocusRef}
          job={{ id: job.id, title: job.title, company: job.company }}
          masterResume={masterQ.data}
          tailoredResume={tailored}
          initialCoverLetter={tailoredCover}
          profileId={activeProfile?.id}
          onTailoredResumeUpdated={(updated) => setTailoredOverride(updated)}
          onCoverLetterUpdated={(updated) => setTailoredCoverOverride(updated)}
        />
      )}
    </article>
  );
}
