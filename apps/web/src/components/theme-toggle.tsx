import { useTranslation } from 'react-i18next';
import { applyTheme, type ThemeChoice } from '../lib/theme';
import { useAppStore } from '../store/app-store';

const OPTIONS: Array<{ value: ThemeChoice; label: string }> = [
  { value: 'light', label: 'Light' }, { value: 'dark', label: 'Dark' }, { value: 'system', label: 'System' },
];

export function ThemeToggle() {
  const { t } = useTranslation();
  const { theme, setTheme } = useAppStore();
  return (
    <div role="group" aria-label={t('appearance.themeGroupLabel')} className="inline-flex rounded-lg border border-border overflow-hidden">
      {OPTIONS.map((o) => (
        <button key={o.value} type="button" aria-pressed={theme === o.value} onClick={() => { setTheme(o.value); applyTheme(o.value); }}
          className="min-h-touch min-w-touch px-3 text-sm font-semibold"
          style={{ background: theme === o.value ? 'var(--color-accent)' : 'var(--color-surface)', color: theme === o.value ? 'var(--color-on-accent)' : 'var(--color-ink)' }}>
          {t(`appearance.themeOptions.${o.value}`, { defaultValue: o.label })}
        </button>
      ))}
    </div>
  );
}
