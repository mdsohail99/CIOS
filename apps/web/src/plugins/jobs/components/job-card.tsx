import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import type { Job } from '../../../lib/types';
import { MatchScore, SalaryDisplay, ScamSignals, formatDate, formatJobLocation, postedDaysAgo } from '@cios/design-system';
import { buildMatchScoreLabels, buildScamSignalsLabels, formatJobTypeLabel } from './job-labels';

export function JobCard({
  job,
  locale,
  saved,
  onToggleSave,
  onDismiss,
}: {
  job: Job;
  locale?: string;
  saved?: boolean;
  onToggleSave?: (job: Job) => void;
  onDismiss?: (job: Job) => void;
}) {
  const { t } = useTranslation();
  const daysAgo = postedDaysAgo(job.postedAt);
  const isOlder = daysAgo != null && daysAgo > 30;
  const languageCode = job.language?.trim().toUpperCase();
  const jobTypeLabel = formatJobTypeLabel(t, job.jobType);
  const isExpired = job.qualityStatus === 'expired' || job.scamSignals.includes('expired-posting');
  const hasVisaMismatch = job.scamSignals.includes('visa-mismatch');
  const isGhostLikely = job.scamSignals.includes('ghost-job');
  const descriptionSnippet = (() => {
    const text = job.description ?? '';
    if (text.length <= 280) return text;
    const cut = text.slice(0, 280);
    const lastSpace = cut.lastIndexOf(' ');
    return `${(lastSpace > 200 ? cut.slice(0, lastSpace) : cut).trimEnd()}…`;
  })();
  return (
    <article className="card p-5" aria-labelledby={`job-${job.id}`}>
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 id={`job-${job.id}`} className="text-lg font-semibold text-ink">
              <Link to={`/jobs/${job.id}`} className="hover:underline">{job.title}</Link>
            </h3>
            {languageCode && (
              <span
                data-testid="job-language-badge"
                dir="ltr"
                aria-label={`${t('jobs.languageLabel')} ${languageCode}`}
                className="inline-flex items-center rounded border px-1.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide"
                style={{
                  background: 'var(--color-surface-muted)',
                  color: 'var(--color-ink)',
                  borderColor: 'var(--color-border)',
                }}
              >
                {languageCode}
              </span>
            )}
            {isExpired && (
              <span
                data-testid="job-validity-expired"
                className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold"
                style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}
              >
                {t('jobs.validity.expired')}
              </span>
            )}
            {hasVisaMismatch && (
              <span
                data-testid="job-validity-visa"
                className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold"
                style={{ background: 'var(--color-warning-bg)', color: 'var(--color-warning)' }}
              >
                {t('jobs.validity.noSponsorship')}
              </span>
            )}
            {isGhostLikely && (
              <span
                data-testid="job-validity-ghost"
                className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold"
                style={{ background: 'var(--color-warning-bg)', color: 'var(--color-warning)' }}
              >
                {t('jobs.validity.ghostLikely')}
              </span>
            )}
          </div>
          <p className="text-sm">{job.company} · {formatJobLocation(job)}</p>
          {/* The card is the single job-card pattern, used everywhere jobs
              are listed. No source or fetched chip here: provenance
              (source, fetched date) belongs on the job detail page only. */}
          <p className="mt-1 text-xs text-muted">
            {jobTypeLabel
              ? t('jobs.postedSummary', { date: formatDate(job.postedAt, locale), jobType: jobTypeLabel })
              : t('jobs.postedDateOnly', { date: formatDate(job.postedAt, locale) })}
          </p>
          {isOlder && (
            <p className="mt-1 text-xs font-semibold" style={{ color: 'var(--color-warning)' }}>
              {t('jobs.olderPostingWarning', { days: daysAgo })}
            </p>
          )}
        </div>
        <MatchScore score={job.matchScore} size="sm" labels={buildMatchScoreLabels(t, job.matchScore)} />
      </div>
      <p className="mt-3 line-clamp-3 text-sm">{descriptionSnippet}</p>
      <div className="mt-3 flex flex-wrap gap-2">
        {job.requiredSkills.map((s) => <span key={s} className="rounded-full px-2 py-1 text-xs font-medium" style={{ background: 'var(--color-surface-muted)', color: 'var(--color-ink)' }}>{s}</span>)}
      </div>
      {job.duplicateOfJobId && (
        <p className="mt-2 text-xs font-semibold" style={{ color: 'var(--color-warning)' }}>{t('jobs.duplicateJobWarning')}</p>
      )}
      <ScamSignals
        signals={job.scamSignals}
        score={job.scamScore}
        qualityStatus={job.qualityStatus}
        override={job.scamOverride}
        labels={buildScamSignalsLabels(t)}
      />
      <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
        <SalaryDisplay salary={job.salary} locale={locale} undisclosedLabel={t('jobs.salaryNotDisclosed')} />
        <div className="flex flex-wrap gap-2">
          {onDismiss && (
            <button type="button" className="btn-ghost text-xs" onClick={() => onDismiss(job)}>
              {t('jobs.dismissJob')}
            </button>
          )}
          <button type="button" className="btn-secondary" aria-pressed={!!saved} onClick={() => onToggleSave?.(job)}>
            {saved ? t('jobs.savedJob') : t('jobs.saveJobCard')}
          </button>
          <Link to={`/resume?jobId=${job.id}`} className="btn-secondary">{t('resume.tailorButton')}</Link>
          <Link to={`/jobs/${job.id}`} className="btn-primary">{t('jobs.viewJob')}</Link>
        </div>
      </div>
    </article>
  );
}
