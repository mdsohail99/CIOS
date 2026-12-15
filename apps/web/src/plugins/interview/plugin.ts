import { createElement, lazy } from 'react';
import type { PluginRegistration } from '../index';

// Route-level code-splitting (docs/performance-budgets.md): the page
// loads on demand instead of landing in the main bundle.
const InterviewPage = lazy(() => import('./page').then((m) => ({ default: m.InterviewPage })));

export const plugin: PluginRegistration = {
  id: 'interview',
  routes: [{ path: '/interview', element: createElement(InterviewPage) }],
  nav: { to: '/interview', label: 'Interview', icon: 'interview', order: 4 },
};
