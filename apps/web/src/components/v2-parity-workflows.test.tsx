import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { AgentChatPanel } from '../plugins/agent/components/agent-chat-panel';
import { ResumeProfileImportModal } from './resume-profile-import-modal';
import { RouteErrorBoundary } from './route-error-boundary';
import { ToastStack } from './toast-stack';
import { ContactsTab } from '../plugins/applications/components/contacts-tab';
import { useAppStore } from '../store/app-store';
import { useToastStore } from '../store/toast-store';

const mocks = vi.hoisted(() => ({
  agentChat: vi.fn(),
  streamAgentChat: vi.fn(),
  getBrowserSession: vi.fn(),
  listInputRequests: vi.fn(),
  listAgentThreads: vi.fn(),
  extractProfileFromResume: vi.fn(),
  updateProfile: vi.fn(),
  updateMe: vi.fn(),
  updateMasterResume: vi.fn(),
  listContacts: vi.fn(),
  updateContact: vi.fn(),
  createContact: vi.fn(),
  deleteContact: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  streamAgentChat: (...args: unknown[]) => mocks.streamAgentChat(...args),
  api: {
    agentChat: (...args: unknown[]) => mocks.agentChat(...args),
    getBrowserSession: (...args: unknown[]) => mocks.getBrowserSession(...args),
    getBrowserSessionById: (...args: unknown[]) => mocks.getBrowserSession(...args),
    listInputRequests: (...args: unknown[]) => mocks.listInputRequests(...args),
    listAgentThreads: (...args: unknown[]) => mocks.listAgentThreads(...args),
    extractProfileFromResume: (...args: unknown[]) => mocks.extractProfileFromResume(...args),
    updateProfile: (...args: unknown[]) => mocks.updateProfile(...args),
    updateMe: (...args: unknown[]) => mocks.updateMe(...args),
    updateMasterResume: (...args: unknown[]) => mocks.updateMasterResume(...args),
    listContacts: (...args: unknown[]) => mocks.listContacts(...args),
    updateContact: (...args: unknown[]) => mocks.updateContact(...args),
    createContact: (...args: unknown[]) => mocks.createContact(...args),
    deleteContact: (...args: unknown[]) => mocks.deleteContact(...args),
  },
}));

function wrap(ui: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('V2 -> V3 parity workflows', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    useToastStore.getState().clearToasts();
    useAppStore.setState({ agentOpen: true, settings: null });
    mocks.getBrowserSession.mockResolvedValue({ session: null });
    mocks.listInputRequests.mockResolvedValue([]);
    mocks.listAgentThreads.mockResolvedValue({ threads: [], activeThreadId: null });
    mocks.streamAgentChat.mockRejectedValue(new Error('no stream'));
  });

  it('AgentChatPanel supports textarea Shift+Enter/Enter, Copy, Retry, persistent tool pills, clickable job cards, and keyboard resize', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });

    mocks.agentChat
      .mockRejectedValueOnce(new Error('temporary error'))
      .mockResolvedValueOnce({
        runId: 'r-2',
        reply: 'Found **Staff Engineer** role.',
        toolsUsed: ['search_jobs'],
        cards: [{ type: 'job', id: 'job-99', title: 'Staff Engineer', matchScore: 89, description: 'Berlin · Remote' }],
      });

    wrap(<AgentChatPanel />);

    const textarea = screen.getByLabelText('Message the Assistant') as HTMLTextAreaElement;
    expect(textarea.tagName).toBe('TEXTAREA');

    // Shift+Enter does not submit.
    fireEvent.change(textarea, { target: { value: 'Line 1' } });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: true });
    expect(mocks.agentChat).not.toHaveBeenCalled();

    // Enter submits; first call fails and shows Retry button.
    fireEvent.keyDown(textarea, { key: 'Enter' });
    const retryBtn = await screen.findByRole('button', { name: 'Retry' });
    fireEvent.click(retryBtn);

    const jobLink = await screen.findByRole('link', { name: 'Staff Engineer' });
    expect(jobLink).toHaveAttribute('href', '/jobs/job-99');
    expect(screen.getByTestId('agent-msg-tools')).toHaveTextContent('search_jobs');

    // Copy message button copies assistant reply.
    const copyButtons = screen.getAllByRole('button', { name: 'Copy message text' });
    fireEvent.click(copyButtons[copyButtons.length - 1]);
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('Found **Staff Engineer** role.'));

    // Resizer adjusts and persists width.
    const resizer = screen.getByTestId('agent-panel-resizer');
    fireEvent.keyDown(resizer, { key: 'ArrowLeft' });
    expect(Number(localStorage.getItem('cios-agent-width'))).toBeGreaterThan(368);
  });

  it('ResumeProfileImportModal extracts all expanded fields, applies them, and closes immediately without a hand-off step', async () => {
    useAppStore.setState({ agentOpen: false, pendingAgentPrompt: null });
    mocks.extractProfileFromResume.mockResolvedValue({
      extracted: {
        fullName: 'Ada Lovelace',
        phone: '+49 170 5550100',
        location: ['Berlin'],
        linkedinUrl: 'https://linkedin.com/in/ada',
        roles: ['Staff Engineer'],
        industries: ['FinTech', 'Cloud'],
        jobTypes: ['full-time', 'contract'],
        remotePreference: 'remote',
        experienceYears: 9,
        workAuthorization: 'EU Citizen',
        requiresSponsorship: false,
        noticePeriod: '1 month',
        willingToRelocate: true,
      },
      resumeContent: { fullName: 'Ada Lovelace', summary: 'Systems architect.' },
      mode: 'deterministic',
      fieldsFound: 13,
      missingFields: ['salaryMin', 'portfolioUrl'],
    });
    mocks.updateMe.mockResolvedValue({ id: 'u1', email: 'ada@example.com', name: 'Ada Lovelace', createdAt: '' });
    mocks.updateProfile.mockResolvedValue({ id: 'prof-1' });
    mocks.updateMasterResume.mockResolvedValue({ id: 'res-1', version: 2 });

    const onClose = vi.fn();
    wrap(
      <ResumeProfileImportModal
        open
        onClose={onClose}
        profileId="prof-1"
        currentProfile={{ fullName: 'Old Name', locations: ['London'], roles: ['Developer'] }}
      />,
    );

    const dialog = screen.getByTestId('resume-profile-import-modal');
    const fileInput = within(dialog).getByLabelText('Choose resume file for profile extraction') as HTMLInputElement;
    const pdf = new File(['%PDF-1.4'], 'ada-resume.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInput, { target: { files: [pdf] } });

    await within(dialog).findByText('Review extracted fields');
    expect(dialog.textContent).toContain('Old Name');
    expect(dialog.textContent).toContain('Ada Lovelace');
    expect(dialog.textContent).toContain('FinTech, Cloud');
    expect(dialog.textContent).toContain('EU Citizen');
    expect(dialog.textContent).toContain('1 month');

    fireEvent.click(within(dialog).getByRole('button', { name: 'Apply selected fields' }));
    await waitFor(() => expect(mocks.updateMe).toHaveBeenCalledWith('Ada Lovelace'));
    expect(mocks.updateProfile).toHaveBeenCalledWith('prof-1', expect.objectContaining({
      phone: '+49 170 5550100',
      locations: ['Berlin'],
      roles: ['Staff Engineer'],
      industries: ['FinTech', 'Cloud'],
      jobTypes: ['full-time', 'contract'],
      remotePreference: 'remote',
      experienceYears: 9,
      workAuthorization: 'EU Citizen',
      requiresSponsorship: false,
      noticePeriod: '1 month',
      willingToRelocate: true,
    }));
    expect(mocks.updateMasterResume).toHaveBeenCalled();

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(within(dialog).queryByTestId('profile-import-handoff')).toBeNull();
    expect(useAppStore.getState().agentOpen).toBe(false);
  });

  it('AgentChatPanel auto-submits pendingAgentPrompt, renders profile card link, and invalidates caches for full-app mutating tools', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');

    mocks.agentChat.mockResolvedValue({
      runId: 'r-full-1',
      reply: 'Updated your profile and saved your contact.',
      toolsUsed: ['create_profile', 'update_profile_fields', 'update_settings', 'create_saved_search', 'update_application_status', 'create_contact'],
      cards: [{ type: 'profile', title: 'Platform Track', description: 'Active profile updated' }],
    });

    useAppStore.setState({
      agentOpen: true,
      pendingAgentPrompt: 'Check my profile for missing fields and ask me to complete the remaining ones.',
    });

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/settings/profile']}>
          <AgentChatPanel />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByRole('button', { name: 'Complete my profile' })).toBeTruthy();

    await waitFor(() =>
      expect(mocks.agentChat).toHaveBeenCalledWith(
        'Check my profile for missing fields and ask me to complete the remaining ones.',
        undefined,
        undefined,
        undefined,
        expect.objectContaining({ section: 'settings' }),
      ),
    );
    expect(useAppStore.getState().pendingAgentPrompt).toBeNull();

    const profileLink = await screen.findByRole('link', { name: 'Platform Track' });
    expect(profileLink).toHaveAttribute('href', '/settings?section=profile');
    expect(screen.getByRole('link', { name: 'Open profile' })).toHaveAttribute('href', '/settings?section=profile');

    const invalidatedKeys = invalidateSpy.mock.calls.map((c) => JSON.stringify((c[0] as { queryKey?: unknown })?.queryKey));
    for (const expectedKey of [
      ['profiles'],
      ['settings'],
      ['me'],
      ['master-resume'],
      ['dashboard-stats'],
      ['saved-searches'],
      ['jobs'],
      ['digest'],
      ['applications'],
      ['funnel'],
      ['contacts'],
    ]) {
      expect(invalidatedKeys).toContain(JSON.stringify(expectedKey));
    }
  });

  it('ContactsTab filters by search/status and updates notes & tags via Edit Contact modal', async () => {
    mocks.listContacts.mockResolvedValue([
      {
        id: 'c-1', applicationId: null, name: 'Dana Chen', role: 'Talent Lead', company: 'Acme',
        linkedinUrl: null, email: 'dana@acme.com', tags: ['recruiter'], notes: 'Met at summit',
        outreachStatus: 'replied', createdAt: '', updatedAt: '',
      },
      {
        id: 'c-2', applicationId: null, name: 'Omar Ali', role: 'CTO', company: 'Nordic',
        linkedinUrl: null, email: 'omar@nordic.io', tags: ['referral'], notes: null,
        outreachStatus: 'sent', createdAt: '', updatedAt: '',
      },
    ]);
    mocks.updateContact.mockResolvedValue({
      id: 'c-1', applicationId: null, name: 'Dana Chen', role: 'Talent Lead', company: 'Acme',
      linkedinUrl: null, email: 'dana@acme.com', tags: ['recruiter', 'priority'], notes: 'Follow up Friday',
      outreachStatus: 'replied', createdAt: '', updatedAt: '',
    });

    wrap(<ContactsTab />);
    await screen.findByText('Dana Chen');
    expect(screen.getByText('Omar Ali')).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText(/Search by name/i), { target: { value: 'Dana' } });
    expect(screen.queryByText('Omar Ali')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const editModal = screen.getByTestId('edit-contact-modal');
    fireEvent.change(within(editModal).getByLabelText(/Tags/i), { target: { value: 'recruiter, priority' } });
    fireEvent.change(within(editModal).getByLabelText(/Notes/i), { target: { value: 'Follow up Friday' } });
    fireEvent.click(within(editModal).getByRole('button', { name: 'Save changes' }));

    await waitFor(() => expect(mocks.updateContact).toHaveBeenCalledWith('c-1', expect.objectContaining({
      tags: ['recruiter', 'priority'],
      notes: 'Follow up Friday',
    })));
  });

  it('RouteErrorBoundary catches render errors cleanly and ToastStack displays/dismisses toasts', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    function Boom(): never { throw new Error('Simulated widget crash'); }

    wrap(
      <>
        <RouteErrorBoundary routeKey="test:boom">
          <Boom />
        </RouteErrorBoundary>
        <ToastStack />
      </>,
    );

    expect(screen.getByTestId('route-error-boundary')).toHaveTextContent('Simulated widget crash');
    expect(screen.getByRole('link', { name: 'Back to Dashboard' })).toBeTruthy();

    act(() => {
      useToastStore.getState().addToast('success', 'Saved cleanly', 0);
    });
    expect(screen.getByTestId('toast-stack')).toHaveTextContent('Saved cleanly');
    fireEvent.click(within(screen.getByTestId('toast-stack')).getByRole('button', { name: 'Close' }));
    expect(screen.queryByTestId('toast-stack')).toBeNull();
    spy.mockRestore();
  });
});
