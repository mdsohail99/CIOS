import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, apiRequest, ApiError } from '../../../lib/api';
import {
  LLM_PROVIDERS,
  MCP_SERVICES,
  type LlmRoutingConfig,
  type McpService,
  type Provider,
  type ProviderTestOut,
  type TaskModelsConfig,
  type TaskRouteItem,
} from '../../../lib/types';
import type { SetMsg } from '../types';
import type { SettingsQueries } from './use-settings-queries';

export type ProviderSettingsModel = ReturnType<typeof useProviderSettings>;

export function providerSupportsBaseUrl(providerId: string | null | undefined): boolean {
  return providerId === 'openai-compatible' || providerId === 'ollama' || providerId === 'lm-studio';
}

const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '::1', '[::1]', 'host.docker.internal']);

export function isLoopbackUrl(rawUrl: string | null | undefined): boolean {
  const trimmed = rawUrl?.trim();
  if (!trimmed) return false;
  try {
    const parsed = new URL(trimmed);
    return LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase());
  } catch {
    return false;
  }
}

export function isProviderBlockedByPrivacyLock(
  providerId: string | null | undefined,
  localOnlyPrivacyLock: boolean,
  baseUrl?: string | null,
): boolean {
  if (!localOnlyPrivacyLock || !providerId) return false;
  if (providerId === 'ollama' || providerId === 'lm-studio') return false;
  if (providerId === 'openai-compatible') return !isLoopbackUrl(baseUrl);
  return true;
}

export function useProviderSettings({ queries, setMsg }: { queries: SettingsQueries; setMsg: SetMsg }) {
  const qc = useQueryClient();
  const { providersQ, mcpQ } = queries;
  // Provider select-and-connect state: only the selected entry shows its form.
  const [providerSearch, setProviderSearch] = useState('');
  const [selectedProviderId, setSelectedProviderId] = useState<string | null>(null);
  const [providerModel, setProviderModel] = useState('');
  const [providerBaseUrl, setProviderBaseUrl] = useState('');
  const [providerCostCap, setProviderCostCap] = useState('');
  const [providerResumeConsent, setProviderResumeConsent] = useState(false);
  const [providerReasoningEffort, setProviderReasoningEffort] = useState('');
  // API key entry: typed here, sent once to the vault endpoint, and
  // never shown again — it is never prefilled from the server.
  const [providerApiKey, setProviderApiKey] = useState('');
  const [testResult, setTestResult] = useState<ProviderTestOut | null>(null);
  const [testError, setTestError] = useState<string | null>(null);
  const [routingDraft, setRoutingDraft] = useState<LlmRoutingConfig | null>(null);

  const llmRoutingQ = useQuery({
    queryKey: ['llm-routing'],
    queryFn: () => api.getLlmRouting?.() ?? Promise.resolve(null),
    retry: false,
  });
  // Connected-service select-and-connect state (Gmail excluded: it has its own section).
  const [serviceSearch, setServiceSearch] = useState('');
  const [selectedServiceId, setSelectedServiceId] = useState<string | null>(null);
  // Your own MCP server: added by you, with your own URL and credential.
  const [myServerId, setMyServerId] = useState('');
  const [myServerName, setMyServerName] = useState('');
  const [myServerUrl, setMyServerUrl] = useState('');
  const [myServerKey, setMyServerKey] = useState('');
  // Voice speech-to-text keys, one input per provider (never prefilled).
  const [sttKeys, setSttKeys] = useState<Record<string, string>>({});
  // Voice text-to-speech keys, one input per provider (never prefilled).
  // STT and TTS keys are separate vault entries for the same provider.
  const [ttsKeys, setTtsKeys] = useState<Record<string, string>>({});
  // Learning provider credentials (Udemy client id/secret): one form,
  // shown for the selected provider that needs credentials.
  const [selectedLearningId, setSelectedLearningId] = useState<string | null>(null);
  const [learningClientId, setLearningClientId] = useState('');
  const [learningClientSecret, setLearningClientSecret] = useState('');
  const providers = useMemo<Provider[]>(() => providersQ.data ?? [], [providersQ.data]);
  const connectedProviders = providers.filter((p) => p.enabled);
  const catalogProviders = useMemo<Provider[]>(() => {
    const needle = providerSearch.trim().toLowerCase();
    return LLM_PROVIDERS
      .map((entry) => {
        const live = providers.find((s) => s.id === entry.id);
        return live ?? {
          id: entry.id,
          name: entry.name,
          enabled: false,
          defaultModel: null,
          costCapPerMonth: null,
          hasApiKey: false,
          costThisMonth: null,
          costCurrency: null,
          costThisMonthUnavailable: false,
          costThisMonthAud: null,
        } as Provider;
      })
      .filter((p) => !needle || p.name.toLowerCase().includes(needle) || p.id.toLowerCase().includes(needle) || (p.defaultModel ?? '').toLowerCase().includes(needle));
  }, [providers, providerSearch]);
  const unconnectedProviders = useMemo(() => {
    const needle = providerSearch.trim().toLowerCase();
    return LLM_PROVIDERS.filter((p) => !providers.find((s) => s.id === p.id)?.enabled)
      .filter((p) => !needle || p.name.toLowerCase().includes(needle));
  }, [providers, providerSearch]);
  const selectedProvider = selectedProviderId
    ? providers.find((p) => p.id === selectedProviderId)
      ?? { id: selectedProviderId, name: LLM_PROVIDERS.find((p) => p.id === selectedProviderId)?.name ?? selectedProviderId, enabled: false, defaultModel: null, costCapPerMonth: null, hasApiKey: false, costThisMonth: null, costCurrency: null, costThisMonthUnavailable: false, costThisMonthAud: null } as Provider
    : null;

  const mcpServices = useMemo<McpService[]>(() => mcpQ.data ?? MCP_SERVICES.map((s) => ({ ...s, connected: false })), [mcpQ.data]);
  const otherServices = useMemo(() => mcpServices.filter((s) => s.id !== 'gmail'), [mcpServices]);
  const connectedServices = otherServices.filter((s) => s.connected);
  const unconnectedServices = useMemo(() => {
    const needle = serviceSearch.trim().toLowerCase();
    return otherServices.filter((s) => !s.connected)
      .filter((s) => !needle || s.name.toLowerCase().includes(needle) || s.description.toLowerCase().includes(needle));
  }, [otherServices, serviceSearch]);
  const selectedService = selectedServiceId ? otherServices.find((s) => s.id === selectedServiceId) ?? null : null;

  function openProviderForm(p: { id: string; name: string }) {
    const current = providers.find((s) => s.id === p.id);
    setSelectedProviderId(p.id);
    setProviderModel(current?.defaultModel ?? '');
    setProviderBaseUrl(current?.baseUrl ?? '');
    setProviderCostCap(current?.costCapPerMonth != null ? String(current.costCapPerMonth) : '');
    setProviderResumeConsent(current?.resumeConsent ?? false);
    setProviderReasoningEffort(current?.reasoningEffort ?? '');
    setProviderApiKey('');
    setTestResult(null);
    setTestError(null);
  }
  const toggleProvider = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => api.toggleProvider(id, enabled),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['providers'] }); setSelectedProviderId(null); setMsg('Provider disconnected.'); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Provider change failed.'),
  });
  const connectProvider = useMutation({
    mutationFn: async () => {
      const pid = selectedProviderId ?? '';
      const trimmedKey = providerApiKey.trim();
      if (trimmedKey) {
        await apiRequest<Provider>(`/api/v1/providers/${pid}/key`, { method: 'POST', body: { apiKey: trimmedKey } });
      }
      const updated = await api.updateProviderSecurity(pid, {
        defaultModel: providerModel.trim() || undefined,
        costCapPerMonth: providerCostCap ? Number(providerCostCap) : undefined,
        enabled: true, resumeConsent: providerResumeConsent,
        reasoningEffort: providerReasoningEffort || null,
        ...(providerSupportsBaseUrl(pid)
          ? { baseUrl: providerBaseUrl.trim() || null }
          : {}),
      });
      return { updated, savedKey: Boolean(trimmedKey) };
    },
    onSuccess: ({ updated, savedKey }) => {
      void qc.invalidateQueries({ queryKey: ['providers'] });
      void qc.invalidateQueries({ queryKey: ['provider-models', selectedProviderId] });
      if (savedKey) setProviderApiKey('');
      const hasKeyNow = savedKey || Boolean(updated?.hasApiKey);
      setMsg(
        hasKeyNow
          ? 'Provider connected and ready.'
          : 'Provider connected. Open Manage to add its API key — the key is stored in the secure vault and never shown again.',
      );
      setSelectedProviderId(null);
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not connect this provider.'),
  });
  const testProviderConnection = useMutation({
    mutationFn: () => api.testProvider(selectedProviderId ?? '', {
      model: providerModel.trim() || undefined,
      ...(providerSupportsBaseUrl(selectedProviderId) && providerBaseUrl.trim()
        ? { baseUrl: providerBaseUrl.trim() }
        : {}),
    }),
    onMutate: () => {
      setTestResult(null);
      setTestError(null);
    },
    onSuccess: (res) => {
      setTestResult(res);
      if (!res.connected) setTestError(res.error ?? 'Connection test failed.');
    },
    onError: (e) => {
      setTestResult(null);
      setTestError(e instanceof ApiError ? e.message : 'Connection test failed.');
    },
  });
  const saveProviderKey = useMutation({
    mutationFn: () => apiRequest<Provider>(`/api/v1/providers/${selectedProviderId ?? ''}/key`, { method: 'POST', body: { apiKey: providerApiKey } }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['providers'] });
      void qc.invalidateQueries({ queryKey: ['provider-models', selectedProviderId] });
      setProviderApiKey('');
      setMsg('API key saved in the secure vault. It is never shown again.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not save the API key.'),
  });
  const revokeProviderKey = useMutation({
    mutationFn: () => apiRequest<Provider>(`/api/v1/providers/${selectedProviderId ?? ''}/key`, { method: 'DELETE' }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['providers'] }); setMsg('API key removed.'); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not remove the API key.'),
  });
  const toggleService = useMutation({
    mutationFn: ({ id, connected }: { id: string; connected: boolean }) => api.toggleMcpServer(id, connected),
    onSuccess: (_r, vars) => {
      void qc.invalidateQueries({ queryKey: ['mcp-servers'] });
      setSelectedServiceId(null);
      setMsg(vars.connected ? 'Service connected.' : 'Service disconnected.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Connection change failed.'),
  });
  // Your own MCP server (own URL + own credential, no admin needed).
  const addMyServer = useMutation({
    mutationFn: () => api.addMyMcpServer({
      serverId: myServerId.trim(), name: myServerName.trim() || undefined,
      url: myServerUrl.trim(), apiKey: myServerKey.trim() || undefined,
    }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['mcp-servers'] });
      setMyServerId(''); setMyServerName(''); setMyServerUrl(''); setMyServerKey('');
      setMsg('Your server was added. Enable it in Connected services to use it.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not add your server.'),
  });
  const removeMyServer = useMutation({
    mutationFn: (id: string) => api.deleteMyMcpServer(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['mcp-servers'] });
      setSelectedServiceId(null);
      setMsg('Your server was removed.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not remove your server.'),
  });
  // Remove only the stored credential for your own MCP server — the
  // server itself stays, so this is the way to rotate a credential
  // without deleting the server.
  const revokeMyServerKey = useMutation({
    mutationFn: (id: string) => api.revokeMyMcpServerKey(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['mcp-servers'] });
      setMsg('Server credential removed. The server was not removed.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not remove the server credential.'),
  });
  // Voice speech-to-text keys: stored per user in the secure vault.
  const saveSttKey = useMutation({
    mutationFn: (providerId: string) => api.storeSttKey(providerId, sttKeys[providerId] ?? ''),
    onSuccess: (_r, providerId) => {
      void qc.invalidateQueries({ queryKey: ['voice-status'] });
      setSttKeys((s) => ({ ...s, [providerId]: '' }));
      setMsg('Voice key saved in the secure vault. It is never shown again.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not save the voice key.'),
  });
  const revokeSttKey = useMutation({
    mutationFn: (providerId: string) => api.revokeSttKey(providerId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['voice-status'] });
      setMsg('Voice key removed.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not remove the voice key.'),
  });
  // Voice text-to-speech keys: stored per user in the secure vault,
  // separate from the speech-to-text key for the same provider.
  const saveTtsKey = useMutation({
    mutationFn: (providerId: string) => api.storeTtsKey?.(providerId, ttsKeys[providerId] ?? '') ?? Promise.resolve({ providerId, hasApiKey: false }),
    onSuccess: (_r, providerId) => {
      void qc.invalidateQueries({ queryKey: ['voice-status'] });
      setTtsKeys((s) => ({ ...s, [providerId]: '' }));
      setMsg('Voice key saved in the secure vault. It is never shown again.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not save the voice key.'),
  });
  const revokeTtsKey = useMutation({
    mutationFn: (providerId: string) => api.revokeTtsKey?.(providerId) ?? Promise.resolve({ providerId, hasApiKey: false }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['voice-status'] });
      setMsg('Voice key removed.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not remove the voice key.'),
  });
  // Learning provider credentials (Udemy client id/secret): stored
  // per user in the secure vault, never shown again.
  const saveLearningKey = useMutation({
    mutationFn: () => api.storeLearningProviderKey(selectedLearningId ?? '', {
      clientId: learningClientId.trim() || undefined,
      clientSecret: learningClientSecret.trim() || undefined,
    }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['learning-providers-settings'] });
      setLearningClientId(''); setLearningClientSecret(''); setSelectedLearningId(null);
      setMsg('Learning provider credentials saved in the secure vault. They are never shown again.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not save the learning credentials.'),
  });
  // Remove the stored credentials for a learning provider (the server
  // also disconnects it — it cannot return anything without them).
  const revokeLearningKey = useMutation({
    mutationFn: (providerId: string) => api.revokeLearningProviderKey(providerId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['learning-providers-settings'] });
      setSelectedLearningId(null); setLearningClientId(''); setLearningClientSecret('');
      setMsg('Learning credentials removed. No credentials are stored for this provider now.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not remove the learning credentials.'),
  });

  const llmRouting: LlmRoutingConfig = routingDraft ?? llmRoutingQ.data ?? {
    taskModels: {},
    localOnlyPrivacyLock: false,
    scrubPiiForCloud: true,
  };

  function setTaskRoute(taskKey: keyof TaskModelsConfig, route: TaskRouteItem | null) {
    setRoutingDraft({
      ...llmRouting,
      taskModels: {
        ...llmRouting.taskModels,
        [taskKey]: route ? { providerId: route.providerId, model: route.model ?? '' } : null,
      },
    });
  }

  const saveLlmRouting = useMutation({
    mutationFn: (next: Partial<LlmRoutingConfig>) => api.updateLlmRouting(next),
    onSuccess: (saved) => {
      qc.setQueryData(['llm-routing'], saved);
      setRoutingDraft(null);
      void qc.invalidateQueries({ queryKey: ['llm-routing'] });
      setMsg('AI routing and privacy settings saved.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not save AI routing settings.'),
  });

  function toggleLocalOnlyPrivacyLock(enabled: boolean) {
    const next: LlmRoutingConfig = { ...llmRouting, localOnlyPrivacyLock: enabled };
    setRoutingDraft(next);
    saveLlmRouting.mutate(next);
  }

  function toggleScrubPiiForCloud(enabled: boolean) {
    const next: LlmRoutingConfig = { ...llmRouting, scrubPiiForCloud: enabled };
    setRoutingDraft(next);
    saveLlmRouting.mutate(next);
  }

  return {
    providerSearch, setProviderSearch, selectedProviderId, setSelectedProviderId, providerModel, setProviderModel,
    providerBaseUrl, setProviderBaseUrl,
    providerCostCap, setProviderCostCap, providerResumeConsent, setProviderResumeConsent, providerReasoningEffort, setProviderReasoningEffort, providerApiKey, setProviderApiKey,
    testResult, testError, testProviderConnection,
    llmRoutingQ, llmRouting, setTaskRoute, saveLlmRouting, toggleLocalOnlyPrivacyLock, toggleScrubPiiForCloud,
    providers,
    serviceSearch, setServiceSearch, selectedServiceId, setSelectedServiceId,
    myServerId, setMyServerId, myServerName, setMyServerName, myServerUrl, setMyServerUrl, myServerKey, setMyServerKey,
    sttKeys, setSttKeys, ttsKeys, setTtsKeys,
    selectedLearningId, setSelectedLearningId, learningClientId, setLearningClientId, learningClientSecret, setLearningClientSecret,
    connectedProviders, catalogProviders, unconnectedProviders, selectedProvider, openProviderForm,
    connectedServices, unconnectedServices, selectedService,
    toggleProvider, connectProvider, saveProviderKey, revokeProviderKey,
    toggleService, addMyServer, removeMyServer, revokeMyServerKey,
    saveSttKey, revokeSttKey, saveTtsKey, revokeTtsKey, saveLearningKey, revokeLearningKey,
  };
}
