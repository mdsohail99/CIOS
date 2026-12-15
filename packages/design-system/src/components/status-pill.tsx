import type { ApplicationStatus } from '@cios/shared-types';

// WCAG 2.2 AA: dark text on pale backgrounds (>= 4.5:1 at 12px) in light mode;
// in dark mode the CSS variables flip to pale text on dark tints.
export const STATUS_LABEL: Record<ApplicationStatus, string> = {
  draft: 'Draft', 'pending-approval': 'Pending approval', 'ready-to-submit': 'Ready to submit', applied: 'Applied',
  acknowledged: 'Acknowledged', shortlisted: 'Shortlisted', interview: 'Interview',
  offer: 'Offer', rejected: 'Rejected', withdrawn: 'Withdrawn', 'no-response': 'No response',
  expired: 'Expired', 'submission-unknown': 'Submission unconfirmed', 'waiting-for-user': 'Waiting for you',
};
const STATUS_STYLE: Record<ApplicationStatus, { bg: string; fg: string }> = {
  draft: { bg: 'var(--color-surface-muted)', fg: 'var(--color-ink)' },
  'pending-approval': { bg: 'var(--color-warning-bg)', fg: 'var(--color-warning)' },
  'ready-to-submit': { bg: 'var(--color-success-bg)', fg: 'var(--color-success)' },
  applied: { bg: 'var(--color-info-bg)', fg: 'var(--color-info)' },
  acknowledged: { bg: 'var(--color-info-bg)', fg: 'var(--color-info)' },
  shortlisted: { bg: 'var(--color-success-bg)', fg: 'var(--color-success)' },
  interview: { bg: 'var(--color-success-bg)', fg: 'var(--color-success)' },
  offer: { bg: 'var(--color-success-bg)', fg: 'var(--color-success)' },
  rejected: { bg: 'var(--color-error-bg)', fg: 'var(--color-error)' },
  withdrawn: { bg: 'var(--color-surface-muted)', fg: 'var(--color-muted)' },
  'no-response': { bg: 'var(--color-surface-muted)', fg: 'var(--color-muted)' },
  expired: { bg: 'var(--color-surface-muted)', fg: 'var(--color-muted)' },
  'submission-unknown': { bg: 'var(--color-warning-bg)', fg: 'var(--color-warning)' },
  'waiting-for-user': { bg: 'var(--color-warning-bg)', fg: 'var(--color-warning)' },
};
export function StatusPill({ status, label }: { status: ApplicationStatus; label?: string }) {
  const s = STATUS_STYLE[status];
  return (
    <span className="inline-flex items-center rounded-full px-2.5 py-1 text-xs font-semibold" style={{ background: s.bg, color: s.fg }}>
      {label ?? STATUS_LABEL[status]}
    </span>
  );
}
