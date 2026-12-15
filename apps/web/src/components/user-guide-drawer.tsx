import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { UiIcon } from './icons/ui-icon';

export interface UserGuideDrawerProps {
  open: boolean;
  onClose: () => void;
  onStartTour?: () => void;
}

const GUIDE_SECTIONS = [
  'gettingStarted',
  'aiAssistant',
  'jobSearch',
  'resumeTailoring',
  'browserApply',
  'crmInterviewSkills',
  'mobileAccess',
  'automationMcp',
] as const;

const GUIDE_POINTS = ['point1', 'point2', 'point3', 'point4'] as const;

type GuideSectionKey = (typeof GUIDE_SECTIONS)[number];

export function UserGuideDrawer({ open, onClose, onStartTour }: UserGuideDrawerProps) {
  const { t } = useTranslation();
  const [openSections, setOpenSections] = useState<Set<GuideSectionKey>>(
    () => new Set<GuideSectionKey>(['gettingStarted']),
  );
  const [query, setQuery] = useState('');
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const previousActiveRef = useRef<HTMLElement | null>(null);
  const skipFocusRestoreRef = useRef(false);

  useEffect(() => {
    if (!open) return;
    skipFocusRestoreRef.current = false;
    previousActiveRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeBtnRef.current?.focus();
    return () => {
      const target = previousActiveRef.current;
      previousActiveRef.current = null;
      if (!skipFocusRestoreRef.current && target && typeof target.focus === 'function') {
        requestAnimationFrame(() => target.focus());
      }
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const normalizedQuery = query.trim().toLowerCase();
  const isFiltering = normalizedQuery.length > 0;
  const visibleSections = GUIDE_SECTIONS.map((key, index) => ({ key, step: index + 1 })).filter(({ key }) => {
    if (!isFiltering) return true;
    const haystack = [
      t(`userGuide.sections.${key}.title`),
      t(`userGuide.sections.${key}.summary`),
      ...GUIDE_POINTS.map((p) => t(`userGuide.sections.${key}.${p}`)),
    ]
      .join(' ')
      .toLowerCase();
    return haystack.includes(normalizedQuery);
  });

  const allExpanded = openSections.size === GUIDE_SECTIONS.length;

  const toggleSection = (key: GuideSectionKey) => {
    setOpenSections((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const toggleAll = () => {
    setOpenSections(allExpanded ? new Set() : new Set(GUIDE_SECTIONS));
  };

  return (
    <div
      role="presentation"
      className="fixed inset-0 z-50 flex justify-end"
      style={{ background: 'var(--color-overlay)' }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-labelledby="user-guide-title"
        className="flex h-full w-full max-w-md flex-col border-s border-border shadow-xl"
        style={{ background: 'var(--color-surface)' }}
      >
        <div className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
          <div className="min-w-0">
            <h2 id="user-guide-title" className="text-lg font-semibold text-ink">
              {t('userGuide.title')}
            </h2>
            <p className="mt-0.5 text-xs text-muted">
              {t('userGuide.subtitle')}
            </p>
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            onClick={onClose}
            aria-label={t('userGuide.closeAria')}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border text-muted transition-colors hover:bg-surface-muted hover:text-ink"
            style={{ background: 'var(--color-surface)' }}
          >
            <UiIcon name="close" size={16} />
          </button>
        </div>

        {onStartTour && (
          <div
            className="flex items-center justify-between gap-3 border-b border-border px-5 py-2.5"
            style={{ background: 'var(--color-primary-subtle)' }}
          >
            <span className="text-xs font-medium text-ink">
              {t('tour.drawerPrompt')}
            </span>
            <button
              type="button"
              onClick={() => {
                skipFocusRestoreRef.current = true;
                onClose();
                onStartTour();
              }}
              className="btn-primary min-h-touch shrink-0 text-xs"
            >
              {t('userGuide.startTour')}
            </button>
          </div>
        )}

        <div className="flex items-center gap-2 border-b border-border px-5 py-2.5">
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={t('userGuide.searchPlaceholder')}
            aria-label={t('userGuide.searchPlaceholder')}
            className="input flex-1 text-xs"
          />
          <button
            type="button"
            onClick={toggleAll}
            className="btn-pill shrink-0"
          >
            {allExpanded ? t('userGuide.collapseAll') : t('userGuide.expandAll')}
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          {visibleSections.length === 0 ? (
            <p className="py-4 text-xs text-muted">{t('userGuide.noMatches')}</p>
          ) : (
            <ol className="space-y-3">
              {visibleSections.map(({ key, step }) => {
                const isOpen = isFiltering || openSections.has(key);
                const panelId = `user-guide-panel-${key}`;
                return (
                  <li
                    key={key}
                    className="overflow-hidden rounded-xl border border-border"
                    style={{ background: isOpen ? 'var(--color-surface-muted)' : 'var(--color-surface)' }}
                  >
                    <button
                      type="button"
                      aria-expanded={isOpen}
                      aria-controls={panelId}
                      onClick={() => toggleSection(key)}
                      className="flex w-full items-center justify-between gap-3 px-4 py-3 text-start transition-colors hover:bg-surface-muted"
                    >
                      <span className="flex min-w-0 items-center gap-3">
                        <span
                          aria-hidden="true"
                          className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-bold"
                          style={{
                            background: isOpen ? 'var(--color-primary-fill, var(--color-primary))' : 'var(--color-primary-subtle)',
                            color: isOpen ? 'var(--color-on-primary-fill, var(--color-on-primary))' : 'var(--color-primary)',
                          }}
                        >
                          {step}
                        </span>
                        <span className="min-w-0">
                          <span className="block text-sm font-semibold text-ink">
                            {t(`userGuide.sections.${key}.title`)}
                          </span>
                          <span className="block text-xs text-muted">
                            {t(`userGuide.sections.${key}.summary`)}
                          </span>
                        </span>
                      </span>
                      <UiIcon
                        name={isOpen ? 'chevron-down' : 'chevron-right'}
                        size={15}
                        className="text-muted"
                      />
                    </button>

                    {isOpen && (
                      <div id={panelId} className="border-t border-border px-4 py-3 text-xs text-body">
                        <ul className="space-y-2">
                          {GUIDE_POINTS.map((point) => (
                            <li key={point} className="flex items-start gap-2">
                              <UiIcon name="check" size={14} className="mt-0.5 text-primary" />
                              <span>{t(`userGuide.sections.${key}.${point}`)}</span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </li>
                );
              })}
            </ol>
          )}
        </div>

        <div className="flex items-center justify-between gap-2 border-t border-border px-5 py-3">
          <p className="text-xs text-muted">{t('userGuide.footerHint')}</p>
          <button type="button" className="btn-secondary" onClick={onClose}>
            {t('common.close')}
          </button>
        </div>
      </aside>
    </div>
  );
}
