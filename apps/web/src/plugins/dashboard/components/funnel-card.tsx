import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { api } from '../../../lib/api';
import { sourceLabel } from '../../../lib/sources';
import type { Funnel } from '../../../lib/types';

/** Conversion funnel, from GET /api/v1/dashboard/funnel. The funnel is
 * cumulative on the server (an application at interview stage has passed
 * shortlisted), so the four bars can never widen. */
export function FunnelCard() {
  const { t } = useTranslation();
  const funnelQ = useQuery({ queryKey: ['dashboard-funnel'], queryFn: () => api.getFunnel(), retry: false });
  const data: Funnel | undefined = funnelQ.data;

  if (funnelQ.isPending) {
    return <section aria-labelledby="conversion-funnel" className="card p-5">
      <h2 id="conversion-funnel" className="text-base font-semibold text-ink">{t('dashboard.conversionFunnel')}</h2>
      <p role="status" className="mt-2 text-sm">{t('dashboard.loadingFunnel')}</p>
    </section>;
  }
  if (!data) return null;

  const applied = data.funnel[0]?.count ?? 0;
  const max = Math.max(...data.funnel.map((s) => s.count), 1);

  return (
    <section aria-labelledby="conversion-funnel" className="card p-5">
      <div className="flex items-center justify-between gap-2">
        <h2 id="conversion-funnel" className="text-base font-semibold text-ink">{t('dashboard.conversionFunnel')}</h2>
        <span className="text-xs text-muted">{t('dashboard.sentApplicationsOnly')}</span>
      </div>
      {applied === 0 ? (
        <p className="mt-3 text-sm text-muted">{t('dashboard.emptyFunnel')}</p>
      ) : (
        <ul className="mt-4 space-y-3" aria-label={t('dashboard.conversionFunnelStagesAria')}>
          {data.funnel.map((row) => {
            const pct = row.count === 0 ? 0 : Math.max(4, Math.round((row.count / max) * 100));
            const stageLabel = t(`dashboard.funnelStages.${row.stage.toLowerCase()}`, { defaultValue: row.stage });
            return (
              <li key={row.stage} className="flex items-center gap-3 text-sm">
                <span className="w-24 shrink-0 text-muted">{stageLabel}</span>
                <span className="h-2.5 flex-1 overflow-hidden rounded-full" role="img"
                  aria-label={t('dashboard.funnelStageAria', { stage: stageLabel, count: row.count, rate: Math.round(row.rate) })}
                  style={{ background: 'var(--color-surface-muted)' }}>
                  <span className="block h-full rounded-full transition-all"
                    style={{ width: `${pct}%`, background: 'var(--color-primary)' }} />
                </span>
                <span className="w-8 shrink-0 text-end font-semibold tabular-nums text-ink">{row.count}</span>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/** Source effectiveness + the running batch. Same query key as FunnelCard,
 * so both render from ONE request. Renders nothing when there is neither
 * per-source data nor an active batch — an empty card is noise. */
export function SourceEffectivenessCard() {
  const { t } = useTranslation();
  const funnelQ = useQuery({ queryKey: ['dashboard-funnel'], queryFn: () => api.getFunnel(), retry: false });
  const data: Funnel | undefined = funnelQ.data;
  if (!data) return null;
  if (data.sources.length === 0 && !data.activeBatch) return null;

  return (
    <div className="mt-6 grid gap-6 lg:grid-cols-2">
      <section aria-labelledby="source-effectiveness" className="card p-5">
        <h2 id="source-effectiveness" className="text-base font-semibold text-ink">{t('dashboard.sourceEffectiveness')}</h2>
        {data.sources.length === 0 ? (
          <p className="mt-3 text-sm text-muted">{t('dashboard.noPerSourceData')}</p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-start text-xs text-muted">
                  <th scope="col" className="py-1 pe-3 font-semibold">{t('dashboard.colSource')}</th>
                  <th scope="col" className="py-1 pe-3 font-semibold text-end">{t('dashboard.colApplied')}</th>
                  <th scope="col" className="py-1 pe-3 font-semibold text-end">{t('dashboard.colReplied')}</th>
                  <th scope="col" className="py-1 pe-3 font-semibold text-end">{t('dashboard.colInterviews')}</th>
                  <th scope="col" className="py-1 font-semibold text-end">{t('dashboard.colResponse')}</th>
                </tr>
              </thead>
              <tbody>
                {data.sources.map((s) => (
                  <tr key={s.source} className="border-t border-subtle">
                    <th scope="row" className="py-2 pe-3 text-start font-semibold text-ink break-words">{sourceLabel(s.source)}</th>
                    <td className="py-2 pe-3 text-end tabular-nums">{s.applied}</td>
                    <td className="py-2 pe-3 text-end tabular-nums">{s.responded}</td>
                    <td className="py-2 pe-3 text-end tabular-nums">{s.interviews}</td>
                    <td className="py-2 text-end tabular-nums">{Math.round(s.responseRate)}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {data.activeBatch && (
        <section aria-labelledby="active-batch" className="card p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="active-batch" className="text-base font-semibold text-ink">{t('dashboard.activeBatch')}</h2>
            <span className="text-xs font-semibold text-muted">{t('dashboard.batchModeSuffix', { status: data.activeBatch.status, mode: data.activeBatch.mode })}</span>
          </div>
          <p className="mt-2 text-sm">
            {t('dashboard.batchProcessed', { completed: data.activeBatch.counts.completed ?? 0, total: data.activeBatch.counts.total ?? 0 })}
            {typeof data.activeBatch.counts.applied === 'number' ? ` · ${t('dashboard.batchAppliedCount', { count: data.activeBatch.counts.applied })}` : ''}
            {typeof data.activeBatch.counts.readyToSubmit === 'number' ? ` · ${t('dashboard.batchReadyToSubmitCount', { count: data.activeBatch.counts.readyToSubmit })}` : ''}
          </p>
          <Link to="/applications" className="btn-soft mt-3 inline-block">{t('dashboard.openBatchPanel')}</Link>
        </section>
      )}
    </div>
  );
}

