import { useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { EmptyState, formatDate } from '@cios/design-system';
import { api, ApiError } from '../../../lib/api';
import type { Application } from '../../../lib/types';

export function TrashTab() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const headingId = useId();
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState('');
  const [errorMsg, setErrorMsg] = useState('');

  const canLoad = typeof api.listTrashedApplications === 'function';

  const trashQ = useQuery({
    queryKey: ['applications-trash'],
    queryFn: () => api.listTrashedApplications(),
    retry: false,
    enabled: canLoad,
  });

  const restoreMut = useMutation({
    mutationFn: (id: string) => api.restoreApplication(id),
    onMutate: () => {
      setStatusMsg('');
      setErrorMsg('');
    },
    onSuccess: () => {
      setStatusMsg(t('trash.restored'));
      void qc.invalidateQueries({ queryKey: ['applications'] });
      void qc.invalidateQueries({ queryKey: ['applications-trash'] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('trash.restoreFailed'));
    },
  });

  const permanentDeleteMut = useMutation({
    mutationFn: (id: string) => api.deleteApplication(id, { permanent: true }),
    onMutate: () => {
      setStatusMsg('');
      setErrorMsg('');
    },
    onSuccess: () => {
      setConfirmId(null);
      setStatusMsg(t('trash.deletedPermanently'));
      void qc.invalidateQueries({ queryKey: ['applications'] });
      void qc.invalidateQueries({ queryKey: ['applications-trash'] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('trash.deletePermanentFailed'));
    },
  });

  const items: Application[] = trashQ.data ?? [];

  return (
    <section aria-labelledby={headingId} className="mt-6" data-testid="trash-tab">
      <h2 id={headingId} className="text-lg font-semibold text-ink">
        {t('trash.heading')}
      </h2>
      <p className="mt-1 text-sm text-muted">{t('trash.intro')}</p>

      {statusMsg && (
        <p role="status" className="mt-3 text-sm font-semibold" style={{ color: 'var(--color-success)' }}>
          {statusMsg}
        </p>
      )}
      {errorMsg && (
        <p
          role="alert"
          className="mt-3 rounded border px-3 py-2 text-sm font-semibold break-words"
          style={{
            background: 'var(--color-error-bg)',
            color: 'var(--color-error)',
            borderColor: 'var(--color-border)',
          }}
        >
          {errorMsg}
        </p>
      )}

      {trashQ.isPending && canLoad ? (
        <p role="status" className="mt-4 text-sm text-muted">
          {t('trash.loading')}
        </p>
      ) : trashQ.isError ? (
        <p role="alert" className="mt-4 text-sm font-semibold" style={{ color: 'var(--color-error)' }}>
          {trashQ.error instanceof ApiError ? trashQ.error.message : t('trash.loadFailed')}
        </p>
      ) : items.length === 0 ? (
        <div className="mt-4">
          <EmptyState title={t('trash.emptyTitle')} body={t('trash.emptyBody')} />
        </div>
      ) : (
        <ul className="mt-4 space-y-3" aria-label={t('trash.listAria')}>
          {items.map((app) => {
            const isConfirming = confirmId === app.id;
            return (
              <li
                key={app.id}
                data-trash-id={app.id}
                className="card flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 flex-1">
                  <p className="font-semibold text-ink break-words">{app.job?.title ?? app.jobId}</p>
                  <p className="text-sm text-muted break-words">
                    {[
                      app.job?.company,
                      app.deletedAt ? t('trash.deletedOn', { date: formatDate(app.deletedAt) }) : null,
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                  </p>
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  <button
                    type="button"
                    className="btn-secondary min-h-touch text-xs"
                    disabled={restoreMut.isPending || permanentDeleteMut.isPending}
                    onClick={() => restoreMut.mutate(app.id)}
                  >
                    {restoreMut.isPending ? t('trash.restoring') : t('trash.restoreButton')}
                  </button>
                  {isConfirming ? (
                    <>
                      <button
                        type="button"
                        className="btn-danger min-h-touch text-xs"
                        disabled={permanentDeleteMut.isPending}
                        onClick={() => permanentDeleteMut.mutate(app.id)}
                      >
                        {permanentDeleteMut.isPending
                          ? t('trash.deletingPermanently')
                          : t('trash.confirmPermanentDelete')}
                      </button>
                      <button
                        type="button"
                        className="btn-ghost min-h-touch text-xs"
                        disabled={permanentDeleteMut.isPending}
                        onClick={() => setConfirmId(null)}
                      >
                        {t('common.cancel')}
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="btn-danger min-h-touch text-xs"
                      disabled={restoreMut.isPending || permanentDeleteMut.isPending}
                      onClick={() => setConfirmId(app.id)}
                    >
                      {t('trash.deletePermanentlyButton')}
                    </button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
