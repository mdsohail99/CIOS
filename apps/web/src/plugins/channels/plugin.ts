import type { PluginRegistration } from '../index';

// The channels plugin declares no UI route (its manifest frontend.route is
// null) and no nav entry — configuration lives under Settings -> Channels.
export const plugin: PluginRegistration = {
  id: 'channels',
  routes: [],
};
