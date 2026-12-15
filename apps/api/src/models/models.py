"""SQLAlchemy models for all 30 tables in docs/data/schema.md.

Conventions: UUID PKs, user_id on every user-owned row, absolute UTC
TIMESTAMPTZ (DateTime(timezone=True)), salary currency (ISO code, per
listing — never assumed; NULL when the source states no currency) +
pay_period, scam_signals as JSON array of lowercase kebab-case values, canonical job
identity (source, external_id, content_hash), auto_applied_date in
UTC. SQLite stores JSON arrays as JSON; PostgreSQL as JSONB
via the same JSON type (dialect-neutral per migrations.md).
"""
from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON as JSONType
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..core.database import Base


def _utcnow():
    return datetime.now(UTC)


def _id():
    return uuid.uuid4()


class _Base:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class User(Base, _Base):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    auth_provider: Mapped[str | None] = mapped_column(String(50), nullable=True, default="local")
    auth_subject: Mapped[str | None] = mapped_column(String(200), nullable=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="user")


class Profile(Base, _Base):
    __tablename__ = "profiles"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="Default", server_default="Default")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    location: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    remote_preference: Mapped[str | None] = mapped_column(String(20), nullable=True)
    job_types: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    industries: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    roles: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    min_match: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_must_be_disclosed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    allow_auto_apply_undisclosed_salary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    experience_years: Mapped[int | None] = mapped_column(Integer, nullable=True)
    blocklisted_companies: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    blocklisted_keywords: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    notification_preferences: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    # IANA timezone name (e.g. "Australia/Sydney") for this user's
    # cap day and other per-user day boundaries. NULL = UTC default.
    # Never a hardcoded city: no default value is set here or anywhere.
    timezone: Mapped[str | None] = mapped_column(String(100), nullable=True)
    work_authorization: Mapped[str | None] = mapped_column(String(120), nullable=True)
    requires_sponsorship: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    notice_period: Mapped[str | None] = mapped_column(String(80), nullable=True)
    willing_to_relocate: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    eeo_defaults: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    linkedin_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    portfolio_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    __table_args__ = (
        CheckConstraint("remote_preference IS NULL OR remote_preference IN ('remote','hybrid','onsite','any')"),
        CheckConstraint("min_match IS NULL OR (min_match >= 0 AND min_match <= 100)"),
    )


class Resume(Base, _Base):
    __tablename__ = "resumes"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    profile_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # master | tailored
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    job_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("jobs.id"), nullable=True)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    content: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    ats_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diff_vs_master: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    language: Mapped[str | None] = mapped_column(String(10), nullable=True)
    judge_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    judge_feedback: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    grounding_report: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    recruiter_review: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    pdf_artifact_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    docx_artifact_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    __table_args__ = (
        CheckConstraint("kind IN ('master','tailored')"),
        CheckConstraint("ats_score IS NULL OR (ats_score >= 0 AND ats_score <= 100)"),
        CheckConstraint("judge_score IS NULL OR (judge_score >= 0 AND judge_score <= 100)", name="ck_resumes_judge_score"),
    )


class CoverLetter(Base, _Base):
    __tablename__ = "cover_letters"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    profile_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    job_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("jobs.id"), nullable=True)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    content: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    language: Mapped[str | None] = mapped_column(String(10), nullable=True)
    judge_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    judge_feedback: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    grounding_report: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    pdf_artifact_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    docx_artifact_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    __table_args__ = (
        CheckConstraint("kind IN ('master','tailored')"),
        CheckConstraint("judge_score IS NULL OR (judge_score >= 0 AND judge_score <= 100)", name="ck_cover_letters_judge_score"),
    )


SCAM_SIGNALS = {
    "no-company-info",
    "pay-to-apply",
    "vague-description",
    "duplicate-posting",
    "suspicious-contact",
    "unrealistic-salary",
    "missing-location",
    "expired-posting",
    "repost-spam",
    "ghost-job",
    "boilerplate-description",
    "visa-mismatch",
}


class Job(Base, _Base):
    __tablename__ = "jobs"
    # NOTE: jobs are shared listings, not user-owned; no user_id per schema.md
    # canonical identity. user scoping applies to applications/saved state.
    source: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    external_id: Mapped[str] = mapped_column(String(200), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    company: Mapped[str] = mapped_column(String(300), nullable=False)
    location: Mapped[str] = mapped_column(String(300), nullable=False)
    remote: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    job_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    industry: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # ISO 4217 currency of the listing, as stated by its source.
    # NULL when the source states no currency — never guessed, never
    # defaulted to any one country's currency.
    salary_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    salary_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    pay_period: Mapped[str | None] = mapped_column(String(10), nullable=True)
    salary_disclosed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scam_signals: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    scam_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    scam_override: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    duplicate_of_job_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("jobs.id"), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # source fetch date per listing
    language: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    quality_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        UniqueConstraint("source", "external_id", "content_hash", name="uq_job_canonical"),
        CheckConstraint("job_type IS NULL OR job_type IN ('full-time','part-time','contract','casual','internship')"),
        CheckConstraint("scam_score >= 0 AND scam_score <= 100"),
    )


class JobSkill(Base):
    __tablename__ = "job_skills"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    skill_id: Mapped[str] = mapped_column(String(36), ForeignKey("skills.id", ondelete="CASCADE"), nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    importance: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    __table_args__ = (UniqueConstraint("job_id", "skill_id", name="uq_job_skill"),
                      CheckConstraint("importance >= 1 AND importance <= 5"),)


class Application(Base, _Base):
    __tablename__ = "applications"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    profile_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True, index=True)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("jobs.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending-approval")
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="review")
    resume_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("resumes.id"), nullable=True)
    cover_letter_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("cover_letters.id"), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    auto_applied_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # cap-day calendar date in the user's timezone (UTC when unset)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submission_receipt_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    confirmation_screenshot_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list, server_default="[]"
    )
    tags_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list, server_default="[]"
    )
    frozen_fields_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    job: Mapped[Job] = relationship("Job")
    __table_args__ = (
        UniqueConstraint("user_id", "job_id", name="uq_user_job"),
        Index("ix_applications_user_deleted", "user_id", "deleted_at"),
        CheckConstraint(
            "status IN ('applied','acknowledged','shortlisted','interview','offer','rejected','withdrawn','no-response','pending-approval','draft','ready-to-submit','expired','submission-unknown','waiting-for-user')",
            name="ck_applications_status",
        ),
        CheckConstraint("mode IN ('review','hybrid','auto')"),
    )


class ApplicationEvent(Base):
    __tablename__ = "application_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    application_id: Mapped[str] = mapped_column(String(36), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    actor: Mapped[str] = mapped_column(String(100), nullable=False, default="system")
    details: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class Email(Base, _Base):
    __tablename__ = "emails"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    gmail_id: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str] = mapped_column(String(20), nullable=False, default="gmail", server_default="gmail")
    account_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("email_accounts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    application_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("applications.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(30), nullable=False, default="other")
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    sender: Mapped[str | None] = mapped_column(String(320), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    status_proposed: Mapped[str | None] = mapped_column(String(30), nullable=True)
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Dismissed by the user in the email-updates queue (QA round 5):
    # a dismissed proposal must never be offered for confirmation again.
    # Dismiss is terminal — confirmed and dismissed are mutually exclusive.
    dismissed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    __table_args__ = (
        UniqueConstraint("user_id", "gmail_id", name="uq_user_gmail"),
        CheckConstraint("provider IN ('gmail','outlook','imap')", name="ck_emails_provider"),
        CheckConstraint("kind IN ('acknowledgement','shortlist','assessment','interview','offer','rejection','follow-up','other')"),
        CheckConstraint("confidence IS NULL OR (confidence >= 0 AND confidence <= 1)"),
    )


class Interview(Base, _Base):
    __tablename__ = "interviews"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    application_id: Mapped[str] = mapped_column(String(36), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    location: Mapped[str | None] = mapped_column(String(300), nullable=True)
    interview_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    calendar_event_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("calendar_events.id"), nullable=True)


class InterviewPrep(Base, _Base):
    __tablename__ = "interview_prep"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    application_id: Mapped[str] = mapped_column(String(36), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, unique=True)
    questions: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    company_research: Mapped[str | None] = mapped_column(Text, nullable=True)
    questions_to_ask: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    checklist: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)


class Skill(Base):
    __tablename__ = "skills"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class UserSkill(Base, _Base):
    __tablename__ = "user_skills"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    skill_id: Mapped[str] = mapped_column(String(36), ForeignKey("skills.id", ondelete="CASCADE"), nullable=False)
    level: Mapped[str | None] = mapped_column(String(20), nullable=True)
    source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    __table_args__ = (UniqueConstraint("user_id", "skill_id", name="uq_user_skill"),
                      CheckConstraint("level IS NULL OR level IN ('beginner','intermediate','advanced','expert')"),)


class MarketSkill(Base):
    __tablename__ = "market_skills"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    skill_id: Mapped[str] = mapped_column(String(36), ForeignKey("skills.id", ondelete="CASCADE"), nullable=False)
    location: Mapped[str] = mapped_column(String(200), nullable=False)
    demand_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    postings_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    __table_args__ = (CheckConstraint("demand_score >= 0 AND demand_score <= 100"),)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    entity_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class AgentRun(Base):
    __tablename__ = "agent_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(30), nullable=False, default="chat")
    provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="running")
    cost_aud: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    # Cost recording, re-denominated (F3, 2026-12-01): the LLM cost
    # arrives in USD (LiteLLM) and is converted with a REAL fetched
    # rate into the user's currency — never a hardcoded rate, never
    # an AUD number relabelled. cost_usd is the exact source amount;
    # cost_amount/cost_currency is the converted amount; cost_fx_rate
    # is units of cost_currency per 1 USD with the source's own
    # as-of date and source name, so every converted amount is
    # traceable. cost_aud stays as the AUD equivalent of the same
    # conversion (legacy readers — Settings' provider spend — still
    # sum it until they are re-denominated; see the F3 report).
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    cost_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    cost_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    cost_fx_rate: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    cost_fx_as_of: Mapped[str | None] = mapped_column(String(10), nullable=True)
    cost_fx_source: Mapped[str | None] = mapped_column(String(50), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    __table_args__ = (CheckConstraint("status IN ('running','succeeded','failed','cancelled')"),)


class AgentLog(Base):
    __tablename__ = "agent_logs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    input_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    output_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    cost_aud: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    # Same cost recording as AgentRun (see the note there): populated
    # by a future per-step cost writer; the run-level writer records
    # cost on AgentRun today, and AgentLog.cost_aud stays legacy.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    cost_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    cost_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    cost_fx_rate: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    cost_fx_as_of: Mapped[str | None] = mapped_column(String(10), nullable=True)
    cost_fx_source: Mapped[str | None] = mapped_column(String(50), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class AgentThread(Base, _Base):
    __tablename__ = "agent_threads"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="New chat")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_channel: Mapped[str] = mapped_column(String(20), nullable=False, default="web")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (CheckConstraint("last_channel IN ('web','telegram','whatsapp')"),)


class AgentMessage(Base):
    __tablename__ = "agent_messages"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    thread_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_threads.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    cards: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType, nullable=True)
    tool_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    __table_args__ = (CheckConstraint("role IN ('user','assistant')"),)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    seq: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(200), nullable=False)
    trace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class Settings(Base, _Base):
    __tablename__ = "settings"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="review")
    auto_cap_per_day: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    auto_applied_today: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    auto_applied_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Instant stop (spec §4): when True, Hybrid/Auto preparing stops
    # immediately server-side; Review (user-initiated) is unaffected.
    # Set via PATCH /api/v1/settings {autoStopped: true}.
    auto_stopped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Stored default minimum match score (0-100, NULL = no floor).
    # Search and apply use max(stored, caller-supplied): callers can only
    # narrow, never widen.
    min_match: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    salary_must_be_disclosed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    allow_auto_apply_undisclosed_salary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    locations: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    job_types: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    notification_preferences: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    # Per-user currency / locale / working-hours preferences (see
    # core/user_prefs.py). currency is the explicit ISO 4217 choice,
    # NULL = derive from locale; locale is the BCP 47 tag, NULL =
    # browser/runtime default; hours_per_week is the basis for
    # hourly/daily -> yearly pay conversion, default 40. None of
    # these is ever defaulted to one country's values.
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    locale: Mapped[str | None] = mapped_column(String(20), nullable=True)
    hours_per_week: Mapped[int] = mapped_column(Integer, nullable=False, default=40)
    __table_args__ = (CheckConstraint("mode IN ('review','hybrid','auto')"),
                      CheckConstraint("auto_cap_per_day >= 1 AND auto_cap_per_day <= 50"),
                      CheckConstraint("min_match IS NULL OR (min_match >= 0 AND min_match <= 100)"),
                      CheckConstraint("currency IS NULL OR length(currency) = 3"),
                      CheckConstraint("hours_per_week >= 1 AND hours_per_week <= 168"),)


class ModeHistory(Base):
    __tablename__ = "modes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(20), nullable=False)
    changed_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class Rule(Base, _Base):
    __tablename__ = "rules"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    rule_type: Mapped[str] = mapped_column(String(50), nullable=False)
    value: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    __table_args__ = (UniqueConstraint("user_id", "rule_type", name="uq_user_rule"),)


class Blocklist(Base):
    __tablename__ = "blocklists"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    value: Mapped[str] = mapped_column(String(300), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    __table_args__ = (UniqueConstraint("user_id", "kind", "value", name="uq_blocklist"),
                      CheckConstraint("kind IN ('company','keyword')"),)


class SalaryInsight(Base):
    __tablename__ = "salary_insights"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    role: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    location: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    # ISO 4217 currency of the cohort's listings. No default: the
    # salary service stores the cohort's own currency (or the viewing
    # user's currency when the cohort is empty).
    salary_currency: Mapped[str] = mapped_column(String(3), nullable=False)
    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    salary_median: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    salary_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    pay_period: Mapped[str | None] = mapped_column(String(10), nullable=True)
    sample_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class FollowUp(Base, _Base):
    __tablename__ = "follow_ups"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    application_id: Mapped[str] = mapped_column(String(36), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True)
    subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (CheckConstraint("status IN ('draft','approved','sent','cancelled')"),)


class Offer(Base, _Base):
    __tablename__ = "offers"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    application_id: Mapped[str] = mapped_column(String(36), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True)
    # ISO 4217 currency of the offer, as entered by the user. NULL
    # until the user records the offer's pay: an offer row is created
    # salary-less when an offer email is confirmed, and the salary is
    # filled in afterwards. Never defaulted to any one currency.
    salary_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    salary_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    pay_period: Mapped[str | None] = mapped_column(String(10), nullable=True)
    leave_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    remote: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    growth_notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class SavedSearch(Base, _Base):
    __tablename__ = "saved_searches"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    query: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    digest_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_digest_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_saved_search"),)


class CalendarEvent(Base, _Base):
    __tablename__ = "calendar_events"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    interview_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("interviews.id"), nullable=True)
    provider: Mapped[str] = mapped_column(String(50), nullable=False, default="google-calendar")
    external_event_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Interview-invite flow (spec §16.8, services/calendar.py): where
    # the event is, what it is about, when to remind, and whether the
    # invite could be turned into an event at all. ``source_gmail_id``
    # is the dedupe key — one Gmail invite creates at most one row.
    # ``status``: "created" (a real event, remote or local), "unparsed"
    # (the invite had no usable date/time — see parse_note, never an
    # invented time), "failed" (a connected calendar refused the
    # create — retryable via POST /api/v1/calendar/from-email/{id}).
    location: Mapped[str | None] = mapped_column(String(300), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    reminder_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="created")
    parse_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_gmail_id: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)


class VoiceSession(Base):
    __tablename__ = "voice_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    application_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("applications.id"), nullable=True)
    transcript: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    feedback: Mapped[str | None] = mapped_column(Text, nullable=True)
    audio_retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    __table_args__ = (CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)"),)


class ConfigEntry(Base, _Base):
    __tablename__ = "config"
    user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    plugin_id: Mapped[str] = mapped_column(String(100), nullable=False)
    key: Mapped[str] = mapped_column(String(200), nullable=False)
    value: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by: Mapped[str] = mapped_column(String(100), nullable=False, default="system")
    __table_args__ = (UniqueConstraint("user_id", "plugin_id", "key", name="uq_config"),)


class RevokedRefreshToken(Base):
    """Persistent refresh-token revocation (replaces the old in-memory
    ``REVOKED_REFRESH_TOKENS`` set, which a restart forgot).

    Only the SHA-256 hash of the token is stored — never the token
    itself — plus the JWT id (jti) when the token decodes, so a revoked
    token stays revoked across restarts. Rows are keyed by token hash;
    expired rows may be purged by retention (their tokens are dead
    anyway once past ``expires_at``)."""
    __tablename__ = "revoked_refresh_tokens"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    jti: Mapped[str | None] = mapped_column(String(36), nullable=True, unique=True, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class QaMemory(Base, _Base):
    __tablename__ = "qa_memories"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    question_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    answer_text: Mapped[str] = mapped_column(Text, nullable=False)
    field_category: Mapped[str] = mapped_column(
        String(64), nullable=False, default="general", server_default="general"
    )
    source: Mapped[str] = mapped_column(
        String(20), nullable=False, default="user", server_default="user"
    )
    confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1.0"
    )
    use_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    __table_args__ = (
        UniqueConstraint("user_id", "profile_id", "question_hash", name="uq_qa_memories_scope"),
        CheckConstraint(
            "source IN ('user','chat','takeover','profile')",
            name="ck_qa_memories_source",
        ),
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_qa_memories_confidence",
        ),
        CheckConstraint("use_count >= 0", name="ck_qa_memories_use_count"),
    )


class AgentPlaybook(Base, _Base):
    __tablename__ = "agent_playbooks"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    ats_family: Mapped[str] = mapped_column(String(64), nullable=False)
    domain_pattern: Mapped[str] = mapped_column(
        String(255), nullable=False, default="*", server_default="*"
    )
    rule_key: Mapped[str] = mapped_column(String(120), nullable=False)
    rule_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    wins: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_outcome: Mapped[str | None] = mapped_column(String(40), nullable=True)
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "profile_id",
            "ats_family",
            "rule_key",
            name="uq_agent_playbooks_scope",
        ),
        CheckConstraint("wins >= 0", name="ck_agent_playbooks_wins"),
        CheckConstraint("failures >= 0", name="ck_agent_playbooks_failures"),
    )


class ApplicationBatch(Base, _Base):
    """One bounded search-to-apply run over at most ``max_items`` jobs."""

    __tablename__ = "application_batches"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    profile_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True
    )
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="review")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    consent_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    max_items: Mapped[int] = mapped_column(Integer, nullable=False)
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ready_to_submit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    applied: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    waiting_for_user: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expired: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    submission_unknown: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    __table_args__ = (
        Index("ix_application_batches_user_status", "user_id", "status"),
        Index(
            "uq_application_batches_user_idempotency",
            "user_id",
            "idempotency_key",
            unique=True,
        ),
        CheckConstraint(
            "status IN ('queued','running','paused','completed','cancelled','failed')",
            name="ck_application_batches_status",
        ),
        CheckConstraint("mode IN ('review','hybrid','auto')", name="ck_application_batches_mode"),
    )


class ApplicationBatchItem(Base, _Base):
    __tablename__ = "application_batch_items"
    batch_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("application_batches.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("jobs.id"), nullable=False)
    application_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("applications.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (Index("ix_application_batch_items_batch_id", "batch_id"),)


class NetworkingContact(Base, _Base):
    __tablename__ = "networking_contacts"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("applications.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str | None] = mapped_column(String(200), nullable=True)
    company: Mapped[str | None] = mapped_column(String(300), nullable=True)
    linkedin_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    tags: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    outreach_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="not-contacted"
    )
    __table_args__ = (
        Index("ix_networking_contacts_user_id", "user_id"),
        CheckConstraint(
            "outreach_status IN ('not-contacted','drafted','sent','replied','meeting','closed')",
            name="ck_networking_contacts_outreach_status",
        ),
    )


class RejectionLearningEvent(Base, _Base):
    """A rejection whose reason becomes a candidate application rule."""

    __tablename__ = "rejection_learning_events"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    profile_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True
    )
    application_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("applications.id", ondelete="SET NULL"), nullable=True
    )
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    reason_category: Mapped[str] = mapped_column(String(20), nullable=False)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    suggested_rule: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    __table_args__ = (
        Index("ix_rejection_learning_events_user_id", "user_id"),
        CheckConstraint(
            "reason_category IN ('salary','location','seniority','tech_stack','other')",
            name="ck_rejection_learning_events_reason_category",
        ),
        CheckConstraint(
            "status IN ('pending','accepted','dismissed')",
            name="ck_rejection_learning_events_status",
        ),
    )


class EmailAccount(Base, _Base):
    """Connected secondary/primary email account for reply polling."""

    __tablename__ = "email_accounts"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    email_address: Mapped[str] = mapped_column(String(320), nullable=False)
    imap_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    imap_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    use_ssl: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    mailbox: Mapped[str] = mapped_column(
        String(120), nullable=False, default="INBOX", server_default="INBOX"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="connected", server_default="connected"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    watermark: Mapped[str | None] = mapped_column(String(255), nullable=True)
    vault_secret_key: Mapped[str] = mapped_column(String(200), nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "provider",
            "email_address",
            name="uq_email_accounts_user_provider_email",
        ),
        CheckConstraint(
            "provider IN ('gmail','outlook','imap')",
            name="ck_email_accounts_provider",
        ),
        CheckConstraint(
            "status IN ('connected','reconnect_required','disconnected','error')",
            name="ck_email_accounts_status",
        ),
        CheckConstraint(
            "imap_port IS NULL OR (imap_port >= 1 AND imap_port <= 65535)",
            name="ck_email_accounts_imap_port",
        ),
    )


class AgentInputRequest(Base, _Base):
    """Batched mid-apply screening Q&A request parked for user answers."""

    __tablename__ = "agent_input_requests"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    run_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    application_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("applications.id", ondelete="SET NULL"), nullable=True, index=True
    )
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    job_title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    ats_family: Mapped[str | None] = mapped_column(String(64), nullable=True)
    questions: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    answers: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    channel_notified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        Index("ix_agent_input_requests_user_status", "user_id", "status"),
        CheckConstraint(
            "status IN ('pending','answered','cancelled','expired')",
            name="ck_agent_input_requests_status",
        ),
    )


class AutomationRule(Base, _Base):
    """Deterministic server-side automation rules for job filtering and auto-apply."""

    __tablename__ = "automation_rules"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    rule_type: Mapped[str] = mapped_column(String(40), nullable=False)
    value: Mapped[str] = mapped_column(String(500), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    __table_args__ = (
        CheckConstraint(
            "rule_type IN ('block_company','block_keyword','require_keyword','min_salary','auto_approve_company')",
            name="ck_automation_rules_rule_type",
        ),
    )


class FollowUpTemplate(Base, _Base):
    """Reusable per-user follow-up email templates."""

    __tablename__ = "follow_up_templates"
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")


class ChannelCard(Base):
    """Persistent approval card nonces and short codes for remote channels."""

    __tablename__ = "channel_cards"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    nonce_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    short_code: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    application_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("applications.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class ChannelCursor(Base):
    """Persistent per-user polling offset/cursor for remote channel adapters."""

    __tablename__ = "channel_cursors"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    cursor_value: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )
    __table_args__ = (
        UniqueConstraint("user_id", "channel", name="uq_channel_cursors_user_channel"),
    )


class FollowUpSchedule(Base):
    """Application follow-up cadence schedule (steps 1, 2, 3)."""

    __tablename__ = "follow_up_schedule"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    application_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    __table_args__ = (
        Index("ix_follow_up_schedule_user_status_due", "user_id", "status", "due_at"),
        CheckConstraint("step IN (1, 2, 3)", name="ck_follow_up_schedule_step"),
        CheckConstraint(
            "status IN ('pending','done','snoozed','skipped')",
            name="ck_follow_up_schedule_status",
        ),
    )


class TailoringRun(Base):
    """Immutable record of a resume or cover-letter tailoring run."""

    __tablename__ = "tailoring_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="queued", server_default="queued"
    )
    source_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    judge_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    ats_before: Mapped[float | None] = mapped_column(Float, nullable=True)
    ats_after: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    __table_args__ = (
        CheckConstraint(
            "kind IN ('resume','cover_letter')",
            name="ck_tailoring_runs_kind",
        ),
        CheckConstraint(
            "status IN ('queued','running','validating','ready','failed','cancelled')",
            name="ck_tailoring_runs_status",
        ),
    )


class TailoringArtifact(Base):
    """Versioned immutable artifact snapshot produced by a tailoring run."""

    __tablename__ = "tailoring_artifacts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tailoring_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    content_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    __table_args__ = (
        UniqueConstraint(
            "run_id", "version", "kind", name="uq_tailoring_artifacts_run_version_kind"
        ),
        CheckConstraint(
            "kind IN ('resume','cover_letter')",
            name="ck_tailoring_artifacts_kind",
        ),
    )


class ContactActivity(Base):
    """Activity log entry attached to a CRM networking contact."""

    __tablename__ = "contact_activity"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    contact_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("networking_contacts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    details_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class ContactProposal(Base):
    """Email-extracted candidate contact awaiting user confirmation or dismissal."""

    __tablename__ = "contact_proposals"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(_id()))
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    email_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("emails.id", ondelete="SET NULL"), nullable=True
    )
    application_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("applications.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    company: Mapped[str | None] = mapped_column(String(255), nullable=True)
    role: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','confirmed','dismissed')",
            name="ck_contact_proposals_status",
        ),
    )
