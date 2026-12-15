import { useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { BROWSER_STATUS_LABELS } from '../../../lib/types';
import type { BrowserSession } from '../../../lib/types';
import { api } from '../../../lib/api';
import { useBrowserControl, useBrowserDrive, useCloseBrowserSession } from '../hooks/use-agent-browser';
import { BrowserViewport } from './browser-viewport';
import { ChromeTabBar } from './chrome-tab-bar';
import { extractSubmitFailureMessage, ReviewSubmitBar } from './review-submit-bar';

export function browserStatusLabel(status: BrowserSession['status']): string {
  return BROWSER_STATUS_LABELS[status] ?? status;
}

// Step actions are internal verbs (navigate, fill, ready-to-submit) —
// render them as plain words, never as raw slugs.
const BROWSER_STEP_LABELS: Record<string, string> = {
  navigate: 'Opened page',
  open: 'Opened job page',
  click: 'Clicked',
  fill: 'Filled in a field',
  start: 'Started',
  pause: 'Paused',
  resume: 'Resumed',
  'take-over': 'You took over',
  'hand-back': 'Handed back to agent',
  'ready-to-submit': 'Ready to submit',
  'waiting-for-user': 'Waiting for you',
  failed: 'Failed',
  completed: 'Completed',
};

export function browserStepLabel(action: string): string {
  const label = BROWSER_STEP_LABELS[action];
  if (label) return label;
  const words = action.replace(/[-_.]+/g, ' ').trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : action;
}

// Step details arrive sanitised from the API, but render time is a
// second line of defence: a step carrying the raw Playwright launch
// error (box frame, .cache/ms-playwright path, "playwright install"),
// a raw Page.goto navigation error (net::ERR_TUNNEL_CONNECTION_FAILED,
// URL, "Call log"), or an internal id (run_id / screenshot_id /
// trace_id / any UUID) must still render as plain words only. Mirror
// of the backend sanitise_step_detail (apps/api/src/agent/runner.py).
const STEP_LAUNCH_MARKERS = [
  '.cache/ms-playwright', 'playwright install', "executable doesn't exist",
  'chromium could not be launched', 'browsertype.launch', '╔', '║', '╚', '═',
];
// Plain words for a page that could not be opened (Playwright
// Page.goto / net::ERR_* navigation error).
const NAVIGATION_FAILURE_DETAIL = "Couldn't open the page — connection failed.";
const STEP_NAVIGATION_MARKERS = [
  'page.goto', 'net::err_', 'err_tunnel', 'err_name_not_resolved',
  'err_connection_', 'err_aborted', 'err_network_changed',
];
const URL_RE = /https?:\/\/\S+/g;
const UUID_RE = /\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi;
const ID_PAIR_RE = /(?:\s*[—–\-,;:]\s*|\s+)(?:run_id|screenshot_id|trace_id|session_id|job_id|application_id)\s*=\s*[0-9a-f-]{8,}\b/gi;
const BARE_ID_PAIR_RE = /^(?:run_id|screenshot_id|trace_id|session_id|job_id|application_id)\s*=\s*[0-9a-f-]{8,}\b/i;
const ABS_PATH_RE = /(?<![\w/:])\/(?:[\w.\-~]+\/)+[\w.\-~]*/g;
// A leading "<ExceptionClass>: " prefix ("HTTPException: ...") is an
// internal class name, never user-facing words. Only a token ending in
// Error/Exception counts — ordinary "Note: ..." prefixes are left alone.
const CLASS_PREFIX_RE = /^(?:[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)(?:Error|Exception)\s*:\s+/;
// A leading HTTP status code ("409: ...") is the same jargon: FastAPI's
// str(HTTPException) renders as "409: <detail>". Strip it, keep the
// plain-words detail.
const STATUS_PREFIX_RE = /^\d{3}\s*:\s+/;

export function sanitiseStepDetail(detail: string | null | undefined): string {
  if (!detail) return '';
  const lower = detail.toLowerCase();
  if (STEP_LAUNCH_MARKERS.some((m) => lower.includes(m.toLowerCase()))) {
    return "Browser couldn't start — take over to continue.";
  }
  if (STEP_NAVIGATION_MARKERS.some((m) => lower.includes(m))) {
    return NAVIGATION_FAILURE_DETAIL;
  }
  let text = detail.replace(CLASS_PREFIX_RE, '').replace(STATUS_PREFIX_RE, '');
  text = text.replace(URL_RE, '');
  text = text.replace(ID_PAIR_RE, '').replace(BARE_ID_PAIR_RE, '');
  text = text.replace(UUID_RE, '[redacted]');
  text = text.replace(ABS_PATH_RE, '');
  return text.replace(/\s+/g, ' ').replace(/^[\s—–\-,;:]+|[\s—–\-,;:]+$/g, '').trim();
}

// -- browser-fill outcome (milestone-QA HIGH fix) ----------------------
// "Ready to submit" may only be shown when the page actually loaded
// AND at least one form field was actually filled. The step log is
// the evidence: a `navigation-error` step means the page never loaded,
// and `fill` steps are the fields actually filled (`fill-skipped`
// steps are fields with no matching input on the page). A session
// whose status says ready-to-submit but whose steps show a navigation
// error (or no fill at all) is demoted to waiting-for-user for
// display — the headlines must agree with the step log, even for a
// stale snapshot recorded before the backend was fixed.
export function browserNavigationFailed(session: BrowserSession): boolean {
  return session.steps.some((s) => s.action === 'navigation-error');
}

export function browserFieldsFilled(session: BrowserSession): number {
  return session.steps.filter((s) => s.action === 'fill' || s.action === 'fill-preserved').length;
}

export function browserFormFilled(session: BrowserSession): boolean {
  return !browserNavigationFailed(session) && browserFieldsFilled(session) > 0;
}

export function effectiveBrowserStatus(session: BrowserSession): BrowserSession['status'] {
  if (session.status === 'ready-to-submit' && !browserFormFilled(session)) {
    return 'waiting-for-user';
  }
  return session.status;
}

// Honest waiting copy for a live session that never reached
// ready-to-submit: what actually happened, and that the prepared
// application is still there to fill in by hand.
export function browserWaitingMessage(session: BrowserSession): string | null {
  if (!session.live || effectiveBrowserStatus(session) !== 'waiting-for-user') return null;
  if (browserNavigationFailed(session)) {
    return "Waiting for you — Couldn't open the job page, so the form wasn't filled. "
      + 'Your application is prepared — open the page yourself to fill it in.';
  }
  if (browserFieldsFilled(session) === 0) {
    return 'Waiting for you — The job page opened, but no application form fields could be '
      + "filled in, so the form wasn't filled. Your application is prepared — open the page yourself to fill it in.";
  }
  return null;
}

// Full-screen browser view (spec §20): the user watches the agent
// work, and can Pause, Take over (CAPTCHA / code), and hand back.
// The agent fills the form and stops before Submit — the Submit button
// here is the user's own, calling submitBrowserSession (the agent never
// calls it). Rendered as a fixed overlay from the chat panel.
// A finished session is a recording, never presented as a browser
// session in progress: it shows recorded page text instead of a viewport.
export function AgentBrowserView({ session, onClose, onSessionEnded }: {
  session: BrowserSession; onClose: () => void; onSessionEnded?: () => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const control = useBrowserControl();
  const closeSession = useCloseBrowserSession();
  const drive = useBrowserDrive();
  const busy = control.isPending || closeSession.isPending || drive.isPending;
  const [driveError, setDriveError] = useState<string | null>(null);
  const [tabBusy, setTabBusy] = useState(false);
  const [submittingOwn, setSubmittingOwn] = useState(false);
  const [submitOwnError, setSubmitOwnError] = useState<string | null>(null);
  const submittingOwnRef = useRef(false);
  const [submittedExternallyRunId, setSubmittedExternallyRunId] = useState<string | null>(null);
  const completed = session.status === 'completed';

  const canListTabs = typeof api.listBrowserTabs === 'function';
  const tabsQuery = useQuery({
    queryKey: ['agent-browser-tabs', session.runId],
    queryFn: async () => {
      try {
        const res = await api.listBrowserTabs(session.runId);
        return Array.isArray(res?.tabs) ? res.tabs : [];
      } catch {
        return [];
      }
    },
    enabled: Boolean(session.runId) && session.live && !completed && canListTabs,
    refetchInterval: session.live && !completed ? 3000 : false,
    retry: false,
  });
  const tabs = tabsQuery.data ?? [];

  function handleSessionUpdate(updated: BrowserSession) {
    qc.setQueryData(['agent-browser', updated.runId], updated);
    qc.setQueryData(['agent-browser', 'latest'], updated);
  }

  async function handleActivateTab(index: number) {
    if (typeof api.activateBrowserTab !== 'function') return;
    setDriveError(null);
    setTabBusy(true);
    try {
      const res = await api.activateBrowserTab(session.runId, index);
      if (res && Array.isArray(res.tabs)) {
        qc.setQueryData(['agent-browser-tabs', session.runId], res.tabs);
      }
      void qc.invalidateQueries({ queryKey: ['agent-browser-tabs', session.runId] });
      void qc.invalidateQueries({ queryKey: ['agent-browser'] });
    } catch (err) {
      setDriveError(err instanceof Error ? err.message : t('agent.tabs.switchError'));
    } finally {
      setTabBusy(false);
    }
  }

  async function handleCloseTab(index: number) {
    if (typeof api.closeBrowserTab !== 'function') return;
    setDriveError(null);
    setTabBusy(true);
    try {
      const res = await api.closeBrowserTab(session.runId, index);
      if (res && Array.isArray(res.tabs)) {
        qc.setQueryData(['agent-browser-tabs', session.runId], res.tabs);
      }
      void qc.invalidateQueries({ queryKey: ['agent-browser-tabs', session.runId] });
      void qc.invalidateQueries({ queryKey: ['agent-browser'] });
    } catch (err) {
      setDriveError(err instanceof Error ? err.message : t('agent.tabs.closeError'));
    } finally {
      setTabBusy(false);
    }
  }

  async function driveBrowser(action: 'navigate' | 'back' | 'forward' | 'reload', url?: string) {
    setDriveError(null);
    try {
      await drive.mutateAsync({
        runId: session.runId,
        action,
        ...(action === 'navigate' ? { url: (url ?? '').trim() } : {}),
      });
    } catch (err) {
      setDriveError(err instanceof Error ? err.message : 'Could not drive the browser.');
    }
  }
  // Gated on the real outcome, not the stored status alone: a session
  // is only "ready to submit" when the page loaded and at least one
  // field was actually filled (see browserFormFilled). A stale or
  // false ready-to-submit shows as waiting-for-user instead.
  const effectiveStatus = effectiveBrowserStatus(session);
  const statusText = t(`agent.status.${effectiveStatus}`, { defaultValue: browserStatusLabel(effectiveStatus) });
  const controlText = session.control === 'user' ? t('agent.controlUser') : t('agent.controlAgent');
  const showControlMeta = statusText !== controlText;
  const ready = session.status === 'ready-to-submit' && session.applicationId && browserFormFilled(session);
  const showReviewSubmitBar = !completed && Boolean(ready) && submittedExternallyRunId !== session.runId;
  const waitingMessage = ready ? null : browserWaitingMessage(session);
  const needsUserNotice = effectiveStatus === 'waiting-for-user' && session.control !== 'user' && session.status !== 'completed';
  const recordedText = session.steps
    .map((s) => sanitiseStepDetail(s.detail))
    .filter((d): d is string => Boolean(d && d.trim()));

  async function submitOwn() {
    if (!session.applicationId || submittingOwnRef.current) return;
    submittingOwnRef.current = true;
    setSubmittingOwn(true);
    setSubmitOwnError(null);
    try {
      const res = await api.submitBrowserSession(session.runId);
      if (!res?.ok) {
        setSubmitOwnError(extractSubmitFailureMessage(res?.verification, t('agent.reviewSubmit.submitError')));
        return;
      }
      setSubmittedExternallyRunId(session.runId);
      void qc.invalidateQueries({ queryKey: ['applications'] });
      void qc.invalidateQueries({ queryKey: ['agent-browser'] });
      // The server closes the session on submit (spec §20), so the panel
      // drops the run id too; the view itself just closes.
      onSessionEnded?.();
      onClose();
    } catch (err) {
      setSubmitOwnError(
        err instanceof Error && err.message ? err.message : t('agent.reviewSubmit.submitError'),
      );
    } finally {
      submittingOwnRef.current = false;
      setSubmittingOwn(false);
    }
  }

  // End the session for good (POST /api/v1/agent/browser/{runId}/close):
  // closes the browser/profile and deletes any materialised resume temp
  // file. Distinct from Close, which only leaves the full-screen view
  // while the session keeps running in the mini-panel.
  async function endSession() {
    try {
      await closeSession.mutateAsync(session.runId);
    } catch {
      // Best-effort: the session may already be gone (submitted, or
      // closed elsewhere). Either way there is nothing left to watch.
    }
    onSessionEnded?.();
    onClose();
  }

  return (
    <div role="dialog" aria-modal="true" aria-label={t('agent.browserAutomation')}
      className="fixed inset-0 z-[60] flex flex-col" style={{ background: 'var(--color-surface)' }}>
      <header className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
        <h2 className="text-base font-semibold text-ink">{t('agent.browserAutomationHeader', { title: session.jobTitle || t('agent.assistantBrowserFallback') })}</h2>
        <span className="rounded-full px-2 py-0.5 text-xs font-semibold"
          style={{ background: 'var(--color-surface-muted)', color: 'var(--color-ink)' }}>
          {statusText}
        </span>
        {showControlMeta && <span className="text-xs text-muted">{controlText}</span>}
        <div className="ms-auto flex flex-wrap gap-2">
          {session.paused ? (
            <button type="button" className="btn-secondary min-h-touch" disabled={busy}
              onClick={() => control.mutate({ runId: session.runId, action: 'resume' })}>{t('agent.resume')}</button>
          ) : (
            <button type="button" className="btn-secondary min-h-touch" disabled={busy || session.control === 'user'}
              onClick={() => control.mutate({ runId: session.runId, action: 'pause' })}>{t('agent.pause')}</button>
          )}
          {session.control === 'agent' ? (
            <button type="button" className="btn-secondary min-h-touch" disabled={busy}
              onClick={() => control.mutate({ runId: session.runId, action: 'take-over' })}>{t('agent.takeOver')}</button>
          ) : (
            <button type="button" className="btn-primary min-h-touch" disabled={busy}
              onClick={() => control.mutate({ runId: session.runId, action: 'hand-back' })}>{t('agent.handBack')}</button>
          )}
          <button type="button" className="btn-secondary min-h-touch" disabled={busy}
            onClick={() => void endSession()}>{t('agent.endSession')}</button>
          <button type="button" className="btn-secondary min-h-touch" onClick={onClose} aria-label={t('agent.closeBrowserView')}>{t('agent.close')}</button>
        </div>
      </header>
      <p dir="ltr" className="truncate border-b border-border px-4 py-2 text-xs text-muted" title={session.currentUrl}>
        {session.currentUrl || t('agent.noPageOpen')}
      </p>
      {completed && (
        <p className="border-b border-border px-4 py-3 text-sm font-semibold text-ink" style={{ background: 'var(--color-surface-muted)' }}>
          {t('agent.recordedCompleted')}
        </p>
      )}
      {ready && (
        <div className="border-b border-border px-4 py-3" style={{ background: 'var(--color-surface-muted)' }}>
          <p className="text-sm font-semibold text-ink">{t('agent.readyToSubmitBanner')}</p>
          {!showReviewSubmitBar && submitOwnError && (
            <p role="alert" className="mt-1.5 text-xs font-semibold" style={{ color: 'var(--color-error)' }}>
              {submitOwnError}
            </p>
          )}
          {!showReviewSubmitBar && (
            <button
              type="button"
              className="btn-primary mt-2"
              disabled={submittingOwn || busy}
              onClick={() => void submitOwn()}
            >
              {submittingOwn ? t('agent.reviewSubmit.submitting') : t('agent.submitApplication')}
            </button>
          )}
        </div>
      )}
      {(needsUserNotice || waitingMessage) && (
        <div
          className="border-b border-border px-4 py-3"
          style={{ background: needsUserNotice ? 'var(--color-warning-bg)' : 'var(--color-surface-muted)' }}
        >
          {needsUserNotice && (
            <p className="text-sm font-semibold" style={{ color: 'var(--color-warning)' }}>
              {t('agent.needsYou')}
            </p>
          )}
          {waitingMessage && (
            <p className={`break-words text-sm font-semibold text-ink ${needsUserNotice ? 'mt-1' : ''}`}>{waitingMessage}</p>
          )}
        </div>
      )}
      {session.control === 'user' && !completed && (
        <div className="border-b border-border px-4 py-2.5" style={{ background: 'var(--color-primary-subtle)' }} aria-label={t('agent.userControlActiveLabel')}>
          <p className="text-sm font-semibold text-ink">
            {t('agent.userControlBanner')}
          </p>
        </div>
      )}
      {driveError && (
        <p role="alert" className="border-b border-border px-4 py-2 text-xs font-semibold" style={{ color: 'var(--color-error)' }}>
          {driveError}
        </p>
      )}
      <div className="grid flex-1 min-h-0 grid-cols-1 gap-0 overflow-hidden lg:grid-cols-[1fr_320px]">
        <div className="min-w-0 overflow-y-auto overflow-x-hidden p-4" aria-label={t('agent.viewportContainerLabel')}>
          {completed ? (
            <section aria-labelledby="recorded-text" className="space-y-4">
              <div>
                <h3 id="recorded-text" className="text-sm font-semibold text-ink">{t('agent.recordedPageText')}</h3>
                {recordedText.length === 0 ? (
                  <p className="mt-2 text-sm text-muted">{t('agent.noRecordedPageText')}</p>
                ) : (
                  <ul className="mt-2 space-y-2">
                    {recordedText.map((txt, i) => <li key={i} className="break-words text-sm text-muted">{txt}</li>)}
                  </ul>
                )}
              </div>
              {session.latestScreenshot && (
                <BrowserViewport session={{ ...session, live: false, control: 'agent' }} streamEnabled={false} />
              )}
            </section>
          ) : (
            <div className="flex flex-col gap-2 min-w-0">
              {tabs.length > 0 && (
                <ChromeTabBar
                  tabs={tabs}
                  busy={busy || tabBusy}
                  onActivate={(idx) => void handleActivateTab(idx)}
                  onClose={(idx) => void handleCloseTab(idx)}
                />
              )}
              <BrowserViewport
                session={session}
                onSessionUpdate={handleSessionUpdate}
                onNavigateUrl={(url) => void driveBrowser('navigate', url)}
                onBack={() => void driveBrowser('back')}
                onForward={() => void driveBrowser('forward')}
                onReload={() => void driveBrowser('reload')}
              />
              {ready && (
                <ReviewSubmitBar
                  session={session}
                  busy={busy}
                  alreadySubmitted={submittedExternallyRunId === session.runId}
                  onTakeOver={() => control.mutate({ runId: session.runId, action: 'take-over' })}
                  onEndSession={() => void endSession()}
                  onSubmitted={() => {
                    onSessionEnded?.();
                  }}
                />
              )}
            </div>
          )}
        </div>
        <aside className="overflow-y-auto border-t border-border p-4 lg:border-s lg:border-t-0" aria-label={t('agent.stepLogLabel')}>
          <h3 className="text-sm font-semibold text-ink">{t('agent.stepLogHeading')}</h3>
          {session.steps.length === 0 && <p className="mt-2 text-sm text-muted">{t('agent.noStepsYet')}</p>}
          <ol className="mt-2 space-y-2">
            {[...session.steps].reverse().map((step) => {
              const detail = sanitiseStepDetail(step.detail);
              return (
                <li key={step.seq} className="break-words text-xs">
                  <span className="font-semibold text-ink">{browserStepLabel(step.action)}</span>
                  {step.url && <span dir="ltr" className="block truncate text-muted" title={step.url}>{step.url}</span>}
                  {detail && <span className="block break-words text-muted">{detail}</span>}
                </li>
              );
            })}
          </ol>
        </aside>
      </div>
    </div>
  );
}
