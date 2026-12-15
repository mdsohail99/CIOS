import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../../lib/api';
import type { CareerAdvisor } from '../../../lib/types';

export function GrowthRoadmap() {
  const { t } = useTranslation();
  const advisorQ = useQuery({ queryKey: ['career-advisor'], queryFn: () => api.getCareerAdvisor(), retry: false });
  const data: CareerAdvisor | undefined = advisorQ.data;

  if (advisorQ.isPending) {
    return <section aria-labelledby="growth-roadmap" className="card mt-6 p-5">
      <h2 id="growth-roadmap" className="text-lg font-semibold text-ink">{t('skills.careerAdvisorTitle')}</h2>
      <p role="status" className="mt-2 text-sm">{t('skills.loadingReadiness')}</p>
    </section>;
  }
  if (!data) return null;

  const score = Math.max(0, Math.min(100, data.readinessScore));
  const coveragePct = Math.round(data.coverage * 100);

  return (
    <section aria-labelledby="growth-roadmap" className="card mt-6 p-5">
      <h2 id="growth-roadmap" className="text-lg font-semibold text-ink">{t('skills.careerAdvisorHeading')}</h2>
      <p className="mt-1 text-sm text-muted">{t('skills.careerAdvisorSubtitle')}</p>

      <div className="mt-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <p className="text-sm font-semibold text-ink">{t('skills.readinessLabel')}</p>
          <p className="text-sm tabular-nums text-ink" dir="ltr">
            <span className="text-2xl font-bold">{score}</span>
            <span className="text-muted"> / 100</span>
          </p>
        </div>
        <div className="mt-2 h-2.5 w-full overflow-hidden rounded-full" role="img"
          aria-label={t('skills.readinessBarAria', { score })} style={{ background: 'var(--color-surface-muted)' }}>
          <div className="h-full rounded-full transition-all"
            style={{ width: `${score}%`, background: 'var(--color-primary)' }} />
        </div>
        <p className="mt-1 text-xs text-muted">{t('skills.demandedSkillsCovered', { pct: coveragePct })}</p>
      </div>

      <p className="mt-4 text-sm break-words">
        {data.summary.startsWith('No market skill data has been collected yet')
          ? t('skills.noMarketDataSummary')
          : data.summary}
      </p>

      {(data.matched.length > 0 || data.missing.length > 0) && (
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div>
            <h3 className="text-sm font-semibold text-ink">{t('skills.youAlreadyHave', { count: data.matched.length })}</h3>
            {data.matched.length === 0
              ? <p className="mt-1 text-sm text-muted">{t('skills.noDemandedMatched')}</p>
              : <ul className="mt-2 flex flex-wrap gap-1.5" aria-label={t('skills.matchedSkillsAria')}>
                {data.matched.map((s) => (
                  <li key={s} className="rounded-full px-2 py-0.5 text-xs"
                    style={{ background: 'var(--color-surface-muted)', color: 'var(--color-success)' }}>{s}</li>
                ))}
              </ul>}
          </div>
          <div>
            <h3 className="text-sm font-semibold text-ink">{t('skills.missingCountHeading', { count: data.missing.length })}</h3>
            {data.missing.length === 0
              ? <p className="mt-1 text-sm text-muted">{t('skills.noDemandedMissing')}</p>
              : <ul className="mt-2 flex flex-wrap gap-1.5" aria-label={t('skills.missingSkillsAria')}>
                {data.missing.map((s) => (
                  <li key={s} className="rounded-full px-2 py-0.5 text-xs"
                    style={{ background: 'var(--color-surface-muted)', color: 'var(--color-warning)' }}>{s}</li>
                ))}
              </ul>}
          </div>
        </div>
      )}

      {data.roadmap.length > 0 && (
        <div className="mt-5">
          <h3 className="text-sm font-semibold text-ink">{t('skills.whatToLearnNext')}</h3>
          <ol className="mt-2 space-y-3">
            {data.roadmap.map((step, i) => (
              <li key={step.skill} className="border-t border-subtle pt-3 first:border-t-0 first:pt-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold text-ink">{i + 1}. {step.skill}</span>
                  <span className="rounded-full px-2 py-0.5 text-xs font-semibold"
                    style={{ background: 'var(--color-surface-muted)', color: 'var(--color-text-muted)' }}>
                    {t(`skills.priority.${step.priority}`, { defaultValue: step.priority })}
                  </span>
                  {step.demandScore !== null && (
                    <span className="text-xs tabular-nums text-muted">{t('skills.demandScore', { score: Math.round(step.demandScore) })}</span>
                  )}
                  {step.lift !== null && (
                    <span className="text-xs tabular-nums text-muted">{t('skills.liftPoints', { lift: step.lift })}</span>
                  )}
                </div>
                <p className="mt-1 text-sm text-muted break-words">{step.reason}</p>
              </li>
            ))}
          </ol>
        </div>
      )}
    </section>
  );
}
