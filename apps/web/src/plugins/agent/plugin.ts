import { lazy } from 'react';
import type { PluginRegistration } from '../index';

// Route-level code-splitting (docs/performance-budgets.md): the docked
// panel loads on demand instead of landing in the main bundle.
const AgentChatPanel = lazy(() =>
  import('./components/agent-chat-panel').then((m) => ({ default: m.AgentChatPanel })),
);

// The agent plugin declares no UI route (its manifest frontend.route is
// null) and no nav entry — it contributes only the docked Assistant panel,
// mounted by App outside the route tree via this `dockedPanel` export.
export const plugin: PluginRegistration = {
  id: 'agent',
  routes: [],
  dockedPanel: AgentChatPanel,
};
