import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { useRef, useState } from 'react';
import { TailoringProgressView } from './tailoring-progress-view';
import { DocumentReviewModal } from './document-review-modal';
import { MasterBuilderModal } from './master-builder-modal';
import type { CoverLetter, RecruiterReviewReport, Resume, TailoredResume } from '../../../lib/types';

const mocks = vi.hoisted(() => ({
  approveResume: vi.fn(),
  tailorCoverLetter: vi.fn(),
  listResumes: vi.fn(),
  listCoverLetters: vi.fn(),
  selectDocument: vi.fn(),
  runRecruiterReview: vi.fn(),
  downloadDocument: vi.fn(),
  fetchDocumentPdfBlob: vi.fn(),
  fetchDocumentPdfWithMeta: vi.fn(),
  uploadJobDocument: vi.fn(),
  generateMasterResume: vi.fn(),
  generateMasterCoverLetter: vi.fn(),
  updateMasterResume: vi.fn(),
  updateResume: vi.fn(),
  updateCoverLetter: vi.fn(),
  saveMasterCoverLetter: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: {
    approveResume: (...args: unknown[]) => mocks.approveResume(...args),
    tailorCoverLetter: (...args: unknown[]) => mocks.tailorCoverLetter(...args),
    listResumes: (...args: unknown[]) => mocks.listResumes(...args),
    listCoverLetters: (...args: unknown[]) => mocks.listCoverLetters(...args),
    selectDocument: (...args: unknown[]) => mocks.selectDocument(...args),
    runRecruiterReview: (...args: unknown[]) => mocks.runRecruiterReview(...args),
    downloadDocument: (...args: unknown[]) => mocks.downloadDocument(...args),
    fetchDocumentPdfBlob: (...args: unknown[]) => mocks.fetchDocumentPdfBlob(...args),
    fetchDocumentPdfWithMeta: (...args: unknown[]) => mocks.fetchDocumentPdfWithMeta(...args),
    uploadJobDocument: (...args: unknown[]) => mocks.uploadJobDocument(...args),
    generateMasterResume: (...args: unknown[]) => mocks.generateMasterResume(...args),
    generateMasterCoverLetter: (...args: unknown[]) => mocks.generateMasterCoverLetter(...args),
    updateMasterResume: (...args: unknown[]) => mocks.updateMasterResume(...args),
    updateResume: (...args: unknown[]) => mocks.updateResume(...args),
    updateCoverLetter: (...args: unknown[]) => mocks.updateCoverLetter(...args),
    saveMasterCoverLetter: (...args: unknown[]) => mocks.saveMasterCoverLetter(...args),
  },
}));

const MASTER: Resume = {
  id: 'res-master-1',
  userId: 'u1',
  profileId: 'prof-1',
  kind: 'master',
  version: 1,
  approved: true,
  content: {
    fullName: 'Ada Lovelace',
    headline: 'Staff Platform Engineer',
    summary: 'Built distributed systems in Go and TypeScript.',
    skills: ['Go', 'TypeScript', 'PostgreSQL'],
    experience: [],
    education: [],
  },
  atsScore: 74,
  jobId: null,
  createdAt: '2026-12-01T00:00:00Z',
  updatedAt: '2026-12-01T00:00:00Z',
};

const RECRUITER_REPORT: RecruiterReviewReport = {
  trustScore: 88,
  verdict: 'YES',
  whyMe: ['8 years scaling Go and TypeScript platforms.', 'PostgreSQL query tuning at 100k RPS.'],
  strengths: ['Direct stack alignment'],
  concerns: [
    {
      area: 'Kubernetes depth',
      severity: 'medium',
      detail: 'Kubernetes is requested in the posting but unverified in master bullets.',
      defenseStrategy: 'Frame Linux container & CI orchestration experience honestly without claiming EKS ownership.',
    },
  ],
  predictedQuestions: [],
  summary: 'Strong systems fit with one honest infrastructure gap.',
  mode: 'deterministic',
};

const TAILORED: TailoredResume = {
  ...MASTER,
  id: 'res-tailored-2',
  kind: 'tailored',
  version: 2,
  approved: false,
  jobId: 'job-1',
  language: 'de',
  atsScore: 91,
  atsBefore: 74,
  atsAfter: 91,
  judgeScore: 84,
  judgeStatus: 'deterministic',
  groundingReport: {
    grounded: true,
    summary: 'All claims verified against master resume facts.',
    strippedClaims: [],
  },
  qualityReport: {
    publishable: true,
    evidence_coverage_percent: 94,
    hard_issues: [],
    soft_issues: [],
  },
  recruiterReview: RECRUITER_REPORT as unknown as Record<string, unknown>,
  content: {
    ...MASTER.content,
    tailored_for: 'Principal Platform Engineer at Nordic Cloud',
    summary: 'Staff platform architect specializing in Go and TypeScript reliability.',
  },
  diffVsMaster: [
    { field: 'summary', before: 'Built distributed systems in Go and TypeScript.', after: 'Staff platform architect specializing in Go and TypeScript reliability.' },
    { field: 'gaps', before: '', after: 'Kubernetes' },
  ],
};

function renderWithProviders(ui: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('TailoringProgressView', () => {
  it('renders 5-stage stepper, progressbar, detail text, and error alert with Retry/Close', () => {
    const onRetry = vi.fn();
    const onClose = vi.fn();
    const { rerender } = render(
      <TailoringProgressView
        event={{ stage: 'verify', status: 'running', detail: 'Verifying claims against master resume…', progress: 72 }}
        jobLabel="Principal Platform Engineer — Nordic Cloud"
      />,
    );

    const progress = screen.getByRole('progressbar', { name: 'Tailoring progress' });
    expect(progress).toHaveAttribute('aria-valuenow', '72');
    expect(progress).toHaveAttribute('aria-valuemin', '0');
    expect(progress).toHaveAttribute('aria-valuemax', '100');
    expect(screen.getByText('Plan')).toBeInTheDocument();
    expect(screen.getByText('Rewrite')).toBeInTheDocument();
    expect(screen.getByText('Fact-check')).toBeInTheDocument();
    expect(screen.getByText('Review')).toBeInTheDocument();
    expect(screen.getByText('Complete')).toBeInTheDocument();
    expect(screen.getByText('Verifying claims against master resume…')).toBeInTheDocument();

    rerender(
      <TailoringProgressView
        event={{ stage: 'error', status: 'failed', detail: 'Provider timeout', progress: 40 }}
        onRetry={onRetry}
        onClose={onClose}
      />,
    );

    expect(screen.getByRole('alert')).toHaveTextContent('Provider timeout');
    fireEvent.click(screen.getByRole('button', { name: 'Retry tailoring' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('DocumentReviewModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.listResumes.mockResolvedValue([]);
    mocks.listCoverLetters.mockResolvedValue([]);
    mocks.downloadDocument.mockResolvedValue(undefined);
    mocks.approveResume.mockResolvedValue({ ...TAILORED, approved: true });
    mocks.runRecruiterReview.mockResolvedValue({ ...RECRUITER_REPORT, trustScore: 92 });
  });

  it('renders ATS delta, Judge/Language badges, diff, grounding, recruiter review, export/approve actions, and cover letter tab', async () => {
    const generatedCover: CoverLetter = {
      id: 'cl-1',
      userId: 'u1',
      profileId: 'prof-1',
      kind: 'tailored',
      version: 1,
      approved: false,
      jobId: 'job-1',
      language: 'de',
      content: {
        greeting: 'Sehr geehrte Damen und Herren,',
        opening: 'Hiermit bewerbe ich mich auf die Position Principal Platform Engineer bei Nordic Cloud.',
        bodyParagraphs: ['Ich bringe umfassende Erfahrung in Go und TypeScript mit.'],
        closing: 'Mit freundlichen Grüßen, Ada Lovelace',
      },
    };
    mocks.tailorCoverLetter.mockResolvedValue(generatedCover);

    renderWithProviders(
      <DocumentReviewModal
        open
        onClose={vi.fn()}
        job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
        masterResume={MASTER}
        tailoredResume={TAILORED}
        profileId="prof-1"
        languageMode="de"
      />,
    );

    const dialog = screen.getByRole('dialog', { name: /Review & Export tailored pack/i });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog.parentElement?.parentElement).toBe(document.body);
    expect(within(dialog).getByText('ATS 74 -> 91')).toBeInTheDocument();
    expect(within(dialog).getByText('DE')).toBeInTheDocument();
    expect(within(dialog).getByText('Judge: Offline / Deterministic (84/100)')).toBeInTheDocument();

    expect(within(dialog).getByText('Verified — based strictly on your real resume')).toBeInTheDocument();
    expect(within(dialog).getByText('Ready to send')).toBeInTheDocument();
    expect(within(dialog).getByText('Verified facts: 94%')).toBeInTheDocument();
    expect(within(dialog).getByText('Missing Skills / Gaps')).toBeInTheDocument();
    expect(within(dialog).getByText('Kubernetes')).toBeInTheDocument();
    expect(within(dialog).getByText('Trust Score 88/100')).toBeInTheDocument();
    expect(within(dialog).getByText('YES')).toBeInTheDocument();
    expect(within(dialog).getByText('Kubernetes depth')).toBeInTheDocument();
    expect(within(dialog).getByRole('link', { name: 'Practice in Interview Prep' })).toHaveAttribute('href', '/interview');

    fireEvent.click(within(dialog).getByRole('button', { name: 'Download PDF' }));
    await waitFor(() => expect(mocks.downloadDocument).toHaveBeenCalledWith('res-tailored-2', 'pdf', 'tailored-resume-res-tailored-2.pdf'));

    fireEvent.click(within(dialog).getByRole('button', { name: 'Approve version' }));
    await waitFor(() => expect(mocks.approveResume).toHaveBeenCalledWith('res-tailored-2'));
    expect(await within(dialog).findByText('Approved v2')).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Run AI Recruiter Review' }));
    await waitFor(() => expect(mocks.runRecruiterReview).toHaveBeenCalledWith('res-tailored-2', 'job-1'));
    expect(await within(dialog).findByText('Trust Score 92/100')).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('tab', { name: 'Cover Letter' }));
    const coverPanel = within(dialog).getByRole('tabpanel');
    fireEvent.click(await within(coverPanel).findByRole('button', { name: 'Generate cover letter' }));
    await waitFor(() => expect(mocks.tailorCoverLetter).toHaveBeenCalledWith('job-1', 'res-tailored-2', 'prof-1', 'de'));
    expect(await within(coverPanel).findByText('Sehr geehrte Damen und Herren,')).toBeInTheDocument();
    expect(within(coverPanel).getByText('Ich bringe umfassende Erfahrung in Go und TypeScript mit.')).toBeInTheDocument();

    fireEvent.click(within(coverPanel).getByRole('button', { name: 'Download DOCX' }));
    await waitFor(() => expect(mocks.downloadDocument).toHaveBeenCalledWith('cl-1', 'docx', 'cover-letter-cl-1.docx'));
  });

  it('lists per-job versions, previews them, and selects a version with prune confirmation', async () => {
    const resumeV3: Resume = {
      ...TAILORED,
      id: 'res-v3',
      version: 3,
      selected: false,
      content: { ...TAILORED.content, summary: 'Summary of resume v3.' },
    };
    const resumeV2: Resume = { ...TAILORED, id: 'res-tailored-2', version: 2, selected: false };
    const coverV1: CoverLetter = {
      id: 'cl-1', userId: 'u1', profileId: 'prof-1', kind: 'tailored', version: 1,
      approved: false, selected: false, jobId: 'job-1',
      content: { greeting: 'Dear Hiring Team,', opening: 'Opening from cover v1.', bodyParagraphs: ['Body v1.'], closing: 'Best regards,' },
    };
    const coverV2: CoverLetter = {
      ...coverV1, id: 'cl-2', version: 2, selected: true,
      content: { ...coverV1.content, opening: 'Opening from cover v2.' },
    };
    mocks.listResumes.mockResolvedValue([resumeV3, resumeV2]);
    mocks.listCoverLetters.mockResolvedValue([coverV2, coverV1]);
    mocks.selectDocument.mockImplementation(async (id: string) => ({
      id,
      kind: String(id).startsWith('cl-') ? 'cover_letter' : 'resume',
      jobId: 'job-1',
      selected: true,
      prunedIds: [],
    }));
    const onTailoredResumeUpdated = vi.fn();
    const onCoverLetterUpdated = vi.fn();

    renderWithProviders(
      <DocumentReviewModal
        open
        onClose={vi.fn()}
        job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
        masterResume={MASTER}
        tailoredResume={TAILORED}
        initialCoverLetter={coverV2}
        profileId="prof-1"
        onTailoredResumeUpdated={onTailoredResumeUpdated}
        onCoverLetterUpdated={onCoverLetterUpdated}
      />,
    );

    const dialog = screen.getByRole('dialog', { name: /Review & Export tailored pack/i });
    expect(await within(dialog).findByText('Versions for this job')).toBeInTheDocument();
    expect(within(dialog).getByText('Resume versions')).toBeInTheDocument();
    expect(within(dialog).getByText('Cover letter versions')).toBeInTheDocument();

    const resumeList = within(dialog).getByText('Resume versions').parentElement!;
    const resV3Row = within(resumeList).getByText('v3').closest('li')!;
    fireEvent.click(within(resV3Row).getByRole('button', { name: 'View' }));
    expect(await within(dialog).findByText('Summary of resume v3.')).toBeInTheDocument();

    const resV2Row = within(resumeList).getByText('v2').closest('li')!;
    fireEvent.click(within(resV2Row).getByRole('button', { name: 'Select this version' }));
    expect(within(resV2Row).getByRole('alert')).toHaveTextContent(
      'Select v2 and permanently delete 1 other version(s) for this job?',
    );
    fireEvent.click(within(resV2Row).getByRole('button', { name: 'Select & delete others' }));
    await waitFor(() =>
      expect(mocks.selectDocument).toHaveBeenCalledWith('res-tailored-2', { pruneOthers: true }),
    );
    await waitFor(() =>
      expect(onTailoredResumeUpdated).toHaveBeenCalledWith(
        expect.objectContaining({ id: 'res-tailored-2', selected: true }),
      ),
    );
    expect(await within(dialog).findByText('Version v2 selected for this job.')).toBeInTheDocument();

    const coverList = within(dialog).getByText('Cover letter versions').parentElement!;
    const covV1Row = within(coverList).getByText('v1').closest('li')!;
    fireEvent.click(within(covV1Row).getByRole('button', { name: 'View' }));
    expect(await within(dialog).findByText('Opening from cover v1.')).toBeInTheDocument();

    fireEvent.click(within(covV1Row).getByRole('button', { name: 'Select this version' }));
    fireEvent.click(within(covV1Row).getByRole('button', { name: 'Select & delete others' }));
    await waitFor(() =>
      expect(mocks.selectDocument).toHaveBeenCalledWith('cl-1', { pruneOthers: true }),
    );
    await waitFor(() =>
      expect(onCoverLetterUpdated).toHaveBeenCalledWith(
        expect.objectContaining({ id: 'cl-1', selected: true }),
      ),
    );
  });

  it('closes on Escape and restores focus to the trigger button', async () => {
    function Harness() {
      const [open, setOpen] = useState(false);
      const triggerRef = useRef<HTMLButtonElement | null>(null);
      return (
        <div>
          <button ref={triggerRef} type="button" onClick={() => setOpen(true)}>
            Open review modal
          </button>
          <DocumentReviewModal
            open={open}
            onClose={() => setOpen(false)}
            returnFocusRef={triggerRef}
            job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
            masterResume={MASTER}
            tailoredResume={TAILORED}
          />
        </div>
      );
    }

    renderWithProviders(<Harness />);
    const trigger = screen.getByRole('button', { name: 'Open review modal' });
    trigger.focus();
    fireEvent.click(trigger);

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Escape' });

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  it('shows Not scored when evidence coverage is null, numeric % when scored, and distinguishes Judge: Cap reached', () => {
    const unmeasured: TailoredResume = {
      ...TAILORED,
      id: 'res-tailored-cap',
      judgeScore: null,
      judgeStatus: 'skipped_cap_reached',
      qualityReport: {
        publishable: true,
        evidence_coverage_percent: null,
        hard_issues: [],
        soft_issues: [],
      },
    };
    const { rerender } = renderWithProviders(
      <DocumentReviewModal
        open
        onClose={vi.fn()}
        job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
        masterResume={MASTER}
        tailoredResume={unmeasured}
      />,
    );

    const dialog = screen.getByRole('dialog', { name: /Review & Export tailored pack/i });
    expect(within(dialog).getByText('Judge: Cap reached')).toBeInTheDocument();
    expect(within(dialog).getByText('Evidence coverage: Not scored')).toBeInTheDocument();

    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <DocumentReviewModal
            open
            onClose={vi.fn()}
            job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
            masterResume={MASTER}
            tailoredResume={{
              ...unmeasured,
              qualityReport: {
                publishable: true,
                evidence_coverage_percent: 88,
                hard_issues: [],
                soft_issues: [],
              },
            }}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(within(screen.getByRole('dialog')).getByText('Verified facts: 88%')).toBeInTheDocument();
  });

  it('toggles inline PDF Preview, handles retry on error, and revokes blob URL on unmount', async () => {
    const createUrlSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-pdf-1');
    const revokeUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

    mocks.fetchDocumentPdfWithMeta
      .mockRejectedValueOnce(new Error('network blip'))
      .mockResolvedValueOnce({ blob: new Blob(['%PDF-1.4'], { type: 'application/pdf' }), pageCount: 1 });

    try {
      const { unmount } = renderWithProviders(
        <DocumentReviewModal
          open
          onClose={vi.fn()}
          job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
          masterResume={MASTER}
          tailoredResume={TAILORED}
        />,
      );

      const dialog = screen.getByRole('dialog', { name: /Review & Export tailored pack/i });
      fireEvent.click(within(dialog).getByRole('button', { name: 'PDF Preview' }));

      await waitFor(() => expect(mocks.fetchDocumentPdfWithMeta).toHaveBeenCalledWith('res-tailored-2'));
      expect(await within(dialog).findByRole('alert')).toHaveTextContent('Could not load PDF preview.');

      fireEvent.click(within(dialog).getByRole('button', { name: 'Retry preview' }));
      const iframe = await within(dialog).findByTitle('Rendered PDF preview');
      expect(iframe).toHaveAttribute('src', 'blob:mock-pdf-1');
      expect(within(dialog).getByTestId('page-fit-pill')).toHaveTextContent('1 page — fits!');
      expect(createUrlSpy).toHaveBeenCalledTimes(1);

      unmount();
      expect(revokeUrlSpy).toHaveBeenCalledWith('blob:mock-pdf-1');
    } finally {
      createUrlSpy.mockRestore();
      revokeUrlSpy.mockRestore();
    }
  });

  it('shows multi-page pill when PDF preview reports 2 or more pages', async () => {
    const createUrlSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-pdf-2');
    const revokeUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

    mocks.fetchDocumentPdfWithMeta.mockResolvedValueOnce({
      blob: new Blob(['%PDF-1.4'], { type: 'application/pdf' }),
      pageCount: 2,
    });

    try {
      renderWithProviders(
        <DocumentReviewModal
          open
          onClose={vi.fn()}
          job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
          masterResume={MASTER}
          tailoredResume={TAILORED}
        />,
      );

      const dialog = screen.getByRole('dialog', { name: /Review & Export tailored pack/i });
      fireEvent.click(within(dialog).getByRole('button', { name: 'PDF Preview' }));

      await waitFor(() => expect(mocks.fetchDocumentPdfWithMeta).toHaveBeenCalledWith('res-tailored-2'));
      expect(await within(dialog).findByTestId('page-fit-pill')).toHaveTextContent('2 pages');
    } finally {
      createUrlSpy.mockRestore();
      revokeUrlSpy.mockRestore();
    }
  });

  it('opens UploadDocsDialog for a job, validates file type, and uploads custom override document', async () => {
    const onUpdated = vi.fn();
    mocks.uploadJobDocument.mockResolvedValue({
      id: 'doc-custom-9',
      jobId: 'job-1',
      kind: 'cover_letter',
      filename: 'custom-cover.docx',
      artifactKey: 'users/u1/documents/cover_letter/doc-custom-9/export.docx',
      content: { text: 'Custom cover letter text' },
    });

    renderWithProviders(
      <DocumentReviewModal
        open
        onClose={vi.fn()}
        job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
        masterResume={MASTER}
        tailoredResume={TAILORED}
        onTailoredResumeUpdated={onUpdated}
      />,
    );

    const reviewDialog = screen.getByRole('dialog', { name: /Review & Export tailored pack/i });
    fireEvent.click(within(reviewDialog).getByRole('button', { name: 'Upload custom document' }));

    const uploadDialog = await screen.findByTestId('upload-docs-dialog');
    fireEvent.click(within(uploadDialog).getByRole('button', { name: 'Cover letter' }));

    const fileInput = within(uploadDialog).getByLabelText('Document file (.pdf or .docx)') as HTMLInputElement;
    expect(fileInput.accept).toBe('.pdf,.docx,.md,.txt');

    const badFile = new File(['hello'], 'photo.png', { type: 'image/png' });
    fireEvent.change(fileInput, { target: { files: [badFile] } });
    expect(within(uploadDialog).getByRole('alert')).toHaveTextContent('Only .pdf and .docx files are supported.');

    const oversizedPdf = new File([new Uint8Array(5 * 1024 * 1024 + 1)], 'huge.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInput, { target: { files: [oversizedPdf] } });
    expect(within(uploadDialog).getByRole('alert')).toHaveTextContent('File exceeds the 5 MB size limit.');

    const docxFile = new File(['PK\x03\x04'], 'custom-cover.docx', {
      type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    });
    fireEvent.change(fileInput, { target: { files: [docxFile] } });
    fireEvent.click(within(uploadDialog).getByRole('button', { name: 'Upload document' }));

    await waitFor(() => expect(mocks.uploadJobDocument).toHaveBeenCalledWith('job-1', docxFile, 'cover_letter'));
    expect(await within(uploadDialog).findByRole('status')).toHaveTextContent('Uploaded "custom-cover.docx" for this job.');
  });

  it('tolerates recruiterReview missing whyMe and concerns arrays without crashing', () => {
    const partialReviewResume: TailoredResume = {
      ...TAILORED,
      recruiterReview: {
        trustScore: 81,
        verdict: 'YES',
        summary: 'Strong backend systems background.',
      } as unknown as Record<string, unknown>,
    };

    renderWithProviders(
      <DocumentReviewModal
        open
        onClose={vi.fn()}
        job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
        masterResume={MASTER}
        tailoredResume={partialReviewResume}
      />,
    );

    const dialog = screen.getByRole('dialog', { name: /Review & Export tailored pack/i });
    expect(within(dialog).getByText('Trust Score 81/100')).toBeInTheDocument();
    expect(within(dialog).getByText('YES')).toBeInTheDocument();
    expect(within(dialog).getByText('Strong backend systems background.')).toBeInTheDocument();
  });

  it('UploadDocsDialog Escape clears selected file/error state and preserves DocumentReviewModal focus restoration', async () => {
    function Harness() {
      const [open, setOpen] = useState(false);
      const triggerRef = useRef<HTMLButtonElement | null>(null);
      return (
        <div>
          <button ref={triggerRef} type="button" onClick={() => setOpen(true)}>
            Open review pack
          </button>
          <DocumentReviewModal
            open={open}
            onClose={() => setOpen(false)}
            returnFocusRef={triggerRef}
            job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
            masterResume={MASTER}
            tailoredResume={TAILORED}
          />
        </div>
      );
    }

    renderWithProviders(<Harness />);
    const trigger = screen.getByRole('button', { name: 'Open review pack' });
    trigger.focus();
    fireEvent.click(trigger);

    const reviewDialog = screen.getByRole('dialog', { name: /Review & Export tailored pack/i });
    const uploadBtn = within(reviewDialog).getByRole('button', { name: 'Upload custom document' });
    fireEvent.click(uploadBtn);

    const uploadDialog = await screen.findByTestId('upload-docs-dialog');
    const fileInput = within(uploadDialog).getByLabelText('Document file (.pdf or .docx)') as HTMLInputElement;
    const badFile = new File(['bad'], 'photo.png', { type: 'image/png' });
    fireEvent.change(fileInput, { target: { files: [badFile] } });
    expect(within(uploadDialog).getByRole('alert')).toHaveTextContent('Only .pdf and .docx files are supported.');

    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('upload-docs-dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(document.activeElement).toBe(uploadBtn));

    // Reopening UploadDocsDialog must not retain the stale validation error.
    fireEvent.click(uploadBtn);
    const reopenedUpload = await screen.findByTestId('upload-docs-dialog');
    expect(within(reopenedUpload).queryByRole('alert')).toBeNull();
    expect(within(reopenedUpload).getByRole('button', { name: 'Upload document' })).toBeDisabled();

    // Closing UploadDocsDialog then pressing Escape on DocumentReviewModal restores focus to original trigger.
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('upload-docs-dialog')).not.toBeInTheDocument());

    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  it('renders LCS Line Diff view and supports inline editing of tailored resume + cover letter', async () => {
    const cover: CoverLetter = {
      id: 'cov-1',
      userId: 'u1',
      profileId: 'prof-1',
      kind: 'tailored',
      version: 1,
      approved: false,
      jobId: 'job-1',
      content: {
        subject: 'Application for Principal Platform Engineer',
        greeting: 'Dear Hiring Team,',
        opening: 'I am excited to apply.',
        bodyParagraphs: ['Built Go services at scale.'],
        closing: 'Best regards,',
        signature: 'Ada Lovelace',
      },
    };
    mocks.listCoverLetters.mockResolvedValue([cover]);
    mocks.updateResume.mockResolvedValue({
      ...TAILORED,
      content: { ...TAILORED.content, summary: 'Updated tailored summary.' },
    });
    mocks.updateCoverLetter.mockResolvedValue({
      ...cover,
      content: { ...cover.content, opening: 'Updated cover opening.' },
    });

    renderWithProviders(
      <DocumentReviewModal
        open
        onClose={vi.fn()}
        job={{ id: 'job-1', title: 'Principal Platform Engineer', company: 'Nordic Cloud' }}
        masterResume={MASTER}
        tailoredResume={TAILORED}
        initialCoverLetter={cover}
      />,
    );

    const dialog = screen.getByRole('dialog', { name: /Review & Export tailored pack/i });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Line-by-line changes' }));
    const diffPane = within(dialog).getByTestId('resume-line-diff');
    expect(diffPane.textContent).toContain('+ Staff platform architect');
    expect(diffPane.textContent).toContain('- Built distributed systems');

    fireEvent.click(within(dialog).getByRole('button', { name: 'Side-by-side' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Edit tailored' }));
    const summaryBox = within(dialog).getByLabelText('Summary');
    fireEvent.change(summaryBox, { target: { value: 'Updated tailored summary.' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save edits' }));
    await waitFor(() => expect(mocks.updateResume).toHaveBeenCalledWith('res-tailored-2', expect.objectContaining({ summary: 'Updated tailored summary.' })));

    fireEvent.click(within(dialog).getByRole('tab', { name: 'Cover Letter' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Edit cover letter' }));
    const openingBox = within(dialog).getByLabelText('Opening');
    fireEvent.change(openingBox, { target: { value: 'Updated cover opening.' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save edits' }));
    await waitFor(() => expect(mocks.updateCoverLetter).toHaveBeenCalledWith('cov-1', expect.objectContaining({ opening: 'Updated cover opening.' })));
  });

  it('MasterBuilderModal Cover tab saves generated cover letter as Master Cover Letter', async () => {
    mocks.generateMasterCoverLetter.mockResolvedValue({
      content: 'Dear Hiring Team,\n\nI build resilient platforms.',
      usedLlm: true,
    });
    mocks.saveMasterCoverLetter.mockResolvedValue({
      id: 'cov-master-1',
      userId: 'u1',
      kind: 'master',
      version: 1,
      approved: true,
      content: { body: 'Dear Hiring Team,\n\nI build resilient platforms.' },
    });

    renderWithProviders(<MasterBuilderModal open onClose={vi.fn()} profileId="prof-1" />);
    const dialog = screen.getByTestId('master-builder-modal');
    fireEvent.click(within(dialog).getByRole('tab', { name: 'Master Cover Letter' }));
    fireEvent.change(within(dialog).getByLabelText(/Career notes/i), { target: { value: '10y distributed systems' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Generate draft' }));

    await within(dialog).findByText(/I build resilient platforms\./);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save as master cover letter' }));
    await waitFor(() => expect(mocks.saveMasterCoverLetter).toHaveBeenCalledWith(
      expect.objectContaining({ body: 'Dear Hiring Team,\n\nI build resilient platforms.' }),
      'prof-1',
    ));
  });
});

describe('MasterBuilderModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('generates and saves a master resume draft and generates a master cover letter draft', async () => {
    const onSaved = vi.fn();
    mocks.generateMasterResume.mockResolvedValue({
      resumeId: null,
      usedLlm: false,
      notes: ['No LLM provider available; used deterministic offline builder.'],
      content: {
        fullName: 'Ada Lovelace',
        headline: 'Principal Backend Engineer',
        summary: 'Built resilient distributed APIs in Go and TypeScript.',
        skills: ['Go', 'TypeScript', 'PostgreSQL'],
        experience: [],
        education: [],
      },
    });
    mocks.updateMasterResume.mockResolvedValue({ ...MASTER, version: 2 });
    mocks.generateMasterCoverLetter.mockResolvedValue({
      usedLlm: true,
      content: 'Dear Hiring Team,\n\nI bring 8 years of distributed systems engineering.\n\nLed Go and TypeScript infrastructure migrations.\n\nBest regards,\nAda Lovelace',
    });

    renderWithProviders(
      <MasterBuilderModal
        open
        onClose={vi.fn()}
        profileId="prof-1"
        onSaved={onSaved}
      />,
    );

    const dialog = screen.getByTestId('master-builder-modal');
    fireEvent.change(within(dialog).getByLabelText('Target role (optional)'), {
      target: { value: 'Principal Backend Engineer' },
    });
    fireEvent.change(within(dialog).getByLabelText('Career notes & experience summary'), {
      target: { value: '8 years Go, TypeScript, PostgreSQL platform engineering.' },
    });

    fireEvent.click(within(dialog).getByRole('button', { name: 'Generate draft' }));
    await waitFor(() =>
      expect(mocks.generateMasterResume).toHaveBeenCalledWith({
        notes: '8 years Go, TypeScript, PostgreSQL platform engineering.',
        targetRole: 'Principal Backend Engineer',
        profileId: 'prof-1',
        saveAsDraft: false,
      }),
    );

    expect(await within(dialog).findByText('Principal Backend Engineer')).toBeInTheDocument();
    expect(within(dialog).getByText('Offline formatter')).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Save as master resume' }));
    await waitFor(() =>
      expect(mocks.updateMasterResume).toHaveBeenCalledWith(
        expect.objectContaining({ headline: 'Principal Backend Engineer' }),
        { profileId: 'prof-1' },
      ),
    );
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(await within(dialog).findByText('Saved to master')).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('tab', { name: 'Master Cover Letter' }));
    fireEvent.change(within(dialog).getByLabelText('Company (optional)'), { target: { value: 'Nordic Cloud' } });
    fireEvent.change(within(dialog).getByLabelText('Tone (optional)'), { target: { value: 'concise' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Generate draft' }));
    await waitFor(() =>
      expect(mocks.generateMasterCoverLetter).toHaveBeenCalledWith({
        notes: '8 years Go, TypeScript, PostgreSQL platform engineering.',
        targetRole: 'Principal Backend Engineer',
        company: 'Nordic Cloud',
        tone: 'concise',
        profileId: 'prof-1',
      }),
    );
    expect(await within(dialog).findByText(/Dear Hiring Team,/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Led Go and TypeScript infrastructure migrations\./)).toBeInTheDocument();
  });

  it('allows empty notes on Cover tab when a master resume exists in cache', async () => {
    mocks.generateMasterCoverLetter.mockResolvedValue({
      usedLlm: false,
      content: 'Draft built from master resume.',
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(['master-resume', 'prof-1'], MASTER);
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <MasterBuilderModal open onClose={vi.fn()} profileId="prof-1" />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const dialog = screen.getByTestId('master-builder-modal');
    fireEvent.click(within(dialog).getByRole('tab', { name: 'Master Cover Letter' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Generate draft' }));
    await waitFor(() =>
      expect(mocks.generateMasterCoverLetter).toHaveBeenCalledWith({
        notes: '',
        profileId: 'prof-1',
      }),
    );
    expect(await within(dialog).findByText('Draft built from master resume.')).toBeInTheDocument();
  });
});
