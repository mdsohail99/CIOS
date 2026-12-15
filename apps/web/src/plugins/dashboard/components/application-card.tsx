import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import type { Application, ApplicationStatus } from '../../../lib/types';
import { usePluginEnabled } from '../../../plugins';
import { STATUS_LABEL, StatusPill, formatDate, formatJobLocation } from '@cios/design-system';

const POST_SUBMIT_STATUSES = new Set<ApplicationStatus>([
  'applied', 'acknowledged', 'shortlisted', 'interview', 'offer', 'rejected', 'withdrawn', 'no-response',
]);

export function ApplicationCard({ application, browserNotFilled }: { application: Application; browserNotFilled?: boolean }) {
  const { t } = useTranslation();
  const job = application.job;
  // N02: the card's links must not point at a disabled section — the
  // job title, "View application" and "Interview prep" are plain text
  // (or omitted) when Jobs / Applications / Interview is turned off.
  // `null` means the flags have not loaded yet: treat as all-enabled,
  // exactly as the nav and PluginGate do.
  const enabled = usePluginEnabled();
  const jobsOn = enabled === null || enabled.jobs !== false;
  const appsOn = enabled === null || enabled.applications !== false;
  const interviewOn = enabled === null || enabled.interview !== false;
  // Sent is a fact about the application, not its current status: any
  // post-submit status (acknowledged, shortlisted, interview…) was only
  // reached because the user sent it. The old branch keyed on
  // status === 'applied', so an Interview application wrongly read
  // "nothing sent yet" (QA round 6, Low). appliedAt is the record; a
  // legacy 'applied' row without it still counts as sent.
  const sentAt = application.appliedAt ?? (POST_SUBMIT_STATUSES.has(application.status) ? application.createdAt : null);
  const statusLabel = t(`applications.statuses.${application.status}`, { defaultValue: STATUS_LABEL[application.status] });
  return (
    <article className="card p-5" aria-label={t('dashboard.cardAriaLabel', { title: job?.title ?? application.jobId })}>
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 className="text-lg font-semibold text-ink">
            {job ? (jobsOn ? <Link to={`/jobs/${job.id}`} className="hover:underline">{job.title}</Link> : job.title) : t('interview.applicationFallback')}
          </h3>
          <p className="text-sm text-muted">
            {job ? `${job.company} · ${formatJobLocation(job)}` : ''}
          </p>
          <p className="mt-1 text-xs text-muted">
            {t('dashboard.cardModePrefix', { mode: application.mode })} · {sentAt ? t('applications.sentByYou', { date: formatDate(sentAt) }) : t('dashboard.preparedNothingSent', { date: formatDate(application.createdAt) })}
          </p>
          {(application.status === 'draft' || application.status === 'pending-approval') && (
            // browserNotFilled is decided by the Dashboard page from the
            // latest browser session's step log (see ../page.tsx): a
            // chat-prepared application whose browser attempt filled
            // nothing must never claim "Ready to submit". No session, or
            // a session for another application, leaves the claim alone
            // — the direct UI prepare flow has no browser attempt.
            <p className="mt-2 text-xs font-semibold" style={{ color: browserNotFilled ? 'var(--color-warning)' : 'var(--color-success)' }}>
              {browserNotFilled
                ? t('applications.preparedNotFilledLine')
                : t('applications.readyToSubmitLine')}
            </p>
          )}
        </div>
        <StatusPill status={application.status} label={statusLabel} />
      </div>
      {(appsOn || (application.status === 'interview' && interviewOn)) && (
        <div className="mt-4 flex flex-wrap gap-2">
          {appsOn && <Link to={`/applications/${application.id}`} className="btn-secondary">{t('applications.viewApplication')}</Link>}
          {application.status === 'interview' && interviewOn && (
            <Link to={`/interview?applicationId=${application.id}`} className="btn-primary">{t('dashboard.interviewPrepButton')}</Link>
          )}
        </div>
      )}
    </article>
  );
}
