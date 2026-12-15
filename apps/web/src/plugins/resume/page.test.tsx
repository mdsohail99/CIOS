import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { ResumePage } from './page';
import { ApiError } from '../../lib/api';
import type { Profile, Resume, TailoredResume } from '../../lib/types';

const mocks = vi.hoisted(() => ({
  listProfiles: vi.fn(),
  getMasterResume: vi.fn(),
  updateMasterResume: vi.fn(),
  approveResume: vi.fn(),
  searchJobs: vi.fn(),
  tailorResume: vi.fn(),
  uploadResume: vi.fn(),
  downloadDocument: vi.fn(),
  getMasterCoverLetter: vi.fn(),
  saveMasterCoverLetter: vi.fn(),
  generateMasterCoverLetter: vi.fn(),
  listResumes: vi.fn(),
  deleteDocument: vi.fn(),
}));

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: {
    listProfiles: (...args: unknown[]) => mocks.listProfiles(...args),
    getMasterResume: (...args: unknown[]) => mocks.getMasterResume(...args),
    updateMasterResume: (...args: unknown[]) => mocks.updateMasterResume(...args),
    approveResume: (...args: unknown[]) => mocks.approveResume(...args),
    searchJobs: (...args: unknown[]) => mocks.searchJobs(...args),
    tailorResume: (...args: unknown[]) => mocks.tailorResume(...args),
    uploadResume: (...args: unknown[]) => mocks.uploadResume(...args),
    downloadDocument: (...args: unknown[]) => mocks.downloadDocument(...args),
    getMasterCoverLetter: (...args: unknown[]) => mocks.getMasterCoverLetter(...args),
    saveMasterCoverLetter: (...args: unknown[]) => mocks.saveMasterCoverLetter(...args),
    generateMasterCoverLetter: (...args: unknown[]) => mocks.generateMasterCoverLetter(...args),
    listResumes: (...args: unknown[]) => mocks.listResumes(...args),
    deleteDocument: (...args: unknown[]) => mocks.deleteDocument(...args),
  },
}));

const PROFILE: Profile = {
  id: 'prof-1',
  userId: 'u1',
  name: 'Platform Track',
  isActive: true,
  locations: ['Berlin'],
  remotePreference: 'remote',
  jobTypes: ['full-time'],
  industries: ['Software'],
  roles: ['Platform Engineer'],
  salaryMin: null,
  minMatch: null,
  salaryMustBeDisclosed: false,
  allowAutoApplyUndisclosedSalary: false,
  experienceYears: 6,
  blocklistedCompanies: [],
  blocklistedKeywords: [],
  hasMasterResume: true,
  masterResumeId: 'res-master-1',
  masterResumeVersion: 1,
  masterResumeApproved: true,
  createdAt: null,
  updatedAt: null,
};

const MASTER_RESUME: Resume = {
  id: 'res-master-1',
  userId: 'u1',
  profileId: 'prof-1',
  kind: 'master',
  version: 1,
  approved: true,
  content: {
    fullName: 'Ada Lovelace',
    headline: 'Staff Platform Engineer',
    summary: 'Distributed systems builder.',
    skills: ['TypeScript', 'Python'],
    experience: [],
    education: [],
  },
  atsScore: 82,
  jobId: null,
  createdAt: '2026-12-01T00:00:00Z',
  updatedAt: '2026-12-01T00:00:00Z',
};

const TAILORED_RESUME: TailoredResume = {
  ...MASTER_RESUME,
  id: 'res-tailored-1',
  kind: 'tailored',
  version: 2,
  jobId: 'job-1',
  atsScore: 91,
  content: {
    ...MASTER_RESUME.content,
    tailored_for: 'Staff Engineer at Nordic Cloud',
    summary: 'Tailored summary for Nordic Cloud.',
  },
  diffVsMaster: [{ field: 'summary', before: 'Distributed systems builder.', after: 'Tailored summary for Nordic Cloud.' }],
};

function renderPage(entry = '/resume?jobId=job-1') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[entry]}>
        <ResumePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('ResumePage upload (.pdf/.docx/.txt/.md) and PDF/DOCX export downloads', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.listProfiles.mockResolvedValue([PROFILE]);
    mocks.getMasterResume.mockResolvedValue(MASTER_RESUME);
    mocks.searchJobs.mockResolvedValue({
      items: [{ id: 'job-1', title: 'Staff Engineer', company: 'Nordic Cloud' }],
      pagination: { nextCursor: null, hasMore: false },
      total: 1,
    });
    mocks.tailorResume.mockResolvedValue(TAILORED_RESUME);
    mocks.downloadDocument.mockResolvedValue(undefined);
    mocks.getMasterCoverLetter.mockResolvedValue(null);
    mocks.listResumes.mockResolvedValue([]);
    mocks.deleteDocument.mockResolvedValue(undefined);
  });

  it('shows the latest tailored ATS score on load and a readable Preview label', async () => {
    mocks.listResumes.mockResolvedValue([
      { ...TAILORED_RESUME, id: 'res-tailored-2', version: 2, atsScore: 91 },
      { ...TAILORED_RESUME, id: 'res-tailored-4', version: 4, atsScore: 95 },
    ]);
    renderPage('/resume');

    const atsSection = await screen.findByRole('region', { name: 'ATS score' });
    await waitFor(() => expect(atsSection.textContent).toMatch(/95\s*\/\s*100/));
    expect(within(atsSection).queryByText(/No ATS score yet/)).toBeNull();
    expect(screen.getAllByRole('button', { name: /^Preview / }).length).toBeGreaterThan(0);
    expect(screen.queryByText('resume.preview')).toBeNull();
  });

  it('imports a PDF resume via api.uploadResume and surfaces 422 scan rejection errors cleanly', async () => {
    mocks.uploadResume
      .mockResolvedValueOnce({ ...MASTER_RESUME, version: 2 })
      .mockRejectedValueOnce(new ApiError('SCAN_REJECTED', 'Image-only PDF cannot be parsed — upload a text-based PDF or DOCX.', 422));

    renderPage();

    await screen.findByDisplayValue('Staff Platform Engineer');
    const fileInput = screen.getByLabelText('Import resume (.pdf, .docx, .txt, .md)') as HTMLInputElement;
    expect(fileInput.accept).toBe('.pdf,.docx,.txt,.md');

    const pdfFile = new File(['%PDF-1.4 content'], 'ada-cv.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });

    await waitFor(() => expect(mocks.uploadResume).toHaveBeenCalledWith(pdfFile, 'prof-1'));
    expect(await screen.findByText('Imported "ada-cv.pdf" into master resume (v2).')).toBeInTheDocument();

    const scanPdf = new File(['binary'], 'scan.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInput, { target: { files: [scanPdf] } });
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Image-only PDF cannot be parsed — upload a text-based PDF or DOCX.',
    );
  });

  it('provides Download PDF and Download DOCX on Master Resume and Tailored Resume cards', async () => {
    renderPage();

    const masterSection = await screen.findByRole('region', { name: /Master resume/ });
    expect(await screen.findByDisplayValue('Staff Platform Engineer')).toBeInTheDocument();

    fireEvent.click(within(masterSection).getByRole('button', { name: 'Download PDF' }));
    await waitFor(() =>
      expect(mocks.downloadDocument).toHaveBeenCalledWith('res-master-1', 'pdf', 'master-resume-v1.pdf'),
    );

    fireEvent.click(within(masterSection).getByRole('button', { name: 'Download DOCX' }));
    await waitFor(() =>
      expect(mocks.downloadDocument).toHaveBeenCalledWith('res-master-1', 'docx', 'master-resume-v1.docx'),
    );

    fireEvent.click(screen.getByRole('button', { name: 'Tailor resume' }));
    const tailoredSection = await screen.findByTestId('tailored-resume-section');

    fireEvent.click(within(tailoredSection).getByRole('button', { name: 'Download PDF' }));
    await waitFor(() =>
      expect(mocks.downloadDocument).toHaveBeenCalledWith('res-tailored-1', 'pdf', 'tailored-resume-res-tailored-1.pdf'),
    );

    fireEvent.click(within(tailoredSection).getByRole('button', { name: 'Download DOCX' }));
    await waitFor(() =>
      expect(mocks.downloadDocument).toHaveBeenCalledWith('res-tailored-1', 'docx', 'tailored-resume-res-tailored-1.docx'),
    );
  });

  it('streams tailoring SSE progress with selected Language mode and opens DocumentReviewModal', async () => {
    const apiModule = await import('../../lib/api');
    const mutableApi = apiModule.api as unknown as Record<string, unknown>;
    const streamSpy = vi.fn(async (_jobId: string, _opts: unknown, onEvent: (ev: Record<string, unknown>) => void) => {
      onEvent({ stage: 'plan', status: 'running', detail: 'Analyzing target role…', progress: 20 });
      onEvent({ stage: 'verify', status: 'completed', detail: 'Grounded.', progress: 80 });
      const done = {
        stage: 'complete',
        status: 'completed',
        detail: 'Ready.',
        progress: 100,
        resumeId: 'res-tailored-1',
        atsScore: 91,
        atsBefore: 82,
        atsAfter: 91,
        judgeScore: 86,
        judgeStatus: 'deterministic',
        language: 'de',
        groundingReport: { grounded: true, summary: 'Grounded.', strippedClaims: [] },
      };
      onEvent(done);
      return done;
    });
    const listResumesSpy = vi.fn().mockResolvedValue([TAILORED_RESUME]);
    const listCoverSpy = vi.fn().mockResolvedValue([]);
    mutableApi.streamTailorJob = streamSpy;
    mutableApi.listResumes = listResumesSpy;
    mutableApi.listCoverLetters = listCoverSpy;

    try {
      renderPage();
      await screen.findByDisplayValue('Staff Platform Engineer');
      fireEvent.change(screen.getByLabelText('Language mode'), { target: { value: 'de' } });
      fireEvent.click(screen.getByRole('button', { name: 'Tailor resume' }));

      await waitFor(() =>
        expect(streamSpy).toHaveBeenCalledWith(
          'job-1',
          expect.objectContaining({ profileId: 'prof-1', languageMode: 'de', includeCoverLetter: true }),
          expect.any(Function),
        ),
      );
      const dialog = await screen.findByRole('dialog', { name: /Review & Export tailored pack/i });
      expect(within(dialog).getByText('ATS 82 -> 91')).toBeInTheDocument();
      expect(within(dialog).getByText('DE')).toBeInTheDocument();
      expect(screen.getByTestId('tailoring-progress-view')).toBeInTheDocument();
    } finally {
      delete mutableApi.streamTailorJob;
      delete mutableApi.listResumes;
      delete mutableApi.listCoverLetters;
    }
  });

  it('generates a master cover letter from the stored master resume into the editor', async () => {
    mocks.generateMasterCoverLetter.mockResolvedValue({
      content: 'Dear Hiring Team,\n\nBuilt distributed platforms at Nordic Cloud.',
      usedLlm: false,
    });

    renderPage();
    await screen.findByDisplayValue('Staff Platform Engineer');

    fireEvent.click(screen.getByRole('button', { name: 'Generate from master resume' }));
    await waitFor(() =>
      expect(mocks.generateMasterCoverLetter).toHaveBeenCalledWith({ notes: '', profileId: 'prof-1' }),
    );

    const editor = screen.getByRole('textbox', { name: 'Cover letters' }) as HTMLTextAreaElement;
    await waitFor(() =>
      expect(editor.value).toBe('Dear Hiring Team,\n\nBuilt distributed platforms at Nordic Cloud.'),
    );
  });

  it('deletes a saved tailored resume version after inline confirmation via api.deleteDocument', async () => {
    const apiModule = await import('../../lib/api');
    const mutableApi = apiModule.api as unknown as Record<string, unknown>;
    mutableApi.listResumes = (...args: unknown[]) => mocks.listResumes(...args);
    mocks.listResumes.mockResolvedValue([TAILORED_RESUME]);
    renderPage();
    expect(await screen.findByRole('heading', { name: 'Saved resume versions' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Delete Tailored v2' }));
    expect(mocks.deleteDocument).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Confirm delete' }));
    await waitFor(() => expect(mocks.deleteDocument).toHaveBeenCalledWith('res-tailored-1'));
    expect(await screen.findByText('Document deleted.')).toBeInTheDocument();
  });
});
