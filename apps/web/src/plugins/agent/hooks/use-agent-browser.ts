import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../../../lib/api';
import { hasInstallToken, useAppStore } from '../../../store/app-store';
import type { BrowserSession } from '../../../lib/types';

export type BrowserControlAction = 'pause' | 'resume' | 'take-over' | 'hand-back';

const ACTIVE_STATUSES: Array<BrowserSession['status']> = [
  'searching', 'opening-job', 'filling-form', 'ready-to-submit',
  'waiting-for-user', 'paused', 'user-control',
];

/** Poll interval for the browser session: every 2s while a session is
 * active, never while idle. An idle panel fetches once and then stops —
 * there is no session to poll, and polling an empty state every 2s only
 * produced repeated 404s in the console. Polling resumes when a session
 * starts (the chat reply sets the run id, which changes the query key
 * and refetches). */
export function nextBrowserPollInterval(session: BrowserSession | null | undefined): number | false {
  if (!session) return false;
  return ACTIVE_STATUSES.includes(session.status) ? 2000 : false;
}

/** GET /api/v1/agent/browser returns 200 with `{ session: null }` when
 * there is no session, and the session object itself when there is one.
 * Normalise both shapes to a session or null. */
async function fetchLatestSession(): Promise<BrowserSession | null> {
  const raw = (await api.getBrowserSession()) as unknown;
  if (raw && typeof raw === 'object' && 'session' in (raw as Record<string, unknown>)) {
    return (raw as { session: BrowserSession | null }).session;
  }
  return raw as BrowserSession | null;
}

/** Poll the browser session while it is active (every 2s); stop
 * polling once it reaches a terminal state (failed / completed) and
 * do not poll at all while there is no session. */
export function useAgentBrowser(runId?: string | null) {
  const user = useAppStore((s) => s.user);
  const authed = user !== null || hasInstallToken();
  return useQuery({
    queryKey: ['agent-browser', runId ?? 'latest'],
    queryFn: () => (runId ? api.getBrowserSessionById(runId) : fetchLatestSession()),
    refetchInterval: (query) => nextBrowserPollInterval(query.state.data),
    retry: false,
    // Auth gate (Wave 5 QA NEW-1): the browser poll is an authenticated
    // call, so it must not run on an unauthenticated `/login` load. Uses
    // `/auth/me`-backed session state for browser cookie sessions.
    // `cios-install-token` is an e2e/dev shim only (see `tests/e2e/fixtures.ts`).
    enabled: authed,
  });
}

/** Pause / resume / take-over / hand-back. Each is a real state
 * transition on the server session, audit-logged there. */
export function useBrowserControl() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ runId, action }: { runId: string; action: BrowserControlAction }) => {
      if (action === 'pause') return api.pauseBrowser(runId);
      if (action === 'resume') return api.resumeBrowser(runId);
      if (action === 'take-over') return api.takeOverBrowser(runId);
      return api.handBackBrowser(runId);
    },
    onSuccess: (session) => {
      qc.setQueryData(['agent-browser', session.runId], session);
      qc.setQueryData(['agent-browser', 'latest'], session);
      void qc.invalidateQueries({ queryKey: ['agent-browser'] });
    },
  });
}

export type BrowserDriveAction = 'navigate' | 'back' | 'forward' | 'reload' | 'click' | 'fill';

/** Drive the browser as the user, after take-over (spec §20): navigate,
 * use toolbar history/reload controls, or drive directly through the
 * interactive viewport. The server refuses these while the agent is in
 * control (409). Same cache update as the control actions, so the
 * viewport and step log refresh from the returned session. */
export function useBrowserDrive() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ runId, action, url, selector, value }: {
      runId: string; action: BrowserDriveAction; url?: string; selector?: string; value?: string;
    }) => {
      if (action === 'navigate') return api.navigateBrowser(runId, url ?? '');
      if (action === 'back') return api.backBrowser(runId);
      if (action === 'forward') return api.forwardBrowser(runId);
      if (action === 'reload') return api.reloadBrowser(runId);
      if (action === 'click') return api.clickBrowser(runId, selector ?? '');
      return api.fillBrowser(runId, selector ?? '', value ?? '');
    },
    onSuccess: (session) => {
      qc.setQueryData(['agent-browser', session.runId], session);
      qc.setQueryData(['agent-browser', 'latest'], session);
      void qc.invalidateQueries({ queryKey: ['agent-browser'] });
    },
  });
}

/** End a browser session (POST /api/v1/agent/browser/{runId}/close).
 * The server closes the browser/profile and deletes any materialised
 * resume temp file. Used when the user finishes with a session — the
 * "End session" button in the panel and in the full-screen view — never
 * on merely closing the view or the chat panel, so a session the user
 * is still watching is never killed from under them. */
export function useCloseBrowserSession() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (runId: string) => api.closeBrowser(runId),
    onMutate: async () => {
      await qc.cancelQueries({ queryKey: ['agent-browser'] });
    },
    onSuccess: (result) => {
      qc.setQueryData(['agent-browser', result.runId], null);
      qc.setQueryData(['agent-browser', 'latest'], null);
      qc.removeQueries({ queryKey: ['agent-browser', result.runId], exact: true });
      void qc.invalidateQueries({ queryKey: ['agent-browser', 'latest'], exact: true });
    },
  });
}
