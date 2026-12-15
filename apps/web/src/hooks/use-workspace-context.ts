import { useContext, useEffect, useState } from 'react';
import { UNSAFE_LocationContext, useInRouterContext } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import type { Application, Job, Resume, WorkspaceContext } from '../lib/types';

const KNOWN_SECTIONS = new Set([
  'dashboard',
  'jobs',
  'applications',
  'resume',
  'interview',
  'skills',
  'activity',
  'settings',
]);

function safeDecode(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

interface ParsedRoute {
  route: string;
  section: string;
  jobId?: string;
  applicationId?: string;
}

function parseWorkspacePathname(rawPathname: string): ParsedRoute | null {
  const normalized = rawPathname.replace(/\/+$/, '') || '/';
  if (normalized === '/') return null;

  const segments = normalized.split('/').filter(Boolean);
  if (segments.length === 0) return null;

  const section = segments[0].toLowerCase();
  if (!KNOWN_SECTIONS.has(section)) return null;

  if (section === 'jobs' && segments[1]) {
    return { route: normalized, section, jobId: safeDecode(segments[1]) };
  }
  if (section === 'applications' && segments[1]) {
    return { route: normalized, section, applicationId: safeDecode(segments[1]) };
  }
  return { route: normalized, section };
}

/** Derive bounded workspace context from the active route and TanStack Query
 * cache with zero extra network calls. Safe outside React Router contexts. */
export function useWorkspaceContext(): WorkspaceContext | null {
  const inRouter = useInRouterContext();
  const locationCtx = useContext(UNSAFE_LocationContext);
  const queryClient = useQueryClient();
  const [, setCacheTick] = useState(0);

  const pathname =
    inRouter && locationCtx?.location?.pathname
      ? locationCtx.location.pathname
      : typeof window !== 'undefined'
        ? window.location.pathname
        : '/';

  const parsed = parseWorkspacePathname(pathname);
  const jobId = parsed?.jobId;
  const applicationId = parsed?.applicationId;
  const section = parsed?.section;
  const cachedApp = applicationId
    ? queryClient.getQueryData<Application>(['application', applicationId])
    : undefined;
  const watchedJobId = jobId ?? cachedApp?.jobId;

  // Re-render when the active entity arrives in cache (zero network calls).
  // Defer the tick so a query added while another page renders never updates
  // this subscriber mid-render.
  useEffect(() => {
    if (!watchedJobId && !applicationId && section !== 'resume') return undefined;
    let active = true;
    const unsubscribe = queryClient.getQueryCache().subscribe((event) => {
      if (event.type !== 'updated' && event.type !== 'added' && event.type !== 'removed') return;
      const key = event.query.queryKey;
      if (
        (watchedJobId && key[0] === 'job' && key[1] === watchedJobId) ||
        (applicationId && key[0] === 'application' && key[1] === applicationId) ||
        (section === 'resume' && key[0] === 'master-resume')
      ) {
        queueMicrotask(() => {
          if (active) setCacheTick((t) => t + 1);
        });
      }
    });
    return () => {
      active = false;
      unsubscribe();
    };
  }, [queryClient, watchedJobId, applicationId, section]);

  if (!parsed) return null;

  const ctx: WorkspaceContext = {
    route: parsed.route,
    section: parsed.section,
  };

  if (jobId) {
    ctx.jobId = jobId;
    const cachedJob = queryClient.getQueryData<Job>(['job', jobId]);
    if (cachedJob?.title) ctx.jobTitle = cachedJob.title;
    if (cachedJob?.company) ctx.company = cachedJob.company;
  } else if (applicationId) {
    ctx.applicationId = applicationId;
    const linkedJob =
      cachedApp?.job ??
      (cachedApp?.jobId ? queryClient.getQueryData<Job>(['job', cachedApp.jobId]) : undefined);
    if (cachedApp?.jobId) ctx.jobId = cachedApp.jobId;
    if (linkedJob?.title) ctx.jobTitle = linkedJob.title;
    if (linkedJob?.company) ctx.company = linkedJob.company;
    if (cachedApp?.resumeId) ctx.resumeId = cachedApp.resumeId;
  } else if (section === 'resume') {
    const masterQueries = queryClient.getQueriesData<Resume>({ queryKey: ['master-resume'] });
    const cachedMaster = masterQueries.find(([, data]) => Boolean(data?.id))?.[1];
    if (cachedMaster?.id) ctx.resumeId = cachedMaster.id;
  }

  return ctx;
}
