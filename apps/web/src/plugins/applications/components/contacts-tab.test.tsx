// Section 4.2 Contacts sub-tab: a saved contact keeps its LinkedIn link, an
// outreach status change PATCHes the record, delete is a two-step confirm,
// and an empty list says so plainly instead of rendering a blank table.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ContactsTab } from './contacts-tab';
import type { Contact } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  listContacts: vi.fn(),
  createContact: vi.fn(),
  updateContact: vi.fn(),
  deleteContact: vi.fn(),
  listContactProposals: vi.fn(),
  confirmContactProposal: vi.fn(),
  dismissContactProposal: vi.fn(),
  getContactActivity: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    listContacts: (...a: unknown[]) => mocks.listContacts(...a),
    createContact: (...a: unknown[]) => mocks.createContact(...a),
    updateContact: (...a: unknown[]) => mocks.updateContact(...a),
    deleteContact: (...a: unknown[]) => mocks.deleteContact(...a),
    listContactProposals: (...a: unknown[]) => mocks.listContactProposals(...a),
    confirmContactProposal: (...a: unknown[]) => mocks.confirmContactProposal(...a),
    dismissContactProposal: (...a: unknown[]) => mocks.dismissContactProposal(...a),
    getContactActivity: (...a: unknown[]) => mocks.getContactActivity(...a),
  },
}));

function contact(over: Partial<Contact> = {}): Contact {
  return {
    id: 'c1', applicationId: null, name: 'Dana Recruiter', role: 'Talent Lead',
    company: 'Acme', linkedinUrl: 'https://www.linkedin.com/in/dana', email: null,
    tags: [], notes: null, outreachStatus: 'not-contacted',
    createdAt: '2026-12-05T00:00:00Z', updatedAt: '2026-12-05T00:00:00Z', ...over,
  };
}

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><ContactsTab /></QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.listContacts.mockResolvedValue([contact()]);
  mocks.updateContact.mockResolvedValue(contact({ outreachStatus: 'sent' }));
  mocks.deleteContact.mockResolvedValue({ deleted: true });
  mocks.listContactProposals.mockResolvedValue([]);
  mocks.confirmContactProposal.mockResolvedValue(contact({ id: 'p1', name: 'Pat Hiring' }));
  mocks.dismissContactProposal.mockResolvedValue({ id: 'p2', status: 'dismissed' });
  mocks.getContactActivity.mockResolvedValue([]);
});

describe('ContactsTab', () => {
  it('renders a saved contact with a real LinkedIn link, never a bare URL', async () => {
    renderTab();
    const link = await screen.findByRole('link', { name: 'LinkedIn profile for Dana Recruiter' });
    expect(link.getAttribute('href')).toBe('https://www.linkedin.com/in/dana');
    expect(link.getAttribute('rel')).toContain('noopener');
    expect(link.querySelector('svg')).not.toBeNull();
    expect(screen.getByText('Talent Lead · Acme')).toBeTruthy();
  });

  it('changing the outreach status PATCHes that contact', async () => {
    renderTab();
    const select = await screen.findByLabelText('Outreach status for Dana Recruiter');
    fireEvent.change(select, { target: { value: 'sent' } });
    await waitFor(() => expect(mocks.updateContact).toHaveBeenCalledWith('c1', { outreachStatus: 'sent' }));
  });

  it('delete asks for confirmation before calling the API', async () => {
    renderTab();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    expect(mocks.deleteContact).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Delete permanently' }));
    await waitFor(() => expect(mocks.deleteContact).toHaveBeenCalledWith('c1'));
  });

  it('empty list states there are no contacts yet', async () => {
    mocks.listContacts.mockResolvedValue([]);
    renderTab();
    expect(await screen.findByText(/No contacts yet — add the recruiter or hiring manager/)).toBeTruthy();
  });

  it('shows pending contact proposals and wires Confirm and Dismiss', async () => {
    mocks.listContactProposals.mockResolvedValue([
      { id: 'p1', name: 'Pat Hiring', role: 'Engineering Manager', company: 'Beta', email: 'pat@beta.io', source: 'email' },
      { id: 'p2', name: 'Sam Sourcer', company: 'Gamma' },
    ]);
    renderTab();
    expect(await screen.findByRole('heading', { name: 'Pending contact proposals' })).toBeTruthy();
    expect(screen.getByText('Pat Hiring')).toBeTruthy();

    const confirmButtons = screen.getAllByRole('button', { name: 'Confirm' });
    fireEvent.click(confirmButtons[0]);
    await waitFor(() => expect(mocks.confirmContactProposal).toHaveBeenCalledWith('p1'));
    expect(await screen.findByText('Contact proposal confirmed.')).toBeTruthy();

    const dismissButtons = screen.getAllByRole('button', { name: 'Dismiss' });
    fireEvent.click(dismissButtons[1]);
    await waitFor(() => expect(mocks.dismissContactProposal).toHaveBeenCalledWith('p2'));
    expect(await screen.findByText('Contact proposal dismissed.')).toBeTruthy();
  });

  it('expands a contact activity timeline and fetches getContactActivity', async () => {
    mocks.getContactActivity.mockResolvedValue([
      { id: 'a1', summary: 'Replied to intro email', createdAt: '2026-12-06T09:00:00Z' },
    ]);
    renderTab();
    const toggle = await screen.findByRole('button', { name: 'Activity' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(toggle);
    await waitFor(() => expect(mocks.getContactActivity).toHaveBeenCalledWith('c1'));
    expect(await screen.findByText('Replied to intro email')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Hide activity' }).getAttribute('aria-expanded')).toBe('true');
  });
});
