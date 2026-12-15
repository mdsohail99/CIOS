import type { CSSProperties } from 'react';
import { useTranslation } from 'react-i18next';
import { useToastStore, type ToastTone } from '../store/toast-store';

const TONE_STYLE: Record<ToastTone, CSSProperties> = {
  success: {
    background: 'var(--color-success-bg)',
    color: 'var(--color-success)',
    borderColor: 'var(--color-success)',
  },
  info: {
    background: 'var(--color-surface)',
    color: 'var(--color-ink)',
    borderColor: 'var(--color-border)',
  },
  warning: {
    background: 'var(--color-warning-bg)',
    color: 'var(--color-warning)',
    borderColor: 'var(--color-warning)',
  },
  error: {
    background: 'var(--color-error-bg)',
    color: 'var(--color-error)',
    borderColor: 'var(--color-error)',
  },
};

export function ToastStack() {
  const { t } = useTranslation();
  const toasts = useToastStore((s) => s.toasts);
  const dismissToast = useToastStore((s) => s.dismissToast);

  if (toasts.length === 0) return null;

  return (
    <div
      aria-live="polite"
      aria-relevant="additions removals"
      data-testid="toast-stack"
      className="fixed bottom-4 end-4 z-50 flex max-w-sm flex-col gap-2"
    >
      {toasts.map((toast) => (
        <div
          key={toast.id}
          role={toast.tone === 'error' ? 'alert' : 'status'}
          className="flex items-start justify-between gap-3 rounded-lg border px-3.5 py-2.5 text-sm font-medium shadow-lg"
          style={TONE_STYLE[toast.tone]}
        >
          <span className="min-w-0 break-words">{toast.message}</span>
          <button
            type="button"
            className="shrink-0 rounded px-1.5 py-0.5 text-xs font-semibold"
            style={{ color: 'inherit' }}
            aria-label={t('common.close')}
            onClick={() => dismissToast(toast.id)}
          >
            ✕
          </button>
        </div>
      ))}
    </div>
  );
}
