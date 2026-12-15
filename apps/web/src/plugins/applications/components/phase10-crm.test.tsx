import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { RulesPanel } from './rules-panel';
import { TrashTab } from './trash-tab';
import { NotesTagsPanel } from './notes-tags-panel';
import { FollowUpTemplates } from './follow-up-templates';
import { BatchPanel } from './batch-panel';
import type { Application, AutomationRule, FollowUpTemplate } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  listRules: vi.fn(),
  createRule: vi.fn(),
  updateRule: vi.fn(),
  deleteRule: vi.fn(),
  listTrashedApplications: vi.fn(),
  restoreApplication: vi.fn(),
  deleteApplication: vi.fn(),
  updateApplicationMeta: vi.fn(),
  listFollowUpTemplates: vi.fn(),
  createFollowUpTemplate: vi.fn(),
  updateFollowUpTemplate: vi.fn(),
  deleteFollowUpTemplate: vi.fn(),
  renderFollowUpTemplate: vi.fn(),
  listApplicationBatches: vi.fn(),
  getApplicationBatch: vi.fn(),
  actOnBatchItem: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: {
    listRules: (...args: unknown[]) => mocks.listRules(...args),
    createRule: (...args: unknown[]) => mocks.createRule(...args),
    updateRule: (...args: unknown[]) => mocks.updateRule(...args),
    deleteRule: (...args: unknown[]) => mocks.deleteRule(...args),
    listTrashedApplications: (...args: unknown[]) => mocks.listTrashedApplications(...args),
    restoreApplication: (...args: unknown[]) => mocks.restoreApplication(...args),
    deleteApplication: (...args: unknown[]) => mocks.deleteApplication(...args),
    updateApplicationMeta: (...args: unknown[]) => mocks.updateApplicationMeta(...args),
    listFollowUpTemplates: (...args: unknown[]) => mocks.listFollowUpTemplates(...args),
    createFollowUpTemplate: (...args: unknown[]) => mocks.createFollowUpTemplate(...args),
    updateFollowUpTemplate: (...args: unknown[]) => mocks.updateFollowUpTemplate(...args),
    deleteFollowUpTemplate: (...args: unknown[]) => mocks.deleteFollowUpTemplate(...args),
    renderFollowUpTemplate: (...args: unknown[]) => mocks.renderFollowUpTemplate(...args),
    listApplicationBatches: (...args: unknown[]) => mocks.listApplicationBatches(...args),
    getApplicationBatch: (...args: unknown[]) => mocks.getApplicationBatch(...args),
    actOnBatchItem: (...args: unknown[]) => mocks.actOnBatchItem(...args),
  },
}));

function renderWithQuery(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
  const utils = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...utils, qc, invalidateSpy };
}

const SAMPLE_RULE: AutomationRule = {
  id: 'rule-1',
  profileId: null,
  name: 'Skip agencies',
  ruleType: 'block_company',
  value: 'Staffing Co',
  enabled: true,
  createdAt: '2026-12-01T10:00:00Z',
  updatedAt: '2026-12-01T10:00:00Z',
};

const TRASHED_APP: Application = {
  id: 'app-trash-1',
  userId: 'u1',
  jobId: 'job-99',
  job: {
    id: 'job-99',
    source: 'greenhouse',
    externalId: 'ext-99',
    contentHash: 'h99',
    title: 'Staff Frontend Engineer',
    company: 'Orbit Labs',
    location: 'Remote',
    remote: true,
    jobType: 'full-time',
    salary: { currency: 'USD', min: 150000, max: 180000, payPeriod: 'year', disclosed: true },
    description: 'Build frontend architecture.',
    requiredSkills: ['TypeScript'],
    matchScore: 88,
    matchReasons: ['TypeScript'],
    scamSignals: [],
    scamScore: 0,
    scamOverride: false,
    duplicateOfJobId: null,
    postedAt: '2026-12-01T00:00:00Z',
    fetchedAt: '2026-12-01T00:00:00Z',
    createdAt: '2026-12-01T00:00:00Z',
    updatedAt: '2026-12-01T00:00:00Z',
  },
  status: 'withdrawn',
  mode: 'review',
  resumeId: null,
  coverLetterId: null,
  autoAppliedDate: null,
  appliedAt: null,
  deletedAt: '2026-12-08T12:00:00Z',
  createdAt: '2026-12-02T00:00:00Z',
  updatedAt: '2026-12-08T12:00:00Z',
};

const SAMPLE_TEMPLATE: FollowUpTemplate = {
  id: 'tpl-1',
  name: '7-day check-in',
  subject: 'Checking in on {{role}} at {{company}}',
  body: 'Hi {{contactName}}, following up on my application for {{role}} at {{company}}.',
  createdAt: '2026-12-01T00:00:00Z',
  updatedAt: '2026-12-01T00:00:00Z',
};

describe('Phase 10 CRM & Automation Components', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  describe('RulesPanel', () => {
    it('lists, creates, toggles, and deletes automation rules', async () => {
      let rules: AutomationRule[] = [SAMPLE_RULE];
      mocks.listRules.mockImplementation(async () => rules);
      mocks.createRule.mockImplementation(async (body: Omit<AutomationRule, 'id' | 'profileId' | 'createdAt' | 'updatedAt'>) => {
        const created: AutomationRule = {
          id: 'rule-2',
          profileId: null,
          ...body,
          enabled: body.enabled ?? true,
          createdAt: '2026-12-09T00:00:00Z',
          updatedAt: '2026-12-09T00:00:00Z',
        };
        rules = [...rules, created];
        return created;
      });
      mocks.updateRule.mockImplementation(async (id: string, patch: { enabled?: boolean }) => {
        rules = rules.map((r) => (r.id === id ? { ...r, ...patch } : r));
        return rules.find((r) => r.id === id);
      });
      mocks.deleteRule.mockImplementation(async (id: string) => {
        rules = rules.filter((r) => r.id !== id);
        return { deleted: true, id };
      });

      renderWithQuery(<RulesPanel />);

      expect(await screen.findByText('Skip agencies')).toBeTruthy();
      expect(screen.getByText('Staffing Co')).toBeTruthy();

      // Create a new rule
      fireEvent.change(screen.getByLabelText('Rule name'), { target: { value: 'Salary floor' } });
      fireEvent.change(screen.getByLabelText('Rule type'), { target: { value: 'min_salary' } });
      fireEvent.change(screen.getByLabelText('Value'), { target: { value: '130000' } });
      fireEvent.click(screen.getByRole('button', { name: 'Add rule' }));

      await waitFor(() =>
        expect(mocks.createRule).toHaveBeenCalledWith({
          name: 'Salary floor',
          ruleType: 'min_salary',
          value: '130000',
          enabled: true,
        }),
      );
      expect(await screen.findByText('Salary floor')).toBeTruthy();

      // Toggle the first rule off
      fireEvent.click(screen.getByRole('button', { name: 'Toggle Skip agencies' }));
      await waitFor(() => expect(mocks.updateRule).toHaveBeenCalledWith('rule-1', { enabled: false }));

      // Delete the second rule
      fireEvent.click(screen.getByRole('button', { name: 'Delete rule Salary floor' }));
      await waitFor(() => expect(mocks.deleteRule).toHaveBeenCalledWith('rule-2'));
      await waitFor(() => expect(screen.queryByText('Salary floor')).toBeNull());
    });
  });

  describe('TrashTab', () => {
    it('lists trashed applications, restores, and requires two-step confirmation for permanent delete', async () => {
      let trashed: Application[] = [
        TRASHED_APP,
        { ...TRASHED_APP, id: 'app-trash-2', job: { ...TRASHED_APP.job!, title: 'Backend Engineer', company: 'Delta Corp' } },
      ];
      mocks.listTrashedApplications.mockImplementation(async () => trashed);
      mocks.restoreApplication.mockImplementation(async (id: string) => {
        const found = trashed.find((a) => a.id === id);
        trashed = trashed.filter((a) => a.id !== id);
        return { ...found, deletedAt: null };
      });
      mocks.deleteApplication.mockImplementation(async (id: string) => {
        trashed = trashed.filter((a) => a.id !== id);
        return { deleted: true, id, permanent: true };
      });

      const { invalidateSpy } = renderWithQuery(<TrashTab />);

      expect(await screen.findByText('Staff Frontend Engineer')).toBeTruthy();
      expect(screen.getByText('Backend Engineer')).toBeTruthy();

      // Restore first item
      const restoreButtons = screen.getAllByRole('button', { name: 'Restore' });
      fireEvent.click(restoreButtons[0]);
      await waitFor(() => expect(mocks.restoreApplication).toHaveBeenCalledWith('app-trash-1'));
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['applications'] });
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['applications-trash'] });
      await waitFor(() => expect(screen.queryByText('Staff Frontend Engineer')).toBeNull());

      // Two-step confirmation for permanent delete on remaining item
      fireEvent.click(screen.getByRole('button', { name: 'Delete permanently' }));
      expect(mocks.deleteApplication).not.toHaveBeenCalled();
      expect(screen.getByRole('button', { name: 'Confirm permanent delete' })).toBeTruthy();

      // Cancel first — should not call API
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
      expect(mocks.deleteApplication).not.toHaveBeenCalled();

      // Now confirm permanent delete
      fireEvent.click(screen.getByRole('button', { name: 'Delete permanently' }));
      fireEvent.click(screen.getByRole('button', { name: 'Confirm permanent delete' }));
      await waitFor(() =>
        expect(mocks.deleteApplication).toHaveBeenCalledWith('app-trash-2', { permanent: true }),
      );
      expect(await screen.findByText('Trash is empty')).toBeTruthy();
    });
  });

  describe('NotesTagsPanel', () => {
    it('adds and removes tags and saves notes via updateApplicationMeta', async () => {
      mocks.updateApplicationMeta.mockImplementation(
        async (_id: string, body: { notes?: Application['notes']; tags?: string[] }) => ({
          id: 'app-1',
          notes: body.notes,
          tags: body.tags,
        }),
      );

      renderWithQuery(
        <NotesTagsPanel
          applicationId="app-1"
          initialTags={['referral']}
          initialNotes={[{ id: 'n-1', text: 'Initial recruiter screen', createdAt: '2026-12-05T10:00:00Z' }]}
        />,
      );

      expect(screen.getByText('referral')).toBeTruthy();
      expect(screen.getByText('Initial recruiter screen')).toBeTruthy();

      // Add a tag
      fireEvent.change(screen.getByLabelText('Add a tag'), { target: { value: 'priority' } });
      fireEvent.click(screen.getByRole('button', { name: 'Add tag' }));

      await waitFor(() =>
        expect(mocks.updateApplicationMeta).toHaveBeenCalledWith('app-1', {
          tags: ['referral', 'priority'],
        }),
      );
      expect(await screen.findByText('priority')).toBeTruthy();

      // Remove original tag
      fireEvent.click(screen.getByRole('button', { name: 'Remove tag referral' }));
      await waitFor(() =>
        expect(mocks.updateApplicationMeta).toHaveBeenCalledWith('app-1', {
          tags: ['priority'],
        }),
      );
      await waitFor(() => expect(screen.queryByText('referral')).toBeNull());

      // Add a note
      fireEvent.change(screen.getByLabelText('New note'), {
        target: { value: 'Panel interview scheduled next Tuesday' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save note' }));

      await waitFor(() =>
        expect(mocks.updateApplicationMeta).toHaveBeenCalledWith(
          'app-1',
          expect.objectContaining({
            notes: expect.arrayContaining([
              expect.objectContaining({ id: 'n-1', text: 'Initial recruiter screen' }),
              expect.objectContaining({ text: 'Panel interview scheduled next Tuesday' }),
            ]),
          }),
        ),
      );
      expect(await screen.findByText('Panel interview scheduled next Tuesday')).toBeTruthy();
    });
  });

  describe('FollowUpTemplates', () => {
    it('creates, renders with company/role variables, and deletes templates', async () => {
      let templates: FollowUpTemplate[] = [SAMPLE_TEMPLATE];
      mocks.listFollowUpTemplates.mockImplementation(async () => templates);
      mocks.createFollowUpTemplate.mockImplementation(
        async (body: { name: string; subject: string; body: string }) => {
          const created: FollowUpTemplate = {
            id: 'tpl-2',
            ...body,
            createdAt: '2026-12-09T00:00:00Z',
            updatedAt: '2026-12-09T00:00:00Z',
          };
          templates = [...templates, created];
          return created;
        },
      );
      mocks.renderFollowUpTemplate.mockResolvedValue({
        subject: 'Checking in on Staff Engineer at Acme',
        body: 'Hi Alex, following up on my application for Staff Engineer at Acme.',
      });
      mocks.deleteFollowUpTemplate.mockImplementation(async (id: string) => {
        templates = templates.filter((tpl) => tpl.id !== id);
        return { deleted: true, id };
      });

      renderWithQuery(
        <FollowUpTemplates company="Acme" jobRole="Staff Engineer" contactName="Alex" />,
      );

      expect(await screen.findByText('7-day check-in')).toBeTruthy();

      // Create a new template
      fireEvent.change(screen.getByLabelText('Template name'), { target: { value: 'Post-interview thanks' } });
      fireEvent.change(screen.getByLabelText('Subject'), { target: { value: 'Thank you — {{role}} at {{company}}' } });
      fireEvent.change(screen.getByLabelText('Message body'), { target: { value: 'Thanks for speaking about {{role}}.' } });
      fireEvent.click(screen.getByRole('button', { name: 'Save template' }));

      await waitFor(() =>
        expect(mocks.createFollowUpTemplate).toHaveBeenCalledWith({
          name: 'Post-interview thanks',
          subject: 'Thank you — {{role}} at {{company}}',
          body: 'Thanks for speaking about {{role}}.',
        }),
      );
      expect(await screen.findByText('Post-interview thanks')).toBeTruthy();

      // Use template -> render with company & role
      const useButtons = screen.getAllByRole('button', { name: 'Use template' });
      fireEvent.click(useButtons[0]);
      await waitFor(() =>
        expect(mocks.renderFollowUpTemplate).toHaveBeenCalledWith('tpl-1', {
          company: 'Acme',
          role: 'Staff Engineer',
          contactName: 'Alex',
        }),
      );
      const preview = await screen.findByTestId('rendered-template-preview');
      expect(preview.textContent).toContain('Checking in on Staff Engineer at Acme');
      expect(preview.textContent).toContain('Hi Alex, following up on my application for Staff Engineer at Acme.');

      // Delete the newly created template (preview for tpl-1 remains)
      fireEvent.click(screen.getByRole('button', { name: 'Delete template Post-interview thanks' }));
      await waitFor(() => expect(mocks.deleteFollowUpTemplate).toHaveBeenCalledWith('tpl-2'));
      await waitFor(() => expect(screen.queryByText('Post-interview thanks')).toBeNull());
      expect(screen.getByTestId('rendered-template-preview')).toBeTruthy();

      // Deleting the currently previewed template clears the rendered preview
      fireEvent.click(screen.getByRole('button', { name: 'Delete template 7-day check-in' }));
      await waitFor(() => expect(mocks.deleteFollowUpTemplate).toHaveBeenCalledWith('tpl-1'));
      await waitFor(() => expect(screen.queryByTestId('rendered-template-preview')).toBeNull());
    });

    it('edits and saves an existing follow-up template inline', async () => {
      let templates: FollowUpTemplate[] = [SAMPLE_TEMPLATE];
      mocks.listFollowUpTemplates.mockImplementation(async () => templates);
      mocks.updateFollowUpTemplate.mockImplementation(
        async (id: string, body: { name?: string; subject?: string; body?: string }) => {
          templates = templates.map((tpl) =>
            tpl.id === id ? { ...tpl, ...body, updatedAt: '2026-12-23T00:00:00Z' } : tpl,
          );
          return templates.find((tpl) => tpl.id === id);
        },
      );

      renderWithQuery(<FollowUpTemplates />);
      expect(await screen.findByText('7-day check-in')).toBeTruthy();

      fireEvent.click(screen.getByRole('button', { name: 'Edit template 7-day check-in' }));
      const row = document.querySelector('[data-template-id="tpl-1"]') as HTMLElement;
      const inputs = row.querySelectorAll('input[type="text"]');
      const textarea = row.querySelector('textarea') as HTMLTextAreaElement;
      fireEvent.change(inputs[0], { target: { value: '10-day check-in' } });
      fireEvent.change(inputs[1], { target: { value: 'Updated subject for {{company}}' } });
      fireEvent.change(textarea, { target: { value: 'Updated body for {{role}}.' } });
      fireEvent.click(row.querySelector('button.btn-primary') as HTMLButtonElement);

      await waitFor(() =>
        expect(mocks.updateFollowUpTemplate).toHaveBeenCalledWith('tpl-1', {
          name: '10-day check-in',
          subject: 'Updated subject for {{company}}',
          body: 'Updated body for {{role}}.',
        }),
      );
      expect(await screen.findByText('10-day check-in')).toBeTruthy();
      expect(screen.getByText('Updated subject for {{company}}')).toBeTruthy();
      expect(screen.getByText('Template updated.')).toBeTruthy();
    });
  });

  describe('BatchPanel item actions', () => {
    it('wires Approve, Skip, and Retry buttons to api.actOnBatchItem', async () => {
      const batch = {
        id: 'b-1',
        mode: 'review',
        status: 'paused',
        consentConfirmed: false,
        maxItems: 5,
        counts: { total: 1, completed: 0, readyToSubmit: 1, applied: 0, waitingForUser: 0, expired: 0, submissionUnknown: 0, failed: 0 },
        createdAt: '2026-12-23T00:00:00Z',
        updatedAt: '2026-12-23T00:00:00Z',
        items: [
          { id: 'item-1', jobId: 'job-42', applicationId: 'app-42', status: 'ready-to-submit', detail: null, updatedAt: '2026-12-23T00:00:00Z' },
        ],
      };
      mocks.listApplicationBatches.mockResolvedValue([batch]);
      mocks.getApplicationBatch.mockResolvedValue(batch);
      mocks.actOnBatchItem.mockResolvedValue(batch);

      renderWithQuery(<BatchPanel />);

      fireEvent.click(await screen.findByRole('button', { name: 'Approve job job-42' }));
      await waitFor(() => expect(mocks.actOnBatchItem).toHaveBeenCalledWith('b-1', 'item-1', 'approve'));

      fireEvent.click(screen.getByRole('button', { name: 'Skip job job-42' }));
      await waitFor(() => expect(mocks.actOnBatchItem).toHaveBeenCalledWith('b-1', 'item-1', 'skip'));

      fireEvent.click(screen.getByRole('button', { name: 'Retry job job-42' }));
      await waitFor(() => expect(mocks.actOnBatchItem).toHaveBeenCalledWith('b-1', 'item-1', 'retry'));
    });
  });
});
