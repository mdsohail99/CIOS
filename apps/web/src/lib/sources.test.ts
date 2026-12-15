import { describe, it, expect } from 'vitest';
import {
  supplyingSources, disabledSources, disabledSourcesWithJobs, fetchHasRun, countJobsBySource,
  latestFetchNewJobs, filterSourceOptions, formatList, sourceLabel,
  hasBundledBrandLogo, sourceMonogram, formatBlockReason, formatSourceTimestamp,
} from './sources';

// Mirrors the real 2026-11-30 14:50 run (services/search/status.json):
// every source ingested zero new jobs in that run — LinkedIn fetched 70,
// Remotive 15, Greenhouse 6 — while the database holds 25 LinkedIn and
// 3 Greenhouse jobs. Fetching alone supplies nothing.
const STATUS = [
  { source: 'linkedin', status: 'ok', fetched: 70, ingestedNew: 0, updated: 0 },
  { source: 'greenhouse', status: 'ok', fetched: 6, ingestedNew: 0, updated: 0 },
  { source: 'remotive', status: 'ok', fetched: 15, ingestedNew: 0, updated: 0 },
  { source: 'smartrecruiters', status: 'ok', fetched: 24, ingestedNew: 0, updated: 0 },
  { source: 'remoteok', status: 'ok', fetched: 1, ingestedNew: 0, updated: 0 },
  { source: 'ashby', status: 'ok', fetched: 0, ingestedNew: 0, updated: 0 },
  { source: 'bayt', status: 'disabled', fetched: 0, error: 'headed browser required' },
  { source: 'adzuna', status: 'disabled', fetched: 0, error: 'Adzuna API credentials not configured' },
];

describe('job source honesty', () => {
  it('a source that fetched listings but ingested and updated none supplies nothing', () => {
    // QA: LinkedIn fetched 70, SmartRecruiters 24, Remotive 15,
    // Greenhouse 6 and Remote OK 1 — ingested_new 0 for every source —
    // yet all five were listed as supplying. Fetching is not supplying.
    expect(supplyingSources(STATUS)).toEqual([]);
    expect(supplyingSources(STATUS)).not.toContain('linkedin');
    expect(supplyingSources(STATUS)).not.toContain('smartrecruiters');
    expect(supplyingSources(STATUS)).not.toContain('remotive');
    expect(supplyingSources(STATUS)).not.toContain('remoteok');
  });

  it('jobs actually present in the database count as supplied, most-fetched first', () => {
    // The real DB holds 25 LinkedIn and 3 Greenhouse jobs, so those two
    // count even though the latest run ingested zero new jobs.
    expect(supplyingSources(STATUS, ['linkedin', 'greenhouse'])).toEqual(['linkedin', 'greenhouse']);
    expect(supplyingSources(STATUS, ['greenhouse'])).toEqual(['greenhouse']);
  });

  it('a source that ingested or updated jobs in the latest fetch counts even with no jobs loaded', () => {
    const ingested = [
      { source: 'remotive', status: 'ok', fetched: 15, ingestedNew: 3, updated: 0 },
      { source: 'ashby', status: 'ok', fetched: 4, ingestedNew: 0, updated: 2 },
      { source: 'linkedin', status: 'ok', fetched: 70, ingestedNew: 0, updated: 0 },
    ];
    expect(supplyingSources(ingested)).toEqual(['remotive', 'ashby']);
  });

  it('never offers a disabled source as a filter option', () => {
    expect(filterSourceOptions(STATUS, ['linkedin', 'greenhouse'])).not.toContain('bayt');
    expect(filterSourceOptions(STATUS, ['linkedin', 'greenhouse'])).not.toContain('adzuna');
    expect(disabledSources(STATUS)).toEqual(['bayt', 'adzuna']);
  });

  it('an ok source that fetched nothing supplies no jobs and is not listed', () => {
    expect(supplyingSources(STATUS)).not.toContain('ashby');
  });

  it('a disabled source never leaks in from jobs already loaded on screen', () => {
    // QA: legacy/fixture jobs from a disabled source must not appear in
    // the dropdown while the note says disabled sources do not.
    expect(filterSourceOptions(STATUS, ['bayt', 'linkedin', 'adzuna'])).toEqual(['linkedin']);
    expect(filterSourceOptions(STATUS, ['bayt'])).not.toContain('bayt');
  });

  it('a disabled source is not kept even when it is the selected filter', () => {
    expect(filterSourceOptions(STATUS, [], 'adzuna')).not.toContain('adzuna');
  });

  it('an unknown source never leaks in from jobs already loaded on screen', () => {
    // QA: seeded blocked-source jobs (dodgy-jobs.example) appeared in
    // the dropdown even though the note says only latest-fetch sources
    // are listed — the status endpoint knows nothing about that source,
    // so it must not enter through the loaded-jobs fallback.
    expect(filterSourceOptions(STATUS, ['dodgy-jobs.example', 'linkedin']))
      .toEqual(['linkedin']);
    expect(filterSourceOptions(STATUS, ['dodgy-jobs.example'])).not.toContain('dodgy-jobs.example');
  });

  it('a known source that supplied nothing in the latest fetch enters only when its jobs are actually present', () => {
    // Ashby fetched nothing and ingested nothing: with no Ashby job
    // loaded it is not listed. But a loaded Ashby job is a job actually
    // present in the database, so then it counts as supplying.
    expect(filterSourceOptions(STATUS, [])).not.toContain('ashby');
    expect(filterSourceOptions(STATUS, ['ashby'])).toContain('ashby');
    // Remotive fetched 15 but ingested none and has no jobs in the DB.
    expect(filterSourceOptions(STATUS, [])).not.toContain('remotive');
    expect(filterSourceOptions(STATUS, ['linkedin'])).not.toContain('remotive');
  });

  it('falls back to sources of loaded jobs when the status endpoint is unavailable', () => {
    expect(filterSourceOptions(null, ['linkedin', 'greenhouse'])).toEqual(['linkedin', 'greenhouse']);
    expect(filterSourceOptions(undefined, [])).toEqual([]);
  });

  it('keeps a selected source visible even if it stops supplying', () => {
    expect(filterSourceOptions(STATUS, [], 'greenhouse')).toContain('greenhouse');
  });

  it('labels known sources by their real names', () => {
    expect(sourceLabel('linkedin')).toBe('LinkedIn');
    expect(sourceLabel('greenhouse')).toBe('Greenhouse');
    expect(sourceLabel('smartrecruiters')).toBe('SmartRecruiters');
    expect(sourceLabel('adzuna')).toBe('Adzuna');
    expect(sourceLabel('bayt')).toBe('Bayt');
  });

  it('formats a human list with "and" before the last item', () => {
    expect(formatList([])).toBe('');
    expect(formatList(['Bayt'])).toBe('Bayt');
    expect(formatList(['Bayt', 'Adzuna'])).toBe('Bayt and Adzuna');
    expect(formatList(['LinkedIn', 'Greenhouse', 'Bayt', 'Adzuna'])).toBe('LinkedIn, Greenhouse, Bayt and Adzuna');
  });

  it('counts jobs per source in the database, most jobs first, including disabled and unknown sources', () => {
    // MED-1: 29 Adzuna jobs in the database while Adzuna is disabled — the
    // count must still say Adzuna supplied them, or Sources contradicts
    // the Jobs page that attributes those jobs to Adzuna.
    const adzunaJobs = Array.from({ length: 29 }, () => 'adzuna');
    expect(countJobsBySource([...adzunaJobs, 'linkedin'])).toEqual([
      { source: 'adzuna', count: 29 },
      { source: 'linkedin', count: 1 },
    ]);
    expect(countJobsBySource(['linkedin', 'greenhouse'])).toEqual([
      { source: 'greenhouse', count: 1 },
      { source: 'linkedin', count: 1 },
    ]);
    expect(countJobsBySource(['dodgy-jobs.example', 'linkedin'])).toEqual([
      { source: 'dodgy-jobs.example', count: 1 },
      { source: 'linkedin', count: 1 },
    ]);
    expect(countJobsBySource([])).toEqual([]);
    expect(countJobsBySource(undefined)).toEqual([]);
  });

  it('names disabled sources that still have jobs in the database', () => {
    expect(disabledSourcesWithJobs(STATUS, Array.from({ length: 29 }, () => 'adzuna'))).toEqual(['adzuna']);
    expect(disabledSourcesWithJobs(STATUS, ['linkedin', 'greenhouse'])).toEqual([]);
    expect(disabledSourcesWithJobs(STATUS, [])).toEqual([]);
  });

  it('knows whether any fetch has ever run', () => {
    expect(fetchHasRun(STATUS)).toBe(true);
    const neverRun = [
      { source: 'linkedin', status: 'never-run', fetched: 0, ingestedNew: 0, updated: 0 },
      { source: 'adzuna', status: 'disabled', fetched: 0 },
    ];
    expect(fetchHasRun(neverRun)).toBe(false);
    expect(fetchHasRun([])).toBe(false);
    expect(fetchHasRun(null)).toBe(false);
    expect(fetchHasRun(undefined)).toBe(false);
  });

  it('totals the jobs the latest fetch added', () => {
    expect(latestFetchNewJobs(STATUS)).toBe(0);
    expect(latestFetchNewJobs([
      { source: 'remotive', status: 'ok', fetched: 15, ingestedNew: 3, updated: 2 },
      { source: 'ashby', status: 'ok', fetched: 4, ingestedNew: 0, updated: 1 },
    ])).toBe(6);
    expect(latestFetchNewJobs(null)).toBe(0);
  });

  it('identifies bundled brand logos, builds crisp monograms, and formats block reasons and timestamps', () => {
    expect(hasBundledBrandLogo('linkedin')).toBe(true);
    expect(hasBundledBrandLogo('greenhouse')).toBe(false);
    expect(sourceMonogram('greenhouse')).toBe('GH');
    expect(sourceMonogram('ycombinator')).toBe('YC');
    expect(sourceMonogram('hackernews')).toBe('HN');
    expect(sourceMonogram('adzuna')).toBe('AZ');
    expect(sourceMonogram('custom-board')).toBe('CB');
    expect(formatBlockReason('cloudflare_blocked')).toBe('Cloudflare blocked');
    expect(formatBlockReason('recaptcha_required')).toBe('reCAPTCHA required');
    expect(formatBlockReason('custom_gate')).toBe('Custom gate');
    expect(formatSourceTimestamp(null)).toBe('Never run');
    expect(formatSourceTimestamp(undefined)).toBe('Never run');
    expect(formatSourceTimestamp('not-a-date')).toBe('Never run');
    expect(formatSourceTimestamp('2026-12-03T10:30:00Z')).not.toBe('Never run');
  });
});
