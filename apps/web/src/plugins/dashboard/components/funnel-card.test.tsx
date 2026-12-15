// Section 4.2 dashboard funnel: the four bars are cumulative and can never
// widen, the source table shows per-source response rates, and an empty
// funnel says so instead of drawing zero-width bars.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { FunnelCard, SourceEffectivenessCard } from './funnel-card';
import type { Funnel } from '../../../lib/types';

const mocks = vi.hoisted(() => ({ getFunnel: vi.fn() }));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: { getFunnel: (...a: unknown[]) => mocks.getFunnel(...a) },
}));

const FUNNEL: Funnel = {
  funnel: [
    { stage: 'Applied', count: 10, rate: 100 },
    { stage: 'Shortlisted', count: 4, rate: 40 },
    { stage: 'Interview', count: 2, rate: 20 },
    { stage: 'Offer', count: 1, rate: 10 },
  ],
  sources: [
    { source: 'greenhouse', applied: 6, responded: 3, interviews: 2, responseRate: 50 },
    { source: 'linkedin', applied: 4, responded: 1, interviews: 0, responseRate: 25 },
  ],
  activeBatch: null,
};

function renderAll() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter><FunnelCard /><SourceEffectivenessCard /></MemoryRouter>
    </QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getFunnel.mockResolvedValue(FUNNEL);
});

describe('FunnelCard', () => {
  it('renders the four cumulative stages, each bar no wider than the one above', async () => {
    const { container } = renderAll();
    const bars = await screen.findAllByRole('img');
    expect(bars.map((b) => b.getAttribute('aria-label'))).toEqual([
      'Applied: 10 (100%)', 'Shortlisted: 4 (40%)', 'Interview: 2 (20%)', 'Offer: 1 (10%)',
    ]);
    const widths = Array.from(container.querySelectorAll('span[role="img"] > span'))
      .map((el) => parseFloat((el as HTMLElement).style.width));
    expect(widths).toEqual([100, 40, 20, 10]);
    for (let i = 1; i < widths.length; i += 1) expect(widths[i]).toBeLessThanOrEqual(widths[i - 1]);
  });

  it('an empty funnel states no applications were sent, never zero-width bars', async () => {
    mocks.getFunnel.mockResolvedValue({
      funnel: [{ stage: 'Applied', count: 0, rate: 0 }, { stage: 'Shortlisted', count: 0, rate: 0 },
        { stage: 'Interview', count: 0, rate: 0 }, { stage: 'Offer', count: 0, rate: 0 }],
      sources: [], activeBatch: null,
    });
    renderAll();
    expect(await screen.findByText(/No applications sent yet — your progress chart starts once you send one\./)).toBeTruthy();
    expect(screen.queryByRole('img')).toBeNull();
  });
});

describe('SourceEffectivenessCard', () => {
  it('shows per-source applied / replied / interviews / response rate', async () => {
    renderAll();
    const table = await screen.findByRole('table');
    expect(table).toBeTruthy();
    expect(screen.getByText('Greenhouse')).toBeTruthy();
    expect(screen.getByText('50%')).toBeTruthy();
    expect(screen.getByText('25%')).toBeTruthy();
    expect(screen.getByText('Best job boards')).toBeTruthy();
  });

  it('renders nothing at all with no sources and no active batch', async () => {
    mocks.getFunnel.mockResolvedValue({ ...FUNNEL, sources: [], activeBatch: null });
    const { container } = renderAll();
    await screen.findAllByRole('img');
    expect(container.querySelector('section[aria-labelledby="source-effectiveness"]')).toBeNull();
    expect(screen.queryByText('Active batch')).toBeNull();
  });

  it('shows the running batch with a link to the batch panel', async () => {
    mocks.getFunnel.mockResolvedValue({
      ...FUNNEL,
      activeBatch: { id: 'b1', mode: 'review', status: 'running', counts: { total: 5, completed: 2, applied: 1, readyToSubmit: 1 } },
    });
    renderAll();
    expect(await screen.findByText('Active batch')).toBeTruthy();
    expect(screen.getByText('2 of 5 processed · 1 applied · 1 ready to submit')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Open the batch panel' }).getAttribute('href')).toBe('/applications');
  });
});
