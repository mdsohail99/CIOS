import type {
  ApplyMode,
  JobType,
  Profile,
  ProfileEeoDefaults,
  ProfileUpdateInput,
  RemotePreference,
  SettingsInput,
} from '../../lib/types';

export type SavedValues = {
  name: string; profileName: string; roles: string; industries: string; remotePreference: string;
  mode: ApplyMode; cap: number; salaryMin: string; minMatch: string;
  timezone: string;
  /** Explicit currency choice (ISO code, blank = derive from locale). */
  currencyOverride: string; locale: string; hoursPerWeek: string;
  salaryDisclosed: boolean; allowUndisclosed: boolean; locations: string; jobTypes: JobType[];
  blockCompanies: string; blockKeywords: string;
  notifyNewJobs: boolean; notifyReplies: boolean; notifyInterviews: boolean;
  workAuthorization: string;
  requiresSponsorship: '' | 'true' | 'false';
  noticePeriod: string;
  willingToRelocate: '' | 'true' | 'false';
  phone: string;
  linkedinUrl: string;
  portfolioUrl: string;
  eeoGender: string;
  eeoRaceEthnicity: string;
  eeoVeteranStatus: string;
  eeoDisabilityStatus: string;
  experienceYears: string;
};

export type QaValues = Pick<
  SavedValues,
  | 'workAuthorization'
  | 'requiresSponsorship'
  | 'noticePeriod'
  | 'willingToRelocate'
  | 'phone'
  | 'linkedinUrl'
  | 'portfolioUrl'
  | 'eeoGender'
  | 'eeoRaceEthnicity'
  | 'eeoVeteranStatus'
  | 'eeoDisabilityStatus'
  | 'experienceYears'
>;

export function qaValuesFromProfile(p: Profile | null | undefined): QaValues {
  return {
    workAuthorization: p?.workAuthorization ?? '',
    requiresSponsorship: p?.requiresSponsorship === true ? 'true' : p?.requiresSponsorship === false ? 'false' : '',
    noticePeriod: p?.noticePeriod ?? '',
    willingToRelocate: p?.willingToRelocate === true ? 'true' : p?.willingToRelocate === false ? 'false' : '',
    phone: p?.phone ?? '',
    linkedinUrl: p?.linkedinUrl ?? '',
    portfolioUrl: p?.portfolioUrl ?? '',
    eeoGender: p?.eeoDefaults?.gender ?? '',
    eeoRaceEthnicity: p?.eeoDefaults?.raceEthnicity ?? '',
    eeoVeteranStatus: p?.eeoDefaults?.veteranStatus ?? '',
    eeoDisabilityStatus: p?.eeoDefaults?.disabilityStatus ?? '',
    experienceYears: p?.experienceYears != null ? String(p.experienceYears) : '',
  };
}

export function profilePayload(v: SavedValues): SettingsInput & { blocklistedCompanies: string[]; blocklistedKeywords: string[] } {
  return {
    mode: v.mode, autoCapPerDay: v.cap,
    ...(v.profileName.trim() ? { profileName: v.profileName.trim() } : {}),
    roles: v.roles.split(',').map((s) => s.trim()).filter(Boolean),
    industries: v.industries.split(',').map((s) => s.trim()).filter(Boolean),
    remotePreference: v.remotePreference ? (v.remotePreference as RemotePreference) : null,
    salaryMin: v.salaryMin ? Number(v.salaryMin) : null,
    minMatch: v.minMatch ? Number(v.minMatch) : null,
    // Blank means UTC (the server stores null). The cap day is counted
    // in this timezone; it is never a hardcoded city.
    timezone: v.timezone.trim() ? v.timezone.trim() : null,
    // Blank currency = derive from the locale (the server's effective
    // currency); blank locale = the browser default. Hours per week
    // drives hourly/daily → yearly pay conversion; blank = 40.
    currencyOverride: v.currencyOverride.trim() ? v.currencyOverride.trim().toUpperCase() : null,
    locale: v.locale.trim() ? v.locale.trim() : null,
    hoursPerWeek: v.hoursPerWeek ? Number(v.hoursPerWeek) : 40,
    salaryMustBeDisclosed: v.salaryDisclosed, allowAutoApplyUndisclosedSalary: v.allowUndisclosed,
    locations: v.locations.split(',').map((s) => s.trim()).filter(Boolean), jobTypes: v.jobTypes,
    notificationPreferences: { newJobs: v.notifyNewJobs, replies: v.notifyReplies, interviews: v.notifyInterviews },
    blocklistedCompanies: v.blockCompanies.split(',').map((s) => s.trim()).filter(Boolean),
    blocklistedKeywords: v.blockKeywords.split(',').map((s) => s.trim()).filter(Boolean),
  };
}

export function profileQaPayload(v: SavedValues): ProfileUpdateInput {
  const eeo: ProfileEeoDefaults = {};
  if (v.eeoGender.trim()) eeo.gender = v.eeoGender.trim();
  if (v.eeoRaceEthnicity.trim()) eeo.raceEthnicity = v.eeoRaceEthnicity.trim();
  if (v.eeoVeteranStatus.trim()) eeo.veteranStatus = v.eeoVeteranStatus.trim();
  if (v.eeoDisabilityStatus.trim()) eeo.disabilityStatus = v.eeoDisabilityStatus.trim();
  return {
    workAuthorization: v.workAuthorization.trim() || null,
    requiresSponsorship: v.requiresSponsorship === '' ? null : v.requiresSponsorship === 'true',
    noticePeriod: v.noticePeriod.trim() || null,
    willingToRelocate: v.willingToRelocate === '' ? null : v.willingToRelocate === 'true',
    phone: v.phone.trim() || null,
    linkedinUrl: v.linkedinUrl.trim() || null,
    portfolioUrl: v.portfolioUrl.trim() || null,
    eeoDefaults: Object.keys(eeo).length > 0 ? eeo : null,
    experienceYears: v.experienceYears.trim() ? Number(v.experienceYears) : null,
  };
}
