import { create } from 'zustand';
import type { Profile, Settings, User } from '../lib/types';
import { getStoredPalette, getStoredTheme, type PaletteId, type ThemeChoice } from '../lib/theme';

export type { PaletteId, ThemeChoice };

export function hasInstallToken(): boolean {
  if (!import.meta.env.DEV) return false;
  try {
    return localStorage.getItem('cios-install-token') !== null;
  } catch {
    return false;
  }
}

export function clearLegacyJwtTokens(): void {
  try {
    localStorage.removeItem('cios-access-token');
    localStorage.removeItem('cios-refresh-token');
  } catch { /* storage unavailable */ }
}

interface AppState {
  theme: ThemeChoice;
  setTheme: (t: ThemeChoice) => void;
  palette: PaletteId;
  setPalette: (p: PaletteId) => void;
  agentOpen: boolean;
  setAgentOpen: (open: boolean) => void;
  user: User | null;
  authChecked: boolean;
  setAuthUser: (u: User | null) => void;
  clearAuth: () => void;
  settings: Settings | null;
  setSettings: (s: Settings | null) => void;
  activeProfile: Profile | null;
  setActiveProfile: (p: Profile | null) => void;
  /** Instant stop: halts Auto mode immediately (spec §4/§16). Persists via Settings PATCH. */
  autoStopped: boolean;
  setAutoStopped: (v: boolean) => void;
  /** Prompt queued by another surface (Settings, resume import) for the Assistant
   * to send as soon as the panel is open. Consumed once, then cleared. */
  pendingAgentPrompt: string | null;
  openAgentWithPrompt: (prompt: string) => void;
  clearPendingAgentPrompt: () => void;
  /** Interactive Spotlight Product Tour state. */
  tourOpen: boolean;
  startTour: () => void;
  closeTour: () => void;
}
export const useAppStore = create<AppState>()((set) => ({
  theme: getStoredTheme(),
  setTheme: (theme) => set({ theme }),
  palette: getStoredPalette(),
  setPalette: (palette) => set({ palette }),
  agentOpen: false,
  setAgentOpen: (agentOpen) => set({ agentOpen }),
  user: null,
  authChecked: false,
  setAuthUser: (user) => set({ user, authChecked: true }),
  clearAuth: () => {
    clearLegacyJwtTokens();
    set({ user: null, authChecked: true, settings: null, activeProfile: null, autoStopped: false, pendingAgentPrompt: null, tourOpen: false });
  },
  settings: null,
  setSettings: (settings) => set({ settings }),
  activeProfile: null,
  setActiveProfile: (activeProfile) => set({ activeProfile }),
  autoStopped: false,
  setAutoStopped: (autoStopped) => set({ autoStopped }),
  pendingAgentPrompt: null,
  openAgentWithPrompt: (prompt) => set({ agentOpen: true, pendingAgentPrompt: prompt }),
  clearPendingAgentPrompt: () => set({ pendingAgentPrompt: null }),
  tourOpen: false,
  startTour: () => set({ tourOpen: true }),
  closeTour: () => set({ tourOpen: false }),
}));
