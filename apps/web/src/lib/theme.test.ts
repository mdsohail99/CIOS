/**
 * Theme engine unit tests (plan §3.7 checks 1–4): lib/theme.ts —
 * getStoredTheme / getStoredPalette / resolveTheme / applyTheme /
 * initTheme, plus the boot-script agreement test (check 4).
 *
 * Owner decisions encoded here (ADR-024):
 * - Four palettes: 'cobalt-orange' (default), 'nordic-slate',
 *   'blue-slate', 'classic'.
 * - Eight combinations; localStorage keys `cios-theme` + `cios-palette`.
 * - Fresh-install default: Cobalt Orange + System mode; a stored
 *   palette always wins over that rule.
 * - meta theme-color = the page background of the active combo.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
// Vitest serves transformed modules, so import.meta.url is not a file:
// URL here; resolve test-data files from the working directory instead
// (vitest runs from apps/web, where src/ and index.html live).
import {
  getStoredTheme,
  getStoredPalette,
  resolveTheme,
  applyTheme,
  initTheme,
  type PaletteId,
  type ThemeChoice,
} from './theme';

const PAGE_BG: Record<PaletteId, Record<'light' | 'dark', string>> = {
  'nordic-slate': { light: '#F8FAFC', dark: '#090D16' },
  'blue-slate': { light: '#F5F8FC', dark: '#0B1220' },
  'cobalt-orange': { light: '#F6F8FC', dark: '#0A1222' },
  classic: { light: '#F8FAFC', dark: '#0B1120' },
};
const PALETTES: PaletteId[] = ['nordic-slate', 'blue-slate', 'cobalt-orange', 'classic'];

beforeEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute('data-palette');
  document.documentElement.removeAttribute('data-theme');
  document.documentElement.classList.remove('theme-dark');
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', '');
});

afterEach(() => {
  vi.restoreAllMocks();
});

/** Controllable matchMedia stand-in (jsdom ships none). */
function installMatchMedia(dark: boolean) {
  const listeners = new Set<(e: { matches: boolean }) => void>();
  const mql = {
    matches: dark,
    media: '(prefers-color-scheme: dark)',
    addEventListener: vi.fn((_t: string, fn: (e: { matches: boolean }) => void) => { listeners.add(fn); }),
    removeEventListener: vi.fn((_t: string, fn: (e: { matches: boolean }) => void) => { listeners.delete(fn); }),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
    onchange: null,
  };
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: vi.fn(() => mql),
  });
  return {
    mql,
    /** Flip the OS preference and fire the registered change listeners. */
    setDark(next: boolean) {
      mql.matches = next;
      for (const fn of [...listeners]) fn({ matches: next });
    },
  };
}

describe('getStoredTheme', () => {
  it('defaults to system when nothing is stored', () => {
    expect(getStoredTheme()).toBe('system');
  });
  it.each(['light', 'dark', 'system'] as ThemeChoice[])('returns a stored %s choice', (v) => {
    localStorage.setItem('cios-theme', v);
    expect(getStoredTheme()).toBe(v);
  });
  it('falls back to system for an unknown stored value', () => {
    localStorage.setItem('cios-theme', 'banana');
    expect(getStoredTheme()).toBe('system');
  });
});

describe('getStoredPalette — Cobalt Orange default rule', () => {
  it('fresh user (both keys absent) gets Cobalt Orange', () => {
    expect(getStoredPalette()).toBe('cobalt-orange');
  });
  it.each(['light', 'dark', 'system', 'banana'] as const)(
    'existing user (stored theme %s, no palette) gets Cobalt Orange',
    (v) => {
      localStorage.setItem('cios-theme', v);
      expect(getStoredPalette()).toBe('cobalt-orange');
    },
  );
  it.each(PALETTES)('a stored palette %s always wins (no theme stored)', (p) => {
    localStorage.setItem('cios-palette', p);
    expect(getStoredPalette()).toBe(p);
  });
  it.each(PALETTES)('a stored palette %s always wins (theme stored too)', (p) => {
    localStorage.setItem('cios-theme', 'dark');
    localStorage.setItem('cios-palette', p);
    expect(getStoredPalette()).toBe(p);
  });
  it('an unknown stored palette falls back to Cobalt Orange, not to a crash', () => {
    localStorage.setItem('cios-palette', 'neon');
    expect(getStoredPalette()).toBe('cobalt-orange');
    localStorage.setItem('cios-theme', 'light');
    expect(getStoredPalette()).toBe('cobalt-orange');
  });
  it.each(PALETTES)('system mode adapts palette %s to OS dark and light preference', (p) => {
    installMatchMedia(true);
    applyTheme('system', p);
    expect(document.documentElement.dataset.palette).toBe(p);
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(document.documentElement.classList.contains('theme-dark')).toBe(true);

    installMatchMedia(false);
    applyTheme('system', p);
    expect(document.documentElement.dataset.palette).toBe(p);
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.classList.contains('theme-dark')).toBe(false);
  });
});

describe('resolveTheme', () => {
  it('light and dark resolve to themselves regardless of the OS', () => {
    installMatchMedia(true);
    expect(resolveTheme('light')).toBe('light');
    expect(resolveTheme('dark')).toBe('dark');
  });
  it('system follows prefers-color-scheme: dark', () => {
    installMatchMedia(true);
    expect(resolveTheme('system')).toBe('dark');
    installMatchMedia(false);
    expect(resolveTheme('system')).toBe('light');
  });
});

describe('applyTheme — all six combinations', () => {
  beforeEach(() => {
    let meta = document.querySelector('meta[name="theme-color"]');
    if (!meta) {
      meta = document.createElement('meta');
      meta.setAttribute('name', 'theme-color');
      document.head.appendChild(meta);
    }
  });

  it.each([
    ['nordic-slate', 'light'],
    ['nordic-slate', 'dark'],
    ['blue-slate', 'light'],
    ['blue-slate', 'dark'],
    ['cobalt-orange', 'light'],
    ['cobalt-orange', 'dark'],
    ['classic', 'light'],
    ['classic', 'dark'],
  ] as Array<[PaletteId, 'light' | 'dark']>)(
    '%s + %s sets data-palette, data-theme, the .theme-dark mirror and meta theme-color = page background',
    (palette, mode) => {
      installMatchMedia(false);
      applyTheme(mode, palette);
      const el = document.documentElement;
      expect(el.dataset.palette).toBe(palette);
      expect(el.dataset.theme).toBe(mode);
      expect(el.classList.contains('theme-dark')).toBe(mode === 'dark');
      expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe(
        PAGE_BG[palette][mode],
      );
      expect(localStorage.getItem('cios-theme')).toBe(mode);
      expect(localStorage.getItem('cios-palette')).toBe(palette);
    },
  );

  it('system choice resolves through matchMedia', () => {
    installMatchMedia(true);
    applyTheme('system', 'cobalt-orange');
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(document.documentElement.classList.contains('theme-dark')).toBe(true);
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#0A1222');
    installMatchMedia(false);
    applyTheme('system', 'cobalt-orange');
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.classList.contains('theme-dark')).toBe(false);
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#F6F8FC');
  });

  it('applyTheme with no palette argument keeps the stored palette', () => {
    installMatchMedia(false);
    localStorage.setItem('cios-palette', 'classic');
    applyTheme('dark');
    expect(document.documentElement.dataset.palette).toBe('classic');
    expect(document.documentElement.dataset.theme).toBe('dark');
  });
});

describe('initTheme — live system changes', () => {
  it('applies the stored choice + palette and returns the choice', () => {
    const media = installMatchMedia(false);
    localStorage.setItem('cios-theme', 'system');
    localStorage.setItem('cios-palette', 'cobalt-orange');
    expect(initTheme()).toBe('system');
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.dataset.palette).toBe('cobalt-orange');
    expect(media.mql.addEventListener).toHaveBeenCalledWith('change', expect.any(Function));
  });

  it('an OS switch mid-session re-resolves without a reload (system choice)', () => {
    const media = installMatchMedia(false);
    localStorage.setItem('cios-theme', 'system');
    localStorage.setItem('cios-palette', 'blue-slate');
    initTheme();
    expect(document.documentElement.dataset.theme).toBe('light');
    media.setDark(true);
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(document.documentElement.classList.contains('theme-dark')).toBe(true);
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#0B1220');
    media.setDark(false);
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.classList.contains('theme-dark')).toBe(false);
  });

  it('an OS switch does not move an explicit light/dark choice', () => {
    const media = installMatchMedia(false);
    localStorage.setItem('cios-theme', 'light');
    localStorage.setItem('cios-palette', 'classic');
    initTheme();
    media.setDark(true);
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.dataset.palette).toBe('classic');
  });
});

describe('boot-script agreement (plan §3.7 check 4)', () => {
  const themeSrc = readFileSync(join(process.cwd(), 'src/lib/theme.ts'), 'utf8');
  const indexHtml = readFileSync(join(process.cwd(), 'index.html'), 'utf8');
  const bootScript = readFileSync(join(process.cwd(), 'public/theme-init.js'), 'utf8');

  it('index.html loads external /theme-init.js with zero inline scripts (strict CSP)', () => {
    expect(indexHtml).toContain('<script src="/theme-init.js"></script>');
    const scripts = [...indexHtml.matchAll(/<script([^>]*)>([\s\S]*?)<\/script>/g)];
    expect(scripts.length).toBeGreaterThan(0);
    for (const [, attrs, body] of scripts) {
      expect(attrs).toMatch(/\bsrc=/);
      expect(body.trim()).toBe('');
    }
  });

  it('the boot script exists and reads the same two keys as lib/theme.ts', () => {
    expect(bootScript.length).toBeGreaterThan(0);
    for (const key of ['cios-theme', 'cios-palette']) {
      expect(themeSrc).toContain(`'${key}'`);
      expect(bootScript).toContain(`'${key}'`);
    }
  });

  it('the boot script applies the same Cobalt Orange default rule', () => {
    expect(bootScript).toContain("palette = 'cobalt-orange';");
    expect(themeSrc).toContain("return 'cobalt-orange';");
  });

  it('the boot script sets the same attributes and the same page-background values', () => {
    for (const attr of ['data-palette', 'data-theme', 'theme-dark']) {
      expect(bootScript).toContain(attr);
    }
    expect(bootScript).toContain('theme-color');
    // Parse the per-combo page-background map out of both files and
    // compare them value for value.
    const parseBg = (src: string) => {
      const out: Record<string, Record<string, string>> = {};
      const re = /['"]?(nordic-slate|blue-slate|cobalt-orange|classic)['"]?:\s*\{\s*light:\s*'(#[0-9A-Fa-f]{6})',\s*dark:\s*'(#[0-9A-Fa-f]{6})'\s*\}/g;
      for (const m of src.matchAll(re)) out[m[1]] = { light: m[2], dark: m[3] };
      return out;
    };
    const fromTheme = parseBg(themeSrc);
    const fromBoot = parseBg(bootScript);
    expect(Object.keys(fromBoot).sort()).toEqual(['blue-slate', 'classic', 'cobalt-orange', 'nordic-slate']);
    expect(fromBoot).toEqual(fromTheme);
    expect(fromBoot).toEqual({
      'nordic-slate': { light: '#F8FAFC', dark: '#090D16' },
      'blue-slate': { light: '#F5F8FC', dark: '#0B1220' },
      'cobalt-orange': { light: '#F6F8FC', dark: '#0A1222' },
      classic: { light: '#F8FAFC', dark: '#0B1120' },
    });
  });

  it('the boot script resolves system mode through the same media query', () => {
    expect(bootScript).toContain("matchMedia('(prefers-color-scheme: dark)')");
    expect(themeSrc).toContain("matchMedia('(prefers-color-scheme: dark)')");
  });
});
