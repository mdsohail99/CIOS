import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { UiIcon } from './icons/ui-icon';
import {
  checkForUpdate,
  installUpdate,
  isDesktopRuntime,
  type AvailableUpdateInfo,
} from '../lib/desktop-updater';

export interface UpdateModalProps {
  open: boolean;
  onClose: () => void;
  currentVersion?: string;
  initialAvailable?: AvailableUpdateInfo | null;
}

type UpdateCheckStatus =
  | { kind: 'idle' }
  | { kind: 'checking' }
  | { kind: 'web-latest' }
  | { kind: 'desktop-latest' }
  | { kind: 'desktop-disabled' }
  | { kind: 'available'; version: string; body?: string | null }
  | { kind: 'installing'; version: string; body?: string | null }
  | { kind: 'error'; version: string; body?: string | null; message: string };

function initialStatusFor(initialAvailable?: AvailableUpdateInfo | null): UpdateCheckStatus {
  if (initialAvailable?.version) {
    return {
      kind: 'available',
      version: initialAvailable.version,
      body: initialAvailable.body ?? null,
    };
  }
  return { kind: 'idle' };
}

export function UpdateModal({ open, onClose, currentVersion, initialAvailable }: UpdateModalProps) {
  const { t } = useTranslation();
  const [status, setStatus] = useState<UpdateCheckStatus>(() => initialStatusFor(initialAvailable));
  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setStatus(initialStatusFor(initialAvailable));
    }
  }
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const previousActiveRef = useRef<HTMLElement | null>(null);
  const activeRunRef = useRef(0);
  const isOpenRef = useRef(open);
  const isInstalling = status.kind === 'installing';

  const handleClose = useCallback(() => {
    if (isInstalling) return;
    activeRunRef.current += 1;
    setStatus({ kind: 'idle' });
    onClose();
  }, [isInstalling, onClose]);

  useEffect(() => {
    isOpenRef.current = open;
    if (!open) return;
    previousActiveRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeBtnRef.current?.focus();
    return () => {
      isOpenRef.current = false;
      activeRunRef.current += 1;
      const target = previousActiveRef.current;
      previousActiveRef.current = null;
      if (target && typeof target.focus === 'function') {
        requestAnimationFrame(() => target.focus());
      }
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') handleClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [open, handleClose]);

  if (!open) return null;

  const isDesktop = isDesktopRuntime();
  const resolvedVersion = currentVersion?.trim() || initialAvailable?.currentVersion?.trim() || '1.0.0';

  async function handleCheckUpdates() {
    if (!isDesktop) {
      setStatus({ kind: 'web-latest' });
      return;
    }

    const runId = ++activeRunRef.current;
    setStatus({ kind: 'checking' });
    const result = await checkForUpdate();
    if (activeRunRef.current !== runId || !isOpenRef.current) return;

    if (result.kind === 'available') {
      setStatus({ kind: 'available', version: result.version, body: result.body ?? null });
      return;
    }
    if (result.kind === 'upToDate') {
      setStatus({ kind: 'desktop-latest' });
      return;
    }
    setStatus({ kind: 'desktop-disabled' });
  }

  async function handleInstallUpdate() {
    if (status.kind !== 'available' && status.kind !== 'error') return;
    const targetVersion = status.version;
    const targetBody = status.body ?? null;
    const runId = ++activeRunRef.current;
    setStatus({ kind: 'installing', version: targetVersion, body: targetBody });
    try {
      await installUpdate();
    } catch (err) {
      if (activeRunRef.current !== runId || !isOpenRef.current) return;
      const detail = err instanceof Error && err.message.trim()
        ? err.message.trim()
        : t('updateModal.installErrorFallback');
      setStatus({ kind: 'error', version: targetVersion, body: targetBody, message: detail });
    }
  }

  const updateBody =
    status.kind === 'available' || status.kind === 'installing' || status.kind === 'error'
      ? status.body
      : null;

  return (
    <div
      role="presentation"
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: 'var(--color-overlay)' }}
      onClick={(e) => {
        if (e.target === e.currentTarget) handleClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="update-modal-title"
        className="card w-full max-w-md p-5"
        style={{ background: 'var(--color-surface)' }}
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="update-modal-title" className="text-lg font-semibold text-ink">
              {t('updateModal.title')}
            </h2>
            <p className="mt-1 text-sm text-muted">
              {t('updateModal.subtitle')}
            </p>
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            disabled={isInstalling}
            onClick={handleClose}
            aria-label={t('updateModal.closeAria')}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border text-muted transition-colors hover:bg-surface-muted hover:text-ink disabled:opacity-50"
            style={{ background: 'var(--color-surface)' }}
          >
            <UiIcon name="close" size={16} />
          </button>
        </div>

        <dl className="mt-4 grid grid-cols-2 gap-3 rounded-lg border border-border bg-surface-muted p-3 text-sm">
          <div>
            <dt className="text-xs font-medium text-muted">{t('updateModal.currentVersionLabel')}</dt>
            <dd className="mt-0.5 font-semibold text-ink">v{resolvedVersion}</dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-muted">{t('updateModal.platformLabel')}</dt>
            <dd className="mt-0.5 font-semibold text-ink">
              {isDesktop ? t('updateModal.platformDesktop') : t('updateModal.platformWeb')}
            </dd>
          </div>
        </dl>

        {status.kind === 'web-latest' && (
          <div
            role="status"
            className="mt-4 rounded-lg border px-3 py-2.5 text-sm font-medium"
            style={{
              background: 'var(--color-success-bg)',
              color: 'var(--color-success)',
              borderColor: 'var(--color-success)',
            }}
          >
            {t('updateModal.webUpToDate')}
          </div>
        )}

        {status.kind === 'desktop-latest' && (
          <div
            role="status"
            className="mt-4 rounded-lg border px-3 py-2.5 text-sm font-medium"
            style={{
              background: 'var(--color-success-bg)',
              color: 'var(--color-success)',
              borderColor: 'var(--color-success)',
            }}
          >
            {t('updateModal.desktopUpToDate', { version: resolvedVersion })}
          </div>
        )}

        {status.kind === 'desktop-disabled' && (
          <div
            role="status"
            className="mt-4 rounded-lg border px-3 py-2.5 text-sm font-medium"
            style={{
              background: 'var(--color-warning-bg)',
              color: 'var(--color-warning)',
              borderColor: 'var(--color-warning)',
            }}
          >
            {t('updateModal.desktopDisabled')}
          </div>
        )}

        {(status.kind === 'available' || status.kind === 'installing') && (
          <div
            role="status"
            className="mt-4 rounded-lg border px-3 py-2.5 text-sm font-medium"
            style={{
              background: 'var(--color-info-bg)',
              color: 'var(--color-info)',
              borderColor: 'var(--color-primary-border)',
            }}
          >
            {status.kind === 'installing'
              ? t('updateModal.installing', { version: status.version })
              : t('updateModal.updateAvailable', { version: status.version })}
          </div>
        )}

        {status.kind === 'error' && (
          <div
            role="alert"
            className="mt-4 rounded-lg border px-3 py-2.5 text-sm font-medium"
            style={{
              background: 'var(--color-danger-bg, var(--color-warning-bg))',
              color: 'var(--color-danger, var(--color-warning))',
              borderColor: 'var(--color-danger, var(--color-warning))',
            }}
          >
            {t('updateModal.installError', { error: status.message })}
          </div>
        )}

        {updateBody && (
          <div className="mt-3 rounded-lg border border-border bg-surface-muted p-3 text-xs">
            <div className="font-semibold text-ink">{t('updateModal.releaseNotesLabel')}</div>
            <p className="mt-1 whitespace-pre-wrap text-muted">{updateBody}</p>
          </div>
        )}

        <div className="mt-5 flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            className="btn-secondary"
            disabled={isInstalling}
            onClick={handleClose}
          >
            {t('common.close')}
          </button>

          {status.kind === 'available' || status.kind === 'installing' || status.kind === 'error' ? (
            <>
              <button
                type="button"
                className="btn-secondary"
                disabled={isInstalling}
                onClick={() => {
                  void handleCheckUpdates();
                }}
              >
                {t('updateModal.checkButton')}
              </button>
              <button
                type="button"
                className="btn-primary"
                disabled={isInstalling}
                onClick={() => {
                  void handleInstallUpdate();
                }}
              >
                {isInstalling
                  ? t('updateModal.installingButton')
                  : t('updateModal.installButton', { version: status.version })}
              </button>
            </>
          ) : (
            <button
              type="button"
              className="btn-primary"
              disabled={status.kind === 'checking'}
              onClick={() => {
                void handleCheckUpdates();
              }}
            >
              {status.kind === 'checking'
                ? t('updateModal.checking')
                : t('updateModal.checkButton')}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
