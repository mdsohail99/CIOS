"""Admin router: retention purge (admin/owner only), dev-only reset.

The retention purge is permission-enforced at request time: the
caller must be owner/admin AND the Settings surface must hold
``config.write`` (the purge executes the install's retention
configuration). See ``core.plugins.require_permission``.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.config import settings
from ..core.database import get_db
from ..core.plugins import require_permission
from ..core.storage import get_artifact_storage, user_artifact_prefix
from ..models.models import (
    Application,
    ApplicationBatchItem,
    ApplicationEvent,
    CalendarEvent,
    CoverLetter,
    Email,
    FollowUp,
    Interview,
    InterviewPrep,
    Job,
    NetworkingContact,
    Offer,
    RejectionLearningEvent,
    Resume,
    VoiceSession,
)

router = APIRouter(tags=["Admin"])


@router.post("/api/v1/admin/retention/purge", status_code=202)
def purge_retention(db: Session = Depends(get_db),
                    user=Depends(require_permission("settings", "config.write", "owner", "admin"))):
    now = datetime.now(UTC)
    purged: dict[str, int] = {}
    # Applications 2y, resumes superseded 365d, voice 90d, emails 2y, inactive jobs 180d.
    # Audit logs are NEVER purged by the retention job.
    cutoff_apps = now - timedelta(days=730)
    cutoff_res = now - timedelta(days=365)
    old_apps = db.query(Application).filter(Application.created_at < cutoff_apps).all()
    old_app_ids = [a.id for a in old_apps]
    shot_keys = [a.confirmation_screenshot_key for a in old_apps if a.confirmation_screenshot_key]
    purged["voice_sessions"] = db.query(VoiceSession).filter(VoiceSession.created_at < now - timedelta(days=90)).delete(synchronize_session=False)
    purged["emails"] = db.query(Email).filter(Email.received_at < cutoff_apps).delete(synchronize_session=False)
    if old_app_ids:
        db.query(Email).filter(Email.application_id.in_(old_app_ids)).update({"application_id": None}, synchronize_session=False)
        db.query(NetworkingContact).filter(NetworkingContact.application_id.in_(old_app_ids)).update({"application_id": None}, synchronize_session=False)
        db.query(RejectionLearningEvent).filter(RejectionLearningEvent.application_id.in_(old_app_ids)).update({"application_id": None}, synchronize_session=False)
        db.query(ApplicationBatchItem).filter(ApplicationBatchItem.application_id.in_(old_app_ids)).update({"application_id": None}, synchronize_session=False)
        iv_ids = [r[0] for r in db.query(Interview.id).filter(Interview.application_id.in_(old_app_ids)).all()]
        if iv_ids:
            db.query(CalendarEvent).filter(CalendarEvent.interview_id.in_(iv_ids)).update({"interview_id": None}, synchronize_session=False)
        for child in (ApplicationEvent, FollowUp, Offer, InterviewPrep, VoiceSession, Interview):
            db.query(child).filter(child.application_id.in_(old_app_ids)).delete(synchronize_session=False)
    purged["applications"] = db.query(Application).filter(Application.id.in_(old_app_ids)).delete(synchronize_session=False) if old_app_ids else 0
    old_res = db.query(Resume).filter(Resume.created_at < cutoff_res).all()
    old_res_ids = [r.id for r in old_res]
    doc_keys = [k for r in old_res for k in (r.pdf_artifact_key, r.docx_artifact_key) if k]
    if old_res_ids:
        db.query(Application).filter(Application.resume_id.in_(old_res_ids)).update({"resume_id": None}, synchronize_session=False)
    purged["resumes"] = db.query(Resume).filter(Resume.id.in_(old_res_ids)).delete(synchronize_session=False) if old_res_ids else 0
    referenced_jobs = (
        {r[0] for r in db.query(Application.job_id).all()}
        | {r[0] for r in db.query(Resume.job_id).filter(Resume.job_id.is_not(None)).all()}
        | {r[0] for r in db.query(CoverLetter.job_id).filter(CoverLetter.job_id.is_not(None)).all()}
    )
    job_q = db.query(Job).filter(Job.is_active.is_(False), Job.updated_at < now - timedelta(days=180))
    if referenced_jobs:
        job_q = job_q.filter(~Job.id.in_(referenced_jobs))
    purged["jobs"] = job_q.delete(synchronize_session=False)
    write_audit(db, actor=f"user:{user.id}", action="retention.purged", entity_type="admin",
                entity_id="retention", user_id=user.id, details={"purged": purged})
    db.commit()
    storage = get_artifact_storage()
    for key in (*shot_keys, *doc_keys):
        try:
            storage.delete(key)
        except (OSError, ValueError, NotImplementedError):
            pass
    return {"purged": purged, "startedAt": now.isoformat()}


@router.post("/api/v1/admin/reset")
def reset_prototype(db: Session = Depends(get_db),
                    user=Depends(require_permission("settings", "config.write", "owner", "admin"))):
    if settings.is_production:
        raise HTTPException(status_code=403, detail="Reset is disabled in production")
    if settings.environment != "local":
        raise HTTPException(status_code=403, detail="Reset is dev/local only")
    uid = str(user.id)
    # Dev-only: clear user-owned rows in FK-safe child-first order (never audit_logs).
    db.query(CalendarEvent).filter(CalendarEvent.user_id == uid).update({"interview_id": None}, synchronize_session=False)
    for model in (
        ApplicationEvent, FollowUp, Offer, InterviewPrep, VoiceSession, Interview,
        Email, NetworkingContact, RejectionLearningEvent, ApplicationBatchItem,
        Application, CoverLetter, Resume,
    ):
        db.query(model).filter(model.user_id == uid).delete(synchronize_session=False)
    write_audit(db, actor=f"user:{uid}", action="admin.reset", entity_type="admin",
                entity_id="prototype", user_id=uid, details={})
    db.commit()
    get_artifact_storage().delete_prefix(user_artifact_prefix(uid))
    return {"reset": True}
