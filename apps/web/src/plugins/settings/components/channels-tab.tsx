import { useState, type CSSProperties } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import type { ChannelPreference, WhatsAppAdapter } from '@cios/shared-types';
import { ApiError } from '../../../lib/api';
import { BrandLogo } from '../../../components/icons/brand-logo';
import {
  useChannelStatus,
  useDeleteTelegramToken,
  useDisconnectWhatsApp,
  usePairWhatsApp,
  useTestTelegramChannel,
  useUpdateTelegramConfig,
  useUpdateWhatsAppConfig,
  useWhatsAppPairing,
} from '../../channels/hooks/use-channels';

function statusBadgeStyle(tone: 'success' | 'info' | 'muted'): CSSProperties {
  if (tone === 'success') {
    return { background: 'var(--color-success-bg)', color: 'var(--color-success)' };
  }
  if (tone === 'info') {
    return { background: 'var(--color-info-bg)', color: 'var(--color-info)' };
  }
  return {
    background: 'var(--color-surface-muted)',
    color: 'var(--color-muted)',
    border: '1px solid var(--color-border)',
  };
}

function whatsappBadgeStyle(state: string, configured: boolean): CSSProperties {
  const normalized = state.toLowerCase();
  if (normalized === 'connected') {
    return statusBadgeStyle('success');
  }
  if (normalized === 'pairing') {
    return statusBadgeStyle('info');
  }
  if (configured || normalized === 'configured') {
    return statusBadgeStyle('success');
  }
  return statusBadgeStyle('muted');
}

function normalizeDefaultChannel(value: string | undefined): ChannelPreference {
  if (value === 'telegram' || value === 'whatsapp') return value;
  return 'auto';
}

function normalizeWhatsAppAdapter(value: string | undefined): WhatsAppAdapter {
  return value === 'meta_cloud' ? 'meta_cloud' : 'playwright';
}

export function ChannelsTab() {
  const { t } = useTranslation();
  const statusQ = useChannelStatus();
  const data = statusQ.data;

  const [defaultChannelDraft, setDefaultChannelDraft] = useState<ChannelPreference | null>(null);
  const [allowedUserIdDraft, setAllowedUserIdDraft] = useState<string | null>(null);
  const [chatIdDraft, setChatIdDraft] = useState<string | null>(null);
  const [botToken, setBotToken] = useState('');

  const [adapterDraft, setAdapterDraft] = useState<WhatsAppAdapter | null>(null);
  const [allowedJidDraft, setAllowedJidDraft] = useState<string | null>(null);
  const [phoneNumberIdDraft, setPhoneNumberIdDraft] = useState<string | null>(null);
  const [accessToken, setAccessToken] = useState('');

  const [statusMessage, setStatusMessage] = useState('');
  const [errorMessage, setErrorMessage] = useState('');

  const defaultChannel = defaultChannelDraft ?? normalizeDefaultChannel(data?.defaultChannel);
  const allowedUserId = allowedUserIdDraft ?? (data?.telegram.allowedUserId ?? '');
  const chatId = chatIdDraft ?? (data?.telegram.chatId ?? '');

  const adapter = adapterDraft ?? normalizeWhatsAppAdapter(data?.whatsapp.adapter);
  const allowedJid = allowedJidDraft ?? (data?.whatsapp.allowedJid ?? '');
  const phoneNumberId = phoneNumberIdDraft ?? (data?.whatsapp.phoneNumberId ?? '');

  const pairingQ = useWhatsAppPairing(
    Boolean(data) && normalizeWhatsAppAdapter(data?.whatsapp?.adapter) === 'playwright',
  );

  const updateTelegram = useUpdateTelegramConfig();
  const deleteTelegramToken = useDeleteTelegramToken();
  const testTelegram = useTestTelegramChannel();
  const updateWhatsApp = useUpdateWhatsAppConfig();
  const pairWhatsApp = usePairWhatsApp();
  const disconnectWhatsApp = useDisconnectWhatsApp();

  if (statusQ.isPending) {
    return (
      <section className="card min-w-0 p-5" aria-labelledby="channels-heading">
        <h2 id="channels-heading" className="text-lg font-semibold text-ink">{t('channels.heading')}</h2>
        <p role="status" className="mt-3 text-sm text-muted">{t('channels.loading')}</p>
      </section>
    );
  }

  const isDisabledPlugin =
    statusQ.isError &&
    statusQ.error instanceof ApiError &&
    (statusQ.error.status === 403 || statusQ.error.code === 'PLUGIN_DISABLED');

  if (isDisabledPlugin) {
    return (
      <section className="card min-w-0 p-5" aria-labelledby="channels-heading">
        <h2 id="channels-heading" className="text-lg font-semibold text-ink">{t('channels.heading')}</h2>
        <div
          role="status"
          className="mt-3 rounded-lg border border-border px-4 py-3 text-sm"
          style={{ background: 'var(--color-warning-bg)', color: 'var(--color-warning)' }}
        >
          <p className="font-semibold">{t('channels.disabledTitle')}</p>
          <p className="mt-1">
            {t('channels.disabledBody')}
          </p>
          <Link to="/settings/automation" className="btn-secondary mt-3 min-h-touch">
            {t('channels.goToAutomation')}
          </Link>
        </div>
      </section>
    );
  }

  if (statusQ.isError || !data) {
    return (
      <section className="card min-w-0 p-5" aria-labelledby="channels-heading">
        <h2 id="channels-heading" className="text-lg font-semibold text-ink">{t('channels.heading')}</h2>
        <p role="alert" className="mt-3 text-sm text-muted">
          {t('channels.loadError')}
        </p>
        <button
          type="button"
          className="btn-secondary mt-3 min-h-touch"
          onClick={() => void statusQ.refetch()}
        >
          {t('common.retry')}
        </button>
      </section>
    );
  }

  const tg = data.telegram;
  const wa = data.whatsapp;
  const waEffectiveState = pairingQ.data?.state || wa.state;
  const waStyle = whatsappBadgeStyle(waEffectiveState, wa.configured);
  const pairingDetail = pairingQ.data?.detail || wa.detail;

  async function handleSaveDefaultChannel() {
    setStatusMessage('');
    setErrorMessage('');
    try {
      await updateTelegram.mutateAsync({ defaultChannel });
      setDefaultChannelDraft(null);
      setStatusMessage(t('channels.defaultUpdated', { channel: defaultChannel }));
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : t('channels.defaultUpdateFailed'));
    }
  }

  async function handleSaveTelegram(e: React.FormEvent) {
    e.preventDefault();
    setStatusMessage('');
    setErrorMessage('');
    try {
      await updateTelegram.mutateAsync({
        defaultChannel,
        allowedUserId: allowedUserId.trim() || null,
        chatId: chatId.trim() || null,
        ...(botToken.trim() ? { botToken: botToken.trim() } : {}),
      });
      setAllowedUserIdDraft(null);
      setChatIdDraft(null);
      setDefaultChannelDraft(null);
      setBotToken('');
      setStatusMessage(t('channels.telegramSaved'));
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : t('channels.telegramSaveFailed'));
    }
  }

  async function handleRemoveTelegramToken() {
    setStatusMessage('');
    setErrorMessage('');
    try {
      await deleteTelegramToken.mutateAsync();
      setBotToken('');
      setStatusMessage(t('channels.telegramTokenRemoved'));
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : t('channels.telegramTokenRemoveFailed'));
    }
  }

  async function handleTestTelegram() {
    setStatusMessage('');
    setErrorMessage('');
    try {
      const res = await testTelegram.mutateAsync();
      if (res.ok) {
        setStatusMessage(res.detail || t('channels.telegramTestSent'));
      } else {
        setErrorMessage(res.detail || res.reason || t('channels.telegramTestFailed'));
      }
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : t('channels.telegramTestSendFailed'));
    }
  }

  async function handleSaveWhatsApp(e: React.FormEvent) {
    e.preventDefault();
    setStatusMessage('');
    setErrorMessage('');
    try {
      await updateWhatsApp.mutateAsync({
        defaultChannel,
        adapter,
        allowedJid: allowedJid.trim() || null,
        ...(adapter === 'meta_cloud'
          ? {
              phoneNumberId: phoneNumberId.trim() || null,
              ...(accessToken.trim() ? { accessToken: accessToken.trim() } : {}),
            }
          : {}),
      });
      setAdapterDraft(null);
      setAllowedJidDraft(null);
      setPhoneNumberIdDraft(null);
      setDefaultChannelDraft(null);
      setAccessToken('');
      setStatusMessage(t('channels.whatsappSaved'));
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : t('channels.whatsappSaveFailed'));
    }
  }

  async function handlePairWhatsApp() {
    setStatusMessage('');
    setErrorMessage('');
    try {
      const pair = await pairWhatsApp.mutateAsync();
      setStatusMessage(
        pair.detail || t('channels.whatsappQrOpened'),
      );
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : t('channels.whatsappQrFailed'));
    }
  }

  async function handleRefreshPairing() {
    setStatusMessage('');
    setErrorMessage('');
    try {
      await pairingQ.refetch();
      await statusQ.refetch();
      setStatusMessage(t('channels.whatsappPairingRefreshed'));
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : t('channels.whatsappPairingRefreshFailed'));
    }
  }

  async function handleDisconnectWhatsApp() {
    setStatusMessage('');
    setErrorMessage('');
    try {
      await disconnectWhatsApp.mutateAsync();
      setStatusMessage(t('channels.whatsappDisconnected'));
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : t('channels.whatsappDisconnectFailed'));
    }
  }

  const waBadgeLabel = waEffectiveState.toLowerCase() === 'connected'
    ? t('common.connected')
    : waEffectiveState.toLowerCase() === 'pairing'
      ? t('channels.pairingBadge')
      : wa.configured || waEffectiveState.toLowerCase() === 'configured'
        ? t('common.configured')
        : t('common.notConfigured');

  return (
    <div className="min-w-0 space-y-6">
      <section className="card min-w-0 p-5" aria-labelledby="channels-heading">
        <h2 id="channels-heading" className="text-lg font-semibold text-ink">{t('channels.heading')}</h2>
        <p className="mt-1 text-sm text-muted">
          {t('channels.intro')}
        </p>

        {statusMessage && (
          <p
            role="status"
            className="mt-3 rounded-lg border border-border px-3.5 py-2.5 text-sm font-medium text-ink"
            style={{ background: 'var(--color-primary-subtle)' }}
          >
            {statusMessage}
          </p>
        )}
        {errorMessage && (
          <p
            role="alert"
            className="mt-3 rounded-lg border border-border px-3.5 py-2.5 text-sm font-medium"
            style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}
          >
            {errorMessage}
          </p>
        )}

        <fieldset className="mt-4 min-w-0">
          <legend className="text-sm font-semibold text-ink">{t('channels.defaultChannelLegend')}</legend>
          <div className="mt-2 flex flex-wrap items-center gap-3">
            {([
              { value: 'auto', label: t('channels.autoAllConfigured') },
              { value: 'telegram', label: t('channels.telegramHeading') },
              { value: 'whatsapp', label: t('channels.whatsappHeading') },
            ] as const).map((option) => (
              <label
                key={option.value}
                className={`flex min-h-touch cursor-pointer items-center gap-2 rounded-lg border px-4 text-sm font-semibold text-ink transition-colors ${
                  defaultChannel === option.value ? 'border-primary bg-primary-subtle' : 'border-border hover:bg-surface-muted'
                }`}
              >
                <input
                  type="radio"
                  name="default-channel"
                  value={option.value}
                  checked={defaultChannel === option.value}
                  onChange={() => setDefaultChannelDraft(option.value)}
                  className="h-4 w-4"
                />
                <span>{option.label}</span>
              </label>
            ))}
            <button
              type="button"
              className="btn-primary min-h-touch"
              disabled={updateTelegram.isPending}
              onClick={() => void handleSaveDefaultChannel()}
            >
              {updateTelegram.isPending ? t('common.saving') : t('channels.saveDefault')}
            </button>
          </div>
        </fieldset>
      </section>

      <section className="card min-w-0 p-5" aria-labelledby="telegram-channel-heading">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-2.5">
            <BrandLogo name="telegram" size={20} />
            <h3 id="telegram-channel-heading" className="text-base font-semibold text-ink">
              {t('channels.telegramHeading')}
            </h3>
          </div>
          <span
            className="inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold"
            style={statusBadgeStyle(tg.configured ? 'success' : 'muted')}
          >
            {tg.configured ? t('common.configured') : t('common.notConfigured')}
          </span>
        </div>
        <p className="mt-1 text-sm text-muted">
          {t('channels.telegramIntro')}
        </p>

        {!allowedUserId.trim() && (
          <div
            role="alert"
            className="mt-3 rounded-lg border border-border px-3.5 py-2.5 text-sm font-medium"
            style={{ background: 'var(--color-warning-bg)', color: 'var(--color-warning)' }}
          >
            {t('channels.telegramWarning')}
          </div>
        )}

        <form className="mt-4 space-y-4" onSubmit={(e) => void handleSaveTelegram(e)}>
          <div className="grid min-w-0 gap-3 md:grid-cols-2">
            <div className="min-w-0">
              <label htmlFor="telegram-allowed-user-id" className="text-sm font-semibold text-ink">
                {t('channels.telegramUserIdLabel')}
              </label>
              <input
                id="telegram-allowed-user-id"
                dir="ltr"
                className="input mt-1 min-w-0"
                type="text"
                value={allowedUserId}
                onChange={(e) => setAllowedUserIdDraft(e.target.value)}
                placeholder={t('channels.telegramUserIdPlaceholder')}
                autoComplete="off"
              />
              <p className="mt-1 text-xs text-muted">{t('channels.telegramUserIdHint')}</p>
            </div>

            <div className="min-w-0">
              <label htmlFor="telegram-chat-id" className="text-sm font-semibold text-ink">
                {t('channels.telegramChatIdLabel')}
              </label>
              <input
                id="telegram-chat-id"
                dir="ltr"
                className="input mt-1 min-w-0"
                type="text"
                value={chatId}
                onChange={(e) => setChatIdDraft(e.target.value)}
                placeholder={t('channels.telegramChatIdPlaceholder')}
                autoComplete="off"
              />
              <p className="mt-1 text-xs text-muted">{t('channels.telegramChatIdHint')}</p>
            </div>
          </div>

          <div className="min-w-0">
            <label htmlFor="telegram-bot-token" className="text-sm font-semibold text-ink">
              {t('channels.telegramBotTokenLabel')}
            </label>
            <input
              id="telegram-bot-token"
              dir="ltr"
              className="input mt-1 min-w-0"
              type="password"
              value={botToken}
              onChange={(e) => setBotToken(e.target.value)}
              placeholder={
                tg.hasToken ? t('channels.telegramTokenKeepPlaceholder') : t('channels.telegramTokenPastePlaceholder')
              }
              autoComplete="off"
            />
            <p className="mt-1 text-xs text-muted">
              {tg.hasToken
                ? t('channels.telegramTokenStored')
                : t('channels.telegramTokenMissing')}
            </p>
            <p className="mt-0.5 text-xs text-muted">{t('channels.telegramTokenHint')}</p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="submit"
              className="btn-primary min-h-touch"
              disabled={updateTelegram.isPending}
            >
              {updateTelegram.isPending ? t('common.saving') : t('channels.saveTelegram')}
            </button>
            <button
              type="button"
              className="btn-secondary min-h-touch"
              disabled={!tg.configured || testTelegram.isPending}
              onClick={() => void handleTestTelegram()}
            >
              {testTelegram.isPending ? t('channels.sendingTest') : t('channels.sendTestMessage')}
            </button>
            <button
              type="button"
              className="btn-danger min-h-touch"
              disabled={!tg.hasToken || deleteTelegramToken.isPending}
              onClick={() => void handleRemoveTelegramToken()}
            >
              {deleteTelegramToken.isPending ? t('channels.removing') : t('channels.removeBotToken')}
            </button>
          </div>
        </form>
      </section>

      <section className="card min-w-0 p-5" aria-labelledby="whatsapp-channel-heading">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-2.5">
            <BrandLogo name="whatsapp" size={20} />
            <h3 id="whatsapp-channel-heading" className="text-base font-semibold text-ink">
              {t('channels.whatsappHeading')}
            </h3>
          </div>
          <span
            className="inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold"
            style={waStyle}
          >
            {waBadgeLabel}
          </span>
        </div>
        <p className="mt-1 text-sm text-muted">
          {t('channels.whatsappIntro')}
        </p>

        {!allowedJid.trim() && (
          <div
            role="alert"
            className="mt-3 rounded-lg border border-border px-3.5 py-2.5 text-sm font-medium"
            style={{ background: 'var(--color-warning-bg)', color: 'var(--color-warning)' }}
          >
            {t('channels.whatsappWarning')}
          </div>
        )}

        <form className="mt-4 space-y-4" onSubmit={(e) => void handleSaveWhatsApp(e)}>
          <fieldset className="min-w-0">
            <legend className="text-sm font-semibold text-ink">{t('channels.whatsappAdapterLegend')}</legend>
            <div className="mt-2 flex flex-wrap gap-3">
              {([
                { value: 'playwright', label: t('channels.localQrAdapter') },
                { value: 'meta_cloud', label: t('channels.metaCloudAdapter') },
              ] as const).map((option) => (
                <label
                  key={option.value}
                  className="flex min-h-touch items-center gap-2 rounded-lg border border-border px-4 text-sm font-semibold text-ink"
                >
                  <input
                    type="radio"
                    name="whatsapp-adapter"
                    value={option.value}
                    checked={adapter === option.value}
                    onChange={() => setAdapterDraft(option.value)}
                    className="h-5 w-5"
                  />
                  <span>{option.label}</span>
                </label>
              ))}
            </div>
          </fieldset>

          <div className="min-w-0">
            <label htmlFor="whatsapp-allowed-jid" className="text-sm font-semibold text-ink">
              {t('channels.ownerJidLabel')}
            </label>
            <input
              id="whatsapp-allowed-jid"
              dir="ltr"
              className="input mt-1 min-w-0"
              type="text"
              value={allowedJid}
              onChange={(e) => setAllowedJidDraft(e.target.value)}
              placeholder={t('channels.ownerJidPlaceholder')}
              autoComplete="off"
            />
          </div>

          {adapter === 'playwright' ? (
            <div
              className="min-w-0 rounded-lg border border-border p-4"
              style={{ background: 'var(--color-surface-muted)' }}
            >
              <h4 className="text-sm font-semibold text-ink">{t('channels.qrPairingHeading')}</h4>
              <p className="mt-1 text-sm text-muted">
                {pairingDetail || t('channels.qrPairingDefault')}
              </p>
              <div className="mt-3 flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  className="btn-secondary min-h-touch"
                  disabled={pairWhatsApp.isPending}
                  onClick={() => void handlePairWhatsApp()}
                >
                  {pairWhatsApp.isPending
                    ? t('channels.openingViewport')
                    : t('channels.openQrButton')}
                </button>
                <button
                  type="button"
                  className="btn-secondary min-h-touch"
                  disabled={pairingQ.isFetching}
                  onClick={() => void handleRefreshPairing()}
                >
                  {pairingQ.isFetching ? t('common.refreshing') : t('common.refresh')}
                </button>
                <button
                  type="button"
                  className="btn-danger min-h-touch"
                  disabled={disconnectWhatsApp.isPending || (!wa.configured && !['connected', 'pairing'].includes(waEffectiveState.toLowerCase()))}
                  onClick={() => void handleDisconnectWhatsApp()}
                >
                  {disconnectWhatsApp.isPending ? t('channels.disconnecting') : t('common.disconnect')}
                </button>
              </div>
            </div>
          ) : (
            <div className="grid min-w-0 gap-3 md:grid-cols-2">
              <div className="min-w-0">
                <label htmlFor="whatsapp-phone-number-id" className="text-sm font-semibold text-ink">
                  {t('channels.phoneNumberIdLabel')}
                </label>
                <input
                  id="whatsapp-phone-number-id"
                  dir="ltr"
                  className="input mt-1 min-w-0"
                  type="text"
                  value={phoneNumberId}
                  onChange={(e) => setPhoneNumberIdDraft(e.target.value)}
                  placeholder={t('channels.phoneNumberIdPlaceholder')}
                  autoComplete="off"
                />
              </div>

              <div className="min-w-0">
                <label htmlFor="whatsapp-access-token" className="text-sm font-semibold text-ink">
                  {t('channels.cloudAccessTokenLabel')}
                </label>
                <input
                  id="whatsapp-access-token"
                  dir="ltr"
                  className="input mt-1 min-w-0"
                  type="password"
                  value={accessToken}
                  onChange={(e) => setAccessToken(e.target.value)}
                  placeholder={
                    wa.hasCloudToken
                      ? t('channels.cloudTokenKeepPlaceholder')
                      : t('channels.cloudTokenPastePlaceholder')
                  }
                  autoComplete="off"
                />
                <p className="mt-1 text-xs text-muted">
                  {wa.hasCloudToken
                    ? t('channels.cloudTokenStored')
                    : t('channels.cloudTokenMissing')}
                </p>
              </div>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="submit"
              className="btn-primary min-h-touch"
              disabled={updateWhatsApp.isPending}
            >
              {updateWhatsApp.isPending ? t('common.saving') : t('channels.saveWhatsApp')}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
