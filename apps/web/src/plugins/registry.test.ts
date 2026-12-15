// Manifest↔plugin agreement test (sealed plugin packages, design §5.2).
// For every backend manifest with a non-null frontend.route, a frontend
// plugin with the same id declares that route, and vice versa; manifest
// frontend.page / feature_dir must equal the new plugin paths; a nav.icon
// key not in the app-shell ICONS map fails. Plus the design §3.1 guard:
// no apps/web/src/components/*.tsx file may be a bare re-export (all
// wave-1 shims must be gone at the end of wave 2).
//
// Manifests are read from the backend tree with node fs. They live at
// apps/api/src/plugins/<id>/manifest.json once wave-2a lands; until
// then they are still at apps/api/src/core/plugin_manifests/*.json —
// both locations are read (new location wins per id) so this test tracks
// the move instead of breaking on it.
import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync, existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { plugins } from './index';
import { ICONS } from '../components/app-shell';

interface Manifest {
  id: string;
  frontend: { route: string | null; page: string | null; feature_dir: string | null } | null;
  routes: Array<{ path: string; kind: string }>;
}

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..', '..');

function readManifests(dir: string): Manifest[] {
  if (!existsSync(dir)) return [];
  return readdirSync(dir)
    .filter((f) => f.endsWith('.json'))
    .map((f) => JSON.parse(readFileSync(path.join(dir, f), 'utf-8')) as Manifest);
}

function readPluginDirManifests(): Manifest[] {
  const dir = path.join(REPO_ROOT, 'apps/api/src/plugins');
  if (!existsSync(dir)) return [];
  return readdirSync(dir)
    .filter((d) => existsSync(path.join(dir, d, 'manifest.json')))
    .map((d) => JSON.parse(readFileSync(path.join(dir, d, 'manifest.json'), 'utf-8')) as Manifest);
}

function loadManifests(): Manifest[] {
  // New location wins per id; old location covers the pre-move tree.
  const byId = new Map<string, Manifest>();
  for (const m of readManifests(path.join(REPO_ROOT, 'apps/api/src/core/plugin_manifests'))) byId.set(m.id, m);
  for (const m of readPluginDirManifests()) byId.set(m.id, m);
  return [...byId.values()].sort((a, b) => a.id.localeCompare(b.id));
}

const manifests = loadManifests();

describe('plugin registry — manifest↔plugin agreement', () => {
  it('discovers one frontend plugin per backend manifest id', () => {
    expect(manifests.length).toBeGreaterThan(0);
    expect(plugins.map((p) => p.id).sort()).toEqual(manifests.map((m) => m.id).sort());
  });

  it('manifest UI routes agree with plugin routes in both directions', () => {
    for (const m of manifests) {
      const plugin = plugins.find((p) => p.id === m.id);
      expect(plugin, `no frontend plugin for manifest ${m.id}`).toBeDefined();
      const uiRoutes = m.routes.filter((r) => r.kind === 'ui').map((r) => r.path).sort();
      const pluginRoutes = (plugin?.routes ?? []).map((r) => r.path).sort();
      expect(pluginRoutes, `plugin ${m.id} routes`).toEqual(uiRoutes);
      if (m.frontend?.route != null) {
        expect(pluginRoutes, `plugin ${m.id} must declare frontend.route ${m.frontend.route}`).toContain(m.frontend.route);
      }
    }
  });

  it('manifest frontend.page / feature_dir point at the new plugin paths', () => {
    for (const m of manifests) {
      if (m.frontend?.page != null) {
        expect(m.frontend.page, `manifest ${m.id} frontend.page`).toBe(`apps/web/src/plugins/${m.id}/page.tsx`);
      } else {
        // No page (agent): the plugin must declare no UI routes either.
        expect(plugins.find((p) => p.id === m.id)?.routes ?? [], `plugin ${m.id} routes`).toEqual([]);
      }
      expect(m.frontend?.feature_dir, `manifest ${m.id} frontend.feature_dir`).toBe(
        `apps/web/src/plugins/${m.id}/hooks/`,
      );
    }
  });

  it('every nav entry has an icon key in the app-shell ICONS map', () => {
    for (const p of plugins) {
      if (!p.nav) continue;
      expect(p.nav.to.startsWith('/'), `plugin ${p.id} nav.to`).toBe(true);
      expect(Object.prototype.hasOwnProperty.call(ICONS, p.nav.icon), `plugin ${p.id} nav.icon ${p.nav.icon}`).toBe(true);
    }
  });

  it('every plugin directory has plugin.ts; every routed plugin has page.tsx', () => {
    for (const p of plugins) {
      const dir = path.join(REPO_ROOT, 'apps/web/src/plugins', p.id);
      expect(existsSync(path.join(dir, 'plugin.ts')), `plugins/${p.id}/plugin.ts`).toBe(true);
      if (p.routes.length > 0) {
        expect(existsSync(path.join(dir, 'page.tsx')), `plugins/${p.id}/page.tsx`).toBe(true);
      }
    }
  });
});

describe('design-system shims are gone (design §3.1)', () => {
  it('no apps/web/src/components/*.tsx file is a bare re-export', () => {
    const dir = path.join(REPO_ROOT, 'apps/web/src/components');
    const files = readdirSync(dir).filter((f) => f.endsWith('.tsx'));
    expect(files.length).toBeGreaterThan(0);
    for (const f of files) {
      const content = readFileSync(path.join(dir, f), 'utf-8');
      expect(content, `${f} must not be a bare re-export shim`).not.toMatch(
        /^\s*export\s+\*\s+from\s+['"]@cios\/design-system['"]/m,
      );
    }
  });

  it('the lib/format.ts and lib/skills.ts shims are deleted', () => {
    expect(existsSync(path.join(REPO_ROOT, 'apps/web/src/lib/format.ts'))).toBe(false);
    expect(existsSync(path.join(REPO_ROOT, 'apps/web/src/lib/skills.ts'))).toBe(false);
  });
});
