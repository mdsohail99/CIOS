// Section 4.2 Career Advisor roadmap: readiness renders as a bounded
// score/100 bar, the roadmap keeps the server's order, and an unmeasured
// market says so instead of showing a fake 0% readiness.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { GrowthRoadmap } from './growth-roadmap';
import type { CareerAdvisor } from '../../../lib/types';

const mocks = vi.hoisted(() => ({ getCareerAdvisor: vi.fn() }));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: { getCareerAdvisor: (...a: unknown[]) => mocks.getCareerAdvisor(...a) },
}));

function advisor(over: Partial<CareerAdvisor> = {}): CareerAdvisor {
  return {
    readinessScore: 62, coverage: 0.5, matched: ['python'], missing: ['kubernetes', 'terraform'],
    roadmap: [
      { skill: 'kubernetes', priority: 'high', demandScore: 88, lift: 6, reason: 'Asked for in 8 of 10 postings.' },
      { skill: 'terraform', priority: 'medium', demandScore: 55, lift: 3, reason: 'Asked for in 5 of 10 postings.' },
    ],
    summary: 'You cover half of the skills the market asks for.', ...over,
  };
}

function renderCard() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><GrowthRoadmap /></QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getCareerAdvisor.mockResolvedValue(advisor());
});

describe('GrowthRoadmap', () => {
  it('renders readiness as score out of 100 with a bar of that width', async () => {
    const { container } = renderCard();
    expect(await screen.findByText('62')).toBeTruthy();
    expect(screen.getByText('/ 100')).toBeTruthy();
    expect(screen.getByText('50% of demanded skills covered')).toBeTruthy();
    const bar = container.querySelector('div[role="img"][aria-label="Readiness 62 out of 100"] > div');
    expect((bar as HTMLElement).style.width).toBe('62%');
  });

  it('keeps the roadmap in the server order with priority and demand', async () => {
    renderCard();
    // The numbered label carries the order the server chose.
    expect(await screen.findByText('1. kubernetes')).toBeTruthy();
    expect(screen.getByText('2. terraform')).toBeTruthy();
    expect(screen.getByText('High priority')).toBeTruthy();
    expect(screen.getByText('Demand 88/100')).toBeTruthy();
    expect(screen.getByText('+6 match points')).toBeTruthy();
  });

  it('an unmeasured market shows the server summary and no roadmap', async () => {
    mocks.getCareerAdvisor.mockResolvedValue(advisor({
      readinessScore: 0, coverage: 0, matched: [], missing: [], roadmap: [],
      summary: 'No market skill data has been collected yet — run a search so the advisor can measure demand.',
    }));
    renderCard();
    expect(await screen.findByText(/No market skill data has been collected yet/)).toBeTruthy();
    expect(screen.queryByText('What to learn next')).toBeNull();
  });
});
