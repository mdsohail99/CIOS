/**
 * Automated contrast matrix (plan §3.7 check 5, WCAG 2.2 AA).
 *
 * The token values asserted here are the REAL implemented values: this
 * file parses the six token blocks out of apps/web/src/index.css
 * (comments stripped first, so a comment mentioning another block can
 * never mis-assign a block) and computes WCAG contrast ratios from
 * them. Nothing below is a hand-copied table that could drift from
 * the stylesheet — the expected-value assertions pin the corrected
 * values, and the matrix asserts the ratios.
 *
 * Owner decisions encoded (ADR-024, plan §9 / Q3 / Q4):
 * - Blue Slate light muted #52677F (not the PDF's #71839A); Cobalt
 *   Orange light muted #5B6B80 (not #718198).
 * - Orange CTA: dark text #152B49 on #E97824 resting (4.87:1), never
 *   white; hover #B45309 + WHITE text (5.02:1) — the PDF's #C95F16
 *   hover fails with both white (4.09:1) and dark (3.48:1).
 * - Light chip foregrounds (Q4): success #126B49, warning #8A5410,
 *   error #B03338.
 * - Classic is verbatim Charcoal+Lime: its light chips keep the
 *   pre-existing failures (success 3.00:1, error 3.95:1, info 3.29:1).
 *   Those are RECORDED here, not asserted as passing — Classic is
 *   excluded from the AA assertions by design.
 */
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const CSS_PATH = join(process.cwd(), 'src/index.css');
const cssRaw = readFileSync(CSS_PATH, 'utf8');
// Strip comments BEFORE parsing: the Classic header comment mentions
// ":root" and "Blue Slate", which would mis-assign its block.
const css = cssRaw.replace(/\/\*[\s\S]*?\*\//g, '');

type Combo =
  | 'nordic-slate-light'
  | 'nordic-slate-dark'
  | 'blue-slate-light'
  | 'blue-slate-dark'
  | 'cobalt-orange-light'
  | 'cobalt-orange-dark'
  | 'classic-light'
  | 'classic-dark';
type TokenMap = Record<string, string>;

function parseTokens(): Record<Combo, TokenMap> {
  const out = {} as Record<Combo, TokenMap>;
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const sel = m[1].trim();
    const decls: TokenMap = {};
    for (const d of m[2].matchAll(/--color-([\w-]+):\s*([^;]+);/g)) decls[d[1]] = d[2].trim();
    if (Object.keys(decls).length === 0) continue;
    let key: Combo | null = null;
    if (sel.includes('nordic-slate') && sel.includes('light')) key = 'nordic-slate-light';
    else if (sel.includes('nordic-slate') && sel.includes('dark')) key = 'nordic-slate-dark';
    else if (sel.includes('blue-slate') && sel.includes('light')) key = 'blue-slate-light';
    else if (sel.includes('blue-slate') && sel.includes('dark')) key = 'blue-slate-dark';
    else if (sel.includes('cobalt-orange') && sel.includes('light')) key = 'cobalt-orange-light';
    else if (sel.includes('cobalt-orange') && sel.includes('dark')) key = 'cobalt-orange-dark';
    else if (sel.includes('classic') && sel.includes('light')) key = 'classic-light';
    else if (sel.includes('classic') && sel.includes('dark')) key = 'classic-dark';
    if (key) out[key] = decls;
  }
  return out;
}
const TOKENS = parseTokens();

/** Resolve `var(--color-x)` aliases to their final hex value. */
function resolve(map: TokenMap, name: string, seen = new Set<string>()): string {
  const v = map[name];
  expect(v, `token --color-${name} must exist`).toBeDefined();
  const ref = /^var\(--color-([\w-]+)\)$/.exec(v!);
  if (!ref) return v!;
  expect(seen.has(name), `token alias cycle at --color-${name}`).toBe(false);
  seen.add(name);
  return resolve(map, ref[1], seen);
}

function luminance(hex: string): number {
  const h = hex.replace('#', '');
  const [r, g, b] = [0, 2, 4].map((i) => {
    const v = parseInt(h.slice(i, i + 2), 16) / 255;
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function ratio(fg: string, bg: string): number {
  const a = luminance(fg);
  const b = luminance(bg);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}
function pairRatio(map: TokenMap, fg: string, bg: string): number {
  return ratio(resolve(map, fg), resolve(map, bg));
}

const AA = 4.5;
const AA_COMBOS: Combo[] = [
  'nordic-slate-light',
  'nordic-slate-dark',
  'blue-slate-light',
  'blue-slate-dark',
  'cobalt-orange-light',
  'cobalt-orange-dark',
];

/** [foreground token, background token] — every pair must be >= 4.5:1.
 * Sidebar-text-muted is asserted on the sidebar background and on
 * hover only: those are the surfaces inactive (muted) nav items
 * actually sit on. An ACTIVE nav item renders sidebar-text (white),
 * never muted — see the recorded-not-rendered check below — so
 * muted-on-active is not a rendered pair. */
const MATRIX: Array<[string, string]> = [
  ['text-heading', 'page-background'],
  ['text-primary', 'page-background'],
  ['text-secondary', 'page-background'],
  ['text-heading', 'surface'],
  ['text-primary', 'surface'],
  ['text-secondary', 'surface'],
  ['on-primary', 'primary'],
  ['on-primary', 'primary-hover'],
  ['on-accent', 'accent'],
  ['on-accent-hover', 'accent-hover'],
  ['sidebar-text', 'sidebar'],
  ['sidebar-text-muted', 'sidebar'],
  ['sidebar-text', 'sidebar-hover'],
  ['sidebar-text-muted', 'sidebar-hover'],
  ['sidebar-text', 'sidebar-active'],
  ['sidebar-active-text', 'sidebar-active'],
  ['success', 'success-bg'],
  ['warning', 'warning-bg'],
  ['error', 'error-bg'],
  ['info', 'info-bg'],
  ['pending', 'pending-bg'],
];

describe('token blocks', () => {
  it('all eight combinations exist with a full token set', () => {
    expect(Object.keys(TOKENS).sort()).toEqual([
      'blue-slate-dark',
      'blue-slate-light',
      'classic-dark',
      'classic-light',
      'cobalt-orange-dark',
      'cobalt-orange-light',
      'nordic-slate-dark',
      'nordic-slate-light',
    ]);
    const required = [
      'primary', 'primary-hover', 'primary-border', 'accent', 'accent-hover',
      'on-primary', 'on-accent', 'on-accent-hover', 'page-background',
      'surface', 'surface-muted', 'sidebar', 'sidebar-hover', 'sidebar-active',
      'sidebar-text', 'sidebar-text-muted', 'text-heading', 'text-primary',
      'text-secondary', 'border', 'success', 'success-bg', 'warning',
      'warning-bg', 'error', 'error-bg', 'info', 'info-bg', 'pending',
      'pending-bg', 'focus', 'overlay',
    ];
    for (const combo of Object.keys(TOKENS) as Combo[]) {
      for (const t of required) {
        expect(TOKENS[combo][t], `${combo} is missing --color-${t}`).toBeDefined();
      }
    }
  });

  it('encodes the §9 corrections, not the PDF failing values', () => {
    // Light muted: Blue Slate #52677F / Cobalt Orange #5B6B80.
    expect(resolve(TOKENS['blue-slate-light'], 'text-secondary')).toBe('#52677f');
    expect(resolve(TOKENS['cobalt-orange-light'], 'text-secondary')).toBe('#5b6b80');
    expect(css).not.toMatch(/--color-text-secondary:\s*#71839a/i);
    expect(css).not.toMatch(/--color-text-secondary:\s*#718198/i);
    // Orange CTA: dark text resting, never white in light mode.
    expect(resolve(TOKENS['cobalt-orange-light'], 'on-accent')).toBe('#152b49');
    expect(resolve(TOKENS['cobalt-orange-light'], 'accent')).toBe('#e97824');
    // Orange hover is #B45309 (Q3); the PDF's #C95F16 must not appear
    // as an accent-hover value anywhere.
    expect(resolve(TOKENS['cobalt-orange-light'], 'accent-hover')).toBe('#b45309');
    expect(resolve(TOKENS['cobalt-orange-light'], 'on-accent-hover')).toBe('#ffffff');
    expect(css).not.toMatch(/--color-accent-hover:\s*#c95f16/i);
  });

  it('encodes the Q4 darkened light chip foregrounds in both new palettes', () => {
    for (const combo of ['blue-slate-light', 'cobalt-orange-light'] as Combo[]) {
      expect(resolve(TOKENS[combo], 'success')).toBe('#126b49');
      expect(resolve(TOKENS[combo], 'warning')).toBe('#8a5410');
      expect(resolve(TOKENS[combo], 'error')).toBe('#b03338');
    }
  });

  it('page backgrounds match the boot-script / theme.ts map per combo', () => {
    expect(resolve(TOKENS['nordic-slate-light'], 'page-background')).toBe('#f8fafc');
    expect(resolve(TOKENS['nordic-slate-dark'], 'page-background')).toBe('#090d16');
    expect(resolve(TOKENS['blue-slate-light'], 'page-background')).toBe('#f5f8fc');
    expect(resolve(TOKENS['blue-slate-dark'], 'page-background')).toBe('#0b1220');
    expect(resolve(TOKENS['cobalt-orange-light'], 'page-background')).toBe('#f6f8fc');
    expect(resolve(TOKENS['cobalt-orange-dark'], 'page-background')).toBe('#0a1222');
    expect(resolve(TOKENS['classic-light'], 'page-background')).toBe('#f8fafc');
    expect(resolve(TOKENS['classic-dark'], 'page-background')).toBe('#0b1120');
  });

  it('focus ring is --color-primary-border per combo (Q8)', () => {
    for (const combo of Object.keys(TOKENS) as Combo[]) {
      expect(resolve(TOKENS[combo], 'focus')).toBe(resolve(TOKENS[combo], 'primary-border'));
    }
  });

  it('overlay token is the same translucent black in every combo', () => {
    for (const combo of Object.keys(TOKENS) as Combo[]) {
      expect(TOKENS[combo]['overlay']).toBe('rgba(0, 0, 0, 0.5)');
    }
  });

  it('Classic is verbatim Charcoal+Lime (spot checks)', () => {
    expect(resolve(TOKENS['classic-light'], 'primary')).toBe('#111827');
    expect(resolve(TOKENS['classic-light'], 'accent')).toBe('#84cc16');
    expect(resolve(TOKENS['classic-dark'], 'accent')).toBe('#a3e635');
  });
});

describe('contrast matrix — Blue Slate + Cobalt Orange, light + dark (AA >= 4.5:1)', () => {
  for (const combo of AA_COMBOS) {
    for (const [fg, bg] of MATRIX) {
      it(`${combo}: --color-${fg} on --color-${bg}`, () => {
        const r = pairRatio(TOKENS[combo], fg, bg);
        expect(r, `${combo} ${fg} (${resolve(TOKENS[combo], fg)}) on ${bg} (${resolve(TOKENS[combo], bg)}) = ${r.toFixed(2)}:1`).toBeGreaterThanOrEqual(AA);
      });
    }
  }
});

describe('spot-checked ratios for the corrected values', () => {
  it('orange CTA resting #152B49 on #E97824 is 4.87:1', () => {
    expect(ratio('#152b49', '#e97824')).toBeCloseTo(4.87, 1);
  });
  it('orange CTA hover white on #B45309 is 5.02:1 (Q3)', () => {
    expect(ratio('#ffffff', '#b45309')).toBeCloseTo(5.02, 1);
  });
  it('the PDF hover #C95F16 fails with both white and dark text (why Q3 exists)', () => {
    expect(ratio('#ffffff', '#c95f16')).toBeLessThan(4.5);
    expect(ratio('#152b49', '#c95f16')).toBeLessThan(4.5);
  });
  it('Q4 light chip foregrounds pass on their chip backgrounds', () => {
    expect(ratio('#126b49', '#e7f5ee')).toBeCloseTo(5.8, 1);
    expect(ratio('#8a5410', '#fff4de')).toBeCloseTo(5.73, 1);
    expect(ratio('#b03338', '#fcebec')).toBeCloseTo(5.4, 1);
  });
  it('corrected light muted values pass on page background', () => {
    expect(ratio('#52677f', '#f5f8fc')).toBeGreaterThanOrEqual(4.5);
    expect(ratio('#5b6b80', '#f6f8fc')).toBeGreaterThanOrEqual(4.5);
  });
});

describe('Classic light chips — known pre-existing failures, recorded not asserted as passing', () => {
  it('records the failing ratios (verbatim Charcoal+Lime values)', () => {
    const map = TOKENS['classic-light'];
    expect(pairRatio(map, 'success', 'success-bg')).toBeCloseTo(3.0, 1);
    expect(pairRatio(map, 'error', 'error-bg')).toBeCloseTo(3.95, 1);
    expect(pairRatio(map, 'info', 'info-bg')).toBeCloseTo(3.29, 1);
    expect(pairRatio(map, 'success', 'success-bg')).toBeLessThan(AA);
    expect(pairRatio(map, 'error', 'error-bg')).toBeLessThan(AA);
    expect(pairRatio(map, 'info', 'info-bg')).toBeLessThan(AA);
  });
  it('Classic light warning + pending chips do pass', () => {
    const map = TOKENS['classic-light'];
    expect(pairRatio(map, 'warning', 'warning-bg')).toBeGreaterThanOrEqual(AA);
    expect(pairRatio(map, 'pending', 'pending-bg')).toBeGreaterThanOrEqual(AA);
  });
  it('Classic dark passes the whole matrix', () => {
    for (const [fg, bg] of MATRIX) {
      expect(pairRatio(TOKENS['classic-dark'], fg, bg)).toBeGreaterThanOrEqual(AA);
    }
  });
});

describe('sidebar muted text on the active background — recorded, not rendered', () => {
  it('Blue Slate light muted on sidebar-active is 4.13:1 (below AA) but never renders: active nav items use white sidebar-text', () => {
    // app-shell.tsx: the active NavLink uses text-[var(--color-sidebar-text)]
    // (white, 6.12:1 on #2563A8 — asserted in the matrix above); muted text
    // only ever appears on inactive items (sidebar bg / hover). Recorded
    // here so a future component that does render muted-on-active is caught
    // by the value, not silently blessed.
    expect(pairRatio(TOKENS['blue-slate-light'], 'sidebar-text-muted', 'sidebar-active')).toBeCloseTo(4.13, 1);
    expect(pairRatio(TOKENS['blue-slate-light'], 'sidebar-text-muted', 'sidebar-active')).toBeLessThan(AA);
  });
});

describe('disabled + focus + reduced-motion + color-scheme rules in the stylesheet', () => {
  it('disabled buttons/inputs use 50% opacity + not-allowed cursor, no invented colours', () => {
    expect(cssRaw).toMatch(/\.btn-primary:disabled[^{]*\{[^}]*opacity:\s*0\.5;\s*cursor:\s*not-allowed/s);
    expect(cssRaw).toMatch(/:focus-visible\s*\{[^}]*outline:\s*3px solid var\(--color-focus\)/s);
  });
  it('ico-pop disables transform animations under prefers-reduced-motion: reduce', () => {
    expect(cssRaw).toMatch(/@media\s*\(prefers-reduced-motion:\s*reduce\)[\s\S]*?\.ico-pop[\s\S]*?transform:\s*none/s);
  });
  it('sets native color-scheme light and dark without overriding OS scrollbars', () => {
    expect(cssRaw).toContain('color-scheme: light;');
    expect(cssRaw).toContain('color-scheme: dark;');
    expect(cssRaw).not.toContain('::-webkit-scrollbar');
  });
});
