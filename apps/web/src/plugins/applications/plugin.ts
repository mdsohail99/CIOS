import { createElement, lazy } from 'react';
import type { PluginRegistration } from '../index';

// Route-level code-splitting (docs/performance-budgets.md): the pages
// load on demand instead of landing in the main bundle.
const ApplicationsPage = lazy(() => import('./page').then((m) => ({ default: m.ApplicationsPage })));
const ApplicationDetailPage = lazy(() =>
  import('./application-detail-page').then((m) => ({ default: m.ApplicationDetailPage })),
);

export const plugin: PluginRegistration = {
  id: 'applications',
  routes: [
    { path: '/applications', element: createElement(ApplicationsPage) },
    { path: '/applications/:id', element: createElement(ApplicationDetailPage) },
  ],
  nav: { to: '/applications', label: 'Applications', icon: 'applications', order: 2 },
};
