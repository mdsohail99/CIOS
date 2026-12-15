// UX depth fixes (items 7–9, 2026-11-30): Resume prefill + full tailored
// preview, Interview "next interview" + persistent checklist, Skills
// auto-selected top match + real live-job demand counts.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { ResumePage } from '../plugins/resume/page';
import { InterviewPage } from '../plugins/interview/page';
import { SkillsPage } from '../plugins/skills/page';
import type { Job, Application } from '../lib/types';

const JOB1: Job = {
  id: 'job-1', source: 'greenhouse', externalId: 'ext-1', contentHash: 'h1',
  title: 'Software Engineer', company: 'Acme', location: 'Austin, TX, US', remote: false,
  jobType: 'full-time', salary: { currency: 'AUD', min: 120000, max: 140000, payPeriod: 'year', disclosed: true },
  description: 'Build things.', requiredSkills: ['Python', 'Kubernetes'], matchScore: 80,
  matchReasons: [], scamSignals: [], scamScore: 5, scamOverride: false,
  duplicateOfJobId: null, postedAt: new Date().toISOString(),
  fetchedAt: new Date().toISOString(), createdAt: new Date().toISOString(),
  updatedAt: new Date().toISOString(),
};
const JOB2: Job = { ...JOB1, id: 'job-2', title: 'Data Analyst', company: 'Globex', requiredSkills: ['Python'], matchScore: 50 };

function app(id: string, status: Application['status'], job: Job): Application {
  return {
    id, userId: 'u1', jobId: job.id, job, status, mode: 'review',
    resumeId: null, coverLetterId: null, autoAppliedDate: null, appliedAt: null,
    createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
  };
}

const mocks = vi.hoisted(() => ({
  getApplications: vi.fn(), searchJobs: vi.fn(),
  getMasterResume: vi.fn(), updateMasterResume: vi.fn(), tailorResume: vi.fn(),
  getSkillsGap: vi.fn(), getInterviewPrep: vi.fn(),
  getVoiceStatus: vi.fn(), listVoiceSessions: vi.fn(),
  listLearningProviders: vi.fn(), getLearningPaths: vi.fn(), toggleLearningProvider: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: Object.fromEntries(Object.entries(mocks).map(([k, fn]) => [k, (...args: unknown[]) => (fn as (...a: unknown[]) => unknown)(...args)])),
}));

function renderWithProviders(ui: React.ReactElement, entries: string[] = ['/']) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={entries}>{ui}</MemoryRouter></QueryClientProvider>);
}

describe('UX depth fixes — Resume / Interview / Skills', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    mocks.searchJobs.mockResolvedValue({ items: [JOB1, JOB2], pagination: { nextCursor: null, hasMore: false }, total: 2 });
    mocks.getMasterResume.mockResolvedValue({
      id: 'r1', userId: 'u1', kind: 'master', version: 3, approved: true,
      content: {
        fullName: 'Demo User', headline: 'Senior Software Engineer', summary: 'Engineer summary.',
        skills: ['Python', 'React'],
        experience: [{ role: 'Senior Engineer', company: 'Acme', start: '2021', end: 'Present', bullets: ['Led migration'] }],
        education: [{ qualification: 'BSc Computer Science', institution: 'Example University', year: '2017' }],
      },
      atsScore: 80, jobId: null, createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
    });
    mocks.updateMasterResume.mockResolvedValue({});
    mocks.tailorResume.mockResolvedValue({
      id: 'r2', userId: 'u1', kind: 'tailored', version: 1, approved: false,
      content: {
        fullName: 'Demo User', headline: 'Senior Software Engineer', summary: 'Tailored summary for Acme.',
        skills: ['Python', 'React'], experience: [{ role: 'Senior Engineer', company: 'Acme', start: '2021', end: 'Present', bullets: ['Led migration'] }],
        education: [], tailored_for: 'Software Engineer', highlighted_skills: ['python'], gaps: [],
      },
      atsScore: 90, jobId: 'job-1', createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
      diffVsMaster: [{ field: 'highlighted_skills', before: '', after: 'python' }],
    });
    mocks.getSkillsGap.mockResolvedValue({ jobId: 'job-1', matched: ['Python'], missing: ['Kubernetes'], weak: [], marketDemand: [] });
    mocks.getInterviewPrep.mockResolvedValue({
      applicationId: 'app-1',
      questions: [{ question: 'Tell me about yourself', suggestedAnswer: 'I build things.', source: 'master-resume' }],
      companyResearch: '', questionsToAsk: ['What does success look like?'], checklist: ['Bring ID', 'Confirm time'],
    });
    // Voice pipeline not ready by default: no STT key configured, so the
    // honest coming-soon note shows and no recorder or score appears.
    mocks.getVoiceStatus.mockResolvedValue({
      canRecord: true, canTranscribe: false, ready: false,
      sttProviders: [{ id: 'openai-whisper', name: 'OpenAI Whisper', requiresKey: true, envVar: 'STT_OPENAI_API_KEY', configured: false }],
      rubric: [],
    });
    mocks.listVoiceSessions.mockResolvedValue([]);
    // Learning: no provider connected by default.
    mocks.listLearningProviders.mockResolvedValue([{
      id: 'free-catalogue', name: 'Free course catalogue', requiresKey: false,
      authDescription: 'No key needed — a built-in catalogue of well-known free courses.',
      enabled: false, hasApiKey: false,
    }]);
    mocks.getLearningPaths.mockResolvedValue({
      jobId: 'job-1', missing: [], providersSearched: [], connectedProviders: [],
      note: 'No learning provider is connected yet. Connect the free course catalogue to see courses.',
    });
    mocks.toggleLearningProvider.mockImplementation(async (id: string, enabled: boolean) => ({
      id, name: 'Free course catalogue', requiresKey: false,
      authDescription: 'No key needed — a built-in catalogue of well-known free courses.',
      enabled, hasApiKey: false,
    }));
  });

  it('Resume: editor is prefilled with stored values, incl. headline / experience / education', async () => {
    renderWithProviders(<ResumePage />);
    // Hydration is async (query resolves, then an effect copies the
    // stored values into the editor). The default findBy timeout
    // (1000 ms) trips under full-suite parallel load even though the
    // data arrives — the wait budget, not the assertion, is what
    // flaked. Give the async prefill room; the values asserted are
    // unchanged.
    expect(await screen.findByDisplayValue('Senior Software Engineer', {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.getByDisplayValue('Engineer summary.')).toBeTruthy();
    expect(screen.getByDisplayValue('Senior Engineer')).toBeTruthy();
    expect(screen.getByDisplayValue('BSc Computer Science')).toBeTruthy();
    // Plain-language reusable cover letter guidance.
    expect(screen.queryByLabelText(/Cover letter draft/)).toBeNull();
    expect(screen.getByText(/Save a reusable cover letter below/)).toBeTruthy();
    // Formatted preview of the stored resume.
    expect(screen.getByText('How your master resume reads')).toBeTruthy();
  });

  it('Resume: save sends the edited headline/experience/education (no spread-order discard)', async () => {
    renderWithProviders(<ResumePage />);
    await screen.findByDisplayValue('Senior Software Engineer', {}, { timeout: 5000 });
    fireEvent.change(screen.getByLabelText('Headline'), { target: { value: 'Staff Engineer' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save master resume' }));
    await vi.waitFor(() => expect(mocks.updateMasterResume).toHaveBeenCalled());
    const sent = mocks.updateMasterResume.mock.calls[0][0] as Record<string, unknown>;
    expect(sent.headline).toBe('Staff Engineer');
    expect(sent.summary).toBe('Engineer summary.');
    expect(Array.isArray(sent.experience) && (sent.experience as unknown[]).length).toBe(1);
    expect(Array.isArray(sent.education) && (sent.education as unknown[]).length).toBe(1);
  });

  it('Resume: tailored resume shows the full document, not just the diff', async () => {
    renderWithProviders(<ResumePage />, ['/resume?jobId=job-1']);
    expect(await screen.findByDisplayValue('Senior Software Engineer', {}, { timeout: 5000 })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Tailor resume' }));
    expect(await screen.findByText('Tailored summary for Acme.')).toBeTruthy();
    expect(screen.getByText('Changes from master')).toBeTruthy();
  });

  it('Interview: leads with the next interview from real application data', async () => {
    mocks.getApplications.mockResolvedValue({
      items: [app('app-1', 'interview', JOB1), app('app-2', 'shortlisted', JOB2)],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderWithProviders(<InterviewPage />);
    expect(await screen.findByText('Your next interview')).toBeTruthy();
    await vi.waitFor(() => expect(screen.getAllByText(/Software Engineer — Acme/).length).toBeGreaterThanOrEqual(2));
    expect(screen.getByText('Interviews & shortlisted')).toBeTruthy();
    // The interview application is auto-selected: its prep pack loads.
    expect(await screen.findByText('Tell me about yourself')).toBeTruthy();
    // Voice practice is an honest coming-soon note until a speech-to-text
    // provider is configured — never a fake widget or a fake score, and
    // never a backend setting name.
    expect(screen.getByText('Voice practice')).toBeTruthy();
    expect(screen.getByText(/Voice practice isn't set up yet/)).toBeTruthy();
    expect(document.body.textContent).not.toContain('STT_OPENAI_API_KEY');
    expect(screen.queryByRole('button', { name: 'Start recording' })).toBeNull();
  });

  it('Interview: voice shows the honest note (not a recorder or score) when no STT provider is configured', async () => {
    mocks.getApplications.mockResolvedValue({
      items: [app('app-1', 'interview', JOB1)],
      pagination: { nextCursor: null, hasMore: false },
    });
    renderWithProviders(<InterviewPage />);
    expect(await screen.findByText('Tell me about yourself')).toBeTruthy();
    expect(screen.getByText(/Voice practice isn't set up yet/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Start recording' })).toBeNull();
    expect(screen.queryByText(/Score:/)).toBeNull();
  });

  it('Interview: voice note never points at questions above when no prep pack is loaded', async () => {
    mocks.getApplications.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false } });
    renderWithProviders(<InterviewPage />);
    expect(await screen.findByText('No prep pack loaded')).toBeTruthy();
    expect(screen.queryByText(/likely questions above/)).toBeNull();
    expect(await screen.findByText(/Voice practice isn't set up yet/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Start recording' })).toBeNull();
  });

  it('Interview: checklist checkboxes persist across reloads', async () => {
    mocks.getApplications.mockResolvedValue({
      items: [app('app-1', 'interview', JOB1)],
      pagination: { nextCursor: null, hasMore: false },
    });
    const { unmount } = renderWithProviders(<InterviewPage />);
    const box = (await screen.findByLabelText('Bring ID')) as HTMLInputElement;
    expect(box.checked).toBe(false);
    fireEvent.click(box);
    expect(box.checked).toBe(true);
    expect(localStorage.getItem('cios:interview-checklist:app-1')).toContain('Bring ID');
    unmount();
    renderWithProviders(<InterviewPage />);
    expect((await screen.findByLabelText('Bring ID')) as HTMLInputElement).toBeTruthy();
    expect((screen.getByLabelText('Bring ID') as HTMLInputElement).checked).toBe(true);
  });

  it('Interview: empty state offers View applications', async () => {
    mocks.getApplications.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false } });
    renderWithProviders(<InterviewPage />);
    expect(await screen.findByText('No interviews scheduled')).toBeTruthy();
    const links = screen.getAllByRole('link', { name: 'View applications' });
    expect(links.length).toBeGreaterThanOrEqual(1);
    for (const l of links) expect(l.getAttribute('href')).toBe('/applications');
  });

  it('Skills: top-match job is pre-selected and demand is a real job count', async () => {
    renderWithProviders(<SkillsPage />);
    expect(await screen.findByText(/Showing the gap for your top match: Software Engineer — Acme \(80% match\)/)).toBeTruthy();
    await vi.waitFor(() => expect(mocks.getSkillsGap).toHaveBeenCalledWith('job-1'));
    // Kubernetes is required by 1 of the 2 jobs — never a /100 score.
    expect(await screen.findByText('1 of 2 jobs')).toBeTruthy();
    expect(screen.queryByText(/\/100/)).toBeNull();
    expect(screen.queryByText(/see learning path below/)).toBeNull();
    // Learning paths: no provider connected yet, so the Connect action is
    // a real toggle button (not a link to Settings) and no course is shown.
    expect(screen.getByRole('button', { name: 'Connect a provider' })).toBeTruthy();
    expect(screen.getByText(/No learning provider is connected yet/)).toBeTruthy();
  });
});
