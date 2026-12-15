import { useEffect, useRef } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../lib/api';
import { hasInstallToken, useAppStore } from '../store/app-store';
import i18n, { changeAppLanguage, normalizeSupportedLanguage, type SupportedLanguage } from '../i18n';

/**
 * Auth gate (Wave 5 QA NEW-1): authenticated fetches must not run on an
 * unauthenticated `/login` load. Uses `/auth/me`-backed Zustand session
 * state for browser cookie sessions. `cios-install-token` is an
 * e2e/dev shim only (see `tests/e2e/fixtures.ts`); the packaged app
 * authenticates with the HttpOnly cookie from sign-up.
 */
export function hasAuthToken(): boolean {
  return useAppStore.getState().user !== null || hasInstallToken();
}

/**
 * Fetches Settings and the user's Profiles once on app load and stores
 * them globally, so apply mode and active profile survive full page loads.
 * Also syncs supported backend `locale` (`en`/`de`/`fr`/`es`/`ar`) to i18n + RTL.
 * Skipped entirely while unauthenticated.
 */
export function SettingsLoader() {
  const user = useAppStore((s) => s.user);
  const setSettings = useAppStore((s) => s.setSettings);
  const setAutoStopped = useAppStore((s) => s.setAutoStopped);
  const setActiveProfile = useAppStore((s) => s.setActiveProfile);
  const lastSyncedLocaleRef = useRef<SupportedLanguage | null>(null);
  const authed = user !== null || hasInstallToken();
  const q = useQuery({
    queryKey: ['settings'],
    queryFn: () => api.getSettings(),
    retry: false,
    enabled: authed,
  });
  const profilesQ = useQuery({
    queryKey: ['profiles'],
    queryFn: () => api.listProfiles?.() ?? Promise.resolve([]),
    retry: false,
    enabled: authed && typeof api.listProfiles === 'function',
  });
  useEffect(() => {
    if (q.data) {
      setSettings(q.data);
      setAutoStopped(q.data.autoStopped);
      const supported = normalizeSupportedLanguage(q.data.locale);
      if (supported && supported !== lastSyncedLocaleRef.current) {
        lastSyncedLocaleRef.current = supported;
        if (i18n.language !== supported) {
          changeAppLanguage(supported);
        }
      }
    }
  }, [q.data, setSettings, setAutoStopped]);
  useEffect(() => {
    if (profilesQ.data && profilesQ.data.length > 0) {
      const active = profilesQ.data.find((p) => p.isActive) ?? profilesQ.data[0];
      setActiveProfile(active);
    }
  }, [profilesQ.data, setActiveProfile]);
  return null;
}
