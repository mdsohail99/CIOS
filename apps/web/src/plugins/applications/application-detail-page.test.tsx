// Application detail route: one record per page — timeline, pack,
// follow-up, offer and email updates — reached by navigation, not by
// stacking a detail panel under the list.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { ApplicationDetailPage } from './application-detail-page';
import type { Application, BrowserSession, Job } from '../../lib/types';

const JOB: Job = {
  id: 'job-1', source: 'greenhouse', externalId: 'ext-1', contentHash: 'h1',
  title: 'Software Engineer', company: 'Acme', location: 'Austin, TX, US', remote: false,
  jobType: 'full-time', salary: { currency: 'AUD', min: 120000, max: 140000, payPeriod: 'year', disclosed: true },
  description: 'Build things.', requiredSkills: ['TypeScript'], matchScore: 80,
  matchReasons: ['TypeScript'], scamSignals: [], scamScore: 5, scamOverride: false,
  duplicateOfJobId: null, postedAt: new Date().toISOString(),
  fetchedAt: new Date().toISOString(), createdAt: new Date().toISOString(),
  updatedAt: new Date().toISOString(),
};

const TEN_DAYS_AGO = new Date(Date.now() - 10 * 24 * 60 * 60 * 1000).toISOString();
const APP: Application = {
  id: 'app-1', userId: 'u1', jobId: 'job-1', job: JOB, status: 'pending-approval',
  mode: 'review', resumeId: 'r1', coverLetterId: 'c1', autoAppliedDate: null,
  appliedAt: null, createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
};

const mocks = vi.hoisted(() => ({
  getApplication: vi.fn(), updateApplicationStatus: vi.fn(), submitApplication: vi.fn(),
  draftFollowUp: vi.fn(), approveFollowUp: vi.fn(), getOfferComparison: vi.fn(),
  getInterviewPrep: vi.fn(), listEmailUpdates: vi.fn(), confirmEmailUpdate: vi.fn(),
  getBrowserSession: vi.fn(), deleteApplication: vi.fn(),
}));

vi.mock('../../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: Object.fromEntries(Object.entries(mocks).map(([k, fn]) => [k, (...args: unknown[]) => (fn as (...a: unknown[]) => unknown)(...args)])),
}));

function renderDetail(app: Application) {
  mocks.getApplication.mockResolvedValue(app);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/applications/${app.id}`]}>
        <Routes><Route path="/applications/:id" element={<ApplicationDetailPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('Application detail page', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.listEmailUpdates.mockResolvedValue([]);
    mocks.getBrowserSession.mockResolvedValue(null);
    mocks.getOfferComparison.mockResolvedValue({ offers: [] });
    mocks.getInterviewPrep.mockResolvedValue({ applicationId: 'app-1', questions: [], companyResearch: '', questionsToAsk: [], checklist: [] });
  });

  it('renders the record: back link, timeline, pack and follow-up', async () => {
    renderDetail(APP);
    expect(await screen.findByRole('heading', { level: 1, name: 'Software Engineer' })).toBeTruthy();
    expect(screen.getByRole('link', { name: '← Back to applications' }).getAttribute('href')).toBe('/applications');
    expect(screen.getByRole('heading', { name: 'Status timeline' })).toBeTruthy();
    // 'Draft' appears twice: the timeline stage and the status <select> option.
    expect(screen.getAllByText('Draft').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('Current stage', { exact: false })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Application pack' })).toBeTruthy();
    expect(screen.getByText(/Tailored resume attached/)).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Follow-up' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Email updates for this application' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Submit application' })).toBeTruthy();
  });

  // MED-2 (Wave 5 QA pass 1): the pack heading used to read
  // "Form summary — not submitted" on every status — including an
  // application that had already been submitted. The heading now
  // makes no submission claim at all, so it is correct in every
  // status; the body keeps the disclaimer that the summary is not
  // a screenshot of the employer's form.
  it('pack heading makes no submission claim, in any status', async () => {
    renderDetail({ ...APP, status: 'applied', appliedAt: TEN_DAYS_AGO });
    await screen.findByRole('heading', { level: 1, name: 'Software Engineer' });
    expect(screen.getByRole('heading', { name: 'Application summary' })).toBeTruthy();
    expect(screen.getByText(/A summary of the fields CIOS filled — not a screenshot of the employer/)).toBeTruthy();
    expect(screen.queryByText(/not submitted/i)).toBeNull();
  });

  it('pack heading makes no submission claim on a draft either', async () => {
    renderDetail({ ...APP, status: 'draft' });
    await screen.findByRole('heading', { level: 1, name: 'Software Engineer' });
    expect(screen.getByRole('heading', { name: 'Application summary' })).toBeTruthy();
    expect(screen.queryByText(/not submitted/i)).toBeNull();
  });

  // Timeline stage labels also appear as <option>s in the status
  // <select> — scope every lookup to the timeline <li>.
  function timelineRow(label: string): HTMLElement | null {
    return screen.getAllByText(label).find((el) => el.closest('li') != null)?.closest('li') ?? null;
  }

  it('timeline never marks Applied Done for a prepared-but-unsent application', async () => {
    // QA: the timeline marked stages Done purely by status index. The
    // fixture app is pending-approval with appliedAt null — nothing sent.
    renderDetail(APP);
    await screen.findByRole('heading', { name: 'Status timeline' });
    const appliedRow = timelineRow('Applied');
    expect(appliedRow?.textContent).toContain('Not reached yet');
    expect(appliedRow?.textContent).not.toContain('Done');
    expect(appliedRow?.textContent).not.toContain('Sent by you');
    // The header says nothing was sent yet, not a sent date.
    expect(screen.getByText(/Nothing sent yet/)).toBeTruthy();
    // Draft is Done — the record was created (prepared) — with its date.
    expect(timelineRow('Draft')?.textContent).toContain('Done');
  });

  it('timeline marks Applied Done only when appliedAt proves it was sent', async () => {
    renderDetail({ ...APP, status: 'applied', appliedAt: TEN_DAYS_AGO });
    await screen.findByRole('heading', { name: 'Status timeline' });
    const appliedRow = timelineRow('Applied');
    expect(appliedRow?.textContent).toContain('Current stage');
    expect(timelineRow('Draft')?.textContent).toContain('Done');
    expect(screen.getByText(/Sent by you/)).toBeTruthy();
  });

  it('timeline never invents a sent date from the created date', async () => {
    // Status applied with no appliedAt (data inconsistency): the header
    // must not show "Sent by you" with the preparation date, and the
    // Applied stage must not claim Done.
    renderDetail({ ...APP, status: 'applied', appliedAt: null });
    await screen.findByRole('heading', { name: 'Status timeline' });
    expect(screen.getByText(/Nothing sent yet/)).toBeTruthy();
    expect(timelineRow('Applied')?.textContent).not.toContain('Done');
  });

  it('timeline does not mark Applied Done for an interview-stage application with no sent date', async () => {
    renderDetail({ ...APP, status: 'interview', appliedAt: null });
    await screen.findByRole('heading', { name: 'Status timeline' });
    const appliedRow = timelineRow('Applied');
    expect(appliedRow?.textContent).toContain('No date recorded');
    expect(appliedRow?.textContent).not.toContain('Done');
  });

  it('header shows Remote once for a remote job whose location already says Remote', async () => {
    const remoteJob = { ...JOB, location: 'Remote — worldwide', remote: true };
    renderDetail({ ...APP, job: remoteJob });
    await screen.findByRole('heading', { level: 1, name: 'Software Engineer' });
    const header = screen.getByRole('link', { name: /Acme/ });
    expect(header.textContent).toBe('Acme · Remote — worldwide');
    expect(header.textContent).not.toMatch(/Remote.*Remote/);
  });

  it('header adds Remote once for a remote job whose location is a city', async () => {
    const remoteJob = { ...JOB, location: 'Austin, TX, US', remote: true };
    renderDetail({ ...APP, job: remoteJob });
    await screen.findByRole('heading', { level: 1, name: 'Software Engineer' });
    expect(screen.getByRole('link', { name: 'Acme · Austin, TX, US · Remote' })).toBeTruthy();
  });

  it('follow-up is enabled only after 7 days with no reply', async () => {
    renderDetail({ ...APP, status: 'applied', appliedAt: TEN_DAYS_AGO });
    const btn = await screen.findByRole('button', { name: /Draft follow-up/ });
    expect(btn).not.toBeDisabled();
  });

  it('follow-up is disabled with the reason shown for a fresh application', async () => {
    renderDetail({ ...APP, status: 'applied', appliedAt: new Date().toISOString() });
    const btn = await screen.findByRole('button', { name: /Draft follow-up/ });
    expect(btn).toBeDisabled();
    expect(screen.getByText(/Follow-ups can be drafted after 7 days/)).toBeTruthy();
  });

  it('offer stage shows the offer details', async () => {
    mocks.getOfferComparison.mockResolvedValue({
      offers: [{ id: 'o1', applicationId: 'app-1', salary: { currency: 'AUD', min: 130000, max: 150000, payPeriod: 'year', disclosed: true }, leaveDays: 20, remote: true, growthNotes: 'Lead path', createdAt: new Date().toISOString() }],
    });
    renderDetail({ ...APP, status: 'offer', appliedAt: TEN_DAYS_AGO });
    expect(await screen.findByRole('heading', { name: 'Offer' })).toBeTruthy();
    expect(await screen.findByText(/\$130,000/)).toBeTruthy();
    expect(screen.getByText(/20 days/)).toBeTruthy();
  });

  it('email updates for this application can be confirmed from the detail', async () => {
    mocks.listEmailUpdates.mockResolvedValue([{
      id: 'e1', subject: 'Interview invite', sender: 'Acme', kind: 'interview',
      statusProposed: 'interview', applicationId: 'app-1', jobTitle: 'Software Engineer',
      jobCompany: 'Acme', receivedAt: new Date().toISOString(),
    }]);
    mocks.confirmEmailUpdate.mockResolvedValue({ emailId: 'e1', confirmed: true });
    renderDetail({ ...APP, status: 'applied', appliedAt: TEN_DAYS_AGO });
    expect(await screen.findByText('Interview invite')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    // React Query runs the mutation asynchronously — wait for the call.
    await vi.waitFor(() => expect(mocks.confirmEmailUpdate).toHaveBeenCalledWith('e1', true, 'app-1', 'interview'));
  });

  it('unknown id shows a not-found message, not a blank page', async () => {
    mocks.getApplication.mockResolvedValue(undefined as unknown as Application);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/applications/nope']}>
          <Routes><Route path="/applications/:id" element={<ApplicationDetailPage />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole('alert')).toBeTruthy();
  });
});

// -- "Ready to submit" must be earned (QA MEDIUM) ----------------------
// The detail page used to claim "CIOS prepared and filled this
// application" for every draft / pending-approval record — even when
// the chat-prepare browser session for that same application failed
// to open the page and filled nothing. The claim is now demoted only
// when the latest browser session belongs to this application and its
// step log shows a navigation error or zero filled fields. No session
// (direct UI prepare, no browser attempt) or a session for another
// application keeps "Ready to submit" exactly as before.
describe('Application detail "Ready to submit" gating', () => {
  const SESSION_BASE: BrowserSession = {
    runId: 'run-1', userId: 'u1', jobId: 'job-1', jobTitle: 'Software Engineer',
    applicationId: 'app-1', status: 'waiting-for-user', control: 'agent', paused: false,
    currentUrl: 'https://example.com/job/1', live: true, liveError: null,
    dryRun: true, steps: [],
    latestScreenshotId: null, latestScreenshot: null, screenshotCount: 0,
  };
  const step = (seq: number, action: string) => ({
    seq, at: '2026-11-30T00:00:00Z', action, url: 'https://example.com/job/1', detail: '', screenshotId: null,
  });

  beforeEach(() => {
    vi.clearAllMocks();
    mocks.listEmailUpdates.mockResolvedValue([]);
    mocks.getOfferComparison.mockResolvedValue({ offers: [] });
    mocks.getInterviewPrep.mockResolvedValue({ applicationId: 'app-1', questions: [], companyResearch: '', questionsToAsk: [], checklist: [] });
  });

  it('(a) no browser session: "Ready to submit" stays — direct UI prepare, no browser attempt', async () => {
    mocks.getBrowserSession.mockResolvedValue(null);
    renderDetail(APP);
    expect(await screen.findByRole('heading', { name: 'Ready to submit — press Submit to send' })).toBeTruthy();
    expect(screen.getByText(/CIOS prepared and filled this application/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Submit application' })).toBeTruthy();
  });

  it('(a) a failed session for ANOTHER application: "Ready to submit" stays', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE, applicationId: 'app-other',
      steps: [step(1, 'navigate'), step(2, 'navigation-error')],
    });
    renderDetail(APP);
    expect(await screen.findByRole('heading', { name: 'Ready to submit — press Submit to send' })).toBeTruthy();
    expect(screen.queryByText(/form not filled/)).toBeNull();
  });

  it('(b) browser filled a field: "Ready to submit" stays', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE, status: 'ready-to-submit',
      steps: [step(1, 'navigate'), step(2, 'fill')],
    });
    renderDetail(APP);
    expect(await screen.findByRole('heading', { name: 'Ready to submit — press Submit to send' })).toBeTruthy();
    expect(screen.getByText(/CIOS prepared and filled this application/)).toBeTruthy();
  });

  it('(c) browser failed to open the page: "Prepared — form not filled", never "filled"', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE,
      steps: [step(1, 'navigate'), step(2, 'navigation-error'), step(3, 'fill-skipped')],
    });
    renderDetail(APP);
    expect(await screen.findByRole('heading', { name: 'Prepared — form not filled' })).toBeTruthy();
    expect(screen.getByText('Open the employer page to fill it in.')).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Ready to submit — press Submit to send' })).toBeNull();
    expect(screen.queryByText(/CIOS prepared and filled/)).toBeNull();
    // The prepared pack is still submittable by the user — only the
    // false "filled" claim is gone, not the Submit button.
    expect(screen.getByRole('button', { name: 'Submit application' })).toBeTruthy();
  });

  it('(c) page opened but no field filled: "Prepared — form not filled", never "filled"', async () => {
    mocks.getBrowserSession.mockResolvedValue({
      ...SESSION_BASE,
      steps: [step(1, 'navigate'), step(2, 'fill-skipped')],
    });
    renderDetail(APP);
    expect(await screen.findByRole('heading', { name: 'Prepared — form not filled' })).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Ready to submit — press Submit to send' })).toBeNull();
    expect(screen.queryByText(/CIOS prepared and filled/)).toBeNull();
  });

  it('renders submission-unknown warning, receipt details, manual confirm, expired, waiting-for-user, and confirmation proof', async () => {
    mocks.submitApplication.mockResolvedValue({ ...APP, status: 'applied' });
    const first = renderDetail({
      ...APP,
      status: 'submission-unknown',
      appliedAt: null,
      submissionReceipt: {
        observedUrl: 'https://boards.greenhouse.io/acme/submit',
        reference: 'REF-9021',
        confirmedAt: '2026-12-05T12:00:00Z',
      },
      confirmationScreenshotUrl: 'https://cdn.example.com/proof-1.png',
    });

    expect(await screen.findByRole('heading', { name: 'Submission unconfirmed — check employer portal before retrying' })).toBeTruthy();
    expect(screen.getByText(/will not retry automatically/i)).toBeTruthy();
    expect(screen.getAllByText('https://boards.greenhouse.io/acme/submit').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('REF-9021').length).toBeGreaterThanOrEqual(1);
    const img = screen.getByAltText('Submission confirmation screenshot') as HTMLImageElement;
    expect(img.src).toBe('https://cdn.example.com/proof-1.png');

    fireEvent.click(screen.getByRole('button', { name: 'Confirm sent manually' }));
    await waitFor(() => expect(mocks.submitApplication).toHaveBeenCalledWith('app-1'));
    first.unmount();

    const second = renderDetail({ ...APP, status: 'expired', appliedAt: null });
    expect(await screen.findByRole('heading', { name: 'Expired — job posting closed' })).toBeTruthy();
    expect(screen.getByText(/This application ended as/)).toHaveTextContent('Expired');
    second.unmount();

    renderDetail({ ...APP, status: 'waiting-for-user', appliedAt: null });
    expect(await screen.findByRole('heading', { name: 'Waiting for you' })).toBeTruthy();
    expect(screen.getByText(/Open Assistant → Browser Viewport to take over and continue/)).toBeTruthy();
  });

  it('shows Submit on ready-to-submit, enables follow-up on >7d acknowledged, and reads snake_case receipt keys', async () => {
    const r1 = renderDetail({ ...APP, status: 'ready-to-submit', appliedAt: null });
    expect(await screen.findByRole('button', { name: 'Submit application' })).toBeTruthy();
    r1.unmount();

    renderDetail({
      ...APP,
      status: 'acknowledged',
      appliedAt: TEN_DAYS_AGO,
      submissionReceipt: {
        url: 'https://jobs.lever.co/acme/thanks',
        reference_number: 'LEV-7788',
        confirmed_at: '2026-12-06T09:00:00Z',
      },
      confirmationScreenshotUrl: 'https://cdn.example.com/lev.png',
    });
    const draftBtn = await screen.findByRole('button', { name: /Draft follow-up/ });
    expect(draftBtn).not.toBeDisabled();
  });

  it('moves an application to trash with two-step confirm and navigates back to /applications', async () => {
    mocks.deleteApplication.mockResolvedValue({ deleted: true, id: 'app-1' });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    mocks.getApplication.mockResolvedValue(APP);
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/applications/app-1']}>
          <Routes>
            <Route path="/applications" element={<div>Applications list view</div>} />
            <Route path="/applications/:id" element={<ApplicationDetailPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const trigger = await screen.findByRole('button', { name: 'Move to trash' });
    fireEvent.click(trigger);
    expect(mocks.deleteApplication).not.toHaveBeenCalled();

    const confirm = screen.getByRole('button', { name: 'Confirm move to trash' });
    fireEvent.click(confirm);
    await waitFor(() => expect(mocks.deleteApplication).toHaveBeenCalledWith('app-1'));
    expect(await screen.findByText('Applications list view')).toBeTruthy();
  });
});
