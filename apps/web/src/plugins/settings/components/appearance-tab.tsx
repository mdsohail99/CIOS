import { useContext } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { PaletteSelector } from '../../../components/palette-selector';
import { ThemeToggle } from '../../../components/theme-toggle';
import {
  SUPPORTED_LANGUAGES,
  changeAppLanguage,
  normalizeSupportedLanguage,
} from '../../../i18n';
import { api } from '../../../lib/api';
import type { Settings } from '../../../lib/types';
import { useAppStore } from '../../../store/app-store';

export function AppearanceTab() {
  const { t, i18n } = useTranslation();
  const qc = useContext(QueryClientContext);
  const settings = useAppStore((s) => s.settings);
  const setSettings = useAppStore((s) => s.setSettings);
  const currentLang = normalizeSupportedLanguage(i18n.resolvedLanguage ?? i18n.language) ?? 'en';

  function handleLanguageChange(value: string) {
    const nextLang = normalizeSupportedLanguage(value);
    if (!nextLang) return;
    changeAppLanguage(nextLang);
    if (settings) {
      setSettings({ ...settings, locale: nextLang });
    }
    if (qc) {
      qc.setQueryData<Settings | undefined>(['settings'], (prev) =>
        prev ? { ...prev, locale: nextLang } : prev,
      );
    }
    if (typeof api.updateSettings === 'function') {
      void api
        .updateSettings({ locale: nextLang })
        .then(() => qc?.invalidateQueries({ queryKey: ['settings'] }))
        .catch(() => {
          /* ignore in unauthenticated or standalone contexts */
        });
    }
  }

  return (
    <section className="card p-5" aria-labelledby="appearance">
      <h2 id="appearance" className="text-lg font-semibold text-ink">{t('appearance.heading')}</h2>
      <p className="mt-1 text-sm text-muted">
        {t('appearance.intro')}
      </p>
      <h3 className="mt-5 text-base font-semibold text-ink">{t('appearance.paletteHeading')}</h3>
      <div className="mt-3"><PaletteSelector /></div>
      <h3 className="mt-5 text-base font-semibold text-ink">{t('appearance.themeHeading')}</h3>
      <p className="mt-1 text-sm text-muted">{t('appearance.themeIntro')}</p>
      <div className="mt-3"><ThemeToggle /></div>
      <p className="mt-3 text-sm text-muted">{t('appearance.themeQuickNote')}</p>

      <div className="mt-6 border-t pt-5 border-subtle">
        <h3 className="text-base font-semibold text-ink">{t('appearance.languageHeading')}</h3>
        <p className="mt-1 text-sm text-muted">{t('appearance.languageIntro')}</p>
        <div className="mt-3 max-w-xs">
          <label htmlFor="appearance-language" className="block text-sm font-semibold text-ink">
            {t('appearance.languageLabel')}
          </label>
          <select
            id="appearance-language"
            className="input mt-1"
            value={currentLang}
            onChange={(e) => handleLanguageChange(e.target.value)}
          >
            {SUPPORTED_LANGUAGES.map((lang) => (
              <option key={lang.code} value={lang.code}>
                {lang.code === 'en' ? lang.nativeLabel : `${lang.nativeLabel} (${lang.label})`}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="mt-6 border-t pt-5 border-subtle">
        <h3 className="text-base font-semibold text-ink">{t('appearance.iconsHeading')}</h3>
        <p className="mt-1 text-xs text-muted">
          {t('appearance.iconsIntro')}
        </p>
        <ul className="mt-2 space-y-1 text-xs text-muted">
          <li>{t('appearance.iconsSolar')}</li>
          <li>{t('appearance.iconsFlat')}</li>
          <li>{t('appearance.iconsLogos')}</li>
        </ul>
      </div>
    </section>
  );
}
