import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../lib/api';
import { hasInstallToken, useAppStore } from '../store/app-store';
import type { JobType, RemotePreference } from '../lib/types';
import { CiosMark } from './icons/cios-mark';
import { UiIcon, type UiIconName } from './icons/ui-icon';
import { ResumeProfileImportModal } from './resume-profile-import-modal';
import { markTourCompleted } from './spotlight-tour';

const JOB_TYPES: JobType[] = ['full-time', 'part-time', 'contract', 'casual', 'internship'];
const DISMISS_KEY = 'cios-onboarding-dismissed';

type OnboardingStage = 'welcome' | 'touring' | 'setup';

interface ValueRow {
  icon: UiIconName;
  titleKey: string;
  bodyKey: string;
}

const WELCOME_VALUES: readonly ValueRow[] = [
  {
    icon: 'shield-check',
    titleKey: 'onboarding.valuePrivateTitle',
    bodyKey: 'onboarding.valuePrivateBody',
  },
  {
    icon: 'document',
    titleKey: 'onboarding.valueResumeTitle',
    bodyKey: 'onboarding.valueResumeBody',
  },
  {
    icon: 'chat',
    titleKey: 'onboarding.valueAssistantTitle',
    bodyKey: 'onboarding.valueAssistantBody',
  },
];

/** Auto-prompted 3-stage onboarding journey after account sign-up/sign-in when
 * required profile fields (name, locations, jobTypes) are incomplete:
 * Stage 1 (Warm Welcome) -> Stage 2 (Interactive Spotlight Tour) -> Stage 3 (Resume Import & Quick Setup).
 * Does not hijack install-token sessions unless explicitly requested via ?onboarding=1. */
export function OnboardingModal() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const user = useAppStore((s) => s.user);
  const setAuthUser = useAppStore((s) => s.setAuthUser);
  const tourOpen = useAppStore((s) => s.tourOpen);
  const startTour = useAppStore((s) => s.startTour);
  const [params, setParams] = useSearchParams();
  const forceOpen = params.get('onboarding') === '1';
  const [dismissed, setDismissed] = useState<boolean>(() => {
    try { return sessionStorage.getItem(DISMISS_KEY) === '1'; } catch { return false; }
  });
  const [stage, setStage] = useState<OnboardingStage>('welcome');

  const isAccountSession = user !== null && !hasInstallToken();
  const enabled = typeof api.getMe === 'function' && (forceOpen || (isAccountSession && !dismissed));
  const meQ = useQuery({ queryKey: ['me'], queryFn: () => api.getMe(), retry: false, enabled });
  const profilesQ = useQuery({
    queryKey: ['profiles'],
    queryFn: () => api.listProfiles?.() ?? Promise.resolve([]),
    retry: false,
    enabled: enabled && typeof api.listProfiles === 'function',
  });

  // Same defect class as AppShell: a non-array 200 from /api/v1/profiles (SPA
  // fallback, proxy page) would otherwise throw on .find() during render and
  // white-screen the app before onboarding can even decide to hide itself.
  const profiles = Array.isArray(profilesQ.data) ? profilesQ.data : [];
  const activeProfile = profiles.find((p) => p.isActive) ?? profiles[0];
  const needsOnboarding = forceOpen || (meQ.data?.onboardingComplete === false && !dismissed);
  const trimmedAccountName = (meQ.data?.name || '').trim();
  const needsNameInput = !trimmedAccountName;

  const [name, setName] = useState('');
  const [profileName, setProfileName] = useState('Default');
  const [roles, setRoles] = useState('');
  const [locations, setLocations] = useState('');
  const [remotePref, setRemotePref] = useState<RemotePreference>('any');
  const [jobTypes, setJobTypes] = useState<JobType[]>(['full-time']);
  const [timezone, setTimezone] = useState('');
  const [error, setError] = useState('');
  const [seeded, setSeeded] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [resumeImported, setResumeImported] = useState(false);
  const [importedResume, setImportedResume] = useState<Record<string, unknown> | null>(null);

  useEffect(() => {
    if (!needsOnboarding || seeded || !meQ.data) return;
    // Wait for the profiles query so an existing custom profile name/rules seed correctly.
    if (typeof api.listProfiles === 'function' && profilesQ.isPending) return;
    if (!resumeImported) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- one-time form seed from fetched data, guarded by `seeded`
      setName(meQ.data.name ?? '');
      if (activeProfile) {
        setProfileName(activeProfile.name || 'Default');
        setRoles((activeProfile.roles ?? []).join(', '));
        setLocations((activeProfile.locations ?? []).join(', '));
        setRemotePref(activeProfile.remotePreference ?? 'any');
        if (activeProfile.jobTypes.length > 0) setJobTypes(activeProfile.jobTypes);
      }
    }
    try {
      const detected = Intl.DateTimeFormat().resolvedOptions().timeZone;
      if (detected) setTimezone(detected);
    } catch { /* ignore */ }
    setSeeded(true);
  }, [needsOnboarding, seeded, meQ.data, activeProfile, profilesQ.isPending, resumeImported]);

  function clearUrlFlag() {
    if (!forceOpen) return;
    const next = new URLSearchParams(params);
    next.delete('onboarding');
    setParams(next, { replace: true });
  }

  function skip() {
    setDismissed(true);
    markTourCompleted();
    try { sessionStorage.setItem(DISMISS_KEY, '1'); } catch { /* ignore */ }
    clearUrlFlag();
  }

  function handleStartTour() {
    setStage('touring');
    startTour();
  }

  function handleSkipTourToSetup() {
    markTourCompleted();
    setStage('setup');
  }

  function toggleJobType(jt: JobType) {
    setJobTypes((xs) => (xs.includes(jt) ? xs.filter((x) => x !== jt) : [...xs, jt]));
  }

  const save = useMutation({
    mutationFn: async () => {
      const locs = locations.split(',').map((s) => s.trim()).filter(Boolean);
      const roleList = roles.split(',').map((s) => s.trim()).filter(Boolean);
      const effectiveName = (name.trim() || meQ.data?.name || '').trim();
      const status = await api.completeOnboarding({
        name: effectiveName,
        profileName: profileName.trim() || 'Default',
        locations: locs,
        jobTypes,
        roles: roleList,
        remotePreference: remotePref,
        timezone: timezone.trim() || null,
      });
      if (importedResume && typeof api.updateMasterResume === 'function') {
        await api.updateMasterResume(
          importedResume,
          activeProfile?.id ? { profileId: activeProfile.id } : undefined,
        );
      }
      return status;
    },
    onSuccess: (status) => {
      setDismissed(true);
      if (status.complete) {
        markTourCompleted();
        try { sessionStorage.removeItem(DISMISS_KEY); } catch { /* ignore */ }
      }
      if (user) {
        setAuthUser({
          ...user,
          name: status.profile.name ?? user.name,
          onboardingComplete: status.complete,
          missingProfileFields: status.missing,
        });
      }
      clearUrlFlag();
      void qc.invalidateQueries({ queryKey: ['me'] });
      void qc.invalidateQueries({ queryKey: ['settings'] });
      void qc.invalidateQueries({ queryKey: ['profiles'] });
      void qc.invalidateQueries({ queryKey: ['master-resume'] });
      void qc.invalidateQueries({ queryKey: ['jobs'] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : t('onboarding.saveError')),
  });

  if (!enabled || !needsOnboarding || meQ.isPending) return null;

  // Stage 2 ('touring'): hide the modal while SpotlightTour is active; the
  // moment tourOpen flips back to false (Finish, Skip, Escape, or zero visible
  // targets in a headless render), cleanly advance to Stage 3 ('setup').
  const effectiveStage: OnboardingStage = stage === 'touring' && !tourOpen ? 'setup' : stage;

  if (effectiveStage === 'touring') {
    return null;
  }

  if (effectiveStage === 'welcome') {
    const headline = trimmedAccountName
      ? t('onboarding.welcomeTitleNamed', { name: trimmedAccountName })
      : t('onboarding.welcomeTitle');

    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: 'var(--color-overlay)' }}>
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="onboarding-title"
          className="card max-h-[90vh] w-full max-w-md overflow-y-auto p-7"
        >
          <div className="flex flex-col items-center text-center">
            <CiosMark size={44} />
            <span
              className="mt-3 inline-flex items-center rounded-full px-3 py-1 text-xs font-semibold"
              style={{
                background: 'var(--color-primary-subtle)',
                color: 'var(--color-ink)',
                border: '1px solid var(--color-primary-border)',
              }}
            >
              {t('onboarding.welcomeBadge')}
            </span>
            <h2 id="onboarding-title" className="mt-3 text-2xl font-bold text-ink">
              {headline}
            </h2>
            <p className="mt-2 text-sm text-muted">
              {t('onboarding.welcomeSubtitle')}
            </p>
          </div>

          <ul className="mt-6 space-y-3 text-start">
            {WELCOME_VALUES.map((item) => (
              <li
                key={item.titleKey}
                className="flex items-start gap-3 rounded-xl border border-border p-3"
                style={{ background: 'var(--color-surface-muted)' }}
              >
                <span
                  aria-hidden="true"
                  className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg"
                  style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)' }}
                >
                  <UiIcon name={item.icon} size={18} />
                </span>
                <div className="min-w-0">
                  <p className="text-sm font-semibold text-ink">{t(item.titleKey)}</p>
                  <p className="mt-0.5 text-xs text-muted">{t(item.bodyKey)}</p>
                </div>
              </li>
            ))}
          </ul>

          <div className="mt-6 flex flex-col gap-2">
            <button type="button" className="btn-primary w-full" onClick={handleStartTour}>
              {t('onboarding.takeTourButton')}
            </button>
            <button type="button" className="btn-secondary w-full" onClick={handleSkipTourToSetup}>
              {t('onboarding.skipTourToSetupButton')}
            </button>
            <button type="button" className="btn-ghost w-full text-xs" onClick={skip}>
              {t('onboarding.exploreOnMyOwnButton')}
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: 'var(--color-overlay)' }}>
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="onboarding-title"
        className="card max-h-[90vh] w-full max-w-lg overflow-y-auto p-6"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-3">
          <ol aria-label={t('onboarding.stepsAria')} className="flex flex-wrap items-center gap-1.5 text-xs">
            <li className="inline-flex items-center gap-1 font-medium text-muted">
              <span>{t('onboarding.stepWelcome')}</span>
              <UiIcon name="check" size={12} className="text-primary" />
            </li>
            <li aria-hidden="true" className="text-muted">·</li>
            <li className="inline-flex items-center gap-1 font-medium text-muted">
              <span>{t('onboarding.stepTour')}</span>
              <UiIcon name="check" size={12} className="text-primary" />
            </li>
            <li aria-hidden="true" className="text-muted">·</li>
            <li
              aria-current="step"
              className="inline-flex items-center rounded-full px-2.5 py-0.5 font-semibold"
              style={{
                background: 'var(--color-primary-subtle)',
                color: 'var(--color-ink)',
                border: '1px solid var(--color-primary-border)',
              }}
            >
              {t('onboarding.stepSetup')}
            </li>
          </ol>

          <button
            type="button"
            className="btn-ghost min-h-touch shrink-0 px-2.5 text-xs"
            onClick={handleStartTour}
          >
            {t('onboarding.replayTour')}
          </button>
        </div>

        <h2 id="onboarding-title" className="mt-4 text-xl font-bold text-ink">{t('onboarding.title')}</h2>
        <p className="mt-1 text-sm text-muted">
          {t('onboarding.subtitle')}
        </p>

        {typeof api.extractProfileFromResume === 'function' && (
          <div
            className="mt-4 rounded-xl border p-4"
            style={{
              background: 'var(--color-primary-subtle)',
              borderColor: 'var(--color-primary-border)',
            }}
          >
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="min-w-0 flex-1">
                <p className="text-sm font-bold text-ink">{t('onboarding.resumeCardTitle')}</p>
                <p className="mt-0.5 text-xs text-muted">{t('onboarding.resumeCardBody')}</p>
              </div>
              <button
                type="button"
                className="btn-primary shrink-0 text-xs"
                onClick={() => setImportOpen(true)}
              >
                <UiIcon name="upload" size={15} />
                {t('onboarding.importResumeButton')}
              </button>
            </div>
            {resumeImported && (
              <span
                role="status"
                className="mt-2.5 inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold"
                style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}
              >
                <UiIcon name="check" size={13} />
                {t('onboarding.resumeImportedBadge')}
              </span>
            )}
          </div>
        )}

        <form
          className="mt-4 space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            setError('');
            if (needsNameInput && !name.trim()) { setError(t('onboarding.nameRequiredError')); return; }
            if (!locations.split(',').some((s) => s.trim())) { setError(t('onboarding.locationRequiredError')); return; }
            if (jobTypes.length === 0) { setError(t('onboarding.jobTypeRequiredError')); return; }
            save.mutate();
          }}
        >
          <div className={needsNameInput ? 'grid gap-3 sm:grid-cols-2' : ''}>
            {needsNameInput && (
              <div>
                <label htmlFor="onb-name" className="text-sm font-semibold text-ink">{t('onboarding.yourNameLabel')}</label>
                <input
                  id="onb-name"
                  className="input mt-1"
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={t('onboarding.yourNamePlaceholder')}
                />
              </div>
            )}
            <div>
              <label htmlFor="onb-profile-name" className="text-sm font-semibold text-ink">{t('onboarding.profileNameLabel')}</label>
              <input
                id="onb-profile-name"
                className="input mt-1"
                value={profileName}
                onChange={(e) => setProfileName(e.target.value)}
                placeholder={t('onboarding.profileNamePlaceholder')}
              />
            </div>
          </div>

          <div>
            <label htmlFor="onb-roles" className="text-sm font-semibold text-ink">{t('onboarding.targetRolesLabel')}</label>
            <input
              id="onb-roles"
              className="input mt-1"
              value={roles}
              onChange={(e) => setRoles(e.target.value)}
              placeholder={t('onboarding.targetRolesPlaceholder')}
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="onb-locations" className="text-sm font-semibold text-ink">{t('onboarding.locationsLabel')}</label>
              <input
                id="onb-locations"
                className="input mt-1"
                required
                value={locations}
                onChange={(e) => setLocations(e.target.value)}
                placeholder={t('onboarding.locationsPlaceholder')}
              />
            </div>
            <div>
              <label htmlFor="onb-remote" className="text-sm font-semibold text-ink">{t('onboarding.workArrangementLabel')}</label>
              <select
                id="onb-remote"
                className="input mt-1"
                value={remotePref}
                onChange={(e) => setRemotePref(e.target.value as RemotePreference)}
              >
                <option value="any">{t('onboarding.arrangementAny')}</option>
                <option value="remote">{t('onboarding.arrangementRemote')}</option>
                <option value="hybrid">{t('onboarding.arrangementHybrid')}</option>
                <option value="onsite">{t('onboarding.arrangementOnsite')}</option>
              </select>
            </div>
          </div>

          <fieldset>
            <legend className="text-sm font-semibold text-ink">{t('onboarding.jobTypesLegend')}</legend>
            <div className="mt-1.5 flex flex-wrap gap-2">
              {JOB_TYPES.map((jt) => {
                const selected = jobTypes.includes(jt);
                return (
                  <button
                    key={jt}
                    type="button"
                    aria-pressed={selected}
                    onClick={() => toggleJobType(jt)}
                    className="inline-flex min-h-touch items-center gap-1.5 rounded-full border px-3.5 py-1.5 text-sm font-medium transition-colors"
                    style={
                      selected
                        ? {
                            background: 'var(--color-primary-subtle)',
                            borderColor: 'var(--color-primary)',
                            color: 'var(--color-ink)',
                          }
                        : {
                            background: 'var(--color-surface)',
                            borderColor: 'var(--color-control-border, var(--color-border))',
                            color: 'var(--color-body)',
                          }
                    }
                  >
                    {selected && <UiIcon name="check" size={14} className="text-primary" />}
                    {t(`jobs.jobTypeOptions.${jt}`, { defaultValue: jt })}
                  </button>
                );
              })}
            </div>
          </fieldset>

          <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between sm:gap-3">
            <label htmlFor="onb-tz" className="shrink-0 text-xs font-medium text-muted">
              {t('onboarding.timezoneLabel')}
            </label>
            <input
              id="onb-tz"
              dir="ltr"
              className="input text-xs sm:w-48"
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              placeholder={t('onboarding.timezonePlaceholder')}
            />
          </div>

          {error && <p role="alert" className="text-sm" style={{ color: 'var(--color-error)' }}>{error}</p>}

          <div className="flex flex-wrap justify-end gap-2 pt-2">
            <button type="button" className="btn-secondary" onClick={skip}>{t('onboarding.skipButton')}</button>
            <button type="submit" className="btn-primary" disabled={save.isPending}>
              {save.isPending ? t('common.saving') : t('onboarding.submitButton')}
            </button>
          </div>
        </form>
      </div>
      <ResumeProfileImportModal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        profileId={activeProfile?.id ?? null}
        showSaveMasterOption={false}
        currentProfile={{
          fullName: name || meQ.data?.name || '',
          locations: locations.split(',').map((s) => s.trim()).filter(Boolean),
          roles: roles.split(',').map((s) => s.trim()).filter(Boolean),
        }}
        onApplyLocal={(selected) => {
          if (selected.fullName) {
            setName(selected.fullName);
            setProfileName(selected.fullName);
          }
          if (selected.roles?.length) setRoles(selected.roles.join(', '));
          if (selected.locations?.length) setLocations(selected.locations.join(', '));
          if (selected.jobTypes?.length) setJobTypes(selected.jobTypes);
          if (selected.remotePreference) setRemotePref(selected.remotePreference);
          if (selected.resumeContent && Object.keys(selected.resumeContent).length > 0) {
            setImportedResume(selected.resumeContent as Record<string, unknown>);
          }
          setResumeImported(true);
        }}
      />
    </div>
  );
}
