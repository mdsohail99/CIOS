import { useRef } from 'react';
import type { KeyboardEvent } from 'react';
import { useTranslation } from 'react-i18next';
import type { BrowserTab } from '../../../lib/types';

export interface ChromeTabBarProps {
  tabs: BrowserTab[];
  busy?: boolean;
  onActivate: (index: number) => void;
  onClose: (index: number) => void;
}

export function formatTabLabel(tab: BrowserTab, untitledFallback: string): string {
  const title = tab.title.trim();
  if (title) return title;
  const rawUrl = tab.url.trim();
  if (rawUrl) {
    try {
      const hostname = new URL(rawUrl).hostname.replace(/^www\./, '');
      if (hostname) return hostname;
    } catch {
      // Non-standard URL (e.g. about:blank); fall through to raw URL.
    }
    return rawUrl;
  }
  return untitledFallback;
}

export function ChromeTabBar({ tabs, busy = false, onActivate, onClose }: ChromeTabBarProps) {
  const { t } = useTranslation();
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

  if (tabs.length === 0) return null;

  const activePos = tabs.findIndex((tab) => tab.active);
  const tabStopPos = activePos >= 0 ? activePos : 0;
  const canClose = tabs.length > 1;
  const untitled = t('agent.tabs.untitled');

  function handleTabKeyDown(e: KeyboardEvent<HTMLButtonElement>, pos: number) {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight' && e.key !== 'Home' && e.key !== 'End') {
      return;
    }
    e.preventDefault();
    let nextPos = pos;
    if (e.key === 'ArrowRight') nextPos = (pos + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') nextPos = (pos - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') nextPos = 0;
    else nextPos = tabs.length - 1;

    tabRefs.current[nextPos]?.focus();
    const target = tabs[nextPos];
    if (target && !busy) {
      onActivate(target.index);
    }
  }

  return (
    <div
      data-testid="chrome-tab-bar"
      aria-label={t('agent.tabs.barAria')}
      className="flex items-end gap-1 overflow-x-auto rounded-t-lg border border-border px-2 pt-1.5"
      style={{ background: 'var(--color-surface-muted)' }}
    >
      <div
        role="tablist"
        aria-label={t('agent.tabs.listAria')}
        className="flex items-end gap-1 min-w-0"
      >
        {tabs.map((tab, pos) => {
          const label = formatTabLabel(tab, untitled);
          const isActive = Boolean(tab.active);
          return (
            <div
              key={`${tab.index}-${tab.url}`}
              className={`group flex items-center gap-1 rounded-t-md border border-b-0 text-xs transition-colors min-w-[110px] max-w-[220px] ${
                isActive ? 'font-semibold text-ink' : 'text-muted hover:text-ink'
              }`}
              style={{
                background: isActive ? 'var(--color-surface)' : 'transparent',
                borderColor: isActive ? 'var(--color-border)' : 'transparent',
                boxShadow: isActive ? 'inset 0 2px 0 0 var(--color-primary)' : undefined,
              }}
            >
              <button
                ref={(el) => {
                  tabRefs.current[pos] = el;
                }}
                type="button"
                role="tab"
                aria-selected={isActive}
                tabIndex={pos === tabStopPos ? 0 : -1}
                disabled={busy}
                title={tab.url ? `${label} — ${tab.url}` : label}
                onClick={() => onActivate(tab.index)}
                onKeyDown={(e) => handleTabKeyDown(e, pos)}
                className="flex-1 min-w-0 truncate px-2.5 py-1.5 text-start focus:outline-none focus-visible:ring-2"
              >
                {label}
              </button>
              {canClose && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onClose(tab.index)}
                  aria-label={t('agent.tabs.closeTabAria', { title: label })}
                  title={t('agent.tabs.closeTab')}
                  className="me-1 flex h-5 w-5 shrink-0 items-center justify-center rounded text-xs text-muted hover:text-ink focus:outline-none focus-visible:ring-2 disabled:opacity-50"
                >
                  ×
                </button>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
