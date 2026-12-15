import type { TFunction } from 'i18next';
import type { MatchScoreLabels, ScamSignalsLabels } from '@cios/design-system';
import type { ScamSignal } from '@cios/shared-types';

const SCAM_SIGNAL_KEYS: ScamSignal[] = [
  'no-company-info',
  'pay-to-apply',
  'vague-description',
  'duplicate-posting',
  'suspicious-contact',
  'unrealistic-salary',
  'missing-location',
  'expired-posting',
  'repost-spam',
  'ghost-job',
  'boilerplate-description',
  'visa-mismatch',
];

export function buildMatchScoreLabels(t: TFunction, score: number | null): MatchScoreLabels {
  const strong = t('jobs.matchBands.strong');
  const good = t('jobs.matchBands.good');
  const fair = t('jobs.matchBands.fair');
  const low = t('jobs.matchBands.low');
  const band = score == null ? '' : score >= 80 ? strong : score >= 60 ? good : score >= 40 ? fair : low;
  return {
    strong,
    good,
    fair,
    low,
    noScore: t('jobs.noScoreYet'),
    ariaLabel: score == null ? undefined : t('jobs.matchScoreAria', { score, band }),
  };
}

export function formatJobTypeLabel(t: TFunction, jobType?: string | null): string {
  const cleaned = jobType?.trim();
  if (!cleaned) return '';
  return t(`jobs.jobTypeValues.${cleaned}`, { defaultValue: cleaned });
}

export function buildScamSignalsLabels(t: TFunction): ScamSignalsLabels {
  const signals: Partial<Record<ScamSignal, string>> = {};
  for (const key of SCAM_SIGNAL_KEYS) {
    signals[key] = t(`jobs.scamSignalNames.${key}`);
  }
  return {
    verifiedLegitimate: t('jobs.quality.verifiedLegitimate'),
    highQuality: t('jobs.quality.highQuality'),
    expired: t('jobs.quality.expired'),
    flagged: t('jobs.quality.flagged'),
    review: t('jobs.quality.review'),
    tapToSeeWhy: t('jobs.quality.tapToSeeWhy'),
    expiredFallback: t('jobs.quality.expiredFallback'),
    flaggedFallback: t('jobs.quality.flaggedFallback'),
    reviewFallback: t('jobs.quality.reviewFallback'),
    signals,
  };
}
