import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { InterviewPage } from './page';
import type { Application, InterviewPrep, Job } from '../../lib/types';

const mocks = vi.hoisted(() => ({
  getApplications: vi.fn(),
  getInterviewPrep: vi.fn(),
  getVoiceStatus: vi.fn(),
  listVoiceSessions: vi.fn(),
  listCalendarEvents: vi.fn(),
}));

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: {
    getApplications: (...args: unknown[]) => mocks.getApplications(...args),
    getInterviewPrep: (...args: unknown[]) => mocks.getInterviewPrep(...args),
    getVoiceStatus: (...args: unknown[]) => mocks.getVoiceStatus(...args),
    listVoiceSessions: (...args: unknown[]) => mocks.listVoiceSessions(...args),
    listCalendarEvents: (...args: unknown[]) => mocks.listCalendarEvents(...args),
  },
}));

const SAMPLE_JOB: Job = {
  id: 'job-1',
  source: 'greenhouse',
  externalId: 'ext-1',
  contentHash: 'h1',
  title: 'Staff Platform Engineer',
  company: 'Nordic Cloud',
  location: 'Berlin',
  remote: true,
  jobType: 'full-time',
  salary: { currency: 'EUR', min: 110000, max: 130000, payPeriod: 'year', disclosed: true },
  description: 'Build distributed services.',
  requiredSkills: ['TypeScript', 'Python', 'Kubernetes'],
  matchScore: 88,
  matchReasons: ['TypeScript', 'Kubernetes'],
  scamSignals: [],
  scamScore: 0,
  scamOverride: false,
  duplicateOfJobId: null,
  postedAt: '2026-12-01T00:00:00Z',
  fetchedAt: '2026-12-01T00:00:00Z',
  createdAt: '2026-12-01T00:00:00Z',
  updatedAt: '2026-12-01T00:00:00Z',
};

const SAMPLE_APP: Application = {
  id: 'app-1',
  userId: 'u1',
  jobId: 'job-1',
  job: SAMPLE_JOB,
  status: 'interview',
  mode: 'review',
  resumeId: 'res-1',
  coverLetterId: null,
  autoAppliedDate: null,
  appliedAt: '2026-12-02T00:00:00Z',
  createdAt: '2026-12-02T00:00:00Z',
  updatedAt: '2026-12-03T00:00:00Z',
};

const RICH_PREP: InterviewPrep = {
  applicationId: 'app-1',
  resumeId: 'res-1',
  questions: [
    {
      question: 'How did you cut p99 latency in your TypeScript API?',
      category: 'technical',
      suggestedAnswer: 'I profiled DB queries and introduced Redis caching.',
      source: 'tailored-resume',
    },
    {
      question: 'Design a multi-tenant job ingestion pipeline.',
      category: 'system-design',
      suggestedAnswer: 'Use idempotent queues, dead-letter queues, and content hashes.',
      source: 'job-description',
    },
    {
      question: 'Tell me about resolving a production outage under pressure.',
      category: 'behavioral',
      suggestedAnswer: 'I led incident triage, rolled back safely, and wrote a postmortem.',
      source: 'master-resume',
    },
    {
      question: 'Explain the 6-month gap between roles in 2024.',
      category: 'concern-defense',
      concernFlag: 'Timeline gap',
      suggestedAnswer: 'I took time for caregiving while shipping open-source tooling.',
      source: 'recruiter-review',
    },
    {
      question: 'How would you structure Nordic Cloud Kubernetes rollouts?',
      category: 'role-specific',
      suggestedAnswer: 'Canary deployments with automated error-budget rollbacks.',
      source: 'company-research',
    },
  ],
  companyResearch: 'Nordic Cloud builds developer infrastructure in Berlin.',
  questionsToAsk: ['How do platform teams measure reliability?'],
  checklist: ['Review Kubernetes notes'],
  concerns: [
    {
      area: 'Employment gap',
      severity: 'medium',
      detail: 'Six-month gap in 2024 may prompt follow-up.',
      defenseStrategy: 'Frame caregiving + open-source contributions concisely.',
    },
  ],
  recruiterReviewSummary: {
    trustScore: 84,
    verdict: 'YES',
    whyMe: ['7 years TypeScript + Kubernetes production scale', 'Led zero-downtime migrations'],
    summary: 'Strong technical alignment with one minor timeline question.',
  },
};

function renderPage(initialEntry = '/interview') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <InterviewPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getApplications.mockResolvedValue({ items: [], pagination: { nextCursor: null, hasMore: false } });
  mocks.getInterviewPrep.mockResolvedValue({
    applicationId: 'app-1', questions: [], companyResearch: '', questionsToAsk: [], checklist: [],
  });
  mocks.listVoiceSessions.mockResolvedValue([]);
  mocks.listCalendarEvents.mockResolvedValue([]);
});

describe('Interview page voice practice', () => {
  it('keeps the honest coming-soon note in plain words when no STT provider is configured', async () => {
    mocks.getVoiceStatus.mockResolvedValue({
      canRecord: true, canTranscribe: false, ready: false,
      sttProviders: [{ id: 'openai-whisper', name: 'OpenAI Whisper', requiresKey: true, envVar: 'STT_OPENAI_API_KEY', configured: false }],
      rubric: [],
    });
    renderPage();
    await waitFor(() => expect(screen.getByText(/Voice practice isn't set up yet/)).toBeInTheDocument());
    expect(screen.getByText(/OpenAI Whisper/)).toBeInTheDocument();
    expect(screen.getByText(/Settings → Providers/)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('STT_OPENAI_API_KEY');
    expect(document.body.textContent).not.toContain('environment variable');
    expect(screen.queryByRole('button', { name: 'Start recording' })).not.toBeInTheDocument();
    expect(screen.queryByText(/Score:/)).not.toBeInTheDocument();
    const connectLink = screen.getByRole('link', { name: 'Connect a voice provider' });
    expect(connectLink).toBeInTheDocument();
    expect(connectLink.getAttribute('href')).toBe('/settings/providers');
  });

  it('shows the real recorder only when the voice pipeline is ready', async () => {
    mocks.getVoiceStatus.mockResolvedValue({
      canRecord: true, canTranscribe: true, ready: true,
      sttProviders: [{ id: 'openai-whisper', name: 'OpenAI Whisper', requiresKey: true, envVar: 'STT_OPENAI_API_KEY', configured: true }],
      rubric: ['Structure (STAR) — Situation, Task, Action, Result, each 0–5'],
    });
    renderPage();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Start recording' })).toBeInTheDocument());
    expect(screen.getByText(/Your audio is not stored/)).toBeInTheDocument();
    expect(screen.queryByText(/Voice practice is not built yet/)).not.toBeInTheDocument();
  });
});

describe('Interview page upgraded Prep Pack, Recruiter Review Brief & Practice with Voice', () => {
  it('renders grouped 5+ questions, category & concernFlag badges, Concern Drills, Recruiter Review Brief, Practice with Voice binding, and Refresh prep', async () => {
    mocks.getApplications.mockResolvedValue({
      items: [SAMPLE_APP],
      pagination: { nextCursor: null, hasMore: false },
    });
    mocks.getVoiceStatus.mockResolvedValue({
      canRecord: true,
      canTranscribe: true,
      ready: true,
      sttProviders: [{ id: 'openai-whisper', name: 'OpenAI Whisper', requiresKey: true, envVar: 'STT_OPENAI_API_KEY', configured: true }],
      rubric: ['Structure (STAR)'],
    });
    mocks.getInterviewPrep
      .mockResolvedValueOnce(RICH_PREP)
      .mockResolvedValueOnce({
        ...RICH_PREP,
        recruiterReviewSummary: {
          ...RICH_PREP.recruiterReviewSummary!,
          trustScore: 91,
        },
      });

    renderPage('/interview?applicationId=app-1');

    const questionsRegion = await screen.findByRole('region', { name: /Likely questions/ });
    expect(within(questionsRegion).getByRole('heading', { level: 3, name: 'Technical' })).toBeInTheDocument();
    expect(within(questionsRegion).getByRole('heading', { level: 3, name: 'System Design' })).toBeInTheDocument();
    expect(within(questionsRegion).getByRole('heading', { level: 3, name: 'Behavioral' })).toBeInTheDocument();
    expect(within(questionsRegion).getByRole('heading', { level: 3, name: 'Concern Defense' })).toBeInTheDocument();
    expect(within(questionsRegion).getByRole('heading', { level: 3, name: 'Role-Specific' })).toBeInTheDocument();
    expect(within(questionsRegion).getByText('Timeline gap')).toBeInTheDocument();

    // Recruiter review brief card
    expect(screen.getByText('Recruiter review brief')).toBeInTheDocument();
    expect(screen.getByText('Verdict: YES')).toBeInTheDocument();
    expect(screen.getByText('Trust score: 84/100')).toBeInTheDocument();
    expect(screen.getByText('7 years TypeScript + Kubernetes production scale')).toBeInTheDocument();

    // Concern & red-flag drills card
    expect(screen.getByText('Concern & red-flag drills')).toBeInTheDocument();
    expect(screen.getByText('Employment gap')).toBeInTheDocument();
    expect(screen.getByText('medium')).toBeInTheDocument();
    expect(screen.getByText(/Frame caregiving \+ open-source contributions concisely\./)).toBeInTheDocument();

    // Clicking "Practice with Voice" on the concern-defense question selects it in VoicePractice and focuses #voice-question
    const practiceButtons = within(questionsRegion).getAllByRole('button', { name: 'Practice with Voice' });
    expect(practiceButtons).toHaveLength(5);
    fireEvent.click(practiceButtons[3]);

    const voiceSelect = (await screen.findByLabelText('Question')) as HTMLSelectElement;
    expect(voiceSelect.value).toBe('Explain the 6-month gap between roles in 2024.');
    expect(document.activeElement).toBe(voiceSelect);

    // Clicking "Refresh prep" calls getInterviewPrep('app-1', true) and updates UI
    fireEvent.click(screen.getByRole('button', { name: 'Refresh prep' }));
    await waitFor(() => expect(mocks.getInterviewPrep).toHaveBeenCalledWith('app-1', true));
    expect(await screen.findByText('Trust score: 91/100')).toBeInTheDocument();
  });
});
