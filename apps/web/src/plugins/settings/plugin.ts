import { createElement, lazy } from 'react';
import type { PluginRegistration } from '../index';

// Route-level code-splitting (docs/performance-budgets.md): the page
// loads on demand instead of landing in the main bundle.
const SettingsPage = lazy(() => import('./page').then((m) => ({ default: m.SettingsPage })));

export const plugin: PluginRegistration = {
  id: 'settings',
  routes: [{ path: '/settings/:section', element: createElement(SettingsPage) }],
  nav: { to: '/settings', label: 'Settings', icon: 'settings', order: 7 },
};
