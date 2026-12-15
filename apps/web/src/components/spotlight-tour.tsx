import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { useAppStore } from '../store/app-store';
import { UiIcon } from './icons/ui-icon';

export const TOUR_COMPLETED_KEY = 'cios-tour-completed';

export type TourPlacement = 'auto' | 'end' | 'bottom' | 'top' | 'start';

export interface TourStep {
  id: string;
  target: string;
  titleKey: string;
  descriptionKey: string;
  placement: TourPlacement;
}

export const TOUR_STEPS: readonly TourStep[] = [
  {
    id: 'sidebar-nav',
    target: 'sidebar-nav',
    titleKey: 'tour.steps.sidebarNav.title',
    descriptionKey: 'tour.steps.sidebarNav.description',
    placement: 'end',
  },
  {
    id: 'quick-search',
    target: 'quick-search',
    titleKey: 'tour.steps.quickSearch.title',
    descriptionKey: 'tour.steps.quickSearch.description',
    placement: 'bottom',
  },
  {
    id: 'assistant-trigger',
    target: 'assistant-trigger',
    titleKey: 'tour.steps.assistantTrigger.title',
    descriptionKey: 'tour.steps.assistantTrigger.description',
    placement: 'bottom',
  },
  {
    id: 'profile-switcher',
    target: 'profile-switcher',
    titleKey: 'tour.steps.profileSwitcher.title',
    descriptionKey: 'tour.steps.profileSwitcher.description',
    placement: 'end',
  },
  {
    id: 'nav-settings',
    target: 'nav-settings',
    titleKey: 'tour.steps.navSettings.title',
    descriptionKey: 'tour.steps.navSettings.description',
    placement: 'end',
  },
  {
    id: 'help-trigger',
    target: 'help-trigger',
    titleKey: 'tour.steps.helpTrigger.title',
    descriptionKey: 'tour.steps.helpTrigger.description',
    placement: 'bottom',
  },
] as const;

interface CutoutRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

interface ViewportSize {
  width: number;
  height: number;
}

interface PopoverCoords {
  top: number;
  left: number;
}

const SPOTLIGHT_PADDING = 6;
const SPOTLIGHT_RADIUS = 12;
const VIEWPORT_MARGIN = 12;
const POPOVER_GAP = 14;
const DEFAULT_CARD_WIDTH = 368;
const DEFAULT_CARD_HEIGHT = 236;

function clamp(value: number, min: number, max: number): number {
  if (max < min) return min;
  return Math.min(Math.max(value, min), max);
}

function getViewportSize(): ViewportSize {
  if (typeof window === 'undefined') return { width: 1280, height: 800 };
  return {
    width: window.innerWidth || document.documentElement.clientWidth || 1280,
    height: window.innerHeight || document.documentElement.clientHeight || 800,
  };
}

function isRtlDocument(): boolean {
  if (typeof document === 'undefined') return false;
  return document.documentElement.dir === 'rtl' || document.dir === 'rtl';
}

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

export function markTourCompleted(): void {
  try {
    localStorage.setItem(TOUR_COMPLETED_KEY, '1');
  } catch {
    /* storage unavailable */
  }
}

export function isTourCompleted(): boolean {
  try {
    return localStorage.getItem(TOUR_COMPLETED_KEY) === '1';
  } catch {
    return false;
  }
}

function findVisibleTarget(target: string): HTMLElement | null {
  if (typeof document === 'undefined') return null;
  const candidates = document.querySelectorAll<HTMLElement>(`[data-tour="${target}"]`);
  for (const el of Array.from(candidates)) {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      continue;
    }
    const rect = el.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      return el;
    }
  }
  return null;
}

function getVisibleSteps(): TourStep[] {
  return TOUR_STEPS.filter((step) => findVisibleTarget(step.target) !== null);
}

function measureCutout(el: HTMLElement, viewport: ViewportSize): CutoutRect {
  const rect = el.getBoundingClientRect();
  const x = Math.max(4, rect.left - SPOTLIGHT_PADDING);
  const y = Math.max(4, rect.top - SPOTLIGHT_PADDING);
  const right = Math.min(viewport.width - 4, rect.right + SPOTLIGHT_PADDING);
  const bottom = Math.min(viewport.height - 4, rect.bottom + SPOTLIGHT_PADDING);
  return {
    x,
    y,
    width: Math.max(0, right - x),
    height: Math.max(0, bottom - y),
  };
}

type PhysicalSide = 'right' | 'left' | 'bottom' | 'top';

function computePopoverPosition(
  cutout: CutoutRect,
  cardWidth: number,
  cardHeight: number,
  viewport: ViewportSize,
  placement: TourPlacement,
  rtl: boolean,
): PopoverCoords {
  const maxLeft = Math.max(VIEWPORT_MARGIN, viewport.width - cardWidth - VIEWPORT_MARGIN);
  const maxTop = Math.max(VIEWPORT_MARGIN, viewport.height - cardHeight - VIEWPORT_MARGIN);

  const primary: PhysicalSide =
    placement === 'end'
      ? (rtl ? 'left' : 'right')
      : placement === 'start'
        ? (rtl ? 'right' : 'left')
        : placement === 'top'
          ? 'top'
          : 'bottom';

  const order: PhysicalSide[] =
    primary === 'right'
      ? ['right', 'left', 'bottom', 'top']
      : primary === 'left'
        ? ['left', 'right', 'bottom', 'top']
        : primary === 'top'
          ? ['top', 'bottom', rtl ? 'left' : 'right', rtl ? 'right' : 'left']
          : ['bottom', 'top', rtl ? 'left' : 'right', rtl ? 'right' : 'left'];

  const horizontalForVertical = rtl
    ? cutout.x + cutout.width - cardWidth
    : cutout.x;

  for (const side of order) {
    if (side === 'right') {
      const left = cutout.x + cutout.width + POPOVER_GAP;
      if (left + cardWidth <= viewport.width - VIEWPORT_MARGIN) {
        return {
          left,
          top: clamp(cutout.y, VIEWPORT_MARGIN, maxTop),
        };
      }
    } else if (side === 'left') {
      const left = cutout.x - POPOVER_GAP - cardWidth;
      if (left >= VIEWPORT_MARGIN) {
        return {
          left,
          top: clamp(cutout.y, VIEWPORT_MARGIN, maxTop),
        };
      }
    } else if (side === 'bottom') {
      const top = cutout.y + cutout.height + POPOVER_GAP;
      if (top + cardHeight <= viewport.height - VIEWPORT_MARGIN) {
        return {
          top,
          left: clamp(horizontalForVertical, VIEWPORT_MARGIN, maxLeft),
        };
      }
    } else if (side === 'top') {
      const top = cutout.y - POPOVER_GAP - cardHeight;
      if (top >= VIEWPORT_MARGIN) {
        return {
          top,
          left: clamp(horizontalForVertical, VIEWPORT_MARGIN, maxLeft),
        };
      }
    }
  }

  // Fallback for tight viewports: pick the vertical edge with more room, always clamped inside viewport.
  const spaceBelow = viewport.height - (cutout.y + cutout.height);
  const spaceAbove = cutout.y;
  const fallbackTop = spaceBelow >= spaceAbove
    ? cutout.y + cutout.height + POPOVER_GAP
    : cutout.y - POPOVER_GAP - cardHeight;

  return {
    top: clamp(fallbackTop, VIEWPORT_MARGIN, maxTop),
    left: clamp(horizontalForVertical, VIEWPORT_MARGIN, maxLeft),
  };
}

interface OverlayMeasurement {
  steps: TourStep[];
  cutout: CutoutRect | null;
  viewport: ViewportSize;
  cardWidth: number;
  cardHeight: number;
}

function SpotlightTourOverlay({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const rawId = useId().replace(/:/g, '');
  const maskId = `cios-spotlight-mask-${rawId}`;
  const titleId = `cios-tour-title-${rawId}`;
  const descId = `cios-tour-desc-${rawId}`;

  const [stepIndex, setStepIndex] = useState(0);
  const [reducedMotion, setReducedMotion] = useState<boolean>(prefersReducedMotion);
  const [measurement, setMeasurement] = useState<OverlayMeasurement>(() => {
    const viewport = getViewportSize();
    const steps = getVisibleSteps();
    const el = steps[0] ? findVisibleTarget(steps[0].target) : null;
    return {
      steps,
      cutout: el ? measureCutout(el, viewport) : null,
      viewport,
      cardWidth: Math.min(DEFAULT_CARD_WIDTH, viewport.width - VIEWPORT_MARGIN * 2),
      cardHeight: DEFAULT_CARD_HEIGHT,
    };
  });

  const popoverRef = useRef<HTMLDivElement | null>(null);
  const primaryBtnRef = useRef<HTMLButtonElement | null>(null);
  const previousActiveRef = useRef<HTMLElement | null>(null);

  const dismissAndComplete = useCallback(() => {
    markTourCompleted();
    onClose();
  }, [onClose]);

  const recalc = useCallback((targetIndex: number, scrollTarget: boolean) => {
    const viewport = getViewportSize();
    const steps = getVisibleSteps();
    if (steps.length === 0) {
      onClose();
      return;
    }
    const clampedIdx = Math.min(targetIndex, steps.length - 1);
    const active = steps[clampedIdx];
    const el = findVisibleTarget(active.target);
    if (!el) {
      onClose();
      return;
    }
    if (scrollTarget && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({
        block: 'nearest',
        inline: 'nearest',
        behavior: prefersReducedMotion() ? 'auto' : 'smooth',
      });
    }
    const cutout = measureCutout(el, viewport);
    const popoverRect = popoverRef.current?.getBoundingClientRect();
    const cardWidth = popoverRect && popoverRect.width > 0
      ? popoverRect.width
      : Math.min(DEFAULT_CARD_WIDTH, viewport.width - VIEWPORT_MARGIN * 2);
    const cardHeight = popoverRect && popoverRect.height > 0
      ? popoverRect.height
      : DEFAULT_CARD_HEIGHT;

    setMeasurement((prev) => {
      const sameSteps =
        prev.steps.length === steps.length &&
        prev.steps.every((s, idx) => s.id === steps[idx].id);
      const sameCutout =
        prev.cutout !== null &&
        prev.cutout.x === cutout.x &&
        prev.cutout.y === cutout.y &&
        prev.cutout.width === cutout.width &&
        prev.cutout.height === cutout.height;
      const sameViewport =
        prev.viewport.width === viewport.width &&
        prev.viewport.height === viewport.height;
      const sameCard =
        Math.abs(prev.cardWidth - cardWidth) < 1 &&
        Math.abs(prev.cardHeight - cardHeight) < 1;

      if (sameSteps && sameCutout && sameViewport && sameCard) {
        return prev;
      }
      return { steps, cutout, viewport, cardWidth, cardHeight };
    });

    if (clampedIdx !== targetIndex) {
      setStepIndex(clampedIdx);
    }
  }, [onClose]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const onChange = (event: MediaQueryListEvent) => setReducedMotion(event.matches);
    mq.addEventListener?.('change', onChange);
    return () => mq.removeEventListener?.('change', onChange);
  }, []);

  useEffect(() => {
    previousActiveRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    primaryBtnRef.current?.focus();
    return () => {
      const prev = previousActiveRef.current;
      previousActiveRef.current = null;
      if (prev && typeof prev.focus === 'function' && document.contains(prev)) {
        requestAnimationFrame(() => prev.focus());
      }
    };
  }, []);

  useLayoutEffect(() => {
    recalc(stepIndex, true);
  }, [stepIndex, recalc]);

  useEffect(() => {
    const onReposition = () => recalc(stepIndex, false);
    window.addEventListener('resize', onReposition);
    window.addEventListener('scroll', onReposition, true);
    return () => {
      window.removeEventListener('resize', onReposition);
      window.removeEventListener('scroll', onReposition, true);
    };
  }, [stepIndex, recalc]);

  const totalSteps = measurement.steps.length;
  const safeIndex = totalSteps > 0 ? Math.min(stepIndex, totalSteps - 1) : 0;
  const activeStep = measurement.steps[safeIndex] ?? null;
  const isFirst = safeIndex === 0;
  const isLast = safeIndex >= totalSteps - 1;

  const goBack = useCallback(() => {
    setStepIndex((idx) => Math.max(0, idx - 1));
  }, []);

  const goNext = useCallback(() => {
    if (safeIndex >= totalSteps - 1) {
      dismissAndComplete();
      return;
    }
    setStepIndex((idx) => Math.min(totalSteps - 1, idx + 1));
  }, [safeIndex, totalSteps, dismissAndComplete]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        dismissAndComplete();
      } else if (e.key === 'ArrowRight') {
        e.preventDefault();
        goNext();
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault();
        if (!isFirst) goBack();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [dismissAndComplete, goNext, goBack, isFirst]);

  if (!activeStep || !measurement.cutout) {
    return null;
  }

  const { cutout, viewport, cardWidth, cardHeight } = measurement;
  const rtl = isRtlDocument();
  const popoverPos = computePopoverPosition(
    cutout,
    cardWidth,
    cardHeight,
    viewport,
    activeStep.placement,
    rtl,
  );
  const motionTransition = reducedMotion
    ? 'none'
    : 'all 220ms cubic-bezier(0.22, 1, 0.36, 1)';
  const cardMaxWidth = Math.min(384, Math.max(260, viewport.width - VIEWPORT_MARGIN * 2));

  const overlay = (
    <div data-testid="spotlight-tour-root" className="fixed inset-0" style={{ zIndex: 60 }}>
      {/* True Spotlight Cutout Scrim (SVG mask) */}
      <div
        role="presentation"
        data-testid="spotlight-backdrop"
        className="fixed inset-0 h-full w-full"
        onClick={dismissAndComplete}
      >
        <svg
          aria-hidden="true"
          className="h-full w-full"
          width={viewport.width}
          height={viewport.height}
          viewBox={`0 0 ${viewport.width} ${viewport.height}`}
        >
          <defs>
            <mask id={maskId}>
              <rect x="0" y="0" width={viewport.width} height={viewport.height} fill="white" />
              <rect
                x={cutout.x}
                y={cutout.y}
                width={cutout.width}
                height={cutout.height}
                rx={SPOTLIGHT_RADIUS}
                ry={SPOTLIGHT_RADIUS}
                fill="black"
                style={{ transition: motionTransition }}
              />
            </mask>
          </defs>
          <rect
            x="0"
            y="0"
            width={viewport.width}
            height={viewport.height}
            fill="rgba(2, 6, 23, 0.68)"
            mask={`url(#${maskId})`}
          />
        </svg>
      </div>

      {/* Crisp Accent Highlight Ring around spotlighted target */}
      <div
        aria-hidden="true"
        data-testid="spotlight-ring"
        className="pointer-events-none fixed"
        style={{
          zIndex: 61,
          top: cutout.y,
          left: cutout.x,
          width: cutout.width,
          height: cutout.height,
          borderRadius: SPOTLIGHT_RADIUS,
          border: '2px solid var(--color-accent)',
          boxShadow: '0 0 0 4px var(--color-accent-subtle), 0 10px 28px rgba(2, 6, 23, 0.3)',
          transition: motionTransition,
        }}
      />

      {/* Floating Coachmark Popover Dialog */}
      <div
        ref={popoverRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descId}
        data-step-id={activeStep.id}
        className="fixed w-full max-w-sm rounded-xl border border-border p-5 text-start shadow-xl"
        style={{
          zIndex: 62,
          top: popoverPos.top,
          left: popoverPos.left,
          maxWidth: cardMaxWidth,
          background: 'var(--color-surface)',
          boxShadow: '0 18px 40px rgba(2, 6, 23, 0.32)',
          transition: motionTransition,
        }}
      >
        <div className="flex items-center justify-between gap-2">
          <span
            className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold text-ink"
            style={{ background: 'var(--color-primary-subtle)' }}
          >
            <span
              aria-hidden="true"
              className="h-2 w-2 rounded-full"
              style={{ background: 'var(--color-accent)' }}
            />
            {t('tour.stepCounter', { current: safeIndex + 1, total: totalSteps })}
          </span>

          <button
            type="button"
            onClick={dismissAndComplete}
            aria-label={t('tour.skipAria')}
            title={t('tour.skip')}
            className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg border border-border text-muted transition-colors hover:bg-surface-muted hover:text-ink"
            style={{ background: 'var(--color-surface)' }}
          >
            <UiIcon name="close" size={16} />
          </button>
        </div>

        <h2 id={titleId} className="mt-2 text-base font-bold text-ink">
          {t(activeStep.titleKey)}
        </h2>
        <p id={descId} className="mt-1.5 text-sm text-body">
          {t(activeStep.descriptionKey)}
        </p>

        {/* Clickable progress dots (44px touch targets) */}
        <div className="mt-3 flex items-center justify-center" role="group" aria-label={t('tour.dialogLabel')}>
          {measurement.steps.map((step, idx) => {
            const active = idx === safeIndex;
            return (
              <button
                key={step.id}
                type="button"
                aria-label={t('tour.goToStep', { current: idx + 1, total: totalSteps })}
                aria-current={active ? 'step' : undefined}
                onClick={() => setStepIndex(idx)}
                className="flex h-11 w-11 items-center justify-center rounded-lg transition-colors hover:bg-surface-muted"
              >
                <span
                  aria-hidden="true"
                  className={`h-2 rounded-full ${active ? 'w-5' : 'w-2'}`}
                  style={{
                    background: active ? 'var(--color-accent)' : 'var(--color-control-border, var(--color-border))',
                    transition: motionTransition,
                  }}
                />
              </button>
            );
          })}
        </div>

        <div className="mt-2 flex items-center justify-between gap-2 border-t border-border pt-3">
          <button
            type="button"
            onClick={dismissAndComplete}
            className="btn-ghost min-h-touch text-xs"
          >
            {t('tour.skip')}
          </button>

          <div className="flex items-center gap-2">
            {!isFirst && (
              <button
                type="button"
                onClick={goBack}
                className="btn-secondary min-h-touch text-xs"
              >
                {t('tour.back')}
              </button>
            )}
            <button
              ref={primaryBtnRef}
              type="button"
              onClick={goNext}
              className="btn-primary min-h-touch text-xs"
            >
              {isLast ? t('tour.finish') : t('tour.next')}
            </button>
          </div>
        </div>
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(overlay, document.body) : overlay;
}

export function SpotlightTour() {
  const tourOpen = useAppStore((s) => s.tourOpen);
  const closeTour = useAppStore((s) => s.closeTour);

  if (!tourOpen) return null;
  return <SpotlightTourOverlay onClose={closeTour} />;
}
