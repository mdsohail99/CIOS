import { useTranslation } from 'react-i18next';
import type { IntegrationSettingsModel } from '../hooks/use-integration-settings';
import type { SetConfirm } from '../types';

export type PrivacyTabProps = IntegrationSettingsModel & { setConfirm: SetConfirm };

export function PrivacyTab(props: PrivacyTabProps) {
  const { t } = useTranslation();
  const { exportData, deleteAllData, setConfirm } = props;
  return (
          <div className="space-y-6">
            <section className="card p-5" aria-labelledby="privacy">
              <h2 id="privacy" className="text-lg font-semibold text-ink">{t('settings.privacy.heading')}</h2>
              <p className="mt-1 max-w-2xl text-sm text-muted">{t('settings.privacy.intro')}</p>
              <div className="mt-4">
                <button type="button" className="btn-secondary" disabled={exportData.isPending} onClick={() => exportData.mutate()}>
                  {exportData.isPending ? t('common.exporting') : t('settings.privacy.exportButton')}
                </button>
              </div>
            </section>
            <section
              className="card p-5"
              aria-labelledby="privacy-danger"
              style={{ borderColor: 'var(--color-error)' }}
            >
              <h3 id="privacy-danger" className="text-base font-semibold" style={{ color: 'var(--color-error)' }}>
                {t('settings.privacy.dangerHeading')}
              </h3>
              <p className="mt-1 max-w-2xl text-sm text-muted">
                {t('settings.privacy.dangerBody')}
              </p>
              <div className="mt-4">
                <button
                  type="button"
                  className="btn-danger"
                  disabled={deleteAllData.isPending}
                  onClick={() => setConfirm({
                    title: t('settings.privacy.deleteTitle'),
                    body: t('settings.privacy.deleteBody'),
                    confirmLabel: t('settings.privacy.deleteButton'),
                    onConfirm: () => deleteAllData.mutate(),
                  })}
                >
                  {deleteAllData.isPending ? t('common.deleting') : t('settings.privacy.deleteButton')}
                </button>
              </div>
            </section>
          </div>
  );
}
