import type { JobQualityStatus, ScamSignal } from '@cios/shared-types';

const LABELS: Record<ScamSignal, string> = {
  'no-company-info': 'No company info',
  'pay-to-apply': 'Pay to apply',
  'vague-description': 'Vague description',
  'duplicate-posting': 'Duplicate posting',
  'suspicious-contact': 'Suspicious contact',
  'unrealistic-salary': 'Unrealistic salary',
  'missing-location': 'Missing location',
  'expired-posting': 'Expired posting',
  'repost-spam': 'Repost / ghost listing',
  'ghost-job': 'Ghost job',
  'boilerplate-description': 'Boilerplate description',
  'visa-mismatch': 'Visa mismatch',
};

export interface ScamSignalsLabels {
  verifiedLegitimate?: string;
  highQuality?: string;
  expired?: string;
  flagged?: string;
  review?: string;
  tapToSeeWhy?: string;
  expiredFallback?: string;
  flaggedFallback?: string;
  reviewFallback?: string;
  signals?: Partial<Record<ScamSignal, string>>;
}

export interface ScamSignalsProps {
  signals: ScamSignal[];
  score: number;
  qualityStatus?: JobQualityStatus | null;
  override?: boolean;
  labels?: ScamSignalsLabels;
}

/** Single quality badge (tap to see reasons) — never a printed score or formula. */
export function ScamSignals({ signals, score, qualityStatus, override, labels }: ScamSignalsProps) {
  const reasons = signals.map((s) => labels?.signals?.[s] ?? LABELS[s] ?? s);
  const verifiedText = labels?.verifiedLegitimate ?? 'Verified legitimate (overridden)';

  if (override) {
    if (reasons.length === 0) {
      return (
        <p className="mt-2 text-xs font-semibold" style={{ color: 'var(--color-success)' }}>
          {verifiedText}
        </p>
      );
    }
    return (
      <details
        className="mt-2 rounded-lg p-3 text-sm"
        style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}
      >
        <summary className="cursor-pointer font-semibold">
          {verifiedText}
        </summary>
        <ul className="mt-2 list-disc ps-5 text-xs">
          {reasons.map((r) => <li key={r}>{r}</li>)}
        </ul>
      </details>
    );
  }

  const expired = qualityStatus === 'expired' || signals.includes('expired-posting');
  const flagged = !expired && (
    qualityStatus === 'flagged'
    || score >= 60
    || signals.includes('pay-to-apply')
    || signals.includes('ghost-job')
  );
  const review = !expired && !flagged && (
    qualityStatus === 'warning'
    || score >= 30
    || signals.length > 0
  );

  if (!expired && !flagged && !review) {
    return (
      <p className="mt-2 text-xs font-semibold" style={{ color: 'var(--color-success)' }}>
        {labels?.highQuality ?? 'High quality'}
      </p>
    );
  }

  const label = expired
    ? (labels?.expired ?? 'Expired posting')
    : flagged
      ? (labels?.flagged ?? 'Flagged')
      : (labels?.review ?? 'Review');
  const style = expired || flagged
    ? { background: 'var(--color-error-bg)', color: 'var(--color-error)' }
    : { background: 'var(--color-warning-bg)', color: 'var(--color-warning)' };

  const detailsList = [...reasons];
  if (detailsList.length === 0) {
    detailsList.push(
      expired
        ? (labels?.expiredFallback ?? 'Listing has passed its closing date')
        : flagged
          ? (labels?.flaggedFallback ?? 'Several quality concerns')
          : (labels?.reviewFallback ?? 'Some quality concerns'),
    );
  }

  return (
    <details className="mt-2 rounded-lg p-3 text-sm" style={style}>
      <summary className="cursor-pointer font-semibold">
        {label} — {labels?.tapToSeeWhy ?? 'tap to see why'}
      </summary>
      <ul className="mt-2 list-disc ps-5">
        {detailsList.map((r) => <li key={r}>{r}</li>)}
      </ul>
    </details>
  );
}

export function JobQualityBadge(props: ScamSignalsProps) {
  return <ScamSignals {...props} />;
}
