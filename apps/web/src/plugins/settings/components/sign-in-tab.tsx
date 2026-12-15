import { useTranslation } from 'react-i18next';
import type { SignInSettingsModel } from '../hooks/use-sign-in-settings';
import type { SettingsQueries } from '../hooks/use-settings-queries';
import type { SectionId } from '../constants';
import type { SetConfirm } from '../types';

export type SignInTabProps = SignInSettingsModel & { queries: SettingsQueries; savedSection: SectionId | null; setConfirm: SetConfirm };

export function SignInTab(props: SignInTabProps) {
  const { t } = useTranslation();
  const { authProvider, setAuthProvider, authDirty, markAuthDirty, saveAuthProvider, savedSection } = props;
  const { authProviderQ, me } = props.queries;
  const statusLabel = authProviderQ.data?.status === 'configured'
    ? t('settings.signIn.statusConfigured')
    : authProviderQ.data?.status === 'not_configured'
      ? t('settings.signIn.statusNotConfigured')
      : t('settings.signIn.statusNeedsAttention');
  return (
    <section className="card p-5" aria-labelledby="sign-in">
      <h2 id="sign-in" className="text-lg font-semibold text-ink">{t('settings.signIn.heading')}</h2>
      <p className="mt-1 text-sm text-muted">{t('settings.signIn.intro')}</p>
      {authProviderQ.isPending ? <p role="status" className="mt-3 text-sm">{t('settings.signIn.loading')}</p>
        : authProviderQ.isError || !authProviderQ.data ? <p className="mt-3 text-sm text-muted">{t('settings.signIn.loadError')}</p>
        : (<>
          <p className="mt-3 text-sm"><strong className="text-ink">{t('settings.signIn.statusPrefix', { status: statusLabel })}</strong> <span className="text-muted">{authProviderQ.data.detail}</span></p>
          <p className="mt-1 text-sm text-muted">{authProviderQ.data.source === 'setup' ? t('settings.signIn.chosenSetup') : authProviderQ.data.source === 'environment' ? t('settings.signIn.chosenEnv') : t('settings.signIn.chosenDefault')}</p>
          {me.data && me.data.canManageInstall === false && <p className="mt-2 text-sm text-muted">{t('settings.signIn.ownerOnlyNotice')}</p>}
          <fieldset className="mt-4" disabled={me.data?.canManageInstall === false}>
            <legend className="text-sm font-semibold text-ink">{t('settings.signIn.providerLegend')}</legend>
            <div className="mt-2 flex flex-wrap gap-3">
              <label className="flex min-h-touch items-center gap-2 rounded-lg border border-border px-4 text-sm font-semibold">
                <input
                  type="radio"
                  name="auth-provider"
                  value="local"
                  checked={authProvider === 'local'}
                  onChange={() => { setAuthProvider('local'); markAuthDirty(); }}
                  className="h-5 w-5"
                />
                {' '}{t('settings.signIn.localDefault')}
              </label>
            </div>
            <p className="mt-3 text-sm text-muted">{t('settings.signIn.localDescription')}</p>
            <p className="mt-2 text-xs text-muted">{t('settings.signIn.ssoComingSoon')}</p>
          </fieldset>
          <div className="mt-6 flex flex-wrap items-center gap-3">
            <button type="button" className="btn-primary" onClick={() => saveAuthProvider.mutate()} disabled={saveAuthProvider.isPending || !authDirty || me.data?.canManageInstall === false}>{saveAuthProvider.isPending ? t('common.saving') : t('settings.signIn.saveSignIn')}</button>
            {savedSection === 'sign-in' && <p role="status" className="text-sm font-semibold" style={{ color: 'var(--color-success)' }}>{t('common.saved')}</p>}
            {authDirty && savedSection !== 'sign-in' && <p className="text-sm text-muted">{t('common.unsavedChanges')}</p>}
          </div>
        </>)}
    </section>
  );
}
