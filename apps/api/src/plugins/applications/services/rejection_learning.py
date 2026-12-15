"""Rejection learning: a rejection's inferred reason, as a *proposal*.

The whole point of this module is that nothing here mutates the user's
Profile targeting rules except :func:`accept_event`, which the user
invokes explicitly. Recording, listing and dismissing are read-only with
respect to Profile; accepting is the single write path, and it is audited.

``suggested_rule`` is a dict whose keys are Profile column names, e.g.
``{"blocklisted_companies": ["Acme"]}`` or ``{"salary_min": 90000}``.
Unknown keys are ignored rather than raising: a suggestion written by an
older version must never break the page.
"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ....core.audit import write_audit
from ....core.profiles import get_active_profile, sync_profile_to_settings
from ....core.security import get_user_settings
from ....models.models import Application, Job, Profile, RejectionLearningEvent
from ....schemas import RejectionLearningOut

# Profile columns a suggestion may touch, and whether the column holds a
# list (merged, so an accepted rule adds to the user's existing rules)
# or a scalar (assigned).
_LIST_RULE_COLUMNS = frozenset({
    "blocklisted_companies", "blocklisted_keywords", "location",
    "job_types", "industries", "roles",
})
_SCALAR_RULE_COLUMNS = frozenset({
    "salary_min", "min_match", "remote_preference", "experience_years",
    "salary_must_be_disclosed", "willing_to_relocate", "requires_sponsorship",
})
_RULE_COLUMNS = _LIST_RULE_COLUMNS | _SCALAR_RULE_COLUMNS
_CATEGORIES = frozenset({"salary", "location", "seniority", "tech_stack", "other"})

# Pending first (that is what needs a decision), then the decided ones.
_STATUS_ORDER = {"pending": 0, "accepted": 1, "dismissed": 2}


def _out(row: RejectionLearningEvent) -> RejectionLearningOut:
    return RejectionLearningOut(
        id=row.id,
        applicationId=row.application_id,
        jobId=row.job_id,
        reasonCategory=row.reason_category,
        evidence=row.evidence,
        suggestedRule=dict(row.suggested_rule) if row.suggested_rule else None,
        status=row.status,
        createdAt=row.created_at,
        updatedAt=row.updated_at,
    )


def _get_owned(db: Session, user, event_id: str) -> RejectionLearningEvent:
    row = (
        db.query(RejectionLearningEvent)
        .filter(RejectionLearningEvent.id == event_id,
                RejectionLearningEvent.user_id == user.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Rejection learning event not found")
    return row


def list_events(db: Session, *, user) -> list[RejectionLearningOut]:
    rows = (
        db.query(RejectionLearningEvent)
        .filter(RejectionLearningEvent.user_id == user.id)
        .order_by(RejectionLearningEvent.created_at.desc(),
                  RejectionLearningEvent.id.desc())
        .all()
    )
    # Newest first within each group; the sort is stable so the SQL order
    # above is what orders rows inside a group.
    rows.sort(key=lambda r: _STATUS_ORDER.get(r.status, 3))
    return [_out(r) for r in rows]


def _rule_for(category: str, job: Job | None, profile: Profile | None) -> dict[str, Any] | None:
    """The profile change a rejection of ``category`` would justify, if any.

    A suggestion is only made when it is derivable from real data — the
    posting's own salary/location, or the company that rejected. A
    category with nothing concrete to propose yields ``None`` so the
    card never shows an invented rule.
    """
    if category == "salary" and job is not None and job.salary_max is not None:
        # Aim above what this employer offered, never below the user's
        # existing floor. Cast to float: suggested_rule is a JSON column
        # and Decimal is not JSON-serialisable.
        floor = float(job.salary_max)
        if profile is not None and profile.salary_min is not None:
            floor = max(floor, float(profile.salary_min))
        return {"salary_min": floor}
    if category == "location" and job is not None and not job.remote and job.location:
        return {"blocklisted_keywords": [job.location]}
    # Do not propose remote-only rules when rejecting a remote job for location,
    # and do not propose company-wide blocklists for tech_stack rejections.
    return None


def _infer_category(
    reason: str | None,
    job: Job | None,
    profile: Profile | None = None,
) -> tuple[str, str]:
    """Port of V2 ``RejectionLearningService.infer``: (category, evidence).

    An explicit category wins; otherwise the reason text and the posting
    are classified by token, and finally salary-floor and location fit are
    compared against the active profile.
    """
    explicit = (reason or "").strip().lower()
    if explicit in _CATEGORIES:
        return explicit, f"You marked this application as a {explicit} rejection."
    if explicit:
        return "other", (reason or "").strip()

    text = " ".join(str(v or "") for v in (
        job.description if job else "", job.title if job else "")).lower()
    for category, tokens in (
        ("salary", ("salary", "compensation", "pay")),
        ("location", ("location", "relocat", "on-site", "onsite")),
        ("seniority", ("seniority", "too senior", "too junior")),
        ("tech_stack", ("skill", "tech", "technology", "stack")),
    ):
        if any(token in text for token in tokens):
            return category, f"The posting's wording suggests a {category} mismatch."

    if profile is not None and job is not None:
        if (
            profile.salary_min is not None
            and job.salary_min is not None
            and float(job.salary_min) < float(profile.salary_min)
        ):
            return "salary", "Job salary fell below your profile minimum salary."
        pref_locs = [str(loc).strip().lower() for loc in (profile.location or []) if str(loc).strip()]
        job_loc = str(job.location or "").strip().lower()
        if pref_locs and job_loc and not job.remote and not any(
            loc.split(",")[0].strip() in job_loc for loc in pref_locs
        ):
            return "location", "Job location did not match your profile location preferences."

    return "other", "No reason was recorded for this rejection."


def record_rejection(db: Session, *, user, application: Application,
                     reason: str | None = None) -> RejectionLearningOut | None:
    """Record a rejection as a *pending proposal*. Profile is never touched.

    Called by the status PATCH and by email confirmation when an
    application becomes ``rejected``. Returns ``None`` when the same
    application already has a pending proposal, so re-PATCHing a
    rejection does not pile up duplicates.
    """
    existing = (
        db.query(RejectionLearningEvent)
        .filter(RejectionLearningEvent.user_id == user.id,
                RejectionLearningEvent.application_id == application.id,
                RejectionLearningEvent.status == "pending")
        .first()
    )
    if existing is not None:
        return None

    job = db.query(Job).filter(Job.id == application.job_id).first()
    profile = get_active_profile(db, user.id)
    profile_id = application.profile_id or (profile.id if profile else None)
    category, evidence = _infer_category(reason, job, profile)
    count_q = db.query(RejectionLearningEvent).filter(
        RejectionLearningEvent.user_id == user.id,
        RejectionLearningEvent.reason_category == category,
    )
    if profile_id is not None:
        count_q = count_q.filter(RejectionLearningEvent.profile_id == profile_id)
    matching_count = count_q.count() + 1
    suggested_rule = _rule_for(category, job, profile) if matching_count >= 2 else None
    row = RejectionLearningEvent(
        id=str(uuid.uuid4()), user_id=user.id,
        profile_id=profile_id,
        application_id=application.id, job_id=application.job_id,
        reason_category=category, evidence=evidence,
        suggested_rule=suggested_rule, status="pending")
    db.add(row)
    db.commit()
    db.refresh(row)
    return _out(row)


def _apply_rule(profile: Profile, rule: dict[str, Any]) -> dict[str, Any]:
    """Apply the recognised keys of ``rule`` to ``profile``; return what stuck.

    Returns the applied subset so the audit row records exactly what
    changed, not what was proposed.
    """
    applied: dict[str, Any] = {}
    for key, value in rule.items():
        if key in _LIST_RULE_COLUMNS:
            if not isinstance(value, list):
                continue
            current = list(getattr(profile, key) or [])
            merged = current + [v for v in value if v not in current]
            if merged != current:
                setattr(profile, key, merged)
                applied[key] = merged
        elif key in _SCALAR_RULE_COLUMNS:
            if value is None:
                continue
            if getattr(profile, key) != value:
                setattr(profile, key, value)
                applied[key] = value
    return applied


def accept_event(db: Session, *, user, event_id: str) -> RejectionLearningOut:
    """The ONLY path that writes a suggestion into the user's Profile."""
    row = _get_owned(db, user, event_id)
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="This suggestion was already decided")
    profile = (db.get(Profile, row.profile_id) if row.profile_id
               else get_active_profile(db, user.id))
    if row.profile_id and profile is None:
        raise HTTPException(status_code=409,
                            detail="The profile this suggestion came from no longer exists")
    applied: dict[str, Any] = {}
    if profile is not None and row.suggested_rule:
        applied = _apply_rule(profile, dict(row.suggested_rule))
        if profile.is_active:
            settings_row = get_user_settings(db, uuid.UUID(str(user.id)))
            sync_profile_to_settings(db, profile, settings_row)
    row.status = "accepted"
    write_audit(db, actor=f"user:{user.id}", action="application.rejection_rule_accepted",
                entity_type="rejection-learning-event", entity_id=row.id, user_id=user.id,
                details={"reasonCategory": row.reason_category, "applied": applied,
                         "profileId": profile.id if profile else None})
    db.commit()
    db.refresh(row)
    return _out(row)


def dismiss_event(db: Session, *, user, event_id: str) -> RejectionLearningOut:
    """Decide against a suggestion. Profile is never touched here."""
    row = _get_owned(db, user, event_id)
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="This suggestion was already decided")
    row.status = "dismissed"
    write_audit(db, actor=f"user:{user.id}", action="application.rejection_rule_dismissed",
                entity_type="rejection-learning-event", entity_id=row.id, user_id=user.id,
                details={"reasonCategory": row.reason_category})
    db.commit()
    db.refresh(row)
    return _out(row)
