// Frontend plugin registry (sealed plugin packages, design §5.2).
//
// Build-time static discovery: adding a `plugins/<new-id>/plugin.ts`
// directory registers the section with no edit to any shared file.
// No generated registry file; the manifest↔plugin agreement test
// (registry.test.ts) is what keeps the two sides in sync.
import type { ComponentType, ReactElement } from 'react';
import { useEffect, useSyncExternalStore } from 'react';
import { useLocation } from 'react-router-dom';
import { api } from '../lib/api';
import { hasInstallToken, useAppStore } from '../store/app-store';

export interface PluginRoute {
  path: string;
  element: ReactElement;
}

export interface PluginNav {
  to: string;
  label: string;
  /** Key into the app-shell ICONS map (registry test asserts it exists). */
  icon: string;
  end?: boolean;
  /**
   * Explicit nav position (design §5.2 CORRECTION): the registry sort
   * (by plugin id) does NOT govern nav order — app-shell sorts nav
   * entries by `order`. Plugins without an `order` go last, sorted by id.
   * Preserved pre-repackaging order: Dashboard 0, Jobs 1, Applications 2,
   * Resume 3, Interview 4, Skills 5, Settings 6, Activity 7.
   */
  order?: number;
}

export interface PluginRegistration {
  id: string;
  routes: PluginRoute[];
  nav?: PluginNav;
  /** Optional panel docked outside the route tree (agent only). */
  dockedPanel?: ComponentType;
}

const modules = import.meta.glob('./*/plugin.ts', { eager: true });
export const plugins: PluginRegistration[] = Object.values(modules)
  .map((m) => (m as { plugin: PluginRegistration }).plugin)
  .sort((a, b) => a.id.localeCompare(b.id));

// -- Feature-flag (enabled) state ---------------------------------------
// Read from the existing GET /api/v1/plugins endpoint — the same list
// the Settings page already uses for its toggles. One shared fetch for
// the whole shell: app-shell, App (agent panel) and PluginGate all read
// this store, so a toggle is reflected everywhere at once. `null` means
// "not loaded yet" (or the backend is unreachable): callers treat that
// as all-enabled, exactly as before toggles were enforced, so a failed
// fetch can never hide the nav. Refetched on navigation, so toggling a
// plugin in Settings takes effect as soon as the user moves elsewhere.
let cachedEnabled: Record<string, boolean> | null = null;
let enabledInFlight: Promise<void> | null = null;
const enabledListeners = new Set<() => void>();

function notifyEnabledListeners(): void {
  enabledListeners.forEach((l) => l());
}

/**
 * Auth gate (Wave 5 QA NEW-1): the plugins fetch is an authenticated
 * call, so it must not run on an unauthenticated `/login` load. Uses
 * `/auth/me`-backed session state for browser cookie sessions.
 * `cios-install-token` is an e2e/dev shim only (see `tests/e2e/fixtures.ts`).
 */
function hasAuthSession(): boolean {
  return useAppStore.getState().user !== null || hasInstallToken();
}

export function refreshPluginEnabled(): Promise<void> {
  if (!hasAuthSession()) return Promise.resolve();
  if (enabledInFlight) return enabledInFlight;
  enabledInFlight = api.listPlugins()
    .then((rows) => {
      cachedEnabled = Object.fromEntries(rows.map((r) => [r.pluginId, r.enabled]));
      notifyEnabledListeners();
    })
    .catch(() => { /* backend unreachable — keep last known (or all-enabled) state */ })
    .finally(() => { enabledInFlight = null; });
  return enabledInFlight;
}

/** Test-only: drop the shared enabled state so a test can re-seed it. */
export function resetPluginEnabledCache(): void {
  cachedEnabled = null;
  enabledInFlight = null;
  notifyEnabledListeners();
}

export function usePluginEnabled(): Record<string, boolean> | null {
  const { pathname } = useLocation();
  const userId = useAppStore((s) => s.user?.id ?? null);
  const enabled = useSyncExternalStore(
    (onChange) => {
      enabledListeners.add(onChange);
      if (cachedEnabled === null) void refreshPluginEnabled();
      return () => { enabledListeners.delete(onChange); };
    },
    () => cachedEnabled,
  );
  useEffect(() => { void refreshPluginEnabled(); }, [pathname, userId]);
  return enabled;
}
