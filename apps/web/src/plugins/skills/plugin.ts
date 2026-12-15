import { createElement, lazy } from 'react';
import type { PluginRegistration } from '../index';

// Route-level code-splitting (docs/performance-budgets.md): the page
// loads on demand instead of landing in the main bundle.
const SkillsPage = lazy(() => import('./page').then((m) => ({ default: m.SkillsPage })));

export const plugin: PluginRegistration = {
  id: 'skills',
  routes: [{ path: '/skills', element: createElement(SkillsPage) }],
  nav: { to: '/skills', label: 'Skills', icon: 'skills', order: 5 },
};
