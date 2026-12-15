import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import axe from 'axe-core';
import { OnboardingModal } from './onboarding-modal';
import { SpotlightTour, TOUR_COMPLETED_KEY } from './spotlight-tour';
import { useAppStore } from '../store/app-store';

const mocks = vi.hoisted(() => ({
  getMe: vi.fn(),
  listProfiles: vi.fn(),
  completeOnboarding: vi.fn(),
  extractProfileFromResume: vi.fn(),
  updateMasterResume: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) { super(message); this.name = 'ApiError'; }
  },
  api: {
    getMe: (...args: unknown[]) => mocks.getMe(...args),
    listProfiles: (...args: unknown[]) => mocks.listProfiles(...args),
    completeOnboarding: (...args: unknown[]) => mocks.completeOnboarding(...args),
    extractProfileFromResume: (...args: unknown[]) => mocks.extractProfileFromResume(...args),
    updateMasterResume: (...args: unknown[]) => mocks.updateMasterResume(...args),
  },
}));

function renderModal(path = '/', withTour = false) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <OnboardingModal />
        {withTour && <SpotlightTour />}
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('OnboardingModal — 3-stage Welcome → Tour → Setup flow', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    useAppStore.setState({
      user: {
        id: 'u1', email: 'a@example.com', name: '', createdAt: '2026-12-01',
        onboardingComplete: false, missingProfileFields: ['name', 'locations', 'jobTypes'],
      },
      authChecked: true,
      tourOpen: false,
    });
    mocks.getMe.mockResolvedValue({
      id: 'u1', email: 'a@example.com', name: null, createdAt: '2026-12-01',
      onboardingComplete: false, missingProfileFields: ['name', 'locations', 'jobTypes'],
    });
    mocks.listProfiles.mockResolvedValue([
      {
        id: 'p1', userId: 'u1', name: 'Default', isActive: true,
        locations: [], remotePreference: null, jobTypes: [], industries: [], roles: [],
        salaryMin: null, minMatch: null, salaryMustBeDisclosed: false, allowAutoApplyUndisclosedSalary: false,
        experienceYears: null, blocklistedCompanies: [], blocklistedKeywords: [],
        hasMasterResume: false, masterResumeId: null, masterResumeVersion: null, masterResumeApproved: false,
        createdAt: null, updatedAt: null,
      },
    ]);
    mocks.completeOnboarding.mockResolvedValue({
      complete: true, missing: [], profile: { name: 'Ada', locations: ['Remote'], jobTypes: ['full-time'], timezone: 'UTC' },
    });
    mocks.updateMasterResume.mockResolvedValue({ id: 'res-1', version: 1 });
  });

  afterEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    useAppStore.setState({ user: null, authChecked: false, tourOpen: false });
  });

  it('lands on Warm Welcome first (not the form) with personalized greeting and value rows', async () => {
    mocks.getMe.mockResolvedValue({
      id: 'u1', email: 'ada@example.com', name: 'Ada', createdAt: '2026-12-01',
      onboardingComplete: false, missingProfileFields: ['locations', 'jobTypes'],
    });
    renderModal();
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Welcome, Ada!' })).toBeTruthy();
    expect(screen.getByText('Private on your computer')).toBeTruthy();
    expect(screen.getByText('Tailored resumes in minutes')).toBeTruthy();
    expect(screen.getByText('Built-in AI Career Assistant')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Take a quick tour' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Skip tour & set up now' })).toBeTruthy();
    expect(screen.getByRole('button', { name: "I'll explore on my own" })).toBeTruthy();
    // Profile form is NOT shown on Stage 1
    expect(screen.queryByLabelText('Preferred locations')).toBeNull();
  });

  it('Skip tour & set up now goes straight to Setup, toggles job-type pills, and saves without re-launching tour', async () => {
    renderModal();
    await screen.findByRole('dialog');
    expect(screen.getByRole('heading', { name: 'Welcome to CIOS' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Skip tour & set up now' }));
    expect(localStorage.getItem(TOUR_COMPLETED_KEY)).toBe('1');
    expect(screen.getByRole('heading', { name: 'Set up your first career profile' })).toBeTruthy();
    expect(screen.getByText('Fastest way: Import your resume')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Import resume' })).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Your name'), { target: { value: 'Ada' } });
    fireEvent.change(screen.getByLabelText('Profile name'), { target: { value: 'My Main Search' } });
    fireEvent.change(screen.getByLabelText('Preferred locations'), { target: { value: 'Remote, Sydney' } });

    const contractPill = screen.getByRole('button', { name: 'Contract' });
    expect(contractPill.getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(contractPill);
    expect(contractPill.getAttribute('aria-pressed')).toBe('true');

    fireEvent.click(screen.getByRole('button', { name: 'Finish setup' }));
    await waitFor(() => expect(mocks.completeOnboarding).toHaveBeenCalledWith(expect.objectContaining({
      name: 'Ada',
      profileName: 'My Main Search',
      locations: ['Remote', 'Sydney'],
      jobTypes: ['full-time', 'contract'],
    })));
    expect(useAppStore.getState().tourOpen).toBe(false);
  });

  it("I'll explore on my own dismisses onboarding for the session and marks tour completed", async () => {
    renderModal();
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByRole('button', { name: "I'll explore on my own" }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(sessionStorage.getItem('cios-onboarding-dismissed')).toBe('1');
    expect(localStorage.getItem(TOUR_COMPLETED_KEY)).toBe('1');
  });

  it('does not re-ask Your name when the account already has a name from sign-up', async () => {
    mocks.getMe.mockResolvedValue({
      id: 'u1', email: 'a@example.com', name: 'Ada', createdAt: '2026-12-01',
      onboardingComplete: false, missingProfileFields: ['locations', 'jobTypes'],
    });
    renderModal();
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByRole('button', { name: 'Skip tour & set up now' }));
    expect(screen.queryByLabelText('Your name')).toBeNull();
    fireEvent.change(screen.getByLabelText('Preferred locations'), { target: { value: 'Remote' } });
    fireEvent.click(screen.getByRole('button', { name: 'Finish setup' }));
    await waitFor(() => expect(mocks.completeOnboarding).toHaveBeenCalledWith(expect.objectContaining({
      name: 'Ada',
      locations: ['Remote'],
    })));
  });

  it('gracefully advances to Setup if SpotlightTour finds zero visible targets in a headless render', async () => {
    renderModal('/', true);
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByRole('button', { name: 'Take a quick tour' }));
    expect(await screen.findByRole('heading', { name: 'Set up your first career profile' })).toBeTruthy();
    expect(useAppStore.getState().tourOpen).toBe(false);
  });

  it('Skip for now inside Setup also dismisses onboarding for the session', async () => {
    renderModal();
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByRole('button', { name: 'Skip tour & set up now' }));
    fireEvent.click(screen.getByRole('button', { name: 'Skip for now' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(sessionStorage.getItem('cios-onboarding-dismissed')).toBe('1');
  });

  it('saves the imported resume as master and fills Your name and Profile name from it', async () => {
    mocks.extractProfileFromResume.mockResolvedValue({
      extracted: {
        fullName: 'Ada Lovelace',
        location: ['Berlin'],
        roles: ['Staff Engineer'],
        jobTypes: ['contract'],
        remotePreference: 'remote',
      },
      resumeContent: { fullName: 'Ada Lovelace', summary: 'Systems architect.' },
      mode: 'deterministic',
      fieldsFound: 5,
      missingFields: ['phone'],
    });
    renderModal();
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByRole('button', { name: 'Skip tour & set up now' }));
    fireEvent.click(screen.getByRole('button', { name: 'Import resume' }));
    const importDialog = await screen.findByTestId('resume-profile-import-modal');
    const fileInput = within(importDialog).getByLabelText('Choose resume file for profile extraction') as HTMLInputElement;
    fireEvent.change(fileInput, {
      target: { files: [new File(['%PDF-1.4'], 'ada-resume.pdf', { type: 'application/pdf' })] },
    });
    await within(importDialog).findByText('Review extracted fields');
    fireEvent.click(within(importDialog).getByRole('button', { name: 'Apply selected fields' }));

    await waitFor(() => expect((screen.getByLabelText('Profile name') as HTMLInputElement).value).toBe('Ada Lovelace'));
    expect((screen.getByLabelText('Your name') as HTMLInputElement).value).toBe('Ada Lovelace');
    fireEvent.click(screen.getByRole('button', { name: 'Finish setup' }));

    await waitFor(() => expect(mocks.completeOnboarding).toHaveBeenCalledWith(expect.objectContaining({
      name: 'Ada Lovelace',
      profileName: 'Ada Lovelace',
      locations: ['Berlin'],
      remotePreference: 'remote',
    })));
    await waitFor(() => expect(mocks.updateMasterResume.mock.calls[0]?.[0]).toEqual({
      fullName: 'Ada Lovelace',
      summary: 'Systems architect.',
    }));
  });

  it('passes WCAG 2.2 AA axe-core checks on both Welcome and Setup stages', async () => {
    renderModal();
    const welcomeDialog = await screen.findByRole('dialog');
    const welcomeAudit = await axe.run(welcomeDialog, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'] },
    });
    expect(welcomeAudit.violations).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: 'Skip tour & set up now' }));
    const setupDialog = screen.getByRole('dialog');
    const setupAudit = await axe.run(setupDialog, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'] },
    });
    expect(setupAudit.violations).toEqual([]);
  });
});
