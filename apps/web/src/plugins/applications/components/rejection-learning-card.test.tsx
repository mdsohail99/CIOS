// Section 4.2 Rejection Learning: nothing is applied to the profile until the
// user accepts, accepting is a two-step confirm that says plainly it changes
// targeting rules, and dismissing never claims a profile change.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { RejectionLearningCard } from './rejection-learning-card';
import type { RejectionLearning } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  listRejectionLearning: vi.fn(), acceptRejectionLearning: vi.fn(), dismissRejectionLearning: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    listRejectionLearning: (...a: unknown[]) => mocks.listRejectionLearning(...a),
    acceptRejectionLearning: (...a: unknown[]) => mocks.acceptRejectionLearning(...a),
    dismissRejectionLearning: (...a: unknown[]) => mocks.dismissRejectionLearning(...a),
  },
}));

function event(over: Partial<RejectionLearning> = {}): RejectionLearning {
  return {
    id: 'e1', applicationId: 'app-1', jobId: 'job-1', reasonCategory: 'salary',
    evidence: 'They offered 85k against your 120k minimum.',
    suggestedRule: { salary_min: 130000 },
    status: 'pending', createdAt: '2026-12-05T00:00:00Z', updatedAt: '2026-12-05T00:00:00Z', ...over,
  };
}

function renderCard() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><RejectionLearningCard /></QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.listRejectionLearning.mockResolvedValue([event()]);
  mocks.acceptRejectionLearning.mockResolvedValue(event({ status: 'accepted' }));
  mocks.dismissRejectionLearning.mockResolvedValue(event({ status: 'dismissed' }));
});

describe('RejectionLearningCard', () => {
  it('renders nothing when there is nothing pending', async () => {
    mocks.listRejectionLearning.mockResolvedValue([event({ status: 'dismissed' })]);
    const { container } = renderCard();
    await waitFor(() => expect(mocks.listRejectionLearning).toHaveBeenCalled());
    expect(container.querySelector('section[aria-labelledby="rejection-learning"]')).toBeNull();
  });

  it('shows the proposed rule in plain words, never a JSON blob', async () => {
    renderCard();
    expect(await screen.findByText(/minimum salary: 130000/)).toBeTruthy();
    expect(screen.getByText('Salary')).toBeTruthy();
    expect(screen.queryByText(/\{/)).toBeNull();
  });

  it('accept is a two-step confirm that states it changes profile targeting rules', async () => {
    renderCard();
    fireEvent.click(await screen.findByRole('button', { name: 'Accept' }));
    expect(mocks.acceptRejectionLearning).not.toHaveBeenCalled();
    expect(screen.getByText(/Accepting changes your profile's targeting rules/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Accept and update my profile' }));
    await waitFor(() => expect(mocks.acceptRejectionLearning).toHaveBeenCalledWith('e1'));
  });

  it('dismiss calls the dismiss endpoint and claims no profile change', async () => {
    renderCard();
    fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }));
    await waitFor(() => expect(mocks.dismissRejectionLearning).toHaveBeenCalledWith('e1'));
    expect(mocks.acceptRejectionLearning).not.toHaveBeenCalled();
    expect(await screen.findByText('Dismissed — your profile was not changed.')).toBeTruthy();
  });
});
