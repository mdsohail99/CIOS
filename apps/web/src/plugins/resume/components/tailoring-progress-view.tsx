import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TailorProgressEvent } from '../../../lib/types';

function formatElapsedSeconds(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  return `${Math.floor(safe / 60)}:${String(safe % 60).padStart(2, '0')}`;
}

export const TAILORING_STEPS = [
  { key: 'plan', labelKey: 'tailoringProgress.steps.plan' },
  { key: 'rewrite', labelKey: 'tailoringProgress.steps.rewrite' },
  { key: 'verify', labelKey: 'tailoringProgress.steps.verify' },
  { key: 'judge', labelKey: 'tailoringProgress.steps.judge' },
  { key: 'complete', labelKey: 'tailoringProgress.steps.complete' },
] as const;

export function resolveTailorStepIndex(stage?: string | null): number {
  const normalized = (stage ?? '').trim().toLowerCase();
  if (!normalized || normalized.includes('plan') || normalized.includes('analy')) return 0;
  if (normalized.includes('rewrite') || normalized.includes('draft')) return 1;
  if (normalized.includes('verify') || normalized.includes('ground') || normalized.includes('provenance')) return 2;
  if (normalized.includes('judge') || normalized.includes('quality')) return 3;
  if (normalized.includes('complete') || normalized.includes('export') || normalized.includes('done')) return 4;
  return 0;
}

export interface TailoringProgressViewProps {
  event: TailorProgressEvent | null;
  error?: string | null;
  jobLabel?: string;
  onRetry?: () => void;
  onClose?: () => void;
  onCancel?: () => void;
  onRunInBackground?: () => void;
}

export function TailoringProgressView({
  event,
  error,
  jobLabel,
  onRetry,
  onClose,
  onCancel,
  onRunInBackground,
}: TailoringProgressViewProps) {
  const { t } = useTranslation();
  const isError = Boolean(error) || event?.stage === 'error';
  const errorText = error || (event?.stage === 'error' ? event.detail : '') || t('tailoringProgress.defaultError');
  const rawProgress = typeof event?.progress === 'number' && Number.isFinite(event.progress) ? event.progress : 0;
  const pct = Math.max(0, Math.min(100, Math.round(rawProgress)));
  const activeIdx = resolveTailorStepIndex(event?.stage);
  const isComplete = event?.stage === 'complete' && !isError;
  const detailText = event?.detail?.trim() || t('tailoringProgress.defaultDetail');
  const startedAtRef = useRef<number | null>(null);
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    if (isComplete || isError) return undefined;
    if (startedAtRef.current === null) startedAtRef.current = Date.now();
    const id = window.setInterval(() => {
      if (startedAtRef.current !== null) {
        setElapsedSec(Math.floor((Date.now() - startedAtRef.current) / 1000));
      }
    }, 1000);
    return () => window.clearInterval(id);
  }, [isComplete, isError]);

  return (
    <section
      className="card p-4 sm:p-5"
      aria-label={t('tailoringProgress.sectionAria')}
      data-testid="tailoring-progress-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-base font-semibold text-ink">
            {isError ? t('tailoringProgress.errorHeading') : isComplete ? t('tailoringProgress.completeHeading') : t('tailoringProgress.runningHeading')}
          </h3>
          {jobLabel && <p className="mt-0.5 text-xs text-muted truncate">{jobLabel}</p>}
        </div>
        <div className="flex items-center gap-2">
          <span
            data-testid="tailoring-elapsed"
            className="text-xs font-mono tabular-nums text-muted"
          >
            {formatElapsedSeconds(elapsedSec)}
          </span>
          <span
            className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold tabular-nums"
            style={{
              background: isError ? 'var(--color-error-bg)' : isComplete ? 'var(--color-success-bg)' : 'var(--color-surface-muted)',
              color: isError ? 'var(--color-error)' : isComplete ? 'var(--color-success)' : 'var(--color-ink)',
              borderColor: 'var(--color-border)',
            }}
          >
            {pct}%
          </span>
        </div>
      </div>

      <ol className="mt-3 flex flex-wrap gap-2" aria-label={t('tailoringProgress.stagesAria')}>
        {TAILORING_STEPS.map((step, idx) => {
          const isDone = isComplete || (!isError && idx < activeIdx);
          const isCurrent = !isComplete && !isError && idx === activeIdx;
          const badgeBg = isDone
            ? 'var(--color-success-bg)'
            : isCurrent
              ? 'var(--color-primary-subtle)'
              : 'var(--color-surface-muted)';
          const badgeColor = isDone
            ? 'var(--color-success)'
            : isCurrent
              ? 'var(--color-primary)'
              : 'var(--color-muted)';
          const borderColor = isCurrent ? 'var(--color-primary-border)' : 'var(--color-border)';

          return (
            <li
              key={step.key}
              aria-current={isCurrent ? 'step' : undefined}
              className="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold"
              style={{ background: badgeBg, color: badgeColor, borderColor }}
            >
              <span aria-hidden="true">{isDone ? '✓' : idx + 1}</span>
              <span>{t(step.labelKey)}</span>
            </li>
          );
        })}
      </ol>

      <div
        className="mt-3 h-2 w-full overflow-hidden rounded-full"
        style={{ background: 'var(--color-surface-muted)' }}
        role="progressbar"
        aria-label={t('tailoringProgress.sectionAria')}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        aria-valuetext={`${t(TAILORING_STEPS[activeIdx].labelKey)}, ${pct}%`}
      >
        <div
          className="h-full rounded-full transition-all duration-200"
          style={{
            width: `${pct}%`,
            background: isError
              ? 'var(--color-error)'
              : isComplete
                ? 'var(--color-success)'
                : 'var(--color-primary)',
          }}
        />
      </div>

      <div className="mt-3 min-h-[2.75rem]">
        {isError ? (
          <div
            role="alert"
            className="rounded border p-3 text-sm"
            style={{
              background: 'var(--color-error-bg)',
              color: 'var(--color-error)',
              borderColor: 'var(--color-border)',
            }}
          >
            <p className="font-semibold">{errorText}</p>
            {(onRetry || onClose) && (
              <div className="mt-2 flex flex-wrap gap-2">
                {onRetry && (
                  <button type="button" className="btn-secondary min-h-touch text-xs" onClick={onRetry}>
                    {t('tailoringProgress.retryButton')}
                  </button>
                )}
                {onClose && (
                  <button type="button" className="btn-secondary min-h-touch text-xs" onClick={onClose}>
                    {t('common.close')}
                  </button>
                )}
              </div>
            )}
          </div>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-body" aria-live="polite" aria-atomic="true">
              {detailText}
            </p>
            {!isComplete && (onRunInBackground || onCancel) && (
              <div className="flex flex-wrap gap-2">
                {onRunInBackground && (
                  <button type="button" className="btn-ghost min-h-touch text-xs" onClick={onRunInBackground}>
                    {t('tailoringProgress.runInBackground')}
                  </button>
                )}
                {onCancel && (
                  <button type="button" className="btn-secondary min-h-touch text-xs" onClick={onCancel}>
                    {t('common.cancel')}
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
