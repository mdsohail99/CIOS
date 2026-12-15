import { createElement, lazy } from 'react';
import type { PluginRegistration } from '../index';

// Route-level code-splitting (docs/performance-budgets.md): the page
// loads on demand instead of landing in the main bundle.
const ResumePage = lazy(() => import('./page').then((m) => ({ default: m.ResumePage })));

export const plugin: PluginRegistration = {
  id: 'resume',
  routes: [{ path: '/resume', element: createElement(ResumePage) }],
  nav: { to: '/resume', label: 'Resume', icon: 'resume', order: 3 },
};
