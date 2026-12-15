import { useCallback, useEffect, useRef, useState } from 'react';
import { Navigate, NavLink, useLocation } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ApiError } from '../../lib/api';
import { BackendOffline } from '@cios/design-system';
import { SECTIONS, type SectionId } from './constants';
import type { ConfirmRequest } from './types';
import { useSettingsQueries } from './hooks/use-settings-queries';
import { useProfileSettings } from './hooks/use-profile-settings';
import { useProviderSettings } from './hooks/use-provider-settings';
import { useSignInSettings } from './hooks/use-sign-in-settings';
import { useIntegrationSettings } from './hooks/use-integration-settings';
import { ConfirmDialog } from './components/confirm-dialog';
import { ProfileTab } from './components/profile-tab';
import { SignInTab } from './components/sign-in-tab';
import { AutomationTab } from './components/automation-tab';
import { ProvidersTab } from './components/providers-tab';
import { SourcesTab } from './components/sources-tab';
import { EmailTab } from './components/email-tab';
import { ChannelsTab } from './components/channels-tab';
import { MobileAccessTab } from './components/mobile-access-tab';
import { PrivacyTab } from './components/privacy-tab';
import { AppearanceTab } from './components/appearance-tab';
import { SystemHealthPanel } from './components/system-health-panel';
import { UiIcon } from '../../components/icons/ui-icon';

// Settings is a navigable page: one section at a time, full-width sub-header
// tab strip with responsive desktop "More" overflow and mobile single-row
// horizontal scroll. URL reflects the section (/settings/profile, ...).
export { GMAIL_NOT_SET_UP_MESSAGE, gmailConnectErrorMessage } from './gmail-errors';

// Approximate minimum width per desktop underline tab + reserved room for "More".
const TAB_EST_WIDTH = 116;
const MORE_TRIGGER_WIDTH = 96;

export function SettingsPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const { pathname, search } = useLocation();
  const sectionParam = pathname.match(/^\/settings\/([a-z-]+)\/?$/)?.[1];
  const activeSection: SectionId = SECTIONS.some((s) => s.id === sectionParam) ? sectionParam as SectionId : 'profile';
  const [msg, setMsg] = useState('');
  const [confirm, setConfirm] = useState<ConfirmRequest | null>(null);
  const [savedSection, setSavedSection] = useState<SectionId | null>(null);
  const [visibleCount, setVisibleCount] = useState<number>(SECTIONS.length);
  const [moreOpen, setMoreOpen] = useState(false);
  const tabBarRef = useRef<HTMLDivElement | null>(null);
  const [tabBarEl, setTabBarEl] = useState<HTMLDivElement | null>(null);
  const setTabBarNode = useCallback((node: HTMLDivElement | null) => {
    tabBarRef.current = node;
    setTabBarEl(node);
  }, []);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!savedSection) return;
    const t = setTimeout(() => setSavedSection(null), 4000);
    return () => clearTimeout(t);
  }, [savedSection]);

  // Measure desktop tab strip width and overflow excess tabs into "More"
  // so tabs stay strictly 1 row tall even at 1280px with Assistant open.
  // Depend on `tabBarEl` (not `[]`) so redirects like `/settings/gmail` that
  // skip rendering the tab strip on the first pass still attach ResizeObserver.
  useEffect(() => {
    const el = tabBarEl;
    if (!el) return;
    const update = () => {
      const isDesktop = typeof window !== 'undefined' && window.innerWidth >= 1024;
      const width = el.clientWidth;
      if (!isDesktop || width <= 0) {
        setVisibleCount(SECTIONS.length);
        return;
      }
      if (width >= SECTIONS.length * TAB_EST_WIDTH) {
        setVisibleCount(SECTIONS.length);
      } else {
        const fit = Math.max(3, Math.floor((width - MORE_TRIGGER_WIDTH) / TAB_EST_WIDTH));
        setVisibleCount(Math.min(SECTIONS.length, fit));
      }
    };
    update();
    if (typeof ResizeObserver === 'function') {
      const ro = new ResizeObserver(update);
      ro.observe(el);
      window.addEventListener('resize', update);
      return () => { ro.disconnect(); window.removeEventListener('resize', update); };
    }
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, [tabBarEl]);

  // Close the More overflow dropdown on outside click or Escape.
  useEffect(() => {
    if (!moreOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (moreMenuRef.current && !moreMenuRef.current.contains(e.target as Node)) {
        setMoreOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMoreOpen(false);
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [moreOpen]);

  // On mobile horizontal pill strip, scroll the active section tab into view.
  useEffect(() => {
    const activeLink = tabBarRef.current?.querySelector<HTMLElement>('[aria-current="page"]');
    if (activeLink && typeof activeLink.scrollIntoView === 'function') {
      activeLink.scrollIntoView({ inline: 'nearest', block: 'nearest' });
    }
  }, [activeSection]);

  const queries = useSettingsQueries();
  const { q } = queries;
  useEffect(() => {
    const params = new URLSearchParams(search);
    if (params.get('gmail') === 'connected') {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- one-time confirmation when Google redirects back with ?gmail=connected
      setMsg(t('settings.gmailConnectedBanner'));
      void qc.invalidateQueries({ queryKey: ['gmail-status'] });
    } else if (params.get('outlook') === 'connected') {
      setMsg(t('settings.outlookConnectedBanner'));
      void qc.invalidateQueries({ queryKey: ['email-accounts'] });
    }
  }, [search, qc, t]);
  const profile = useProfileSettings({ queries, setMsg, setSavedSection });
  const providers = useProviderSettings({ queries, setMsg });
  const signIn = useSignInSettings({ queries, setMsg, setSavedSection });
  const integrations = useIntegrationSettings({ setMsg });

  if (sectionParam === 'gmail') return <Navigate to={`/settings/email${search}`} replace />;
  if (sectionParam && !SECTIONS.some((s) => s.id === sectionParam)) return <Navigate to="/settings/profile" replace />;
  if (q.isError && q.error instanceof ApiError && q.error.code === 'BACKEND_UNAVAILABLE') return <BackendOffline onRetry={() => void q.refetch()} />;

  const primarySections = SECTIONS.slice(0, visibleCount);
  const overflowSections = SECTIONS.slice(visibleCount);
  const activeInOverflow = overflowSections.some((s) => s.id === activeSection);
  const sectionLabel = (s: (typeof SECTIONS)[number]) => t(`settings.sections.${s.id}`, { defaultValue: s.label });

  return (
    <div className="min-w-0">
      <h1 className="text-2xl font-bold text-ink">{t('settings.title')}</h1>
      <p className="mt-1 text-sm text-muted">{t('settings.subtitle')}</p>
      {msg && <p role="status" className="mt-3 text-sm font-semibold text-ink">{msg}</p>}

      {/* Full-width scalable sub-header tab strip: single-row scroll on mobile,
          auto-measured single-row underline tabs + "More" dropdown on desktop. */}
      <nav aria-label={t('settings.navLabel')} className="mt-5 border-b border-border">
        <div ref={setTabBarNode} className="flex items-center justify-between gap-2">
          <ul className="flex min-w-0 flex-1 flex-nowrap items-center gap-1 overflow-x-auto pb-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden lg:pb-0">
            {primarySections.map((s) => {
              const isActive = activeSection === s.id;
              return (
                <li key={s.id} className="shrink-0">
                  <NavLink
                    to={`/settings/${s.id}`}
                    aria-current={isActive ? 'page' : undefined}
                    onClick={() => setMoreOpen(false)}
                    className={`inline-flex min-h-touch items-center whitespace-nowrap rounded-full px-3 py-1.5 text-sm font-semibold transition-colors lg:min-h-0 lg:rounded-none lg:border-b-2 lg:px-3 lg:py-2.5 ${
                      isActive
                        ? 'bg-primary-subtle text-primary lg:border-primary lg:bg-transparent'
                        : 'border-transparent text-muted hover:text-ink'
                    }`}
                  >
                    {sectionLabel(s)}
                  </NavLink>
                </li>
              );
            })}
          </ul>

          {overflowSections.length > 0 && (
            <div ref={moreMenuRef} className="relative hidden shrink-0 lg:block">
              <button
                type="button"
                aria-expanded={moreOpen}
                aria-haspopup="menu"
                onClick={() => setMoreOpen((v) => !v)}
                className={`inline-flex items-center gap-1 whitespace-nowrap border-b-2 px-3 py-2.5 text-sm font-semibold transition-colors ${
                  activeInOverflow
                    ? 'border-primary text-primary'
                    : 'border-transparent text-muted hover:text-ink'
                }`}
              >
                <span>{t('settings.more')}</span>
                <UiIcon name="chevron-down" size={14} />
              </button>
              {moreOpen && (
                <div
                  role="menu"
                  aria-label={t('settings.moreLabel')}
                  className="absolute end-0 top-full z-30 mt-1 w-48 rounded-lg border border-border p-1 shadow-lg"
                  style={{ background: 'var(--color-surface)' }}
                >
                  {overflowSections.map((s) => {
                    const isActive = activeSection === s.id;
                    return (
                      <NavLink
                        key={s.id}
                        to={`/settings/${s.id}`}
                        role="menuitem"
                        aria-current={isActive ? 'page' : undefined}
                        onClick={() => setMoreOpen(false)}
                        className={`block rounded-md px-3 py-2 text-sm font-medium ${
                          isActive
                            ? 'bg-primary-subtle font-semibold text-primary'
                            : 'text-muted hover:bg-surface-muted hover:text-ink'
                        }`}
                      >
                        {sectionLabel(s)}
                      </NavLink>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>
      </nav>

      <div className="mt-6 min-w-0">
        {activeSection === 'profile' && <ProfileTab {...profile} queries={queries} savedSection={savedSection} setConfirm={setConfirm} />}
        {activeSection === 'sign-in' && <SignInTab {...signIn} queries={queries} savedSection={savedSection} setConfirm={setConfirm} />}
        {activeSection === 'automation' && <AutomationTab {...profile} queries={queries} savedSection={savedSection} />}
        {activeSection === 'providers' && <ProvidersTab {...providers} queries={queries} effectiveCurrency={profile.effectiveCurrency} setConfirm={setConfirm} />}
        {activeSection === 'sources' && <SourcesTab queries={queries} />}
        {activeSection === 'email' && <EmailTab {...integrations} queries={queries} setConfirm={setConfirm} />}
        {activeSection === 'channels' && <ChannelsTab />}
        {activeSection === 'mobile' && <MobileAccessTab />}
        {activeSection === 'appearance' && <AppearanceTab />}
        {activeSection === 'privacy' && <PrivacyTab {...integrations} setConfirm={setConfirm} />}
        {activeSection === 'system' && <SystemHealthPanel />}
      </div>

      {confirm && (
        <ConfirmDialog
          title={confirm.title} body={confirm.body} confirmLabel={confirm.confirmLabel}
          onConfirm={confirm.onConfirm} onCancel={() => setConfirm(null)}
        />
      )}
    </div>
  );
}
