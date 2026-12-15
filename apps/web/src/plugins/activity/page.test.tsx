import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ActivityPage } from './page';
import { ApiError } from '../../lib/api';
import { useAppStore } from '../../store/app-store';
import type { AuditLogEntry } from '../../lib/types';

const mocks = vi.hoisted(() => ({
  getAuditLog: vi.fn(),
  getAuditLogEntry: vi.fn(),
  exportAuditLog: vi.fn(),
  purgeAuditLog: vi.fn(),
  fetchAuditLogStream: vi.fn(),
}));

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    getAuditLog: (...args: unknown[]) => mocks.getAuditLog(...args),
    getAuditLogEntry: (...args: unknown[]) => mocks.getAuditLogEntry(...args),
    exportAuditLog: (...args: unknown[]) => mocks.exportAuditLog(...args),
    purgeAuditLog: (...args: unknown[]) => mocks.purgeAuditLog(...args),
    fetchAuditLogStream: (...args: unknown[]) => mocks.fetchAuditLogStream(...args),
  },
}));

function entry(over: Partial<AuditLogEntry>): AuditLogEntry {
  return {
    id: 'e1', seq: 1, prevHash: 'p', hash: 'h', actor: 'user:u1', action: 'job.saved',
    entityType: 'job', entityId: 'job-1', traceId: null, runId: null,
    createdAt: '2026-11-30T00:00:00Z', details: {}, ...over,
  };
}

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><ActivityPage /></QueryClientProvider>);
}

describe('ActivityPage actor and action labels', () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it('shows agent runs as "Assistant", never the raw run id', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({
        id: 'e1', actor: 'agent:72622e88-d873-4124-8642-2a74d3177920', action: 'agent.chat_run',
      })],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderPage();
    expect(await screen.findByText('Assistant chat')).toBeTruthy();
    expect(screen.getByText(/Assistant ·/)).toBeTruthy();
    expect(screen.queryByText(/72622e88/)).toBeNull();
    expect(screen.queryByText(/Agent:/)).toBeNull();
  });

  it('renders a failed assistant LLM reply as fallback, not Status: Succeeded', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({
        id: 'e-llm', actor: 'agent:11111111-2222-3333-4444-555555555555', action: 'agent.chat_run',
        details: { status: 'succeeded', llmStatus: 'failed' },
      })],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderPage();
    expect(await screen.findByText('Assistant reply failed — fallback shown')).toBeTruthy();
    expect(screen.queryByText('Status: Succeeded')).toBeNull();
  });

  it('renders a failed provider call as "Provider call failed", not "Mcp call failed"', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({ id: 'e2', actor: 'user:u1', action: 'mcp.call_failed' })],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderPage();
    expect(await screen.findByText('Provider call failed')).toBeTruthy();
    expect(screen.queryByText(/Mcp call failed/)).toBeNull();
    expect(screen.queryByText(/Mcp/)).toBeNull();
  });
});

describe('ActivityPage detail text for kinded events', () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it('renders a master resume update as "Master resume updated — version 2", never "Email update"', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({ id: 'e3', actor: 'user:u1', action: 'resume.updated', details: { kind: 'master', version: 2 } })],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderPage();
    expect(await screen.findByText('Resume updated')).toBeTruthy();
    expect(screen.getByText('Master resume updated — version 2')).toBeTruthy();
    expect(screen.queryByText(/Email update/)).toBeNull();
  });

  it('still names email-update kinds (Interview / Offer / Rejected)', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({ id: 'e4', actor: 'user:u1', action: 'email.update_dismissed', details: { kind: 'interview' } })],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderPage();
    expect(await screen.findByText('Interview update')).toBeTruthy();
  });

  it('renders a snapshot row from job_title / job_company when the application is gone', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({
        id: 'e6', actor: 'user:u1', action: 'application.prepared',
        entityType: 'application', entityId: 'gone-app',
        details: { job_title: 'Software Engineer', job_company: 'Acme Pty Ltd', mode: 'review', status: 'pending-approval' },
      })],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderPage();
    expect(await screen.findByText('Application prepared')).toBeTruthy();
    expect(screen.getByText('Status: Pending approval — Software Engineer — Acme Pty Ltd')).toBeTruthy();
    expect(screen.queryByText(/no longer available/)).toBeNull();
  });

  it('renders a stored snapshot subject instead of "no longer available"', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({
        id: 'e7', actor: 'user:u1', action: 'application.submitted',
        entityType: 'application', entityId: 'gone-app',
        details: { subject: 'Software Engineer — Acme Pty Ltd', mode: 'review' },
      })],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderPage();
    expect(await screen.findByText('Application submitted')).toBeTruthy();
    expect(screen.getByText('Mode: review — Software Engineer — Acme Pty Ltd')).toBeTruthy();
    expect(screen.queryByText(/no longer available/)).toBeNull();
  });

  it('falls back to the event title for an unknown kind, never "Email"', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({ id: 'e5', actor: 'user:u1', action: 'resume.updated', details: { kind: 'other' } })],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderPage();
    // Title ("Resume updated") plus the fallback detail line both read
    // "Resume updated" — the point is neither reads "Email".
    expect((await screen.findAllByText('Resume updated')).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Email/)).toBeNull();
  });

  it('renders plain-SaaS audit-chain integrity badge without exposing raw hashes', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({ id: 'e8', hash: 'sha256-deadbeef1234567890' })],
      pagination: { nextCursor: null, hasMore: false },
      chainValid: true,
    });
    renderPage();
    expect(await screen.findByText('Activity log verified')).toBeTruthy();
    expect(screen.queryByText(/deadbeef/)).toBeNull();
  });

  it('exports CSV and JSON via exportAuditLog safe blob download', async () => {
    const createObjectURL = vi.fn(() => 'blob:audit-export');
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, writable: true, value: createObjectURL });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, writable: true, value: revokeObjectURL });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    mocks.getAuditLog.mockResolvedValue({ items: [entry({ id: 'e9' })], pagination: { nextCursor: null, hasMore: false } });
    mocks.exportAuditLog.mockResolvedValue(new Blob(['id,action\ne9,job.saved'], { type: 'text/csv' }));
    renderPage();
    await screen.findByText('Job saved');

    fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }));
    await waitFor(() => expect(mocks.exportAuditLog).toHaveBeenCalledWith('csv'));
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:audit-export');
    expect(await screen.findByText('Exported activity log as CSV.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Export JSON' }));
    await waitFor(() => expect(mocks.exportAuditLog).toHaveBeenCalledWith('json'));
    clickSpy.mockRestore();
  });

  it('opens the accessible detail drawer on row click, fetches entry details, and closes on Escape', async () => {
    mocks.getAuditLog.mockResolvedValue({
      items: [entry({ id: 'e10', action: 'job.saved', details: { source: 'greenhouse' } })],
      pagination: { nextCursor: null, hasMore: false },
    });
    mocks.getAuditLogEntry.mockResolvedValue(
      entry({ id: 'e10', action: 'job.saved', traceId: 'trace-123', runId: 'run-456', details: { source: 'greenhouse', redacted: true } }),
    );
    renderPage();
    const rowBtn = await screen.findByRole('button', { name: 'View details for Job saved' });
    fireEvent.click(rowBtn);

    const dialog = await screen.findByRole('dialog', { name: 'Activity entry details' });
    expect(dialog).toBeTruthy();
    await waitFor(() => expect(mocks.getAuditLogEntry).toHaveBeenCalledWith('e10'));
    expect(await screen.findByText('trace-123')).toBeTruthy();
    expect(screen.getByText('run-456')).toBeTruthy();

    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('confirms before purging old logs and surfaces 403 cleanly', async () => {
    useAppStore.setState({ user: { id: 'u1', email: 'owner@example.com', name: 'Owner', role: 'owner', createdAt: '' } });
    mocks.getAuditLog.mockResolvedValue({ items: [entry({ id: 'e11' })], pagination: { nextCursor: null, hasMore: false } });
    mocks.purgeAuditLog.mockResolvedValueOnce({ purged: 12 }).mockRejectedValueOnce(new ApiError('FORBIDDEN', 'Denied', 403));
    renderPage();
    await screen.findByText('Job saved');

    fireEvent.click(screen.getByRole('button', { name: 'Purge old logs' }));
    expect(mocks.purgeAuditLog).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm purge' }));
    await waitFor(() => expect(mocks.purgeAuditLog).toHaveBeenCalledWith(90));
    expect(await screen.findByText('Purged 12 old log entries.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Purge old logs' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm purge' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Only workspace owners or admins can purge audit logs.');
    useAppStore.setState({ user: null });
  });
});
