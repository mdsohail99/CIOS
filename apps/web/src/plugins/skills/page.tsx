import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../lib/api';
import { safeHttpUrl } from '../../lib/safe-url';
import { BackendOffline, EmptyState } from '@cios/design-system';
import { GrowthRoadmap } from './components/growth-roadmap';

// Inline SVG check icon (same stroke pattern as app-shell ICONS) for the
// Matched list — a text glyph must not stand in as a status icon.
function CheckIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M20 6 9 17l-5-5" />
    </svg>
  );
}

export function SkillsPage() {
  const { t } = useTranslation();
  const [pickedJobId, setJobId] = useState('');
  const jobs = useQuery({ queryKey: ['jobs', 'skills-picker'], queryFn: () => api.searchJobs({ limit: 100 }), retry: false });
  // The page never loads empty: pre-select the top-match job (highest
  // match score; first in the list on a tie) as soon as jobs arrive.
  const topJobId = useMemo(() => {
    const items = jobs.data?.items ?? [];
    if (items.length === 0) return '';
    return items.reduce((best, j) => ((j.matchScore ?? -1) > (best.matchScore ?? -1) ? j : best), items[0]).id;
  }, [jobs.data]);
  const jobId = pickedJobId || topJobId;

  const gap = useQuery({ queryKey: ['skills-gap', jobId], queryFn: () => api.getSkillsGap(jobId || undefined), retry: false, enabled: jobId !== '' });
  const offline = gap.isError && gap.error instanceof ApiError && gap.error.code === 'BACKEND_UNAVAILABLE';
  const data = gap.data;
  // Learning paths: live provider state + courses for this job's missing
  // skills. Courses appear only when a connected provider returns them.
  const queryClient = useQueryClient();
  const providersQ = useQuery({ queryKey: ['learning-providers'], queryFn: () => api.listLearningProviders(), retry: false });
  const pathsQ = useQuery({ queryKey: ['learning-paths', jobId], queryFn: () => api.getLearningPaths(jobId || undefined), retry: false, enabled: jobId !== '' });
  const toggleProvider = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => api.toggleLearningProvider(id, enabled),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['learning-providers'] });
      void queryClient.invalidateQueries({ queryKey: ['learning-paths'] });
    },
  });
  const providers = providersQ.data ?? [];
  const paths = pathsQ.data;
  const liveJobs = jobs.data?.items ?? [];
  const selectedJob = liveJobs.find((j) => j.id === jobId) ?? null;
  // Real demand counts: how many of the jobs actually list each
  // skill in their requirements. The backend only returns a 0–100
  // demand score with no posting count, so the count is computed here
  // from the job list instead of displaying the opaque score.
  const demandCount = (skill: string): number =>
    liveJobs.filter((j) => j.requiredSkills.some((s) => s.toLowerCase() === skill.toLowerCase())).length;

  return (
    <div>
      <h1 className="text-2xl font-bold text-ink">{t('skills.title')}</h1>
      <p className="mt-1 text-sm text-muted">{t('skills.subtitle')}</p>
      <div className="mt-6 flex flex-wrap items-end gap-2">
        <div>
          <label htmlFor="gap-job" className="mb-1.5 block text-sm font-semibold text-ink">{t('skills.jobLabel')}</label>
          <select id="gap-job" className="input max-w-md" value={jobId} onChange={(e) => setJobId(e.target.value)}>
            <option value="">{t('skills.chooseJobOption')}</option>
            {liveJobs.map((j) => (
              <option key={j.id} value={j.id}>{j.title} — {j.company}{j.matchScore != null ? ` (${t('skills.matchScoreOption', { score: j.matchScore })})` : ''}</option>
            ))}
          </select>
        </div>
        <button type="button" className="btn-primary" onClick={() => void gap.refetch()} disabled={jobId === ''}>{t('skills.refreshGap')}</button>
      </div>
      {selectedJob && (
        <p className="mt-2 text-sm text-muted">
          {t('skills.showingTopMatch', {
            title: selectedJob.title,
            company: selectedJob.company,
            matchSuffix: selectedJob.matchScore != null ? ` (${t('skills.matchScoreOption', { score: selectedJob.matchScore })})` : '',
          })}
        </p>
      )}
      {jobId === '' ? (
        <div className="mt-6">
          {jobs.isPending ? <p role="status">{t('skills.loadingJobs')}</p>
            : <EmptyState title={t('skills.noJobsTitle')} body={t('skills.noJobsBody')} action={<Link to="/jobs" className="btn-primary">{t('dashboard.browseJobs')}</Link>} />}
        </div>
      ) : offline ? <div className="mt-6"><BackendOffline onRetry={() => void gap.refetch()} /></div>
        : gap.isPending ? <p role="status" className="mt-6">{t('skills.loadingSkills')}</p>
        : !data ? <div className="mt-6"><EmptyState title={t('skills.noSkillsTitle')} body={t('skills.noSkillsBody')} action={<Link to="/resume" className="btn-primary">{t('skills.editMasterResume')}</Link>} /></div>
        : (
        <div className="mt-6 grid gap-6 lg:grid-cols-3">
          <section className="card p-5" aria-labelledby="matched"><h2 id="matched" className="text-lg font-semibold text-ink">{t('skills.matched')}</h2>
            <ul className="mt-2 space-y-1 text-sm">{data.matched.length > 0 ? data.matched.map((s) => <li key={s} className="flex items-center gap-1.5"><CheckIcon />{s}</li>) : <li>{t('skills.noneYet')}</li>}</ul></section>
          <section className="card p-5" aria-labelledby="missing"><h2 id="missing" className="text-lg font-semibold text-ink">{t('skills.missing')}</h2>
            <ul className="mt-2 space-y-2 text-sm">{data.missing.map((s) => <li key={s}>{s}</li>)}</ul>
            {data.missing.length === 0 && <p className="mt-2 text-sm">{t('skills.nothingMissing')}</p>}</section>
          <section className="card p-5" aria-labelledby="weak"><h2 id="weak" className="text-lg font-semibold text-ink">{t('skills.weak')}</h2>
            <ul className="mt-2 space-y-1 text-sm">{data.weak.length > 0 ? data.weak.map((s) => <li key={s}>{s}</li>) : <li>{t('skills.noneYet')}</li>}</ul></section>
        </div>)}
      {data && data.missing.length > 0 && (
        <section className="card mt-6 p-5" aria-labelledby="demand"><h2 id="demand" className="text-lg font-semibold text-ink">{t('skills.marketDemand')}</h2>
          <p className="mt-1 text-sm text-muted">{t('skills.marketDemandCount', { count: liveJobs.length })}</p>
          <ul className="mt-3 space-y-2">{data.missing.map((skill) => {
            const count = demandCount(skill);
            const pct = liveJobs.length > 0 ? Math.round((count / liveJobs.length) * 100) : 0;
            return (
              <li key={skill} className="flex items-center gap-3 text-sm"><span className="w-40 font-semibold">{skill}</span>
                <span className="h-3 flex-1 rounded bg-surface-muted" role="img" aria-label={t('skills.demandBarAria', { skill, count, total: liveJobs.length })}>
                  <span className="block h-3 rounded" style={{ width: `${pct}%`, background: 'var(--color-accent)' }} /></span>
                <span>{t('skills.jobCountOfTotal', { count, total: liveJobs.length })}</span></li>);
          })}
          </ul></section>)}
      <section className="card mt-6 p-5" aria-labelledby="paths"><h2 id="paths" className="text-lg font-semibold text-ink">{t('skills.learningPaths')}</h2>
        {/* Live state, never a guess: courses are shown only when a
            connected provider actually returned them, with the lift
            computed from this job's real skills gap and explained in
            plain words. With no provider connected, the honest empty
            state and a Connect action stay. */}
        {providersQ.isPending ? <p role="status" className="mt-1 text-sm">{t('skills.loadingProviders')}</p>
          : providers.length === 0 ? <p className="mt-1 text-sm">{t('skills.noProviders')}</p>
          : (
          <ul className="mt-3 space-y-2">
            {providers.map((p) => (
              <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 text-sm">
                <span>
                  <strong>{t(`skills.providerNames.${p.id}`, { defaultValue: p.name })}</strong>
                  {' — '}
                  {t(`skills.providerAuthDescriptions.${p.id}`, { defaultValue: p.authDescription })}
                  {' '}
                  {p.enabled ? `· ${t('common.connected')}` : `· ${t('common.notConnected')}`}
                </span>
                {p.enabled ? (
                  <button type="button" className="btn-secondary" disabled={toggleProvider.isPending}
                    onClick={() => toggleProvider.mutate({ id: p.id, enabled: false })}>{t('common.disconnect')}</button>
                ) : p.requiresKey ? (
                  <span className="text-muted">{t('skills.needsApiKey')}</span>
                ) : (
                  <button type="button" className="btn-primary" disabled={toggleProvider.isPending}
                    onClick={() => toggleProvider.mutate({ id: p.id, enabled: true })}>{t('skills.connectProvider')}</button>
                )}
              </li>
            ))}
          </ul>)}
        {toggleProvider.isError && <p role="alert" className="mt-2 text-sm text-error">{t('skills.toggleProviderError')}</p>}
        {jobId === '' ? <p className="mt-3 text-sm text-muted">{t('skills.pickJobForCourses')}</p>
          : pathsQ.isPending ? <p role="status" className="mt-3 text-sm">{t('skills.loadingCourses')}</p>
          : paths && paths.missing.length === 0 ? (
            <p className="mt-3 text-sm">
              {paths.note
                ? (paths.note.startsWith('No learning provider is connected yet')
                    ? t('skills.noLearningProviderNote')
                    : paths.note)
                : t('skills.nothingMissingCourses')}
            </p>
          )
          : paths ? (
          <div className="mt-4 space-y-4">
            {paths.note && (
              <p className="text-sm text-muted">
                {paths.note.startsWith('No learning provider is connected yet')
                  ? t('skills.noLearningProviderNote')
                  : paths.note}
              </p>
            )}
            {paths.missing.map((entry) => (
              <div key={entry.skill}>
                <h3 className="text-sm font-semibold text-ink">{entry.skill}</h3>
                <p className="text-sm text-muted">{entry.liftExplanation}</p>
                {entry.courses.length > 0 ? (
                  <ul className="mt-2 space-y-2 text-sm">
                    {entry.courses.map((c) => {
                      const courseHref = safeHttpUrl(c.url);
                      return (
                        <li key={`${c.providerId}-${c.title}`}>
                          {courseHref ? (
                            <a href={courseHref} target="_blank" rel="noopener noreferrer" className="font-semibold underline">{c.title}</a>
                          ) : (
                            <span className="font-semibold">{c.title}</span>
                          )}
                          <span className="text-muted"> — {c.provider} · {c.costLabel} · {c.durationLabel}</span>
                          {c.expectedLiftPoints != null && (
                            <span className="text-muted"> · {c.expectedLiftPoints === 0 ? t('skills.noLiftAlreadyMatched') : t('skills.aboutLiftPoints', { points: c.expectedLiftPoints })}</span>)}
                        </li>
                      );
                    })}
                  </ul>
                ) : <p className="mt-1 text-sm text-muted">{t('skills.noCourseForSkill')}</p>}
              </div>
            ))}
          </div>) : null}
      </section>
      <section className="card mt-6 p-5" aria-labelledby="salary"><h2 id="salary" className="text-lg font-semibold text-ink">{t('skills.salaryInsights')}</h2>
        <p className="mt-1 text-sm">{t('skills.salaryInsightsBody')}</p>
        <Link to="/jobs" className="btn-primary mt-3 inline-block">{t('skills.findJobs')}</Link></section>
      {/* Section 4.2: the career advisor lives inside /skills — no new page. */}
      <GrowthRoadmap />
    </div>
  );
}
