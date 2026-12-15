// Shared canonical types — CIOS (spec §18). All plugins / frontend / backend use these.
// Mirrors docs/api/openapi.yaml schemas and docs/data/schema.md.
export type JobType = 'full-time' | 'part-time' | 'contract' | 'casual' | 'internship';
export type ApplyMode = 'review' | 'hybrid' | 'auto';
export type ApplicationStatus =
  | 'applied' | 'acknowledged' | 'shortlisted' | 'interview' | 'offer'
  | 'rejected' | 'withdrawn' | 'no-response' | 'pending-approval' | 'draft' | 'ready-to-submit'
  | 'expired' | 'submission-unknown' | 'waiting-for-user';
export const APPLICATION_STATUSES: ApplicationStatus[] = [
  'draft', 'pending-approval', 'ready-to-submit', 'waiting-for-user', 'submission-unknown',
  'applied', 'acknowledged', 'shortlisted', 'interview', 'offer', 'rejected',
  'withdrawn', 'no-response', 'expired',
];
export type ScamSignal =
  | 'no-company-info' | 'pay-to-apply' | 'vague-description' | 'duplicate-posting'
  | 'suspicious-contact' | 'unrealistic-salary' | 'missing-location'
  | 'expired-posting' | 'repost-spam' | 'ghost-job' | 'boilerplate-description' | 'visa-mismatch';
export type JobQualityStatus = 'clean' | 'warning' | 'flagged' | 'expired';
export type PayPeriod = 'hour' | 'day' | 'week' | 'month' | 'year';
export type RemotePreference = 'remote' | 'hybrid' | 'onsite' | 'any';
export interface SalaryInsight {
  role: string; location: string; currency: string;
  min: number | null; median: number | null; max: number | null;
  payPeriod: PayPeriod; sampleSize: number; jobCount: number;
  /** False when too few live listings back the numbers — min/median/max are null then. */
  reliable: boolean; note: string; observedAt: string | null;
}
export interface DigestItem {
  id: string; savedSearchId: string | null; savedSearchName: string | null;
  title: string; body: string; matchCount: number; jobIds: string[];
  emailSent: boolean; emailReason: string | null; createdAt: string | null;
}
export interface DigestView {
  digests: DigestItem[]; emailConnected: boolean; emailNote: string;
}
export interface Salary {
  /** ISO 4217 currency of the listing/offer, or null when the source states none. */
  currency: string | null; min: number | null; max: number | null;
  payPeriod: PayPeriod; disclosed: boolean;
}
export interface MatchBreakdown {
  titleMatch: number | null;
  techStack: number | null;
  locationFit: number | null;
  salaryFit: number | null;
  seniority: number | null;
}
export type ApplyStrategyLabel = 'apply-now' | 'hold' | 'skip';
export interface ApplyStrategy {
  label: ApplyStrategyLabel;
  reason: string;
  blockedByRules?: string[];
}
export interface Job {
  id: string; source: string; externalId: string; contentHash: string;
  title: string; company: string; location: string; remote: boolean;
  jobType: JobType; salary: Salary; description: string;
  requiredSkills: string[]; matchScore: number | null; matchReasons: string[];
  matchBreakdown?: MatchBreakdown | null; language?: string | null;
  scamSignals: ScamSignal[]; scamScore: number; scamOverride: boolean;
  qualityStatus?: JobQualityStatus | null; expiresAt?: string | null;
  strategy?: ApplyStrategy | null;
  saved?: boolean;
  duplicateOfJobId: string | null; postedAt: string; fetchedAt: string | null;
  createdAt: string; updatedAt: string;
}
export interface Pagination { nextCursor: string | null; hasMore: boolean }
export interface JobPage { items: Job[]; pagination: Pagination; total?: number; salaryNote?: string | null }
/** Per-source Job Search status (GET /api/v1/search/status). Moved here
 * from apps/web/src/lib/sources.ts (sealed plugin packages, design
 * §2.4): the type is canonical (§18); the source-label / honesty
 * helpers stay in core lib/sources.ts, which re-exports this type. */
export interface SourceStatus {
  source: string;
  status: string;
  fetched?: number;
  ingestedNew?: number;
  updated?: number;
  skipped?: number;
  mergedDuplicates?: number;
  error?: string | null;
  startedAt?: string | null;
  finishedAt?: string | null;
  lastSuccessAt?: string | null;
  nextRunDue?: string | null;
  refreshIntervalHours?: number;
  blocked?: string | null;
  breaker?: string | null;
  portalStatus?: string | null;
  requiresHeadedBrowser?: boolean;
}
export interface DiscoverJobsInput {
  query?: string;
  location?: string;
  source?: string;
  sources?: string[];
  headedSources?: string[];
  remoteOnly?: boolean;
}
export interface DiscoverSourceTelemetry {
  source: string;
  status: string;
  fetched: number;
  ingestedNew: number;
  updated: number;
  skipped: number;
  blocked: string | null;
  breaker: string | null;
  error: string | null;
}
export interface JobDiscoverResult {
  ingestedNew: number;
  updated: number;
  skipped: number;
  mergedDuplicates: number;
  sourcesRun: string[];
  sourceTelemetry?: DiscoverSourceTelemetry[];
  errors: string[];
  message: string;
}
export interface AdzunaConfig {
  configured: boolean;
  appIdHint: string | null;
  country: string | null;
  supportedCountries: string[];
}
export interface AdzunaConfigInput {
  appId: string;
  appKey: string;
  country?: string | null;
}
export interface AdzunaTestResult {
  ok: boolean;
  message: string;
  sampleCount: number;
}
export interface ApplicationNote {
  id: string;
  text: string;
  createdAt: string;
}
export interface Application {
  id: string; userId: string; profileId?: string | null; jobId: string; job?: Job;
  status: ApplicationStatus; mode: ApplyMode;
  resumeId: string | null; resumeLabel?: string | null; coverLetterId: string | null;
  autoAppliedDate: string | null; appliedAt: string | null;
  submissionReceipt?: Record<string, unknown> | null;
  confirmationScreenshotKey?: string | null;
  confirmationScreenshotUrl?: string | null;
  deletedAt?: string | null;
  notes?: ApplicationNote[];
  tags?: string[];
  createdAt: string; updatedAt: string;
}
export interface ApplicationPage { items: Application[]; pagination: Pagination }
/** Bounded batch applying (spec §4.5): one run over a fixed set of jobs. */
export type BatchStatus = 'queued' | 'running' | 'paused' | 'completed' | 'cancelled' | 'failed';
export const BATCH_STATUSES: BatchStatus[] = ['queued', 'running', 'paused', 'completed', 'cancelled', 'failed'];
export interface ApplicationBatchItemOut {
  id: string; jobId: string; applicationId: string | null;
  status: ApplicationStatus | string; detail: string | null; updatedAt: string;
}
export interface ApplicationBatchOut {
  id: string; mode: ApplyMode; status: BatchStatus;
  consentConfirmed: boolean; maxItems: number;
  counts: {
    total: number; completed: number; readyToSubmit: number; applied: number;
    waitingForUser: number; expired: number; submissionUnknown: number; failed: number;
  };
  createdAt: string; updatedAt: string;
  items?: ApplicationBatchItemOut[];
}
/** Preflight readiness (POST /applications/batches/preflight): each check
 * says plainly whether the batch may start, and why not. */
export interface ApplicationBatchCheck { key: string; label: string; ok: boolean; detail?: string }
export interface ApplicationBatchPreflight {
  ready: boolean; eligible: number; blocked: number; checks: ApplicationBatchCheck[];
}
/** Section 4.2 — networking contacts live in the existing /applications page. */
export type OutreachStatus = 'not-contacted' | 'drafted' | 'sent' | 'replied' | 'meeting' | 'closed';
export const OUTREACH_STATUSES: OutreachStatus[] = ['not-contacted', 'drafted', 'sent', 'replied', 'meeting', 'closed'];
export interface Contact {
  id: string; applicationId: string | null; name: string; role: string | null;
  company: string | null; linkedinUrl: string | null; email: string | null;
  tags: string[]; notes: string | null; outreachStatus: OutreachStatus;
  createdAt: string; updatedAt: string;
}
export interface ContactInput {
  name: string; role?: string | null; company?: string | null;
  linkedinUrl?: string | null; email?: string | null; tags?: string[];
  notes?: string | null; outreachStatus?: OutreachStatus; applicationId?: string | null;
}
export type RejectionCategory = 'salary' | 'location' | 'seniority' | 'tech_stack' | 'other';
export type RejectionStatus = 'pending' | 'accepted' | 'dismissed';
/** A proposed rule from a rejection. Nothing is applied to the profile until
 * the user explicitly accepts it. */
export interface RejectionLearning {
  id: string; applicationId: string | null; jobId: string | null;
  reasonCategory: RejectionCategory; evidence: string | null;
  suggestedRule: Record<string, unknown> | null; status: RejectionStatus;
  createdAt: string; updatedAt: string;
}
export interface RoadmapStep {
  skill: string; priority: 'high' | 'medium' | 'low';
  demandScore: number | null; lift: number | null; reason: string;
}
export interface CareerAdvisor {
  readinessScore: number; coverage: number; matched: string[]; missing: string[];
  roadmap: RoadmapStep[]; summary: string;
}
export interface FunnelStage { stage: string; count: number; rate: number }
export interface SourceEffectiveness {
  source: string; applied: number; responded: number; interviews: number; responseRate: number;
}
export interface Funnel {
  funnel: FunnelStage[]; sources: SourceEffectiveness[];
  activeBatch: { id: string; mode: ApplyMode; status: BatchStatus; counts: Record<string, number> } | null;
}
export interface FollowUp {
  id: string; applicationId: string; subject: string; body: string;
  status: 'draft' | 'approved' | 'sent' | 'cancelled';
  /** Send outcome: true when the approved follow-up actually went out
   * from the user's own Gmail; sendReason explains why it did not. */
  sent?: boolean; sentTo?: string | null; sendReason?: string | null;
  sentAt?: string | null;
  createdAt: string; updatedAt: string;
}
export type TailorLanguageMode = 'auto' | 'job' | 'master' | string;
export interface GroundingReport {
  grounded?: boolean;
  score?: number | null;
  verifiedClaims?: string[];
  unsupportedClaims?: string[];
  flaggedClaims?: string[];
  notes?: string[];
  [key: string]: unknown;
}
export interface JudgeFeedback {
  score?: number | null;
  status?: string | null;
  passed?: boolean;
  summary?: string | null;
  strengths?: string[];
  issues?: string[];
  suggestions?: string[];
  [key: string]: unknown;
}
export interface ResumeProject {
  name: string;
  description?: string;
  url?: string;
  technologies?: string[];
}
export interface ResumeCertification {
  name: string;
  issuer?: string;
  year?: string;
}
export interface ResumeContent {
  fullName?: string; headline?: string; email?: string; phone?: string; location?: string;
  linkedin?: string; github?: string; portfolio?: string;
  summary?: string; skills?: string[]; experience?: Array<{ role: string; company: string; start: string; end?: string; bullets: string[] }>;
  education?: Array<{ qualification: string; institution: string; year?: string }>;
  projects?: ResumeProject[];
  certifications?: ResumeCertification[];
  languages?: string[];
  [key: string]: unknown;
}
export interface ExtractedProfileFields {
  fullName?: string | null;
  email?: string | null;
  phone?: string | null;
  location?: string | string[] | null;
  linkedinUrl?: string | null;
  portfolioUrl?: string | null;
  roles?: string[];
  skills?: string[];
  experienceYears?: number | null;
  seniority?: string | null;
  summary?: string | null;
  industries?: string[];
  jobTypes?: string[];
  remotePreference?: RemotePreference | null;
  workAuthorization?: string | null;
  requiresSponsorship?: boolean | null;
  noticePeriod?: string | null;
  willingToRelocate?: boolean | null;
}
export interface ExtractProfileFromResumeOut {
  extracted: ExtractedProfileFields;
  resumeContent?: ResumeContent | Record<string, unknown> | null;
  mode?: string;
  fieldsFound?: number;
  /** Canonical core profile fields the resume did not yield, so the UI can
   * offer a hand-off to the Assistant instead of silently leaving gaps. */
  missingFields?: string[];
}
export interface Resume {
  id: string; userId: string; profileId?: string | null; kind: 'master' | 'tailored'; version: number;
  approved: boolean; selected?: boolean; content: ResumeContent; atsScore: number | null;
  jobId: string | null;
  language?: string | null;
  judgeScore?: number | null;
  judgeFeedback?: JudgeFeedback | Record<string, unknown> | null;
  groundingReport?: GroundingReport | null;
  recruiterReview?: Record<string, unknown> | null;
  pdfArtifactKey?: string | null;
  docxArtifactKey?: string | null;
  createdAt: string; updatedAt: string;
}
export interface ResumeDiffItem { field: string; before: string; after: string }
export interface TailoredResume extends Resume {
  diffVsMaster: ResumeDiffItem[];
  judgeStatus?: string | null;
  atsBefore?: number | null;
  atsAfter?: number | null;
  qualityReport?: Record<string, unknown> | null;
}
export interface CoverLetterContent {
  subject?: string;
  greeting?: string;
  opening?: string;
  body?: string;
  paragraphs?: string[];
  closing?: string;
  signature?: string;
  [key: string]: unknown;
}
export interface CoverLetter {
  id: string;
  userId: string;
  profileId?: string | null;
  kind: 'master' | 'tailored' | string;
  version: number;
  approved: boolean;
  selected?: boolean;
  content: CoverLetterContent | Record<string, unknown>;
  jobId?: string | null;
  language?: string | null;
  judgeScore?: number | null;
  judgeFeedback?: JudgeFeedback | Record<string, unknown> | null;
  groundingReport?: GroundingReport | null;
  recruiterReview?: Record<string, unknown> | null;
  pdfArtifactKey?: string | null;
  docxArtifactKey?: string | null;
  judgeStatus?: string | null;
  qualityReport?: Record<string, unknown> | null;
  createdAt?: string | null;
  updatedAt?: string | null;
}
export interface TailoredCoverLetter extends CoverLetter {
  diffVsMaster?: ResumeDiffItem[];
}
export interface SelectDocumentResult {
  id: string;
  kind: 'resume' | 'cover_letter';
  jobId: string;
  selected: boolean;
  prunedIds: string[];
}
export interface TailorProgressEvent {
  stage: string;
  status: string;
  detail: string;
  progress: number;
  resumeId?: string | null;
  coverLetterId?: string | null;
  atsScore?: number | null;
  atsBefore?: number | null;
  atsAfter?: number | null;
  judgeScore?: number | null;
  judgeStatus?: string | null;
  groundingReport?: GroundingReport | null;
  qualityReport?: Record<string, unknown> | null;
  language?: string | null;
}
export interface CustomJobDocumentOut {
  id: string;
  kind: 'resume' | 'cover_letter';
  jobId: string;
  filename: string;
  artifactKey: string;
  content: Record<string, unknown>;
}
export interface GenerateMasterResumeIn {
  notes?: string;
  targetRole?: string | null;
  existingContent?: ResumeContent | Record<string, unknown> | null;
  saveAsDraft?: boolean;
  profileId?: string | null;
}
export interface GenerateMasterResumeOut {
  resumeId: string | null;
  content: ResumeContent;
  usedLlm: boolean;
  notes: string[];
}
export interface GenerateMasterCoverIn {
  notes?: string;
  targetRole?: string | null;
  company?: string | null;
  tone?: string | null;
  saveAsDraft?: boolean;
  profileId?: string | null;
}
export interface GenerateMasterCoverOut {
  content: string;
  usedLlm: boolean;
  coverLetterId?: string | null;
  coverLetter?: CoverLetter | null;
}
export interface SkillsGap {
  jobId: string | null; matched: string[]; missing: string[]; weak: string[];
  marketDemand: Array<{ skill: string; demandScore: number }>;
}
export interface RecruiterReviewConcern {
  area: string;
  severity: 'low' | 'medium' | 'high';
  detail: string;
  defenseStrategy: string;
}
export interface RecruiterReviewSummary {
  trustScore: number;
  verdict: 'YES' | 'MAYBE' | 'NO';
  whyMe: string[];
  summary: string;
}
export interface RecruiterReviewReport {
  trustScore: number;
  verdict: 'YES' | 'MAYBE' | 'NO';
  whyMe: string[];
  strengths: string[];
  concerns: RecruiterReviewConcern[];
  predictedQuestions: Array<{
    question: string;
    category?: string;
    suggestedAnswer: string;
    concernFlag?: string | null;
    source: string;
  }>;
  summary: string;
  mode?: 'llm' | 'deterministic';
  generatedAt?: string | null;
}
export interface InterviewQuestion {
  question: string;
  suggestedAnswer: string;
  source: string;
  category?: string;
  concernFlag?: string | null;
}
export interface InterviewPrep {
  applicationId: string;
  questions: InterviewQuestion[];
  companyResearch: string;
  questionsToAsk: string[];
  checklist: string[];
  resumeId?: string | null;
  concerns?: RecruiterReviewConcern[];
  recruiterReviewSummary?: RecruiterReviewSummary | null;
}
/** Learning paths (apps/api/src/services/learning.py): courses come only
 * from a connected provider; the lift is computed from the real skills
 * gap and explained in plain words — never a fabricated number. */
export interface LearningCourse {
  title: string; provider: string; providerId: string; skill: string; url: string;
  costAmount: number | null; costCurrency: string; costLabel: string;
  durationHours: number | null; durationLabel: string;
  expectedLiftPoints: number | null; liftExplanation: string;
}
export interface LearningProvider {
  id: string; name: string; requiresKey: boolean; authDescription: string;
  enabled: boolean; hasApiKey: boolean;
}
export interface LearningPaths {
  jobId: string | null;
  missing: Array<{ skill: string; courses: LearningCourse[]; expectedLiftPoints: number | null; liftExplanation: string }>;
  providersSearched: string[]; connectedProviders: string[]; note: string;
}
/** Voice interview (apps/api/src/services/voice.py): a score exists only
 * when the answer could actually be transcribed and scored; otherwise
 * score is null and feedback explains why. */
export interface VoiceSTTProvider {
  id: string; name: string; requiresKey: boolean; envVar: string; configured: boolean;
}
export interface VoiceTTSProvider {
  id: string; name: string; requiresKey: boolean; envVar: string; configured: boolean;
}
export interface VoiceStatus {
  canRecord: boolean; canTranscribe: boolean; ready: boolean;
  sttProviders: VoiceSTTProvider[]; canSpeak: boolean; ttsProviders: VoiceTTSProvider[]; rubric: string[];
}
/** Calendar event (spec §16.8): an interview invite turned into an
 * event, or recorded as unparsed when the invite had no usable
 * date/time — see parseNote, never an invented time. */
export interface CalendarEvent {
  id: string; interviewId: string | null; provider: string; externalEventId: string | null;
  title: string | null; startsAt: string | null; endsAt: string | null;
  location: string | null; description: string | null; reminderMinutes: number;
  status: string; parseNote: string | null; sourceGmailId: string | null; createdAt: string | null;
}
export interface CalendarStatus {
  googleConnected: boolean; mcpConnected: boolean; connected: boolean; reminderMinutes: number;
}
export interface VoiceRubricItem {
  dimension: string; label: string; score: number; maxScore: number; reason: string;
}
export interface VoiceSession {
  id: string; applicationId: string | null; question: string | null;
  transcript: string | null; wordCount: number; sttProvider: string | null;
  score: number | null; scorable: boolean; rubric: VoiceRubricItem[];
  feedback: string; createdAt: string | null;
}
export interface Offer {
  id: string; applicationId: string; salary: Salary;
  leaveDays: number | null; remote: boolean; growthNotes: string; createdAt: string;
}
export interface OfferComparison { offers: Offer[] }
export type EmailProvider = 'gmail' | 'outlook' | 'imap';
export interface EmailSyncResult {
  syncedAt: string;
  emailsProcessed: number;
  updatesProposed: number;
  updatesAwaitingConfirmation: number;
  calendarEventsCreated: number;
  calendarInvitesUnparsed: number;
  accountsSynced?: number;
  errors?: string[];
}
export interface EmailUpdate {
  id: string; subject: string | null; sender: string | null; kind: string;
  statusProposed: string | null; applicationId: string | null;
  jobTitle: string | null; jobCompany: string | null; receivedAt: string | null;
  provider?: EmailProvider | string;
}
export interface EmailAccount {
  id: string;
  provider: EmailProvider | string;
  email: string;
  imapHost?: string | null;
  imapPort?: number | null;
  useSsl?: boolean;
  mailbox?: string;
  status: string;
  enabled: boolean;
  isConnected: boolean;
  needsReconnect: boolean;
  lastSynced: string | null;
  error?: string | null;
}
export interface EmailAccountsResponse {
  items: EmailAccount[];
}
export interface ImapConnectInput {
  email: string;
  host: string;
  port: number;
  useSsl: boolean;
  mailbox: string;
  password: string;
}
export interface ImapTestResult {
  ok: boolean;
  status: string;
  error?: string | null;
}
export interface SavedSearch {
  id: string; userId: string; name: string;
  query: Record<string, unknown>; digestEnabled: boolean; createdAt: string;
}
export interface Settings {
  mode: ApplyMode; autoCapPerDay: number; autoAppliedToday: number;
  autoStopped: boolean; minMatch: number | null;
  /** IANA timezone for the user's cap day (Profile.timezone). Null / absent = UTC default. */
  timezone?: string | null;
  /** Effective currency (ISO 4217): the user's explicit choice, else their locale's currency. */
  currency: string;
  /** The user's explicit currency choice, or null when none is set (currency is locale-derived). */
  currencyOverride?: string | null;
  /** BCP 47 locale tag for formatting, or null for the browser default. */
  locale?: string | null;
  /** Working hours per week for hourly/daily → yearly pay conversion. */
  hoursPerWeek: number;
  salaryMin: number | null; salaryMustBeDisclosed: boolean;
  allowAutoApplyUndisclosedSalary: boolean; locations: string[]; jobTypes: JobType[];
  notificationPreferences: Record<string, unknown>;
  blocklistedCompanies?: string[]; blocklistedKeywords?: string[];
  activeProfileId?: string | null; activeProfileName?: string | null;
  roles?: string[]; industries?: string[]; remotePreference?: RemotePreference | null;
}
export interface SettingsInput extends Partial<Omit<Settings, 'autoAppliedToday'>> {
  profileName?: string;
}
export interface ProfileEeoDefaults {
  gender?: string;
  raceEthnicity?: string;
  veteranStatus?: string;
  disabilityStatus?: string;
}
export interface Profile {
  id: string; userId: string; name: string; isActive: boolean;
  locations: string[]; remotePreference: RemotePreference | null;
  jobTypes: JobType[]; industries: string[]; roles: string[];
  salaryMin: number | null; minMatch: number | null;
  salaryMustBeDisclosed: boolean; allowAutoApplyUndisclosedSalary: boolean;
  experienceYears: number | null;
  blocklistedCompanies: string[]; blocklistedKeywords: string[];
  workAuthorization?: string | null;
  requiresSponsorship?: boolean | null;
  noticePeriod?: string | null;
  willingToRelocate?: boolean | null;
  eeoDefaults?: ProfileEeoDefaults | null;
  phone?: string | null;
  linkedinUrl?: string | null;
  portfolioUrl?: string | null;
  hasMasterResume: boolean; masterResumeId: string | null;
  masterResumeVersion: number | null; masterResumeApproved: boolean;
  createdAt: string | null; updatedAt: string | null;
}
export interface ProfileInput {
  name: string; locations?: string[]; remotePreference?: RemotePreference | null;
  jobTypes?: JobType[]; industries?: string[]; roles?: string[];
  salaryMin?: number | null; minMatch?: number | null;
  salaryMustBeDisclosed?: boolean; allowAutoApplyUndisclosedSalary?: boolean;
  experienceYears?: number | null;
  blocklistedCompanies?: string[]; blocklistedKeywords?: string[];
  workAuthorization?: string | null;
  requiresSponsorship?: boolean | null;
  noticePeriod?: string | null;
  willingToRelocate?: boolean | null;
  eeoDefaults?: ProfileEeoDefaults | null;
  phone?: string | null;
  linkedinUrl?: string | null;
  portfolioUrl?: string | null;
  copyFromProfileId?: string | null; activate?: boolean;
}
export type ProfileUpdateInput = Partial<Omit<ProfileInput, 'copyFromProfileId' | 'activate'>>;
export interface AuthSessionResponse {
  accessToken: string; refreshToken: string; expiresInSeconds: number; tokenType?: string;
  user?: User; onboardingComplete?: boolean; missingProfileFields?: string[];
}
export interface OnboardingStatus {
  complete: boolean;
  missing: string[];
  profile: { name: string | null; locations: string[]; jobTypes: string[]; timezone: string | null };
}
export interface OnboardingInput {
  name?: string | null; profileName?: string | null;
  locations?: string[]; jobTypes?: string[]; roles?: string[];
  remotePreference?: RemotePreference | null; timezone?: string | null;
}
export interface Provider {
  id: string; name: string; enabled: boolean; defaultModel: string | null;
  baseUrl?: string | null;
  costCapPerMonth: number | null; hasApiKey: boolean;
  /** Spend recorded for this provider in the current calendar month, in the user's effective currency (costCurrency), or null when none recorded. costThisMonthUnavailable is true when the spend could not be converted honestly (no live exchange rate) — show that, never a guessed number. */
  costThisMonth: number | null;
  costCurrency: string | null;
  costThisMonthUnavailable: boolean;
  /** Legacy AUD equivalent of the same spend (null when no rate was fetched to price it). */
  costThisMonthAud: number | null;
  /** Whether the user consented to this provider using their resume for tailoring. */
  resumeConsent?: boolean;
  /** Optional reasoning-effort override for reasoning models ('none' disables hidden reasoning). */
  reasoningEffort?: string | null;
}
export interface ProviderModelsOut {
  providerId: string;
  models: string[];
  source: 'live' | 'cache' | 'fallback' | string;
  cached?: boolean;
  error?: string | null;
}
export interface ProviderTestOut {
  providerId: string;
  connected: boolean;
  model?: string | null;
  latencyMs?: number | null;
  error?: string | null;
}
export interface TaskRouteItem {
  providerId: string;
  model: string;
}
export interface TaskModelsConfig {
  assistant?: TaskRouteItem | null;
  tailoring?: TaskRouteItem | null;
  judge?: TaskRouteItem | null;
  browserAgent?: TaskRouteItem | null;
}
export interface LlmRoutingConfig {
  taskModels: TaskModelsConfig;
  localOnlyPrivacyLock: boolean;
  scrubPiiForCloud: boolean;
}
/** LLM provider catalog (spec §6): 14 entries. The catalog lives in code so it
 * survives any database reset; per-user connection state lives in ConfigEntry
 * rows seeded on first list (see apps/api/src/routers/settings.py). */
export const LLM_PROVIDERS: Array<{ id: string; name: string }> = [
  { id: 'openai', name: 'OpenAI' }, { id: 'anthropic', name: 'Anthropic' },
  { id: 'google-gemini', name: 'Google Gemini' }, { id: 'meta', name: 'Meta' },
  { id: 'mistral', name: 'Mistral' }, { id: 'cohere', name: 'Cohere' },
  { id: 'xai', name: 'xAI' }, { id: 'deepseek', name: 'DeepSeek' },
  { id: 'openai-compatible', name: 'OpenAI-compatible (custom)' },
  { id: 'ollama', name: 'Ollama' }, { id: 'lm-studio', name: 'LM Studio' },
  { id: 'together', name: 'Together' }, { id: 'groq', name: 'Groq' },
  { id: 'openrouter', name: 'OpenRouter' },
];
/** MCP service catalog (spec §19): the 6 entries of the backend MCP server
 * directory (routers/settings.py MCP_CATALOG, pinned by test_api_hygiene.py
 * and docs/api/openapi.yaml). The directory is the source of truth — the
 * frontend mirrors it, never a second catalog. Per-user connection state
 * comes from GET /api/v1/mcp/servers, seeded idempotently server-side. */
export const MCP_SERVICES: Array<{ id: string; name: string; description: string }> = [
  { id: 'google-calendar', name: 'Google Calendar', description: 'Interview invites → calendar, with reminders.' },
  { id: 'gmail', name: 'Gmail', description: 'Search mail for employer replies and interview invites.' },
  { id: 'web-search', name: 'Web Search', description: 'Search the web for jobs and companies.' },
  { id: 'github', name: 'GitHub', description: 'Code, portfolio repositories and pull requests.' },
  { id: 'job-boards', name: 'Job Boards', description: 'Job board listings and applications.' },
  { id: 'files', name: 'Files', description: 'Local documents and resume files.' },
];
export interface McpService {
  id: string; name: string; description: string; connected: boolean;
  /** True for a server this user added themselves (own URL, own
   * credential); false for a shared directory entry. */
  custom?: boolean; url?: string | null;
  /** Whether this user has a credential stored for this server
   * (only ever true for a custom server). Presence only — the
   * credential itself is never returned. */
  hasApiKey?: boolean;
}
export interface DashboardStats {
  /** Applications actually sent by the user; prepared-but-unsent are not counted here. */
  totalApplied: number;
  /** Prepared applications not sent yet. */
  totalPrepared?: number;
  /** Jobs the user saved. */
  savedJobs?: number;
  /** Saved searches the user has. */
  savedSearches?: number;
  interviews: number;
  /** Percentage (0-100) of sent applications that received any reply. */
  responseRate: number;
  byWeek: Array<Record<string, unknown>>; byMonth: Array<Record<string, unknown>>;
}
export interface User {
  id: string; email: string; name: string; createdAt: string;
  /** Role of the signed-in user (owner | admin | user) — returned by GET /auth/me. */
  role?: string;
  /** Sign-in provider this account uses (local | clerk | auth0) — returned by GET /auth/me. */
  authProvider?: string;
  /** Whether this caller may manage install-level setup (install-token holder or owner). */
  canManageInstall?: boolean;
  onboardingComplete?: boolean;
  missingProfileFields?: string[];
}
export interface TokenPair { accessToken: string; refreshToken: string; expiresInSeconds: number; tokenType: string }
export interface AuditLogEntry {
  id: string; seq: number; prevHash: string; hash: string; actor: string; action: string;
  entityType: string; entityId: string; traceId: string | null; runId: string | null;
  createdAt: string; details: Record<string, unknown>;
}
export interface AuditLogPage {
  items: AuditLogEntry[]; pagination: Pagination;
  /** Integrity summary for the whole hash chain, verified server-side. */
  chainValid?: boolean; chainDetail?: string;
}
export interface WorkspaceContext {
  route?: string;
  section?: string;
  jobId?: string;
  jobTitle?: string;
  company?: string;
  applicationId?: string;
  resumeId?: string;
}
export interface AgentContextInfo {
  threadId: string;
  usedTokens: number;
  budgetTokens: number;
  fillPct: number;
  messageCount: number;
  compacted: boolean;
  hasSummary: boolean;
}
export interface AgentThread {
  id: string;
  title: string;
  isActive: boolean;
  lastChannel: 'web' | 'telegram' | 'whatsapp' | string;
  messageCount: number;
  usedTokens: number;
  budgetTokens: number;
  fillPct: number;
  hasSummary: boolean;
  lastMessageAt?: string | null;
  createdAt?: string | null;
  updatedAt?: string | null;
}
export interface AgentThreadMessage {
  id: string;
  role: 'user' | 'agent';
  text: string;
  cards?: Array<Record<string, unknown>>;
  toolsUsed?: string[];
  toolSummary?: string | null;
  tokenEstimate?: number;
  createdAt?: string | null;
}
export interface AgentThreadDetail {
  thread: AgentThread;
  messages: AgentThreadMessage[];
  context: AgentContextInfo;
}
export interface AgentThreadList {
  activeThreadId: string | null;
  threads: AgentThread[];
}
export interface AgentChatResponse {
  runId: string; traceId?: string; threadId?: string | null; reply: string;
  cards?: Array<Record<string, unknown>>; actionsTaken?: string[];
  toolsUsed?: string[];
  /** Run id of the live browser session the agent opened, if any. */
  browserRunId?: string | null;
  context?: AgentContextInfo | null;
}
export interface AgentInputQuestion {
  fieldKey: string;
  label: string;
  required?: boolean;
  options?: string[];
  fieldType?: string;
  inputType?: string;
}
export type AgentInputRequestStatus = 'pending' | 'answered' | 'cancelled' | 'expired';
export interface AgentInputRequest {
  id: string;
  runId?: string | null;
  applicationId?: string | null;
  jobId?: string | null;
  jobTitle?: string | null;
  atsFamily?: string | null;
  questions: AgentInputQuestion[];
  answers?: Record<string, string> | null;
  status: AgentInputRequestStatus;
  createdAt?: string | null;
}
/** Live browser session statuses (spec §20): Idle / Searching / Opening job /
 * Filling form / Ready to submit / Waiting for you, plus Paused / User control / Failed. */
export type BrowserStatus =
  | 'idle' | 'searching' | 'opening-job' | 'filling-form' | 'ready-to-submit'
  | 'waiting-for-user' | 'paused' | 'user-control' | 'failed' | 'completed';
export const BROWSER_STATUS_LABELS: Record<BrowserStatus, string> = {
  idle: 'Idle', searching: 'Searching', 'opening-job': 'Opening job',
  'filling-form': 'Filling form', 'ready-to-submit': 'Ready to submit',
  'waiting-for-user': 'Waiting for you', paused: 'Paused',
  'user-control': 'You have control', failed: 'Failed', completed: 'Completed',
};
export type BrowserControl = 'agent' | 'user';
export interface BrowserStep {
  seq: number; at: string; action: string; url: string; detail: string;
  screenshotId: string | null;
}
export interface BrowserSession {
  runId: string; userId: string; jobId: string | null; jobTitle: string;
  applicationId: string | null; status: BrowserStatus; control: BrowserControl;
  paused: boolean; currentUrl: string; live: boolean; liveError: string | null;
  dryRun: boolean; steps: BrowserStep[];
  latestScreenshotId: string | null; latestScreenshot: string | null;
  screenshotCount: number;
  canGoBack?: boolean;
  canGoForward?: boolean;
  viewportWidth?: number;
  viewportHeight?: number;
  wsPath?: string | null;
}
export interface BrowserTab {
  index: number;
  title: string;
  url: string;
  active: boolean;
}
export interface BrowserTabsResponse {
  runId: string;
  tabs: BrowserTab[];
}
export interface AgentRunStep { step: number; toolName: string | null; inputSummary: Record<string, unknown> | null; outputSummary: Record<string, unknown> | null }
export interface AgentRunStatus {
  runId: string; traceId: string; kind: string; status: string;
  steps: AgentRunStep[]; startedAt: string | null; endedAt: string | null;
}
export interface ConfigSnapshot { version: number; updatedAt: string; entries: Record<string, unknown> }
export interface ApiErrorBody { code: string; message: string; details?: Record<string, unknown> }
export interface SavedSearchInput { name: string; query: Record<string, unknown>; digestEnabled?: boolean }

export type ChannelPreference = 'auto' | 'telegram' | 'whatsapp';
export type WhatsAppAdapter = 'playwright' | 'meta_cloud';
export type ChannelState =
  | 'configured'
  | 'not_configured'
  | 'pairing'
  | 'connected'
  | 'disconnected'
  | 'transport_error';

export interface TelegramChannelStatus {
  channel?: 'telegram';
  state: ChannelState | string;
  configured: boolean;
  hasToken: boolean;
  allowedUserId: string | null;
  chatId: string | null;
  allowlistConfigured: boolean;
  chatPinned?: boolean;
  polling?: boolean;
  transport?: string;
  missing?: string[];
  warning?: string | null;
}

export interface WhatsAppChannelStatus {
  channel?: 'whatsapp';
  adapter: WhatsAppAdapter | string;
  state: ChannelState | string;
  configured: boolean;
  allowedJid: string | null;
  allowlistConfigured: boolean;
  chatPinned?: boolean;
  pairingSupported?: boolean;
  phoneNumberId?: string | null;
  hasCloudToken?: boolean;
  browserRunId?: string | null;
  detail?: string | null;
  missing?: string[];
  warning?: string | null;
}

export interface ChannelStatus {
  defaultChannel: ChannelPreference | string;
  telegram: TelegramChannelStatus;
  whatsapp: WhatsAppChannelStatus;
}

export interface TelegramConfigInput {
  defaultChannel?: ChannelPreference;
  botToken?: string;
  allowedUserId?: string | null;
  chatId?: string | null;
}

export interface WhatsAppConfigInput {
  defaultChannel?: ChannelPreference;
  adapter?: WhatsAppAdapter;
  allowedJid?: string | null;
  phoneNumberId?: string | null;
  accessToken?: string;
}

export interface WhatsAppPairState {
  ok?: boolean;
  state: ChannelState | string;
  adapter: WhatsAppAdapter | string;
  browserRunId?: string | null;
  targetUrl?: string | null;
  detail?: string | null;
  expiresAt?: string | null;
  pairedAt?: string | null;
}

export interface ChannelActionResult {
  ok: boolean;
  action?: string | null;
  reason?: string | null;
  detail?: string | null;
  applicationId?: string | null;
  status?: string | null;
  shortCode?: string | null;
  browserRunId?: string | null;
  polled?: number | null;
  processed?: number | null;
}

export interface ChannelProposeInput {
  applicationId: string;
  reason?: string;
  channel?: ChannelPreference;
}

export interface ChannelTapInput {
  data: string;
  senderId?: string | null;
  channel?: 'telegram' | 'whatsapp';
}

export interface ChannelMediaInput {
  channel?: 'telegram' | 'whatsapp';
  filePath: string;
  caption?: string;
  recipient?: string;
}

export type AutomationRuleType =
  | 'block_company'
  | 'block_keyword'
  | 'require_keyword'
  | 'min_salary'
  | 'auto_approve_company';

export interface AutomationRule {
  id: string;
  profileId: string | null;
  name: string;
  ruleType: AutomationRuleType;
  value: string;
  enabled: boolean;
  createdAt: string;
  updatedAt: string;
}

export interface AutomationRuleCreate {
  name: string;
  ruleType: AutomationRuleType;
  value: string;
  enabled?: boolean;
  profileId?: string | null;
}

export type AutomationRuleUpdate = Partial<Omit<AutomationRuleCreate, 'profileId'>>;

export interface FollowUpTemplate {
  id: string;
  name: string;
  subject: string;
  body: string;
  createdAt: string;
  updatedAt: string;
}

export interface FollowUpTemplateCreate {
  name: string;
  subject: string;
  body: string;
}

export type FollowUpTemplateUpdate = Partial<FollowUpTemplateCreate>;

export interface FollowUpTemplateRender {
  subject: string;
  body: string;
}

export interface SystemHealth {
  status: 'healthy' | 'degraded';
  version: string;
  timestamp: string;
  database: {
    status: 'ok' | 'error';
    journalMode: string;
    integrity: 'ok' | 'error';
  };
  plugins: {
    loaded: number;
    enabled: number;
  };
  search: {
    status: 'ok' | 'degraded' | 'idle';
    healthySources: number;
    totalSources: number;
  };
  vault: {
    status: 'ok' | 'unavailable';
    backend: string;
  };
  storage: {
    backend: string;
    artifactCount: number;
    totalBytes: number;
  };
}

export type MobileAccessState =
  | 'disabled'
  | 'starting'
  | 'needs_auth'
  | 'connected'
  | 'error'
  | 'unavailable';

export interface MobileAccessStatus {
  enabled: boolean;
  state: MobileAccessState;
  binaryAvailable: boolean;
  transport?: 'embedded' | 'system' | 'none';
  systemTailscaleAvailable?: boolean;
  tailnetUrl: string | null;
  authUrl: string | null;
  hostname: string;
  error: string | null;
}

export interface MobilePairTokenOut {
  pairUrl: string;
  expiresInSeconds: number;
  expiresAt: string;
}
