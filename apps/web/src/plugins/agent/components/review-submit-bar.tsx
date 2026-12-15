import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../../lib/api';
import type { BrowserSession } from '../../../lib/types';

export function extractSubmitFailureMessage(verification: unknown, fallback: string): string {
  if (typeof verification === 'string' && verification.trim()) return verification.trim();
  if (verification && typeof verification === 'object') {
    const v = verification as Record<string, unknown>;
    for (const key of ['reason', 'message', 'error', 'detail']) {
      if (typeof v[key] === 'string' && (v[key] as string).trim()) {
        return (v[key] as string).trim();
      }
    }
  }
  return fallback;
}

export interface ReviewSubmitBarProps {
  session: BrowserSession;
  busy?: boolean;
  alreadySubmitted?: boolean;
  onTakeOver?: () => void;
  onEndSession?: () => void;
  onSubmitted?: () => void;
}

export function ReviewSubmitBar({
  session,
  busy = false,
  alreadySubmitted = false,
  onTakeOver,
  onEndSession,
  onSubmitted,
}: ReviewSubmitBarProps) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [submitting, setSubmitting] = useState(false);
  const [submittedKey, setSubmittedKey] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [zoomedShot, setZoomedShot] = useState(false);

  if (session.status !== 'ready-to-submit' || !session.applicationId || alreadySubmitted) {
    return null;
  }

  const currentKey = `${session.runId}:${session.applicationId}`;
  const isSubmitted = submittedKey === currentKey;

  async function handleConfirmSubmit() {
    if (submitting || isSubmitted) return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      const res = await api.submitBrowserSession(session.runId);
      if (!res?.ok) {
        setSubmitError(extractSubmitFailureMessage(res?.verification, t('agent.reviewSubmit.submitError')));
        return;
      }
      setSubmittedKey(currentKey);
      void qc.invalidateQueries({ queryKey: ['applications'] });
      void qc.invalidateQueries({ queryKey: ['agent-browser'] });
      onSubmitted?.();
    } catch (err) {
      setSubmitError(err instanceof Error && err.message ? err.message : t('agent.reviewSubmit.submitError'));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      role="region"
      aria-label={t('agent.reviewSubmit.barAria')}
      data-testid="review-submit-bar"
      className="sticky bottom-0 z-10 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border px-4 py-3 shadow-sm"
      style={{
        background: isSubmitted ? 'var(--color-success-bg)' : 'var(--color-surface)',
        borderColor: isSubmitted ? 'var(--color-success)' : 'var(--color-primary-border)',
      }}
    >
      {session.latestScreenshot && (
        <button
          type="button"
          onClick={() => setZoomedShot((z) => !z)}
          aria-label={t('agent.reviewSubmit.toggleScreenshotZoom')}
          aria-pressed={zoomedShot}
          data-testid="review-submit-screenshot"
          className="shrink-0 overflow-hidden rounded border border-border p-0"
          style={{ cursor: zoomedShot ? 'zoom-out' : 'zoom-in' }}
        >
          <img
            src={session.latestScreenshot}
            alt={t('agent.reviewSubmit.screenshotAlt')}
            style={{ height: zoomedShot ? '220px' : '48px', width: 'auto', display: 'block', transition: 'height 0.18s ease' }}
          />
        </button>
      )}
      <div className="min-w-0 flex-1 space-y-1">
        {isSubmitted ? (
          <p role="status" className="text-sm font-semibold" style={{ color: 'var(--color-success)' }}>
            {t('agent.reviewSubmit.submitted')}
          </p>
        ) : (
          <p className="text-sm font-semibold text-ink">
            {t('agent.reviewSubmit.prompt')}
          </p>
        )}
        {submitError && (
          <p role="alert" className="text-xs font-semibold" style={{ color: 'var(--color-error)' }}>
            {submitError}
          </p>
        )}
      </div>

      {!isSubmitted && (
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn-primary min-h-touch"
            disabled={submitting || busy}
            onClick={() => void handleConfirmSubmit()}
          >
            {submitting ? t('agent.reviewSubmit.submitting') : t('agent.reviewSubmit.confirmAndSubmit')}
          </button>
          {session.control === 'agent' && onTakeOver && (
            <button
              type="button"
              className="btn-secondary min-h-touch"
              disabled={submitting || busy}
              onClick={onTakeOver}
            >
              {t('agent.reviewSubmit.takeOver')}
            </button>
          )}
          {onEndSession && (
            <button
              type="button"
              className="btn-secondary min-h-touch"
              disabled={submitting || busy}
              onClick={onEndSession}
            >
              {t('agent.reviewSubmit.endSession')}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
