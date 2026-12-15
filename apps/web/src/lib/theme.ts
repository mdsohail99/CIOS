// Theme: light / dark / system + palette, persisted in localStorage
// (spec §10). Theme choice lives under `cios-theme` (default 'system');
// palette lives under `cios-palette` (localStorage-only, v1 — no backend).
export type ThemeChoice = 'light' | 'dark' | 'system';
export type PaletteId = 'nordic-slate' | 'blue-slate' | 'cobalt-orange' | 'classic';
const THEME_KEY = 'cios-theme';
const PALETTE_KEY = 'cios-palette';
export function getStoredTheme(): ThemeChoice {
  const v = localStorage.getItem(THEME_KEY);
  return v === 'light' || v === 'dark' || v === 'system' ? v : 'system';
}
export function getStoredPalette(): PaletteId {
  const v = localStorage.getItem(PALETTE_KEY);
  if (v === 'nordic-slate' || v === 'blue-slate' || v === 'cobalt-orange' || v === 'classic') return v;
  // Default palette for fresh installs is Cobalt Orange (with System light/dark adaptation).
  return 'cobalt-orange';
}
export function resolveTheme(choice: ThemeChoice): 'light' | 'dark' {
  if (choice !== 'system') return choice;
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}
/** Page-background value per palette + resolved mode — used for the
    meta theme-color so the browser chrome matches the app canvas. */
const PAGE_BACKGROUND: Record<PaletteId, Record<'light' | 'dark', string>> = {
  'nordic-slate': { light: '#F8FAFC', dark: '#090D16' },
  'blue-slate': { light: '#F5F8FC', dark: '#0B1220' },
  'cobalt-orange': { light: '#F6F8FC', dark: '#0A1222' },
  classic: { light: '#F8FAFC', dark: '#0B1120' },
};
export function applyTheme(choice: ThemeChoice, palette: PaletteId = getStoredPalette()): void {
  localStorage.setItem(THEME_KEY, choice);
  localStorage.setItem(PALETTE_KEY, palette);
  const resolved = resolveTheme(choice);
  document.documentElement.classList.toggle('theme-dark', resolved === 'dark');
  document.documentElement.dataset.theme = resolved;
  document.documentElement.dataset.palette = palette;
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', PAGE_BACKGROUND[palette][resolved]);
}
export function initTheme(): ThemeChoice {
  const choice = getStoredTheme();
  applyTheme(choice, getStoredPalette());
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => applyTheme(getStoredTheme(), getStoredPalette()));
  return choice;
}
