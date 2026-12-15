import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import { MODEL_SUGGESTIONS } from '../constants';
import { UiIcon } from '../../../components/icons/ui-icon';

export interface ModelPickerProps {
  providerId: string;
  value: string;
  onChange: (model: string) => void;
  baseUrl?: string;
  id?: string;
  label?: string;
  placeholder?: string;
  disabled?: boolean;
  privacyLocked?: boolean;
  hasApiKey?: boolean;
  alwaysFresh?: boolean;
}

export function ModelPicker({
  providerId,
  value,
  onChange,
  baseUrl,
  id = 'provider-model',
  label,
  placeholder,
  disabled = false,
  privacyLocked = false,
  hasApiKey,
  alwaysFresh = false,
}: ModelPickerProps) {
  const { t } = useTranslation();
  const effectiveLabel = label ?? t('settings.providers.modelLabel');
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [filtering, setFiltering] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  const trimmedBaseUrl = (baseUrl ?? '').trim();
  const modelsQ = useQuery({
    queryKey: ['provider-models', providerId, alwaysFresh ? 'fresh' : 'default', trimmedBaseUrl],
    queryFn: () => {
      if (!api.getProviderModels) return Promise.resolve(null);
      if (alwaysFresh) {
        return trimmedBaseUrl
          ? api.getProviderModels(providerId, true, trimmedBaseUrl)
          : api.getProviderModels(providerId, true);
      }
      return api.getProviderModels(providerId);
    },
    enabled: Boolean(providerId) && !privacyLocked,
    staleTime: alwaysFresh ? 0 : undefined,
    refetchOnMount: alwaysFresh ? 'always' : undefined,
    retry: false,
  });

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
        setFiltering(false);
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    return () => document.removeEventListener('mousedown', onPointerDown);
  }, [open]);

  const liveModels = useMemo(
    () => (modelsQ.data?.models ?? []).filter((m): m is string => typeof m === 'string' && m.trim().length > 0),
    [modelsQ.data],
  );
  const fallbackModels = useMemo(() => MODEL_SUGGESTIONS[providerId] ?? [], [providerId]);

  const mergedModels = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    // When live models are returned for the key (or a key is stored), show ONLY
    // eligible models returned by the provider — never mix unverified hardcoded models.
    const sourceList = liveModels.length > 0
      ? liveModels
      : (hasApiKey ? [] : fallbackModels);
    for (const raw of sourceList) {
      const m = raw.trim();
      if (m && !seen.has(m)) {
        seen.add(m);
        out.push(m);
      }
    }
    return out;
  }, [liveModels, fallbackModels, hasApiKey]);

  const visibleModels = useMemo(() => {
    const needle = filtering ? value.trim().toLowerCase() : '';
    if (!needle) return mergedModels;
    return mergedModels.filter((m) => m.toLowerCase().includes(needle));
  }, [filtering, mergedModels, value]);

  const listboxId = `${id}-options`;
  const effectivePlaceholder = placeholder
    ?? (hasApiKey === false
      ? t('settings.providers.saveKeyForModelsPlaceholder')
      : (mergedModels[0] ? t('settings.providers.selectEligibleModelPlaceholder') : t('settings.providers.modelPlaceholder')));

  async function handleRefresh() {
    if (!providerId || !api.getProviderModels || disabled || privacyLocked) return;
    setRefreshing(true);
    setRefreshError(null);
    try {
      const fresh = trimmedBaseUrl
        ? await api.getProviderModels(providerId, true, trimmedBaseUrl)
        : await api.getProviderModels(providerId, true);
      qc.setQueryData(['provider-models', providerId, alwaysFresh ? 'fresh' : 'default', trimmedBaseUrl], fresh);
    } catch (e) {
      setRefreshError(e instanceof ApiError ? e.message : 'Could not refresh models.');
    } finally {
      setRefreshing(false);
    }
  }

  function selectModel(model: string) {
    onChange(model);
    setOpen(false);
    setFiltering(false);
  }

  const isCached = !privacyLocked && Boolean(modelsQ.data?.cached || modelsQ.data?.source === 'cache');
  const isLive = !privacyLocked && modelsQ.data?.source === 'live' && liveModels.length > 0;
  const queryErrorMsg = privacyLocked
    ? null
    : refreshError
      ?? (modelsQ.isError
        ? (modelsQ.error instanceof ApiError ? modelsQ.error.message : 'Could not load models.')
        : modelsQ.data?.error ?? null);

  return (
    <div ref={containerRef} className="relative min-w-0" data-base-url={baseUrl || undefined}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label htmlFor={id} className="block text-sm font-semibold text-ink">{effectiveLabel}</label>
        <div className="flex items-center gap-2">
          {privacyLocked ? (
            <span
              className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold"
              style={{ background: 'var(--color-surface-muted)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' }}
            >
              {t('settings.providers.privacyLocked')}
            </span>
          ) : modelsQ.isFetching || refreshing ? (
            <span role="status" className="text-[11px] font-medium text-muted">
              {refreshing ? t('common.refreshing') : t('settings.providers.loadingModels')}
            </span>
          ) : isCached ? (
            <span
              className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold"
              style={{ background: 'var(--color-surface-muted)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' }}
            >
              {t('settings.providers.cached')}
            </span>
          ) : isLive ? (
            <span
              className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold"
              style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}
            >
              {t('settings.providers.liveCount', { count: liveModels.length })}
            </span>
          ) : fallbackModels.length > 0 ? (
            <span
              className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold"
              style={{ background: 'var(--color-surface-muted)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' }}
            >
              {t('settings.providers.suggested')}
            </span>
          ) : null}
          <button
            type="button"
            className="text-xs font-semibold underline disabled:opacity-50"
            style={{ color: 'var(--color-primary)' }}
            disabled={disabled || privacyLocked || !providerId || refreshing}
            onClick={() => void handleRefresh()}
          >
            {t('settings.providers.refreshModels')}
          </button>
        </div>
      </div>

      <div className="relative mt-1 flex items-center">
        <input
          id={id}
          dir="ltr"
          role="combobox"
          aria-expanded={open}
          aria-controls={listboxId}
          aria-autocomplete="list"
          className="input pe-9"
          value={value}
          disabled={disabled}
          onFocus={() => setOpen(true)}
          onChange={(e) => {
            onChange(e.target.value);
            setFiltering(true);
            setOpen(true);
            setActiveIndex(0);
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') {
              e.preventDefault();
              setOpen(true);
              setActiveIndex((i) => Math.min(Math.max(0, visibleModels.length - 1), i + 1));
            } else if (e.key === 'ArrowUp') {
              e.preventDefault();
              setActiveIndex((i) => Math.max(0, i - 1));
            } else if (e.key === 'Enter' && open && visibleModels[activeIndex]) {
              e.preventDefault();
              selectModel(visibleModels[activeIndex]);
            } else if (e.key === 'Escape') {
              setOpen(false);
              setFiltering(false);
            }
          }}
          placeholder={effectivePlaceholder}
        />
        <button
          type="button"
          aria-label={`Toggle ${effectiveLabel.toLowerCase()} suggestions`}
          disabled={disabled}
          onClick={() => {
            setOpen((v) => !v);
            setFiltering(false);
          }}
          className="absolute end-2 flex h-7 w-7 items-center justify-center rounded-md text-muted hover:bg-surface-muted hover:text-ink disabled:opacity-50"
        >
          <UiIcon name="chevron-down" size={14} />
        </button>
      </div>

      {privacyLocked && (
        <p role="status" className="mt-1 text-xs text-muted">
          {t('settings.providers.privacyLockedNote')}
        </p>
      )}

      {queryErrorMsg && (
        <p role="status" className="mt-1 text-xs" style={{ color: 'var(--color-error)' }}>
          {queryErrorMsg}
        </p>
      )}

      {open && !disabled && (
        <div
          id={listboxId}
          role="listbox"
          aria-label={`${effectiveLabel} options`}
          className="absolute inset-x-0 z-20 mt-1 max-h-56 overflow-y-auto rounded-lg border border-border p-1 shadow-lg"
          style={{ background: 'var(--color-surface)' }}
        >
          {visibleModels.length === 0 ? (
            <p className="px-3 py-2 text-xs text-muted">
              {value.trim()
                ? t('settings.providers.noModelMatches', { model: value.trim() })
                : t('settings.providers.noEligibleModelsYet')}
            </p>
          ) : (
            visibleModels.map((model, idx) => {
              const isSelected = value === model;
              const isDiscovered = liveModels.includes(model);
              return (
                <button
                  key={model}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  onClick={() => selectModel(model)}
                  className={`flex w-full items-center justify-between gap-2 rounded-md px-3 py-1.5 text-start text-xs transition-colors ${
                    idx === activeIndex || isSelected ? 'bg-surface-muted font-semibold text-ink' : 'text-ink hover:bg-surface-muted'
                  }`}
                >
                  <span className="min-w-0 truncate">{model}</span>
                  <span className="shrink-0 text-[11px] text-muted">
                    {isDiscovered ? t('settings.providers.discovered') : t('settings.providers.fallback')}
                  </span>
                </button>
              );
            })
          )}
        </div>
      )}
    </div>
  );
}
