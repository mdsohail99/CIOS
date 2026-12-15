import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { applyTheme, resolveTheme, type PaletteId } from '../lib/theme';
import { useAppStore } from '../store/app-store';
import { UiIcon } from './icons/ui-icon';

// Colour palette picker (theme engine). Selecting a palette applies
// instantly — store + localStorage via applyTheme(), no Save button —
// and every palette adapts automatically to Light / Dark / System mode.
export const PALETTES: Array<{ id: PaletteId; label: string; badge?: string; description: string }> = [
  { id: 'classic', label: 'Classic', description: 'The original charcoal and lime look.' },
  { id: 'nordic-slate', label: 'Nordic Slate', description: 'Crisp light rail, flat 1px surfaces, and slate blue focus.' },
  { id: 'blue-slate', label: 'Blue Slate', description: 'Calm navy navigation with slate blue highlights.' },
  { id: 'cobalt-orange', label: 'Cobalt Orange', badge: 'Default', description: 'Deep cobalt navigation with orange highlights for key actions.' },
];

function currentSystemMode(): 'light' | 'dark' {
  if (typeof window.matchMedia === 'function') {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
}

export function PaletteSelector({ compact = false }: { compact?: boolean }) {
  const { t } = useTranslation();
  const { theme, palette, setPalette } = useAppStore();
  const [systemMode, setSystemMode] = useState<'light' | 'dark'>(currentSystemMode);

  useEffect(() => {
    if (theme !== 'system' || typeof window.matchMedia !== 'function') return;
    const mql = window.matchMedia('(prefers-color-scheme: dark)');
    const sync = () => setSystemMode(mql.matches ? 'dark' : 'light');
    sync();
    mql.addEventListener?.('change', sync);
    return () => mql.removeEventListener?.('change', sync);
  }, [theme]);

  // Previews render in the current light/dark mode (and follow live OS changes in System mode).
  const resolved: 'light' | 'dark' = theme !== 'system'
    ? theme
    : typeof window.matchMedia === 'function'
      ? systemMode
      : resolveTheme(theme);
  function select(id: PaletteId) {
    setPalette(id);
    applyTheme(theme, id);
  }

  if (compact) {
    return (
      <div role="radiogroup" aria-label={t('appearance.radiogroupLabel')} className="flex gap-2">
        {PALETTES.map((p) => {
          const label = t(`appearance.palettes.${p.id}.label`, { defaultValue: p.label });
          const badge = p.badge ? t(`appearance.palettes.${p.id}.badge`, { defaultValue: p.badge }) : undefined;
          return (
            <button
              key={p.id}
              type="button"
              role="radio"
              aria-checked={palette === p.id}
              aria-label={`${label} ${t('appearance.paletteAriaSuffix')}${badge ? ` (${badge})` : ''}`}
              title={label}
              onClick={() => select(p.id)}
              data-palette={p.id}
              data-theme={resolved}
              className="flex min-h-touch min-w-0 flex-1 items-center justify-center overflow-hidden rounded-lg border"
              style={{
                background: 'var(--color-sidebar)',
                borderColor: palette === p.id ? 'var(--color-sidebar-text)' : 'transparent',
                outline: palette === p.id ? '2px solid var(--color-sidebar-text)' : undefined,
                outlineOffset: '2px',
              }}
            >
              <span aria-hidden="true" className="flex h-4 w-4 items-center justify-center rounded-sm text-[10px] font-bold" style={{ background: 'var(--color-accent)', color: 'var(--color-on-accent)' }}>C</span>
            </button>
          );
        })}
      </div>
    );
  }

  return (
    <div role="radiogroup" aria-label={t('appearance.radiogroupLabel')} className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {PALETTES.map((p) => {
        const active = palette === p.id;
        const label = t(`appearance.palettes.${p.id}.label`, { defaultValue: p.label });
        const badge = p.badge ? t(`appearance.palettes.${p.id}.badge`, { defaultValue: p.badge }) : undefined;
        const description = t(`appearance.palettes.${p.id}.description`, { defaultValue: p.description });
        return (
          <button
            key={p.id}
            type="button"
            role="radio"
            aria-checked={active}
            onClick={() => select(p.id)}
            className="group flex min-h-touch w-full flex-col rounded-xl border-2 p-3 text-start transition-colors hover:bg-surface-muted"
            style={{
              background: 'var(--color-surface)',
              borderColor: active ? 'var(--color-primary)' : 'var(--color-border)',
              boxShadow: active ? '0 0 0 1px var(--color-primary)' : undefined,
            }}
          >
            {/* Windows 11–style miniature dashboard window scoped to this palette's real tokens */}
            <span
              aria-hidden="true"
              data-palette={p.id}
              data-theme={resolved}
              data-palette-mockup={p.id}
              className="relative flex h-24 w-full overflow-hidden rounded-lg border"
              style={{ background: 'var(--color-page-background)', borderColor: 'var(--color-border)' }}
            >
              <span
                className="flex w-9 shrink-0 flex-col gap-1.5 border-e p-1.5"
                style={{ background: 'var(--color-sidebar)', borderColor: 'var(--color-sidebar-border)' }}
              >
                <span className="h-2.5 w-2.5 rounded-sm" style={{ background: 'var(--color-accent)' }} />
                <span className="flex h-2 w-full items-center rounded-sm px-0.5" style={{ background: 'var(--color-sidebar-active)' }}>
                  <span className="h-1 w-4/5 rounded-full" style={{ background: 'var(--color-sidebar-active-text)' }} />
                </span>
                <span className="h-1.5 w-4/5 rounded-full opacity-50" style={{ background: 'var(--color-sidebar-text-muted)' }} />
                <span className="h-1.5 w-3/5 rounded-full opacity-40" style={{ background: 'var(--color-sidebar-text-muted)' }} />
              </span>
              <span className="flex min-w-0 flex-1 flex-col">
                <span
                  className="flex items-center justify-between border-b px-2 py-1"
                  style={{ background: 'var(--color-surface)', borderColor: 'var(--color-border)' }}
                >
                  <span className="h-1.5 w-10 rounded-full" style={{ background: 'var(--color-surface-muted)' }} />
                  <span className="h-2 w-4 rounded-sm" style={{ background: 'var(--color-primary)' }} />
                </span>
                <span className="grid flex-1 grid-cols-2 gap-1.5 p-2">
                  <span className="flex flex-col gap-1 rounded border p-1.5" style={{ background: 'var(--color-surface)', borderColor: 'var(--color-border)' }}>
                    <span className="h-1.5 w-3/4 rounded-full opacity-80" style={{ background: 'var(--color-text-heading)' }} />
                    <span className="h-1 w-1/2 rounded-full opacity-45" style={{ background: 'var(--color-text-secondary)' }} />
                    <span className="mt-auto h-1.5 w-2/3 rounded-full" style={{ background: 'var(--color-primary)' }} />
                  </span>
                  <span className="flex flex-col gap-1 rounded border p-1.5" style={{ background: 'var(--color-surface)', borderColor: 'var(--color-border)' }}>
                    <span className="h-1.5 w-2/3 rounded-full opacity-80" style={{ background: 'var(--color-text-heading)' }} />
                    <span className="h-1 w-3/4 rounded-full opacity-45" style={{ background: 'var(--color-text-secondary)' }} />
                  </span>
                </span>
              </span>
              <span
                data-palette-accent-chip={p.id}
                className="absolute bottom-1.5 end-1.5 flex items-center rounded-md border px-1.5 py-1 shadow-sm"
                style={{ background: 'var(--color-surface-elevated)', borderColor: 'var(--color-border)' }}
              >
                <span className="h-2 w-6 rounded-sm" style={{ background: 'var(--color-accent)' }} />
              </span>
              {active && (
                <span
                  className="absolute end-1.5 top-1.5 flex h-5 w-5 items-center justify-center rounded-full shadow-sm"
                  style={{ background: 'var(--color-primary)', color: 'var(--color-on-primary)' }}
                >
                  <UiIcon name="check" size={12} />
                </span>
              )}
            </span>
            <span className="mt-2.5 flex items-center gap-2 text-sm font-semibold text-ink">
              {label}
              {badge && <span className="rounded-full px-2 py-0.5 text-xs font-semibold" style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)' }}>{badge}</span>}
            </span>
            <span className="mt-1 block text-xs text-muted">{description}</span>
            <span className="mt-auto pt-2 flex items-center gap-1 text-xs font-semibold" style={{ color: active ? 'var(--color-primary)' : 'var(--color-muted)' }}>
              {active ? t('appearance.selected') : t('appearance.select')}
            </span>
          </button>
        );
      })}
    </div>
  );
}
