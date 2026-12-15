import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useState } from 'react';
import { ModelPicker } from './model-picker';
import { ProvidersTab } from './providers-tab';
import { isProviderBlockedByPrivacyLock, useProviderSettings } from '../hooks/use-provider-settings';
import type { SettingsQueries } from '../hooks/use-settings-queries';
import type { LlmRoutingConfig, Provider } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  getProviderModels: vi.fn(),
  testProvider: vi.fn(),
  getLlmRouting: vi.fn(),
  updateLlmRouting: vi.fn(),
  updateProviderSecurity: vi.fn(),
  toggleProvider: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  apiRequest: vi.fn(),
  api: {
    getProviderModels: (...args: unknown[]) => mocks.getProviderModels(...args),
    testProvider: (...args: unknown[]) => mocks.testProvider(...args),
    getLlmRouting: (...args: unknown[]) => mocks.getLlmRouting(...args),
    updateLlmRouting: (...args: unknown[]) => mocks.updateLlmRouting(...args),
    updateProviderSecurity: (...args: unknown[]) => mocks.updateProviderSecurity(...args),
    toggleProvider: (...args: unknown[]) => mocks.toggleProvider(...args),
  },
}));

function renderWithQuery(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

function ControlledPicker({ providerId, initial = '' }: { providerId: string; initial?: string }) {
  const [val, setVal] = useState(initial);
  return <ModelPicker providerId={providerId} value={val} onChange={setVal} />;
}

const SAMPLE_PROVIDERS: Provider[] = [
  {
    id: 'openai',
    name: 'OpenAI',
    enabled: true,
    defaultModel: 'gpt-4o',
    costCapPerMonth: 50,
    hasApiKey: true,
    costThisMonth: 5.0,
    costCurrency: 'USD',
    costThisMonthUnavailable: false,
    costThisMonthAud: 5.0,
  },
  {
    id: 'ollama',
    name: 'Ollama',
    enabled: true,
    defaultModel: 'llama3.1',
    baseUrl: 'http://localhost:11434',
    costCapPerMonth: null,
    hasApiKey: false,
    costThisMonth: null,
    costCurrency: 'USD',
    costThisMonthUnavailable: false,
    costThisMonthAud: null,
  },
];

function ProvidersHarness({ initialRouting }: { initialRouting?: LlmRoutingConfig }) {
  const [msg, setMsg] = useState('');
  const queries = {
    providersQ: { isPending: false, isError: false, data: SAMPLE_PROVIDERS },
    mcpQ: { isPending: false, isError: false, data: [] },
    voiceQ: { isPending: false, isError: false, data: null },
    learningQ: { isPending: false, isError: false, data: [] },
  } as unknown as SettingsQueries;
  const model = useProviderSettings({ queries, setMsg });
  void initialRouting;
  return (
    <div>
      {msg && <p role="status">{msg}</p>}
      <ProvidersTab {...model} queries={queries} effectiveCurrency="USD" setConfirm={vi.fn()} />
    </div>
  );
}

describe('ModelPicker', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('loads live discovered models via api.getProviderModels and supports Refresh models (?refresh=true)', async () => {
    mocks.getProviderModels
      .mockResolvedValueOnce({ providerId: 'openai', models: ['gpt-4.1', 'gpt-4o'], source: 'live' })
      .mockResolvedValueOnce({ providerId: 'openai', models: ['gpt-4.1', 'o4-mini'], source: 'live' });

    renderWithQuery(<ControlledPicker providerId="openai" />);

    expect(await screen.findByText('Live (2)')).toBeTruthy();
    expect(mocks.getProviderModels).toHaveBeenCalledWith('openai');

    const input = screen.getByRole('combobox', { name: 'Model' });
    fireEvent.focus(input);
    expect(screen.getByRole('option', { name: /gpt-4\.1/ })).toBeTruthy();
    // When live eligible models are returned, unverified static fallback models are NOT mixed in.
    expect(screen.queryByRole('option', { name: /o3-mini/ })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Refresh models' }));
    await waitFor(() => expect(mocks.getProviderModels).toHaveBeenCalledWith('openai', true));
    expect(await screen.findByRole('option', { name: /o4-mini/ })).toBeTruthy();
  });

  it('allows typing any custom model ID and falls back to MODEL_SUGGESTIONS when upstream returns empty', async () => {
    mocks.getProviderModels.mockResolvedValue({ providerId: 'anthropic', models: [], source: 'fallback' });
    const onChange = vi.fn();

    renderWithQuery(<ModelPicker providerId="anthropic" value="" onChange={onChange} />);

    expect(await screen.findByText('Suggested')).toBeTruthy();
    const input = screen.getByRole('combobox', { name: 'Model' });
    fireEvent.focus(input);
    expect(screen.getByRole('option', { name: /claude-sonnet-4-5/ })).toBeTruthy();

    fireEvent.change(input, { target: { value: 'custom-claude-eval' } });
    expect(onChange).toHaveBeenCalledWith('custom-claude-eval');
  });
});

describe('ProvidersTab Test connection, Base URL, Task routing & AI Privacy controls', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getProviderModels.mockResolvedValue({
      providerId: 'ollama',
      models: ['llama3.1', 'qwen2.5'],
      source: 'live',
    });
    mocks.getLlmRouting.mockResolvedValue({
      taskModels: {
        assistant: { providerId: 'openai', model: 'gpt-4o' },
      },
      localOnlyPrivacyLock: false,
      scrubPiiForCloud: true,
    });
    mocks.updateLlmRouting.mockImplementation(async (body: Partial<LlmRoutingConfig>) => ({
      taskModels: body.taskModels ?? {},
      localOnlyPrivacyLock: Boolean(body.localOnlyPrivacyLock),
      scrubPiiForCloud: Boolean(body.scrubPiiForCloud),
    }));
  });

  it('shows Base URL for Ollama and displays Test connection latency and sanitized errors without leaking keys', async () => {
    mocks.testProvider
      .mockResolvedValueOnce({
        providerId: 'ollama',
        connected: true,
        model: 'llama3.2',
        latencyMs: 12,
        error: null,
      })
      .mockResolvedValueOnce({
        providerId: 'ollama',
        connected: false,
        model: 'llama3.2',
        latencyMs: null,
        error: 'Connection refused on local endpoint.',
      });

    renderWithQuery(<ProvidersHarness />);

    const manageButtons = await screen.findAllByRole('button', { name: 'Manage' });
    fireEvent.click(manageButtons[1]); // Ollama

    const baseUrlInput = screen.getByLabelText('Base URL (optional)') as HTMLInputElement;
    expect(baseUrlInput.value).toBe('http://localhost:11434');
    fireEvent.change(baseUrlInput, { target: { value: 'http://127.0.0.1:11434' } });

    fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'sk-secret-do-not-leak' } });

    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    await waitFor(() =>
      expect(mocks.testProvider).toHaveBeenCalledWith('ollama', {
        model: 'llama3.1',
        baseUrl: 'http://127.0.0.1:11434',
      }),
    );
    expect(await screen.findByText(/Connected · 12 ms — llama3\.2/)).toBeTruthy();
    expect(document.body.textContent).not.toContain('sk-secret-do-not-leak');

    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    expect(await screen.findByText('Connection refused on local endpoint.')).toBeTruthy();
    expect(document.body.textContent).not.toContain('sk-secret-do-not-leak');
  });

  it('saves Task routing and persists Local-Only Privacy Lock & Scrub PII toggles via api.updateLlmRouting', async () => {
    renderWithQuery(<ProvidersHarness />);

    const assistantProvider = await screen.findByLabelText('Assistant provider') as HTMLSelectElement;
    await waitFor(() => expect(assistantProvider.value).toBe('openai'));

    const tailoringProvider = screen.getByLabelText('Resume tailoring provider') as HTMLSelectElement;
    fireEvent.change(tailoringProvider, { target: { value: 'ollama' } });

    const judgeProvider = screen.getByLabelText('Tailoring judge provider') as HTMLSelectElement;
    fireEvent.change(judgeProvider, { target: { value: 'openai' } });

    fireEvent.click(screen.getByRole('button', { name: 'Save routing' }));
    await waitFor(() =>
      expect(mocks.updateLlmRouting).toHaveBeenCalledWith(
        expect.objectContaining({
          taskModels: expect.objectContaining({
            assistant: { providerId: 'openai', model: 'gpt-4o' },
            tailoring: { providerId: 'ollama', model: 'llama3.1' },
            judge: { providerId: 'openai', model: 'gpt-4o' },
          }),
          localOnlyPrivacyLock: false,
          scrubPiiForCloud: true,
        }),
      ),
    );

    const localLock = screen.getByLabelText(/Local-Only Privacy Lock/) as HTMLInputElement;
    expect(localLock.checked).toBe(false);
    fireEvent.click(localLock);
    await waitFor(() =>
      expect(mocks.updateLlmRouting).toHaveBeenLastCalledWith(
        expect.objectContaining({ localOnlyPrivacyLock: true }),
      ),
    );

    const scrubPii = screen.getByLabelText(/Remove personal details from AI requests/) as HTMLInputElement;
    expect(scrubPii.checked).toBe(true);
    fireEvent.click(scrubPii);
    await waitFor(() =>
      expect(mocks.updateLlmRouting).toHaveBeenLastCalledWith(
        expect.objectContaining({ scrubPiiForCloud: false }),
      ),
    );
  });

  it('collapses advanced routing by default and gates Save routing on unsaved changes', async () => {
    mocks.getLlmRouting.mockResolvedValue({
      taskModels: {},
      localOnlyPrivacyLock: false,
      scrubPiiForCloud: true,
    });

    renderWithQuery(<ProvidersHarness />);

    // Collapsed by default when every task uses the default route.
    expect(await screen.findByText('All AI features use OpenAI (gpt-4o) by default.')).toBeTruthy();
    expect(screen.queryByLabelText('Assistant provider')).toBeNull();

    // Expanding reveals the rows; Save is disabled until a route actually changes.
    fireEvent.click(screen.getByRole('button', { name: 'Toggle advanced model routing' }));
    const tailoringProvider = screen.getByLabelText('Resume tailoring provider') as HTMLSelectElement;
    const saveButton = screen.getByRole('button', { name: 'Save routing' }) as HTMLButtonElement;
    expect(saveButton.disabled).toBe(true);

    fireEvent.change(tailoringProvider, { target: { value: 'ollama' } });
    expect((screen.getByRole('button', { name: 'Save routing' }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Save routing' }));
    await waitFor(() =>
      expect(mocks.updateLlmRouting).toHaveBeenCalledWith(
        expect.objectContaining({
          taskModels: expect.objectContaining({ tailoring: { providerId: 'ollama', model: 'llama3.1' } }),
        }),
      ),
    );
  });

  it('skips auto-fetching /models on mount for remote providers when Local-Only Privacy Lock is active, while keeping Test connection explicit', async () => {
    mocks.getLlmRouting.mockResolvedValue({
      taskModels: {
        assistant: { providerId: 'openai', model: 'gpt-4o' },
        tailoring: { providerId: 'ollama', model: 'llama3.1' },
      },
      localOnlyPrivacyLock: true,
      scrubPiiForCloud: true,
    });
    mocks.testProvider.mockResolvedValue({
      providerId: 'openai',
      connected: false,
      model: 'gpt-4o',
      latencyMs: null,
      error: 'Blocked by Local-Only Privacy Lock.',
    });

    renderWithQuery(<ProvidersHarness />);

    await waitFor(() =>
      expect(screen.getByText('Blocked by Local-Only Privacy Lock — remote model refresh paused.')).toBeTruthy(),
    );
    expect(screen.getByText('Privacy locked')).toBeTruthy();

    // Only local Ollama should have probed /models; remote OpenAI must NOT auto-probe on mount.
    await waitFor(() => expect(mocks.getProviderModels).toHaveBeenCalledWith('ollama'));
    expect(mocks.getProviderModels).not.toHaveBeenCalledWith('openai');

    // Opening Manage for OpenAI also skips auto /models probe, while explicit Test connection works honestly.
    const manageButtons = screen.getAllByRole('button', { name: 'Manage' });
    fireEvent.click(manageButtons[0]); // OpenAI
    expect(mocks.getProviderModels).not.toHaveBeenCalledWith('openai');

    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    await waitFor(() => expect(mocks.testProvider).toHaveBeenCalledWith('openai', { model: 'gpt-4o' }));
    expect(await screen.findByText('Blocked by Local-Only Privacy Lock.')).toBeTruthy();

    // Helper checks loopback vs remote openai-compatible rules cleanly.
    expect(isProviderBlockedByPrivacyLock('ollama', true)).toBe(false);
    expect(isProviderBlockedByPrivacyLock('lm-studio', true)).toBe(false);
    expect(isProviderBlockedByPrivacyLock('openai-compatible', true, 'http://127.0.0.1:1234/v1')).toBe(false);
    expect(isProviderBlockedByPrivacyLock('openai-compatible', true, 'http://localhost:8000/v1')).toBe(false);
    expect(isProviderBlockedByPrivacyLock('openai-compatible', true, 'https://api.together.xyz/v1')).toBe(true);
    expect(isProviderBlockedByPrivacyLock('openrouter', true)).toBe(true);
    expect(isProviderBlockedByPrivacyLock('openrouter', false)).toBe(false);
  });
});
