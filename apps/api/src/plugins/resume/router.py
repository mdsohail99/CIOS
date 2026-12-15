"""Resumes: master get/put, tailor-resume, tailor-cover-letter, SSE stream, document delete."""
from __future__ import annotations

import json
import queue
import re
import threading
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session, sessionmaker

from ...core.audit import write_audit
from ...core.database import SessionLocal, get_db
from ...core.event_bus import publish
from ...core.plugins import require_permission, require_plugin_enabled
from ...core.profiles import (
    get_active_master_resume,
    get_active_profile,
    get_or_create_active_profile,
    next_master_version,
)
from ...core.security import get_current_user
from ...core.storage import get_artifact_storage, user_artifact_prefix
from ...core.upload_scan import MAX_UPLOAD_BYTES, PARSABLE_UPLOAD_EXTENSIONS, validate_upload
from ...models.models import Application, CoverLetter, Job, Profile, Resume, User
from ...schemas import (
    CoverLetterInput,
    CoverLetterOut,
    CoverLetterPatchIn,
    CustomJobDocumentOut,
    GenerateMasterCoverIn,
    GenerateMasterCoverOut,
    GenerateMasterResumeIn,
    GenerateMasterResumeOut,
    RecruiterReviewOut,
    ResumeInput,
    ResumeOut,
    ResumePatchIn,
    TailoredCoverLetterOut,
    TailoredResumeOut,
)
from .services.doc_export import get_or_create_document_export, pdf_page_count
from .services.master_builder import (
    generate_master_cover_letter,
    generate_master_resume,
    master_resume_to_cover_notes,
)
from .services.parser import parse_resume_bytes
from .services.recruiter_review import generate_recruiter_review
from .services.tailoring import (
    create_tailored_cover_letter,
    create_tailored_resume,
    get_active_master_cover_letter,
    list_tailoring_runs_for_job,
    next_master_cover_version,
    stream_tailor_job_events,
)

router = APIRouter(tags=["Resumes"], dependencies=[Depends(require_plugin_enabled("resume"))])

_LANGUAGE_MODE_RE = re.compile(r"^(?:auto|job|master|[a-z]{2})$")


def _validate_language_mode(value: str) -> str:
    cleaned = (value or "").strip().lower()
    if not _LANGUAGE_MODE_RE.match(cleaned):
        raise ValueError("languageMode must be 'auto', 'job', 'master', or a 2-letter ISO 639-1 code")
    return cleaned


def _out(r: Resume) -> ResumeOut:
    jf = r.judge_feedback if isinstance(r.judge_feedback, dict) else {}
    j_status = jf.get("status") or jf.get("judgeStatus")
    return ResumeOut(
        id=r.id,
        userId=r.user_id,
        profileId=r.profile_id,
        kind=r.kind,
        version=r.version,
        approved=bool(r.approved),
        selected=bool(r.selected),
        content=r.content or {},
        atsScore=r.ats_score,
        jobId=r.job_id,
        language=r.language,
        diffVsMaster=r.diff_vs_master if isinstance(r.diff_vs_master, list) else [],
        judgeScore=r.judge_score,
        judgeStatus=str(j_status) if isinstance(j_status, str) else None,
        judgeFeedback=r.judge_feedback,
        groundingReport=r.grounding_report,
        recruiterReview=r.recruiter_review,
        pdfArtifactKey=r.pdf_artifact_key,
        docxArtifactKey=r.docx_artifact_key,
        createdAt=r.created_at,
        updatedAt=r.updated_at,
    )


def _cover_out(c: CoverLetter) -> CoverLetterOut:
    return CoverLetterOut(
        id=c.id,
        userId=c.user_id,
        profileId=c.profile_id,
        kind=c.kind,
        version=c.version,
        approved=bool(c.approved),
        selected=bool(c.selected),
        content=c.content or {},
        jobId=c.job_id,
        language=c.language,
        judgeScore=c.judge_score,
        judgeFeedback=c.judge_feedback,
        groundingReport=c.grounding_report,
        pdfArtifactKey=c.pdf_artifact_key,
        docxArtifactKey=c.docx_artifact_key,
        createdAt=c.created_at,
        updatedAt=c.updated_at,
    )


@router.get("/api/v1/resumes", response_model=list[ResumeOut])
def list_resumes(profileId: str | None = Query(default=None), kind: str | None = Query(default=None),
                 jobId: str | None = Query(default=None),
                 db: Session = Depends(get_db), user=Depends(get_current_user)):
    q = db.query(Resume).filter(Resume.user_id == user.id)
    if profileId is not None:
        q = q.filter(Resume.profile_id == profileId)
    if kind is not None:
        q = q.filter(Resume.kind == kind)
    if jobId is not None:
        q = q.filter(Resume.job_id == jobId)
    rows = q.order_by(Resume.version.desc(), Resume.created_at.desc()).all()
    return [_out(r) for r in rows]


@router.get("/api/v1/resumes/master", response_model=ResumeOut)
def get_master(profileId: str | None = Query(default=None), db: Session = Depends(get_db),
               user=Depends(get_current_user)):
    r = get_active_master_resume(db, user.id, profile_id=profileId)
    if not r:
        raise HTTPException(status_code=404, detail="No master resume")
    return _out(r)


@router.put("/api/v1/resumes/master", response_model=ResumeOut)
def update_master(body: ResumeInput, profileId: str | None = Query(default=None),
                  db: Session = Depends(get_db), user=Depends(get_current_user),
                  _perm=Depends(require_permission("resume", "resume.write"))):
    target_pid = body.profileId or profileId
    if target_pid:
        prof = db.query(Profile).filter(Profile.id == target_pid, Profile.user_id == user.id).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profile not found")
        pid = prof.id
    else:
        pid = get_or_create_active_profile(db, user.id).id
    version = next_master_version(db, user.id, pid)
    r = Resume(id=str(uuid.uuid4()), user_id=user.id, profile_id=pid, kind="master", version=version,
               approved=bool(body.approved) if body.approved is not None else False, content=body.content)
    db.add(r)
    # Bus event (design §6.2 S4): the activity subscriber writes the
    # resume.updated audit row from this payload.
    publish("resume.updated", {"resume_id": r.id, "user_id": user.id,
                               "kind": "master", "version": version, "db": db})
    db.commit()
    db.refresh(r)
    return _out(r)


def _invalidate_export_artifacts(doc_row: Resume | CoverLetter, user_id: str) -> None:
    """Clear cached PDF/DOCX keys and best-effort delete stale export blobs after content edit."""
    storage = get_artifact_storage()
    prefix = user_artifact_prefix(str(user_id))
    for attr in ("pdf_artifact_key", "docx_artifact_key"):
        key = getattr(doc_row, attr, None)
        if isinstance(key, str) and key.startswith(prefix):
            try:
                storage.delete(key)
            except (OSError, ValueError, NotImplementedError):
                pass
        setattr(doc_row, attr, None)


@router.patch("/api/v1/resumes/{resume_id}", response_model=ResumeOut)
def patch_resume(
    resume_id: uuid.UUID,
    body: ResumePatchIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.write")),
):
    """Inline-edit resume content and invalidate cached PDF/DOCX export artifacts."""
    r = db.query(Resume).filter(Resume.id == str(resume_id), Resume.user_id == user.id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Resume not found")
    r.content = dict(body.content)
    _invalidate_export_artifacts(r, str(user.id))
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="resume.edited",
        entity_type="resume",
        entity_id=r.id,
        user_id=user.id,
        details={"kind": r.kind, "version": r.version, "profile_id": r.profile_id},
    )
    db.commit()
    db.refresh(r)
    return _out(r)


@router.post("/api/v1/resumes/{resume_id}/approve", response_model=ResumeOut)
def approve_resume(resume_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                   _perm=Depends(require_permission("resume", "resume.write"))):
    r = db.query(Resume).filter(Resume.id == str(resume_id), Resume.user_id == user.id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Resume not found")
    r.approved = True
    write_audit(db, actor=f"user:{user.id}", action="resume.approved", entity_type="resume",
                entity_id=r.id, user_id=user.id, details={"kind": r.kind, "version": r.version, "profile_id": r.profile_id})
    db.commit()
    db.refresh(r)
    return _out(r)


class TailorIn(BaseModel):
    resumeId: str | None = None
    profileId: str | None = None
    languageMode: str = "auto"

    @field_validator("languageMode")
    @classmethod
    def _check_language_mode(cls, v: str) -> str:
        return _validate_language_mode(v)


@router.post("/api/v1/jobs/{job_id}/tailor-resume", response_model=TailoredResumeOut, status_code=201)
def tailor(job_id: uuid.UUID, body: TailorIn | None = None, db: Session = Depends(get_db),
           user=Depends(get_current_user),
           _perm=Depends(require_permission("resume", "resume.tailor"))):
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    r, result = create_tailored_resume(
        db, user, job,
        resume_id=body.resumeId if body else None,
        profile_id=body.profileId if body else None,
        language_mode=body.languageMode if body else "auto",
    )
    out = _out(r)
    return TailoredResumeOut(
        **out.model_dump(exclude={"diffVsMaster", "judgeStatus"}),
        diffVsMaster=result["diff_vs_master"],
        judgeStatus=result.get("judgeStatus"),
        atsBefore=result.get("atsBefore"),
        atsAfter=result.get("atsAfter"),
        qualityReport=result.get("qualityReport"),
    )


@router.post("/api/v1/jobs/{job_id}/tailor-cover-letter", response_model=TailoredCoverLetterOut, status_code=201)
def tailor_cover_letter(
    job_id: uuid.UUID,
    body: TailorIn | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.tailor")),
):
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    cover, result = create_tailored_cover_letter(
        db,
        user,
        job,
        resume_id=body.resumeId if body else None,
        profile_id=body.profileId if body else None,
        language_mode=body.languageMode if body else "auto",
    )
    out = _cover_out(cover)
    return TailoredCoverLetterOut(
        **out.model_dump(),
        judgeStatus=result.get("judgeStatus"),
        qualityReport=result.get("qualityReport"),
    )


@router.get("/api/v1/jobs/{job_id}/tailoring-runs")
def get_job_tailoring_runs(
    job_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.read")),
):
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"runs": list_tailoring_runs_for_job(db, user, str(job_id))}


@router.get("/api/v1/cover-letters", response_model=list[CoverLetterOut])
def list_cover_letters(
    profileId: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    jobId: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    q = db.query(CoverLetter).filter(CoverLetter.user_id == user.id)
    if profileId is not None:
        q = q.filter(CoverLetter.profile_id == profileId)
    if kind is not None:
        q = q.filter(CoverLetter.kind == kind)
    if jobId is not None:
        q = q.filter(CoverLetter.job_id == jobId)
    rows = q.order_by(CoverLetter.version.desc(), CoverLetter.created_at.desc()).all()
    return [_cover_out(c) for c in rows]


@router.get("/api/v1/cover-letters/master", response_model=CoverLetterOut)
def get_master_cover_letter(
    profileId: str | None = Query(default=None),
    profile_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Return the active profile's latest master cover letter."""
    pid = profileId or profile_id
    c = get_active_master_cover_letter(db, str(user.id), profile_id=pid)
    if not c:
        raise HTTPException(status_code=404, detail="No master cover letter")
    return _cover_out(c)


@router.put("/api/v1/cover-letters/master", response_model=CoverLetterOut)
def update_master_cover_letter(
    body: CoverLetterInput,
    profileId: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.write")),
):
    """Create a new versioned master cover letter for the target or active profile."""
    target_pid = body.profileId or profileId
    if target_pid:
        prof = db.query(Profile).filter(Profile.id == target_pid, Profile.user_id == user.id).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profile not found")
        pid = prof.id
    else:
        pid = get_or_create_active_profile(db, user.id).id
    version = next_master_cover_version(db, str(user.id), pid)
    row = CoverLetter(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=pid,
        kind="master",
        version=version,
        approved=bool(body.approved) if body.approved is not None else False,
        content=dict(body.content),
    )
    db.add(row)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="cover_letter.master_updated",
        entity_type="cover_letter",
        entity_id=row.id,
        user_id=user.id,
        details={"profile_id": pid, "version": version},
    )
    db.commit()
    db.refresh(row)
    return _cover_out(row)


@router.patch("/api/v1/cover-letters/{cover_id}", response_model=CoverLetterOut)
def patch_cover_letter(
    cover_id: uuid.UUID,
    body: CoverLetterPatchIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.write")),
):
    """Inline-edit a cover letter's content and invalidate cached PDF/DOCX exports."""
    c = (
        db.query(CoverLetter)
        .filter(CoverLetter.id == str(cover_id), CoverLetter.user_id == user.id)
        .first()
    )
    if not c:
        raise HTTPException(status_code=404, detail="Cover letter not found")
    c.content = dict(body.content)
    _invalidate_export_artifacts(c, str(user.id))
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="cover_letter.edited",
        entity_type="cover_letter",
        entity_id=c.id,
        user_id=user.id,
        details={"kind": c.kind, "version": c.version, "profile_id": c.profile_id},
    )
    db.commit()
    db.refresh(c)
    return _cover_out(c)


@router.get("/api/v1/jobs/{job_id}/tailor-stream")
def stream_tailor_job(
    job_id: uuid.UUID,
    resumeId: str | None = Query(default=None),
    profileId: str | None = Query(default=None),
    languageMode: str = Query(default="auto"),
    includeCoverLetter: bool = Query(default=False),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.tailor")),
):
    try:
        validated_lang = _validate_language_mode(languageMode)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    job_id_str = str(job.id)
    user_id_str = str(user.id)
    bind = db.get_bind()
    worker_session_factory = (
        SessionLocal
        if bind is SessionLocal.kw.get("bind")
        else sessionmaker(bind=bind, autoflush=False, autocommit=False, future=True)
    )

    def _sse_iter():
        out: queue.Queue[dict[str, Any] | None] = queue.Queue()

        def _worker() -> None:
            worker_db = worker_session_factory()
            try:
                worker_user = worker_db.query(User).filter(User.id == user_id_str).first()
                worker_job = worker_db.query(Job).filter(Job.id == job_id_str).first()
                if worker_user is None or worker_job is None:
                    out.put(
                        {
                            "stage": "error",
                            "status": "failed",
                            "detail": "Job or user not found",
                            "progress": 0,
                        }
                    )
                    return
                for event in stream_tailor_job_events(
                    worker_db,
                    worker_user,
                    worker_job,
                    resume_id=resumeId,
                    profile_id=profileId,
                    language_mode=validated_lang,
                    include_cover_letter=includeCoverLetter,
                ):
                    out.put(event)
            finally:
                worker_db.close()
                out.put(None)

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        try:
            while True:
                try:
                    event = out.get(timeout=10.0)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
                if event is None:
                    break
                yield f"data: {json.dumps(event)}\n\n"
        finally:
            thread.join(timeout=1.0)

    return StreamingResponse(
        _sse_iter(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


class RecruiterReviewIn(BaseModel):
    jobId: uuid.UUID | None = None


@router.post("/api/v1/resumes/{resume_id}/recruiter-review", response_model=RecruiterReviewOut)
def recruiter_review_resume(
    resume_id: uuid.UUID,
    body: RecruiterReviewIn | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.tailor")),
):
    resume = db.query(Resume).filter(Resume.id == str(resume_id), Resume.user_id == user.id).first()
    if not resume:
        raise HTTPException(status_code=404, detail="Resume not found")
    job: Job | None = None
    if body and body.jobId is not None:
        job = db.query(Job).filter(Job.id == str(body.jobId)).first()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
    report = generate_recruiter_review(db, user, resume, job=job)
    return RecruiterReviewOut(**report)


@router.get("/api/v1/documents/{document_id}/export")
def export_document(
    document_id: uuid.UUID,
    format: str = Query(..., pattern="^(pdf|docx)$"),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.read")),
):
    """Export a resume or cover letter owned by the current user as PDF or DOCX."""
    doc_id = str(document_id)
    resume = db.query(Resume).filter(Resume.id == doc_id, Resume.user_id == user.id).first()
    doc_row: Resume | CoverLetter
    if resume is not None:
        doc_kind = "resume"
        doc_row = resume
    else:
        cover = db.query(CoverLetter).filter(CoverLetter.id == doc_id, CoverLetter.user_id == user.id).first()
        if cover is None:
            raise HTTPException(status_code=404, detail="Document not found")
        doc_kind = "cover_letter"
        doc_row = cover

    profile: Profile | None = None
    if getattr(doc_row, "profile_id", None):
        profile = db.query(Profile).filter(Profile.id == doc_row.profile_id, Profile.user_id == user.id).first()
    if profile is None:
        profile = get_active_profile(db, user.id)

    data, media_type, safe_filename = get_or_create_document_export(
        db,
        user.id,
        doc_kind,
        doc_row,
        format,
        profile=profile,
        user=user,
    )
    headers = {
        "Content-Disposition": f'attachment; filename="{safe_filename}"',
        "X-Content-Type-Options": "nosniff",
    }
    if format == "pdf":
        headers["X-Page-Count"] = str(pdf_page_count(data))
    return Response(
        content=data,
        media_type=media_type,
        headers=headers,
    )


@router.delete("/api/v1/documents/{document_id}", status_code=204)
def delete_document(document_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                    _perm=Depends(require_permission("resume", "resume.write"))):
    doc_id = str(document_id)
    resume = db.query(Resume).filter(Resume.id == doc_id, Resume.user_id == user.id).first()
    doc_kind: str
    doc_row: Resume | CoverLetter
    if resume is not None:
        doc_kind = "resume"
        doc_row = resume
    else:
        cover = db.query(CoverLetter).filter(CoverLetter.id == doc_id, CoverLetter.user_id == user.id).first()
        if cover is None:
            raise HTTPException(status_code=404, detail="Document not found")
        doc_kind = "cover_letter"
        doc_row = cover
    _delete_document_row(db, user, doc_kind, doc_row, action="document.deleted")
    db.commit()


def _delete_document_row(
    db: Session,
    user: Any,
    doc_kind: str,
    doc_row: Resume | CoverLetter,
    *,
    action: str,
    job_id: str | None = None,
    replacement_id: str | None = None,
) -> int:
    """Delete a resume/cover row, its export artifacts, and unlink/repoint applications."""
    doc_id = str(doc_row.id)
    doc_content = doc_row.content if isinstance(doc_row.content, dict) else {}
    explicit_keys = [doc_row.pdf_artifact_key, doc_row.docx_artifact_key]
    app_col = Application.resume_id if doc_kind == "resume" else Application.cover_letter_id
    if replacement_id and job_id:
        db.query(Application).filter(
            Application.user_id == user.id,
            Application.job_id == job_id,
            app_col == doc_id,
        ).update({app_col: replacement_id}, synchronize_session=False)
        db.query(Application).filter(
            Application.user_id == user.id,
            app_col == doc_id,
        ).update({app_col: None}, synchronize_session=False)
    else:
        db.query(Application).filter(
            Application.user_id == user.id,
            app_col == doc_id,
        ).update({app_col: None}, synchronize_session=False)
    db.delete(doc_row)
    db.flush()

    storage = get_artifact_storage()
    user_prefix = user_artifact_prefix(str(user.id))
    prefix = f"{user_prefix}documents/{doc_kind}/{doc_id}/"
    artifacts_deleted = storage.delete_prefix(prefix)
    candidate_keys = list(explicit_keys) + [
        doc_content.get(field) for field in ("artifactKey", "artifact_key", "file_url", "fileUrl")
    ]
    for raw_key in candidate_keys:
        if isinstance(raw_key, str) and raw_key.startswith(user_prefix):
            try:
                if storage.delete(raw_key):
                    artifacts_deleted += 1
            except (OSError, ValueError, NotImplementedError):
                pass

    write_audit(db, actor=f"user:{user.id}", action=action, entity_type=doc_kind,
                entity_id=doc_id, user_id=user.id,
                details={"kind": doc_kind, "artifacts_deleted": artifacts_deleted})
    return artifacts_deleted


class SelectDocumentIn(BaseModel):
    pruneOthers: bool = False


class SelectDocumentOut(BaseModel):
    id: str
    kind: Literal["resume", "cover_letter"]
    jobId: str
    selected: bool = True
    prunedIds: list[str] = []


@router.post("/api/v1/documents/{document_id}/select", response_model=SelectDocumentOut)
def select_document(
    document_id: uuid.UUID,
    body: SelectDocumentIn | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.write")),
):
    """Pick the canonical tailored version for a job; optionally prune sibling versions."""
    doc_id = str(document_id)
    resume = db.query(Resume).filter(Resume.id == doc_id, Resume.user_id == user.id).first()
    cover: CoverLetter | None = None
    if resume is not None:
        row: Resume | CoverLetter = resume
        doc_kind: Literal["resume", "cover_letter"] = "resume"
    else:
        cover = db.query(CoverLetter).filter(CoverLetter.id == doc_id, CoverLetter.user_id == user.id).first()
        if cover is None:
            raise HTTPException(status_code=404, detail="Document not found")
        row = cover
        doc_kind = "cover_letter"

    if row.kind != "tailored" or not row.job_id:
        raise HTTPException(status_code=400, detail="Only job-tailored versions can be selected")
    job_id = row.job_id
    if doc_kind == "resume":
        peers: Sequence[Resume | CoverLetter] = (
            db.query(Resume)
            .filter(
                Resume.user_id == user.id,
                Resume.kind == "tailored",
                Resume.job_id == job_id,
                Resume.id != doc_id,
            )
            .all()
        )
    else:
        peers = (
            db.query(CoverLetter)
            .filter(
                CoverLetter.user_id == user.id,
                CoverLetter.kind == "tailored",
                CoverLetter.job_id == job_id,
                CoverLetter.id != doc_id,
            )
            .all()
        )
    for peer in peers:
        peer.selected = False
    row.selected = True
    pruned_ids: list[str] = []
    if body is not None and body.pruneOthers:
        for peer in peers:
            _delete_document_row(
                db, user, doc_kind, peer,
                action="document.pruned",
                job_id=job_id,
                replacement_id=doc_id,
            )
            pruned_ids.append(str(peer.id))
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="document.selected",
        entity_type=doc_kind,
        entity_id=doc_id,
        user_id=user.id,
        details={
            "kind": doc_kind,
            "job_id": job_id,
            "version": row.version,
            "prune_others": bool(body and body.pruneOthers),
            "pruned_ids": pruned_ids,
        },
    )
    db.commit()
    return SelectDocumentOut(id=doc_id, kind=doc_kind, jobId=job_id, selected=True, prunedIds=pruned_ids)


# --- Resume file upload (moved from routers/data.py; design §2.1 V3) ---


@router.post("/api/v1/resumes/upload", response_model=ResumeOut, status_code=201)
def upload_resume_file(file: UploadFile = File(...), profileId: str | None = Query(default=None),
                       db: Session = Depends(get_db), user=Depends(get_current_user),
                       _perm=Depends(require_permission("resume", "resume.write"))):
    """Import a resume file (.txt, .md, .pdf, .docx) as a new structured master resume
    after security validation (extension allowlist, magic-byte check,
    size cap, zip-bomb ratio, active-script scan)."""
    filename = file.filename or ""
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    result = validate_upload(filename, data)
    if not result.ok:
        raise HTTPException(status_code=422, detail=f"Upload rejected: {result.reason}")
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext not in PARSABLE_UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail=f"Upload scanned clean ({result.detected_type}), but text extraction "
                   f"for {ext} files is not supported yet — upload a .txt, .md, .pdf, or .docx file instead.",
        )
    try:
        parsed_content = parse_resume_bytes(filename, data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Unable to parse resume upload: {exc}") from exc

    if profileId:
        prof = db.query(Profile).filter(Profile.id == profileId, Profile.user_id == user.id).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profile not found")
        pid = prof.id
    else:
        pid = get_or_create_active_profile(db, user.id).id
    version = next_master_version(db, user.id, pid)
    resume = Resume(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=pid,
        kind="master",
        version=version,
        approved=False,
        content=parsed_content,
    )
    db.add(resume)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="resume.uploaded",
        entity_type="resume",
        entity_id=resume.id,
        user_id=user.id,
        details={
            "kind": "master",
            "version": version,
            "sizeBytes": len(data),
            "profile_id": pid,
            "parsed_format": parsed_content.get("parsed_format"),
        },
    )
    db.commit()
    db.refresh(resume)
    return _out(resume)


_CUSTOM_JOB_DOC_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".txt": "text/plain",
}


@router.post(
    "/api/v1/jobs/{job_id}/documents/upload",
    response_model=CustomJobDocumentOut,
    status_code=201,
)
def upload_custom_job_document(
    job_id: uuid.UUID,
    file: UploadFile = File(...),
    kind: Literal["resume", "cover_letter"] = Form("resume"),
    profileId: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.write")),
):
    """Upload a custom PDF, DOCX, MD, or TXT resume/cover-letter override attached to a specific job."""
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    filename = file.filename or ""
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    scan = validate_upload(filename, data)
    if not scan.ok:
        raise HTTPException(status_code=422, detail=f"Upload rejected: {scan.reason}")

    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext not in _CUSTOM_JOB_DOC_MEDIA_TYPES:
        raise HTTPException(
            status_code=422,
            detail="Custom job document overrides must be .pdf, .docx, .md, or .txt files.",
        )

    try:
        parsed = parse_resume_bytes(filename, data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Unable to parse document upload: {exc}") from exc

    if profileId:
        prof = db.query(Profile).filter(Profile.id == profileId, Profile.user_id == user.id).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profile not found")
        pid = prof.id
    else:
        pid = get_or_create_active_profile(db, user.id).id

    doc_id = str(uuid.uuid4())
    fmt = ext.lstrip(".")
    media_type = _CUSTOM_JOB_DOC_MEDIA_TYPES[ext]
    safe_name = Path(filename or f"{kind}{ext}").name
    artifact_key = f"{user_artifact_prefix(str(user.id))}documents/{kind}/{doc_id}/export.{fmt}"

    if kind == "resume":
        doc_content: dict[str, Any] = dict(parsed)
        doc_content["customUpload"] = True
        doc_content["jobId"] = job.id
        doc_content["filename"] = safe_name
    else:
        doc_content = {
            "name": parsed.get("name") or "",
            "email": parsed.get("email") or "",
            "phone": parsed.get("phone") or "",
            "text": parsed.get("raw_text") or "",
            "raw_text": parsed.get("raw_text") or "",
            "source": "custom-upload",
            "filename": safe_name,
            "parsed_format": fmt,
            "customUpload": True,
            "jobId": job.id,
        }

    storage = get_artifact_storage()
    storage.put(artifact_key, data, content_type=media_type)

    try:
        if kind == "resume":
            latest_r = (
                db.query(Resume)
                .filter(Resume.user_id == user.id, Resume.kind == "tailored")
                .order_by(Resume.version.desc())
                .first()
            )
            version = (latest_r.version + 1) if latest_r else 1
            row: Resume | CoverLetter = Resume(
                id=doc_id,
                user_id=user.id,
                profile_id=pid,
                kind="tailored",
                version=version,
                job_id=job.id,
                approved=False,
                content=doc_content,
                pdf_artifact_key=artifact_key if fmt == "pdf" else None,
                docx_artifact_key=artifact_key if fmt == "docx" else None,
            )
        else:
            latest_c = (
                db.query(CoverLetter)
                .filter(CoverLetter.user_id == user.id, CoverLetter.kind == "tailored")
                .order_by(CoverLetter.version.desc())
                .first()
            )
            version = (latest_c.version + 1) if latest_c else 1
            row = CoverLetter(
                id=doc_id,
                user_id=user.id,
                profile_id=pid,
                kind="tailored",
                version=version,
                job_id=job.id,
                approved=False,
                content=doc_content,
                pdf_artifact_key=artifact_key if fmt == "pdf" else None,
                docx_artifact_key=artifact_key if fmt == "docx" else None,
            )
        db.add(row)
        write_audit(
            db,
            actor=f"user:{user.id}",
            action=f"{kind}.custom_uploaded",
            entity_type=kind,
            entity_id=doc_id,
            user_id=user.id,
            details={
                "job_id": job.id,
                "profile_id": pid,
                "kind": "tailored",
                "version": version,
                "filename": safe_name,
                "artifact_key": artifact_key,
                "sizeBytes": len(data),
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        try:
            storage.delete(artifact_key)
        except (OSError, ValueError, NotImplementedError):
            pass
        raise

    return CustomJobDocumentOut(
        id=doc_id,
        kind=kind,
        jobId=job.id,
        filename=safe_name,
        artifactKey=artifact_key,
        content=doc_content,
    )


@router.post("/api/v1/resumes/generate-master", response_model=GenerateMasterResumeOut)
def generate_master_resume_endpoint(
    body: GenerateMasterResumeIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.write")),
):
    """Build or polish a strictly grounded master resume JSON from raw career notes."""
    if body.profileId:
        profile = db.query(Profile).filter(Profile.id == body.profileId, Profile.user_id == user.id).first()
        if not profile:
            raise HTTPException(status_code=404, detail="Profile not found")
    else:
        profile = get_or_create_active_profile(db, user.id)

    content, used_llm, builder_notes = generate_master_resume(
        db,
        user,
        notes=body.notes,
        target_role=body.targetRole,
        existing_content=body.existingContent,
        profile=profile,
    )

    resume_id: str | None = None
    if body.saveAsDraft:
        version = next_master_version(db, user.id, profile.id)
        draft = Resume(
            id=str(uuid.uuid4()),
            user_id=user.id,
            profile_id=profile.id,
            kind="master",
            version=version,
            approved=False,
            content=content,
        )
        db.add(draft)
        resume_id = draft.id
        publish(
            "resume.updated",
            {
                "resume_id": draft.id,
                "user_id": user.id,
                "kind": "master",
                "version": version,
                "db": db,
            },
        )
        write_audit(
            db,
            actor=f"user:{user.id}",
            action="resume.master_generated",
            entity_type="resume",
            entity_id=draft.id,
            user_id=user.id,
            details={
                "profile_id": profile.id,
                "version": version,
                "used_llm": used_llm,
                "saved_as_draft": True,
            },
        )
        db.commit()
        db.refresh(draft)
    else:
        write_audit(
            db,
            actor=f"user:{user.id}",
            action="resume.master_generated",
            entity_type="profile",
            entity_id=profile.id,
            user_id=user.id,
            details={
                "profile_id": profile.id,
                "used_llm": used_llm,
                "saved_as_draft": False,
            },
        )
        db.commit()

    return GenerateMasterResumeOut(
        resumeId=resume_id,
        content=content,
        usedLlm=used_llm,
        notes=builder_notes,
    )


@router.post("/api/v1/cover-letters/generate-master", response_model=GenerateMasterCoverOut)
def generate_master_cover_endpoint(
    body: GenerateMasterCoverIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("resume", "resume.write")),
):
    """Generate a strictly grounded master cover letter from notes or the stored master resume."""
    profile = None
    if body.profileId:
        profile = (
            db.query(Profile)
            .filter(Profile.id == body.profileId, Profile.user_id == user.id)
            .first()
        )
        if not profile:
            raise HTTPException(status_code=404, detail="Profile not found")
    else:
        profile = get_active_profile(db, user.id)

    notes = body.notes.strip()
    master_content: dict[str, Any] | None = None
    if not notes:
        master_resume = get_active_master_resume(db, str(user.id), body.profileId)
        if not master_resume or not isinstance(master_resume.content, dict):
            raise HTTPException(status_code=400, detail="No master resume found. Upload or build a master resume first.")
        master_content = master_resume.content
        notes = master_resume_to_cover_notes(master_content)
        if not notes:
            raise HTTPException(status_code=400, detail="Master resume has no content to generate a cover letter from.")
    existing_master_cover = get_active_master_cover_letter(
        db, str(user.id), profile_id=profile.id if profile else body.profileId
    )
    existing_master_cover_text = (
        str((existing_master_cover.content or {}).get("text") or "").strip() or None
        if existing_master_cover and isinstance(existing_master_cover.content, dict)
        else None
    )
    cover_result = generate_master_cover_letter(
        db,
        user,
        notes=notes,
        target_role=body.targetRole,
        company=body.company,
        tone=body.tone,
        profile=profile,
        master_content=master_content,
        master_cover=existing_master_cover_text,
        return_dict=True,
    )
    if isinstance(cover_result, dict):
        content = str(cover_result["cover_letter"])
        used_llm = bool(cover_result["used_llm"])
        violations = cover_result.get("violations")
        early_exit_reason = cover_result.get("early_exit_reason")
    else:
        content, used_llm = cover_result
        violations = []
        early_exit_reason = None
    cover_out: CoverLetterOut | None = None
    cover_id: str | None = None
    if body.saveAsDraft:
        if profile is None:
            profile = get_or_create_active_profile(db, user.id)
        version = next_master_cover_version(db, str(user.id), profile.id)
        row = CoverLetter(
            id=str(uuid.uuid4()),
            user_id=user.id,
            profile_id=profile.id,
            kind="master",
            version=version,
            approved=False,
            content={"text": content, "tone": body.tone or "professional", "source": "master-builder"},
        )
        db.add(row)
        db.flush()
        cover_id = row.id
        write_audit(
            db,
            actor=f"user:{user.id}",
            action="cover_letter.master_generated",
            entity_type="cover_letter",
            entity_id=row.id,
            user_id=user.id,
            details={
                "used_llm": used_llm,
                "tone": body.tone or "professional",
                "profile_id": profile.id,
                "version": version,
                "saved_as_draft": True,
                "violations": violations,
                "early_exit_reason": early_exit_reason,
            },
        )
        db.commit()
        db.refresh(row)
        cover_out = _cover_out(row)
    else:
        write_audit(
            db,
            actor=f"user:{user.id}",
            action="cover_letter.master_generated",
            entity_type="cover_letter",
            entity_id=str(user.id),
            user_id=user.id,
            details={
                "used_llm": used_llm,
                "tone": body.tone or "professional",
                "saved_as_draft": False,
                "violations": violations,
                "early_exit_reason": early_exit_reason,
            },
        )
        db.commit()
    return GenerateMasterCoverOut(
        content=content,
        usedLlm=used_llm,
        coverLetterId=cover_id,
        coverLetter=cover_out,
        violations=list(violations or []),
        earlyExitReason=early_exit_reason,
    )
