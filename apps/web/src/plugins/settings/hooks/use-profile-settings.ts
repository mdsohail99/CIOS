import { useEffect, useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api, ApiError } from '../../../lib/api';
import type { ApplyMode, JobType, Settings } from '../../../lib/types';
import { useAppStore } from '../../../store/app-store';
import { PLUGINS } from '../constants';
import { profilePayload, profileQaPayload, qaValuesFromProfile, type QaValues, type SavedValues } from '../profile-values';
import type { SetMsg, SetSavedSection } from '../types';
import type { SettingsQueries } from './use-settings-queries';

export type ProfileSettingsModel = ReturnType<typeof useProfileSettings>;

export function useProfileSettings({ queries, setMsg, setSavedSection }: { queries: SettingsQueries; setMsg: SetMsg; setSavedSection: SetSavedSection }) {
  const qc = useQueryClient();
  const { autoStopped, setAutoStopped, setSettings, setActiveProfile } = useAppStore();
  const { q, me, profilesQ, pluginsQ, alertSinkQ } = queries;
  const activeProfile = profilesQ.data?.find((p) => p.isActive) ?? profilesQ.data?.[0] ?? null;
  const activeProfileRef = useRef(activeProfile);
  activeProfileRef.current = activeProfile;
  const hydratedProfileIdRef = useRef<string | null>(null);

  const [pluginState, setPluginState] = useState<Record<string, boolean>>(Object.fromEntries(PLUGINS.map((p) => [p.id, true])));
  // Per-section save state: dirty flags (set by any edit in the section,
  // cleared on load / save / reset) and a visible "Saved" confirmation.
  const [saved, setSaved] = useState<SavedValues | null>(null);
  const [profileDirty, setProfileDirty] = useState(false);
  const [automationDirty, setAutomationDirty] = useState(false);
  // Refs mirror the dirty flags for the load effect, which must not
  // clobber an edit the user already made while the data was loading:
  // the section renders (and is editable) before the server data arrives,
  // so a late load must never overwrite a field the user just changed.
  const profileDirtyRef = useRef(false);
  const automationDirtyRef = useRef(false);
  function markProfileDirty() { profileDirtyRef.current = true; setProfileDirty(true); }
  function markAutomationDirty() { automationDirtyRef.current = true; setAutomationDirty(true); }
  function clearProfileDirty() { profileDirtyRef.current = false; setProfileDirty(false); }
  function clearAutomationDirty() { automationDirtyRef.current = false; setAutomationDirty(false); }
  const [name, setName] = useState('');
  const [profileName, setProfileName] = useState('');
  const [roles, setRoles] = useState('');
  const [industries, setIndustries] = useState('');
  const [remotePreference, setRemotePreference] = useState('');
  const [newProfileName, setNewProfileName] = useState('');
  const [copyCurrentRules, setCopyCurrentRules] = useState(true);
  const [mode, setMode] = useState<ApplyMode>('review');
  const [cap, setCap] = useState(10);
  const [salaryMin, setSalaryMin] = useState('');
  const [minMatch, setMinMatch] = useState('');
  // IANA timezone for the cap day (blank = UTC). Free text with
  // suggestions: any valid IANA name is accepted by the server.
  const [timezone, setTimezone] = useState('');
  // Currency + locale for salary display (blank currency = derive from
  // the locale; blank locale = the browser default) and the working
  // hours per week used for hourly/daily → yearly pay conversion.
  const [currencyOverride, setCurrencyOverride] = useState('');
  const [locale, setLocale] = useState('');
  const [hoursPerWeek, setHoursPerWeek] = useState('40');
  // The server's effective currency (explicit choice, else locale-derived)
  // — display only, shown on the minimum-salary and cost-cap labels.
  const [effectiveCurrency, setEffectiveCurrency] = useState('');
  const [salaryDisclosed, setSalaryDisclosed] = useState(false);
  const [allowUndisclosed, setAllowUndisclosed] = useState(false);
  const [locations, setLocations] = useState('');
  const [jobTypes, setJobTypes] = useState<JobType[]>(['full-time']);
  // Blocklist (saved with Settings — see the save mutation below).
  const [blockCompanies, setBlockCompanies] = useState('');
  const [blockKeywords, setBlockKeywords] = useState('');
  // Notifications, in plain user language: what CIOS tells you about, never
  // internal / developer wording. Saved with Settings as notificationPreferences.
  const [notifyNewJobs, setNotifyNewJobs] = useState(true);
  const [notifyReplies, setNotifyReplies] = useState(true);
  const [notifyInterviews, setNotifyInterviews] = useState(true);

  // Per-profile application Q&A & contact defaults (saved on active Profile).
  const [workAuthorization, setWorkAuthorization] = useState('');
  const [requiresSponsorship, setRequiresSponsorship] = useState<'' | 'true' | 'false'>('');
  const [noticePeriod, setNoticePeriod] = useState('');
  const [willingToRelocate, setWillingToRelocate] = useState<'' | 'true' | 'false'>('');
  const [phone, setPhone] = useState('');
  const [linkedinUrl, setLinkedinUrl] = useState('');
  const [portfolioUrl, setPortfolioUrl] = useState('');
  const [experienceYears, setExperienceYears] = useState('');
  const [eeoGender, setEeoGender] = useState('');
  const [eeoRaceEthnicity, setEeoRaceEthnicity] = useState('');
  const [eeoVeteranStatus, setEeoVeteranStatus] = useState('');
  const [eeoDisabilityStatus, setEeoDisabilityStatus] = useState('');

  // Alerting sink (Profile → Notifications): in-app only by default.
  const [alertSink, setAlertSink] = useState('none');
  const [alertWebhook, setAlertWebhook] = useState('');
  const [alertEmail, setAlertEmail] = useState('');
  useEffect(() => {
    if (alertSinkQ.data) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- hydrates the editable form from the fetched server value
      setAlertSink(alertSinkQ.data.sink);
      setAlertWebhook(alertSinkQ.data.webhookUrl ?? '');
      setAlertEmail(alertSinkQ.data.email ?? '');
    }
  }, [alertSinkQ.data]);
  function currentValues(): SavedValues {
    return {
      name, profileName, roles, industries, remotePreference,
      mode, cap, salaryMin, minMatch, timezone,
      currencyOverride, locale, hoursPerWeek,
      salaryDisclosed, allowUndisclosed,
      locations, jobTypes, blockCompanies, blockKeywords,
      notifyNewJobs, notifyReplies, notifyInterviews,
      workAuthorization, requiresSponsorship, noticePeriod, willingToRelocate,
      phone, linkedinUrl, portfolioUrl,
      experienceYears,
      eeoGender, eeoRaceEthnicity, eeoVeteranStatus, eeoDisabilityStatus,
    };
  }
  function applyValues(v: SavedValues) {
    applyProfileValues(v); applyAutomationValues(v);
  }
  function applyQaValues(qa: QaValues) {
    setWorkAuthorization(qa.workAuthorization);
    setRequiresSponsorship(qa.requiresSponsorship);
    setNoticePeriod(qa.noticePeriod);
    setWillingToRelocate(qa.willingToRelocate);
    setPhone(qa.phone);
    setLinkedinUrl(qa.linkedinUrl);
    setPortfolioUrl(qa.portfolioUrl);
    setExperienceYears(qa.experienceYears);
    setEeoGender(qa.eeoGender);
    setEeoRaceEthnicity(qa.eeoRaceEthnicity);
    setEeoVeteranStatus(qa.eeoVeteranStatus);
    setEeoDisabilityStatus(qa.eeoDisabilityStatus);
  }
  function applyProfileValues(v: SavedValues) {
    setName(v.name); setProfileName(v.profileName); setRoles(v.roles);
    setIndustries(v.industries); setRemotePreference(v.remotePreference);
    setSalaryMin(v.salaryMin); setMinMatch(v.minMatch); setTimezone(v.timezone);
    setCurrencyOverride(v.currencyOverride); setLocale(v.locale); setHoursPerWeek(v.hoursPerWeek);
    setSalaryDisclosed(v.salaryDisclosed); setAllowUndisclosed(v.allowUndisclosed);
    setLocations(v.locations); setJobTypes(v.jobTypes);
    setBlockCompanies(v.blockCompanies); setBlockKeywords(v.blockKeywords);
    setNotifyNewJobs(v.notifyNewJobs); setNotifyReplies(v.notifyReplies); setNotifyInterviews(v.notifyInterviews);
    applyQaValues(v);
  }
  function applyAutomationValues(v: SavedValues) {
    setMode(v.mode); setCap(v.cap);
  }
  function resetProfile() { if (saved) { applyValues(saved); clearProfileDirty(); setMsg('Profile changes discarded — showing the saved values.'); } }
  function resetAutomation() { if (saved) { setMode(saved.mode); setCap(saved.cap); clearAutomationDirty(); setMsg('Automation changes discarded — showing the saved values.'); } }

  useEffect(() => {
    if (q.data) {
      const qa = qaValuesFromProfile(activeProfileRef.current);
      const v: SavedValues = {
        name: me.data?.name ?? '',
        profileName: q.data.activeProfileName ?? '',
        roles: (q.data.roles ?? []).join(', '),
        industries: (q.data.industries ?? []).join(', '),
        remotePreference: q.data.remotePreference ?? '',
        mode: q.data.mode, cap: q.data.autoCapPerDay,
        salaryMin: q.data.salaryMin != null ? String(q.data.salaryMin) : '',
        minMatch: q.data.minMatch != null ? String(q.data.minMatch) : '',
        timezone: q.data.timezone ?? '',
        currencyOverride: q.data.currencyOverride ?? '',
        locale: q.data.locale ?? '',
        hoursPerWeek: q.data.hoursPerWeek != null ? String(q.data.hoursPerWeek) : '40',
        salaryDisclosed: q.data.salaryMustBeDisclosed, allowUndisclosed: q.data.allowAutoApplyUndisclosedSalary,
        locations: (q.data.locations ?? []).join(', '), jobTypes: q.data.jobTypes ?? [],
        blockCompanies: ((q.data as Settings & { blocklistedCompanies?: string[] }).blocklistedCompanies ?? []).join(', '),
        blockKeywords: ((q.data as Settings & { blocklistedKeywords?: string[] }).blocklistedKeywords ?? []).join(', '),
        notifyNewJobs: typeof (q.data.notificationPreferences as Record<string, unknown>)?.newJobs === 'boolean' ? (q.data.notificationPreferences as Record<string, unknown>).newJobs as boolean : true,
        notifyReplies: typeof (q.data.notificationPreferences as Record<string, unknown>)?.replies === 'boolean' ? (q.data.notificationPreferences as Record<string, unknown>).replies as boolean : true,
        notifyInterviews: typeof (q.data.notificationPreferences as Record<string, unknown>)?.interviews === 'boolean' ? (q.data.notificationPreferences as Record<string, unknown>).interviews as boolean : true,
        ...qa,
      };
      setSettings(q.data); setAutoStopped(q.data.autoStopped);
      // The saved snapshot always comes from the server (it is what
      // Reset restores to). The fields only take the server values when
      // the user has not already edited them — a late load must never
      // overwrite an edit made while the data was still loading.
      setSaved(v);
      setEffectiveCurrency(q.data.currency ?? '');
      if (!profileDirtyRef.current) { applyProfileValues(v); clearProfileDirty(); }
      if (!automationDirtyRef.current) { applyAutomationValues(v); clearAutomationDirty(); }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- applyProfileValues only invokes stable React setState dispatchers
  }, [q.data, me.data, setSettings, setAutoStopped]);

  useEffect(() => {
    if (!activeProfile) return;
    const switchedProfile = hydratedProfileIdRef.current !== null && hydratedProfileIdRef.current !== activeProfile.id;
    hydratedProfileIdRef.current = activeProfile.id;
    const qa = qaValuesFromProfile(activeProfile);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- syncs per-profile Q&A defaults when active profile loads or switches
    setSaved((prev) => (prev ? { ...prev, ...qa } : prev));
    if (switchedProfile) {
      applyQaValues(qa);
      clearProfileDirty();
    } else if (!profileDirtyRef.current) {
      applyQaValues(qa);
    }
  }, [activeProfile]);

  // eslint-disable-next-line react-hooks/set-state-in-effect -- hydrates the name field and saved snapshot from the fetched account
  useEffect(() => { if (me.data) { if (!profileDirtyRef.current) setName(me.data.name ?? ''); setSaved((s) => (s ? { ...s, name: me.data?.name ?? '' } : s)); } }, [me.data]);
  // Plugin toggles reflect the stored state: loading them is what makes
  // a toggle survive a reload (QA round 3 — the page used to initialise
  // every toggle to On and never read the server).
  useEffect(() => {
    if (pluginsQ.data) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- hydrates plugin toggles from the stored server state
      setPluginState(Object.fromEntries(pluginsQ.data.map((p) => [p.pluginId, p.enabled])));
    }
  }, [pluginsQ.data]);
  // Each editable section saves only its own fields, merged over the last
  // saved values — saving Profile never persists an unsaved Automation
  // edit (and vice versa), so a section save can never discard edits made
  // in another section.
  const saveProfile = useMutation({
    mutationFn: async () => {
      const base = saved ?? currentValues();
      const v = { ...base, ...currentValues(), mode: base.mode, cap: base.cap };
      let updatedName: string | null = null;
      if (v.name !== (me.data?.name ?? '')) {
        const u = await api.updateMe(v.name.trim());
        updatedName = u.name ?? '';
      }
      const s = await api.updateSettings(profilePayload(v));
      const targetProfileId = activeProfileRef.current?.id ?? q.data?.activeProfileId ?? null;
      let updatedProfile = null;
      if (targetProfileId && typeof api.updateProfile === 'function') {
        updatedProfile = await api.updateProfile(targetProfileId, profileQaPayload(v));
      }
      return { settings: s, name: updatedName, profile: updatedProfile };
    },
    onSuccess: ({ settings: s, name: updatedName, profile: updatedProfile }) => {
      setSettings(s);
      if (updatedProfile) setActiveProfile(updatedProfile);
      // Write the saved name straight into the me cache: a refetch here
      // could land before the server has it and overwrite the field.
      if (updatedName !== null) qc.setQueryData(['me'], (old: unknown) => ({ ...((old as Record<string, unknown>) ?? {}), name: updatedName }));
      setSaved((prev) => (prev ? { ...prev, ...currentValues(), mode: prev.mode, cap: prev.cap } : currentValues()));
      clearProfileDirty(); setSavedSection('profile'); setMsg('Profile saved.');
      void qc.invalidateQueries({ queryKey: ['profiles'] });
      void qc.invalidateQueries({ queryKey: ['jobs'] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not save your profile.'),
  });
  const createProfileMut = useMutation({
    mutationFn: () => {
      const active = profilesQ.data?.find((p) => p.isActive) ?? profilesQ.data?.[0];
      return api.createProfile({
        name: newProfileName.trim(),
        copyFromProfileId: copyCurrentRules ? (active?.id ?? null) : null,
        activate: true,
      });
    },
    onSuccess: (p) => {
      setNewProfileName('');
      setActiveProfile(p);
      hydratedProfileIdRef.current = p.id;
      const qa = qaValuesFromProfile(p);
      applyQaValues(qa);
      setSaved((prev) => (prev ? { ...prev, ...qa } : prev));
      clearProfileDirty();
      setMsg(`Created and switched to profile "${p.name}".`);
      void qc.invalidateQueries();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not create profile.'),
  });
  const activateProfileMut = useMutation({
    mutationFn: (profileId: string) => api.activateProfile(profileId),
    onSuccess: (p) => {
      setActiveProfile(p);
      hydratedProfileIdRef.current = p.id;
      const qa = qaValuesFromProfile(p);
      applyQaValues(qa);
      setSaved((prev) => (prev ? { ...prev, ...qa } : prev));
      clearProfileDirty();
      setMsg(`Switched active profile to "${p.name}".`);
      void qc.invalidateQueries();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not switch profile.'),
  });
  const deleteProfileMut = useMutation({
    mutationFn: (profileId: string) => api.deleteProfile(profileId),
    onSuccess: () => {
      clearProfileDirty();
      setMsg('Profile deleted.');
      void qc.invalidateQueries();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not delete profile.'),
  });
  const saveAutomation = useMutation({
    mutationFn: async () => {
      const base = saved ?? currentValues();
      return api.updateSettings(profilePayload({ ...base, mode, cap }));
    },
    onSuccess: (s) => {
      setSettings(s);
      setSaved((prev) => (prev ? { ...prev, mode, cap } : currentValues()));
      clearAutomationDirty(); setSavedSection('automation'); setMsg('Automation saved. Mode changes are recorded in Activity.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not save automation.'),
  });
  // Instant stop (spec §4): persisted server-side, so it halts Hybrid/Auto
  // preparing immediately even if this tab closes. Review is unaffected.
  const stopPreparing = useMutation({
    mutationFn: (stopped: boolean) => api.updateSettings({ autoStopped: stopped }),
    onSuccess: (s) => { setSettings(s); setAutoStopped(s.autoStopped); setMsg(s.autoStopped ? 'Preparing stopped. Hybrid/Auto preparing is paused.' : 'Preparing resumed. Mode rules still apply.'); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not change the stop state.'),
  });
  const togglePlugin = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => api.togglePlugin(id, enabled),
    onSuccess: (r) => setPluginState((p) => ({ ...p, [r.pluginId]: r.enabled })),
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not change this feature.'),
  });
  // Alerting sink: in-app only unless this user points alerts elsewhere.
  const saveAlertSink = useMutation({
    mutationFn: () => api.putAlertSink({
      sink: alertSink,
      webhookUrl: alertWebhook.trim() || undefined,
      email: alertEmail.trim() || undefined,
    }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['alert-sink'] });
      setMsg(alertSink === 'none' ? 'Alerts will stay in the app only.' : 'Alert destination saved.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not save the alert destination.'),
  });

  return {
    name, setName, profileName, setProfileName, roles, setRoles, industries, setIndustries,
    remotePreference, setRemotePreference, newProfileName, setNewProfileName, copyCurrentRules, setCopyCurrentRules,
    mode, setMode, cap, setCap, salaryMin, setSalaryMin, minMatch, setMinMatch, timezone, setTimezone,
    currencyOverride, setCurrencyOverride, locale, setLocale, hoursPerWeek, setHoursPerWeek, effectiveCurrency,
    salaryDisclosed, setSalaryDisclosed, allowUndisclosed, setAllowUndisclosed, locations, setLocations,
    jobTypes, setJobTypes, blockCompanies, setBlockCompanies, blockKeywords, setBlockKeywords,
    notifyNewJobs, setNotifyNewJobs, notifyReplies, setNotifyReplies, notifyInterviews, setNotifyInterviews,
    workAuthorization, setWorkAuthorization, requiresSponsorship, setRequiresSponsorship,
    noticePeriod, setNoticePeriod, willingToRelocate, setWillingToRelocate,
    phone, setPhone, linkedinUrl, setLinkedinUrl, portfolioUrl, setPortfolioUrl,
    experienceYears, setExperienceYears,
    eeoGender, setEeoGender, eeoRaceEthnicity, setEeoRaceEthnicity,
    eeoVeteranStatus, setEeoVeteranStatus, eeoDisabilityStatus, setEeoDisabilityStatus,
    profileDirty, automationDirty, markProfileDirty, markAutomationDirty, resetProfile, resetAutomation,
    saveProfile, createProfileMut, activateProfileMut, deleteProfileMut, saveAutomation, stopPreparing, togglePlugin,
    pluginState, autoStopped, alertSink, setAlertSink, alertWebhook, setAlertWebhook, alertEmail, setAlertEmail, saveAlertSink,
  };
}
