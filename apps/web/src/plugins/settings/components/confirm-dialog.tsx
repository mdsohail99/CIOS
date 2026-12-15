import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';

/** Confirm dialog for every destructive action — nothing destructive runs without it. */
export function ConfirmDialog({ title, body, confirmLabel, onConfirm, onCancel }: {
  title: string; body: string; confirmLabel: string; onConfirm: () => void; onCancel: () => void;
}) {
  const { t } = useTranslation();
  const cancelRef = useRef<HTMLButtonElement>(null);
  useEffect(() => { cancelRef.current?.focus(); }, []);
  return (
    <div
      role="presentation" className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: 'var(--color-overlay)' }}
      onClick={(e) => { if (e.target === e.currentTarget) onCancel(); }}
      onKeyDown={(e) => { if (e.key === 'Escape') onCancel(); }}
    >
      <div role="alertdialog" aria-modal="true" aria-labelledby="confirm-title" aria-describedby="confirm-body" className="card w-full max-w-md p-5">
        <h2 id="confirm-title" className="text-lg font-semibold text-ink">{title}</h2>
        <p id="confirm-body" className="mt-2 text-sm text-muted">{body}</p>
        <div className="mt-4 flex flex-wrap justify-end gap-2">
          <button type="button" className="btn-secondary" ref={cancelRef} onClick={onCancel}>{t('common.cancel')}</button>
          <button type="button" className="btn-danger" onClick={() => { onConfirm(); onCancel(); }}>{confirmLabel}</button>
        </div>
      </div>
    </div>
  );
}
