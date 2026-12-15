import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { ProfileSettingsModel } from '../hooks/use-profile-settings';
import type { SettingsQueries } from '../hooks/use-settings-queries';
import type { SectionId } from '../constants';
import type { SetConfirm } from '../types';
import type { JobType } from '../../../lib/types';
import { api } from '../../../lib/api';
import { useAppStore } from '../../../store/app-store';
import {
  COMPLETE_PROFILE_AGENT_PROMPT,
  CORE_PROFILE_FIELDS,
  ResumeProfileImportModal,
  coreFieldLabelKey,
  missingProfileCoreFields,
  type CoreProfileSnapshot,
} from '../../../components/resume-profile-import-modal';

export type ProfileTabProps = ProfileSettingsModel & { queries: SettingsQueries; savedSection: SectionId | null; setConfirm: SetConfirm };

export function ProfileTab(props: ProfileTabProps) {
  const { t } = useTranslation();
  const { name, setName, profileName, setProfileName, roles, setRoles, industries, setIndustries, remotePreference, setRemotePreference, newProfileName, setNewProfileName, copyCurrentRules, setCopyCurrentRules, salaryMin, setSalaryMin, minMatch, setMinMatch, timezone, setTimezone, currencyOverride, setCurrencyOverride, locale, setLocale, hoursPerWeek, setHoursPerWeek, effectiveCurrency, salaryDisclosed, setSalaryDisclosed, allowUndisclosed, setAllowUndisclosed, locations, setLocations, jobTypes, setJobTypes, blockCompanies, setBlockCompanies, blockKeywords, setBlockKeywords, notifyNewJobs, setNotifyNewJobs, notifyReplies, setNotifyReplies, notifyInterviews, setNotifyInterviews, workAuthorization, setWorkAuthorization, requiresSponsorship, setRequiresSponsorship, noticePeriod, setNoticePeriod, willingToRelocate, setWillingToRelocate, phone, setPhone, linkedinUrl, setLinkedinUrl, portfolioUrl, setPortfolioUrl, experienceYears, setExperienceYears, eeoGender, setEeoGender, eeoRaceEthnicity, setEeoRaceEthnicity, eeoVeteranStatus, setEeoVeteranStatus, eeoDisabilityStatus, setEeoDisabilityStatus, profileDirty, markProfileDirty, resetProfile, saveProfile, createProfileMut, activateProfileMut, deleteProfileMut, alertSink, setAlertSink, alertWebhook, setAlertWebhook, alertEmail, setAlertEmail, saveAlertSink, savedSection, setConfirm } = props;
  const { profilesQ, alertSinkQ, savedSearchesQ } = props.queries;
  const openAgentWithPrompt = useAppStore((s) => s.openAgentWithPrompt);
  const [importOpen, setImportOpen] = useState(false);
  const activeProfile = profilesQ.data?.find((p) => p.isActive) ?? profilesQ.data?.[0] ?? null;

  const currentSnapshot: CoreProfileSnapshot = {
    fullName: name,
    phone,
    locations: locations.split(',').map((s) => s.trim()).filter(Boolean),
    linkedinUrl,
    portfolioUrl,
    roles: roles.split(',').map((s) => s.trim()).filter(Boolean),
    industries: industries.split(',').map((s) => s.trim()).filter(Boolean),
    jobTypes,
    remotePreference: remotePreference && remotePreference !== 'any' ? remotePreference : null,
    experienceYears: experienceYears.trim() ? Number(experienceYears) : null,
    salaryMin: salaryMin.trim() ? Number(salaryMin) : null,
    workAuthorization,
    requiresSponsorship: requiresSponsorship === '' ? null : requiresSponsorship === 'true',
    noticePeriod,
    willingToRelocate: willingToRelocate === '' ? null : willingToRelocate === 'true',
  };
  const missingCore = missingProfileCoreFields(currentSnapshot);
  const totalCore = CORE_PROFILE_FIELDS.length;
  const filledCore = totalCore - missingCore.length;
  const completenessPct = Math.round((filledCore / totalCore) * 100);

  return (
          <section className="card p-5" aria-labelledby="profile">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 id="profile" className="text-lg font-semibold text-ink">{t('settings.profile.heading')}</h2>
                <p className="mt-1 text-sm text-muted">{t('settings.profile.intro')}</p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {typeof api.extractProfileFromResume === 'function' && (
                  <button
                    type="button"
                    className="btn-soft shrink-0 text-xs"
                    onClick={() => setImportOpen(true)}
                  >
                    {t('profileImport.openButton')}
                  </button>
                )}
                <button
                  type="button"
                  className="btn-secondary shrink-0 text-xs"
                  onClick={() => openAgentWithPrompt(COMPLETE_PROFILE_AGENT_PROMPT)}
                >
                  {t('profileImport.completeWithAssistant')}
                </button>
              </div>
            </div>
            {missingCore.length > 0 && (
              <div
                data-testid="profile-completeness-banner"
                className="mt-4 rounded-lg border border-border p-3.5"
                style={{ background: 'var(--color-surface-muted)' }}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-semibold text-ink">
                      {t('profileImport.completenessHeading', { pct: completenessPct, missing: missingCore.length })}
                    </p>
                    <p className="mt-0.5 text-xs text-muted">
                      {t('profileImport.completenessMissingList', {
                        fields: missingCore.slice(0, 5).map((k) => t(coreFieldLabelKey(k))).join(', '),
                      })}
                      {missingCore.length > 5 ? ` (+${missingCore.length - 5})` : ''}
                    </p>
                  </div>
                  <button
                    type="button"
                    className="btn-soft shrink-0 text-xs"
                    onClick={() => openAgentWithPrompt(COMPLETE_PROFILE_AGENT_PROMPT)}
                  >
                    {t('profileImport.askAssistantRemaining', { count: missingCore.length })}
                  </button>
                </div>
                <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full" style={{ background: 'var(--color-border)' }}>
                  <div
                    className="h-full rounded-full transition-all"
                    style={{ width: `${completenessPct}%`, background: 'var(--color-primary)' }}
                  />
                </div>
              </div>
            )}
            {profilesQ.data && profilesQ.data.length > 0 && (
              <div className="mt-4 rounded-lg border border-border p-4" aria-label={t('settings.profile.careerProfilesHeading')}>
                <h3 className="text-base font-semibold text-ink">{t('settings.profile.careerProfilesHeading')}</h3>
                <ul className="mt-2 space-y-2">
                  {profilesQ.data.map((p) => (
                    <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border p-3">
                      <div>
                        <strong className="text-ink">{p.name}</strong>
                        <span className="block text-sm text-muted">
                          {p.isActive ? t('settings.profile.activeProfileBadge') : t('settings.profile.inactiveProfileBadge')} · {p.hasMasterResume ? t('settings.profile.masterResumeVersion', { version: p.masterResumeVersion }) : t('settings.profile.noMasterResume')}
                        </span>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {!p.isActive && (
                          <button type="button" className="btn-secondary" disabled={activateProfileMut.isPending} onClick={() => activateProfileMut.mutate(p.id)}>
                            {t('common.switch')}
                          </button>
                        )}
                        {profilesQ.data!.length > 1 && (
                          <button
                            type="button" className="btn-danger" disabled={deleteProfileMut.isPending}
                            onClick={() => setConfirm({
                              title: t('settings.profile.deleteTitle', { name: p.name }),
                              body: t('settings.profile.deleteBody'),
                              confirmLabel: t('settings.profile.deleteConfirm', { name: p.name }),
                              onConfirm: () => deleteProfileMut.mutate(p.id),
                            })}
                          >
                            {t('common.delete')}
                          </button>
                        )}
                      </div>
                    </li>
                  ))}
                </ul>
                <form
                  className="mt-3 flex flex-wrap items-end gap-3"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (newProfileName.trim()) createProfileMut.mutate();
                  }}
                >
                  <div className="min-w-48 flex-1">
                    <label htmlFor="new-career-profile" className="text-sm font-semibold text-ink">{t('settings.profile.newProfileLabel')}</label>
                    <input id="new-career-profile" className="input mt-1" value={newProfileName} onChange={(e) => setNewProfileName(e.target.value)} placeholder={t('settings.profile.newProfilePlaceholder')} />
                  </div>
                  <label className="flex min-h-touch items-center gap-2 text-sm text-ink">
                    <input type="checkbox" className="h-5 w-5" checked={copyCurrentRules} onChange={(e) => setCopyCurrentRules(e.target.checked)} />
                    <span>{t('settings.profile.copyRules')}</span>
                  </label>
                  <button type="submit" className="btn-secondary" disabled={createProfileMut.isPending || !newProfileName.trim()}>
                    {createProfileMut.isPending ? t('common.creating') : t('settings.profile.createProfile')}
                  </button>
                </form>
              </div>
            )}
            <div className="mt-4 grid gap-3 md:grid-cols-2">
              <div><label htmlFor="profile-name" className="text-sm font-semibold text-ink">{t('settings.profile.yourName')}</label><input id="profile-name" className="input mt-1" value={name} onChange={(e) => { setName(e.target.value); markProfileDirty(); }} placeholder={t('settings.profile.yourNamePlaceholder')} autoComplete="name" /></div>
              <div><label htmlFor="career-profile-name" className="text-sm font-semibold text-ink">{t('settings.profile.activeProfileName')}</label><input id="career-profile-name" className="input mt-1" value={profileName} onChange={(e) => { setProfileName(e.target.value); markProfileDirty(); }} placeholder={t('settings.profile.activeProfilePlaceholder')} /></div>
              <div><label htmlFor="target-roles" className="text-sm font-semibold text-ink">{t('settings.profile.targetRoles')}</label><input id="target-roles" className="input mt-1" value={roles} onChange={(e) => { setRoles(e.target.value); markProfileDirty(); }} placeholder={t('settings.profile.targetRolesPlaceholder')} /></div>
              <div><label htmlFor="target-industries" className="text-sm font-semibold text-ink">{t('settings.profile.industries')}</label><input id="target-industries" className="input mt-1" value={industries} onChange={(e) => { setIndustries(e.target.value); markProfileDirty(); }} placeholder={t('settings.profile.industriesPlaceholder')} /></div>
              <div><label htmlFor="remote-pref" className="text-sm font-semibold text-ink">{t('settings.profile.workArrangement')}</label>
                <select id="remote-pref" className="input mt-1" value={remotePreference === 'any' ? '' : remotePreference} onChange={(e) => { setRemotePreference(e.target.value); markProfileDirty(); }}>
                  <option value="">{t('onboarding.arrangementAny')}</option>
                  <option value="remote">{t('onboarding.arrangementRemote')}</option>
                  <option value="hybrid">{t('onboarding.arrangementHybrid')}</option>
                  <option value="onsite">{t('onboarding.arrangementOnsite')}</option>
                </select>
              </div>
              <div><label htmlFor="locs" className="text-sm font-semibold text-ink">{t('settings.profile.locations')}</label><input id="locs" className="input mt-1" value={locations} onChange={(e) => { setLocations(e.target.value); markProfileDirty(); }} /></div>
              <div><label htmlFor="sal-min" className="text-sm font-semibold text-ink">{effectiveCurrency ? t('settings.profile.minSalaryWithCurrency', { currency: effectiveCurrency }) : t('settings.profile.minSalary')}</label><input id="sal-min" className="input mt-1" type="number" min={0} value={salaryMin} onChange={(e) => { setSalaryMin(e.target.value); markProfileDirty(); }} /></div>
              <div><label htmlFor="min-match" className="text-sm font-semibold text-ink">{t('settings.profile.minMatch')}</label><input id="min-match" className="input mt-1" type="number" min={0} max={100} value={minMatch} onChange={(e) => { setMinMatch(e.target.value); markProfileDirty(); }} placeholder={t('settings.profile.minMatchPlaceholder')} /></div>
              <div><label htmlFor="experience-years" className="text-sm font-semibold text-ink">{t('profileImport.fields.experienceYears')}</label><input id="experience-years" className="input mt-1" type="number" min={0} max={70} value={experienceYears} onChange={(e) => { setExperienceYears(e.target.value); markProfileDirty(); }} placeholder="e.g. 5" /></div>
              <div><label htmlFor="timezone" className="text-sm font-semibold text-ink">{t('settings.profile.timezone')}</label><input id="timezone" dir="ltr" className="input mt-1" list="timezone-options" value={timezone} onChange={(e) => { setTimezone(e.target.value); markProfileDirty(); }} placeholder="UTC" autoComplete="off" />
                <datalist id="timezone-options">
                  {['UTC', 'Australia/Sydney', 'Australia/Melbourne', 'Australia/Brisbane', 'Australia/Adelaide', 'Pacific/Auckland', 'Asia/Singapore', 'Asia/Tokyo', 'Asia/Kolkata', 'Asia/Dubai', 'Europe/London', 'Europe/Paris', 'Europe/Berlin', 'America/New_York', 'America/Chicago', 'America/Denver', 'America/Los_Angeles', 'America/Toronto', 'America/Sao_Paulo'].map((tz) => <option key={tz} value={tz} />)}
                </datalist>
                <p className="mt-1 text-sm text-muted">{t('settings.profile.timezoneHelp')}</p></div>
              <div><label htmlFor="profile-currency" className="text-sm font-semibold text-ink">{t('settings.profile.currency')}</label><input id="profile-currency" dir="ltr" className="input mt-1" list="currency-options" value={currencyOverride} onChange={(e) => { setCurrencyOverride(e.target.value); markProfileDirty(); }} placeholder={t('settings.profile.currencyPlaceholder')} autoComplete="off" />
                <datalist id="currency-options">
                  {['USD', 'EUR', 'GBP', 'AUD', 'CAD', 'NZD', 'JPY', 'CHF', 'SEK', 'NOK', 'DKK', 'SGD', 'HKD', 'INR', 'ZAR', 'BRL', 'MXN', 'AED'].map((c) => <option key={c} value={c} />)}
                </datalist>
                <p className="mt-1 text-sm text-muted">{t('settings.profile.currencyHelp')}{effectiveCurrency ? t('settings.profile.currencyHelpCurrent', { currency: effectiveCurrency }) : ''}.</p></div>
              <div><label htmlFor="profile-locale" className="text-sm font-semibold text-ink">{t('settings.profile.locale')}</label><input id="profile-locale" dir="ltr" className="input mt-1" list="locale-options" value={locale} onChange={(e) => { setLocale(e.target.value); markProfileDirty(); }} placeholder={t('settings.profile.localePlaceholder')} autoComplete="off" />
                <datalist id="locale-options">
                  {['en-US', 'en-GB', 'en-AU', 'de-DE', 'fr-FR', 'es-ES', 'ar-SA', 'pt-BR', 'ja-JP', 'zh-CN', 'hi-IN'].map((l) => <option key={l} value={l} />)}
                </datalist>
                <p className="mt-1 text-sm text-muted">{t('settings.profile.localeHelp')}</p></div>
              <div><label htmlFor="profile-hours" className="text-sm font-semibold text-ink">{t('settings.profile.hoursPerWeek')}</label><input id="profile-hours" className="input mt-1" type="number" min={1} max={168} value={hoursPerWeek} onChange={(e) => { setHoursPerWeek(e.target.value); markProfileDirty(); }} placeholder="40" />
                <p className="mt-1 text-sm text-muted">{t('settings.profile.hoursPerWeekHelp')}</p></div>
            </div>
            <p className="mt-2 text-sm text-muted">{t('settings.profile.rulesHelp')}</p>
            <fieldset className="mt-3"><legend className="text-sm font-semibold text-ink">{t('settings.profile.jobTypes')}</legend>
              <div className="mt-1 flex flex-wrap gap-3">{(['full-time', 'part-time', 'contract', 'casual', 'internship'] as JobType[]).map((jt) => (
                <label key={jt} className="flex min-h-touch items-center gap-2 text-sm"><input type="checkbox" className="h-5 w-5" checked={jobTypes.includes(jt)} onChange={(e) => { setJobTypes(e.target.checked ? [...jobTypes, jt] : jobTypes.filter((x) => x !== jt)); markProfileDirty(); }} /> {t(`jobs.jobTypeValues.${jt}`, { defaultValue: jt })}</label>))}
              </div></fieldset>
            <label className="mt-3 flex min-h-touch items-center gap-2 text-sm font-semibold text-ink"><input type="checkbox" className="h-5 w-5" checked={salaryDisclosed} onChange={(e) => { setSalaryDisclosed(e.target.checked); markProfileDirty(); }} /> {t('settings.profile.salaryDisclosed')}</label>
            <label className="flex min-h-touch items-center gap-2 text-sm font-semibold text-ink"><input type="checkbox" className="h-5 w-5" checked={allowUndisclosed} onChange={(e) => { setAllowUndisclosed(e.target.checked); markProfileDirty(); }} /> {t('settings.profile.allowUndisclosed')}</label>
            <div className="mt-3 grid gap-3 md:grid-cols-2">
              <div><label htmlFor="block-companies" className="text-sm font-semibold text-ink">{t('settings.profile.blockCompanies')}</label><input id="block-companies" className="input mt-1" value={blockCompanies} onChange={(e) => { setBlockCompanies(e.target.value); markProfileDirty(); }} placeholder={t('settings.profile.blockCompaniesPlaceholder')} /></div>
              <div><label htmlFor="block-keywords" className="text-sm font-semibold text-ink">{t('settings.profile.blockKeywords')}</label><input id="block-keywords" className="input mt-1" value={blockKeywords} onChange={(e) => { setBlockKeywords(e.target.value); markProfileDirty(); }} placeholder={t('settings.profile.blockKeywordsPlaceholder')} /></div>
            </div>
            <h3 className="mt-5 text-base font-semibold text-ink">{t('settings.profile.qaHeading')}</h3>
            <p className="mt-1 text-sm text-muted">{t('settings.profile.qaIntro')}</p>
            <div className="mt-3 grid gap-3 md:grid-cols-2">
              <div>
                <label htmlFor="qa-work-auth" className="text-sm font-semibold text-ink">{t('settings.profile.workAuthorization')}</label>
                <input
                  id="qa-work-auth"
                  className="input mt-1"
                  list="work-auth-options"
                  value={workAuthorization}
                  onChange={(e) => { setWorkAuthorization(e.target.value); markProfileDirty(); }}
                  placeholder={t('settings.profile.workAuthorizationPlaceholder')}
                />
                <datalist id="work-auth-options">
                  {['Citizen', 'Permanent Resident', 'Work Visa', 'Requires Sponsorship'].map((opt) => <option key={opt} value={opt} />)}
                </datalist>
              </div>
              <div>
                <label htmlFor="qa-requires-sponsorship" className="text-sm font-semibold text-ink">{t('settings.profile.requiresSponsorship')}</label>
                <select
                  id="qa-requires-sponsorship"
                  className="input mt-1"
                  value={requiresSponsorship}
                  onChange={(e) => { setRequiresSponsorship(e.target.value as '' | 'true' | 'false'); markProfileDirty(); }}
                >
                  <option value="">{t('settings.profile.notSpecified')}</option>
                  <option value="false">{t('common.no')}</option>
                  <option value="true">{t('common.yes')}</option>
                </select>
              </div>
              <div>
                <label htmlFor="qa-notice-period" className="text-sm font-semibold text-ink">{t('settings.profile.noticePeriod')}</label>
                <input
                  id="qa-notice-period"
                  className="input mt-1"
                  list="notice-period-options"
                  value={noticePeriod}
                  onChange={(e) => { setNoticePeriod(e.target.value); markProfileDirty(); }}
                  placeholder={t('settings.profile.noticePeriodPlaceholder')}
                />
                <datalist id="notice-period-options">
                  {['Immediate', '2 weeks', '1 month', '2 months', '3 months'].map((opt) => <option key={opt} value={opt} />)}
                </datalist>
              </div>
              <div>
                <label htmlFor="qa-willing-relocate" className="text-sm font-semibold text-ink">{t('settings.profile.willingToRelocate')}</label>
                <select
                  id="qa-willing-relocate"
                  className="input mt-1"
                  value={willingToRelocate}
                  onChange={(e) => { setWillingToRelocate(e.target.value as '' | 'true' | 'false'); markProfileDirty(); }}
                >
                  <option value="">{t('settings.profile.notSpecified')}</option>
                  <option value="true">{t('common.yes')}</option>
                  <option value="false">{t('common.no')}</option>
                </select>
              </div>
              <div>
                <label htmlFor="qa-phone" className="text-sm font-semibold text-ink">{t('settings.profile.phone')}</label>
                <input
                  id="qa-phone"
                  dir="ltr"
                  className="input mt-1"
                  type="tel"
                  autoComplete="tel"
                  value={phone}
                  onChange={(e) => { setPhone(e.target.value); markProfileDirty(); }}
                  placeholder="+1 555 0100"
                />
              </div>
              <div>
                <label htmlFor="qa-linkedin-url" className="text-sm font-semibold text-ink">{t('settings.profile.linkedinUrl')}</label>
                <input
                  id="qa-linkedin-url"
                  dir="ltr"
                  className="input mt-1"
                  type="url"
                  value={linkedinUrl}
                  onChange={(e) => { setLinkedinUrl(e.target.value); markProfileDirty(); }}
                  placeholder="https://www.linkedin.com/in/…"
                />
              </div>
              <div>
                <label htmlFor="qa-portfolio-url" className="text-sm font-semibold text-ink">{t('settings.profile.portfolioUrl')}</label>
                <input
                  id="qa-portfolio-url"
                  dir="ltr"
                  className="input mt-1"
                  type="url"
                  value={portfolioUrl}
                  onChange={(e) => { setPortfolioUrl(e.target.value); markProfileDirty(); }}
                  placeholder="https://github.com/…"
                />
              </div>
            </div>
            <fieldset className="mt-4 rounded-lg border border-border p-3">
              <legend className="px-1 text-sm font-semibold text-ink">{t('settings.profile.eeoLegend')}</legend>
              <div className="mt-2 grid gap-3 md:grid-cols-2">
                <div>
                  <label htmlFor="qa-eeo-gender" className="text-sm font-semibold text-ink">{t('settings.profile.gender')}</label>
                  <select
                    id="qa-eeo-gender"
                    className="input mt-1"
                    value={eeoGender}
                    onChange={(e) => { setEeoGender(e.target.value); markProfileDirty(); }}
                  >
                    <option value="">{t('settings.profile.preferNotToSay')}</option>
                    <option value="Female">{t('settings.profile.eeoGenderOptions.female')}</option>
                    <option value="Male">{t('settings.profile.eeoGenderOptions.male')}</option>
                    <option value="Non-binary">{t('settings.profile.eeoGenderOptions.nonBinary')}</option>
                    <option value="Self-describe">{t('settings.profile.eeoGenderOptions.selfDescribe')}</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="qa-eeo-race" className="text-sm font-semibold text-ink">{t('settings.profile.raceEthnicity')}</label>
                  <select
                    id="qa-eeo-race"
                    className="input mt-1"
                    value={eeoRaceEthnicity}
                    onChange={(e) => { setEeoRaceEthnicity(e.target.value); markProfileDirty(); }}
                  >
                    <option value="">{t('settings.profile.preferNotToSay')}</option>
                    <option value="Asian">{t('settings.profile.eeoRaceOptions.asian')}</option>
                    <option value="Black or African American">{t('settings.profile.eeoRaceOptions.black')}</option>
                    <option value="Hispanic or Latino">{t('settings.profile.eeoRaceOptions.hispanic')}</option>
                    <option value="White">{t('settings.profile.eeoRaceOptions.white')}</option>
                    <option value="Two or more races">{t('settings.profile.eeoRaceOptions.twoOrMore')}</option>
                    <option value="Other">{t('settings.profile.eeoRaceOptions.other')}</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="qa-eeo-veteran" className="text-sm font-semibold text-ink">{t('settings.profile.veteranStatus')}</label>
                  <select
                    id="qa-eeo-veteran"
                    className="input mt-1"
                    value={eeoVeteranStatus}
                    onChange={(e) => { setEeoVeteranStatus(e.target.value); markProfileDirty(); }}
                  >
                    <option value="">{t('settings.profile.preferNotToSay')}</option>
                    <option value="Not a veteran">{t('settings.profile.eeoVeteranOptions.notVeteran')}</option>
                    <option value="Veteran">{t('settings.profile.eeoVeteranOptions.veteran')}</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="qa-eeo-disability" className="text-sm font-semibold text-ink">{t('settings.profile.disabilityStatus')}</label>
                  <select
                    id="qa-eeo-disability"
                    className="input mt-1"
                    value={eeoDisabilityStatus}
                    onChange={(e) => { setEeoDisabilityStatus(e.target.value); markProfileDirty(); }}
                  >
                    <option value="">{t('settings.profile.preferNotToSay')}</option>
                    <option value="No">{t('common.no')}</option>
                    <option value="Yes">{t('common.yes')}</option>
                  </select>
                </div>
              </div>
            </fieldset>
            <h3 className="mt-5 text-base font-semibold text-ink">{t('settings.profile.notificationsHeading')}</h3>
            <p className="mt-1 text-sm text-muted">{t('settings.profile.notificationsIntro')}</p>
            <div className="mt-3 space-y-2">
              <label className="flex min-h-touch items-center gap-2 text-sm font-semibold text-ink"><input type="checkbox" className="h-5 w-5" checked={notifyNewJobs} onChange={(e) => { setNotifyNewJobs(e.target.checked); markProfileDirty(); }} /> {t('settings.profile.notifyNewJobs')}</label>
              <label className="flex min-h-touch items-center gap-2 text-sm font-semibold text-ink"><input type="checkbox" className="h-5 w-5" checked={notifyReplies} onChange={(e) => { setNotifyReplies(e.target.checked); markProfileDirty(); }} /> {t('settings.profile.notifyReplies')}</label>
              <label className="flex min-h-touch items-center gap-2 text-sm font-semibold text-ink"><input type="checkbox" className="h-5 w-5" checked={notifyInterviews} onChange={(e) => { setNotifyInterviews(e.target.checked); markProfileDirty(); }} /> {t('settings.profile.notifyInterviews')}</label>
            </div>
            <h3 className="mt-5 text-base font-semibold text-ink">{t('settings.profile.alertDestinationHeading')}</h3>
            <p className="mt-1 text-sm text-muted">{t('settings.profile.alertDestinationIntro')}</p>
            {alertSinkQ.isPending ? <p role="status" className="mt-3 text-sm">{t('settings.profile.loadingAlertDestination')}</p> : (
              <div className="mt-3 space-y-3">
                <div>
                  <label htmlFor="alert-sink" className="text-sm font-semibold text-ink">{t('settings.profile.sendAlertsTo')}</label>
                  <select id="alert-sink" className="input mt-1 max-w-md" value={alertSink} onChange={(e) => setAlertSink(e.target.value)}>
                    <option value="none">{t('settings.profile.alertSinkNone')}</option>
                    <option value="email">{t('settings.profile.alertSinkEmail')}</option>
                    <option value="webhook">{t('settings.profile.alertSinkWebhook')}</option>
                    <option value="slack">{t('settings.profile.alertSinkSlack')}</option>
                  </select>
                </div>
                {(alertSink === 'webhook' || alertSink === 'slack') && (
                  <div>
                    <label htmlFor="alert-webhook" className="text-sm font-semibold text-ink">{t('settings.profile.webhookUrl')}</label>
                    <input id="alert-webhook" dir="ltr" className="input mt-1" type="url" value={alertWebhook} onChange={(e) => setAlertWebhook(e.target.value)} placeholder="https://hooks.example/…" autoComplete="off" />
                  </div>
                )}
                {alertSink === 'email' && (
                  <div>
                    <label htmlFor="alert-email" className="text-sm font-semibold text-ink">{t('settings.profile.alertEmail')}</label>
                    <input id="alert-email" dir="ltr" className="input mt-1" type="email" value={alertEmail} onChange={(e) => setAlertEmail(e.target.value)} placeholder="you@example.com" autoComplete="email" />
                    <p className="mt-1 text-sm text-muted">{t('settings.profile.alertEmailNote')}</p>
                  </div>
                )}
                <div>
                  <button type="button" className="btn-primary" disabled={saveAlertSink.isPending} onClick={() => saveAlertSink.mutate()}>{saveAlertSink.isPending ? t('common.saving') : t('settings.profile.saveAlertDestination')}</button>
                </div>
              </div>
            )}
            <h3 className="mt-5 text-base font-semibold text-ink">{t('settings.profile.savedSearchesHeading')}</h3>
            {savedSearchesQ.isPending ? <p role="status" className="mt-3 text-sm">{t('settings.profile.loadingSavedSearches')}</p>
              : !savedSearchesQ.data || savedSearchesQ.data.length === 0 ? <p className="mt-3 text-sm text-muted">{t('settings.profile.noSavedSearches')}</p>
              : <ul className="mt-3 space-y-2">{savedSearchesQ.data.map((s) => (
                <li key={s.id} className="flex items-center justify-between gap-3 rounded-lg border border-border p-3">
                  <span><strong className="text-ink">{s.name}</strong><span className="block text-sm text-muted">{t('settings.profile.dailyDigest', { state: s.digestEnabled ? t('common.on').toLowerCase() : t('common.off').toLowerCase() })}</span></span>
                </li>))}</ul>}
            <div className="mt-6 flex flex-wrap items-center gap-3">
              <button type="button" className="btn-primary" onClick={() => saveProfile.mutate()} disabled={saveProfile.isPending || !profileDirty}>{saveProfile.isPending ? t('common.saving') : t('settings.profile.saveProfile')}</button>
              <button type="button" className="btn-secondary" disabled={!profileDirty} onClick={resetProfile}>{t('common.resetToSaved')}</button>
              {savedSection === 'profile' && <p role="status" className="text-sm font-semibold" style={{ color: 'var(--color-success)' }}>{t('common.saved')}</p>}
              {profileDirty && savedSection !== 'profile' && <p className="text-sm text-muted">{t('common.unsavedChanges')}</p>}
            </div>
            <ResumeProfileImportModal
              open={importOpen}
              onClose={() => setImportOpen(false)}
              profileId={activeProfile?.id ?? null}
              currentProfile={currentSnapshot}
              onApplied={(applied) => {
                if (applied.fullName) setName(applied.fullName);
                if (applied.phone) setPhone(applied.phone);
                if (applied.locations?.length) setLocations(applied.locations.join(', '));
                if (applied.linkedinUrl) setLinkedinUrl(applied.linkedinUrl);
                if (applied.portfolioUrl) setPortfolioUrl(applied.portfolioUrl);
                if (typeof applied.experienceYears === 'number') setExperienceYears(String(applied.experienceYears));
                if (applied.roles?.length) setRoles(applied.roles.join(', '));
                if (applied.industries?.length) setIndustries(applied.industries.join(', '));
                if (applied.jobTypes?.length) setJobTypes(applied.jobTypes);
                if (applied.remotePreference) setRemotePreference(applied.remotePreference);
                if (applied.workAuthorization) setWorkAuthorization(applied.workAuthorization);
                if (typeof applied.requiresSponsorship === 'boolean') {
                  setRequiresSponsorship(applied.requiresSponsorship ? 'true' : 'false');
                }
                if (applied.noticePeriod) setNoticePeriod(applied.noticePeriod);
                if (typeof applied.willingToRelocate === 'boolean') {
                  setWillingToRelocate(applied.willingToRelocate ? 'true' : 'false');
                }
              }}
            />
          </section>
  );
}
