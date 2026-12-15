"""Dashboard plugin router: landing overview stats + /api/v1/state.

Moved from routers/settings.py (design §2.1 V1): the settings router
hosted the dashboard plugin's API routes; they live here now.
``_settings_out`` is copied from the settings plugin (it serialises the
core Settings row for the /api/v1/state payload) so the dashboard
plugin does not import another plugin's router module.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ...core.database import get_db
from ...core.profiles import get_account_timezone, get_active_profile
from ...core.security import get_current_user, get_user_settings
from ...models.models import (
    Application,
    ApplicationBatch,
    ConfigEntry,
    Job,
    SavedSearch,
    Settings,
)
from ...schemas import (
    ActiveBatchOut,
    DashboardStats,
    FunnelOut,
    FunnelStageOut,
    SettingsOut,
    SourceEffectivenessOut,
)
from ...serializers import application_to_out as _app_out
from ...serializers import job_to_out

router = APIRouter(tags=["Dashboard"])


def _settings_out(s: Settings, db=None) -> SettingsOut:
    # The blocklist lives on the user's active Profile; surface it here
    # so Settings GET/PATCH round-trips it. Timezone is account-wide.
    profile = get_active_profile(db, s.user_id) if db is not None else None
    tz = get_account_timezone(db, s.user_id) if db is not None else None
    return SettingsOut(mode=s.mode, autoCapPerDay=s.auto_cap_per_day, autoAppliedToday=s.auto_applied_today,
                       autoStopped=bool(s.auto_stopped), minMatch=s.min_match,
                       timezone=tz,
                       salaryMin=float(s.salary_min) if s.salary_min is not None else None,
                       salaryMustBeDisclosed=bool(s.salary_must_be_disclosed),
                       allowAutoApplyUndisclosedSalary=bool(s.allow_auto_apply_undisclosed_salary),
                       locations=list(s.locations or []), jobTypes=list(s.job_types or []),
                       notificationPreferences=dict(s.notification_preferences or {}),
                       blocklistedCompanies=list(profile.blocklisted_companies or []) if profile else [],
                       blocklistedKeywords=list(profile.blocklisted_keywords or []) if profile else [],
                       activeProfileId=profile.id if profile else None,
                       activeProfileName=profile.name if profile else None,
                       roles=list(profile.roles or []) if profile else [],
                       industries=list(profile.industries or []) if profile else [],
                       remotePreference=profile.remote_preference if profile else None)


# Honest dashboard counts (QA milestone fix): status alone must never
# imply a send or a reply. Interviews count the applications the user
# actually sent that are now at interview stage; the Dashboard hint
# never claims "Scheduled" — that wording lives only where a real
# interview date exists.
_RESPONSE_STATUSES = ("acknowledged", "shortlisted", "interview", "offer", "rejected")


def _dashboard_counts(db, user_id: str) -> dict:
    """Sent / responded / interviews for one user.

    - sent: only applications actually submitted — ``applied_at`` set by
      ``submit_application`` (the single submit path). A prepared app
      manually moved to Interview (or any later status) without being
      submitted is still unsent.
    - responded: only a SENT application in a response status. An
      unsent application in such a status is not a reply.
    - interviews: only a SENT application whose status is "interview".
      An unsent application moved to Interview is not an interview,
      and the count never claims a scheduled date (see the Dashboard
      hint, which says "At interview stage", never "Scheduled").
    """
    sent = db.query(Application).filter(
        Application.user_id == user_id,
        Application.deleted_at.is_(None),
        Application.applied_at.is_not(None),
    ).count()
    responded = db.query(Application).filter(
        Application.user_id == user_id,
        Application.deleted_at.is_(None),
        Application.applied_at.is_not(None),
        Application.status.in_(_RESPONSE_STATUSES),
    ).count()
    interviews = db.query(Application).filter(
        Application.user_id == user_id,
        Application.deleted_at.is_(None),
        Application.applied_at.is_not(None),
        Application.status == "interview",
    ).count()
    return {"sent": sent, "responded": responded, "interviews": interviews}


@router.get("/api/v1/state")
def get_state(db: Session = Depends(get_db), user=Depends(get_current_user)):
    s = get_user_settings(db, uuid.UUID(user.id))
    jobs = db.query(Job).filter(Job.is_active.is_(True)).order_by(Job.created_at.desc()).limit(20).all()
    apps = (
        db.query(Application)
        .filter(Application.user_id == user.id, Application.deleted_at.is_(None))
        .order_by(Application.created_at.desc())
        .limit(20)
        .all()
    )
    total = (
        db.query(Application)
        .filter(Application.user_id == user.id, Application.deleted_at.is_(None))
        .count()
    )
    counts = _dashboard_counts(db, user.id)
    rate = (counts["responded"] / counts["sent"] * 100) if counts["sent"] else 0.0
    return {"user": {"id": user.id, "email": user.email, "name": user.name, "createdAt": user.created_at},
            "settings": _settings_out(s, db).model_dump(),
            "stats": {"totalApplied": counts["sent"], "totalPrepared": total - counts["sent"],
                      "interviews": counts["interviews"], "responseRate": rate, "byWeek": [], "byMonth": []},
            "jobs": [job_to_out(j, db).model_dump(mode="json") for j in jobs],
            "applications": [_app_out(a, db).model_dump(mode="json") for a in apps]}


@router.get("/api/v1/dashboard/stats", response_model=DashboardStats)
def dashboard_stats(db: Session = Depends(get_db), user=Depends(get_current_user)):
    # Only applications the user actually SENT count as applied:
    # draft / pending-approval / ready-to-submit are prepared, not sent
    # — and a prepared application moved to a later status without
    # being submitted still counts as prepared, never as sent.
    # Prepared is every unsent application (applied_at not set), so
    # totalApplied + totalPrepared always equals the application
    # count — the same definition /api/v1/state uses (total - sent).
    counts = _dashboard_counts(db, user.id)
    sent = counts["sent"]
    prepared = db.query(Application).filter(
        Application.user_id == user.id,
        Application.deleted_at.is_(None),
        Application.applied_at.is_(None),
    ).count()
    interviews = counts["interviews"]
    responded = counts["responded"]
    # Percentage (0-100) of SENT applications that received any reply.
    rate = (responded / sent * 100) if sent else 0.0
    saved_jobs = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == "jobs",
        ConfigEntry.key.like("saved:%")).count()
    saved_searches = db.query(SavedSearch).filter(SavedSearch.user_id == user.id).count()
    return DashboardStats(totalApplied=sent, totalPrepared=prepared, savedJobs=saved_jobs,
                          savedSearches=saved_searches, interviews=interviews,
                          responseRate=rate, byWeek=[], byMonth=[])


# Conversion funnel + source effectiveness (Section 4.2). Both are built
# from SENT applications only, and the funnel is cumulative: an
# application at interview stage has necessarily passed shortlisted, so
# each stage counts everything at or beyond it. That keeps the four bars
# monotonically non-increasing — a funnel that widens would be a lie.
_FUNNEL_STAGES = (
    # Every status a sent application can hold, so the first bar counts
    # exactly the funnel's own denominator. Omitting a terminal status
    # (withdrawn, expired, submission-unknown, waiting-for-user) would
    # let "Applied" fall below the sent total and, at the extreme, make
    # the card claim nothing was ever sent.
    ("Applied", ("applied", "acknowledged", "shortlisted", "interview", "offer",
                 "rejected", "withdrawn", "no-response", "expired",
                 "submission-unknown", "waiting-for-user")),
    ("Shortlisted", ("shortlisted", "interview", "offer")),
    ("Interview", ("interview", "offer")),
    ("Offer", ("offer",)),
)
# A source "responded" when the employer said anything at all.
# ``no-response`` is excluded on purpose: it means nobody ever replied, so
# counting it would report a silent source as a 100% response rate.
_SOURCE_RESPONSE_STATUSES = ("acknowledged", "shortlisted", "interview", "offer",
                             "rejected")
_SOURCE_INTERVIEW_STATUSES = ("interview", "offer")
_ACTIVE_BATCH_STATUSES = ("queued", "running", "paused")


def _active_batch(db, user_id: str) -> ActiveBatchOut | None:
    batch = (
        db.query(ApplicationBatch)
        .filter(ApplicationBatch.user_id == user_id,
                ApplicationBatch.status.in_(_ACTIVE_BATCH_STATUSES))
        .order_by(ApplicationBatch.created_at.desc(), ApplicationBatch.id.desc())
        .first()
    )
    if batch is None:
        return None
    return ActiveBatchOut(id=batch.id, mode=batch.mode, status=batch.status, counts={
        "total": batch.total,
        "completed": batch.completed,
        "applied": batch.applied,
        "readyToSubmit": batch.ready_to_submit,
        "waitingForUser": batch.waiting_for_user,
        "failed": batch.failed,
    })


@router.get("/api/v1/dashboard/funnel", response_model=FunnelOut)
def dashboard_funnel(db: Session = Depends(get_db), user=Depends(get_current_user)):
    sent = db.query(Application).filter(
        Application.user_id == user.id,
        Application.deleted_at.is_(None),
        Application.applied_at.is_not(None),
    )
    applied = sent.count()

    funnel = []
    for stage, statuses in _FUNNEL_STAGES:
        count = sent.filter(Application.status.in_(statuses)).count()
        funnel.append(FunnelStageOut(stage=stage, count=count,
                                     rate=(count / applied * 100) if applied else 0.0))

    rows = (
        db.query(Job.source, Application.status)
        .join(Job, Job.id == Application.job_id)
        .filter(
            Application.user_id == user.id,
            Application.deleted_at.is_(None),
            Application.applied_at.is_not(None),
        )
        .all()
    )
    by_source: dict[str, dict[str, int]] = {}
    for source, status in rows:
        key = (source or "unknown").strip() or "unknown"
        bucket = by_source.setdefault(key, {"applied": 0, "responded": 0, "interviews": 0})
        bucket["applied"] += 1
        if status in _SOURCE_RESPONSE_STATUSES:
            bucket["responded"] += 1
        if status in _SOURCE_INTERVIEW_STATUSES:
            bucket["interviews"] += 1
    sources = [
        SourceEffectivenessOut(
            source=name, applied=b["applied"], responded=b["responded"],
            interviews=b["interviews"],
            responseRate=(b["responded"] / b["applied"] * 100) if b["applied"] else 0.0,
        )
        for name, b in sorted(by_source.items(), key=lambda kv: (-kv[1]["applied"], kv[0]))
    ]

    return FunnelOut(funnel=funnel, sources=sources, activeBatch=_active_batch(db, user.id))
