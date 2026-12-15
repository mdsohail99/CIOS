import { useQuery } from '@tanstack/react-query';
import { api } from '../../../lib/api';
import type { Profile } from '../../../lib/types';

export function useSettingsQueries() {
  const q = useQuery({ queryKey: ['settings'], queryFn: () => api.getSettings(), retry: false });
  const me = useQuery({ queryKey: ['me'], queryFn: () => api.getMe(), retry: false });
  const profilesQ = useQuery({
    queryKey: ['profiles'],
    queryFn: () => api.listProfiles?.() ?? Promise.resolve(null as Profile[] | null),
    retry: false,
    enabled: typeof api.listProfiles === 'function',
  });
  const pluginsQ = useQuery({ queryKey: ['plugins'], queryFn: () => api.listPlugins(), retry: false });
  const providersQ = useQuery({ queryKey: ['providers'], queryFn: () => api.listProviders(), retry: false });
  const mcpQ = useQuery({ queryKey: ['mcp-servers'], queryFn: () => api.listMcpServers(), retry: false });
  // Gmail OAuth state (real per-user connection — NOT the MCP directory
  // flag, which only says whether the Gmail server entry is enabled).
  const gmailQ = useQuery({ queryKey: ['gmail-status'], queryFn: () => api.getGmailStatus(), retry: false });
  const emailAccountsQ = useQuery({
    queryKey: ['email-accounts'],
    queryFn: () => api.listEmailAccounts?.() ?? Promise.resolve({ items: [] }),
    retry: false,
  });
  // Voice speech-to-text providers (per-user keys) and learning
  // providers (per-user credentials) are configured here in Providers,
  // so the Interview page's "Settings → Providers" direction lands on
  // a real form. Alerting sink lives with Notifications in Profile.
  // All three queries are optional-chained like the Job Search status query
  // below, so pages/tests that mock a partial api object still render.
  const voiceQ = useQuery({
    queryKey: ['voice-status'],
    queryFn: () => api.getVoiceStatus?.() ?? Promise.resolve(null),
    retry: false,
  });
  // Calendar connection for this user (their own Google Calendar
  // OAuth, or their MCP calendar server) — interview invites from
  // Gmail become calendar events with a reminder.
  const calendarQ = useQuery({
    queryKey: ['calendar-status'],
    queryFn: () => api.getCalendarStatus?.() ?? Promise.resolve(null),
    retry: false,
  });
  const alertSinkQ = useQuery({
    queryKey: ['alert-sink'],
    queryFn: () => api.getAlertSink?.() ?? Promise.resolve(null),
    retry: false,
  });
  const learningQ = useQuery({
    queryKey: ['learning-providers-settings'],
    queryFn: () => api.listLearningProviders?.() ?? Promise.resolve(null),
    retry: false,
  });
  const savedSearchesQ = useQuery({ queryKey: ['saved-searches'], queryFn: () => api.listSavedSearches(), retry: false });
  // Sign-in provider (ADR-027): local / Clerk / Auth0, chosen by the
  // person setting up the install. Optional-chained like the voice
  // query above, so pages/tests that mock a partial api object still
  // render (the section then says it could not be loaded).
  const authProviderQ = useQuery({
    queryKey: ['auth-provider'],
    queryFn: () => api.getAuthProvider?.() ?? Promise.resolve(null),
    retry: false,
  });
  // Live source list: the Job Search status endpoint reports which sources
  // are enabled and what the latest fetch added, and the jobs query
  // below reports which sources the jobs actually in the database came
  // from — counted per source, including a disabled source whose jobs
  // were ingested before it was disabled, so Sources reconciles with
  // the Jobs page instead of claiming no source supplied jobs while
  // jobs from those sources sit in the database. When no fetch has
  // ever run the section says so. The calls are optional-chained so
  // pages/tests that mock a partial api object still render (the
  // section then says the source list could not be loaded).
  const searchStatusQ = useQuery({
    queryKey: ['search-status'],
    queryFn: () => api.getSearchStatus?.() ?? Promise.resolve(null),
    retry: false, staleTime: 5 * 60 * 1000,
  });
  const jobsQ = useQuery({
    queryKey: ['jobs', 'sources'],
    queryFn: () => api.searchJobs?.({ limit: 100 }) ?? Promise.resolve(null),
    retry: false, staleTime: 5 * 60 * 1000,
  });

  return { q, me, profilesQ, pluginsQ, providersQ, mcpQ, gmailQ, emailAccountsQ, voiceQ, calendarQ, alertSinkQ, learningQ, savedSearchesQ, authProviderQ, searchStatusQ, jobsQ };
}

export type SettingsQueries = ReturnType<typeof useSettingsQueries>;
