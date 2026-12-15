import { useCallback, useEffect, useId, useRef, useState, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import type { CustomJobDocumentOut } from '../../../lib/types';

export type CustomDocumentKind = 'resume' | 'cover_letter';

export interface UploadDocsDialogProps {
  open: boolean;
  jobId: string;
  jobLabel?: string;
  onClose: () => void;
  onUploaded?: (doc: CustomJobDocumentOut) => void;
  returnFocusRef?: RefObject<HTMLElement | null>;
}

const ALLOWED_EXTS = ['.pdf', '.docx', '.md', '.txt'];
const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;

function hasAllowedExtension(filename: string): boolean {
  const lower = filename.toLowerCase();
  return ALLOWED_EXTS.some((ext) => lower.endsWith(ext));
}

export function UploadDocsDialog({
  open,
  jobId,
  jobLabel,
  onClose,
  onUploaded,
  returnFocusRef,
}: UploadDocsDialogProps) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const titleId = useId();
  const fileInputId = useId();
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const previousActiveRef = useRef<HTMLElement | null>(null);

  const [kind, setKind] = useState<CustomDocumentKind>('resume');
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [validationErr, setValidationErr] = useState('');
  const [successMsg, setSuccessMsg] = useState('');

  const returnFocusRefLatest = useRef(returnFocusRef);

  useEffect(() => {
    returnFocusRefLatest.current = returnFocusRef;
  }, [returnFocusRef]);

  const handleClose = useCallback(() => {
    setSelectedFile(null);
    setValidationErr('');
    setSuccessMsg('');
    onClose();
  }, [onClose]);

  const uploadMut = useMutation({
    mutationFn: (payload: { file: File; docKind: CustomDocumentKind }) =>
      api.uploadJobDocument(jobId, payload.file, payload.docKind),
    onMutate: () => {
      setValidationErr('');
      setSuccessMsg('');
    },
    onSuccess: (doc, vars) => {
      setSuccessMsg(t('resume.uploadOverride.successToast', { name: vars.file.name }));
      setSelectedFile(null);
      void qc.invalidateQueries({ queryKey: ['cover-letters'] });
      void qc.invalidateQueries({ queryKey: ['resumes'] });
      onUploaded?.(doc);
    },
    onError: (err) => {
      setValidationErr(err instanceof ApiError ? err.message : t('resume.uploadOverride.uploadError'));
    },
  });

  useEffect(() => {
    if (!open) return;
    previousActiveRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButtonRef.current?.focus();
    return () => {
      const target = returnFocusRefLatest.current?.current ?? previousActiveRef.current;
      previousActiveRef.current = null;
      if (target && typeof target.focus === 'function') {
        requestAnimationFrame(() => target.focus());
      }
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !uploadMut.isPending) {
        e.preventDefault();
        e.stopPropagation();
        handleClose();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [open, handleClose, uploadMut.isPending]);

  if (!open) return null;

  const handleUpload = () => {
    setValidationErr('');
    setSuccessMsg('');
    if (!selectedFile) {
      setValidationErr(t('resume.uploadOverride.noFileError'));
      return;
    }
    if (!hasAllowedExtension(selectedFile.name)) {
      setValidationErr(t('resume.uploadOverride.invalidType'));
      return;
    }
    if (selectedFile.size > MAX_UPLOAD_BYTES) {
      setValidationErr(t('resume.uploadOverride.fileTooLarge'));
      return;
    }
    uploadMut.mutate({ file: selectedFile, docKind: kind });
  };

  const dialog = (
    <div
      className="fixed inset-0 z-[90] flex items-center justify-center p-3 sm:p-6 overflow-hidden"
      style={{ background: 'var(--color-overlay)' }}
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget && !uploadMut.isPending) handleClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="upload-docs-dialog"
        className="w-full max-w-lg rounded-lg border shadow-xl"
        style={{
          background: 'var(--color-surface)',
          borderColor: 'var(--color-border)',
          color: 'var(--color-body)',
        }}
      >
        <header
          className="flex items-start justify-between gap-3 border-b px-5 py-4"
          style={{ borderColor: 'var(--color-border)' }}
        >
          <div className="min-w-0">
            <h2 id={titleId} className="text-base font-bold text-ink">
              {t('resume.uploadOverride.title')}
            </h2>
            <p className="mt-0.5 text-xs text-muted break-words">
              {jobLabel
                ? t('resume.uploadOverride.subtitleWithJob', { job: jobLabel })
                : t('resume.uploadOverride.subtitle')}
            </p>
          </div>
          <button
            ref={closeButtonRef}
            type="button"
            className="btn-secondary min-h-touch min-w-[44px] shrink-0 text-xs"
            disabled={uploadMut.isPending}
            onClick={handleClose}
            aria-label={t('resume.uploadOverride.closeAria')}
          >
            {t('resume.uploadOverride.close')}
          </button>
        </header>

        <div className="space-y-4 px-5 py-4">
          <div>
            <span className="block text-sm font-semibold text-ink">
              {t('resume.uploadOverride.kindLabel')}
            </span>
            <div
              role="group"
              aria-label={t('resume.uploadOverride.kindLabel')}
              className="mt-2 inline-flex rounded-lg border border-border p-0.5"
              style={{ background: 'var(--color-surface-muted)' }}
            >
              <button
                type="button"
                aria-pressed={kind === 'resume'}
                disabled={uploadMut.isPending}
                className={`min-h-touch rounded-md px-3 py-1.5 text-xs font-semibold transition-colors ${
                  kind === 'resume' ? 'btn-primary' : 'btn-ghost'
                }`}
                onClick={() => setKind('resume')}
              >
                {t('resume.uploadOverride.kindResume')}
              </button>
              <button
                type="button"
                aria-pressed={kind === 'cover_letter'}
                disabled={uploadMut.isPending}
                className={`min-h-touch rounded-md px-3 py-1.5 text-xs font-semibold transition-colors ${
                  kind === 'cover_letter' ? 'btn-primary' : 'btn-ghost'
                }`}
                onClick={() => setKind('cover_letter')}
              >
                {t('resume.uploadOverride.kindCoverLetter')}
              </button>
            </div>
          </div>

          <div>
            <label htmlFor={fileInputId} className="block text-sm font-semibold text-ink">
              {t('resume.uploadOverride.fileLabel')}
            </label>
            <p className="mt-0.5 text-xs text-muted">{t('resume.uploadOverride.fileHint')}</p>
            <input
              id={fileInputId}
              type="file"
              accept=".pdf,.docx,.md,.txt"
              disabled={uploadMut.isPending}
              className="mt-2 block w-full text-xs text-ink file:me-3 file:rounded-lg file:border file:border-border file:bg-surface file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-ink"
              onChange={(e) => {
                const file = e.target.files?.[0] ?? null;
                setValidationErr('');
                setSuccessMsg('');
                if (file && !hasAllowedExtension(file.name)) {
                  setSelectedFile(null);
                  setValidationErr(t('resume.uploadOverride.invalidType'));
                  return;
                }
                if (file && file.size > MAX_UPLOAD_BYTES) {
                  setSelectedFile(null);
                  setValidationErr(t('resume.uploadOverride.fileTooLarge'));
                  return;
                }
                setSelectedFile(file);
              }}
            />
            {selectedFile && (
              <p className="mt-1.5 text-xs font-medium text-ink">
                {t('resume.uploadOverride.selectedFile', { name: selectedFile.name })}
              </p>
            )}
          </div>

          {validationErr && (
            <p
              role="alert"
              className="rounded border px-3 py-2 text-xs font-semibold"
              style={{
                background: 'var(--color-error-bg)',
                color: 'var(--color-error)',
                borderColor: 'var(--color-border)',
              }}
            >
              {validationErr}
            </p>
          )}

          {successMsg && (
            <p
              role="status"
              className="rounded border px-3 py-2 text-xs font-semibold"
              style={{
                background: 'var(--color-success-bg)',
                color: 'var(--color-success)',
                borderColor: 'var(--color-border)',
              }}
            >
              {successMsg}
            </p>
          )}
        </div>

        <footer
          className="flex flex-wrap items-center justify-end gap-2 border-t px-5 py-3"
          style={{ borderColor: 'var(--color-border)' }}
        >
          <button
            type="button"
            className="btn-secondary min-h-touch text-xs"
            disabled={uploadMut.isPending}
            onClick={handleClose}
          >
            {t('resume.uploadOverride.cancel')}
          </button>
          <button
            type="button"
            className="btn-primary min-h-touch text-xs"
            disabled={uploadMut.isPending || !selectedFile}
            onClick={handleUpload}
          >
            {uploadMut.isPending ? t('resume.uploadOverride.uploading') : t('resume.uploadOverride.uploadButton')}
          </button>
        </footer>
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(dialog, document.body) : dialog;
}
