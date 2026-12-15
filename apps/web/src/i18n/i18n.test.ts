import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import i18n, {
  LANGUAGE_STORAGE_KEY,
  SUPPORTED_LANGUAGES,
  applyDocumentLanguage,
  changeAppLanguage,
  normalizeSupportedLanguage,
  resources,
} from './index';

function flattenKeys(obj: unknown, prefix = ''): Record<string, string> {
  const out: Record<string, string> = {};
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return out;
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k;
    if (typeof v === 'string') {
      out[key] = v;
    } else if (v && typeof v === 'object' && !Array.isArray(v)) {
      Object.assign(out, flattenKeys(v, key));
    }
  }
  return out;
}

describe('i18n bundle & RTL/LTR switching', () => {
  beforeEach(() => {
    localStorage.clear();
    changeAppLanguage('en');
  });

  afterEach(() => {
    localStorage.clear();
    changeAppLanguage('en');
  });

  it('maintains 100% recursive key parity with non-empty translations across en, de, fr, es, ar', () => {
    const enFlat = flattenKeys(resources.en.translation);
    const enKeys = Object.keys(enFlat).sort();
    expect(enKeys.length).toBeGreaterThan(100);

    for (const lang of SUPPORTED_LANGUAGES) {
      const flat = flattenKeys(resources[lang.code].translation);
      const keys = Object.keys(flat).sort();
      expect(keys, `key parity mismatch for ${lang.code}`).toEqual(enKeys);
      for (const k of keys) {
        expect(flat[k].trim().length, `empty value at ${lang.code}.${k}`).toBeGreaterThan(0);
      }
    }
  });

  it('switches documentElement.dir and lang synchronously for RTL (ar) and LTR (de/en)', () => {
    changeAppLanguage('ar');
    expect(document.documentElement.dir).toBe('rtl');
    expect(document.documentElement.lang).toBe('ar');
    expect(i18n.language).toBe('ar');
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('ar');

    changeAppLanguage('de');
    expect(document.documentElement.dir).toBe('ltr');
    expect(document.documentElement.lang).toBe('de');
    expect(i18n.language).toBe('de');
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('de');

    applyDocumentLanguage('ar');
    expect(document.documentElement.dir).toBe('rtl');
    expect(document.documentElement.lang).toBe('ar');
  });

  it('normalizes BCP-47 locales to supported languages or null', () => {
    expect(normalizeSupportedLanguage('de-AT')).toBe('de');
    expect(normalizeSupportedLanguage('de-DE')).toBe('de');
    expect(normalizeSupportedLanguage('ar-EG')).toBe('ar');
    expect(normalizeSupportedLanguage('ar-SA')).toBe('ar');
    expect(normalizeSupportedLanguage('fr_CA')).toBe('fr');
    expect(normalizeSupportedLanguage('es-MX')).toBe('es');
    expect(normalizeSupportedLanguage('en-AU')).toBe('en');
    expect(normalizeSupportedLanguage('ja')).toBeNull();
    expect(normalizeSupportedLanguage('')).toBeNull();
    expect(normalizeSupportedLanguage(null)).toBeNull();
  });
});
