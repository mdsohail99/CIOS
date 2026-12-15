"""Pydantic schemas mirroring openapi.yaml components."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

JOB_TYPES = ["full-time", "part-time", "contract", "casual", "internship"]
MODES = ["review", "hybrid", "auto"]
STATUSES = [
    "applied", "acknowledged", "shortlisted", "interview", "offer",
    "rejected", "withdrawn", "no-response", "pending-approval", "draft",
    "ready-to-submit", "waiting-for-user", "submission-unknown", "expired",
]


class ErrorResponse(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = {}


class SalaryOut(BaseModel):
    # ISO 4217 currency of the listing/offer, as stated by its source.
    # None when the source states no currency — never guessed.
    currency: str | None = None
    min: float | None = None
    max: float | None = None
    payPeriod: str | None = None
    disclosed: bool = False


class MatchBreakdownOut(BaseModel):
    titleMatch: int | None = None
    techStack: int | None = None
    locationFit: int | None = None
    salaryFit: int | None = None
    seniority: int | None = None


class UpskillActionOut(BaseModel):
    skill: str
    urgency: Literal["high", "medium", "low"] = "high"
    resources: list[str] = Field(default_factory=list)


class ApplyStrategyOut(BaseModel):
    label: Literal["apply-now", "hold", "skip"]
    reason: str
    blockedByRules: list[str] = Field(default_factory=list)
    holdUntil: str | None = None
    confidence: float | None = None
    upskillActions: list[UpskillActionOut] = Field(default_factory=list)


class JobOut(BaseModel):
    id: str
    source: str
    externalId: str
    contentHash: str
    title: str
    company: str
    location: str
    remote: bool = False
    jobType: str | None = None
    salary: SalaryOut
    description: str = ""
    requiredSkills: list[str] = []
    matchScore: int | None = None
    matchBreakdown: MatchBreakdownOut | None = None
    matchReasons: list[str] = []
    scamSignals: list[str] = []
    scamScore: int = 0
    scamOverride: bool = False
    saved: bool = False
    duplicateOfJobId: str | None = None
    language: str | None = None
    qualityStatus: str | None = None
    strategy: ApplyStrategyOut | None = None
    expiresAt: datetime | None = None
    postedAt: datetime | None = None
    fetchedAt: datetime | None = None  # when the source listing was fetched (source + fetched date per listing)
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class Pagination(BaseModel):
    nextCursor: str | None = None
    hasMore: bool = False


class JobPage(BaseModel):
    items: list[JobOut]
    pagination: Pagination
    # Total matching listings across all pages (after profile/min-match
    # filtering), so the UI count matches the API total, not the page size.
    total: int = 0
    # Honest note when the salary filter left out listings it could
    # not price (no live exchange rate, or a currency with no
    # published rate). None when every listing could be compared —
    # the filter never silently drops a listing it could not price.
    salaryNote: str | None = None


class ApplicationNoteIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    text: str
    createdAt: str = Field(min_length=1, max_length=64)

    @field_validator("text")
    @classmethod
    def _clamp_note_text(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("note text must not be blank")
        return stripped[:2000]


class ApplicationNoteOut(BaseModel):
    id: str
    text: str
    createdAt: str


class ApplicationUpdateIn(BaseModel):
    notes: list[ApplicationNoteIn] | None = None
    tags: list[str] | None = None


class ApplicationOut(BaseModel):
    id: str
    userId: str
    profileId: str | None = None
    jobId: str
    job: JobOut | None = None
    status: str
    mode: str
    resumeId: str | None = None
    # Human label for the attached resume ("Master resume (v1)" /
    # "Tailored resume (v2)"), so the UI never shows a raw resume UUID.
    resumeLabel: str | None = None
    coverLetterId: str | None = None
    autoAppliedDate: str | None = None
    appliedAt: datetime | None = None
    submissionReceipt: dict[str, Any] | None = None
    confirmationScreenshotKey: str | None = None
    confirmationScreenshotUrl: str | None = None
    deletedAt: str | None = None
    notes: list[ApplicationNoteOut] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class ApplicationPage(BaseModel):
    items: list[ApplicationOut]
    pagination: Pagination


class FollowUpOut(BaseModel):
    id: str
    applicationId: str
    subject: str = ""
    body: str = ""
    status: str
    # Send outcome: an approved follow-up is sent from the user's own
    # Gmail when a recipient is known and send access is granted.
    # sent=False with sendReason explains why nothing went out — the
    # UI must show it, never claim a send.
    sent: bool = False
    sentTo: str | None = None
    sendReason: str | None = None
    sentAt: datetime | None = None
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class ResumeOut(BaseModel):
    id: str
    userId: str
    profileId: str | None = None
    kind: str
    version: int
    approved: bool
    selected: bool = False
    content: dict[str, Any] = {}
    atsScore: int | None = None
    jobId: str | None = None
    language: str | None = None
    diffVsMaster: list[dict[str, Any]] = []
    judgeScore: int | None = None
    judgeStatus: str | None = None
    judgeFeedback: dict[str, Any] | None = None
    groundingReport: dict[str, Any] | None = None
    recruiterReview: dict[str, Any] | None = None
    pdfArtifactKey: str | None = None
    docxArtifactKey: str | None = None
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class ResumeInput(BaseModel):
    content: dict[str, Any]
    profileId: str | None = None
    approved: bool | None = None


class TailoredResumeOut(ResumeOut):
    diffVsMaster: list[dict[str, Any]] = []
    judgeStatus: str | None = None
    atsBefore: int | None = None
    atsAfter: int | None = None
    qualityReport: dict[str, Any] | None = None


class ResumePatchIn(BaseModel):
    content: dict[str, Any]


class CoverLetterInput(BaseModel):
    content: dict[str, Any]
    profileId: str | None = None
    approved: bool | None = None


class CoverLetterPatchIn(BaseModel):
    content: dict[str, Any]


class CoverLetterOut(BaseModel):
    id: str
    userId: str
    profileId: str | None = None
    kind: str
    version: int
    approved: bool
    selected: bool = False
    content: dict[str, Any] = {}
    jobId: str | None = None
    language: str | None = None
    judgeScore: int | None = None
    judgeFeedback: dict[str, Any] | None = None
    groundingReport: dict[str, Any] | None = None
    pdfArtifactKey: str | None = None
    docxArtifactKey: str | None = None
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class TailoredCoverLetterOut(CoverLetterOut):
    judgeStatus: str | None = None
    qualityReport: dict[str, Any] | None = None


class CustomJobDocumentOut(BaseModel):
    id: str
    kind: Literal["resume", "cover_letter"]
    jobId: str
    filename: str
    artifactKey: str
    content: dict[str, Any] = Field(default_factory=dict)


class GenerateMasterResumeIn(BaseModel):
    notes: str = Field(default="", max_length=30000)
    targetRole: str | None = Field(default=None, max_length=200)
    existingContent: dict[str, Any] | None = None
    saveAsDraft: bool = True
    profileId: str | None = None

    @model_validator(mode="after")
    def _require_notes_or_existing(self) -> GenerateMasterResumeIn:
        if not self.notes.strip() and not self.existingContent:
            raise ValueError("Either notes or existingContent must be provided")
        return self


class GenerateMasterResumeOut(BaseModel):
    resumeId: str | None = None
    content: dict[str, Any] = Field(default_factory=dict)
    usedLlm: bool = False
    notes: list[str] = Field(default_factory=list)


class GenerateMasterCoverIn(BaseModel):
    notes: str = Field(default="", max_length=20000)
    targetRole: str | None = Field(default=None, max_length=200)
    company: str | None = Field(default=None, max_length=200)
    tone: str | None = Field(default="professional", max_length=40)
    saveAsDraft: bool = False
    profileId: str | None = None


class GenerateMasterCoverOut(BaseModel):
    content: str
    usedLlm: bool = False
    coverLetterId: str | None = None
    coverLetter: CoverLetterOut | None = None
    violations: list[str] = Field(default_factory=list)
    earlyExitReason: str | None = None


class ExtractedProfilePreviewOut(BaseModel):
    fullName: str | None = None
    email: str | None = None
    phone: str | None = None
    location: list[str] = Field(default_factory=list)
    linkedinUrl: str | None = None
    portfolioUrl: str | None = None
    roles: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    experienceYears: int | None = None
    seniority: str | None = None
    summary: str | None = None
    industries: list[str] = Field(default_factory=list)
    jobTypes: list[str] = Field(default_factory=list)
    remotePreference: Literal["remote", "hybrid", "onsite", "any"] | None = None
    workAuthorization: str | None = None
    requiresSponsorship: bool | None = None
    noticePeriod: str | None = None
    willingToRelocate: bool | None = None


class ExtractProfileResumeOut(BaseModel):
    extracted: ExtractedProfilePreviewOut
    resumeContent: dict[str, Any] = Field(default_factory=dict)
    mode: Literal["llm", "deterministic"] = "deterministic"
    fieldsFound: list[str] = Field(default_factory=list)
    missingFields: list[str] = Field(default_factory=list)


class SkillsGapOut(BaseModel):
    jobId: str | None = None
    matched: list[str] = []
    missing: list[str] = []
    weak: list[str] = []
    marketDemand: list[dict[str, Any]] = []


class RecruiterReviewConcernOut(BaseModel):
    area: str
    severity: str = "medium"
    detail: str
    defenseStrategy: str = ""


class RecruiterReviewQuestionOut(BaseModel):
    question: str
    category: str = "technical"
    suggestedAnswer: str = ""
    concernFlag: str | None = None
    source: str = "recruiter-review"


class RecruiterReviewOut(BaseModel):
    trustScore: int
    verdict: str
    whyMe: list[str] = []
    strengths: list[str] = []
    concerns: list[RecruiterReviewConcernOut] = []
    predictedQuestions: list[RecruiterReviewQuestionOut] = []
    summary: str = ""
    mode: str = "deterministic"
    generatedAt: str | None = None


class InterviewPrepOut(BaseModel):
    applicationId: str
    resumeId: str | None = None
    questions: list[dict[str, Any]] = []
    companyResearch: str = ""
    questionsToAsk: list[str] = []
    checklist: list[str] = []
    concerns: list[dict[str, Any]] = []
    recruiterReviewSummary: dict[str, Any] | None = None


class OfferOut(BaseModel):
    id: str
    applicationId: str
    salary: SalaryOut
    leaveDays: int | None = None
    remote: bool = False
    growthNotes: str = ""
    createdAt: datetime | None = None


class OfferComparisonOut(BaseModel):
    offers: list[OfferOut]


class ApplicationBatchItemOut(BaseModel):
    id: str
    jobId: str
    applicationId: str | None = None
    status: str
    detail: str | None = None
    updatedAt: datetime | None = None


class ApplicationBatchOut(BaseModel):
    """One bounded search-to-apply run. ``counts`` keys are total,
    completed, readyToSubmit, applied, waitingForUser, expired,
    submissionUnknown, failed."""

    id: str
    mode: str
    status: str
    consentConfirmed: bool
    maxItems: int
    counts: dict[str, int] = Field(default_factory=dict)
    createdAt: datetime | None = None
    updatedAt: datetime | None = None
    # Only the single-batch GET includes items.
    items: list[ApplicationBatchItemOut] = Field(default_factory=list)


class BatchPreflightIn(BaseModel):
    mode: str
    jobIds: list[str]


class BatchCreateIn(BatchPreflightIn):
    consentConfirmed: bool
    maxItems: int | None = None


class BatchPreflightOut(BaseModel):
    ready: bool
    eligible: int
    blocked: int
    checks: list[dict[str, Any]] = Field(default_factory=list)


class EmailSyncResult(BaseModel):
    syncedAt: datetime
    emailsProcessed: int = 0
    updatesProposed: int = 0
    updatesAwaitingConfirmation: int = 0
    # Interview-invite -> calendar outcomes (spec §16.8): events
    # created from invites, and invites that could not be parsed
    # (recorded as unparsed rows, never with an invented time).
    calendarEventsCreated: int = 0
    calendarInvitesUnparsed: int = 0
    accountsSynced: int = 0
    errors: list[str] = Field(default_factory=list)


class EmailUpdateOut(BaseModel):
    """One email update awaiting the user's confirmation. The queue is
    what makes confirmation possible in the UI — without it, an update
    sits 'awaiting confirmation' forever (QA round 4)."""
    id: str
    provider: str = "gmail"
    subject: str | None = None
    sender: str | None = None
    kind: str
    statusProposed: str | None = None
    applicationId: str | None = None
    jobTitle: str | None = None
    jobCompany: str | None = None
    receivedAt: datetime | None = None


class EmailAccountOut(BaseModel):
    """Public metadata for a connected/configured email account.
    Never exposes vault keys, passwords, or OAuth tokens."""
    id: str
    provider: str
    email: str
    imapHost: str | None = None
    imapPort: int | None = None
    useSsl: bool = True
    mailbox: str = "INBOX"
    status: str
    enabled: bool = True
    isConnected: bool
    needsReconnect: bool
    lastSynced: datetime | None = None
    error: str | None = None


class EmailAccountsResponse(BaseModel):
    items: list[EmailAccountOut] = Field(default_factory=list)


class ImapConnectRequest(BaseModel):
    email: str
    host: str
    port: int = 993
    useSsl: bool = True
    mailbox: str = "INBOX"
    password: str


class ImapTestOut(BaseModel):
    ok: bool
    status: str
    error: str | None = None


class OutlookConnectOut(BaseModel):
    authUrl: str


class SavedSearchInput(BaseModel):
    name: str = Field(max_length=120)
    query: dict[str, Any] = {}
    digestEnabled: bool = True


class SavedSearchOut(BaseModel):
    id: str
    userId: str
    name: str
    query: dict[str, Any] = {}
    digestEnabled: bool = True
    createdAt: datetime | None = None


class SettingsOut(BaseModel):
    mode: str = "review"
    autoCapPerDay: int = 10
    autoAppliedToday: int = 0
    autoStopped: bool = False  # server-side instant stop for Hybrid/Auto preparing
    minMatch: int | None = None  # stored default minimum match score (0-100)
    # IANA timezone for the user's cap day (Profile.timezone). None =
    # UTC default; never a hardcoded city.
    timezone: str | None = None
    # Effective currency (ISO 4217): the user's explicit choice, else
    # the currency of their locale, else the global fallback. This is
    # what salary filters, cost caps and displays use.
    currency: str = "USD"
    # The user's explicit currency choice, or None when none is set
    # (currency is then derived from locale). Write via SettingsInput
    # ``currencyOverride``; null clears the explicit choice.
    currencyOverride: str | None = None
    # BCP 47 locale tag for formatting (None = browser/runtime default).
    locale: str | None = None
    # Working hours per week for hourly/daily -> yearly pay conversion.
    hoursPerWeek: int = 40
    salaryMin: float | None = None
    salaryMustBeDisclosed: bool = False
    allowAutoApplyUndisclosedSalary: bool = False
    locations: list[str] = []
    jobTypes: list[str] = []
    notificationPreferences: dict[str, Any] = {}
    # Blocklist, stored on the user's Profile (see routers/settings.py):
    # companies and keywords are checked at prepare time (apply.py).
    blocklistedCompanies: list[str] = []
    blocklistedKeywords: list[str] = []
    activeProfileId: str | None = None
    activeProfileName: str | None = None
    roles: list[str] = []
    industries: list[str] = []
    remotePreference: str | None = None


class SettingsInput(BaseModel):
    mode: str | None = None
    autoCapPerDay: int | None = Field(default=None, ge=1, le=50)
    autoStopped: bool | None = None
    minMatch: int | None = Field(default=None, ge=0, le=100)
    salaryMin: float | None = None
    salaryMustBeDisclosed: bool | None = None
    allowAutoApplyUndisclosedSalary: bool | None = None
    locations: list[str] | None = None
    jobTypes: list[str] | None = None
    notificationPreferences: dict[str, Any] | None = None
    blocklistedCompanies: list[str] | None = None
    blocklistedKeywords: list[str] | None = None
    profileName: str | None = Field(default=None, max_length=120)
    roles: list[str] | None = None
    industries: list[str] | None = None
    remotePreference: str | None = None
    # IANA timezone for the cap day; null clears it back to UTC.
    timezone: str | None = None
    # Explicit currency choice (ISO 4217, e.g. USD/EUR/GBP/AUD); null
    # clears it back to the locale-derived currency. Send the field
    # to change it — an absent field leaves the stored choice alone.
    currencyOverride: str | None = None
    # BCP 47 locale tag for formatting (e.g. en-US, de-DE); null
    # clears it back to the browser/runtime default.
    locale: str | None = None
    # Working hours per week (1-168); null leaves it unchanged.
    hoursPerWeek: int | None = Field(default=None, ge=1, le=168)


class ProfileInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    locations: list[str] = []
    remotePreference: str | None = None
    jobTypes: list[str] = []
    industries: list[str] = []
    roles: list[str] = []
    salaryMin: float | None = None
    minMatch: int | None = Field(default=None, ge=0, le=100)
    salaryMustBeDisclosed: bool = False
    allowAutoApplyUndisclosedSalary: bool = False
    experienceYears: int | None = Field(default=None, ge=0, le=70)
    blocklistedCompanies: list[str] = []
    blocklistedKeywords: list[str] = []
    workAuthorization: str | None = Field(default=None, max_length=120)
    requiresSponsorship: bool | None = None
    noticePeriod: str | None = Field(default=None, max_length=80)
    willingToRelocate: bool | None = None
    eeoDefaults: dict[str, str] | None = None
    phone: str | None = Field(default=None, max_length=40)
    linkedinUrl: str | None = Field(default=None, max_length=500)
    portfolioUrl: str | None = Field(default=None, max_length=500)
    copyFromProfileId: str | None = None
    activate: bool = True

    @field_validator("linkedinUrl", "portfolioUrl")
    @classmethod
    def _http_url_only(cls, value: str | None) -> str | None:
        if value is None or value.strip() == "":
            return None
        cleaned = value.strip()
        if not cleaned.lower().startswith(("http://", "https://")):
            raise ValueError("URL must begin with http:// or https://")
        return cleaned


class ProfileUpdateInput(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    locations: list[str] | None = None
    remotePreference: str | None = None
    jobTypes: list[str] | None = None
    industries: list[str] | None = None
    roles: list[str] | None = None
    salaryMin: float | None = None
    minMatch: int | None = Field(default=None, ge=0, le=100)
    salaryMustBeDisclosed: bool | None = None
    allowAutoApplyUndisclosedSalary: bool | None = None
    experienceYears: int | None = Field(default=None, ge=0, le=70)
    blocklistedCompanies: list[str] | None = None
    blocklistedKeywords: list[str] | None = None
    workAuthorization: str | None = Field(default=None, max_length=120)
    requiresSponsorship: bool | None = None
    noticePeriod: str | None = Field(default=None, max_length=80)
    willingToRelocate: bool | None = None
    eeoDefaults: dict[str, str] | None = None
    phone: str | None = Field(default=None, max_length=40)
    linkedinUrl: str | None = Field(default=None, max_length=500)
    portfolioUrl: str | None = Field(default=None, max_length=500)

    @field_validator("linkedinUrl", "portfolioUrl")
    @classmethod
    def _http_url_only_update(cls, value: str | None) -> str | None:
        if value is None or value.strip() == "":
            return None
        cleaned = value.strip()
        if not cleaned.lower().startswith(("http://", "https://")):
            raise ValueError("URL must begin with http:// or https://")
        return cleaned


class ProfileOut(BaseModel):
    id: str
    userId: str
    name: str
    isActive: bool
    locations: list[str] = []
    remotePreference: str | None = None
    jobTypes: list[str] = []
    industries: list[str] = []
    roles: list[str] = []
    salaryMin: float | None = None
    minMatch: int | None = None
    salaryMustBeDisclosed: bool = False
    allowAutoApplyUndisclosedSalary: bool = False
    experienceYears: int | None = None
    blocklistedCompanies: list[str] = []
    blocklistedKeywords: list[str] = []
    workAuthorization: str | None = None
    requiresSponsorship: bool | None = None
    noticePeriod: str | None = None
    willingToRelocate: bool | None = None
    eeoDefaults: dict[str, str] | None = None
    phone: str | None = None
    linkedinUrl: str | None = None
    portfolioUrl: str | None = None
    hasMasterResume: bool = False
    masterResumeId: str | None = None
    masterResumeVersion: int | None = None
    masterResumeApproved: bool = False
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class ProviderOut(BaseModel):
    id: str
    name: str
    enabled: bool = False
    defaultModel: str | None = None
    baseUrl: str | None = None
    costCapPerMonth: float | None = None
    hasApiKey: bool = False
    costThisMonthAud: float | None = None
    # Spend recorded for this provider in the current calendar month,
    # in the user's effective currency (see settings/router.py
    # _provider_spend): costCurrency names that currency. A null spend
    # with costThisMonthUnavailable True means the spend could not be
    # converted honestly (no live exchange rate) — the UI must say so,
    # never show a guessed or mixed-currency number. costThisMonthAud
    # stays as the legacy AUD equivalent (None when no rate was fetched
    # to price it). costCapPerMonth is denominated in the user's
    # effective currency, like costThisMonth (renamed from the legacy
    # costCapAudPerMonth in F13 / migration 0009).
    costThisMonth: float | None = None
    costCurrency: str | None = None
    costThisMonthUnavailable: bool = False
    resumeConsent: bool = False
    reasoningEffort: str | None = None


class ProviderModelsOut(BaseModel):
    providerId: str
    models: list[str] = []
    cached: bool = False
    source: str = "live"
    error: str | None = None


class ProviderTestIn(BaseModel):
    model: str | None = None
    baseUrl: str | None = None


class ProviderTestOut(BaseModel):
    providerId: str
    connected: bool = False
    model: str | None = None
    latencyMs: int | None = None
    error: str | None = None


class TaskRouteItem(BaseModel):
    providerId: str
    model: str


class TaskModelsOut(BaseModel):
    assistant: TaskRouteItem | None = None
    tailoring: TaskRouteItem | None = None
    judge: TaskRouteItem | None = None
    browserAgent: TaskRouteItem | None = None


class LlmRoutingConfigOut(BaseModel):
    taskModels: TaskModelsOut = TaskModelsOut()
    localOnlyPrivacyLock: bool = False
    scrubPiiForCloud: bool = True


class LlmRoutingConfigIn(BaseModel):
    taskModels: TaskModelsOut | None = None
    localOnlyPrivacyLock: bool | None = None
    scrubPiiForCloud: bool | None = None


# --- Learning paths (services/learning.py) ---------------------------------
class LearningCourseOut(BaseModel):
    title: str
    provider: str
    providerId: str
    skill: str
    url: str
    costAmount: float | None = None
    # ISO 4217 currency of the cost, or None for free courses (no cost
    # means no currency). Never defaulted to any one currency.
    costCurrency: str | None = None
    costLabel: str = "Free"
    durationHours: float | None = None
    durationLabel: str = "Self-paced"
    # Expected match-score lift in whole points, or None when no job is
    # selected (the lift depends on that job's required-skill count).
    expectedLiftPoints: int | None = None
    liftExplanation: str = ""


class LearningProviderOut(BaseModel):
    id: str
    name: str
    requiresKey: bool = False
    authDescription: str = ""
    enabled: bool = False
    hasApiKey: bool = False


class MissingSkillCoursesOut(BaseModel):
    skill: str
    courses: list[LearningCourseOut] = []
    expectedLiftPoints: int | None = None
    liftExplanation: str = ""


class LearningPathsOut(BaseModel):
    jobId: str | None = None
    missing: list[MissingSkillCoursesOut] = []
    # Provider ids actually searched (enabled providers only).
    providersSearched: list[str] = []
    connectedProviders: list[str] = []
    # Human note when nothing could be returned (no provider connected,
    # or no courses for these skills) — the UI shows this, never a guess.
    note: str = ""


class CalendarStatusOut(BaseModel):
    googleConnected: bool = False
    mcpConnected: bool = False
    connected: bool = False
    reminderMinutes: int = 30


class CalendarEventOut(BaseModel):
    id: str
    interviewId: str | None = None
    provider: str = "local"
    externalEventId: str | None = None
    title: str | None = None
    startsAt: datetime | None = None
    endsAt: datetime | None = None
    location: str | None = None
    description: str | None = None
    reminderMinutes: int = 30
    # "created" (real event, remote or local), "unparsed" (the invite
    # had no usable date/time — see parseNote, never an invented
    # time), "failed" (a connected calendar refused the create).
    status: str = "created"
    parseNote: str | None = None
    sourceGmailId: str | None = None
    createdAt: datetime | None = None


# --- Voice interview (services/voice.py) ------------------------------------
class VoiceSTTProviderOut(BaseModel):
    id: str
    name: str
    requiresKey: bool = True
    # Historical environment-variable name for this provider, shown
    # for reference only — the key is never read from the environment.
    # Each user stores their own key in the vault (Settings → Providers).
    envVar: str
    configured: bool = False


class VoiceTTSProviderOut(BaseModel):
    id: str
    name: str
    requiresKey: bool = True
    # Historical environment-variable name for this provider, shown
    # for reference only — the key is never read from the environment.
    # Each user stores their own key in the vault (Settings → Providers).
    envVar: str
    configured: bool = False


class VoiceStatusOut(BaseModel):
    # Recording works in the browser (MediaRecorder) whenever the page
    # runs over a secure context with a microphone; transcription needs
    # a configured STT provider. The UI shows the recorder only when
    # ``ready`` is True — until then the honest coming-soon note stays.
    canRecord: bool = True
    canTranscribe: bool = False
    ready: bool = False
    sttProviders: list[VoiceSTTProviderOut] = []
    # Speech (the agent asking the question out loud) needs a
    # configured TTS provider of the user's own; canSpeak is False
    # until one is stored — the question is then text-only.
    canSpeak: bool = False
    ttsProviders: list[VoiceTTSProviderOut] = []
    rubric: list[str] = []


class VoiceRubricOut(BaseModel):
    dimension: str
    label: str
    score: int
    maxScore: int = 5
    reason: str = ""


class VoiceSessionOut(BaseModel):
    id: str
    applicationId: str | None = None
    question: str | None = None
    transcript: str | None = None
    wordCount: int = 0
    sttProvider: str | None = None
    # 0..100 when the answer could be scored; None when the transcript
    # was empty/too short — the UI must show the feedback, not a number.
    score: int | None = None
    scorable: bool = False
    rubric: list[VoiceRubricOut] = []
    feedback: str = ""
    createdAt: datetime | None = None


class McpServerOut(BaseModel):
    """One row of the MCP server directory (see MCP_CATALOG in
    routers/settings.py). Directory entries are not live connections:
    a server is usable only once an admin adds it, its tools are
    allowlisted, and every call is audit-logged. Per-user state is
    merged in from that user's ConfigEntry rows, seeded idempotently
    by ensure_mcp_catalog() so a reset still returns all rows.
    ``custom`` rows are servers the user added themselves (their own
    URL, their own vault credential) — listed alongside the directory
    so the user sees all their servers in one place."""
    id: str
    name: str
    description: str = ""
    connected: bool = False
    custom: bool = False
    url: str | None = None
    # Whether this user has a credential stored for this server (only
    # ever true for a custom server they added themselves; directory
    # entries hold no per-user credential). Presence only — the
    # credential itself is never returned.
    hasApiKey: bool = False
    resumeConsent: bool = False


class SalaryInsightOut(BaseModel):
    """One salary insight computed from LIVE jobs in the DB. When
    ``reliable`` is False the salary fields are null and ``note``
    explains why — the UI must show the note, never invent numbers."""
    role: str
    location: str
    # ISO 4217 currency of the cohort's listings (or the viewing
    # user's currency when the cohort is empty). Always set.
    currency: str
    min: float | None = None
    median: float | None = None
    max: float | None = None
    payPeriod: str = "year"
    sampleSize: int = 0
    jobCount: int = 0
    reliable: bool = False
    note: str = ""
    observedAt: datetime | None = None


class DigestItemOut(BaseModel):
    """One in-app daily digest (a Notification kind=digest row)."""
    id: str
    savedSearchId: str | None = None
    savedSearchName: str | None = None
    title: str = ""
    body: str = ""
    matchCount: int = 0
    jobIds: list[str] = []
    emailSent: bool = False
    emailReason: str | None = None
    createdAt: datetime | None = None


class DigestOut(BaseModel):
    """In-app digest view. ``emailConnected`` / ``emailNote`` are the
    honest email-delivery state: the UI must render emailNote
    verbatim and never claim an email was sent when emailSent is
    False on every item."""
    digests: list[DigestItemOut] = []
    emailConnected: bool = False
    emailNote: str = ""


class DashboardStats(BaseModel):
    # Applications actually SENT by the user (submitted: applied_at set
    # by submit_application). A prepared application moved to a later
    # status without being submitted is NOT counted here; see
    # totalPrepared.
    totalApplied: int = 0
    # Prepared applications that have not been sent yet (applied_at not
    # set), whatever their current status — a prepared application
    # moved to a later status without being submitted is still unsent.
    totalPrepared: int = 0
    # Jobs the user saved (not the size of the latest search page).
    savedJobs: int = 0
    # Saved searches the user has (0 means there is no daily digest).
    savedSearches: int = 0
    # Interviews at interview stage: sent applications whose status is
    # "interview". An unsent application moved to Interview does not
    # count, and the count never claims a scheduled date.
    interviews: int = 0
    # Percentage (0-100) of sent applications that received any reply.
    # Only sent applications can respond: an unsent application in a
    # response status contributes nothing here.
    responseRate: float = 0.0
    byWeek: list[dict[str, Any]] = []
    byMonth: list[dict[str, Any]] = []


class UserOut(BaseModel):
    id: str
    email: str
    name: str | None = None
    createdAt: datetime | None = None


class TokenPair(BaseModel):
    accessToken: str
    refreshToken: str
    expiresInSeconds: int
    tokenType: str = "Bearer"


class ConfigOut(BaseModel):
    version: int = 1
    updatedAt: datetime | None = None
    entries: dict[str, Any] = {}


class AuditLogEntryOut(BaseModel):
    """What the Activity feed receives: date, actor, action, detail
    (+ entity link). Trace ids, run ids and hash-chain fields are
    INTERNAL — they stay in the DB (hash chain + verify_chain) and are
    never returned to the UI."""
    id: str
    seq: int
    actor: str
    action: str
    entityType: str
    entityId: str
    createdAt: datetime | None = None
    details: dict[str, Any] = {}


class AuditIntegrityOut(BaseModel):
    """Integrity summary only — no per-row hashes, no chain contents."""
    auditChainValid: bool


class AuditLogPage(BaseModel):
    items: list[AuditLogEntryOut]
    pagination: Pagination
    # Integrity summary for the whole hash chain (verified server-side on
    # every read). The chain itself stays in the DB; the UI shows only
    # this summary, never trace ids, run ids or hashes.
    chainValid: bool = True
    chainDetail: str = ""


class AgentContextOut(BaseModel):
    threadId: str
    usedTokens: int = 0
    budgetTokens: int = 32000
    fillPct: int = 0
    messageCount: int = 0
    compacted: bool = False
    hasSummary: bool = False


class AgentThreadOut(BaseModel):
    id: str
    title: str
    isActive: bool
    lastChannel: str = "web"
    messageCount: int = 0
    usedTokens: int = 0
    budgetTokens: int = 32000
    fillPct: int = 0
    hasSummary: bool = False
    lastMessageAt: str | None = None
    createdAt: str | None = None
    updatedAt: str | None = None


class AgentThreadMessageOut(BaseModel):
    id: str
    role: str
    text: str
    cards: list[dict[str, Any]] = []
    toolSummary: str | None = None
    tokenEstimate: int = 0
    createdAt: str | None = None


class AgentThreadDetailOut(BaseModel):
    thread: AgentThreadOut
    messages: list[AgentThreadMessageOut] = []
    context: AgentContextOut


class AgentThreadListOut(BaseModel):
    activeThreadId: str | None = None
    threads: list[AgentThreadOut] = []


class AgentChatResponse(BaseModel):
    """Chat reply for the UI. runId is returned (the UI needs it to poll
    the run / browser session); traceId is INTERNAL (request headers,
    logs, DB columns only) and is never returned to the UI."""
    runId: str
    threadId: str | None = None
    reply: str
    cards: list[dict[str, Any]] = []
    actionsTaken: list[str] = []
    browserRunId: str | None = None
    context: AgentContextOut | None = None


class BrowserStepOut(BaseModel):
    seq: int
    at: str
    action: str
    url: str = ""
    detail: str = ""
    screenshotId: str | None = None


class BrowserTabOut(BaseModel):
    index: int
    title: str = ""
    url: str = ""
    active: bool = False


class BrowserTabsOut(BaseModel):
    runId: str
    tabs: list[BrowserTabOut] = Field(default_factory=list)


class BrowserSessionOut(BaseModel):
    runId: str
    userId: str
    jobId: str | None = None
    jobTitle: str = ""
    applicationId: str | None = None
    status: str
    control: str
    paused: bool = False
    currentUrl: str = ""
    live: bool = False
    liveError: str | None = None
    dryRun: bool = True
    steps: list[BrowserStepOut] = []
    latestScreenshotId: str | None = None
    latestScreenshot: str | None = None
    screenshotCount: int = 0
    canGoBack: bool = False
    canGoForward: bool = False
    viewportWidth: int = 1280
    viewportHeight: int = 800
    wsPath: str | None = None


class AgentRunStepOut(BaseModel):
    step: int
    toolName: str | None = None
    inputSummary: dict[str, Any] | None = None
    outputSummary: dict[str, Any] | None = None


class AgentRunOut(BaseModel):
    runId: str
    kind: str
    status: str
    steps: list[AgentRunStepOut] = []
    startedAt: datetime | None = None
    endedAt: datetime | None = None


class QaMemoryIn(BaseModel):
    questionText: str
    answerText: str
    fieldCategory: str = "general"
    profileId: str | None = None


class QaMemoryUpdateIn(BaseModel):
    questionText: str | None = None
    answerText: str | None = None
    fieldCategory: str | None = None


class QaMemoryOut(BaseModel):
    id: str
    profileId: str | None = None
    questionText: str
    answerText: str
    fieldCategory: str
    source: str
    confidence: float
    useCount: int
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class AgentPlaybookOut(BaseModel):
    id: str
    profileId: str | None = None
    atsFamily: str
    domainPattern: str
    ruleKey: str
    rulePayload: dict[str, Any]
    wins: int
    failures: int
    lastOutcome: str | None = None
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class InputRequestQuestionOut(BaseModel):
    fieldKey: str
    label: str
    fieldType: str = "text"
    options: list[str] = Field(default_factory=list)
    required: bool = True


class AgentInputRequestOut(BaseModel):
    id: str
    profileId: str | None = None
    runId: str | None = None
    applicationId: str | None = None
    jobId: str | None = None
    jobTitle: str | None = None
    atsFamily: str | None = None
    questions: list[InputRequestQuestionOut] = Field(default_factory=list)
    answers: dict[str, str] | None = None
    status: str = "pending"
    channelNotified: bool = False
    createdAt: datetime | None = None
    updatedAt: datetime | None = None
    answeredAt: datetime | None = None


class AgentInputRequestAnswerIn(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)
    saveToMemory: bool = True


class AgentInputRequestAnswerOut(AgentInputRequestOut):
    savedToMemory: int = 0
    skippedMemoryKeys: list[str] = Field(default_factory=list)
    resumedBrowser: bool = False
    browserStatus: str | None = None


# --- Section 4.2: CRM contacts, rejection learning, career advisor, funnel ---

OUTREACH_STATUSES = ["not-contacted", "drafted", "sent", "replied", "meeting", "closed"]
REJECTION_CATEGORIES = ["salary", "location", "seniority", "tech_stack", "other"]
REJECTION_STATUSES = ["pending", "accepted", "dismissed"]


class ContactOut(BaseModel):
    id: str
    applicationId: str | None = None
    name: str
    role: str | None = None
    company: str | None = None
    linkedinUrl: str | None = None
    email: str | None = None
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None
    outreachStatus: str = "not-contacted"
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class ContactIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    role: str | None = None
    company: str | None = None
    linkedinUrl: str | None = None
    email: str | None = None
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None
    outreachStatus: str = "not-contacted"
    applicationId: str | None = None

    @field_validator("linkedinUrl")
    @classmethod
    def _http_url_only(cls, value: str | None) -> str | None:
        """Only http(s) links: the value is rendered into an anchor href."""
        if value is None or value.strip() == "":
            return None
        if not value.strip().lower().startswith(("http://", "https://")):
            raise ValueError("linkedinUrl must be an http(s) URL")
        return value.strip()


class ContactPatch(BaseModel):
    name: str | None = None
    role: str | None = None
    company: str | None = None
    linkedinUrl: str | None = None
    email: str | None = None
    tags: list[str] | None = None
    notes: str | None = None
    outreachStatus: str | None = None
    applicationId: str | None = None

    @field_validator("linkedinUrl")
    @classmethod
    def _http_url_only(cls, value: str | None) -> str | None:
        """Only http(s) links: the value is rendered into an anchor href."""
        if value is None or value.strip() == "":
            return None
        if not value.strip().lower().startswith(("http://", "https://")):
            raise ValueError("linkedinUrl must be an http(s) URL")
        return value.strip()


class RejectionLearningOut(BaseModel):
    """A rejected application's inferred reason, as a *proposal* only.

    ``suggestedRule`` is never applied to the profile until the user calls
    accept; the model row and this payload are the whole audit trail.
    """

    id: str
    applicationId: str | None = None
    jobId: str | None = None
    reasonCategory: str
    evidence: str | None = None
    suggestedRule: dict[str, Any] | None = None
    status: str = "pending"
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class RoadmapStepOut(BaseModel):
    skill: str
    priority: str = "medium"
    demandScore: float | None = None
    lift: float | None = None
    reason: str = ""


class CareerAdvisorOut(BaseModel):
    """Resume-vs-market readiness and a growth roadmap, on the /skills page."""

    readinessScore: int = 0
    coverage: float = 0.0
    matched: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    roadmap: list[RoadmapStepOut] = Field(default_factory=list)
    summary: str = ""


class FunnelStageOut(BaseModel):
    stage: str
    count: int = 0
    rate: float = 0.0


class SourceEffectivenessOut(BaseModel):
    source: str
    applied: int = 0
    responded: int = 0
    interviews: int = 0
    responseRate: float = 0.0


class ActiveBatchOut(BaseModel):
    id: str
    mode: str
    status: str
    counts: dict[str, int] = Field(default_factory=dict)


class FunnelOut(BaseModel):
    funnel: list[FunnelStageOut] = Field(default_factory=list)
    sources: list[SourceEffectivenessOut] = Field(default_factory=list)
    activeBatch: ActiveBatchOut | None = None


# --- Section 4.3: Messaging channels (Telegram & WhatsApp) ------------------


class TelegramChannelStatusOut(BaseModel):
    configured: bool
    state: str
    hasToken: bool
    allowedUserId: str | None = None
    chatId: str | None = None
    allowlistConfigured: bool
    missing: list[str] = Field(default_factory=list)
    warning: str | None = None


class WhatsAppChannelStatusOut(BaseModel):
    adapter: str
    configured: bool
    state: str
    allowedJid: str | None = None
    allowlistConfigured: bool
    hasCloudToken: bool
    phoneNumberId: str | None = None
    detail: str | None = None
    browserRunId: str | None = None
    warning: str | None = None


class ChannelStatusOut(BaseModel):
    defaultChannel: str = "auto"
    telegram: TelegramChannelStatusOut
    whatsapp: WhatsAppChannelStatusOut


class TelegramConfigIn(BaseModel):
    allowedUserId: str | None = None
    chatId: str | None = None
    botToken: str | None = None
    defaultChannel: str | None = None


class WhatsAppConfigIn(BaseModel):
    adapter: str | None = None
    allowedJid: str | None = None
    accessToken: str | None = None
    phoneNumberId: str | None = None
    defaultChannel: str | None = None


class WhatsAppPairOut(BaseModel):
    ok: bool = True
    state: str
    adapter: str
    browserRunId: str | None = None
    targetUrl: str | None = None
    detail: str | None = None
    expiresAt: str | None = None


class ChannelProposeIn(BaseModel):
    applicationId: str
    reason: str | None = None
    channel: str | None = None


class ChannelTapIn(BaseModel):
    data: str
    senderId: str | None = None
    channel: str = "telegram"


class ChannelMediaIn(BaseModel):
    recipient: str | None = None
    filePath: str
    caption: str = ""


class ChannelActionOut(BaseModel):
    ok: bool
    action: str | None = None
    reason: str | None = None
    detail: str | None = None
    applicationId: str | None = None
    status: str | None = None
    shortCode: str | None = None
    browserRunId: str | None = None
    polled: int | None = None
    processed: int | None = None


# --- Phase 10: Automation Rules & Follow-Up Templates -----------------------

AutomationRuleType = Literal[
    "block_company",
    "block_keyword",
    "require_keyword",
    "min_salary",
    "auto_approve_company",
]


class AutomationRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    ruleType: AutomationRuleType
    value: str = Field(min_length=1, max_length=500)
    enabled: bool = True
    profileId: str | None = None

    @field_validator("name", "value")
    @classmethod
    def _strip_rule_text(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class AutomationRuleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    ruleType: AutomationRuleType | None = None
    value: str | None = Field(default=None, min_length=1, max_length=500)
    enabled: bool | None = None

    @field_validator("name", "value")
    @classmethod
    def _strip_rule_text_opt(cls, v: str | None) -> str | None:
        if v is None:
            return None
        stripped = v.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class AutomationRuleOut(BaseModel):
    id: str
    profileId: str | None = None
    name: str
    ruleType: AutomationRuleType
    value: str
    enabled: bool
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class FollowUpTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    subject: str = Field(min_length=1, max_length=500)
    body: str = Field(default="", max_length=10000)

    @field_validator("name", "subject")
    @classmethod
    def _strip_tpl_text(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class FollowUpTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    subject: str | None = Field(default=None, min_length=1, max_length=500)
    body: str | None = Field(default=None, max_length=10000)

    @field_validator("name", "subject")
    @classmethod
    def _strip_tpl_text_opt(cls, v: str | None) -> str | None:
        if v is None:
            return None
        stripped = v.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class FollowUpTemplateOut(BaseModel):
    id: str
    name: str
    subject: str
    body: str
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class FollowUpTemplateRenderIn(BaseModel):
    company: str = ""
    role: str = ""
    contactName: str = ""
    appliedDate: str = ""


class FollowUpTemplateRenderOut(BaseModel):
    subject: str
    body: str


# --- Phase 11: System Health Diagnostics ------------------------------------


class SystemHealthDbOut(BaseModel):
    status: Literal["ok", "error"]
    journalMode: Literal["wal", "memory", "delete", "other"]
    integrity: Literal["ok", "error"]


class SystemHealthPluginsOut(BaseModel):
    loaded: int
    enabled: int


class SystemHealthSearchOut(BaseModel):
    status: Literal["ok", "degraded", "idle"]
    healthySources: int
    totalSources: int


class SystemHealthVaultOut(BaseModel):
    status: Literal["ok", "unavailable"]
    backend: str


class SystemHealthStorageOut(BaseModel):
    backend: Literal["local", "s3"]
    artifactCount: int
    totalBytes: int


class SystemHealthOut(BaseModel):
    status: Literal["healthy", "degraded"]
    version: str
    timestamp: str
    database: SystemHealthDbOut
    plugins: SystemHealthPluginsOut
    search: SystemHealthSearchOut
    vault: SystemHealthVaultOut
    storage: SystemHealthStorageOut
