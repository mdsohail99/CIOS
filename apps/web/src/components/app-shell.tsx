import { useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { NavLink, Outlet, Link, useLocation, useNavigate } from 'react-router-dom';
import { QueryClientContext } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { hasInstallToken, useAppStore } from '../store/app-store';
import { api } from '../lib/api';
import { applyTheme, resolveTheme } from '../lib/theme';
import type { Profile } from '../lib/types';
import { plugins, resetPluginEnabledCache, usePluginEnabled } from '../plugins';
import { FlatColorIcon, type FlatColorIconName } from './icons/flat-color-icon';
import { UiIcon } from './icons/ui-icon';
import { CiosMark } from './icons/cios-mark';
import { ToastStack } from './toast-stack';
import { UpdateModal } from './update-modal';
import { UserGuideDrawer } from './user-guide-drawer';
import { SpotlightTour } from './spotlight-tour';
import { checkForUpdateOnStartup, type AvailableUpdateInfo } from '../lib/desktop-updater';

// Exported ICONS map preserved for plugin registry verification (registry.test.ts:87-93).
export const ICONS: Record<string, string> = {
  dashboard: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  jobs: 'M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M3 9a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 13h18',
  applications: 'M9 11l3 3L22 4M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11',
  resume: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M9 13h6M9 17h6',
  interview: 'M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3zM19 10v2a7 7 0 0 1-14 0v-2M12 19v4',
  settings: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z',
  activity: 'M12 8v4l3 3M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z',
  skills: 'M18 20V10M12 20V4M6 20v-6',
  chat: 'M21 14a2 2 0 0 1-2 2H8l-4 4V5a2 2 0 0 1 2-2h13a2 2 0 0 1 2 2zM9 8.5h6M9 11.5h4',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
};

const NAV_FLAT_ICON: Record<string, FlatColorIconName> = {
  dashboard: 'home',
  jobs: 'briefcase',
  applications: 'todo-list',
  resume: 'document',
  interview: 'voice-presentation',
  skills: 'combo-chart',
  settings: 'settings',
  activity: 'clock',
};

const IS_APPLE_PLATFORM = typeof navigator !== 'undefined' && /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || '');

const SIDEBAR_COLLAPSED_KEY = 'cios-sidebar-collapsed';

const NAV = plugins
  .filter((p) => p.nav)
  .map((p) => ({ pluginId: p.id, ...p.nav! }))
  .sort((a, b) => (a.order ?? Number.MAX_SAFE_INTEGER) - (b.order ?? Number.MAX_SAFE_INTEGER) || a.pluginId.localeCompare(b.pluginId));

function readSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1';
  } catch {
    return false;
  }
}

function pageNavForPath(pathname: string): { pluginId: string; label: string } | null {
  if (pathname === '/' || pathname === '') return { pluginId: 'dashboard', label: 'Dashboard' };
  const match = NAV.find((n) => n.to !== '/' && pathname.startsWith(n.to));
  return match ? { pluginId: match.pluginId, label: match.label } : null;
}

function profileInitials(name: string | null | undefined): string {
  const clean = (name ?? '').trim();
  if (!clean) return 'ME';
  const parts = clean.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
  return clean.slice(0, 2).toUpperCase();
}

export function AppShell({ dockedPanel }: { dockedPanel?: ReactNode } = {}) {
  const { t } = useTranslation();
  const {
    theme,
    setTheme,
    palette,
    setAgentOpen,
    agentOpen,
    activeProfile,
    setActiveProfile,
    user,
    clearAuth,
    startTour,
  } = useAppStore();
  const [collapsed, setCollapsed] = useState<boolean>(readSidebarCollapsed);
  const [moreOpenPath, setMoreOpenPath] = useState<string | null>(null);
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [creatingProfile, setCreatingProfile] = useState(false);
  const [newProfileName, setNewProfileName] = useState('');
  const [copyRules, setCopyRules] = useState(true);
  const [profileBusy, setProfileBusy] = useState(false);
  const [globalQuery, setGlobalQuery] = useState('');
  const [guideOpen, setGuideOpen] = useState(false);
  const [availableUpdate, setAvailableUpdate] = useState<AvailableUpdateInfo | null>(null);
  const [updateModalOpen, setUpdateModalOpen] = useState(false);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const qc = useContext(QueryClientContext);
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const moreOpen = moreOpenPath === pathname;
  const setMoreOpen = (open: boolean) => setMoreOpenPath(open ? pathname : null);
  const enabled = usePluginEnabled();
  const installTokenPresent = hasInstallToken();
  const hasAccountSession = user !== null && !installTokenPresent;
  const isAuthenticated = user !== null || installTokenPresent;

  const resolvedTheme: 'light' | 'dark' = theme !== 'system'
    ? theme
    : typeof window.matchMedia === 'function'
      ? resolveTheme(theme)
      : document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';

  function toggleThemeQuick() {
    const next = resolvedTheme === 'dark' ? 'light' : 'dark';
    setTheme(next);
    applyTheme(next, palette);
  }

  function toggleSidebar() {
    setCollapsed((prev) => {
      const next = !prev;
      try { localStorage.setItem(SIDEBAR_COLLAPSED_KEY, next ? '1' : '0'); } catch { /* ignore */ }
      return next;
    });
  }

  useEffect(() => {
    let cancelled = false;
    checkForUpdateOnStartup()
      .then((found) => {
        if (!cancelled && found) {
          setAvailableUpdate(found);
        }
      })
      .catch(() => { /* startup update check is best-effort */ });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        searchInputRef.current?.focus();
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  useEffect(() => {
    if (!isAuthenticated || typeof api.listProfiles !== 'function') return;
    let cancelled = false;
    api.listProfiles()
      .then((rows) => {
        if (cancelled) return;
        // A non-array 200 (e.g. an HTML SPA fallback served for /api paths)
        // must never reach .find() below and white-screen the whole shell.
        const list = Array.isArray(rows) ? rows : [];
        setProfiles(list);
        const current = list.find((p) => p.isActive) ?? list[0] ?? null;
        if (current) setActiveProfile(current);
      })
      .catch(() => { /* ignore when backend unavailable or mocked */ });
    return () => { cancelled = true; };
  }, [isAuthenticated, activeProfile?.id, activeProfile?.name, setActiveProfile]);

  async function switchProfile(profileId: string) {
    if (typeof api.activateProfile !== 'function' || profileBusy) return;
    setProfileBusy(true);
    try {
      const updated = await api.activateProfile(profileId);
      setActiveProfile(updated);
      setProfiles((prev) => prev.map((p) => ({ ...p, isActive: p.id === updated.id })));
      if (qc) await qc.invalidateQueries();
    } finally {
      setProfileBusy(false);
    }
  }

  async function handleCreateProfile(e: React.FormEvent) {
    e.preventDefault();
    if (typeof api.createProfile !== 'function' || !newProfileName.trim() || profileBusy) return;
    setProfileBusy(true);
    try {
      const created = await api.createProfile({
        name: newProfileName.trim(),
        copyFromProfileId: copyRules ? (activeProfile?.id ?? null) : null,
        activate: true,
      });
      setActiveProfile(created);
      setProfiles((prev) => [...prev.map((p) => ({ ...p, isActive: false })), created]);
      setNewProfileName('');
      setCreatingProfile(false);
      if (qc) await qc.invalidateQueries();
    } finally {
      setProfileBusy(false);
    }
  }

  async function signOut() {
    try {
      if (typeof api.revokeRefreshToken === 'function') {
        await api.revokeRefreshToken().catch(() => {});
      }
      sessionStorage.removeItem('cios-onboarding-dismissed');
    } catch { /* ignore */ }
    clearAuth();
    resetPluginEnabledCache();
    if (qc) qc.clear();
    navigate('/login');
  }

  function handleGlobalSearch(e: React.FormEvent) {
    e.preventDefault();
    const q = globalQuery.trim();
    navigate(q ? `/jobs?kw=${encodeURIComponent(q)}` : '/jobs');
  }

  const nav = NAV.filter((n) => enabled === null || enabled[n.pluginId] !== false);
  // Mobile bottom nav: 4 primary destinations + More overflow (5 tabs total at 390px).
  const mobilePrimary = nav.slice(0, 4);
  const mobileMore = nav.slice(4);
  const agentEnabled = enabled === null || enabled.agent !== false;
  const pageMatch = pageNavForPath(pathname);
  const pageTitle = pageMatch ? t(`nav.${pageMatch.pluginId}`, { defaultValue: pageMatch.label }) : t('common.brand');
  const activeProfileObj = activeProfile ?? profiles.find((p) => p.isActive) ?? profiles[0] ?? null;
  const navLabel = (n: { pluginId: string; label: string }) => t(`nav.${n.pluginId}`, { defaultValue: n.label });
  const mobileShortLabel = (n: { pluginId: string; label: string }) => {
    const full = navLabel(n);
    return t(`nav.mobileShort.${n.pluginId}`, { defaultValue: full });
  };

  return (
    <div className="min-h-screen w-full overflow-x-clip md:flex">
      <a href="#main-content" className="skip-link">{t('shell.skipToContent')}</a>

      {/* Collapsible Desktop Left Rail: 214px expanded <-> 64px icon-only collapsed */}
      <aside
        aria-label={t('shell.sidebarLabel')}
        data-collapsed={collapsed ? 'true' : 'false'}
        className={`hidden shrink-0 flex-col border-e transition-[width] duration-200 md:sticky md:top-0 md:flex md:h-screen md:overflow-y-auto ${collapsed ? 'w-16 px-2 py-3' : 'w-[214px] px-3 py-3'}`}
        style={{
          background: 'var(--color-sidebar-bg)',
          borderColor: 'var(--color-sidebar-border, var(--color-border))',
        }}
      >
        <div className={`flex items-center ${collapsed ? 'flex-col gap-2' : 'h-[36px] justify-between gap-2 px-1'}`}>
          <Link
            to="/"
            className="flex min-w-0 items-center gap-2 text-base font-bold tracking-tight"
            style={{ color: 'var(--color-sidebar-text)' }}
            aria-label={t('shell.homeAria')}
            title={collapsed ? t('common.brand') : undefined}
          >
            <CiosMark size={28} />
            {!collapsed && <span className="truncate">{t('common.brand')}</span>}
          </Link>
          <button
            type="button"
            onClick={toggleSidebar}
            aria-label={collapsed ? t('shell.expandSidebar') : t('shell.collapseSidebar')}
            aria-expanded={!collapsed}
            title={collapsed ? t('shell.expandSidebar') : t('shell.collapseSidebar')}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md transition-colors hover:bg-[var(--color-sidebar-hover)]"
            style={{ color: 'var(--color-sidebar-text-muted)' }}
          >
            <UiIcon name={collapsed ? 'sidebar-expand' : 'sidebar-collapse'} size={16} />
          </button>
        </div>

        <nav aria-label={t('shell.mainNavLabel')} data-tour="sidebar-nav" className="mt-4 flex flex-col gap-1">
          {nav.map((n) => {
            const label = navLabel(n);
            return (
              <NavLink
                key={n.to}
                to={n.to}
                end={n.end}
                data-tour={n.pluginId === 'settings' ? 'nav-settings' : undefined}
                title={collapsed ? label : undefined}
                aria-label={collapsed ? label : undefined}
                className={({ isActive }) =>
                  `flex items-center rounded-lg text-sm font-medium transition-colors ${
                    collapsed ? 'justify-center p-2.5' : 'gap-2.5 px-2.5 py-2'
                  } ${
                    isActive
                      ? 'bg-[var(--color-sidebar-active)] font-semibold'
                      : 'hover:bg-[var(--color-sidebar-hover)]'
                  }`
                }
                style={({ isActive }) => ({
                  color: isActive
                    ? 'var(--color-sidebar-active-text, var(--color-sidebar-text))'
                    : 'var(--color-sidebar-text-muted)',
                })}
              >
                <FlatColorIcon name={NAV_FLAT_ICON[n.icon] ?? 'globe'} size={18} dataIcon={n.icon} />
                {!collapsed && <span className="truncate">{label}</span>}
              </NavLink>
            );
          })}
        </nav>

        {/* Clean Rail Footer: compact Profile switcher + Sign out */}
        <div
          className="mt-auto flex flex-col gap-2 border-t pt-3"
          style={{ borderColor: 'var(--color-sidebar-border, var(--color-border))' }}
        >
          {profiles.length > 0 && (
            collapsed ? (
              <div data-tour="profile-switcher" className="flex justify-center" title={activeProfileObj?.name ?? t('shell.profile')}>
                <span
                  aria-label={t('shell.activeProfileAria', { name: activeProfileObj?.name ?? t('shell.defaultProfileName') })}
                  className="flex h-8 w-8 items-center justify-center rounded-full text-xs font-bold"
                  style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)' }}
                >
                  {profileInitials(activeProfileObj?.name)}
                </span>
              </div>
            ) : (
              <section data-tour="profile-switcher" aria-label={t('shell.careerProfileLabel')} className="px-1 text-[13px]" style={{ color: 'var(--color-sidebar-text-muted)' }}>
                <div className="flex items-center justify-between gap-2">
                  <label htmlFor="sidebar-profile-select" className="flex items-center gap-2 font-semibold" style={{ color: 'var(--color-sidebar-text)' }}>
                    <span
                      aria-hidden="true"
                      className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[11px] font-bold"
                      style={{
                        background: 'var(--color-primary-fill, var(--color-primary))',
                        color: 'var(--color-on-primary-fill, var(--color-on-primary))',
                      }}
                    >
                      {profileInitials(activeProfileObj?.name)}
                    </span>
                    <span>{t('shell.profile')}</span>
                  </label>
                  <button
                    type="button"
                    className="rounded px-1.5 py-0.5 text-xs font-semibold transition-colors hover:bg-[var(--color-sidebar-hover)]"
                    style={{ color: 'var(--color-sidebar-text)' }}
                    onClick={() => setCreatingProfile((v) => !v)}
                  >
                    {creatingProfile ? t('common.cancel') : t('shell.newProfile')}
                  </button>
                </div>
                <select
                  id="sidebar-profile-select"
                  aria-label={t('shell.activeProfile')}
                  className="mt-1.5 w-full rounded-md px-2 py-1.5 text-[13px] font-medium"
                  style={{
                    background: 'var(--color-control-bg, var(--color-surface))',
                    color: 'var(--color-ink)',
                    border: '1px solid var(--color-control-border, var(--color-border))',
                  }}
                  disabled={profileBusy}
                  value={activeProfileObj?.id ?? profiles[0].id}
                  onChange={(e) => { void switchProfile(e.target.value); }}
                >
                  {profiles.map((p) => (
                    <option key={p.id} value={p.id}>{p.name}</option>
                  ))}
                </select>
                {creatingProfile && (
                  <form onSubmit={(e) => { void handleCreateProfile(e); }} className="mt-2 space-y-2">
                    <input
                      aria-label={t('shell.newProfileNameLabel')}
                      className="w-full rounded-md px-2 py-1 text-xs"
                      style={{
                        background: 'var(--color-surface)',
                        color: 'var(--color-ink)',
                        border: '1px solid var(--color-border)',
                      }}
                      placeholder={t('shell.newProfilePlaceholder')}
                      value={newProfileName}
                      onChange={(e) => setNewProfileName(e.target.value)}
                      required
                    />
                    <label className="flex items-center gap-1.5 text-xs">
                      <input type="checkbox" checked={copyRules} onChange={(e) => setCopyRules(e.target.checked)} />
                      <span>{t('shell.copyCurrentRules')}</span>
                    </label>
                    <button type="submit" className="btn-primary w-full py-1 text-xs" style={{ minHeight: '30px' }} disabled={profileBusy || !newProfileName.trim()}>
                      {profileBusy ? t('common.creating') : t('shell.createAndSwitch')}
                    </button>
                  </form>
                )}
              </section>
            )
          )}

          {hasAccountSession && (
            <button
              type="button"
              title={collapsed ? t('shell.signOut') : undefined}
              aria-label={t('shell.signOut')}
              className={`flex items-center rounded-lg text-[13px] font-semibold transition-colors hover:bg-[var(--color-sidebar-hover)] ${
                collapsed ? 'justify-center p-2' : 'gap-2 px-2 py-1.5 text-start'
              }`}
              style={{ color: 'var(--color-sidebar-text-muted)' }}
              onClick={() => { void signOut(); }}
            >
              <UiIcon name="logout" size={15} />
              {!collapsed && <span>{t('shell.signOut')}</span>}
            </button>
          )}
        </div>
      </aside>

      {/* Main Column: Desktop 52px Top Bar + Mobile Slim Header + Non-Overlapping Split Workspace */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Desktop 52px Global Top Bar */}
        <header
          aria-label={t('shell.globalTopBarLabel')}
          className="hidden h-[52px] shrink-0 items-center justify-between gap-3 border-b border-border px-5 md:sticky md:top-0 md:z-30 md:flex"
          style={{ background: 'var(--color-surface)' }}
        >
          <form onSubmit={handleGlobalSearch} data-tour="quick-search" className="relative flex w-full max-w-sm items-center">
            <label htmlFor="global-search-input" className="sr-only">{t('shell.searchLabel')}</label>
            <span className="pointer-events-none absolute start-3 text-muted">
              <UiIcon name="search" size={15} />
            </span>
            <input
              ref={searchInputRef}
              id="global-search-input"
              type="search"
              value={globalQuery}
              onChange={(e) => setGlobalQuery(e.target.value)}
              placeholder={t('shell.searchPlaceholder')}
              className="h-9 w-full rounded-lg border ps-9 pe-14 text-sm text-ink placeholder:text-muted"
              style={{
                background: 'var(--color-control-bg, var(--color-surface-muted))',
                borderColor: 'var(--color-control-border, var(--color-border))',
              }}
            />
            <kbd
              aria-hidden="true"
              className="pointer-events-none absolute end-2 rounded border border-border px-1.5 py-0.5 text-[11px] font-semibold text-muted"
              style={{ background: 'var(--color-surface)' }}
            >
              {IS_APPLE_PLATFORM ? '⌘K' : 'Ctrl K'}
            </kbd>
          </form>

          <div className="flex shrink-0 items-center gap-2">
            {availableUpdate && (
              <button
                type="button"
                onClick={() => setUpdateModalOpen(true)}
                aria-label={t('updateModal.headerBadgeAria', { version: availableUpdate.version })}
                className="btn-soft flex h-9 items-center gap-1.5 border-primary-border bg-primary-subtle px-2.5 text-xs font-semibold text-primary"
              >
                <span aria-hidden="true" className="h-2 w-2 rounded-full bg-primary" />
                <span>{t('updateModal.headerBadge', { version: availableUpdate.version })}</span>
              </button>
            )}
            <button
              type="button"
              onClick={toggleThemeQuick}
              aria-label={resolvedTheme === 'dark' ? t('shell.switchToLight') : t('shell.switchToDark')}
              title={resolvedTheme === 'dark' ? t('shell.switchToLight') : t('shell.switchToDark')}
              className="flex h-9 w-9 items-center justify-center rounded-lg border border-border text-muted transition-colors hover:bg-surface-muted hover:text-ink"
              style={{ background: 'var(--color-surface)' }}
            >
              <UiIcon name={resolvedTheme === 'dark' ? 'sun' : 'moon'} size={16} />
            </button>
            <Link
              to="/activity"
              aria-label={t('shell.activityNotifications')}
              title={t('nav.activity')}
              className="flex h-9 w-9 items-center justify-center rounded-lg border border-border text-muted transition-colors hover:bg-surface-muted hover:text-ink"
              style={{ background: 'var(--color-surface)' }}
            >
              <UiIcon name="bell" size={16} />
            </Link>
            <button
              type="button"
              data-tour="help-trigger"
              onClick={() => setGuideOpen(true)}
              aria-label={t('userGuide.openLabel')}
              title={t('userGuide.openLabel')}
              className="flex h-9 w-9 items-center justify-center rounded-lg border border-border text-sm font-bold text-muted transition-colors hover:bg-surface-muted hover:text-ink"
              style={{ background: 'var(--color-surface)' }}
            >
              <span aria-hidden="true">?</span>
            </button>
            {agentEnabled && (
              <button
                type="button"
                data-tour="assistant-trigger"
                className={agentOpen ? 'btn-soft border-primary-border bg-primary-subtle text-primary' : 'btn-primary'}
                aria-label={agentOpen ? t('shell.closeAssistant') : t('shell.assistant')}
                aria-expanded={agentOpen}
                onClick={() => setAgentOpen(!agentOpen)}
              >
                <FlatColorIcon name="idea" size={16} dataIcon="chat" />
                <span>{t('shell.assistant')}</span>
              </button>
            )}
          </div>
        </header>

        {/* Mobile Slim Sticky Header (390px): Brand + Page Title on start, compact Theme + Assistant icons on end */}
        <header
          className="app-header overflow-x-clip border-b border-border md:hidden"
          style={{ background: 'var(--color-surface)' }}
        >
          <div className="mx-auto flex min-w-0 max-w-7xl items-center justify-between gap-2 px-3 py-2">
            <div className="flex min-w-0 items-center gap-2">
              <Link
                to="/"
                className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-base font-bold text-ink"
                aria-label={t('shell.homeAria')}
              >
                <CiosMark size={32} />
              </Link>
              <span className="truncate text-sm font-semibold text-ink">{pageTitle}</span>
            </div>
            <div className="flex min-w-0 shrink-0 items-center gap-1.5">
              {availableUpdate && (
                <button
                  type="button"
                  onClick={() => setUpdateModalOpen(true)}
                  aria-label={t('updateModal.headerBadgeAria', { version: availableUpdate.version })}
                  className="btn-soft flex h-11 items-center gap-1 border-primary-border bg-primary-subtle px-2.5 text-xs font-semibold text-primary"
                >
                  <span aria-hidden="true" className="h-2 w-2 rounded-full bg-primary" />
                  <span>v{availableUpdate.version}</span>
                </button>
              )}
              <Link
                to="/activity"
                aria-label={t('nav.activity')}
                className="flex h-11 w-11 items-center justify-center rounded-lg border border-border text-muted hover:bg-surface-muted hover:text-ink"
                style={{ background: 'var(--color-surface)' }}
              >
                <UiIcon name="bell" size={18} />
              </Link>
              <button
                type="button"
                onClick={toggleThemeQuick}
                aria-label={resolvedTheme === 'dark' ? t('shell.switchToLight') : t('shell.switchToDark')}
                className="flex h-11 w-11 items-center justify-center rounded-lg border border-border text-muted hover:bg-surface-muted hover:text-ink"
                style={{ background: 'var(--color-surface)' }}
              >
                <UiIcon name={resolvedTheme === 'dark' ? 'sun' : 'moon'} size={18} />
              </button>
              {agentEnabled && (
                <button
                  type="button"
                  data-tour="assistant-trigger"
                  className={agentOpen ? 'btn-soft shrink-0 border-primary-border bg-primary-subtle px-3 text-primary' : 'btn-primary shrink-0 px-3'}
                  style={{ minHeight: '44px', minWidth: '44px' }}
                  aria-label={agentOpen ? t('shell.closeAssistant') : t('shell.assistant')}
                  aria-expanded={agentOpen}
                  onClick={() => setAgentOpen(!agentOpen)}
                >
                  <FlatColorIcon name="idea" size={18} dataIcon="chat" />
                </button>
              )}
            </div>
          </div>
        </header>

        {/* Docked Non-Overlapping Desktop Split Workspace: Main Content + Docked Assistant */}
        <div className="flex min-w-0 flex-1 items-start">
          <main id="main-content" className="min-w-0 flex-1 px-4 py-5 pb-24 md:px-6 md:py-6 md:pb-8">
            <div className="mx-auto max-w-7xl">
              <Outlet />
            </div>
          </main>
          {dockedPanel}
        </div>
      </div>

      {/* Mobile Bottom Nav: 4 primary tabs + More overflow = 5 clean tabs */}
      {moreOpen && (
        <div
          aria-hidden="true"
          className="fixed inset-0 z-30 md:hidden"
          style={{ background: 'var(--color-overlay)' }}
          onClick={() => setMoreOpen(false)}
        />
      )}
      <nav
        aria-label={t('shell.mobileNavLabel')}
        className="fixed inset-x-0 bottom-0 z-40 border-t border-border pb-[env(safe-area-inset-bottom,0px)] md:hidden"
        style={{ background: 'var(--color-surface)' }}
      >
        {moreOpen && (mobileMore.length > 0 || profiles.length > 0 || hasAccountSession) && (
          <div className="border-b border-border px-4 py-2 shadow-lg" role="menu" aria-label={t('shell.more')}>
            {profiles.length > 0 && (
              <div className="mb-2 border-b border-border pb-2">
                <label htmlFor="mobile-profile-select" className="block text-xs font-semibold text-muted">{t('shell.activeProfile')}</label>
                <select
                  id="mobile-profile-select"
                  className="input mt-1"
                  disabled={profileBusy}
                  value={activeProfileObj?.id ?? profiles[0].id}
                  onChange={(e) => { void switchProfile(e.target.value); setMoreOpen(false); }}
                >
                  {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                </select>
              </div>
            )}
            {mobileMore.map((n) => (
              <NavLink
                key={n.to}
                to={n.to}
                end={n.end}
                role="menuitem"
                onClick={() => setMoreOpen(false)}
                className="flex min-h-touch items-center gap-2.5 rounded-lg px-2 py-2 text-sm font-semibold text-muted aria-[current=page]:bg-primary-subtle aria-[current=page]:text-primary"
              >
                <FlatColorIcon name={NAV_FLAT_ICON[n.icon] ?? 'globe'} size={18} dataIcon={n.icon} />
                {navLabel(n)}
              </NavLink>
            ))}
            {hasAccountSession && (
              <button
                type="button"
                role="menuitem"
                className="mt-1 flex min-h-touch w-full items-center gap-2.5 border-t border-border px-2 pt-2.5 pb-1.5 text-start text-sm font-semibold text-muted hover:text-ink"
                onClick={() => { setMoreOpen(false); void signOut(); }}
              >
                <UiIcon name="logout" size={16} />
                {t('shell.signOut')}
              </button>
            )}
          </div>
        )}
        <ul className="flex">
          {mobilePrimary.map((n) => (
            <li key={n.to} className="flex-1">
              <NavLink
                to={n.to}
                end={n.end}
                aria-label={navLabel(n)}
                className="flex min-h-touch flex-col items-center justify-center gap-0.5 px-1 py-2 text-xs font-semibold text-muted aria-[current=page]:text-primary"
              >
                <FlatColorIcon name={NAV_FLAT_ICON[n.icon] ?? 'globe'} size={18} dataIcon={n.icon} />
                <span>{mobileShortLabel(n)}</span>
              </NavLink>
            </li>
          ))}
          {mobileMore.length > 0 && (
            <li className="flex-1">
              <button
                type="button"
                aria-expanded={moreOpen}
                aria-label={t('shell.more')}
                onClick={() => setMoreOpen(!moreOpen)}
                className={`flex min-h-touch w-full flex-col items-center justify-center gap-0.5 px-1 py-2 text-xs font-semibold ${
                  moreOpen || mobileMore.some((m) => pathname.startsWith(m.to)) ? 'text-primary' : 'text-muted'
                }`}
              >
                <UiIcon name="more" size={18} dataIcon="more" />
                <span>{t('shell.more')}</span>
              </button>
            </li>
          )}
        </ul>
      </nav>

      <UserGuideDrawer open={guideOpen} onClose={() => setGuideOpen(false)} onStartTour={startTour} />
      <SpotlightTour />
      <UpdateModal
        open={updateModalOpen}
        onClose={() => setUpdateModalOpen(false)}
        currentVersion={availableUpdate?.currentVersion}
        initialAvailable={availableUpdate}
      />
      <ToastStack />
    </div>
  );
}
