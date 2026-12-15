import { useState, type CSSProperties, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import type { EmailAccount } from '@cios/shared-types';
import { formatDate } from '@cios/design-system';
import { ApiError } from '../../../lib/api';
import { BrandLogo } from '../../../components/icons/brand-logo';
import type { IntegrationSettingsModel } from '../hooks/use-integration-settings';
import type { SettingsQueries } from '../hooks/use-settings-queries';
import type { SetConfirm } from '../types';

export type EmailTabProps = IntegrationSettingsModel & {
  queries: SettingsQueries;
  setConfirm: SetConfirm;
};

function accountBadgeStyle(account: EmailAccount): CSSProperties {
  if (account.needsReconnect || account.status === 'reconnect_required') {
    return { background: 'var(--color-warning-bg)', color: 'var(--color-warning)' };
  }
  if (account.isConnected) {
    return { background: 'var(--color-success-bg)', color: 'var(--color-success)' };
  }
  if (account.error || account.status === 'error') {
    return { background: 'var(--color-error-bg)', color: 'var(--color-error)' };
  }
  return {
    background: 'var(--color-surface-muted)',
    color: 'var(--color-muted)',
    border: '1px solid var(--color-border)',
  };
}

function providerDisplayName(provider: string): string {
  const normalized = provider.trim().toLowerCase();
  if (normalized === 'gmail') return 'Gmail';
  if (normalized === 'outlook') return 'Outlook';
  if (normalized === 'imap') return 'IMAP';
  return provider;
}

export function EmailTab(props: EmailTabProps) {
  const { t } = useTranslation();
  const {
    connectGmail,
    disconnectGmail,
    connectCalendar,
    disconnectCalendar,
    connectOutlook,
    connectImap,
    syncEmailAccount,
    testImapAccount,
    disconnectEmailAccount,
    setConfirm,
  } = props;
  const { gmailQ, calendarQ, emailAccountsQ } = props.queries;

  const [imapEmail, setImapEmail] = useState('');
  const [imapHost, setImapHost] = useState('');
  const [imapPort, setImapPort] = useState('993');
  const [imapMailbox, setImapMailbox] = useState('INBOX');
  const [imapPassword, setImapPassword] = useState('');
  const [imapError, setImapError] = useState('');
  const [imapSuccess, setImapSuccess] = useState('');

  const accounts = emailAccountsQ.data?.items ?? [];

  async function handleConnectImap(e: FormEvent) {
    e.preventDefault();
    setImapError('');
    setImapSuccess('');

    const trimmedEmail = imapEmail.trim();
    const trimmedHost = imapHost.trim();
    const trimmedMailbox = imapMailbox.trim() || 'INBOX';
    const parsedPort = Number.parseInt(imapPort.trim(), 10);
    const passwordValue = imapPassword;

    // Write-only secret: clear immediately on submit so it never remains in state.
    setImapPassword('');

    if (!trimmedEmail || !trimmedEmail.includes('@')) {
      setImapError(t('email.imapInvalidEmail'));
      return;
    }
    if (!trimmedHost) {
      setImapError(t('email.imapMissingHost'));
      return;
    }
    if (!Number.isFinite(parsedPort) || parsedPort < 1 || parsedPort > 65535) {
      setImapError(t('email.imapInvalidPort'));
      return;
    }
    if (!passwordValue) {
      setImapError(t('email.imapMissingPassword'));
      return;
    }

    try {
      const created = await connectImap.mutateAsync({
        email: trimmedEmail,
        host: trimmedHost,
        port: parsedPort,
        useSsl: true,
        mailbox: trimmedMailbox,
        password: passwordValue,
      });
      setImapEmail('');
      setImapHost('');
      setImapPort('993');
      setImapMailbox('INBOX');
      setImapSuccess(t('email.imapConnectedSuccess', { email: created.email }));
    } catch (err) {
      const rawMessage = err instanceof ApiError ? err.message : t('email.imapConnectFailed');
      const safeMessage = passwordValue ? rawMessage.split(passwordValue).join('[redacted]') : rawMessage;
      setImapError(safeMessage);
    }
  }

  return (
    <div className="min-w-0 space-y-6">
      <section className="card min-w-0 p-5" aria-labelledby="gmail">
        <div className="flex min-w-0 items-center gap-2.5">
          <BrandLogo name="gmail" size={20} />
          <h2 id="gmail" className="text-lg font-semibold text-ink">{t('email.gmailHeading')}</h2>
        </div>
        <p className="mt-1 text-sm text-muted">
          {t('email.gmailIntro')}
        </p>
        {gmailQ.isPending ? (
          <p role="status" className="mt-3 text-sm">{t('email.loadingGmail')}</p>
        ) : gmailQ.isError ? (
          <p className="mt-3 text-sm text-muted">{t('email.gmailLoadError')}</p>
        ) : gmailQ.data?.connected ? (
          <>
            <p className="mt-3 text-sm">
              <strong className="text-ink">{t('common.connected')}.</strong>{' '}
              <span className="text-muted">
                {t('email.gmailConnectedDesc', { minutes: gmailQ.data.syncIntervalMinutes })}
              </span>
            </p>
            {gmailQ.data.sendEnabled ? (
              <p className="mt-2 text-sm">
                <strong className="text-ink">{t('email.sendingAllowedTitle')}</strong>{' '}
                <span className="text-muted">{t('email.sendingAllowedDesc')}</span>
              </p>
            ) : (
              <p className="mt-2 text-sm">
                <strong className="text-ink">{t('email.sendingNotAllowedTitle')}</strong>{' '}
                <span className="text-muted">
                  {t('email.sendingNotAllowedDesc')}
                </span>
              </p>
            )}
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className="btn-danger"
                disabled={disconnectGmail.isPending}
                onClick={() =>
                  setConfirm({
                    title: t('email.disconnectGmailTitle'),
                    body: t('email.disconnectGmailBody'),
                    confirmLabel: t('email.disconnectGmail'),
                    onConfirm: () => disconnectGmail.mutate(),
                  })
                }
              >
                {t('email.disconnectGmail')}
              </button>
            </div>
          </>
        ) : (
          <>
            <p className="mt-3 text-sm">
              <strong className="text-ink">{t('common.notConnected')}.</strong>{' '}
              <span className="text-muted">
                {t('email.gmailNotConnectedDesc')}
              </span>
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className="btn-primary"
                disabled={connectGmail.isPending}
                onClick={() => connectGmail.mutate()}
              >
                {connectGmail.isPending ? t('email.openingGoogle') : t('email.connectGmail')}
              </button>
            </div>
          </>
        )}

        <h3 className="mt-6 text-base font-semibold text-ink">{t('email.calendarHeading')}</h3>
        <p className="mt-1 text-sm text-muted">
          {t('email.calendarIntro', {
            reminder: calendarQ.data ? t('email.calendarReminderMinutes', { minutes: calendarQ.data.reminderMinutes }) : '',
          })}
        </p>
        {calendarQ.isPending ? (
          <p role="status" className="mt-3 text-sm">{t('email.loadingCalendar')}</p>
        ) : calendarQ.isError || !calendarQ.data ? (
          <p className="mt-3 text-sm text-muted">{t('email.calendarLoadError')}</p>
        ) : calendarQ.data.googleConnected ? (
          <>
            <p className="mt-3 text-sm">
              <strong className="text-ink">{t('common.connected')}.</strong>{' '}
              <span className="text-muted">{t('email.calendarConnectedDesc')}</span>
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className="btn-danger"
                disabled={disconnectCalendar.isPending}
                onClick={() =>
                  setConfirm({
                    title: t('email.disconnectCalendarTitle'),
                    body: t('email.disconnectCalendarBody'),
                    confirmLabel: t('email.disconnectCalendar'),
                    onConfirm: () => disconnectCalendar.mutate(),
                  })
                }
              >
                {t('email.disconnectCalendar')}
              </button>
            </div>
          </>
        ) : (
          <>
            <p className="mt-3 text-sm">
              <strong className="text-ink">{t('common.notConnected')}.</strong>{' '}
              <span className="text-muted">{t('email.calendarNotConnectedDesc')}</span>
            </p>
            {calendarQ.data.mcpConnected && (
              <p className="mt-2 text-sm text-muted">
                {t('email.calendarMcpNote')}
              </p>
            )}
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className="btn-primary"
                disabled={connectCalendar.isPending}
                onClick={() => connectCalendar.mutate()}
              >
                {connectCalendar.isPending ? t('email.openingGoogle') : t('email.connectCalendar')}
              </button>
            </div>
          </>
        )}
      </section>

      <section className="card min-w-0 p-5" aria-labelledby="secondary-email-heading">
        <h2 id="secondary-email-heading" className="text-lg font-semibold text-ink">
          {t('email.secondaryHeading')}
        </h2>
        <p className="mt-1 text-sm text-muted">
          {t('email.secondaryIntro')}
        </p>

        <div className="mt-4 grid min-w-0 gap-5 lg:grid-cols-2">
          <div
            className="flex min-w-0 flex-col justify-between rounded-lg border border-border p-4"
            style={{ background: 'var(--color-surface-muted)' }}
          >
            <div className="min-w-0">
              <div className="flex min-w-0 items-center gap-2.5">
                <BrandLogo name="outlook" size={20} />
                <h3 className="text-base font-semibold text-ink">{t('email.outlookHeading')}</h3>
              </div>
              <p className="mt-1.5 text-sm text-muted">
                {t('email.outlookIntro')}
              </p>
            </div>
            <div className="mt-4 flex flex-wrap gap-2">
              <button
                type="button"
                className="btn-primary min-h-touch"
                disabled={connectOutlook.isPending}
                onClick={() => connectOutlook.mutate()}
              >
                {connectOutlook.isPending ? t('email.openingMicrosoft') : t('email.connectOutlook')}
              </button>
            </div>
          </div>

          <div
            className="min-w-0 rounded-lg border border-border p-4"
            style={{ background: 'var(--color-surface-muted)' }}
          >
            <div className="flex min-w-0 items-center gap-2.5">
              <BrandLogo name="imap" size={20} />
              <h3 className="text-base font-semibold text-ink">{t('email.imapHeading')}</h3>
            </div>
            <p className="mt-1.5 text-sm text-muted">
              {t('email.imapIntro')}
            </p>

            {imapSuccess && (
              <p
                role="status"
                className="mt-3 rounded-lg border border-border px-3 py-2 text-sm font-medium text-ink"
                style={{ background: 'var(--color-primary-subtle)' }}
              >
                {imapSuccess}
              </p>
            )}
            {imapError && (
              <p
                role="alert"
                className="mt-3 rounded-lg border border-border px-3 py-2 text-sm font-medium"
                style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}
              >
                {imapError}
              </p>
            )}

            <form className="mt-4 space-y-3" onSubmit={(e) => void handleConnectImap(e)} noValidate>
              <div className="grid min-w-0 gap-3 sm:grid-cols-2">
                <div className="min-w-0">
                  <label htmlFor="imap-email" className="text-sm font-semibold text-ink">
                    {t('email.emailLabel')}
                  </label>
                  <input
                    id="imap-email"
                    dir="ltr"
                    className="input mt-1 min-w-0"
                    type="email"
                    value={imapEmail}
                    onChange={(e) => setImapEmail(e.target.value)}
                    placeholder="you@domain.com"
                    autoComplete="email"
                    required
                  />
                </div>
                <div className="min-w-0">
                  <label htmlFor="imap-host" className="text-sm font-semibold text-ink">
                    {t('email.imapHostLabel')}
                  </label>
                  <input
                    id="imap-host"
                    dir="ltr"
                    className="input mt-1 min-w-0"
                    type="text"
                    value={imapHost}
                    onChange={(e) => setImapHost(e.target.value)}
                    placeholder="imap.fastmail.com"
                    autoComplete="off"
                    required
                  />
                </div>
              </div>

              <div className="grid min-w-0 gap-3 sm:grid-cols-2">
                <div className="min-w-0">
                  <label htmlFor="imap-port" className="text-sm font-semibold text-ink">
                    {t('email.portLabel')}
                  </label>
                  <input
                    id="imap-port"
                    dir="ltr"
                    className="input mt-1 min-w-0"
                    type="number"
                    min={1}
                    max={65535}
                    value={imapPort}
                    onChange={(e) => setImapPort(e.target.value)}
                    required
                  />
                </div>
                <div className="min-w-0">
                  <label htmlFor="imap-mailbox" className="text-sm font-semibold text-ink">
                    {t('email.mailboxLabel')}
                  </label>
                  <input
                    id="imap-mailbox"
                    dir="ltr"
                    className="input mt-1 min-w-0"
                    type="text"
                    value={imapMailbox}
                    onChange={(e) => setImapMailbox(e.target.value)}
                    placeholder={t('email.mailboxPlaceholder')}
                    autoComplete="off"
                  />
                </div>
              </div>

              <div className="min-w-0">
                <label htmlFor="imap-password" className="text-sm font-semibold text-ink">
                  {t('email.appPasswordLabel')}
                </label>
                <input
                  id="imap-password"
                  dir="ltr"
                  className="input mt-1 min-w-0"
                  type="password"
                  value={imapPassword}
                  onChange={(e) => setImapPassword(e.target.value)}
                  placeholder={t('email.appPasswordPlaceholder')}
                  autoComplete="new-password"
                  required
                />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                <span className="text-xs font-medium text-muted">
                  {t('email.tlsRequired')}
                </span>
                <button
                  type="submit"
                  className="btn-primary min-h-touch"
                  disabled={connectImap.isPending}
                >
                  {connectImap.isPending ? t('common.connecting') : t('email.connectImap')}
                </button>
              </div>
            </form>
          </div>
        </div>
      </section>

      <section className="card min-w-0 p-5" aria-labelledby="connected-accounts-heading">
        <h2 id="connected-accounts-heading" className="text-lg font-semibold text-ink">
          {t('email.connectedAccountsHeading')}
        </h2>
        <p className="mt-1 text-sm text-muted">
          {t('email.connectedAccountsIntro')}
        </p>

        {emailAccountsQ.isPending ? (
          <p role="status" className="mt-3 text-sm text-muted">{t('email.loadingAccounts')}</p>
        ) : emailAccountsQ.isError ? (
          <p role="alert" className="mt-3 text-sm text-muted">
            {t('email.accountsLoadError')}
          </p>
        ) : accounts.length === 0 ? (
          <div
            className="mt-4 rounded-lg border border-dashed border-border p-4 text-center text-sm text-muted"
            style={{ background: 'var(--color-surface-muted)' }}
          >
            {t('email.noSecondaryAccounts')}
          </div>
        ) : (
          <ul className="mt-4 space-y-3">
            {accounts.map((account) => {
              const badgeStyle = accountBadgeStyle(account);
              const badgeLabel = account.needsReconnect || account.status === 'reconnect_required'
                ? t('email.reconnectNeeded')
                : account.isConnected
                  ? t('common.connected')
                  : account.error || account.status === 'error'
                    ? t('common.error')
                    : t('email.disconnected');
              const providerLabel = providerDisplayName(account.provider);
              const isImap = account.provider.trim().toLowerCase() === 'imap';
              return (
                <li
                  key={account.id}
                  className="flex min-w-0 flex-col justify-between gap-3 rounded-lg border border-border p-4 sm:flex-row sm:items-center"
                  style={{ background: 'var(--color-surface)' }}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <BrandLogo name={account.provider} size={18} />
                      <span className="text-xs font-semibold text-muted">{providerLabel}</span>
                      <span dir="ltr" className="min-w-0 break-all font-semibold text-ink">{account.email}</span>
                      <span
                        className="inline-flex shrink-0 items-center rounded-full px-2.5 py-0.5 text-xs font-semibold"
                        style={badgeStyle}
                      >
                        {badgeLabel}
                      </span>
                    </div>
                    <p className="mt-1 text-xs text-muted break-words">
                      {account.lastSynced
                        ? t('email.lastSynced', { date: formatDate(account.lastSynced) })
                        : t('email.neverSynced')}
                      {isImap && account.imapHost ? ` · ${account.imapHost}${account.imapPort ? `:${account.imapPort}` : ''}` : ''}
                    </p>
                    {account.error && (
                      <p className="mt-1 text-xs font-medium break-words" style={{ color: 'var(--color-error)' }}>
                        {account.error}
                      </p>
                    )}
                  </div>

                  <div className="flex shrink-0 flex-wrap items-center gap-2">
                    <button
                      type="button"
                      className="btn-soft min-h-touch"
                      disabled={syncEmailAccount.isPending}
                      onClick={() => syncEmailAccount.mutate(account.id)}
                    >
                      {t('email.syncNow')}
                    </button>
                    {isImap && (
                      <button
                        type="button"
                        className="btn-secondary min-h-touch"
                        disabled={testImapAccount.isPending}
                        onClick={() => testImapAccount.mutate(account.id)}
                      >
                        {t('email.testConnection')}
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn-danger min-h-touch"
                      disabled={disconnectEmailAccount.isPending}
                      onClick={() =>
                        setConfirm({
                          title: t('email.disconnectAccountTitle', { email: account.email }),
                          body: t('email.disconnectAccountBody', { email: account.email, provider: providerLabel }),
                          confirmLabel: t('common.disconnect'),
                          onConfirm: () => disconnectEmailAccount.mutate(account.id),
                        })
                      }
                    >
                      {t('common.disconnect')}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
