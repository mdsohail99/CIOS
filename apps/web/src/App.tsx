import { Suspense, useEffect } from 'react';
import { Link, Routes, Route, Navigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { EmptyState, Skeleton } from '@cios/design-system';
import { AppShell } from './components/app-shell';
import { OnboardingModal } from './components/onboarding-modal';
import { RouteErrorBoundary } from './components/route-error-boundary';
import { LoginPage } from './pages/login-page';
import { NotFoundPage } from './pages/not-found-page';
import { useAppStore, hasInstallToken } from './store/app-store';
import { SettingsLoader } from './components/settings-loader';
import { api } from './lib/api';
import { applyTheme } from './lib/theme';
import { plugins, usePluginEnabled } from './plugins';

export function RequireAuth({ children }: { children: React.ReactNode }) {
  const { t } = useTranslation();
  const user = useAppStore((s) => s.user);
  const authChecked = useAppStore((s) => s.authChecked);
  const setAuthUser = useAppStore((s) => s.setAuthUser);
  const installTokenPresent = hasInstallToken();

  useEffect(() => {
    if (user || authChecked || typeof api.getMe !== 'function') return;
    let cancelled = false;
    api.getMe()
      .then((me) => { if (!cancelled) setAuthUser(me); })
      .catch(() => { if (!cancelled) setAuthUser(null); });
    return () => { cancelled = true; };
  }, [user, authChecked, setAuthUser]);

  if (user || installTokenPresent) {
    return <>{children}</>;
  }
  if (!authChecked) {
    return <p role="status" className="p-6 text-sm text-muted">{t('shell.checkingSession')}</p>;
  }
  return <Navigate to="/login" replace />;
}

// Toggleable plugins (spec §17): their routes are gated — direct
// navigation to a disabled one renders its off state (PluginGate).
// Core plugins (dashboard, settings, activity) cannot be toggled off
// and stay ungated; the agent plugin has no route (docked panel only).
const TOGGLEABLE_PLUGIN_IDS = new Set(['jobs', 'applications', 'resume', 'interview', 'skills']);

/** Route gate for a toggleable plugin: direct navigation to a disabled
 * plugin's route renders its off state instead of the page. */
function PluginGate({ pluginId, label, children }: { pluginId: string; label: string; children: React.ReactNode }) {
  const { t } = useTranslation();
  const enabled = usePluginEnabled();
  if (enabled !== null && enabled[pluginId] === false) {
    const translatedLabel = t(`nav.${pluginId}`, { defaultValue: label });
    return (
      <EmptyState
        title={t('shell.pluginTurnedOff', { label: translatedLabel })}
        body=""
        action={<Link to="/settings/automation" className="btn-primary">{t('shell.openSettings')}</Link>}
      />
    );
  }
  return <>{children}</>;
}

/** Fallback while a code-split route chunk loads — the same loading
 * pattern the pages themselves use (`<p role="status">Loading…</p>`). */
function RouteLoadingFallback() {
  const { t } = useTranslation();
  return (
    <div role="status" className="space-y-3 py-2">
      <p className="text-sm text-muted">{t('shell.loadingPage')}</p>
      <Skeleton lines={3} height={18} />
    </div>
  );
}

export default function App() {
  const theme = useAppStore((s) => s.theme);
  const palette = useAppStore((s) => s.palette);
  const user = useAppStore((s) => s.user);
  useEffect(() => { applyTheme(theme, palette); }, [theme, palette]);
  const enabled = usePluginEnabled();
  const authed = user !== null || hasInstallToken();
  const agentEnabled = authed && (enabled === null || enabled.agent !== false);
  // The agent plugin's docked panel, mounted outside the route tree.
  // Resolved through the plugin registry, not a hardcoded component
  // path — removing the agent plugin removes the panel by construction.
  // Disabling the agent plugin hides the panel as well.
  const agentPlugin = plugins.find((p) => p.dockedPanel);
  const DockedPanel = agentEnabled ? agentPlugin?.dockedPanel : undefined;
  const dockedNode = DockedPanel ? <Suspense fallback={null}><DockedPanel /></Suspense> : null;
  return (
    <>
      <SettingsLoader />
      {authed && <OnboardingModal />}
      <Routes>
        {/* Sign-in / Sign-up render standalone, outside the app shell. */}
        <Route path="login" element={<LoginPage />} />
        <Route path="signup" element={<LoginPage initialMode="signup" />} />
        <Route element={<RequireAuth><AppShell dockedPanel={dockedNode} /></RequireAuth>}>
          {plugins.flatMap((p) =>
            p.routes.map((r) => {
              const element = TOGGLEABLE_PLUGIN_IDS.has(p.id) ? (
                <PluginGate pluginId={p.id} label={p.nav?.label ?? p.id}>{r.element}</PluginGate>
              ) : r.element;
              // Routes are code-split (React.lazy in each plugin.ts), so
              // every route element renders behind an ErrorBoundary + Suspense boundary.
              const routeKey = `${p.id}:${r.path}`;
              const lazyElement = (
                <RouteErrorBoundary routeKey={routeKey}>
                  <Suspense fallback={<RouteLoadingFallback />}>{element}</Suspense>
                </RouteErrorBoundary>
              );
              return r.path === '/' ? (
                <Route key={`${p.id}:index`} index element={lazyElement} />
              ) : (
                <Route key={`${p.id}:${r.path}`} path={r.path} element={lazyElement} />
              );
            }),
          )}
          <Route path="settings" element={<Navigate to="/settings/profile" replace />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
    </>
  );
}
