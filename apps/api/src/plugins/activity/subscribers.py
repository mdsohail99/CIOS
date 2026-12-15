"""Activity plugin subscribers (design §6.2, wave-2c).

MOVE, DON'T ADD: each subscriber writes the byte-identical audit row
the publisher used to write inline (same actor, action, entity_type,
entity_id, details). No subscriber writes a row where none existed
before — ``job.saved`` and ``email.synced`` get NO subscriber in wave 1.

Transaction rule (§6.1): the publisher's DB session rides in the
payload under the key ``db``. Handlers write with that session and
NEVER commit or close it — the publisher still owns the transaction.
``publish()`` stays before ``db.commit()`` at each site, so the audit
row lands in the same transaction as the domain row.
"""
from __future__ import annotations

from ...core.audit import write_audit
from ...core.event_bus import subscribe
from ...models.models import Job


def _job_snapshot(db, job_id: str | None) -> dict:
    """Job title/company snapshot for an application audit row.

    Stored AT WRITE TIME so the Activity feed still names the job
    after the application (or the job itself) is gone — a real SaaS
    timeline retains the record title after deletion. Returns {} when
    the job cannot be found, so a payload carrying a job_id with no
    matching row keeps its exact details.
    """
    if not job_id:
        return {}
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if job is None:
        return {}
    return {"job_title": job.title, "job_company": job.company,
            "subject": f"{job.title} — {job.company}"}


def on_application_prepared(event: str, payload: dict) -> None:
    db = payload.get("db")
    if db is None:
        return
    write_audit(db, actor=f"user:{payload['user_id']}", action="application.prepared",
                entity_type="application", entity_id=payload["application_id"],
                user_id=payload["user_id"],
                details={**_job_snapshot(db, payload.get("job_id")),
                         "job_id": payload["job_id"], "mode": payload["mode"],
                         "status": payload["status"],
                         "prepared_today": payload["prepared_today"],
                         "submitted": False})


def on_application_submitted(event: str, payload: dict) -> None:
    db = payload.get("db")
    if db is None:
        return
    submitted_by = payload.get("submitted_by", "user")
    actor = "agent:auto-submit" if submitted_by == "agent" else f"user:{payload['user_id']}"
    write_audit(db, actor=actor, action="application.submitted",
                entity_type="application", entity_id=payload["application_id"],
                user_id=payload["user_id"],
                details={**_job_snapshot(db, payload.get("job_id")),
                         "job_id": payload["job_id"], "mode": payload["mode"],
                         "submitted_by": submitted_by})


def on_application_status_changed(event: str, payload: dict) -> None:
    db = payload.get("db")
    if db is None:
        return
    write_audit(db, actor=f"user:{payload['user_id']}", action="application.status_changed",
                entity_type="application", entity_id=payload["application_id"],
                user_id=payload["user_id"],
                details={**_job_snapshot(db, payload.get("job_id")),
                         "from": payload["from"], "to": payload["to"]})


def on_resume_updated(event: str, payload: dict) -> None:
    db = payload.get("db")
    if db is None:
        return
    write_audit(db, actor=f"user:{payload['user_id']}", action="resume.updated",
                entity_type="resume", entity_id=payload["resume_id"],
                user_id=payload["user_id"],
                details={"kind": payload.get("kind", "master"), "version": payload["version"]})


def on_mode_changed(event: str, payload: dict) -> None:
    db = payload.get("db")
    if db is None:
        return
    # Audit action stays "settings.mode_changed"; the *event* name is
    # "mode.changed" (bus vocabulary). Do not rename either.
    write_audit(db, actor=f"user:{payload['user_id']}", action="settings.mode_changed",
                entity_type="settings", entity_id=payload["settings_id"],
                user_id=payload["user_id"],
                details={"from": payload["from"], "to": payload["to"]})


def on_follow_up_approved(event: str, payload: dict) -> None:
    db = payload.get("db")
    if db is None:
        return
    write_audit(db, actor=f"user:{payload['user_id']}", action="follow_up.approved",
                entity_type="follow_up", entity_id=payload["follow_up_id"],
                user_id=payload["user_id"],
                details={"application_id": payload["application_id"]})


def register() -> None:
    """Subscribe the activity plugin's handlers. Importing this module
    must not subscribe anything; only calling ``register()`` does."""
    subscribe("application.prepared", on_application_prepared)
    subscribe("application.submitted", on_application_submitted)
    subscribe("application.status_changed", on_application_status_changed)
    subscribe("resume.updated", on_resume_updated)
    subscribe("mode.changed", on_mode_changed)
    subscribe("follow_up.approved", on_follow_up_approved)
