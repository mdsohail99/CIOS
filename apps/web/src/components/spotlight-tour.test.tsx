import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import axe from 'axe-core';
import { SpotlightTour, TOUR_COMPLETED_KEY } from './spotlight-tour';
import { UserGuideDrawer } from './user-guide-drawer';
import { OnboardingModal } from './onboarding-modal';
import { useAppStore } from '../store/app-store';

const apiMocks = vi.hoisted(() => ({
  getMe: vi.fn(),
  listProfiles: vi.fn(),
  completeOnboarding: vi.fn(),
  extractProfileFromResume: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public status?: number) {
      super(message);
      this.name = 'ApiError';
    }
  },
  api: {
    getMe: (...args: unknown[]) => apiMocks.getMe(...args),
    listProfiles: (...args: unknown[]) => apiMocks.listProfiles(...args),
    completeOnboarding: (...args: unknown[]) => apiMocks.completeOnboarding(...args),
    extractProfileFromResume: (...args: unknown[]) => apiMocks.extractProfileFromResume(...args),
  },
}));

function mockRect(el: HTMLElement, rect: Partial<DOMRect>) {
  const left = rect.left ?? 0;
  const top = rect.top ?? 0;
  const width = rect.width ?? 0;
  const height = rect.height ?? 0;
  const fullRect: DOMRect = {
    x: left,
    y: top,
    left,
    top,
    width,
    height,
    right: left + width,
    bottom: top + height,
    toJSON: () => ({}),
  };
  vi.spyOn(el, 'getBoundingClientRect').mockReturnValue(fullRect);
  return el;
}

function mountAllTargets(rects?: Partial<Record<string, Partial<DOMRect>>>) {
  const defaults: Record<string, Partial<DOMRect>> = {
    'sidebar-nav': { left: 12, top: 60, width: 190, height: 320 },
    'quick-search': { left: 240, top: 8, width: 340, height: 36 },
    'assistant-trigger': { left: 1120, top: 8, width: 120, height: 36 },
    'profile-switcher': { left: 12, top: 620, width: 190, height: 72 },
    'nav-settings': { left: 12, top: 340, width: 190, height: 36 },
    'help-trigger': { left: 1070, top: 8, width: 36, height: 36 },
  };
  const merged = { ...defaults, ...(rects ?? {}) };
  const created: HTMLElement[] = [];
  for (const [target, rect] of Object.entries(merged)) {
    if (!rect) continue;
    const el = document.createElement('div');
    el.setAttribute('data-tour', target);
    el.scrollIntoView = vi.fn();
    mockRect(el, rect);
    document.body.appendChild(el);
    created.push(el);
  }
  return created;
}

describe('SpotlightTour — Interactive Coachmarks', () => {
  let mountedTargets: HTMLElement[] = [];

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    document.documentElement.dir = 'ltr';
    Object.defineProperty(window, 'innerWidth', { value: 1440, configurable: true });
    Object.defineProperty(window, 'innerHeight', { value: 900, configurable: true });
    useAppStore.setState({ tourOpen: false, user: null, authChecked: false });
  });

  afterEach(() => {
    for (const el of mountedTargets) {
      el.remove();
    }
    mountedTargets = [];
    document.documentElement.dir = 'ltr';
    localStorage.clear();
    sessionStorage.clear();
    useAppStore.setState({ tourOpen: false, user: null, authChecked: false });
  });

  it('navigates step-by-step with Next, Back, progress dots, and Finish, marking tour completed', () => {
    mountedTargets = mountAllTargets();
    useAppStore.setState({ tourOpen: true });

    render(<SpotlightTour />);

    const dialog = screen.getByRole('dialog');
    expect(dialog.getAttribute('aria-modal')).toBe('true');
    expect(screen.getByText('Step 1 of 6')).toBeTruthy();
    expect(screen.getByText('Your Career Workspace')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Back' })).toBeNull();

    // True spotlight SVG mask & accent highlight ring exist
    expect(document.querySelector('svg mask rect[fill="black"]')).not.toBeNull();
    expect(screen.getByTestId('spotlight-ring')).toBeTruthy();

    // Step 1 -> Step 2
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(screen.getByText('Step 2 of 6')).toBeTruthy();
    expect(screen.getByText('Search Anything (Ctrl+K)')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Back' })).toBeTruthy();

    // Step 2 -> Step 1 via Back
    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    expect(screen.getByText('Step 1 of 6')).toBeTruthy();

    // Jump via clickable progress dot to Step 4
    fireEvent.click(screen.getByRole('button', { name: 'Go to step 4 of 6' }));
    expect(screen.getByText('Step 4 of 6')).toBeTruthy();
    expect(screen.getByText('Career Profiles (+ New)')).toBeTruthy();

    // Advance to Step 5 and Step 6 (Finish)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(screen.getByText('Connect AI & Phone Access')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(screen.getByText('Step 6 of 6')).toBeTruthy();
    expect(screen.getByText('Help Guide & Replay')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Next' })).toBeNull();

    // Finish closes the tour and sets localStorage
    fireEvent.click(screen.getByRole('button', { name: 'Finish' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(useAppStore.getState().tourOpen).toBe(false);
    expect(localStorage.getItem(TOUR_COMPLETED_KEY)).toBe('1');
  });

  it('supports keyboard navigation (ArrowRight, ArrowLeft, Escape) and persists completion on Skip / Escape', () => {
    mountedTargets = mountAllTargets();
    useAppStore.setState({ tourOpen: true });

    render(<SpotlightTour />);
    expect(screen.getByText('Step 1 of 6')).toBeTruthy();

    fireEvent.keyDown(document, { key: 'ArrowRight' });
    expect(screen.getByText('Step 2 of 6')).toBeTruthy();

    fireEvent.keyDown(document, { key: 'ArrowLeft' });
    expect(screen.getByText('Step 1 of 6')).toBeTruthy();

    // Escape closes and persists cios-tour-completed
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(localStorage.getItem(TOUR_COMPLETED_KEY)).toBe('1');

    // Reopen and verify Skip tour button also closes and persists
    localStorage.clear();
    act(() => {
      useAppStore.getState().startTour();
    });
    expect(screen.getByRole('dialog')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Skip tour' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(localStorage.getItem(TOUR_COMPLETED_KEY)).toBe('1');
  });

  it('automatically skips missing, hidden, or zero-size targets (e.g. desktop sidebar on 390px mobile)', () => {
    Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true });
    Object.defineProperty(window, 'innerHeight', { value: 844, configurable: true });

    // Desktop sidebar targets have 0x0 size; only mobile assistant-trigger is visible
    mountedTargets = mountAllTargets({
      'sidebar-nav': { left: 0, top: 0, width: 0, height: 0 },
      'quick-search': { left: 0, top: 0, width: 0, height: 0 },
      'assistant-trigger': { left: 330, top: 8, width: 44, height: 44 },
      'profile-switcher': undefined,
      'nav-settings': { left: 0, top: 0, width: 0, height: 0 },
      'help-trigger': undefined,
    });

    useAppStore.setState({ tourOpen: true });
    render(<SpotlightTour />);

    expect(screen.getByText('Step 1 of 1')).toBeTruthy();
    expect(screen.getByText('Your AI Career Assistant')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Finish' })).toBeTruthy();

    // Popover stays clamped inside 390px viewport
    const dialog = screen.getByRole('dialog');
    const left = Number.parseFloat(dialog.style.left);
    expect(left).toBeGreaterThanOrEqual(12);
    expect(left).toBeLessThan(390);
  });

  it('replays from Step 1 when clicking Take interactive tour in UserGuideDrawer even after completion', () => {
    mountedTargets = mountAllTargets();
    localStorage.setItem(TOUR_COMPLETED_KEY, '1');

    const onClose = vi.fn();
    render(
      <>
        <UserGuideDrawer open={true} onClose={onClose} onStartTour={() => useAppStore.getState().startTour()} />
        <SpotlightTour />
      </>,
    );

    const replayBtn = screen.getByRole('button', { name: 'Take interactive tour' });
    fireEvent.click(replayBtn);

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(useAppStore.getState().tourOpen).toBe(true);
    expect(screen.getByText('Step 1 of 6')).toBeTruthy();
    expect(screen.getByText('Your Career Workspace')).toBeTruthy();
  });

  it('flips popover placement cleanly in RTL Arabic while keeping it within viewport bounds', () => {
    document.documentElement.dir = 'rtl';
    mountedTargets = mountAllTargets({
      // In RTL, sidebar sits on the right side of the 1440px viewport
      'sidebar-nav': { left: 1230, top: 60, width: 198, height: 320 },
    });
    useAppStore.setState({ tourOpen: true });

    render(<SpotlightTour />);
    const dialog = screen.getByRole('dialog');
    const left = Number.parseFloat(dialog.style.left);
    // Placed to the left of the RTL sidebar (left < 1230) and inside viewport (>= 12)
    expect(left).toBeGreaterThanOrEqual(12);
    expect(left).toBeLessThan(1230);
  });

  it('runs the full Welcome -> SpotlightTour -> Setup sequence and does not reopen Setup when replaying from UserGuideDrawer', async () => {
    mountedTargets = mountAllTargets();
    useAppStore.setState({
      user: {
        id: 'u1', email: 'ada@example.com', name: 'Ada', createdAt: '2026-12-01',
        onboardingComplete: false, missingProfileFields: ['locations', 'jobTypes'],
      },
      authChecked: true,
      tourOpen: false,
    });
    apiMocks.getMe.mockResolvedValue({
      id: 'u1', email: 'ada@example.com', name: 'Ada', createdAt: '2026-12-01',
      onboardingComplete: false, missingProfileFields: ['locations', 'jobTypes'],
    });
    apiMocks.listProfiles.mockResolvedValue([]);
    apiMocks.completeOnboarding.mockResolvedValue({
      complete: true,
      missing: [],
      profile: { name: 'Ada', locations: ['Remote'], jobTypes: ['full-time'], timezone: 'UTC' },
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const onGuideClose = vi.fn();
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <OnboardingModal />
          <SpotlightTour />
          <UserGuideDrawer
            open={true}
            onClose={onGuideClose}
            onStartTour={() => useAppStore.getState().startTour()}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // Stage 1: Welcome modal appears first (NOT the Setup form)
    expect(await screen.findByRole('heading', { name: 'Welcome, Ada!' })).toBeTruthy();
    expect(screen.queryByLabelText('Preferred locations')).toBeNull();

    // Stage 1 -> Stage 2: Click "Take a quick tour" hides Welcome and launches SpotlightTour (Step 1 of 6)
    fireEvent.click(screen.getByRole('button', { name: 'Take a quick tour' }));
    expect(useAppStore.getState().tourOpen).toBe(true);
    expect(screen.queryByRole('heading', { name: 'Welcome, Ada!' })).toBeNull();
    expect(screen.getByText('Step 1 of 6')).toBeTruthy();

    // Completing SpotlightTour via Step 6 -> Finish transitions seamlessly into Stage 3 (Setup)
    fireEvent.click(screen.getByRole('button', { name: 'Go to step 6 of 6' }));
    fireEvent.click(screen.getByRole('button', { name: 'Finish' }));
    expect(useAppStore.getState().tourOpen).toBe(false);
    expect(await screen.findByRole('heading', { name: 'Set up your first career profile' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Import resume' })).toBeTruthy();

    // Replay tour inside Setup hides Setup and returns cleanly to Setup on Skip tour
    fireEvent.click(screen.getByRole('button', { name: 'Replay tour' }));
    expect(screen.getByText('Step 1 of 6')).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Set up your first career profile' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Skip tour' }));
    expect(await screen.findByRole('heading', { name: 'Set up your first career profile' })).toBeTruthy();

    // Complete Setup — saves cleanly without re-launching the tour
    fireEvent.change(screen.getByLabelText('Preferred locations'), { target: { value: 'Remote' } });
    fireEvent.click(screen.getByRole('button', { name: 'Finish setup' }));
    await waitFor(() => expect(apiMocks.completeOnboarding).toHaveBeenCalledTimes(1));
    expect(useAppStore.getState().tourOpen).toBe(false);
    expect(screen.queryByRole('heading', { name: 'Set up your first career profile' })).toBeNull();

    // Replaying tour later from UserGuideDrawer stays purely in the tour and NEVER reopens Setup
    apiMocks.getMe.mockResolvedValue({
      id: 'u1', email: 'ada@example.com', name: 'Ada', createdAt: '2026-12-01',
      onboardingComplete: true, missingProfileFields: [],
    });
    fireEvent.click(screen.getByRole('button', { name: 'Take interactive tour' }));
    expect(screen.getByText('Step 1 of 6')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Skip tour' }));
    expect(useAppStore.getState().tourOpen).toBe(false);
    expect(screen.queryByRole('heading', { name: 'Set up your first career profile' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Welcome, Ada!' })).toBeNull();
  });

  it('passes WCAG 2.2 AA axe-core checks while open', async () => {
    mountedTargets = mountAllTargets();
    useAppStore.setState({ tourOpen: true });

    render(<SpotlightTour />);
    const root = screen.getByTestId('spotlight-tour-root');
    const results = await axe.run(root, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'] },
    });
    expect(results.violations).toEqual([]);
  });
});
