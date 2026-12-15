import { useContext, useState } from 'react';
import { Link } from 'react-router-dom';
import { QueryClientContext } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../../lib/api';
import type { ApplyMode } from '../../../lib/types';
import { useAppStore } from '../../../store/app-store';

const MODES: ApplyMode[] = ['review', 'hybrid', 'auto'];

// Inline Apply-mode switcher + link to full automation rules. Lives on the
// right of the Applications header so users can see and switch Review / Hybrid /
// Auto where applications live without leaving the page.
export function ApplyModeInline() {
  const { t } = useTranslation();
  const qc = useContext(QueryClientContext);
  const settings = useAppStore((s) => s.settings);
  const setSettings = useAppStore((s) => s.setSettings);
  const [saving, setSaving] = useState(false);

  const dot = settings == null
    ? 'var(--color-muted)'
    : settings.autoStopped
      ? 'var(--color-error)'
      : settings.mode === 'review'
        ? 'var(--color-info)'
        : 'var(--color-success)';

  async function selectMode(next: ApplyMode) {
    if (!settings || settings.mode === next || saving) return;
    const prev = settings;
    setSettings({ ...settings, mode: next });
    if (typeof api.updateSettings !== 'function') return;
    setSaving(true);
    try {
      const updated = await api.updateSettings({ mode: next });
      if (updated && typeof updated === 'object' && 'mode' in updated) {
        setSettings(updated);
      }
      if (qc) void qc.invalidateQueries({ queryKey: ['settings'] });
    } catch {
      setSettings(prev);
    } finally {
      setSaving(false);
    }
  }

  function pillLabel(m: ApplyMode): string {
    const base = t(`shell.modes.${m}`);
    if (!settings || settings.mode !== m || m === 'review') return base;
    return settings.autoStopped
      ? `${base} · ${t('shell.stopped')}`
      : `${base} · ${settings.autoAppliedToday}/${settings.autoCapPerDay}`;
  }

  return (
    <div
      role="group"
      aria-label={t('shell.applyModeStatus')}
      className="inline-flex flex-wrap items-center gap-2 rounded-xl border border-border px-3 py-1.5 text-xs sm:text-sm"
      style={{ background: 'var(--color-surface)' }}
    >
      <span className="inline-flex items-center gap-1.5 text-muted">
        <span aria-hidden="true" className="inline-block h-2 w-2 shrink-0 rounded-full" style={{ background: dot }} />
        <span>{t('shell.applyModePrefix')}</span>
      </span>
      {settings == null ? (
        <strong className="text-ink">—</strong>
      ) : (
        <span className="inline-flex items-center rounded-lg border border-border p-0.5" style={{ background: 'var(--color-surface-muted)' }}>
          {MODES.map((m) => {
            const active = settings.mode === m;
            return (
              <button
                key={m}
                type="button"
                aria-pressed={active}
                disabled={saving}
                onClick={() => { void selectMode(m); }}
                className={`rounded-md px-2.5 py-1 text-xs font-semibold transition-colors ${
                  active ? 'shadow-sm' : 'text-muted hover:text-ink'
                }`}
                style={
                  active
                    ? {
                        background: 'var(--color-primary-fill, var(--color-primary))',
                        color: 'var(--color-on-primary-fill, var(--color-on-primary))',
                      }
                    : undefined
                }
              >
                {pillLabel(m)}
              </button>
            );
          })}
        </span>
      )}
      <Link
        to="/settings/automation"
        className="ms-0.5 text-xs font-semibold text-primary underline underline-offset-2 hover:opacity-90"
      >
        {t('shell.change')}
      </Link>
    </div>
  );
}
