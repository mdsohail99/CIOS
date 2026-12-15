import { useEffect, useMemo, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../lib/api';
import { DEV_JOBS, USE_DEV_DATA } from '../../lib/dev-data';
import { disabledSources, filterSourceOptions, formatList, sourceLabel } from '../../lib/sources';
import { JobCard } from './components/job-card';
import { BatchPanel } from '../applications/components/batch-panel';
import type { ApplyStrategyLabel, DiscoverJobsInput, Job, JobType } from '../../lib/types';
import { BackendOffline, EmptyState, postedDaysAgo } from '@cios/design-system';

export function JobsPage() {
  const { t } = useTranslation();
  // A saved search can link here with its filters in the URL
  // (?kw=&loc=&jt=…) — the Dashboard digest "Run this search" link uses
  // this, so the link runs the search instead of opening blank filters.
  // Direct visits with no params behave exactly as before.
  const initialParams = new URLSearchParams(typeof window === 'undefined' ? '' : window.location.search);
  const param = (k: string) => initialParams.get(k) ?? '';
  const [keyword, setKeyword] = useState(param('kw'));
  const [location, setLocation] = useState(param('loc'));
  const [radiusKm, setRadiusKm] = useState(param('radius'));
  const [jobType, setJobType] = useState<JobType | ''>(param('jt') as JobType | '');
  const [industry, setIndustry] = useState(param('ind'));
  const [company, setCompany] = useState(param('co'));
  const [remote, setRemote] = useState(param('remote') === 'true');
  const [onlySaved, setOnlySaved] = useState(param('saved') === 'true');
  const [onlyDisclosed, setOnlyDisclosed] = useState(param('disclosed') === 'true');
  const [salaryMin, setSalaryMin] = useState(param('salMin'));
  const [postedAfter, setPostedAfter] = useState(param('postedAfter'));
  const [minMatch, setMinMatch] = useState(param('minMatch'));
  const [source, setSource] = useState(param('src'));
  const [language, setLanguage] = useState(param('lang'));
  const [showMoreFilters, setShowMoreFilters] = useState(false);
  const [dismissedIds, setDismissedIds] = useState<Set<string>>(new Set());
  const qc = useQueryClient();
  const [savedSearchName, setSavedSearchName] = useState('');
  const [savedMsg, setSavedMsg] = useState('');
  const [discoverMsg, setDiscoverMsg] = useState('');
  const [discoverErr, setDiscoverErr] = useState('');
  const [discoverSeconds, setDiscoverSeconds] = useState(0);
  // Batch applying: tick jobs, then open the batch flow for exactly those jobs.
  const [selectedJobIds, setSelectedJobIds] = useState<Set<string>>(new Set());
  const [batchOpen, setBatchOpen] = useState(false);
  const [batchMsg, setBatchMsg] = useState('');

  // Profile rules (salary disclosed / salary floor / minimum match from
  // Settings) are enforced server-side by default; the filters below can
  // only narrow them, never widen them.
  // Jobs list page size comes from the jobs plugin config
  // (GET /api/v1/plugins/jobs/config → resultsPerPage; manifest default
  // 20, range 1–100). The 20 below is only the fallback literal, used
  // when the config call errors, is offline, or returns no value.
  const configQ = useQuery({
    queryKey: ['plugin-config', 'jobs'],
    queryFn: () => api.getPluginConfig('jobs'),
    retry: false, staleTime: 5 * 60 * 1000,
  });
  const resultsPerPage = (() => {
    const v = configQ.data?.config?.resultsPerPage;
    return typeof v === 'number' && Number.isFinite(v) ? Math.min(100, Math.max(1, Math.floor(v))) : 20;
  })();

  const filters = useMemo(() => ({
    query: keyword || undefined, location: location || undefined,
    radiusKm: radiusKm ? Number(radiusKm) : undefined,
    jobType: jobType || undefined, industry: industry || undefined,
    company: company || undefined, remote: remote || undefined,
    saved: onlySaved || undefined,
    onlyDisclosed: onlyDisclosed || undefined,
    salaryMin: salaryMin ? Number(salaryMin) : undefined,
    postedAfter: postedAfter || undefined,
    minMatch: minMatch ? Number(minMatch) : undefined,
    source: source || undefined, language: language || undefined, limit: resultsPerPage,
  }), [keyword, location, radiusKm, jobType, industry, company, remote, onlySaved, onlyDisclosed, salaryMin, postedAfter, minMatch, source, language, resultsPerPage]);

  // The user's currency (for the salary filter label) and locale (for
  // salary/date formatting). Optional-chained like the Job Search status query so
  // pages/tests that mock a partial api object still render — the label
  // then shows no currency until settings load.
  const settingsQ = useQuery({
    queryKey: ['settings'],
    queryFn: () => api.getSettings?.() ?? Promise.resolve(null),
    retry: false, staleTime: 5 * 60 * 1000,
  });
  const userCurrency = settingsQ.data?.currency;
  const userLocale = settingsQ.data?.locale ?? undefined;

  // Live source list for the Source filter: the Job Search status endpoint
  // reports which sources actually supplied jobs. The call is optional-
  // chained so pages/tests that mock a partial api object still render
  // (options then fall back to the sources of the loaded jobs).
  // No maximum-salary filter: filtering by a maximum filters OUT jobs
  // above it, the opposite of what users expect — salary is a minimum only.
  const searchStatusQ = useQuery({
    queryKey: ['search-status'],
    queryFn: () => api.getSearchStatus?.() ?? Promise.resolve(null),
    retry: false, staleTime: 5 * 60 * 1000,
  });

  // Cursor pagination: each page is fetched with the previous page's
  // nextCursor, and pages accumulate — Load more never re-fetches page 1.
  const q = useInfiniteQuery({
    queryKey: ['jobs', filters],
    queryFn: ({ pageParam }: { pageParam?: string }) => api.searchJobs({ ...filters, cursor: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => (last.pagination.hasMore ? last.pagination.nextCursor ?? undefined : undefined),
    retry: false,
  });
  const saveMutation = useMutation({
    mutationFn: (jobId: string) => api.toggleSaveJob(jobId),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ['jobs'] });
      void qc.invalidateQueries({ queryKey: ['job', r.jobId] });
      void qc.invalidateQueries({ queryKey: ['dashboard-stats'] });
    },
  });
  const saveSearch = useMutation({
    mutationFn: () => api.addSavedSearch({ name: savedSearchName, query: filters as unknown as Record<string, unknown>, digestEnabled: true }),
    onSuccess: () => { setSavedMsg(t('jobs.savedSearchCreated')); setSavedSearchName(''); },
    onError: (e) => setSavedMsg(e instanceof ApiError ? e.message : t('jobs.savedSearchFailed')),
  });
  const discoverMutation = useMutation({
    mutationFn: () => {
      const payload: DiscoverJobsInput = {};
      if (keyword.trim()) payload.query = keyword.trim();
      if (location.trim()) payload.location = location.trim();
      if (source.trim()) payload.source = source.trim();
      if (remote) payload.remoteOnly = true;
      return api.discoverJobs(payload);
    },
    onMutate: () => { setDiscoverMsg(''); setDiscoverErr(''); setDiscoverSeconds(0); },
    onSuccess: (res) => {
      setDiscoverMsg(res.message);
      void qc.invalidateQueries({ queryKey: ['jobs'] });
      void qc.invalidateQueries({ queryKey: ['sources'] });
      void qc.invalidateQueries({ queryKey: ['search-status'] });
    },
    onError: (e) => {
      setDiscoverErr(e instanceof ApiError ? e.message : t('jobs.discoverFailed'));
    },
  });

  useEffect(() => {
    if (!discoverMutation.isPending) return undefined;
    const started = Date.now();
    const timer = setInterval(() => setDiscoverSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(timer);
  }, [discoverMutation.isPending]);

  const allJobs = useMemo(() => {
    const pages = q.data?.pages ?? [];
    const jobs = pages.flatMap((p) => p.items);
    const devJobs = USE_DEV_DATA && pages.length === 0 ? DEV_JOBS : [];
    return jobs.length > 0 || pages.length > 0 ? jobs : devJobs;
  }, [q.data]);
  const offline = q.isError && q.error instanceof ApiError && q.error.code === 'BACKEND_UNAVAILABLE' && !USE_DEV_DATA;
  // The count is the API total across all pages, not the rendered page size.
  const total = q.data?.pages[0]?.total ?? allJobs.length;
  // Honest note when the salary filter left out listings it could not
  // price (no live exchange rate, or a currency with no published
  // rate) — shown under the count, never silently dropped.
  const salaryNote = q.data?.pages[0]?.salaryNote ?? null;
  const visibleJobs = useMemo(
    () => allJobs.filter((j) => !dismissedIds.has(j.id)),
    [allJobs, dismissedIds],
  );
  const olderJobs = visibleJobs.filter((j) => (postedDaysAgo(j.postedAt) ?? 0) > 30);
  const recentJobs = visibleJobs.filter((j) => (postedDaysAgo(j.postedAt) ?? 0) <= 30);
  // Sources that actually supply jobs (live status first, loaded jobs as
  // fallback). Disabled sources never appear as options.
  const sourceOptions = useMemo(
    () => filterSourceOptions(searchStatusQ.data?.sources ?? null, allJobs.map((j) => j.source), source),
    [searchStatusQ.data, allJobs, source],
  );
  const disabledSourceNames = useMemo(
    () => disabledSources(searchStatusQ.data?.sources ?? null).map(sourceLabel),
    [searchStatusQ.data],
  );

  function setOnlySavedAndUrl(next: boolean) {
    setOnlySaved(next);
    if (typeof window === 'undefined') return;
    const url = new URL(window.location.href);
    if (next) url.searchParams.set('saved', 'true');
    else url.searchParams.delete('saved');
    window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`);
  }

  function clearFilters() {
    setKeyword(''); setLocation(''); setRadiusKm(''); setJobType(''); setIndustry('');
    setCompany(''); setRemote(false); setOnlySavedAndUrl(false); setOnlyDisclosed(false); setSalaryMin('');
    setPostedAfter(''); setMinMatch(''); setSource(''); setLanguage('');
  }

  function toggleSelected(jobId: string, selected: boolean) {
    setSelectedJobIds((prev) => {
      const next = new Set(prev);
      if (selected) next.add(jobId); else next.delete(jobId);
      return next;
    });
  }

  function strategyPillStyle(label: ApplyStrategyLabel) {
    if (label === 'apply-now') {
      return {
        background: 'var(--color-success-bg)',
        color: 'var(--color-success)',
        borderColor: 'var(--color-success)',
      };
    }
    if (label === 'hold') {
      return {
        background: 'var(--color-warning-bg)',
        color: 'var(--color-warning)',
        borderColor: 'var(--color-warning)',
      };
    }
    return {
      background: 'var(--color-error-bg)',
      color: 'var(--color-error)',
      borderColor: 'var(--color-error)',
    };
  }

  function dismissJob(job: Job) {
    setDismissedIds((prev) => new Set(prev).add(job.id));
    setSelectedJobIds((prev) => {
      if (!prev.has(job.id)) return prev;
      const next = new Set(prev);
      next.delete(job.id);
      return next;
    });
  }

  // The checkbox picks listings for a batch; the card keeps its own single-job actions.
  const renderJob = (j: Job) => (
    <div key={j.id} className="flex items-start gap-2">
      <input
        type="checkbox" className="mt-6 h-5 w-5 shrink-0"
        aria-label={t('jobs.selectForBatchAria', { title: j.title })}
        checked={selectedJobIds.has(j.id)}
        onChange={(e) => toggleSelected(j.id, e.target.checked)}
      />
      <div className="min-w-0 flex-1">
        {j.strategy && (
          <div className="mb-1.5 flex items-center gap-2">
            <span
              data-testid="job-strategy-pill"
              title={j.strategy.reason}
              aria-label={`${t(`jobStrategy.${j.strategy.label}`)}: ${j.strategy.reason}`}
              className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold"
              style={strategyPillStyle(j.strategy.label)}
            >
              {t(`jobStrategy.${j.strategy.label}`)}
            </span>
          </div>
        )}
        <JobCard
          job={j}
          locale={userLocale}
          saved={Boolean(j.saved)}
          onToggleSave={(job) => saveMutation.mutate(job.id)}
          onDismiss={dismissJob}
        />
      </div>
    </div>
  );

  return (
    <div>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-ink">{t('jobs.title')}</h1>
          <p className="mt-1 text-sm text-muted">{t('jobs.subtitle')}</p>
        </div>
        <button
          type="button"
          className="btn-primary inline-flex shrink-0 items-center gap-2"
          aria-busy={discoverMutation.isPending || undefined}
          disabled={discoverMutation.isPending}
          onClick={() => discoverMutation.mutate()}
        >
          {discoverMutation.isPending && <span aria-hidden="true" className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent" />}
          {discoverMutation.isPending ? t('jobs.findingJobs') : t('jobs.findNewJobs')}
        </button>
      </div>
      {discoverMutation.isPending && (
        <p role="status" aria-live="polite" className="mt-2 text-xs text-muted">
          {t('jobs.findingJobsElapsed', { seconds: discoverSeconds })}
        </p>
      )}
      {discoverMsg && (
        <p role="status" className="mt-3 rounded-lg border border-border px-3.5 py-2.5 text-sm font-medium text-ink" style={{ background: 'var(--color-primary-subtle)' }}>
          {discoverMsg}
        </p>
      )}
      {discoverErr && (
        <p role="alert" className="mt-3 rounded-lg border border-border px-3.5 py-2.5 text-sm font-medium" style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}>
          {discoverErr}
        </p>
      )}
      {dismissedIds.size > 0 && (
        <div
          role="status"
          className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border px-3.5 py-2 text-xs text-muted"
          style={{ background: 'var(--color-surface-muted)' }}
        >
          <span>{t('jobs.dismissedSummary', { count: dismissedIds.size })}</span>
          <button type="button" className="btn-ghost px-2 py-1 text-xs font-semibold text-primary" onClick={() => setDismissedIds(new Set())}>
            {t('jobs.undoDismiss')}
          </button>
        </div>
      )}
      <form className="card mt-6 p-4" role="search" aria-label={t('jobs.searchJobsAria')}
        onSubmit={(e) => { e.preventDefault(); void q.refetch(); }}>
        <div className="grid gap-3 md:grid-cols-3">
          <div><label htmlFor="kw" className="text-sm font-semibold text-ink">{t('jobs.keywordLabel')}</label><input id="kw" className="input mt-1" value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder={t('jobs.keywordPlaceholder')} /></div>
          <div><label htmlFor="loc" className="text-sm font-semibold text-ink">{t('jobs.locationLabel')}</label><input id="loc" className="input mt-1" value={location} onChange={(e) => setLocation(e.target.value)} placeholder={t('jobs.locationInputPlaceholder')} /></div>
          <div><label htmlFor="mm" className="text-sm font-semibold text-ink">{t('jobs.minMatchLabel')}</label><input id="mm" className="input mt-1" type="number" min={0} max={100} placeholder="e.g. 70" value={minMatch} onChange={(e) => setMinMatch(e.target.value)} /></div>
          <div className="flex flex-wrap items-end gap-4">
            <label className="flex min-h-touch items-center gap-2 text-sm font-semibold text-ink"><input type="checkbox" checked={remote} onChange={(e) => setRemote(e.target.checked)} className="h-5 w-5" /> {t('jobs.remoteOnly')}</label>
            <label className="flex min-h-touch items-center gap-2 text-sm font-semibold text-ink"><input type="checkbox" checked={onlySaved} onChange={(e) => setOnlySavedAndUrl(e.target.checked)} className="h-5 w-5" /> {t('jobs.savedOnly')}</label>
          </div>
        </div>
        {showMoreFilters && (
          <div id="more-filters" className="mt-4 grid gap-3 border-t border-border pt-4 md:grid-cols-3">
            <div><label htmlFor="radius" className="text-sm font-semibold text-ink">{t('jobs.radiusLabel')}</label><input id="radius" className="input mt-1" type="number" min={0} value={radiusKm} onChange={(e) => setRadiusKm(e.target.value)} placeholder={t('jobs.radiusPlaceholder')} /><p className="mt-1 text-xs text-muted">{t('jobs.radiusHint')}</p></div>
            <div><label htmlFor="ind" className="text-sm font-semibold text-ink">{t('jobs.industryLabel')}</label><input id="ind" className="input mt-1" value={industry} onChange={(e) => setIndustry(e.target.value)} placeholder={t('jobs.industryPlaceholder')} /></div>
            <div><label htmlFor="co" className="text-sm font-semibold text-ink">{t('jobs.companyLabel')}</label><input id="co" className="input mt-1" value={company} onChange={(e) => setCompany(e.target.value)} placeholder={t('jobs.companyPlaceholder')} /></div>
            <div><label htmlFor="jt" className="text-sm font-semibold text-ink">{t('jobs.jobTypeLabel')}</label>
              <select id="jt" className="input mt-1" value={jobType} onChange={(e) => setJobType(e.target.value as JobType | '')}>
                <option value="">{t('jobs.anyType')}</option>
                <option value="full-time">{t('jobs.jobTypeOptions.full-time')}</option>
                <option value="part-time">{t('jobs.jobTypeOptions.part-time')}</option>
                <option value="contract">{t('jobs.jobTypeOptions.contract')}</option>
                <option value="casual">{t('jobs.jobTypeOptions.casual')}</option>
                <option value="internship">{t('jobs.jobTypeOptions.internship')}</option>
              </select></div>
            <div><label htmlFor="src" className="text-sm font-semibold text-ink">{t('jobs.sourceLabel')}</label>
              <select id="src" className="input mt-1" value={source} onChange={(e) => setSource(e.target.value)}>
                <option value="">{t('jobs.allSources')}</option>
                {sourceOptions.map((s) => <option key={s} value={s}>{sourceLabel(s)}</option>)}
              </select>
              <p className="mt-1 text-xs text-muted">{t('jobs.sourceFilterHint')}
                {disabledSourceNames.length > 0 && <> {t(disabledSourceNames.length === 1 ? 'jobs.disabledSourceNoteSingle' : 'jobs.disabledSourceNotePlural', { names: formatList(disabledSourceNames) })}</>}
                {searchStatusQ.isError && <> {t('jobs.sourceListLoadError')}</>}
              </p></div>
            <div><label htmlFor="sal" className="text-sm font-semibold text-ink">{userCurrency ? t('jobs.minSalaryWithCurrencyLabel', { currency: userCurrency }) : t('jobs.minSalaryLabel')}</label><input id="sal" className="input mt-1" type="number" min={0} placeholder="e.g. 90000" value={salaryMin} onChange={(e) => setSalaryMin(e.target.value)} /><p className="mt-1 text-xs text-muted">{t('jobs.minSalaryHint')}</p></div>
            <div><label htmlFor="posted" className="text-sm font-semibold text-ink">{t('jobs.postedAfterLabel')}</label><input id="posted" className="input mt-1" type="date" value={postedAfter} onChange={(e) => setPostedAfter(e.target.value)} /></div>
            <div><label htmlFor="lang" className="text-sm font-semibold text-ink">{t('jobs.languageLabel')}</label>
              <select id="lang" aria-label={t('jobs.languageLabel')} className="input mt-1" value={language} onChange={(e) => setLanguage(e.target.value)}>
                <option value="">{t('jobs.allLanguages')}</option>
                <option value="en">{t('jobs.languages.en')}</option>
                <option value="de">{t('jobs.languages.de')}</option>
                <option value="fr">{t('jobs.languages.fr')}</option>
                <option value="es">{t('jobs.languages.es')}</option>
                <option value="ar">{t('jobs.languages.ar')}</option>
              </select>
            </div>
            <div className="flex items-center pt-2 md:pt-6">
              <label className="flex min-h-touch items-center gap-2 text-sm font-semibold text-ink"><input type="checkbox" checked={onlyDisclosed} onChange={(e) => setOnlyDisclosed(e.target.checked)} className="h-5 w-5" /> {t('jobs.salaryDisclosedOnly')}</label>
            </div>
          </div>
        )}
        <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-border pt-3">
          <button type="submit" className="btn-primary">{t('jobs.searchJobsButton')}</button>
          <button type="button" className="btn-secondary" onClick={clearFilters}>{t('jobs.clearFilters')}</button>
          <button type="button" className="btn-secondary" aria-expanded={showMoreFilters} aria-controls="more-filters" onClick={() => setShowMoreFilters((v) => !v)}>
            {showMoreFilters ? t('jobs.lessFilters') : t('jobs.moreFilters')}
          </button>
        </div>
      </form>
      <div className="mt-4 flex flex-wrap items-center gap-2">
        <label htmlFor="ss-name" className="sr-only">{t('jobs.savedSearchNameLabel')}</label>
        <input id="ss-name" className="input max-w-xs" value={savedSearchName} onChange={(e) => setSavedSearchName(e.target.value)} placeholder={t('jobs.savedSearchPlaceholder')} />
        <button type="button" className="btn-secondary" disabled={!savedSearchName.trim()} onClick={() => saveSearch.mutate()}>{t('jobs.saveSearch')}</button>
        {!savedSearchName.trim() && <span className="text-xs text-muted">{t('jobs.enterSearchNameHint')}</span>}
        {savedMsg && <p role="status" className="text-sm">{savedMsg}</p>}
      </div>
      {/* Pins above the fixed mobile bottom nav; desktop pins to the top. */}
      {selectedJobIds.size > 0 && (
        <div className="card sticky bottom-20 z-30 mt-4 flex flex-wrap items-center gap-2 p-3 lg:bottom-auto lg:top-14" role="region" aria-label={t('jobs.batchApplyBarAria')}>
          <p role="status" className="text-sm font-semibold text-ink">
            {selectedJobIds.size === 1
              ? t('jobs.selectedJobsSingle', { count: selectedJobIds.size })
              : t('jobs.selectedJobsPlural', { count: selectedJobIds.size })}
          </p>
          <button type="button" className="btn-primary" onClick={() => setBatchOpen(true)}>{t('jobs.startBatch')}</button>
          <button type="button" className="btn-secondary" onClick={() => setSelectedJobIds(new Set())}>{t('jobs.clearSelection')}</button>
        </div>
      )}
      {batchMsg && <p role="status" className="mt-3 text-sm font-semibold text-ink">{batchMsg}</p>}
      {batchOpen && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto p-4" style={{ background: 'var(--color-overlay)' }}>
          <div role="dialog" aria-modal="true" aria-labelledby="batch-dialog-title" className="card my-4 w-full max-w-2xl p-5">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <h2 id="batch-dialog-title" className="text-lg font-bold text-ink">
                {selectedJobIds.size === 1
                  ? t('jobs.applyToSelectedSingle', { count: selectedJobIds.size })
                  : t('jobs.applyToSelectedPlural', { count: selectedJobIds.size })}
              </h2>
              <button type="button" className="btn-ghost" onClick={() => setBatchOpen(false)}>{t('common.close')}</button>
            </div>
            <BatchPanel
              jobIds={[...selectedJobIds]}
              onStarted={(created) => {
                setBatchMsg(t('jobs.batchStarted', { count: created.counts.total }));
                setBatchOpen(false);
                setSelectedJobIds(new Set());
              }}
            />
          </div>
        </div>
      )}
      {!q.isPending && !offline && (
        <p role="status" className="mt-6 text-sm font-semibold text-ink">
          {(() => {
            const base = t('jobs.matchCount', { count: total });
            const withOlder = olderJobs.length > 0 ? t('jobs.matchCountOlder', { base, count: olderJobs.length }) : base;
            return total > allJobs.length ? t('jobs.matchCountShowing', { summary: withOlder, count: allJobs.length }) : withOlder;
          })()}
        </p>
      )}
      {!q.isPending && !offline && salaryNote && (
        <p role="status" className="mt-2 text-sm text-muted">{salaryNote}</p>
      )}
      <div className="mt-4 space-y-4">
        {offline ? <BackendOffline onRetry={() => void q.refetch()} />
          : q.isPending ? <p role="status">{t('jobs.loadingJobs')}</p>
          : allJobs.length === 0 ? <EmptyState title={t('jobs.noJobsTitle')} body={t('jobs.noJobsBody')} />
          : recentJobs.map(renderJob)}
        {q.hasNextPage && <button type="button" className="btn-secondary" disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>{q.isFetchingNextPage ? t('jobs.loadingMore') : t('jobs.loadMore')}</button>}
      </div>
      {olderJobs.length > 0 && (
        <section className="mt-8" aria-labelledby="older-postings">
          <h2 id="older-postings" className="text-lg font-semibold text-ink">{t('jobs.olderPostingsHeading')}</h2>
          <div className="mt-4 space-y-4">
            {olderJobs.map(renderJob)}
          </div>
        </section>
      )}
    </div>
  );
}
