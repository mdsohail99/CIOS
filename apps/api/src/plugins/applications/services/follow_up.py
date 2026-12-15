"""Follow-up drafting: 7-day no-response rule (spec §16.4).
Draft only; sending always requires user approval in Review mode."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ....models.models import Application, FollowUpSchedule

FOLLOW_UP_AFTER_DAYS = 7
CADENCE_DAYS: tuple[int, int, int] = (7, 14, 21)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def is_due_for_follow_up(status: str, applied_at: datetime | None, now: datetime | None = None,
                         *, follow_up_after_days: int = FOLLOW_UP_AFTER_DAYS) -> bool:
    if status not in {"applied", "no-response", "acknowledged"}:
        return False
    if not applied_at:
        return False
    now = now or datetime.now(UTC)
    # SQLite hands back naive datetimes for a timezone-aware column, so
    # normalise both sides to UTC before subtracting. Without this a
    # stored applied_at raises TypeError on every real row.
    if applied_at.tzinfo is None:
        applied_at = applied_at.replace(tzinfo=UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return (now - applied_at) >= timedelta(days=follow_up_after_days)


def draft_follow_up_text(job_title: str, company: str, user_name: str) -> tuple[str, str]:
    subject = f"Following up — {job_title} application at {company}"
    # Sign-off uses ONLY the signed-in user's Profile name (spec §10).
    # If no name is set, sign off with no name at all — never fall back
    # to any hardcoded person's name.
    name = (user_name or "").strip()
    sign_off = f"Kind regards,\n{name}" if name else "Kind regards,"
    body = (
        f"Hi {company} hiring team,\n\n"
        f"I applied for the {job_title} role over a week ago and wanted to check "
        f"in on the status of my application. I'm very interested in the role and "
        f"would welcome any update when you have a moment.\n\n"
        f"Thank you for your time.\n\n{sign_off}"
    )
    return subject, body


def llm_follow_up_draft(job_title: str, company: str, user_name: str, *,
                        drafter=None) -> tuple[str, str, str]:
    """Draft a follow-up, preferring a tailored LLM draft when one exists.

    Returns ``(subject, body, source)`` where ``source`` is ``"llm"`` or
    ``"template"``. ``drafter`` is an injected callable taking
    ``(job_title, company, user_name)`` and returning ``(subject, body)``
    — that is how the LLM path is wired in without this module holding a
    provider client. With no drafter (or a drafter that fails or returns
    nothing usable) the deterministic template is used, so a follow-up is
    always draftable offline.
    """
    if drafter is not None:
        try:
            drafted = drafter(job_title, company, user_name)
        except Exception:  # noqa: BLE001 — any LLM failure falls back to the template
            drafted = None
        if drafted:
            subject, body = drafted
            if (subject or "").strip() and (body or "").strip():
                return subject, body, "llm"
    subject, body = draft_follow_up_text(job_title, company, user_name)
    return subject, body, "template"


def llm_drafter(db, user):
    """A ``drafter`` for :func:`llm_follow_up_draft` backed by the user's
    configured LLM route.

    Returns ``None`` when no provider is configured, so the caller falls
    back to the deterministic template — a follow-up is always draftable
    offline. Any provider failure inside the drafter is swallowed by
    :func:`llm_follow_up_draft` and also lands on the template.
    """
    from ....core.llm import router as llm_router

    def _draft(job_title: str, company: str, user_name: str) -> tuple[str, str] | None:
        prompt = (
            f"Write a short, warm follow-up email from {user_name or 'me'} to "
            f"{company or 'the company'} about the {job_title or 'role'} application, "
            f"sent a week after applying. Reply with the subject on the first "
            f"line, then a blank line, then the body. No placeholders."
        )
        result = llm_router.complete(db, user, task="assistant", prompt=prompt,
                                     max_tokens=400)
        content = str(result.get("content") or "").strip()
        if not content:
            return None
        head, _, rest = content.partition("\n")
        subject = head.strip().removeprefix("Subject:").strip()
        body = rest.strip()
        if not subject or not body:
            return None
        return subject, body

    return _draft


def overdue_follow_ups(applications, *, followed_up_ids=(), now: datetime | None = None,
                       follow_up_after_days: int = FOLLOW_UP_AFTER_DAYS) -> list:
    """The applications past the no-reply window with no follow-up sent yet.

    Pure: takes already-loaded applications (each needing ``status`` and
    ``applied_at``) plus the ids that already have a sent follow-up, and
    returns the overdue subset. An application the user already chased is
    never overdue.
    """
    chased = set(followed_up_ids)
    return [
        app for app in applications
        if app.id not in chased
        and is_due_for_follow_up(app.status, app.applied_at, now,
                                 follow_up_after_days=follow_up_after_days)
    ]


def serialize_schedule(row: FollowUpSchedule) -> dict[str, Any]:
    """Serialize a ``FollowUpSchedule`` row in API camelCase shape."""
    return {
        "id": row.id,
        "applicationId": row.application_id,
        "step": int(row.step),
        "dueAt": _as_utc(row.due_at).isoformat() if row.due_at else None,
        "status": row.status,
        "snoozedUntil": _as_utc(row.snoozed_until).isoformat() if row.snoozed_until else None,
        "completedAt": _as_utc(row.completed_at).isoformat() if row.completed_at else None,
        "createdAt": _as_utc(row.created_at).isoformat() if row.created_at else None,
    }


def _owned_application(db: Session, user_id: str, application_id: str) -> Application:
    app = (
        db.query(Application)
        .filter(
            Application.id == str(application_id),
            Application.user_id == str(user_id),
            Application.deleted_at.is_(None),
        )
        .first()
    )
    if app is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return app


def get_follow_up_schedule(
    db: Session,
    user_id: str,
    application_id: str,
) -> list[FollowUpSchedule]:
    """List all cadence schedule steps for an owned application."""
    _owned_application(db, user_id, application_id)
    return (
        db.query(FollowUpSchedule)
        .filter(
            FollowUpSchedule.user_id == str(user_id),
            FollowUpSchedule.application_id == str(application_id),
        )
        .order_by(FollowUpSchedule.step.asc(), FollowUpSchedule.created_at.asc())
        .all()
    )


def schedule_cadence(
    db: Session,
    user_id: str,
    application_id: str,
    *,
    base_time: datetime | None = None,
) -> FollowUpSchedule:
    """Create step 1 (due +7d) of the [7, 14, 21] follow-up cadence idempotently."""
    uid = str(user_id)
    app_id = str(application_id)
    _owned_application(db, uid, app_id)
    existing = (
        db.query(FollowUpSchedule)
        .filter(
            FollowUpSchedule.user_id == uid,
            FollowUpSchedule.application_id == app_id,
            FollowUpSchedule.status.in_(("pending", "snoozed")),
        )
        .order_by(FollowUpSchedule.step.asc())
        .first()
    )
    if existing is not None:
        return existing
    now = _as_utc(base_time) if base_time is not None else datetime.now(UTC)
    row = FollowUpSchedule(
        user_id=uid,
        application_id=app_id,
        step=1,
        due_at=now + timedelta(days=CADENCE_DAYS[0]),
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def snooze_follow_up(
    db: Session,
    user_id: str,
    schedule_id: str,
    *,
    days: int = 7,
    now: datetime | None = None,
) -> FollowUpSchedule:
    """Snooze a pending/snoozed follow-up schedule item forward by ``days``."""
    if not 1 <= int(days) <= 90:
        raise HTTPException(status_code=422, detail="days must be between 1 and 90")
    row = (
        db.query(FollowUpSchedule)
        .filter(
            FollowUpSchedule.id == str(schedule_id),
            FollowUpSchedule.user_id == str(user_id),
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Follow-up schedule item not found")
    if row.status not in ("pending", "snoozed"):
        raise HTTPException(status_code=409, detail=f"Cannot snooze schedule item in status {row.status}")
    target = (_as_utc(now) if now is not None else datetime.now(UTC)) + timedelta(days=int(days))
    row.snoozed_until = target
    row.due_at = target
    row.status = "snoozed"
    db.commit()
    db.refresh(row)
    return row


def mark_follow_up_done(
    db: Session,
    user_id: str,
    schedule_id: str,
    *,
    now: datetime | None = None,
) -> tuple[FollowUpSchedule, FollowUpSchedule | None]:
    """Mark a follow-up step done and auto-advance cadence step 1 -> 2 -> 3."""
    uid = str(user_id)
    row = (
        db.query(FollowUpSchedule)
        .filter(
            FollowUpSchedule.id == str(schedule_id),
            FollowUpSchedule.user_id == uid,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Follow-up schedule item not found")
    if row.status == "done":
        raise HTTPException(status_code=409, detail="Follow-up schedule item is already done")
    ts = _as_utc(now) if now is not None else datetime.now(UTC)
    row.status = "done"
    row.completed_at = ts

    next_row: FollowUpSchedule | None = None
    next_step = int(row.step) + 1
    if next_step <= len(CADENCE_DAYS):
        already = (
            db.query(FollowUpSchedule)
            .filter(
                FollowUpSchedule.user_id == uid,
                FollowUpSchedule.application_id == row.application_id,
                FollowUpSchedule.step == next_step,
            )
            .first()
        )
        if already is None:
            next_row = FollowUpSchedule(
                user_id=uid,
                application_id=row.application_id,
                step=next_step,
                due_at=ts + timedelta(days=CADENCE_DAYS[next_step - 1]),
                status="pending",
            )
            db.add(next_row)
    db.commit()
    db.refresh(row)
    if next_row is not None:
        db.refresh(next_row)
    return row, next_row
