// Batch apply UI: preflight is the gate, Hybrid/Auto need explicit consent,
// Review never asks for it, Pause only while running, and each item shows
// the design-system status label rather than a friendly invention.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { BatchPanel } from './batch-panel';
import type { ApplicationBatchOut, ApplicationBatchPreflight } from '../../../lib/types';

const NOW = '2026-12-05T10:00:00Z';

function batch(over: Partial<ApplicationBatchOut> = {}): ApplicationBatchOut {
  return {
    id: 'batch-1', mode: 'review', status: 'running', consentConfirmed: false, maxItems: 5,
    counts: {
      total: 4, completed: 1, readyToSubmit: 1, applied: 1,
      waitingForUser: 0, expired: 1, submissionUnknown: 0, failed: 0,
    },
    createdAt: NOW, updatedAt: NOW, ...over,
  };
}

const READY: ApplicationBatchPreflight = { ready: true, eligible: 2, blocked: 0, checks: [] };

let preflight: ApplicationBatchPreflight;
let batches: ApplicationBatchOut[];
let detail: ApplicationBatchOut | null;
let created: ApplicationBatchOut;
let requests: Array<{ url: string; method: string; body: unknown }>;

beforeEach(() => {
  preflight = READY;
  batches = [];
  detail = null;
  created = batch({ status: 'queued' });
  requests = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? 'GET').toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    requests.push({ url, method, body });
    const json = (payload: unknown, status = 200) =>
      ({ ok: status < 400, status, json: async () => payload }) as unknown as Response;
    if (url.endsWith('/applications/batches/preflight')) return json(preflight);
    if (url.endsWith('/applications/batches') && method === 'POST') return json(created);
    if (url.endsWith('/applications/batches')) return json(batches);
    if (url.endsWith('/pause')) return json({ ...(detail ?? batches[0]), status: 'paused' });
    if (url.endsWith('/resume')) return json({ ...(detail ?? batches[0]), status: 'running' });
    if (url.endsWith('/cancel')) return json({ ...(detail ?? batches[0]), status: 'cancelled' });
    return json(detail ?? batches[0] ?? batch(), 200);
  });
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function renderPanel(props: { jobIds?: string[] } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}><MemoryRouter><BatchPanel {...props} /></MemoryRouter></QueryClientProvider>,
  );
}

const startButton = () => screen.getByRole('button', { name: 'Start batch' });
const consentBox = () => screen.queryByRole('checkbox', { name: /I authorize CIOS/ });
const startPost = () => requests.find((r) => r.method === 'POST' && r.url.endsWith('/applications/batches'));

describe('BatchPanel preflight gate', () => {
  it('keeps Start batch disabled and names each failed check while preflight is not ready', async () => {
    preflight = {
      ready: false, eligible: 1, blocked: 2, checks: [
        { key: 'email', label: 'A Gmail account is connected', ok: true },
        { key: 'resume', label: 'An approved master resume exists', ok: false, detail: 'Approve a master resume in Settings.' },
      ],
    };
    renderPanel({ jobIds: ['job-1', 'job-2'] });

    expect(await screen.findByText('An approved master resume exists')).toBeTruthy();
    expect(screen.getByText('Approve a master resume in Settings.')).toBeTruthy();
    expect(screen.getByText('1 eligible, 2 not eligible — not ready to start')).toBeTruthy();
    expect(startButton()).toBeDisabled();
  });
});

describe('BatchPanel consent gate', () => {
  it('gates Auto behind a visible consent tick and sends consentConfirmed: true', async () => {
    created = batch({ mode: 'auto', status: 'queued', consentConfirmed: true });
    renderPanel({ jobIds: ['job-1', 'job-2'] });
    await screen.findByText('2 eligible, 0 not eligible — ready to start');

    fireEvent.change(screen.getByLabelText('Batch mode'), { target: { value: 'auto' } });
    await waitFor(() => expect(screen.getByText('2 eligible, 0 not eligible — ready to start')).toBeTruthy());
    expect(consentBox()).toBeTruthy();
    expect(startButton()).toBeDisabled();

    fireEvent.click(consentBox() as HTMLElement);
    await waitFor(() => expect(startButton()).not.toBeDisabled());

    // Start is still an explicit confirmation: nothing is sent until the dialog is accepted.
    fireEvent.click(startButton());
    const dialog = await screen.findByRole('dialog', { name: 'Confirm auto submissions' });
    expect(startPost()).toBeUndefined();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm and start' }));

    await waitFor(() => expect(startPost()?.body).toMatchObject({
      mode: 'auto', jobIds: ['job-1', 'job-2'], consentConfirmed: true, maxItems: 2,
    }));
  });

  it('caps at 100, says so in the composer, and sends the capped count as maxItems', async () => {
    const ids = Array.from({ length: 101 }, (_, i) => `job-${i + 1}`);
    renderPanel({ jobIds: ids });
    await screen.findByText('2 eligible, 0 not eligible — ready to start');
    expect(screen.getByText('Batches cap at 100 jobs — only the first 100 will run.')).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Batch mode'), { target: { value: 'auto' } });
    fireEvent.click(await screen.findByRole('checkbox', { name: /I authorize CIOS/ }));
    await waitFor(() => expect(startButton()).not.toBeDisabled());
    fireEvent.click(startButton());

    // The dialog counts what will run, not what was ticked.
    const dialog = await screen.findByRole('dialog', { name: 'Confirm auto submissions' });
    expect(within(dialog).getByText(/CIOS will submit 100 of your 101 selected eligible applications/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm and start' }));

    await waitFor(() => expect(startPost()?.body).toMatchObject({
      mode: 'auto', consentConfirmed: true, maxItems: 100,
    }));
    expect((startPost()?.body as { jobIds: string[] }).jobIds).toHaveLength(101);
  });

  it('asks for the same consent in Hybrid mode', async () => {
    renderPanel({ jobIds: ['job-1'] });
    await screen.findByText('2 eligible, 0 not eligible — ready to start');
    fireEvent.change(screen.getByLabelText('Batch mode'), { target: { value: 'hybrid' } });
    expect(await screen.findByRole('checkbox', { name: /I authorize CIOS/ })).toBeTruthy();
    expect(startButton()).toBeDisabled();
  });
});

describe('BatchPanel Review mode', () => {
  it('has no consent gate and starts directly with consentConfirmed: false', async () => {
    renderPanel({ jobIds: ['job-1'] });
    await screen.findByText('2 eligible, 0 not eligible — ready to start');

    expect(consentBox()).toBeNull();
    expect(startButton()).not.toBeDisabled();

    fireEvent.click(startButton());
    await waitFor(() => expect(startPost()?.body).toMatchObject({
      mode: 'review', jobIds: ['job-1'], consentConfirmed: false, maxItems: 1,
    }));
    expect(screen.queryByText(/Batches cap at/)).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('BatchPanel controls', () => {
  it('enables Pause only while the batch is running', async () => {
    batches = [batch({ status: 'running' })];
    detail = batch({ status: 'running', items: [] });
    renderPanel();

    expect(await screen.findByRole('button', { name: 'Pause' })).not.toBeDisabled();
    expect(screen.getByRole('button', { name: 'Resume' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel batch' })).not.toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: 'Pause' }));
    await waitFor(() => expect(requests.some((r) => r.method === 'POST' && r.url.endsWith('/pause'))).toBe(true));
  });

  it('enables Resume only while the batch is paused', async () => {
    batches = [batch({ status: 'paused' })];
    detail = batch({ status: 'paused', items: [] });
    renderPanel();

    expect(await screen.findByRole('button', { name: 'Resume' })).not.toBeDisabled();
    expect(screen.getByRole('button', { name: 'Pause' })).toBeDisabled();
  });

  it('disables every control once the batch is finished', async () => {
    batches = [batch({ status: 'completed' })];
    detail = batch({ status: 'completed', items: [] });
    renderPanel();

    expect(await screen.findByRole('button', { name: 'Pause' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Resume' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel batch' })).toBeDisabled();
  });
});

describe('BatchPanel item statuses', () => {
  it('renders every item with the design-system status label', async () => {
    batches = [batch()];
    detail = batch({
      items: [
        { id: 'i1', jobId: 'job-1', applicationId: 'app-1', status: 'ready-to-submit', detail: null, updatedAt: NOW },
        { id: 'i2', jobId: 'job-2', applicationId: 'app-2', status: 'applied', detail: null, updatedAt: NOW },
        { id: 'i3', jobId: 'job-3', applicationId: null, status: 'expired', detail: 'Posting closed.', updatedAt: NOW },
        { id: 'i4', jobId: 'job-4', applicationId: null, status: 'waiting-for-user', detail: null, updatedAt: NOW },
        { id: 'i5', jobId: 'job-5', applicationId: null, status: 'submission-unknown', detail: null, updatedAt: NOW },
      ],
    });
    renderPanel();

    expect(await screen.findByText('Ready to submit')).toBeTruthy();
    expect(screen.getByText('Applied')).toBeTruthy();
    expect(screen.getByText('Expired')).toBeTruthy();
    expect(screen.getByText('Waiting for you')).toBeTruthy();
    expect(screen.getByText('Submission unconfirmed')).toBeTruthy();
    expect(screen.getByText('Posting closed.')).toBeTruthy();
    expect(screen.getByText('1 of 4 completed — 25%')).toBeTruthy();
  });
});
