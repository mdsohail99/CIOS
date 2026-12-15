// Performance budgets — bundle-size gate (see docs/performance-budgets.md).
//
// Enforced against the production build output in apps/web/dist/assets/.
// Run `npm run build` first; when dist/ is absent the size assertions
// skip (with a warning) instead of failing a build-less `npm test`.
// Budgets are repo policy with ~25% headroom over the 2026-11-30 build
// (JS 315,206 B raw / 92,314 B gzip; CSS 17,798 B raw / 4,576 B gzip).
// Raise a budget only with a recorded decision — never silently.
import { describe, it, expect } from 'vitest';
import { existsSync, readdirSync, statSync, readFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { gzipSync } from 'node:zlib';

// 2026-12-03 Phase 0 Section 0.4 decision: raised cssRawBytes 30_000 -> 45_000
// for the 4-palette (8-combo) Nordic Slate theme engine token blocks (~12.5 kB
// raw) + 4-tier button hierarchy; cssGzipBytes (10_000) and
// initialJsCssGzipBytes (130_000) stay unchanged (~7.5 kB CSS gzip).
// 2026-12-15 Settings UX overhaul decision: raised cssRawBytes 45_000 -> 48_000
// (~45.6 kB raw / ~9.0 kB gzip) to accommodate Windows 11-style palette mockup
// utilities and Adzuna/Settings UI utilities; gzip caps remain unchanged.
export const BUNDLE_BUDGETS = {
  jsRawBytes: 400_000,
  jsGzipBytes: 120_000,
  cssRawBytes: 48_000,
  cssGzipBytes: 10_000,
  initialJsCssGzipBytes: 130_000,
} as const;

const DIST_ASSETS = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'dist', 'assets');

function largestAsset(ext: string): { name: string; raw: number; gzip: number } | null {
  if (!existsSync(DIST_ASSETS)) return null;
  const files = readdirSync(DIST_ASSETS).filter((f) => f.endsWith(ext));
  if (files.length === 0) return null;
  let best: { name: string; raw: number; gzip: number } | null = null;
  for (const f of files) {
    const buf = readFileSync(join(DIST_ASSETS, f));
    const entry = { name: f, raw: buf.length, gzip: gzipSync(buf).length };
    if (!best || entry.raw > best.raw) best = entry;
  }
  return best;
}

describe('Performance budgets (docs/performance-budgets.md)', () => {
  it('budget constants are sane and ordered (gzip < raw)', () => {
    expect(BUNDLE_BUDGETS.jsGzipBytes).toBeLessThan(BUNDLE_BUDGETS.jsRawBytes);
    expect(BUNDLE_BUDGETS.cssGzipBytes).toBeLessThan(BUNDLE_BUDGETS.cssRawBytes);
    // The combined cap must be no looser than the sum of the parts.
    expect(BUNDLE_BUDGETS.initialJsCssGzipBytes).toBeLessThanOrEqual(
      BUNDLE_BUDGETS.jsGzipBytes + BUNDLE_BUDGETS.cssGzipBytes,
    );
    for (const v of Object.values(BUNDLE_BUDGETS)) expect(v).toBeGreaterThan(0);
  });

  it('main JS bundle is within budget', () => {
    const js = largestAsset('.js');
    if (!js) {
      console.warn('performance-budgets: dist/ not built — JS budget NOT checked. Run `npm run build` first.');
      return;
    }
    expect(js.raw, `${js.name} raw ${js.raw} B`).toBeLessThanOrEqual(BUNDLE_BUDGETS.jsRawBytes);
    expect(js.gzip, `${js.name} gzip ${js.gzip} B`).toBeLessThanOrEqual(BUNDLE_BUDGETS.jsGzipBytes);
  });

  it('main CSS bundle is within budget', () => {
    const css = largestAsset('.css');
    if (!css) {
      console.warn('performance-budgets: dist/ not built — CSS budget NOT checked. Run `npm run build` first.');
      return;
    }
    expect(css.raw, `${css.name} raw ${css.raw} B`).toBeLessThanOrEqual(BUNDLE_BUDGETS.cssRawBytes);
    expect(css.gzip, `${css.name} gzip ${css.gzip} B`).toBeLessThanOrEqual(BUNDLE_BUDGETS.cssGzipBytes);
  });

  it('initial JS + CSS gzip combined is within budget', () => {
    const js = largestAsset('.js');
    const css = largestAsset('.css');
    if (!js || !css) {
      console.warn('performance-budgets: dist/ not built — combined budget NOT checked. Run `npm run build` first.');
      return;
    }
    const total = js.gzip + css.gzip;
    expect(total, `JS gzip ${js.gzip} + CSS gzip ${css.gzip} = ${total} B`)
      .toBeLessThanOrEqual(BUNDLE_BUDGETS.initialJsCssGzipBytes);
  });

  it('dist assets exist and are non-trivial (guards against an empty build passing silently)', () => {
    if (!existsSync(DIST_ASSETS)) {
      console.warn('performance-budgets: dist/ not built — skipping asset-presence check.');
      return;
    }
    const files = readdirSync(DIST_ASSETS).filter((f) => f.endsWith('.js') || f.endsWith('.css'));
    expect(files.length).toBeGreaterThan(0);
    // Route-level code-splitting produces legitimate sub-1 KB shared
    // chunks (e.g. a 969 B formatting helper), so the per-file floor is
    // 100 B, not 1 KB — the floor only guards against empty outputs.
    // The binding size limits are the budget assertions above.
    for (const f of files) expect(statSync(join(DIST_ASSETS, f)).size).toBeGreaterThan(100);
  });
});
