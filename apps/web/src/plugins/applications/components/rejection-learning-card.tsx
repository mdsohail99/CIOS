import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import type { RejectionLearning } from '../../../lib/types';

export function RejectionLearningCard() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [msg, setMsg] = useState('');
  const [confirmAccept, setConfirmAccept] = useState<string | null>(null);

  /** The proposed rule in plain words — never a raw JSON blob. */
  function describeRule(rule: Record<string, unknown> | null): string {
    if (!rule || Object.keys(rule).length === 0) return t('rejectionLearning.noProfileChange');
    return Object.entries(rule)
      .map(([key, value]) => {
        const label = t(`rejectionLearning.rules.${key}`, { defaultValue: key.replace(/_/g, ' ') });
        const shown = Array.isArray(value) ? value.join(', ') : String(value);
        return `${label}: ${shown}`;
      })
      .join('; ');
  }

  const eventsQ = useQuery({ queryKey: ['rejection-learning'], queryFn: () => api.listRejectionLearning(), retry: false });
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['rejection-learning'] });
    void qc.invalidateQueries({ queryKey: ['settings'] });
  };
  const accept = useMutation({
    mutationFn: (id: string) => api.acceptRejectionLearning(id),
    onSuccess: () => { setConfirmAccept(null); setMsg(t('rejectionLearning.acceptedNotice')); invalidate(); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('rejectionLearning.acceptError')),
  });
  const dismiss = useMutation({
    mutationFn: (id: string) => api.dismissRejectionLearning(id),
    onSuccess: () => { setMsg(t('rejectionLearning.dismissedNotice')); invalidate(); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('rejectionLearning.dismissError')),
  });

  const pending: RejectionLearning[] = (eventsQ.data ?? []).filter((e) => e.status === 'pending');
  // Renders nothing when there is nothing to decide — an empty card is noise.
  if (eventsQ.isPending || pending.length === 0) return null;

  return (
    <section aria-labelledby="rejection-learning" className="card mt-6 p-5">
      <h2 id="rejection-learning" className="text-lg font-semibold text-ink">{t('rejectionLearning.heading')}</h2>
      <p className="mt-1 text-sm text-muted">
        {t('rejectionLearning.subtitle')}
      </p>
      {msg && <p role="status" className="mt-3 text-sm font-semibold">{msg}</p>}
      <ul className="mt-4 space-y-4">
        {pending.map((e) => (
          <li key={e.id} className="border-t border-subtle pt-4 first:border-t-0 first:pt-0">
            <p className="font-semibold text-ink">{t(`rejectionLearning.categories.${e.reasonCategory}`, { defaultValue: e.reasonCategory })}</p>
            {e.evidence && <p className="mt-1 text-sm text-muted break-words">{e.evidence}</p>}
            <p className="mt-2 text-sm break-words">
              <span className="font-semibold text-ink">{t('rejectionLearning.proposedChange')}</span>
              {describeRule(e.suggestedRule)}
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              {confirmAccept === e.id ? (
                <>
                  <button type="button" className="btn-primary" disabled={accept.isPending}
                    onClick={() => accept.mutate(e.id)}>
                    {t('rejectionLearning.acceptAndUpdate')}
                  </button>
                  <button type="button" className="btn-ghost" onClick={() => setConfirmAccept(null)}>{t('common.cancel')}</button>
                </>
              ) : (
                <>
                  <button type="button" className="btn-soft" onClick={() => setConfirmAccept(e.id)}>{t('rejectionLearning.accept')}</button>
                  <button type="button" className="btn-ghost" disabled={dismiss.isPending}
                    onClick={() => dismiss.mutate(e.id)}>{t('rejectionLearning.dismiss')}</button>
                </>
              )}
            </div>
            {confirmAccept === e.id && (
              <p className="mt-2 text-xs text-muted">
                {t('rejectionLearning.confirmHint')}
              </p>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
