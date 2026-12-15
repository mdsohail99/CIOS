// Job-source labels and honesty helpers, shared by Jobs and Settings.
//
// The list of sources a user can filter by is NEVER hardcoded here: it is
// derived at runtime from the live Job Search status endpoint
// (GET /api/v1/search/status) plus the jobs actually present in the
// database (the jobs loaded on screen). A source counts as supplying
// only when it actually supplied jobs — either it ingested or updated
// at least one listing in the latest fetch (ingestedNew + updated > 0),
// or jobs from it are present in the database. Fetching alone does NOT
// count: a source that fetched listings but ingested none supplied
// nothing, so it is never listed and never named as a source jobs came
// from. The sources of the jobs already loaded on screen are also the
// fallback for when the status endpoint is unavailable (the Jobs page
// note then says so). A source whose status is `disabled` (e.g. not
// enabled pending ToS review) never appears as a filter option, even
// when jobs from it are already loaded on screen (fixture/legacy rows):
// it is named only in the explanatory note, so the UI cannot offer a
// filter that returns nothing and the note's claim that disabled
// sources "do not appear here" holds. The same goes for a source the
// status endpoint does not know at all (e.g. a seeded blocked-source
// row): it never enters through the loaded-jobs fallback while the
// status is known, so the note "Only sources that supplied jobs are
// listed." stays literally true.
// Settings → Sources reconciles the other way: it counts the jobs
// actually in the database per source (`countJobsBySource`), including
// disabled sources with ingested jobs (`disabledSourcesWithJobs`), and
// says "No fetch has run yet" when no fetch ever ran (`fetchHasRun`)
// instead of claiming no source supplied jobs while jobs from those
// sources sit in the database.
// SourceStatus is the canonical shared type (packages/shared-types);
// re-exported here so existing importers (lib/api.ts) keep working.
import type { SourceStatus } from './types';
export type { SourceStatus };

const LABELS: Record<string, string> = {
  linkedin: 'LinkedIn',
  greenhouse: 'Greenhouse',
  smartrecruiters: 'SmartRecruiters',
  remotive: 'Remotive',
  remoteok: 'Remote OK',
  ashby: 'Ashby',
  lever: 'Lever',
  direct: 'Direct',
  hackernews: 'Hacker News',
  himalayas: 'Himalayas',
  arbeitnow: 'Arbeitnow',
  idealist: 'Idealist',
  bayt: 'Bayt',
  themuse: 'The Muse',
  builtin: 'Built In',
  ycombinator: 'Y Combinator',
  adzuna: 'Adzuna',
};

export function sourceLabel(slug: string): string {
  return LABELS[slug] ?? slug.replace(/-/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

const BUNDLED_SOURCE_LOGOS = new Set(['linkedin']);

/** Whether this job source has a genuine bundled Tier 2 brand SVG in
 * `assets/logos/` (e.g. LinkedIn CC0 SVG). Other sources render crisp
 * monogram badges so zero broken images or generic server icons appear. */
export function hasBundledBrandLogo(slug: string): boolean {
  return BUNDLED_SOURCE_LOGOS.has(slug.trim().toLowerCase());
}

const MONOGRAMS: Record<string, string> = {
  linkedin: 'in',
  greenhouse: 'GH',
  lever: 'LV',
  ashby: 'AB',
  smartrecruiters: 'SR',
  direct: 'DR',
  remotive: 'RM',
  himalayas: 'HM',
  remoteok: 'RO',
  arbeitnow: 'AN',
  hackernews: 'HN',
  idealist: 'ID',
  themuse: 'TM',
  builtin: 'BI',
  ycombinator: 'YC',
  bayt: 'BY',
  adzuna: 'AZ',
};

/** Compact 2-character badge monogram for ATS and job-board sources without
 * a bundled Tier 2 brand SVG. */
export function sourceMonogram(slug: string): string {
  const key = slug.trim().toLowerCase();
  if (MONOGRAMS[key]) return MONOGRAMS[key];
  const words = sourceLabel(slug).split(/\s+/).filter(Boolean);
  if (words.length >= 2) return `${words[0][0]}${words[1][0]}`.toUpperCase();
  return (words[0] ?? slug).slice(0, 2).toUpperCase();
}

const BLOCK_REASON_LABELS: Record<string, string> = {
  cloudflare_blocked: 'Cloudflare blocked',
  recaptcha_required: 'reCAPTCHA required',
  rate_limited: 'Rate limited',
  auth_required: 'Sign-in required',
  forbidden: 'Access denied (403)',
  headed_browser_required: 'Headed browser required',
  browser_unavailable: 'Browser unavailable',
};

/** Plain human-readable label for a source block reason code. */
export function formatBlockReason(reason: string): string {
  const key = reason.trim().toLowerCase();
  if (BLOCK_REASON_LABELS[key]) return BLOCK_REASON_LABELS[key];
  const cleaned = reason.trim().replace(/[_-]+/g, ' ');
  return cleaned ? cleaned[0].toUpperCase() + cleaned.slice(1) : '';
}

/** Format an ISO timestamp for source last-success telemetry, or "Never run"
 * when no successful run has been recorded. */
export function formatSourceTimestamp(iso: string | null | undefined): string {
  if (!iso) return 'Never run';
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return 'Never run';
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(new Date(parsed));
}

/** Human list: "A", "A and B", "A, B and C". */
export function formatList(names: string[]): string {
  if (names.length <= 2) return names.join(' and ');
  return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/** Sources that actually supplied jobs: live (`ok`) and either ingested
 * or updated at least one listing in the latest fetch, or with jobs
 * actually present in the database (`jobSources` — the sources of the
 * jobs loaded on screen). Fetching alone does not count: a source that
 * fetched listings but ingested and updated none supplied nothing.
 * Most-fetched first. */
export function supplyingSources(
  statuses: SourceStatus[] | null | undefined,
  jobSources?: string[],
): string[] {
  if (!statuses) return [];
  const inDb = new Set(jobSources ?? []);
  return statuses
    .filter((s) => s.status === 'ok' && ((s.ingestedNew ?? 0) + (s.updated ?? 0) > 0 || inDb.has(s.source)))
    .sort((a, b) => (b.fetched ?? 0) - (a.fetched ?? 0))
    .map((s) => s.source);
}

/** Sources Job Search reports as disabled (not enabled, e.g. pending ToS review). Named only in explanatory copy, never offered as filters. */
export function disabledSources(statuses: SourceStatus[] | null | undefined): string[] {
  if (!statuses) return [];
  return statuses.filter((s) => s.status === 'disabled').map((s) => s.source);
}

/** Per-source counts of the jobs already in the database (`jobSources` —
 * the sources of the jobs loaded on screen). Unlike `supplyingSources`
 * this counts EVERY source present in the database, including a
 * disabled source whose jobs were ingested before it was disabled and
 * a source the status endpoint does not know at all: the jobs are
 * there, so the count is honest about where they came from. Most jobs
 * first, ties broken alphabetically so the order is stable. */
export interface JobSourceCount { source: string; count: number }
export function countJobsBySource(jobSources?: string[]): JobSourceCount[] {
  const counts = new Map<string, number>();
  for (const s of jobSources ?? []) if (s) counts.set(s, (counts.get(s) ?? 0) + 1);
  return [...counts.entries()]
    .map(([source, count]) => ({ source, count }))
    .sort((a, b) => b.count - a.count || a.source.localeCompare(b.source));
}

/** Disabled sources that still have jobs in the database: the state
 * MED-1 is about — the Jobs page keeps attributing jobs to them while
 * a "no sources supplied jobs" note would claim they supplied
 * nothing. Named in the Sources section with their counts, so the two
 * pages reconcile. */
export function disabledSourcesWithJobs(
  statuses: SourceStatus[] | null | undefined,
  jobSources?: string[],
): string[] {
  const inDb = new Set(jobSources ?? []);
  return disabledSources(statuses).filter((s) => inDb.has(s));
}

/** Whether any fetch has ever run. The status file reports every
 * source as `never-run` until the first run writes real outcomes, so
 * a fetch has run exactly when at least one source reports anything
 * else. Unknown (no status data) counts as not run: the page then
 * says so instead of claiming a fetch happened. */
export function fetchHasRun(statuses: SourceStatus[] | null | undefined): boolean {
  if (!statuses) return false;
  return statuses.some((s) => s.status !== 'never-run' && s.status !== 'disabled');
}

/** Jobs the latest fetch added: ingested-new plus updated, summed
 * over every source the status endpoint reports. The per-source
 * `fetched` field is a count of listings fetched, not a time, so
 * there is no last-fetch timestamp in this data. */
export function latestFetchNewJobs(statuses: SourceStatus[] | null | undefined): number {
  if (!statuses) return 0;
  return statuses.reduce((n, s) => n + (s.ingestedNew ?? 0) + (s.updated ?? 0), 0);
}

/**
 * Filter options: live supplying sources first, then — only when the
 * status endpoint is unavailable — the sources of the jobs already
 * loaded (covers a stale status file / a failed status call, which the
 * Jobs page note then says). While the status IS known, a loaded job's
 * source enters only if it supplied jobs: it ingested or updated at
 * least one listing in the latest fetch, or jobs from it are present
 * in the database — a source that only fetched listings supplied
 * nothing and must not leak into the dropdown through the loaded-jobs
 * fallback, or the note "Only sources that supplied jobs are listed."
 * would be false. A disabled source, or a source the status endpoint
 * does not know at all (e.g. a seeded blocked-source row such as
 * dodgy-jobs.example), must not leak into the dropdown either.
 * Disabled sources are excluded from BOTH halves: a disabled source
 * whose jobs happen to be loaded on screen (fixture/legacy rows) must
 * not leak into the dropdown, or the note "…are not enabled, so they
 * do not appear here" would be false.
 * The currently selected source is kept last so a chosen filter never
 * silently vanishes from its own dropdown — unless it is disabled, in
 * which case it is dropped like any other disabled source.
 */
export function filterSourceOptions(
  statuses: SourceStatus[] | null | undefined,
  jobSources: string[],
  selected?: string,
): string[] {
  const disabled = new Set(disabledSources(statuses));
  const supplying = supplyingSources(statuses, jobSources);
  const options = [...supplying];
  if (statuses) {
    const supplyingSet = new Set(supplying);
    for (const s of jobSources) if (s && supplyingSet.has(s) && !options.includes(s)) options.push(s);
  } else {
    for (const s of jobSources) if (s && !disabled.has(s) && !options.includes(s)) options.push(s);
  }
  if (selected && !disabled.has(selected) && !options.includes(selected)) options.push(selected);
  return options;
}
