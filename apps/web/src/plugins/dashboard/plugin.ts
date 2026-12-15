import { createElement, lazy } from 'react';
import type { PluginRegistration } from '../index';

// Route-level code-splitting (docs/performance-budgets.md): the page
// loads on demand instead of landing in the main bundle.
const DashboardPage = lazy(() => import('./page').then((m) => ({ default: m.DashboardPage })));

export const plugin: PluginRegistration = {
  id: 'dashboard',
  routes: [{ path: '/', element: createElement(DashboardPage) }],
  nav: { to: '/', label: 'Dashboard', icon: 'dashboard', end: true, order: 0 },
};
