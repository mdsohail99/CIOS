import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { QaMemoryPlaybookPanel } from './qa-memory-playbook-panel';
import { ApiError } from '../../../lib/api';
import { useAppStore } from '../../../store/app-store';
import type { AgentPlaybookRule, QaMemoryEntry } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  listQaMemories: vi.fn(),
  createQaMemory: vi.fn(),
  updateQaMemory: vi.fn(),
  deleteQaMemory: vi.fn(),
  listPlaybooks: vi.fn(),
  deletePlaybook: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: {
    listQaMemories: (...args: unknown[]) => mocks.listQaMemories(...args),
    createQaMemory: (...args: unknown[]) => mocks.createQaMemory(...args),
    updateQaMemory: (...args: unknown[]) => mocks.updateQaMemory(...args),
    deleteQaMemory: (...args: unknown[]) => mocks.deleteQaMemory(...args),
    listPlaybooks: (...args: unknown[]) => mocks.listPlaybooks(...args),
    deletePlaybook: (...args: unknown[]) => mocks.deletePlaybook(...args),
  },
}));

const MEM_1: QaMemoryEntry = {
  id: 'qa-1',
  profileId: 'prof-1',
  questionText: 'What is your notice period?',
  answerText: '2 weeks',
  fieldCategory: 'notice',
  source: 'chat',
  confidence: 0.9,
  useCount: 3,
  createdAt: '2026-12-01T00:00:00Z',
  updatedAt: '2026-12-01T00:00:00Z',
};

const PLAYBOOK_1: AgentPlaybookRule = {
  id: 'pb-1',
  profileId: 'prof-1',
  atsFamily: 'greenhouse',
  domainPattern: 'boards.greenhouse.io',
  ruleKey: 'next_step_button',
  rulePayload: { stepSelector: 'button[data-next]', strategy: 'multi-page' },
  wins: 4,
  failures: 1,
  lastOutcome: 'ok',
  createdAt: '2026-12-01T00:00:00Z',
  updatedAt: '2026-12-01T00:00:00Z',
};

function renderPanel(profileId?: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <QaMemoryPlaybookPanel profileId={profileId} />
    </QueryClientProvider>,
  );
}

describe('QaMemoryPlaybookPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAppStore.setState({ activeProfile: null });
    mocks.listQaMemories.mockResolvedValue([]);
    mocks.listPlaybooks.mockResolvedValue([]);
    mocks.createQaMemory.mockResolvedValue(MEM_1);
    mocks.updateQaMemory.mockResolvedValue({ ...MEM_1, answerText: '4 weeks', fieldCategory: 'notice' });
    mocks.deleteQaMemory.mockResolvedValue({ deleted: true, id: 'qa-1' });
    mocks.deletePlaybook.mockResolvedValue({ deleted: true, id: 'pb-1' });
  });

  it('shows honest empty states when neither Q&A memories nor ATS playbooks exist', async () => {
    renderPanel('prof-1');

    expect(await screen.findByText('No learned application answers yet. Teach Assistant in chat or add one here.')).toBeInTheDocument();
    expect(await screen.findByText('No ATS navigation patterns recorded yet.')).toBeInTheDocument();
    expect(mocks.listQaMemories).toHaveBeenCalledWith('prof-1');
    expect(mocks.listPlaybooks).toHaveBeenCalledWith('prof-1');
  });

  it('renders Q&A memory entries, edits/saves, deletes, and handles 422 secret refusal cleanly', async () => {
    mocks.listQaMemories.mockResolvedValue([MEM_1]);
    renderPanel('prof-1');

    expect(await screen.findByText('What is your notice period?')).toBeInTheDocument();
    expect(screen.getByText('2 weeks')).toBeInTheDocument();
    expect(screen.getByText('notice')).toBeInTheDocument();
    expect(screen.getByText('chat')).toBeInTheDocument();
    expect(screen.getByText('Used 3×')).toBeInTheDocument();

    // Edit inline -> Save (PATCH)
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const editInput = screen.getByLabelText('Edit answer for What is your notice period?');
    fireEvent.change(editInput, { target: { value: '4 weeks' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(mocks.updateQaMemory).toHaveBeenCalledWith('qa-1', { answerText: '4 weeks', fieldCategory: 'notice' }),
    );
    expect(await screen.findByRole('status')).toHaveTextContent('Updated Q&A answer.');

    // Create new Q&A entry -> surfaces 422 validation refusal
    mocks.createQaMemory.mockRejectedValueOnce(
      new ApiError('HTTP_422', 'Sensitive data such as passwords, OTP codes, or DOB cannot be saved in Q&A memory.', 422),
    );
    fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'What is my OTP code?' } });
    fireEvent.change(screen.getByLabelText('Answer'), { target: { value: '123456' } });
    fireEvent.change(screen.getByLabelText('Category'), { target: { value: 'general' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save answer' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Sensitive data such as passwords, OTP codes, or DOB cannot be saved in Q&A memory.',
    );

    // Valid create -> POST
    fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'Willing to relocate?' } });
    fireEvent.change(screen.getByLabelText('Answer'), { target: { value: 'Yes, within Germany' } });
    fireEvent.change(screen.getByLabelText('Category'), { target: { value: 'relocation' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save answer' }));
    await waitFor(() =>
      expect(mocks.createQaMemory).toHaveBeenLastCalledWith({
        questionText: 'Willing to relocate?',
        answerText: 'Yes, within Germany',
        fieldCategory: 'relocation',
        profileId: 'prof-1',
      }),
    );

    // Delete Q&A entry -> DELETE
    fireEvent.click(screen.getByRole('button', { name: 'Delete answer for What is your notice period?' }));
    await waitFor(() => expect(mocks.deleteQaMemory).toHaveBeenCalledWith('qa-1'));
    expect(await screen.findByRole('status')).toHaveTextContent('Deleted Q&A answer.');
  });

  it('renders ATS playbook patterns with outcome stats and supports Delete', async () => {
    mocks.listPlaybooks.mockResolvedValue([PLAYBOOK_1]);
    renderPanel('prof-1');

    const playbooksList = await screen.findByRole('list', { name: 'ATS playbook patterns' });
    expect(within(playbooksList).getByText('greenhouse')).toBeInTheDocument();
    expect(within(playbooksList).getByText('boards.greenhouse.io')).toBeInTheDocument();
    expect(within(playbooksList).getByText('next_step_button')).toBeInTheDocument();
    expect(within(playbooksList).getByText('4 wins / 1 failures')).toBeInTheDocument();
    expect(within(playbooksList).getByText('Last: ok')).toBeInTheDocument();

    fireEvent.click(within(playbooksList).getByRole('button', { name: 'Delete playbook boards.greenhouse.io next_step_button' }));
    await waitFor(() => expect(mocks.deletePlaybook).toHaveBeenCalledWith('pb-1'));
    expect(await screen.findByRole('status')).toHaveTextContent('Removed ATS playbook pattern.');
  });
});
