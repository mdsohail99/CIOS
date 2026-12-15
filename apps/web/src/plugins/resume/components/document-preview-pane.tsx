import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';

export interface DocumentPreviewPaneProps {
  documentId: string;
  title?: string;
  revision?: number;
}

interface PreviewState {
  key: string;
  url: string | null;
  pageCount: number | null;
  error: string | null;
}

export function DocumentPreviewPane({ documentId, title, revision = 0 }: DocumentPreviewPaneProps) {
  const { t } = useTranslation();
  const [retryCount, setRetryCount] = useState(0);
  const [state, setState] = useState<PreviewState>({ key: '', url: null, pageCount: null, error: null });

  const requestKey = `${documentId}:${revision}:${retryCount}`;
  const isLoading = state.key !== requestKey;

  useEffect(() => {
    let active = true;
    let objectUrl: string | null = null;

    const loadPdf = typeof api.fetchDocumentPdfWithMeta === 'function'
      ? api.fetchDocumentPdfWithMeta(documentId)
      : api.fetchDocumentPdfBlob(documentId).then((blob) => ({ blob, pageCount: null }));

    loadPdf
      .then(({ blob, pageCount }) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setState({ key: requestKey, url: objectUrl, pageCount, error: null });
      })
      .catch((err: unknown) => {
        if (!active) return;
        const message = err instanceof ApiError ? err.message : '';
        setState({ key: requestKey, url: null, pageCount: null, error: message });
      });

    return () => {
      active = false;
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
        objectUrl = null;
      }
    };
  }, [documentId, requestKey]);

  if (isLoading) {
    return (
      <div
        role="status"
        className="flex h-[520px] w-full items-center justify-center rounded border border-border text-sm text-muted"
        style={{ background: 'var(--color-surface-muted)' }}
      >
        {t('resume.preview.loading')}
      </div>
    );
  }

  if (state.error !== null || !state.url) {
    return (
      <div
        role="alert"
        className="flex h-[520px] w-full flex-col items-center justify-center gap-3 rounded border border-border p-6 text-center"
        style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}
      >
        <p className="text-sm font-semibold">
          {state.error || t('resume.preview.loadError')}
        </p>
        <button
          type="button"
          className="btn-secondary min-h-touch text-xs"
          onClick={() => setRetryCount((c) => c + 1)}
        >
          {t('resume.preview.retry')}
        </button>
      </div>
    );
  }

  const fitsOnePage = state.pageCount === 1;

  return (
    <div data-testid="document-preview-pane" className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-semibold text-muted">
          {title ?? t('resume.preview.iframeTitle')}
        </span>
        {state.pageCount !== null && (
          <span
            data-testid="page-fit-pill"
            className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold tabular-nums"
            style={{
              background: fitsOnePage ? 'var(--color-success-bg)' : 'var(--color-warning-bg)',
              color: fitsOnePage ? 'var(--color-success)' : 'var(--color-warning)',
              borderColor: 'var(--color-border)',
            }}
          >
            {fitsOnePage
              ? t('resume.preview.pageFitSingle')
              : t('resume.preview.pageFitMulti', { count: state.pageCount })}
          </span>
        )}
      </div>
      <iframe
        title={title ?? t('resume.preview.iframeTitle')}
        src={state.url}
        className="h-[520px] w-full rounded border border-border"
      />
    </div>
  );
}
