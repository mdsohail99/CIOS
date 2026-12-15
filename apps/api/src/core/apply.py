"""Server-side apply preparation (docs/data/data-flow.md §4) + verified
browser submission (ADR-028, amending ADR-026).

``apply_to_job`` prepares and records the application without prematurely
setting ``status="applied"``:
- Auto/Hybrid rule-matching prepares land in ``ready-to-submit``
  (``applied_at=None``, daily cap consumed at prepare time) ready for
  verified browser submission.
- Review mode and rule mismatches land in ``pending-approval``.

``submit_application`` remains the ONLY code path that sets
``status="applied"`` and ``applied_at``:
- ``submitted_by="agent"`` requires a verified employer acceptance
  receipt (``confirmed is True`` and ``verified is not False``),
  refuses ``submission-unknown`` (409), and records optional receipt JSON
  + confirmation screenshot key.
- ``submitted_by="user"`` allows the user pressing Submit himself from
  ``ready-to-submit``, ``pending-approval``, ``waiting-for-user``, or
  ``submission-unknown``.

``record_browser_outcome`` records non-applied browser outcomes
(``expired`` with daily cap refund, ``submission-unknown`` preventing
auto-retry, ``waiting-for-user`` for CAPTCHA/MFA, or ``ready-to-submit``).
"""
from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..models.models import (
    Application,
    ApplicationEvent,
    CoverLetter,
    Job,
    JobSkill,
    Profile,
    Resume,
    Settings,
    Skill,
    User,
)
from ..services.matching import match_score as _match_score
from ..services.matching import resolve_job_required_skills
from .audit import write_audit
from .event_bus import publish
from .profiles import get_account_timezone, get_active_master_resume, get_active_profile
from .rules_engine import PassStage, RuleEvaluation, evaluate_rules, load_user_rules

# Cap-day timezone: the prepared-applications cap counts a calendar day
# in the USER's timezone (Profile.timezone). When the user has not set
# one, the day is UTC. No location's timezone is hardcoded here —
# location is a user input, nothing more.
CAP_TZ = UTC


def resolve_timezone(tz_name: str | None) -> ZoneInfo | timezone:
    """IANA timezone for a stored name; UTC when unset. Raises
    ValueError for an unknown name (callers turn it into a 422)."""
    if not tz_name:
        return UTC
    try:
        return ZoneInfo(str(tz_name))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown timezone: {tz_name}") from exc


def cap_today(tz: ZoneInfo | timezone | str | None = None) -> date:
    """Today's date in the cap-day timezone (the user's timezone when
    given, UTC otherwise — see CAP_TZ)."""
    return datetime.now(resolve_timezone(tz) if isinstance(tz, str) else (tz or UTC)).date()


def cap_timezone_for_user(db: Session, user_id: str) -> ZoneInfo | timezone:
    """The timezone the cap day is counted in for this user: their
    account timezone when set and valid, UTC otherwise. An invalid
    stored value never crashes a prepare — it falls back to UTC."""
    try:
        return resolve_timezone(get_account_timezone(db, str(user_id)))
    except ValueError:
        return UTC


def cap_today_for_user(db: Session, user_id: str) -> date:
    """Today's date in this user's cap-day timezone."""
    return datetime.now(cap_timezone_for_user(db, user_id)).date()


def _latest_master_resume(db: Session, user_id: str, profile_id: str | None = None) -> Resume | None:
    return get_active_master_resume(db, str(user_id), profile_id=profile_id)


def _latest_cover_letter(db: Session, user_id: str, job_id: str | None = None) -> CoverLetter | None:
    """Job-tailored cover first (user-selected version wins), else latest master cover."""
    q = db.query(CoverLetter).filter(CoverLetter.user_id == user_id)
    if job_id:
        selected = (
            q.filter(CoverLetter.job_id == job_id, CoverLetter.selected.is_(True))
            .order_by(CoverLetter.created_at.desc())
            .first()
        )
        if selected:
            return selected
        job_cover = (
            q.filter(CoverLetter.job_id == job_id)
            .order_by(CoverLetter.created_at.desc())
            .first()
        )
        if job_cover:
            return job_cover
    return (
        q.filter(CoverLetter.kind == "master")
        .order_by(CoverLetter.created_at.desc())
        .first()
    )


def _selected_tailored_resume(db: Session, user_id: str, job_id: str | None) -> Resume | None:
    """Return the user-selected tailored resume for this job, if any."""
    if not job_id:
        return None
    return (
        db.query(Resume)
        .filter(
            Resume.user_id == user_id,
            Resume.kind == "tailored",
            Resume.job_id == job_id,
            Resume.selected.is_(True),
        )
        .order_by(Resume.created_at.desc())
        .first()
    )


# Browser navigation / apply — NO ORIGIN RESTRICTION (owner decision
# 2026-12-01): the owner said "It can all. There is no restrictions" —
# the agent browser may navigate to ANY job/employer site (LinkedIn,
# Greenhouse, any other source a job links to), and Hybrid/Auto may
# prepare an application for a job from any source. There is no source
# allowlist in this module (the former ALLOWED_AUTO_SOURCES set —
# seek/indeed/jora/adzuna — was removed by that decision) and no
# browser-worker origin allowlist (services/browser-worker/src/worker.py).
# This covers navigation/apply only — job-search source rules are
# unchanged: Seek/Indeed/Jora stay terms-prohibited to crawl and
# LinkedIn discovery stays guest-endpoints-only (docs/scraping/sources.md).
# Canonical status for a prepared application awaiting the user's own submit.
READY_TO_SUBMIT = "ready-to-submit"
READY_MESSAGE = "Ready to submit — press Submit to send"

# Strict status FSM covering every status in ck_applications_status (ported from V2 core/lifecycle.py).
VALID_STATUS_TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset(
        {"pending-approval", READY_TO_SUBMIT, "waiting-for-user", "submission-unknown", "expired", "withdrawn"}
    ),
    "pending-approval": frozenset(
        {"draft", READY_TO_SUBMIT, "waiting-for-user", "submission-unknown", "applied", "expired", "withdrawn", "rejected"}
    ),
    READY_TO_SUBMIT: frozenset(
        {"pending-approval", "waiting-for-user", "submission-unknown", "applied", "expired", "withdrawn", "rejected"}
    ),
    "waiting-for-user": frozenset(
        {"pending-approval", READY_TO_SUBMIT, "submission-unknown", "applied", "expired", "withdrawn"}
    ),
    "submission-unknown": frozenset(
        {"waiting-for-user", READY_TO_SUBMIT, "applied", "expired", "withdrawn", "rejected"}
    ),
    "applied": frozenset(
        {"acknowledged", "shortlisted", "interview", "offer", "rejected", "withdrawn", "no-response"}
    ),
    "acknowledged": frozenset(
        {"shortlisted", "interview", "offer", "rejected", "withdrawn", "no-response"}
    ),
    "shortlisted": frozenset(
        {"interview", "offer", "rejected", "withdrawn", "no-response"}
    ),
    "interview": frozenset(
        {"shortlisted", "offer", "rejected", "withdrawn", "no-response"}
    ),
    "no-response": frozenset(
        {"acknowledged", "shortlisted", "interview", "offer", "rejected", "withdrawn"}
    ),
    "offer": frozenset({"rejected", "withdrawn"}),
    "rejected": frozenset(),
    "withdrawn": frozenset(),
    "expired": frozenset(),
}


def validate_status_transition(current: str, target: str) -> None:
    """Raise HTTP 409 if transitioning from ``current`` to ``target`` is disallowed.

    Idempotent self-transitions (``current == target``) are allowed.
    """
    if current == target:
        return
    allowed = VALID_STATUS_TRANSITIONS.get(current)
    if allowed is None or target not in allowed:
        raise HTTPException(
            status_code=409,
            detail=f"Invalid application status transition: {current} -> {target}",
        )

_PAY_TO_APPLY_RE = re.compile(
    r"pay (to apply|a fee|for (training|equipment|placement))|upfront (fee|payment)|send money",
    re.IGNORECASE,
)
_EXPIRED_TEXT_MARKERS = (
    "no longer accepting applications",
    "position has been filled",
    "job is closed",
    "application deadline has passed",
    "posting has expired",
    "job has expired",
)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _user_skills(db: Session, user_id: str) -> list[str]:
    master = _latest_master_resume(db, user_id)
    if not master:
        return []
    skills = (master.content or {}).get("skills") or []
    return [str(s) for s in skills] if isinstance(skills, list) else []


def _job_required_skills(db: Session, job_id: str) -> list[str]:
    return [r[0] for r in db.query(Skill.name).join(JobSkill, JobSkill.skill_id == Skill.id)
            .filter(JobSkill.job_id == job_id).all()]


def check_profile_rules(job: Job, settings: Settings, profile: Profile | None,
                        only_disclosed: bool | None = None, salary_floor: float | None = None,
                        min_match: int | None = None, match_score: int | None = None,
                        mode: str | None = None, user_currency: str | None = None,
                        fx_rates=None) -> list[str]:
    """Return list of rule violations (empty = rule-match). Client-supplied
    filters may only narrow: they are AND-ed with the stored rules.

    The salary floor is in the user's currency (``user_currency``):
    when the listing's currency differs, its top salary is converted
    with the real fetched table ``fx_rates`` before comparing — never
    a raw-number comparison across currencies. When the floor cannot
    be verified (no rate table, an unpriceable pair, or a listing
    with no stated currency) the violation is ``salary-floor-
    unverified``: the prepare still happens, but never as a
    rule-matching ready-to-submit — the user reviews it instead.
    Callers that pass neither ``user_currency`` nor ``fx_rates`` keep
    the old raw comparison (same-currency callers need nothing)."""
    violations = []
    must_disclose = bool(settings.salary_must_be_disclosed) or bool(only_disclosed)
    if must_disclose and not job.salary_disclosed:
        violations.append("salary-not-disclosed")
    # Auto/Hybrid never auto-prepare an undisclosed-salary job unless the
    # user explicitly allowed it in Settings (spec §5).
    if mode in ("auto", "hybrid") and not job.salary_disclosed \
            and not settings.allow_auto_apply_undisclosed_salary:
        violations.append("salary-undisclosed-auto-not-allowed")
    floor = float(settings.salary_min) if settings.salary_min is not None else None
    if salary_floor is not None:
        floor = max(float(floor or 0), float(salary_floor))
    if floor is not None and job.salary_disclosed and job.salary_max is not None:
        if user_currency and job.salary_currency != user_currency:
            from .fx import convert

            if job.salary_currency is None or fx_rates is None:
                violations.append("salary-floor-unverified")
            else:
                converted = convert(float(job.salary_max), job.salary_currency,
                                    user_currency, fx_rates)
                if converted is None:
                    violations.append("salary-floor-unverified")
                elif converted < float(floor):
                    violations.append("salary-below-floor")
        elif float(job.salary_max) < float(floor):
            violations.append("salary-below-floor")
    if profile:
        locations = [str(x).lower() for x in (profile.location or [])]
        if (
            locations
            and job.location
            and not any(loc in job.location.lower() for loc in locations)
            and not job.remote
        ):
            violations.append("location-mismatch")
        if profile.job_types and job.job_type and job.job_type not in profile.job_types:
            violations.append("job-type-mismatch")
        if profile.remote_preference == "remote" and not job.remote:
            violations.append("remote-preference-mismatch")
        blocked_companies = {str(x).lower() for x in (profile.blocklisted_companies or [])}
        if job.company.lower() in blocked_companies:
            violations.append("company-blocklisted")
        for kw in (profile.blocklisted_keywords or []):
            if str(kw).lower() in (job.title + " " + (job.description or "")).lower():
                violations.append("keyword-blocklisted")
                break
    if min_match is not None and match_score is not None and match_score < min_match:
        violations.append("match-below-floor")
    if mode in ("auto", "hybrid") and not bool(getattr(job, "scam_override", False)):
        signals = set(job.scam_signals or [])
        now_utc = datetime.now(UTC)
        expires_at = getattr(job, "expires_at", None)
        posted_at = getattr(job, "posted_at", None)
        text_blob = f"{job.title or ''} {job.description or ''}".lower()
        is_expired = (
            "expired-posting" in signals
            or getattr(job, "quality_status", None) == "expired"
            or (isinstance(expires_at, datetime) and _as_utc(expires_at) <= now_utc)
            or (isinstance(posted_at, datetime) and (now_utc - _as_utc(posted_at)).days > 30)
            or any(marker in text_blob for marker in _EXPIRED_TEXT_MARKERS)
        )
        is_pay_to_apply = (
            "pay-to-apply" in signals
            or bool(_PAY_TO_APPLY_RE.search(job.description or ""))
        )
        if is_expired:
            violations.append("quality-expired-posting")
        if is_pay_to_apply:
            violations.append("quality-pay-to-apply")
        if (
            profile
            and bool(getattr(profile, "requires_sponsorship", False))
            and "visa-mismatch" in signals
        ):
            violations.append("visa-mismatch")
    return violations


def _evaluate_user_rules(
    job: Job,
    rules: list[Any],
    *,
    settings: Settings | None,
    pass_stage: PassStage = "detail",
) -> RuleEvaluation:
    has_salary_rule = any(
        getattr(r, "enabled", True) and getattr(r, "rule_type", None) == "min_salary"
        for r in rules
    )
    hours_per_week = int(settings.hours_per_week or 40) if settings is not None else 40
    user_currency: str | None = None
    fx_rates: Any = None
    if has_salary_rule and settings is not None:
        from .user_prefs import effective_currency

        user_currency = effective_currency(settings.currency, settings.locale)
        job_ccy = (getattr(job, "salary_currency", None) or "").strip().upper() or None
        if job_ccy and job_ccy != user_currency:
            from .fx import FxUnavailable, get_rates

            try:
                fx_rates = get_rates(user_currency)
            except FxUnavailable:
                fx_rates = None
    return evaluate_rules(
        job,
        rules,
        pass_stage=pass_stage,
        user_currency=user_currency,
        fx_rates=fx_rates,
        hours_per_week=hours_per_week,
    )


def assert_agent_can_submit(db: Session, user: User, application: Application) -> None:
    """Fail-closed pre-submit guard for agent submission (before clicking Submit)."""
    if application.deleted_at is not None:
        raise HTTPException(
            status_code=409,
            detail="Application is in Trash — restore it first",
        )
    settings = db.query(Settings).filter(Settings.user_id == user.id).first()
    if settings and settings.auto_stopped:
        raise HTTPException(
            status_code=403,
            detail="Auto-apply is stopped",
        )
    job = db.query(Job).filter(Job.id == application.job_id).first()
    if job is not None:
        effective_profile_id = application.profile_id
        if effective_profile_id is None:
            active_profile = get_active_profile(db, str(user.id))
            effective_profile_id = active_profile.id if active_profile else None
        user_rules = load_user_rules(db, str(user.id), profile_id=effective_profile_id)
        if user_rules:
            rule_eval = _evaluate_user_rules(
                job, user_rules, settings=settings, pass_stage="detail"
            )
            if rule_eval.blocked:
                raise HTTPException(
                    status_code=403,
                    detail=f"Blocked by automation rule: {'; '.join(rule_eval.blocked_reasons)}",
                )


def apply_to_job(db: Session, *, user, job: Job, mode: str, resume_id: str | None,
                 cover_letter_id: str | None, idempotency_key: str | None,
                 only_disclosed: bool | None = None, salary_floor: float | None = None,
                 min_match: int | None = None, match_score: int | None = None) -> Application:
    """Prepare (and, when the mode is Auto/Hybrid with a rule-match,
    submit) an application. See module docstring — Review only ever
    prepares; Auto/Hybrid submit rule-matching prepares."""
    if idempotency_key:
        existing = db.query(Application).filter(
            Application.user_id == user.id, Application.idempotency_key == idempotency_key).first()
        if existing:
            return existing
    duplicate = db.query(Application).filter(
        Application.user_id == user.id, Application.job_id == job.id).first()
    if duplicate:
        if duplicate.deleted_at is not None:
            raise HTTPException(
                status_code=409,
                detail="Application for this job is in Trash — restore or permanently delete it before re-applying",
            )
        if duplicate.status == "submission-unknown":
            raise HTTPException(
                status_code=409,
                detail="Application already exists for this job with unconfirmed submission outcome — manual check required",
            )
        raise HTTPException(status_code=409, detail="Application already exists for this job")
    # No source restriction (owner decision 2026-12-01): Hybrid/Auto
    # may prepare a job from any source, like Review mode. The former
    # source allowlist (403 "Source not allowlisted for auto-prepare")
    # was removed by that decision; scraping rules are unchanged.
    settings = db.query(Settings).filter(Settings.user_id == user.id).first()
    if not settings:
        settings = Settings(id=str(uuid.uuid4()), user_id=user.id, mode="review", auto_cap_per_day=10)
        db.add(settings)
        db.flush()
    profile = get_active_profile(db, user.id)

    # Instant stop (spec §4): Hybrid/Auto preparing halts immediately.
    if mode in ("hybrid", "auto") and settings.auto_stopped:
        raise HTTPException(status_code=403, detail="Auto preparing stopped — resume it in Settings to continue")

    # Deterministic user automation rules (Phase 10.1): server-side hard block
    # for Auto/Hybrid applications (never bypassed by prompts).
    # Note: rule_eval.auto_approved reflects auto_approve_company rules and
    # never overrides rule_eval.blocked, check_profile_rules, approved-master,
    # or daily-cap gates.
    if mode in ("hybrid", "auto"):
        user_rules = load_user_rules(db, str(user.id), profile_id=profile.id if profile else None)
        if user_rules:
            rule_eval = _evaluate_user_rules(
                job, user_rules, settings=settings, pass_stage="detail"
            )
            if rule_eval.blocked:
                raise HTTPException(
                    status_code=403,
                    detail=f"Blocked by automation rule: {'; '.join(rule_eval.blocked_reasons)}",
                )

    # Effective minimum match: stored default and caller-supplied floor
    # combine so the caller can only narrow, never widen.
    effective_min_match = max(int(settings.min_match or 0), int(min_match or 0)) or None
    if match_score is None:
        required = resolve_job_required_skills(db, job)
        match_score, _matched, _missing = _match_score(required, _user_skills(db, user.id))
    # FX-aware floor (F3): the floor is in the user's currency, so
    # resolve it — and a live rate table, only when the listing's
    # currency actually differs — before the rule check. No fetch
    # happens when no floor is set or the currencies already match.
    # When the fetch fails, fx_rates stays None and the rule check
    # reports the floor as unverified instead of guessing.
    user_currency = None
    fx_rates = None
    floor_for_check = float(settings.salary_min) if settings.salary_min is not None else None
    if salary_floor is not None:
        floor_for_check = max(float(floor_for_check or 0), float(salary_floor))
    if floor_for_check is not None and job.salary_disclosed and job.salary_max is not None:
        from .user_prefs import effective_currency

        user_currency = effective_currency(settings.currency, settings.locale)
        if job.salary_currency and job.salary_currency != user_currency:
            from .fx import FxUnavailable, get_rates

            try:
                fx_rates = get_rates(user_currency)
            except FxUnavailable:
                fx_rates = None
    violations = check_profile_rules(job, settings, profile, only_disclosed, salary_floor,
                                     effective_min_match, match_score, mode=mode,
                                     user_currency=user_currency, fx_rates=fx_rates)

    # Resolve resume: supplied, else selected tailored for this job, else latest master.
    resume = None
    if resume_id:
        resume = db.query(Resume).filter(Resume.id == resume_id, Resume.user_id == user.id).first()
        if not resume:
            raise HTTPException(status_code=404, detail="Resume not found")
    else:
        resume = _selected_tailored_resume(db, user.id, job.id) or _latest_master_resume(db, user.id)

    cover_letter: CoverLetter | None = None
    if cover_letter_id:
        cl = (
            db.query(CoverLetter)
            .filter(CoverLetter.id == cover_letter_id, CoverLetter.user_id == user.id)
            .first()
        )
        if not cl:
            raise HTTPException(status_code=404, detail="Cover letter not found")
        cover_letter = cl
    else:
        cover_letter = _latest_cover_letter(db, user.id, job.id)

    rule_match = not violations
    # Prepare gate: Review always prepares as pending-approval (user reviews
    # first); Hybrid/Auto prepare as ready-to-submit only on a rule-match,
    # otherwise pending-approval. A ready Auto/Hybrid prepare is then
    # submitted by the agent (see below).
    ready = rule_match and mode in ("hybrid", "auto")
    status = READY_TO_SUBMIT if ready else "pending-approval"

    # Approved-master gate (spec §4): Auto/Hybrid auto-prepare only uses
    # a master resume version the user has approved at least once. A
    # rule-matching prepare with an unapproved (or missing) master is
    # rejected outright — it consumes no cap and creates no application.
    if ready:
        master = resume if (resume and resume.kind == "master") else _latest_master_resume(db, user.id)
        if not master or not master.approved:
            raise HTTPException(status_code=403,
                                detail="Master resume has not been approved yet — approve a master resume version before Auto/Hybrid prepares applications")

    # Prepared-applications cap — same transaction as the insert. Only
    # Hybrid/Auto prepares consume it; Review prepares never do.
    auto_date = None
    if ready:
        # Cap day in the USER's timezone (Profile.timezone, UTC when
        # unset) — never a hardcoded city.
        today = cap_today_for_user(db, user.id)
        # Atomic cap: the guard and the increment are one conditional UPDATE,
        # so two concurrent prepares can never both read the pre-increment
        # value. A lost update here drifts the counter low and authorises
        # extra submissions past the cap on the next run.
        if settings.auto_applied_date != today:
            # Bounded on the stale date, so a runner that already rolled the
            # day over cannot be reset back to 0 by a slower one.
            db.query(Settings).filter(
                Settings.user_id == user.id,
                or_(Settings.auto_applied_date.is_(None),
                    Settings.auto_applied_date != today),
            ).update({"auto_applied_today": 0, "auto_applied_date": today},
                     synchronize_session=False)
        claimed = db.query(Settings).filter(
            Settings.user_id == user.id,
            Settings.auto_applied_today < Settings.auto_cap_per_day,
        ).update({"auto_applied_today": Settings.auto_applied_today + 1,
                  "auto_applied_date": today}, synchronize_session=False)
        if not claimed:
            raise HTTPException(status_code=403, detail="Prepared-applications cap exceeded for today")
        db.refresh(settings)
        auto_date = today

    filled_form = {
        "resume_attached": bool(resume),
        "cover_letter_attached": bool(cover_letter),
        "fields_filled": ["name", "email", "resume", "cover_letter"],
        "submitted": False,  # at prepare time; submit_application records the submission separately
    }
    app = Application(id=str(uuid.uuid4()), user_id=user.id,
                      profile_id=profile.id if profile else None,
                      job_id=job.id, status=status,
                      mode=mode, resume_id=resume.id if resume else None,
                      cover_letter_id=cover_letter.id if cover_letter else None,
                      idempotency_key=idempotency_key,
                      auto_applied_date=auto_date, applied_at=None)
    db.add(app)
    db.flush()
    db.add(ApplicationEvent(id=str(uuid.uuid4()), application_id=app.id, user_id=user.id,
                            event_type="prepared", from_status=None, to_status=status,
                            actor=f"user:{user.id}",
                            details={"mode": mode, "rule_match": rule_match,
                                     "rule_violations": violations,
                                     "filled_form": filled_form,
                                     "message": READY_MESSAGE if ready else "Prepared — awaiting your review"}))
    # Bus event (design §6.2 S1): the activity subscriber writes the
    # application.prepared audit row from this payload (mode / status /
    # prepared_today ride in the payload so the row is byte-identical).
    publish("application.prepared", {"application_id": app.id, "job_id": job.id, "user_id": user.id,
                                     "mode": mode, "status": status,
                                     "prepared_today": settings.auto_applied_today, "db": db})
    db.commit()
    db.refresh(app)
    return app


def _verified_receipt_ok(receipt: dict[str, Any] | None) -> bool:
    return (
        isinstance(receipt, dict)
        and receipt.get("confirmed") is True
        and receipt.get("verified") is not False
    )


def submit_application(
    db: Session,
    *,
    user,
    application: Application,
    submitted_by: str = "user",
    submission_receipt: dict[str, Any] | None = None,
    confirmation_screenshot_key: str | None = None,
) -> Application:
    """THE ONLY code path that sets ``status="applied"`` and ``applied_at`` (ADR-028).

    - ``submitted_by="user"``: allowed from ``ready-to-submit``, ``pending-approval``,
      ``waiting-for-user``, or ``submission-unknown`` after the user confirms.
    - ``submitted_by="agent"``: requires ``mode in ("auto", "hybrid")``,
      ``status == ready-to-submit``, not ``auto_stopped``, refuses
      ``submission-unknown`` (409), and requires a verified employer
      acceptance receipt (``confirmed is True`` and ``verified is not False``;
      422 otherwise).
    """
    if application.deleted_at is not None:
        raise HTTPException(
            status_code=409,
            detail="Application is in Trash — restore it before submitting",
        )
    if application.status == "applied":
        return application  # idempotent: a second tap / replay changes nothing
    if submitted_by == "agent":
        if application.status == "submission-unknown":
            raise HTTPException(
                status_code=409,
                detail="Submission outcome is unconfirmed — manual check required before retrying",
            )
        if application.mode not in ("auto", "hybrid") or application.status != READY_TO_SUBMIT:
            raise HTTPException(
                status_code=403,
                detail="Agent may only submit rule-matching Auto/Hybrid applications",
            )
        assert_agent_can_submit(db, user, application)
        if not _verified_receipt_ok(submission_receipt):
            raise HTTPException(
                status_code=422,
                detail="Agent submission requires a verified employer acceptance receipt",
            )
        actor = "agent:auto-submit"
    elif submitted_by == "user":
        if application.status not in (
            READY_TO_SUBMIT,
            "pending-approval",
            "waiting-for-user",
            "submission-unknown",
        ):
            raise HTTPException(status_code=409, detail="Application is not ready to submit")
        actor = f"user:{user.id}"
    else:
        raise HTTPException(status_code=403, detail="Unknown submitter")

    if submission_receipt is not None:
        application.submission_receipt_json = dict(submission_receipt)
    if confirmation_screenshot_key is not None:
        application.confirmation_screenshot_key = confirmation_screenshot_key

    old = application.status
    application.status = "applied"
    application.applied_at = datetime.now(UTC)
    db.add(
        ApplicationEvent(
            id=str(uuid.uuid4()),
            application_id=application.id,
            user_id=user.id,
            event_type="submitted",
            from_status=old,
            to_status="applied",
            actor=actor,
            details={"submitted_by": submitted_by, "submitted_by_user_id": user.id},
        )
    )
    # Bus event (design §6.2 S2): the activity subscriber writes the
    # application.submitted audit row from this payload.
    publish(
        "application.submitted",
        {
            "application_id": application.id,
            "job_id": application.job_id,
            "user_id": user.id,
            "mode": application.mode,
            "submitted_by": submitted_by,
            "db": db,
        },
    )
    db.commit()
    db.refresh(application)
    return application


_BROWSER_OUTCOMES = ("expired", "submission-unknown", "waiting-for-user", READY_TO_SUBMIT)


def record_browser_outcome(
    db: Session,
    *,
    user,
    application: Application,
    outcome: str,
    submission_receipt: dict[str, Any] | None = None,
    confirmation_screenshot_key: str | None = None,
    reason: str | None = None,
) -> Application:
    """Record a non-applied browser outcome conservatively (ADR-028).

    - ``expired``: refunds the user's daily Auto/Hybrid cap when matching
      ``application.auto_applied_date`` and clears ``auto_applied_date``.
    - ``submission-unknown``: keeps ``applied_at=None`` and locks out
      automatic retries so CIOS never double-applies.
    - ``waiting-for-user``: parks cleanly on CAPTCHA/MFA/manual questions.
    - ``ready-to-submit``: keeps application ready for user/agent submit.
    """
    if application.deleted_at is not None:
        raise HTTPException(
            status_code=409,
            detail="Application is in Trash — restore it before recording a browser outcome",
        )
    if outcome not in _BROWSER_OUTCOMES:
        raise HTTPException(status_code=422, detail=f"Unsupported browser outcome: {outcome}")
    if application.status == "applied":
        return application  # terminal: preserve applied status, applied_at, and daily cap
    validate_status_transition(application.status, outcome)

    if outcome == "expired" and application.auto_applied_date is not None:
        # Atomic refund, mirroring the increment: a read-then-write here would
        # overwrite a concurrent prepare's committed increment with a stale
        # value, drifting the counter LOW and authorising prepares past the cap.
        db.query(Settings).filter(
            Settings.user_id == user.id,
            Settings.auto_applied_date == application.auto_applied_date,
            Settings.auto_applied_today > 0,
        ).update({"auto_applied_today": Settings.auto_applied_today - 1},
                 synchronize_session=False)
        application.auto_applied_date = None

    old = application.status
    application.status = outcome
    if outcome == "submission-unknown":
        application.applied_at = None
    if submission_receipt is not None:
        application.submission_receipt_json = dict(submission_receipt)
    if confirmation_screenshot_key is not None:
        application.confirmation_screenshot_key = confirmation_screenshot_key

    event_details: dict[str, Any] = {"outcome": outcome}
    if reason:
        event_details["reason"] = reason
    db.add(
        ApplicationEvent(
            id=str(uuid.uuid4()),
            application_id=application.id,
            user_id=user.id,
            event_type=outcome,
            from_status=old,
            to_status=outcome,
            actor="agent:browser-worker",
            details=event_details,
        )
    )
    audit_details: dict[str, Any] = {"from": old, "to": outcome}
    if reason:
        audit_details["reason"] = reason
    write_audit(
        db,
        actor="agent:browser-worker",
        action=f"application.{outcome.replace('-', '_')}",
        entity_type="application",
        entity_id=application.id,
        user_id=user.id,
        details=audit_details,
    )
    db.commit()
    db.refresh(application)
    return application
