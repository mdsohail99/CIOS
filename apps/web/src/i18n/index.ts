import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import en from './locales/en/translation.json';
import de from './locales/de/translation.json';
import fr from './locales/fr/translation.json';
import es from './locales/es/translation.json';
import ar from './locales/ar/translation.json';

export type SupportedLanguage = 'en' | 'de' | 'fr' | 'es' | 'ar';

export interface LanguageMetadata {
  code: SupportedLanguage;
  label: string;
  nativeLabel: string;
  dir: 'ltr' | 'rtl';
}

export const LANGUAGE_STORAGE_KEY = 'cios-language';

export const SUPPORTED_LANGUAGES: ReadonlyArray<LanguageMetadata> = [
  { code: 'en', label: 'English', nativeLabel: 'English', dir: 'ltr' },
  { code: 'de', label: 'German', nativeLabel: 'Deutsch', dir: 'ltr' },
  { code: 'fr', label: 'French', nativeLabel: 'Français', dir: 'ltr' },
  { code: 'es', label: 'Spanish', nativeLabel: 'Español', dir: 'ltr' },
  { code: 'ar', label: 'Arabic', nativeLabel: 'العربية', dir: 'rtl' },
];

const SUPPORTED_SET = new Set<string>(SUPPORTED_LANGUAGES.map((l) => l.code));

export function normalizeSupportedLanguage(locale?: string | null): SupportedLanguage | null {
  if (!locale || typeof locale !== 'string') return null;
  const cleaned = locale.trim().toLowerCase();
  if (!cleaned) return null;
  const primary = cleaned.split(/[-_]/)[0];
  return SUPPORTED_SET.has(primary) ? (primary as SupportedLanguage) : null;
}

export function applyDocumentLanguage(lang: SupportedLanguage): void {
  if (typeof document === 'undefined') return;
  const html = document.documentElement;
  html.lang = lang;
  html.dir = lang === 'ar' ? 'rtl' : 'ltr';
}

function readStoredLanguage(): SupportedLanguage {
  try {
    if (typeof localStorage === 'undefined') return 'en';
    return normalizeSupportedLanguage(localStorage.getItem(LANGUAGE_STORAGE_KEY)) ?? 'en';
  } catch {
    return 'en';
  }
}

export const resources = {
  en: { translation: en },
  de: { translation: de },
  fr: { translation: fr },
  es: { translation: es },
  ar: { translation: ar },
} as const;

const initialLang = readStoredLanguage();

if (!i18n.isInitialized) {
  void i18n.use(initReactI18next).init({
    resources,
    lng: initialLang,
    fallbackLng: 'en',
    interpolation: { escapeValue: false },
  });
}

applyDocumentLanguage(initialLang);

export function changeAppLanguage(lang: SupportedLanguage): void {
  void i18n.changeLanguage(lang);
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(LANGUAGE_STORAGE_KEY, lang);
    }
  } catch {
    /* ignore storage failures in restricted contexts */
  }
  applyDocumentLanguage(lang);
}

export default i18n;
