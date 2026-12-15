import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  isProviderBlockedByPrivacyLock,
  providerSupportsBaseUrl,
  type ProviderSettingsModel,
} from '../hooks/use-provider-settings';
import type { SettingsQueries } from '../hooks/use-settings-queries';
import type { SetConfirm } from '../types';
import type { TaskModelsConfig } from '../../../lib/types';
import { LLM_PROVIDERS } from '../../../lib/types';
import { VAULT_NOTE } from '../constants';
import { BrandLogo } from '../../../components/icons/brand-logo';
import { UiIcon } from '../../../components/icons/ui-icon';
import { ModelPicker } from './model-picker';

const TASK_ROUTE_KEYS: Array<{ key: keyof TaskModelsConfig; labelKey: string; descKey: string }> = [
  { key: 'assistant', labelKey: 'settings.providers.taskRoutes.assistant.label', descKey: 'settings.providers.taskRoutes.assistant.desc' },
  { key: 'tailoring', labelKey: 'settings.providers.taskRoutes.tailoring.label', descKey: 'settings.providers.taskRoutes.tailoring.desc' },
  { key: 'judge', labelKey: 'settings.providers.taskRoutes.judge.label', descKey: 'settings.providers.taskRoutes.judge.desc' },
  { key: 'browserAgent', labelKey: 'settings.providers.taskRoutes.browserAgent.label', descKey: 'settings.providers.taskRoutes.browserAgent.desc' },
];

// Canonical form of task routes for dirty comparison — ignores null-vs-missing
// and key order so a round-trip through the API never reads as an unsaved edit.
function canonicalRoutes(taskModels?: TaskModelsConfig | null): string {
  return JSON.stringify(
    Object.entries(taskModels ?? {})
      .filter((entry) => Boolean(entry[1]))
      .map(([key, route]) => [key, route?.providerId ?? '', route?.model ?? ''])
      .sort((a, b) => String(a[0]).localeCompare(String(b[0]))),
  );
}

export type ProvidersTabProps = ProviderSettingsModel & { queries: SettingsQueries; effectiveCurrency: string; setConfirm: SetConfirm };

export function ProvidersTab(props: ProvidersTabProps) {
  const {
    providers,
    connectedProviders,
    catalogProviders,
    providerSearch,
    setProviderSearch,
    openProviderForm,
    toggleProvider,
    setConfirm,
    selectedProvider,
    setSelectedProviderId,
    providerModel,
    setProviderModel,
    providerBaseUrl,
    setProviderBaseUrl,
    providerCostCap,
    setProviderCostCap,
    providerResumeConsent,
    setProviderResumeConsent,
    providerReasoningEffort,
    setProviderReasoningEffort,
    providerApiKey,
    setProviderApiKey,
    testResult,
    testError,
    testProviderConnection,
    llmRoutingQ,
    llmRouting,
    setTaskRoute,
    saveLlmRouting,
    toggleLocalOnlyPrivacyLock,
    toggleScrubPiiForCloud,
    effectiveCurrency,
    connectProvider,
    saveProviderKey,
    revokeProviderKey,
    sttKeys,
    setSttKeys,
    saveSttKey,
    revokeSttKey,
    ttsKeys,
    setTtsKeys,
    saveTtsKey,
    revokeTtsKey,
    selectedLearningId,
    setSelectedLearningId,
    learningClientId,
    setLearningClientId,
    learningClientSecret,
    setLearningClientSecret,
    saveLearningKey,
    revokeLearningKey,
    connectedServices,
    serviceSearch,
    setServiceSearch,
    unconnectedServices,
    selectedService,
    setSelectedServiceId,
    toggleService,
    removeMyServer,
    revokeMyServerKey,
    myServerId,
    setMyServerId,
    myServerName,
    setMyServerName,
    myServerUrl,
    setMyServerUrl,
    myServerKey,
    setMyServerKey,
    addMyServer,
  } = props;
  const { t } = useTranslation();
  const { providersQ, mcpQ, voiceQ, learningQ } = props.queries;
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const [showAdvancedRouting, setShowAdvancedRouting] = useState<boolean | null>(null);
  const [showCustomAppsAdvanced, setShowCustomAppsAdvanced] = useState(false);
  const comboRef = useRef<HTMLDivElement | null>(null);
  const hasCustomTaskRoutes = TASK_ROUTE_KEYS.some((task) => Boolean(llmRouting.taskModels?.[task.key]));
  const routingExpanded = showAdvancedRouting ?? hasCustomTaskRoutes;
  const primaryConnected = connectedProviders[0] ?? null;
  const customRouteCount = TASK_ROUTE_KEYS.filter((task) => Boolean(llmRouting.taskModels?.[task.key])).length;
  const routingDirty = canonicalRoutes(llmRouting.taskModels) !== canonicalRoutes(llmRoutingQ.data?.taskModels);
  const routingSummary = customRouteCount > 0
    ? t('settings.providers.routingSummaryCustom', { count: customRouteCount, total: TASK_ROUTE_KEYS.length })
    : primaryConnected
      ? (primaryConnected.defaultModel
        ? t('settings.providers.taskRoutingDefaultSummary', { provider: primaryConnected.name, model: primaryConnected.defaultModel })
        : t('settings.providers.taskRoutingSelectModel', { provider: primaryConnected.name }))
      : t('settings.providers.taskRoutingDefaultNone');

  useEffect(() => {
    if (!dropdownOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (comboRef.current && !comboRef.current.contains(e.target as Node)) {
        setDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    return () => document.removeEventListener('mousedown', onPointerDown);
  }, [dropdownOpen]);

  function selectProviderOption(p: { id: string; name: string }) {
    openProviderForm(p);
    setDropdownOpen(false);
  }

  return (
    <section className="card p-5" aria-labelledby="providers">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="providers" className="text-lg font-semibold text-ink">{t('settings.providers.heading')}</h2>
          <p className="mt-1 text-sm text-muted">{t('settings.providers.vaultNote', { defaultValue: VAULT_NOTE })}</p>
        </div>
        <span
          className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold"
          style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)' }}
        >
          <UiIcon name="shield-check" size={14} />
          <span>{t('settings.providers.vaultBadge')}</span>
        </span>
      </div>

      {/* Quick chips + compact rows for currently connected AI providers */}
      {providersQ.isPending ? (
        <p role="status" className="mt-4 text-sm">{t('settings.providers.loading')}</p>
      ) : connectedProviders.length === 0 ? (
        <p className="mt-4 text-sm text-muted">{t('settings.providers.noneConnected')}</p>
      ) : (
        <ul className="mt-4 divide-y border-y border-subtle" aria-label={t('settings.providers.connectedAria')}>
          {connectedProviders.map((p) => (
            <li key={p.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
              <div className="flex min-w-0 items-center gap-3">
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-border" style={{ background: 'var(--color-surface-muted)' }}>
                  <BrandLogo name={p.id} size={20} />
                </span>
                <span className="min-w-0">
                  <strong className="flex items-center gap-2 text-sm text-ink">
                    <span>{p.name}</span>
                    <span className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold" style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}>
                      <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full" style={{ background: 'var(--color-success)' }} />
                      {t('common.connected')}
                    </span>
                  </strong>
                  <span className="block text-xs text-muted">
                    {p.defaultModel ?? t('settings.providers.noModelSet')} · {p.hasApiKey ? t('settings.providers.apiKeyStored') : t('settings.providers.apiKeyMissing')} · {t('settings.providers.costThisMonth')} {p.costThisMonthUnavailable ? t('settings.providers.ratesUnavailable') : p.costThisMonth != null ? `${p.costThisMonth.toFixed(2)} ${p.costCurrency ?? ''}`.trim() : p.costThisMonthAud != null ? `$${p.costThisMonthAud.toFixed(2)} AUD` : t('settings.providers.noUsage')}
                  </span>
                </span>
              </div>
              <span className="flex gap-2">
                <button type="button" className="btn-soft" onClick={() => openProviderForm(p)}>{t('common.manage')}</button>
                <button
                  type="button"
                  className="btn-danger"
                  disabled={toggleProvider.isPending}
                  onClick={() => setConfirm({
                    title: t('settings.providers.disconnectTitle', { name: p.name }),
                    body: t('settings.providers.disconnectBody', { name: p.name }),
                    confirmLabel: t('settings.providers.disconnectConfirm', { name: p.name }),
                    onConfirm: () => toggleProvider.mutate({ id: p.id, enabled: false }),
                  })}
                >
                  {t('common.disconnect')}
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}

      {/* Searchable AI Provider Combobox Dropdown (all 14 catalog providers) */}
      <div ref={comboRef} className="relative mt-5">
        <label htmlFor="add-provider" className="block text-sm font-semibold text-ink">{t('settings.providers.addLabel')}</label>
        <div className="relative mt-1.5 flex items-center">
          <span className="pointer-events-none absolute start-3 text-muted">
            <UiIcon name="search" size={15} />
          </span>
          <input
            id="add-provider"
            role="combobox"
            aria-expanded={dropdownOpen}
            aria-controls="provider-options"
            aria-autocomplete="list"
            className="input ps-9 pe-10"
            value={providerSearch}
            onFocus={() => setDropdownOpen(true)}
            onChange={(e) => {
              setProviderSearch(e.target.value);
              setDropdownOpen(true);
              setActiveIndex(0);
            }}
            onKeyDown={(e) => {
              if (e.key === 'ArrowDown') {
                e.preventDefault();
                setDropdownOpen(true);
                setActiveIndex((i) => Math.min(Math.max(0, catalogProviders.length - 1), i + 1));
              } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                setActiveIndex((i) => Math.max(0, i - 1));
              } else if (e.key === 'Enter' && dropdownOpen && catalogProviders[activeIndex]) {
                e.preventDefault();
                selectProviderOption(catalogProviders[activeIndex]);
              } else if (e.key === 'Escape') {
                setDropdownOpen(false);
              }
            }}
            placeholder={t('settings.providers.addPlaceholder')}
          />
          <button
            type="button"
            aria-label={dropdownOpen ? t('settings.providers.closeList') : t('settings.providers.openList')}
            onClick={() => setDropdownOpen((v) => !v)}
            className="absolute end-2 flex h-7 w-7 items-center justify-center rounded-md text-muted hover:bg-surface-muted hover:text-ink"
          >
            <UiIcon name="chevron-down" size={15} />
          </button>
        </div>

        {dropdownOpen && (
          <div
            id="provider-options"
            role="listbox"
            aria-label={t('settings.providers.listboxLabel')}
            className="absolute inset-x-0 z-20 mt-1.5 max-h-72 overflow-y-auto rounded-lg border border-border p-1.5 shadow-lg"
            style={{ background: 'var(--color-surface)' }}
          >
            {catalogProviders.length === 0 ? (
              <p className="px-3 py-2 text-sm text-muted">{t('settings.providers.noMatches')}</p>
            ) : (
              catalogProviders.map((p, idx) => {
                const isSelected = selectedProvider?.id === p.id;
                return (
                  <button
                    key={p.id}
                    type="button"
                    role="option"
                    aria-selected={isSelected}
                    onClick={() => selectProviderOption(p)}
                    className={`flex w-full items-center justify-between gap-3 rounded-md px-3 py-2 text-start text-sm transition-colors ${
                      idx === activeIndex ? 'bg-surface-muted' : 'hover:bg-surface-muted'
                    }`}
                  >
                    <span className="flex min-w-0 items-center gap-2.5">
                      <BrandLogo name={p.id} size={18} />
                      <span className="min-w-0">
                        <span className="block truncate font-semibold text-ink">{p.name}</span>
                        <span className="block truncate text-xs text-muted">
                          {p.defaultModel ?? t('settings.providers.selectAfterKey')}
                          {p.costCapPerMonth != null ? ` · ${t('settings.providers.costCapShort', { cap: p.costCapPerMonth, currency: effectiveCurrency || 'USD' })}` : ''}
                        </span>
                      </span>
                    </span>
                    <span className="flex shrink-0 items-center gap-2 text-xs">
                      {p.hasApiKey && (
                        <span className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold" style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)' }}>
                          <UiIcon name="shield-check" size={12} />
                          {t('common.vault')}
                        </span>
                      )}
                      <span
                        className="inline-flex items-center gap-1 font-medium"
                        style={{ color: p.enabled ? 'var(--color-success)' : 'var(--color-muted)' }}
                      >
                        <span
                          aria-hidden="true"
                          className="h-2 w-2 rounded-full"
                          style={{ background: p.enabled ? 'var(--color-success)' : 'var(--color-border)' }}
                        />
                        {p.enabled ? t('common.connected') : t('common.available')}
                      </span>
                    </span>
                  </button>
                );
              })
            )}
          </div>
        )}
      </div>

      {/* Single-panel configuration card for the selected AI provider */}
      {selectedProvider && (
        <div className="mt-4 rounded-lg border border-border p-4" style={{ background: 'var(--color-surface-muted)' }} aria-label={t('settings.providers.connectHeading', { name: selectedProvider.name })}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <span className="flex h-8 w-8 items-center justify-center rounded-lg border border-border" style={{ background: 'var(--color-surface)' }}>
                <BrandLogo name={selectedProvider.id} size={18} />
              </span>
              <h3 className="font-semibold text-ink">{t('settings.providers.connectHeading', { name: selectedProvider.name })}</h3>
            </div>
            <span className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold" style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)' }}>
              <UiIcon name="shield-check" size={13} />
              {selectedProvider.hasApiKey ? t('settings.providers.keyEncryptedVault') : t('settings.providers.vaultProtected')}
            </span>
          </div>
          <p className="mt-2 text-sm text-muted">{t('settings.providers.enterKeyNote')}</p>

          {/* Step 1: API key first so eligible models load immediately for this key */}
          <div className="mt-3">
            <label htmlFor="provider-api-key" className="block text-sm font-semibold text-ink">{t('settings.providers.apiKeyLabel')}</label>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <input id="provider-api-key" dir="ltr" className="input min-w-0 flex-1" type="password" autoComplete="off" value={providerApiKey} onChange={(e) => setProviderApiKey(e.target.value)} placeholder={t('settings.providers.apiKeyPlaceholder')} />
              <button type="button" className="btn-soft shrink-0" disabled={saveProviderKey.isPending || !providerApiKey.trim()} onClick={() => saveProviderKey.mutate()}>{t('settings.providers.saveApiKey')}</button>
              {selectedProvider.hasApiKey && (
                <button
                  type="button"
                  className="btn-danger shrink-0"
                  disabled={revokeProviderKey.isPending}
                  onClick={() => setConfirm({
                    title: t('settings.providers.removeApiKeyTitle'),
                    body: t('settings.providers.removeApiKeyBody', { name: selectedProvider.name }),
                    confirmLabel: t('settings.providers.removeApiKey'),
                    onConfirm: () => revokeProviderKey.mutate(),
                  })}
                >
                  {t('settings.providers.removeApiKey')}
                </button>
              )}
            </div>
            <p className="mt-1 text-xs text-muted">
              {selectedProvider.hasApiKey ? t('settings.providers.keyStored') : t('settings.providers.noKeyStored')}
              {(selectedProvider.id === 'ollama' || selectedProvider.id === 'lm-studio') ? t('settings.providers.noKeyNeededNote') : ''}
            </p>
          </div>

          {/* Step 2: Eligible default model & monthly cost cap */}
          <div className="mt-4 grid gap-3 md:grid-cols-2">
            <ModelPicker
              providerId={selectedProvider.id}
              value={providerModel}
              onChange={setProviderModel}
              baseUrl={providerBaseUrl}
              hasApiKey={selectedProvider.hasApiKey || selectedProvider.id === 'ollama' || selectedProvider.id === 'lm-studio'}
              alwaysFresh={selectedProvider.hasApiKey || selectedProvider.id === 'ollama' || selectedProvider.id === 'lm-studio'}
              privacyLocked={isProviderBlockedByPrivacyLock(
                selectedProvider.id,
                llmRouting.localOnlyPrivacyLock,
                providerBaseUrl || selectedProvider.baseUrl,
              )}
            />
            <div>
              <label htmlFor="provider-cap" className="block text-sm font-semibold text-ink">{effectiveCurrency ? t('settings.providers.costCapWithCurrency', { currency: effectiveCurrency }) : t('settings.providers.costCapPerMonth')}</label>
              <input id="provider-cap" className="input mt-1" type="number" min={0} value={providerCostCap} onChange={(e) => setProviderCostCap(e.target.value)} placeholder="50" />
            </div>
          </div>
          {providerSupportsBaseUrl(selectedProvider.id) && (
            <div className="mt-3">
              <label htmlFor="provider-base-url" className="block text-sm font-semibold text-ink">{t('settings.providers.baseUrlLabel')}</label>
              <input
                id="provider-base-url"
                dir="ltr"
                className="input mt-1"
                type="url"
                value={providerBaseUrl}
                onChange={(e) => setProviderBaseUrl(e.target.value)}
                placeholder={selectedProvider.id === 'ollama' ? 'http://localhost:11434' : 'http://127.0.0.1:1234/v1'}
              />
              <p className="mt-1 text-xs text-muted">
                {t('settings.providers.baseUrlHelp')}
              </p>
            </div>
          )}
          <div className="mt-3">
            <label htmlFor="provider-reasoning-effort" className="block text-sm font-semibold text-ink">{t('settings.providers.reasoningEffortLabel')}</label>
            <select
              id="provider-reasoning-effort"
              className="input mt-1"
              value={providerReasoningEffort}
              onChange={(e) => setProviderReasoningEffort(e.target.value)}
            >
              <option value="">{t('settings.providers.reasoningEffortDefault')}</option>
              <option value="none">{t('settings.providers.reasoningEffortNone')}</option>
              <option value="low">{t('settings.providers.reasoningEffortLow')}</option>
              <option value="medium">{t('settings.providers.reasoningEffortMedium')}</option>
              <option value="high">{t('settings.providers.reasoningEffortHigh')}</option>
            </select>
            <p className="mt-1 text-xs text-muted">{t('settings.providers.reasoningEffortHelp')}</p>
          </div>
          <label className="mt-3 flex min-h-touch items-center gap-2 text-sm font-semibold text-ink">
            <input type="checkbox" className="h-5 w-5" checked={providerResumeConsent} onChange={(e) => setProviderResumeConsent(e.target.checked)} />
            {t('settings.providers.resumeConsent')}
          </label>
          {testResult?.connected && (
            <p
              role="status"
              className="mt-3 rounded-lg border border-border px-3 py-2 text-xs font-semibold"
              style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}
            >
              {t('common.connected')}{testResult.latencyMs != null ? ` · ${Math.round(testResult.latencyMs)} ms` : ''}
              {testResult.model ? ` — ${testResult.model}` : ''}
            </p>
          )}
          {testError && (
            <p
              role="alert"
              className="mt-3 rounded-lg border border-border px-3 py-2 text-xs font-semibold"
              style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}
            >
              {testError}
            </p>
          )}
          <div className="mt-4 flex flex-wrap gap-2">
            <button type="button" className="btn-primary" disabled={connectProvider.isPending} onClick={() => connectProvider.mutate()}>
              {connectProvider.isPending ? t('common.connecting') : t('settings.providers.connectHeading', { name: selectedProvider.name })}
            </button>
            <button
              type="button"
              className="btn-secondary"
              disabled={testProviderConnection.isPending}
              onClick={() => testProviderConnection.mutate()}
            >
              {testProviderConnection.isPending ? t('settings.providers.testingConnection') : t('settings.providers.testConnection')}
            </button>
            {selectedProvider.enabled && (
              <button
                type="button"
                className="btn-danger"
                disabled={toggleProvider.isPending}
                onClick={() => setConfirm({
                  title: t('settings.providers.disconnectTitle', { name: selectedProvider.name }),
                  body: t('settings.providers.disconnectBody', { name: selectedProvider.name }),
                  confirmLabel: t('settings.providers.disconnectConfirm', { name: selectedProvider.name }),
                  onConfirm: () => toggleProvider.mutate({ id: selectedProvider.id, enabled: false }),
                })}
              >
                {t('settings.providers.disconnectNow')}
              </button>
            )}
            <button type="button" className="btn-ghost" onClick={() => setSelectedProviderId(null)}>{t('common.cancel')}</button>
          </div>
        </div>
      )}

      {/* Advanced: per-task model routing — collapsed unless a task is customized */}
      <div
        className="mt-6 rounded-lg border border-border p-4 sm:p-5"
        style={{ background: 'var(--color-surface-muted)' }}
        aria-labelledby="task-routing"
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 id="task-routing" className="text-base font-semibold text-ink">{t('settings.providers.taskRoutingHeading')}</h3>
              <span
                className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide"
                style={{ background: 'var(--color-surface)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' }}
              >
                {t('settings.providers.advancedBadge')}
              </span>
            </div>
            <p className="mt-1 text-sm text-muted">{routingSummary}</p>
          </div>
          <button
            type="button"
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border text-muted hover:bg-surface-muted hover:text-ink"
            aria-expanded={routingExpanded}
            aria-controls="advanced-task-routing-panel"
            aria-label={t('settings.providers.routingToggleAria')}
            onClick={() => setShowAdvancedRouting(!routingExpanded)}
          >
            <span aria-hidden="true" className={`inline-flex transition-transform ${routingExpanded ? 'rotate-180' : ''}`}>
              <UiIcon name="chevron-down" size={15} />
            </span>
          </button>
        </div>
        {routingExpanded && (
          <div id="advanced-task-routing-panel" className="mt-4">
            <p className="text-xs text-muted">{t('settings.providers.taskRoutingIntro')}</p>
            <ul className="mt-2 divide-y border-y border-subtle" aria-label={t('settings.providers.taskRoutingHeading')}>
            {TASK_ROUTE_KEYS.map((task) => {
            const taskLabel = t(task.labelKey);
            const taskDescription = t(task.descKey);
            const route = llmRouting.taskModels?.[task.key] ?? null;
            const selectedTaskProvider = route?.providerId ?? '';
            const selectedTaskModel = route?.model ?? '';
            const routingProviderOptions = [...connectedProviders];
            if (selectedTaskProvider && !routingProviderOptions.some((p) => p.id === selectedTaskProvider)) {
              const catalogMeta = LLM_PROVIDERS.find((p) => p.id === selectedTaskProvider);
              routingProviderOptions.push({
                id: selectedTaskProvider,
                name: catalogMeta?.name ?? selectedTaskProvider,
                enabled: false,
                defaultModel: null,
                costCapPerMonth: null,
                hasApiKey: false,
                costThisMonth: null,
                costCurrency: null,
                costThisMonthUnavailable: false,
                costThisMonthAud: null,
              });
            }
            const taskProviderMeta = providers.find((p) => p.id === selectedTaskProvider);
            const taskPrivacyLocked = isProviderBlockedByPrivacyLock(
              selectedTaskProvider,
              llmRouting.localOnlyPrivacyLock,
              taskProviderMeta?.baseUrl,
            );
            return (
              <li key={task.key} className="grid gap-3 py-4 md:grid-cols-[minmax(0,0.8fr)_minmax(0,1.2fr)]">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold text-ink">{taskLabel}</span>
                    {route ? (
                      <span
                        className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold"
                        style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)' }}
                      >
                        {t('settings.providers.routeStatusCustom')}
                      </span>
                    ) : (
                      <span
                        className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold"
                        style={{ background: 'var(--color-surface)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' }}
                      >
                        {t('settings.providers.routeStatusDefault')}
                      </span>
                    )}
                  </div>
                  <p className="mt-0.5 text-xs text-muted">{taskDescription}</p>
                </div>
                <div className="min-w-0 space-y-2">
                  <select
                    id={`routing-provider-${task.key}`}
                    aria-label={t('settings.providers.taskProviderAria', { task: taskLabel })}
                    className="input"
                    value={selectedTaskProvider}
                    onChange={(e) => {
                      const nextProviderId = e.target.value;
                      if (!nextProviderId) {
                        setTaskRoute(task.key, null);
                      } else {
                        const matched = connectedProviders.find((p) => p.id === nextProviderId);
                        setTaskRoute(task.key, {
                          providerId: nextProviderId,
                          model: matched?.defaultModel ?? '',
                        });
                      }
                    }}
                  >
                    <option value="">{t('settings.providers.useDefaultProvider')}</option>
                    {routingProviderOptions.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}{p.defaultModel ? ` (${p.defaultModel})` : ''}{p.enabled ? '' : ` (${t('settings.providers.disabledTag')})`}
                      </option>
                    ))}
                  </select>
                  {selectedTaskProvider ? (
                    <ModelPicker
                      id={`routing-model-${task.key}`}
                      label={t('settings.providers.taskModelLabel', { task: taskLabel })}
                      providerId={selectedTaskProvider}
                      value={selectedTaskModel}
                      baseUrl={taskProviderMeta?.baseUrl ?? undefined}
                      privacyLocked={taskPrivacyLocked}
                      onChange={(model) => setTaskRoute(task.key, {
                        providerId: selectedTaskProvider,
                        model: model || '',
                      })}
                    />
                  ) : (
                    <p className="text-xs text-muted">{t('settings.providers.usesDefaultModel')}</p>
                  )}
                </div>
              </li>
            );
            })}
            </ul>
            <div className="mt-4 flex flex-wrap items-center gap-2">
              {hasCustomTaskRoutes && (
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={saveLlmRouting.isPending}
                  onClick={() => {
                    const resetConfig = {
                      ...llmRouting,
                      taskModels: { assistant: null, tailoring: null, judge: null, browserAgent: null },
                    };
                    TASK_ROUTE_KEYS.forEach((task) => setTaskRoute(task.key, null));
                    saveLlmRouting.mutate(resetConfig);
                  }}
                >
                  {t('settings.providers.resetRoutingToDefault')}
                </button>
              )}
              <button
                type="button"
                className="btn-primary"
                disabled={saveLlmRouting.isPending || llmRoutingQ.isPending || !routingDirty}
                onClick={() => saveLlmRouting.mutate(llmRouting)}
              >
                {saveLlmRouting.isPending ? t('common.saving') : t('settings.providers.saveRouting')}
              </button>
            </div>
          </div>
        )}
      </div>

      {/* AI Privacy controls */}
      <section className="mt-6 border-t pt-6 border-subtle" aria-labelledby="ai-privacy">
        <h3 id="ai-privacy" className="text-base font-semibold text-ink">{t('settings.providers.aiPrivacyHeading')}</h3>
        <p className="mt-1 text-sm text-muted">{t('settings.providers.aiPrivacyIntro')}</p>
        <div className="mt-3 space-y-3">
          <div
            className="flex min-h-touch items-start gap-3 rounded-lg border border-border p-3 text-sm"
            style={{ background: 'var(--color-surface-muted)' }}
          >
            <input
              id="local-only-privacy-lock"
              type="checkbox"
              className="mt-0.5 h-5 w-5 shrink-0"
              checked={llmRouting.localOnlyPrivacyLock}
              disabled={saveLlmRouting.isPending}
              onChange={(e) => toggleLocalOnlyPrivacyLock(e.target.checked)}
            />
            <div className="min-w-0">
              <label htmlFor="local-only-privacy-lock" className="block font-semibold text-ink">
                {t('settings.providers.localOnlyLock')}
              </label>
              <p className="text-xs text-muted">
                {t('settings.providers.localOnlyLockDesc')}
              </p>
            </div>
          </div>
          <div
            className="flex min-h-touch items-start gap-3 rounded-lg border border-border p-3 text-sm"
            style={{ background: 'var(--color-surface-muted)' }}
          >
            <input
              id="scrub-pii-cloud"
              type="checkbox"
              className="mt-0.5 h-5 w-5 shrink-0"
              checked={llmRouting.scrubPiiForCloud}
              disabled={saveLlmRouting.isPending}
              onChange={(e) => toggleScrubPiiForCloud(e.target.checked)}
            />
            <div className="min-w-0">
              <label htmlFor="scrub-pii-cloud" className="block font-semibold text-ink">
                {t('settings.providers.scrubPii')}
              </label>
              <p className="text-xs text-muted">
                {t('settings.providers.scrubPiiDesc')}
              </p>
            </div>
          </div>
        </div>
      </section>

      <div className="mt-6 border-t pt-6 border-subtle">
        <h3 className="text-base font-semibold text-ink">{t('settings.providers.voiceSttHeading')}</h3>
        <p className="mt-1 text-sm text-muted">{t('settings.providers.voiceSttIntro')}</p>
        {voiceQ.isPending ? <p role="status" className="mt-3 text-sm">{t('settings.providers.loadingVoice')}</p>
          : !voiceQ.data || voiceQ.data.sttProviders.length === 0 ? <p className="mt-3 text-sm text-muted">{t('settings.providers.noVoiceProviders')}</p>
          : (
          <ul className="mt-3 divide-y border-y border-subtle">{voiceQ.data.sttProviders.map((p) => (
            <li key={p.id} className="py-3">
              <span><strong className="text-ink">{p.name}</strong><span className="block text-sm text-muted">{p.configured ? t('settings.providers.sttReady') : t('settings.providers.noKeyStored')}</span></span>
              <div className="mt-2 flex flex-wrap items-end gap-2">
                <div className="min-w-52 flex-1">
                  <label htmlFor={`stt-key-${p.id}`} className="block text-sm font-semibold text-ink">{t('settings.providers.apiKeyFor', { name: p.name })}</label>
                  <input id={`stt-key-${p.id}`} dir="ltr" className="input mt-1" type="password" autoComplete="off" value={sttKeys[p.id] ?? ''} onChange={(e) => setSttKeys((s) => ({ ...s, [p.id]: e.target.value }))} placeholder={t('settings.providers.pasteKeyPlaceholder')} />
                </div>
                <button type="button" className="btn-soft" disabled={saveSttKey.isPending || !(sttKeys[p.id] ?? '').trim()} onClick={() => saveSttKey.mutate(p.id)}>{t('settings.providers.saveKey')}</button>
                {p.configured && <button type="button" className="btn-danger" disabled={revokeSttKey.isPending} onClick={() => setConfirm({ title: t('settings.providers.removeVoiceTitle', { name: p.name }), body: t('settings.providers.removeSttBody', { name: p.name }), confirmLabel: t('settings.providers.removeVoiceConfirm'), onConfirm: () => revokeSttKey.mutate(p.id) })}>{t('settings.providers.removeKey')}</button>}
              </div>
            </li>))}
          </ul>)}
      </div>

      <div className="mt-6 border-t pt-6 border-subtle">
        <h3 className="text-base font-semibold text-ink">{t('settings.providers.voiceTtsHeading')}</h3>
        <p className="mt-1 text-sm text-muted">{t('settings.providers.voiceTtsIntro')}</p>
        {voiceQ.isPending ? <p role="status" className="mt-3 text-sm">{t('settings.providers.loadingVoice')}</p>
          : !voiceQ.data || (voiceQ.data.ttsProviders ?? []).length === 0 ? <p className="mt-3 text-sm text-muted">{t('settings.providers.noVoiceProviders')}</p>
          : (
          <ul className="mt-3 divide-y border-y border-subtle">{(voiceQ.data.ttsProviders ?? []).map((p) => (
            <li key={p.id} className="py-3">
              <span><strong className="text-ink">{p.name}</strong><span className="block text-sm text-muted">{p.configured ? t('settings.providers.ttsReady') : t('settings.providers.noKeyStored')}</span></span>
              <div className="mt-2 flex flex-wrap items-end gap-2">
                <div className="min-w-52 flex-1">
                  <label htmlFor={`tts-key-${p.id}`} className="block text-sm font-semibold text-ink">{t('settings.providers.apiKeyFor', { name: p.name })}</label>
                  <input id={`tts-key-${p.id}`} dir="ltr" className="input mt-1" type="password" autoComplete="off" value={ttsKeys[p.id] ?? ''} onChange={(e) => setTtsKeys((s) => ({ ...s, [p.id]: e.target.value }))} placeholder={t('settings.providers.pasteKeyPlaceholder')} />
                </div>
                <button type="button" className="btn-soft" disabled={saveTtsKey.isPending || !(ttsKeys[p.id] ?? '').trim()} onClick={() => saveTtsKey.mutate(p.id)}>{t('settings.providers.saveKey')}</button>
                {p.configured && <button type="button" className="btn-danger" disabled={revokeTtsKey.isPending} onClick={() => setConfirm({ title: t('settings.providers.removeVoiceTitle', { name: p.name }), body: t('settings.providers.removeTtsBody', { name: p.name }), confirmLabel: t('settings.providers.removeVoiceConfirm'), onConfirm: () => revokeTtsKey.mutate(p.id) })}>{t('settings.providers.removeKey')}</button>}
              </div>
            </li>))}
          </ul>)}
      </div>

      <div className="mt-6 border-t pt-6 border-subtle">
        <h3 className="text-base font-semibold text-ink">{t('settings.providers.learningHeading')}</h3>
        <p className="mt-1 text-sm text-muted">{t('settings.providers.learningIntro')}</p>
        {learningQ.isPending ? <p role="status" className="mt-3 text-sm">{t('settings.providers.loadingLearning')}</p>
          : !learningQ.data || learningQ.data.length === 0 ? <p className="mt-3 text-sm text-muted">{t('settings.providers.noLearningProviders')}</p>
          : (
          <ul className="mt-3 divide-y border-y border-subtle">{learningQ.data.filter((p) => p.requiresKey).map((p) => (
            <li key={p.id} className="py-3">
              <span><strong className="text-ink">{p.name}</strong><span className="block text-sm text-muted">{p.authDescription} {p.hasApiKey ? `· ${t('settings.providers.credentialsStored')}` : `· ${t('settings.providers.noCredentialsStored')}`}</span></span>
              {selectedLearningId === p.id ? (
                <div className="mt-2 grid gap-2 md:grid-cols-2">
                  <div><label htmlFor={`learning-id-${p.id}`} className="block text-sm font-semibold text-ink">{t('settings.signIn.clientId')}</label><input id={`learning-id-${p.id}`} dir="ltr" className="input mt-1" autoComplete="off" value={learningClientId} onChange={(e) => setLearningClientId(e.target.value)} placeholder={t('settings.providers.clientIdPlaceholder')} /></div>
                  <div><label htmlFor={`learning-secret-${p.id}`} className="block text-sm font-semibold text-ink">{t('settings.signIn.clientSecret')}</label><input id={`learning-secret-${p.id}`} dir="ltr" className="input mt-1" type="password" autoComplete="off" value={learningClientSecret} onChange={(e) => setLearningClientSecret(e.target.value)} placeholder={t('settings.providers.clientSecretPlaceholder')} /></div>
                  <div className="flex flex-wrap gap-2 md:col-span-2">
                    <button type="button" className="btn-primary" disabled={saveLearningKey.isPending || !learningClientId.trim() || !learningClientSecret.trim()} onClick={() => saveLearningKey.mutate()}>{t('settings.providers.saveCredentials')}</button>
                    <button type="button" className="btn-ghost" onClick={() => { setSelectedLearningId(null); setLearningClientId(''); setLearningClientSecret(''); }}>{t('common.cancel')}</button>
                  </div>
                </div>
              ) : (
                <div className="mt-2 flex flex-wrap gap-2">
                  <button type="button" className="btn-soft" onClick={() => { setSelectedLearningId(p.id); setLearningClientId(''); setLearningClientSecret(''); }}>{p.hasApiKey ? t('settings.providers.replaceCredentials') : t('settings.providers.addCredentials')}</button>
                  {p.hasApiKey && <button type="button" className="btn-danger" disabled={revokeLearningKey.isPending} onClick={() => setConfirm({ title: t('settings.providers.removeCredentialsTitle', { name: p.name }), body: t('settings.providers.removeCredentialsBody', { name: p.name }), confirmLabel: t('settings.providers.removeCredentials'), onConfirm: () => revokeLearningKey.mutate(p.id) })}>{t('settings.providers.removeCredentials')}</button>}
                </div>
              )}
            </li>))}
          </ul>)}
      </div>

      <div className="mt-6 border-t pt-6 border-subtle">
        <h3 className="text-base font-semibold text-ink">{t('settings.providers.servicesHeading')}</h3>
        <p className="mt-1 text-sm text-muted">{t('settings.providers.servicesIntro')}</p>
        {mcpQ.isPending ? <p role="status" className="mt-3 text-sm">{t('settings.providers.loadingServices')}</p>
          : connectedServices.length === 0 ? <p className="mt-3 text-sm text-muted">{t('settings.providers.noServicesConnected')}</p>
          : (
          <ul className="mt-3 divide-y border-y border-subtle">{connectedServices.map((s) => (
            <li key={s.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
              <span className="flex items-center gap-2.5">
                <BrandLogo name={s.id} size={18} />
                <span><strong className="text-ink">{s.name}</strong><span className="block text-sm text-muted">{s.description} · {t('common.connected')}</span></span>
              </span>
              <span className="flex gap-2">
                <button type="button" className="btn-soft" onClick={() => setSelectedServiceId(s.id)}>{t('common.manage')}</button>
                <button type="button" className="btn-danger" disabled={toggleService.isPending} onClick={() => setConfirm({ title: t('settings.providers.disconnectServiceTitle', { name: s.name }), body: t('settings.providers.disconnectServiceBody', { name: s.name }), confirmLabel: t('settings.providers.disconnectServiceConfirm', { name: s.name }), onConfirm: () => toggleService.mutate({ id: s.id, connected: false }) })}>{t('common.disconnect')}</button>
              </span></li>))}
          </ul>)}
        <div className="mt-4">
          <label htmlFor="add-service" className="block text-sm font-semibold text-ink">{t('settings.providers.addConnection')}</label>
          <input id="add-service" className="input mt-1" value={serviceSearch} onChange={(e) => setServiceSearch(e.target.value)} placeholder={t('settings.providers.searchServicesPlaceholder')} />
          {unconnectedServices.length > 0 && (
            <ul id="service-options" className="mt-2 space-y-1">
              {unconnectedServices.map((s) => (
                <li key={s.id}>
                  <button type="button" className="btn-soft w-full justify-start text-start" onClick={() => setSelectedServiceId(s.id)}>
                    <BrandLogo name={s.id} size={16} />
                    <span>{s.name} — {s.description}</span>
                  </button>
                </li>))}
            </ul>)}
          {serviceSearch.trim() && unconnectedServices.length === 0 && <p className="mt-2 text-sm text-muted">{t('settings.providers.noMatchingServices')}</p>}
        </div>
        {selectedService && (
          <div className="mt-4 rounded-lg border border-border p-4" style={{ background: 'var(--color-surface-muted)' }} aria-label={t('settings.providers.connectHeading', { name: selectedService.name })}>
            <h3 className="font-semibold text-ink">{t('settings.providers.connectHeading', { name: selectedService.name })}</h3>
            <p className="mt-1 text-sm text-muted">{selectedService.description} {selectedService.custom ? t('settings.providers.customServerNote') : t('settings.providers.sharedServerNote')} {t('settings.providers.everyCallLogged')}</p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button type="button" className="btn-primary" disabled={toggleService.isPending} onClick={() => toggleService.mutate({ id: selectedService.id, connected: true })}>{t('settings.providers.connectHeading', { name: selectedService.name })}</button>
              {selectedService.connected && <button type="button" className="btn-danger" disabled={toggleService.isPending} onClick={() => setConfirm({ title: t('settings.providers.disconnectServiceTitle', { name: selectedService.name }), body: t('settings.providers.disconnectServiceBody', { name: selectedService.name }), confirmLabel: t('settings.providers.disconnectServiceConfirm', { name: selectedService.name }), onConfirm: () => toggleService.mutate({ id: selectedService.id, connected: false }) })}>{t('common.disconnect')}</button>}
              {selectedService.custom && <button type="button" className="btn-danger" disabled={removeMyServer.isPending} onClick={() => setConfirm({ title: t('settings.providers.removeServerTitle', { name: selectedService.name }), body: t('settings.providers.removeServerBody'), confirmLabel: t('settings.providers.removeServerConfirm', { name: selectedService.name }), onConfirm: () => removeMyServer.mutate(selectedService.id) })}>{t('settings.providers.removeMyServer')}</button>}
              {selectedService.custom && selectedService.hasApiKey && <button type="button" className="btn-danger" disabled={revokeMyServerKey.isPending} onClick={() => setConfirm({ title: t('settings.providers.removeServerCredTitle', { name: selectedService.name }), body: t('settings.providers.removeServerCredBody'), confirmLabel: t('settings.providers.removeServerCredConfirm'), onConfirm: () => revokeMyServerKey.mutate(selectedService.id) })}>{t('settings.providers.removeServerCredConfirm')}</button>}
              <button type="button" className="btn-ghost" onClick={() => setSelectedServiceId(null)}>{t('common.cancel')}</button>
            </div>
          </div>
        )}
      </div>

      <div
        className="mt-6 rounded-lg border border-border p-4 sm:p-5"
        style={{ background: 'var(--color-surface-muted)' }}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-base font-semibold text-ink">{t('settings.providers.customAppsAdvanced')}</h3>
              <span
                className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide"
                style={{ background: 'var(--color-surface)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' }}
              >
                {t('settings.providers.advancedBadge')}
              </span>
            </div>
            <p className="mt-1 text-sm text-muted">{t('settings.providers.customServerIntro')}</p>
          </div>
          <button
            type="button"
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border text-muted hover:bg-surface-muted hover:text-ink"
            aria-expanded={showCustomAppsAdvanced}
            aria-controls="advanced-custom-app-panel"
            aria-label={t('settings.providers.customAppsAdvanced')}
            onClick={() => setShowCustomAppsAdvanced((v) => !v)}
          >
            <span aria-hidden="true" className={`inline-flex transition-transform ${showCustomAppsAdvanced ? 'rotate-180' : ''}`}>
              <UiIcon name="chevron-down" size={15} />
            </span>
          </button>
        </div>
        {showCustomAppsAdvanced && (
          <div id="advanced-custom-app-panel" className="mt-4 border-t border-border pt-4">
            <div className="grid gap-3 md:grid-cols-2">
              <div><label htmlFor="my-server-id" className="block text-sm font-semibold text-ink">{t('settings.providers.serverIdLabel')}</label><input id="my-server-id" dir="ltr" className="input mt-1" value={myServerId} onChange={(e) => setMyServerId(e.target.value)} placeholder="my-calendar" autoComplete="off" /></div>
              <div><label htmlFor="my-server-name" className="block text-sm font-semibold text-ink">{t('settings.providers.serverNameLabel')}</label><input id="my-server-name" className="input mt-1" value={myServerName} onChange={(e) => setMyServerName(e.target.value)} placeholder={t('settings.providers.serverNamePlaceholder')} /></div>
              <div><label htmlFor="my-server-url" className="block text-sm font-semibold text-ink">{t('settings.providers.serverUrlLabel')}</label><input id="my-server-url" dir="ltr" className="input mt-1" type="url" value={myServerUrl} onChange={(e) => setMyServerUrl(e.target.value)} placeholder="https://example.com/mcp" autoComplete="off" /></div>
              <div><label htmlFor="my-server-key" className="block text-sm font-semibold text-ink">{t('settings.providers.serverCredLabel')}</label><input id="my-server-key" dir="ltr" className="input mt-1" type="password" value={myServerKey} onChange={(e) => setMyServerKey(e.target.value)} placeholder={t('settings.providers.serverCredPlaceholder')} autoComplete="off" /></div>
            </div>
            <div className="mt-3">
              <button type="button" className="btn-primary" disabled={addMyServer.isPending || !myServerId.trim() || !myServerUrl.trim()} onClick={() => addMyServer.mutate()}>{addMyServer.isPending ? t('settings.providers.addingServer') : t('settings.providers.addMyServer')}</button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
