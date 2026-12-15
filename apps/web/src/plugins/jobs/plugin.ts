import { createElement, lazy } from 'react';
import type { PluginRegistration } from '../index';

// Route-level code-splitting (docs/performance-budgets.md): the pages
// load on demand instead of landing in the main bundle.
const JobsPage = lazy(() => import('./page').then((m) => ({ default: m.JobsPage })));
const JobDetailPage = lazy(() =>
  import('./job-detail-page').then((m) => ({ default: m.JobDetailPage })),
);

export const plugin: PluginRegistration = {
  id: 'jobs',
  routes: [
    { path: '/jobs', element: createElement(JobsPage) },
    { path: '/jobs/:jobId', element: createElement(JobDetailPage) },
  ],
  nav: { to: '/jobs', label: 'Jobs', icon: 'jobs', order: 1 },
};
