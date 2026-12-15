"""DB row -> OpenAPI-shaped dicts."""
from __future__ import annotations

from typing import Any

from .models.models import Application, Job, JobSkill, Resume, Skill
from .schemas import (
    ApplicationNoteOut,
    ApplicationOut,
    ApplyStrategyOut,
    JobOut,
    MatchBreakdownOut,
    SalaryOut,
)


def application_to_out(app: Application, db) -> ApplicationOut:
    """Application row -> API shape (moved here from routers/applications
    2026-12-01, plugin-architecture work, spec §17: the settings router
    needs this serializer for GET /api/v1/state, and importing it from
    the applications *router* was a direct cross-plugin dependency
    (settings plugin -> applications plugin). Serializers are core,
    shared code — every router may import from here)."""
    job = db.query(Job).filter(Job.id == app.job_id).first()
    resume_label = None
    if app.resume_id:
        resume = db.query(Resume).filter(Resume.id == app.resume_id).first()
        if resume:
            resume_label = f"{'Master' if resume.kind == 'master' else 'Tailored'} resume (v{resume.version})"
    screenshot_key = getattr(app, "confirmation_screenshot_key", None)
    screenshot_url = (
        f"/api/v1/applications/{app.id}/confirmation-screenshot" if screenshot_key else None
    )
    deleted_at = getattr(app, "deleted_at", None)
    raw_notes = getattr(app, "notes_json", None) or []
    notes_out: list[ApplicationNoteOut] = []
    if isinstance(raw_notes, list):
        for item in raw_notes:
            if isinstance(item, dict):
                notes_out.append(
                    ApplicationNoteOut(
                        id=str(item.get("id") or ""),
                        text=str(item.get("text") or "")[:2000],
                        createdAt=str(item.get("createdAt") or ""),
                    )
                )
    raw_tags = getattr(app, "tags_json", None) or []
    tags_out = (
        [str(t) for t in raw_tags if isinstance(t, str) and t.strip()]
        if isinstance(raw_tags, list)
        else []
    )
    return ApplicationOut(
        id=app.id,
        userId=app.user_id,
        profileId=app.profile_id,
        jobId=app.job_id,
        job=job_to_out(job, db) if job else None,
        status=app.status,
        mode=app.mode,
        resumeId=app.resume_id,
        resumeLabel=resume_label,
        coverLetterId=app.cover_letter_id,
        autoAppliedDate=str(app.auto_applied_date) if app.auto_applied_date else None,
        appliedAt=app.applied_at,
        submissionReceipt=getattr(app, "submission_receipt_json", None),
        confirmationScreenshotKey=screenshot_key,
        confirmationScreenshotUrl=screenshot_url,
        deletedAt=deleted_at.isoformat() if deleted_at is not None else None,
        notes=notes_out,
        tags=tags_out,
        createdAt=app.created_at,
        updatedAt=app.updated_at,
    )


def job_to_out(
    job: Job,
    db=None,
    match_score=None,
    match_reasons=None,
    *,
    required_skills: list[str] | None = None,
    match_breakdown: dict[str, int | None] | MatchBreakdownOut | None = None,
    language: str | None = None,
    scam_signals: list[str] | None = None,
    scam_score: int | None = None,
    quality_status: str | None = None,
    strategy: dict[str, Any] | ApplyStrategyOut | None = None,
    saved: bool = False,
) -> JobOut:
    if required_skills is not None:
        required = list(required_skills)
    elif db is not None:
        rows = (db.query(Skill.name).join(JobSkill, JobSkill.skill_id == Skill.id)
                .filter(JobSkill.job_id == job.id).all())
        required = [r[0] for r in rows]
    else:
        required = []
    if isinstance(match_breakdown, MatchBreakdownOut):
        breakdown_out: MatchBreakdownOut | None = match_breakdown
    elif isinstance(match_breakdown, dict):
        breakdown_out = MatchBreakdownOut(**match_breakdown)
    else:
        breakdown_out = None
    if isinstance(strategy, ApplyStrategyOut):
        strategy_out: ApplyStrategyOut | None = strategy
    elif isinstance(strategy, dict):
        strategy_out = ApplyStrategyOut(**strategy)
    else:
        strategy_out = None
    resolved_language = language if language is not None else getattr(job, "language", None)
    resolved_signals = list(scam_signals if scam_signals is not None else (job.scam_signals or []))
    resolved_scam_score = scam_score if scam_score is not None else job.scam_score
    resolved_quality_status = (
        quality_status if quality_status is not None else getattr(job, "quality_status", None)
    )
    salary = SalaryOut(currency=job.salary_currency,
                       min=float(job.salary_min) if job.salary_min is not None else None,
                       max=float(job.salary_max) if job.salary_max is not None else None,
                       payPeriod=job.pay_period,
                       disclosed=bool(job.salary_disclosed))
    return JobOut(id=job.id, source=job.source, externalId=job.external_id,
                  contentHash=job.content_hash, title=job.title, company=job.company,
                  location=job.location, remote=bool(job.remote), jobType=job.job_type,
                  salary=salary, description=job.description or "",
                  requiredSkills=required, matchScore=match_score,
                  matchBreakdown=breakdown_out,
                  matchReasons=match_reasons or [], scamSignals=resolved_signals,
                  scamScore=resolved_scam_score, scamOverride=bool(job.scam_override),
                  saved=bool(saved),
                  duplicateOfJobId=job.duplicate_of_job_id,
                  language=resolved_language,
                  qualityStatus=resolved_quality_status,
                  strategy=strategy_out,
                  expiresAt=getattr(job, "expires_at", None),
                  postedAt=job.posted_at,
                  fetchedAt=job.fetched_at,
                  createdAt=job.created_at, updatedAt=job.updated_at)
