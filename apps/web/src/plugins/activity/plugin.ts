import { createElement, lazy } from 'react';
import type { PluginRegistration } from '../index';
// Route-level code-splitting (docs/performance-budgets.md): the page
// loads on demand instead of landing in the main bundle.
const ActivityPage = lazy(() => import('./page').then((m) => ({ default: m.ActivityPage })));

export const plugin: PluginRegistration = {
  id: 'activity',
  routes: [{ path: '/activity', element: createElement(ActivityPage) }],
  nav: { to: '/activity', label: 'Activity', icon: 'activity', order: 6 },
};
