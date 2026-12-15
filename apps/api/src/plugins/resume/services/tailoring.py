"""Tailoring services — evidence-grounded resume & cover-letter tailoring (no fabrication)."""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ....core.audit import write_audit
from ....core.profiles import get_active_master_resume, get_active_profile, list_profiles_for_user
from ....core.redaction import redact_text
from ....models.models import CoverLetter, Job, Profile, Resume, TailoringArtifact, TailoringRun
from ....services.matching import ats_score, canonical_skill, extract_skills_from_text
from .document_tailor import run_cover_letter_tailor_pipeline, run_resume_tailor_pipeline
from .recruiter_review import build_deterministic_recruiter_review


def _flatten(content: dict[str, Any]) -> str:
    parts: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str):
            parts.append(value)

    walk(content or {})
    return "\n".join(parts)


def _resolve_master_resume(
    db: Session,
    user: Any,
    resume_id: str | None = None,
    profile_id: str | None = None,
) -> Resume | None:
    if resume_id:
        return (
            db.query(Resume)
            .filter(Resume.id == resume_id, Resume.user_id == user.id)
            .first()
        )
    return get_active_master_resume(db, user.id, profile_id=profile_id)


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload if payload is not None else {}, sort_keys=True, separators=(",", ":"), default=str)


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _source_fingerprint(
    master_content: dict[str, Any],
    job: Job,
    *,
    master_cover_content: dict[str, Any] | None = None,
) -> str:
    seed: dict[str, Any] = {
        "job_id": job.id,
        "job_title": job.title or "",
        "job_company": job.company or "",
        "job_description": job.description or "",
        "master": master_content or {},
    }
    if master_cover_content is not None:
        seed["master_cover"] = master_cover_content
    return _sha256_hex(_canonical_json(seed))


def _record_tailoring_run_failure(
    db: Session,
    user: Any,
    job: Job,
    profile_id: str | None,
    *,
    kind: str,
    source_fingerprint: str | None,
    result: dict[str, Any],
    error_message: str,
    started_at: datetime,
) -> TailoringRun:
    run = TailoringRun(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        profile_id=profile_id,
        kind=kind,
        status="failed",
        source_fingerprint=source_fingerprint,
        judge_score=result.get("judgeScore"),
        ats_before=result.get("atsBefore"),
        ats_after=result.get("atsAfter") if result.get("atsAfter") is not None else result.get("ats_score"),
        error_message=redact_text(error_message),
        started_at=started_at,
        finished_at=datetime.now(UTC),
    )
    db.add(run)
    db.commit()
    return run


def _record_tailoring_run_success(
    db: Session,
    user: Any,
    job: Job,
    profile_id: str | None,
    *,
    kind: str,
    source_fingerprint: str | None,
    content: dict[str, Any],
    result: dict[str, Any],
    artifact_key: str | None,
    started_at: datetime,
) -> tuple[TailoringRun, TailoringArtifact]:
    run = TailoringRun(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        profile_id=profile_id,
        kind=kind,
        status="ready",
        source_fingerprint=source_fingerprint,
        judge_score=result.get("judgeScore"),
        ats_before=result.get("atsBefore"),
        ats_after=result.get("atsAfter") if result.get("atsAfter") is not None else result.get("ats_score"),
        error_message=None,
        started_at=started_at,
        finished_at=datetime.now(UTC),
    )
    db.add(run)
    db.flush()
    latest_art = (
        db.query(TailoringArtifact)
        .filter(
            TailoringArtifact.user_id == user.id,
            TailoringArtifact.job_id == job.id,
            TailoringArtifact.kind == kind,
        )
        .order_by(TailoringArtifact.version.desc())
        .first()
    )
    next_version = (latest_art.version + 1) if latest_art else 1
    canonical = _canonical_json(content)
    artifact = TailoringArtifact(
        id=str(uuid.uuid4()),
        run_id=run.id,
        user_id=user.id,
        job_id=job.id,
        version=next_version,
        kind=kind,
        content_json=canonical,
        sha256=_sha256_hex(canonical),
        artifact_key=artifact_key,
    )
    db.add(artifact)
    return run, artifact


def list_tailoring_runs_for_job(db: Session, user: Any, job_id: str) -> list[dict[str, Any]]:
    runs = (
        db.query(TailoringRun)
        .filter(TailoringRun.user_id == user.id, TailoringRun.job_id == job_id)
        .order_by(TailoringRun.created_at.desc(), TailoringRun.id.desc())
        .all()
    )
    if not runs:
        return []
    run_ids = [r.id for r in runs]
    artifacts = (
        db.query(TailoringArtifact)
        .filter(TailoringArtifact.user_id == user.id, TailoringArtifact.run_id.in_(run_ids))
        .order_by(TailoringArtifact.version.asc(), TailoringArtifact.created_at.asc())
        .all()
    )
    by_run: dict[str, list[dict[str, Any]]] = {}
    for art in artifacts:
        by_run.setdefault(art.run_id, []).append({
            "id": art.id,
            "version": art.version,
            "kind": art.kind,
            "sha256": art.sha256,
            "createdAt": (
                (art.created_at if art.created_at.tzinfo is not None else art.created_at.replace(tzinfo=UTC)).isoformat()
                if art.created_at else None
            ),
        })
    return [
        {
            "id": r.id,
            "jobId": r.job_id,
            "kind": r.kind,
            "status": r.status,
            "sourceFingerprint": r.source_fingerprint,
            "judgeScore": r.judge_score,
            "atsBefore": r.ats_before,
            "atsAfter": r.ats_after,
            "errorMessage": r.error_message,
            "createdAt": (
                (r.created_at if r.created_at.tzinfo is not None else r.created_at.replace(tzinfo=UTC)).isoformat()
                if r.created_at else None
            ),
            "artifacts": by_run.get(r.id, []),
        }
        for r in runs
    ]


def _assert_quality_gate(
    result: dict[str, Any],
    *,
    db: Session | None = None,
    user: Any = None,
    job: Job | None = None,
    profile_id: str | None = None,
    kind: str = "resume",
    source_fingerprint: str | None = None,
    started_at: datetime | None = None,
) -> None:
    qr = result.get("qualityReport") or {}
    if qr and qr.get("publishable") is False:
        remediation = "; ".join(
            f"[{i.get('code')}] {i.get('message')}"
            for i in (qr.get("hard_issues") or [])[:5]
        ) or "Document did not pass the hard quality gates."
        if db is not None and user is not None and job is not None:
            _record_tailoring_run_failure(
                db,
                user,
                job,
                profile_id,
                kind=kind,
                source_fingerprint=source_fingerprint,
                result=result,
                error_message=remediation,
                started_at=started_at or datetime.now(UTC),
            )
        raise HTTPException(
            status_code=422,
            detail={
                "code": "QUALITY_GATE",
                "message": "Document did not pass the hard quality gates",
                "remediation": remediation,
                "qualityReport": qr,
            },
        )


def _persist_tailored_resume(
    db: Session,
    user: Any,
    job: Job,
    master: Resume,
    result: dict[str, Any],
    *,
    source_fingerprint: str | None = None,
    started_at: datetime | None = None,
) -> Resume:
    latest = (
        db.query(Resume)
        .filter(Resume.user_id == user.id, Resume.kind == "tailored")
        .order_by(Resume.version.desc())
        .first()
    )
    version = (latest.version + 1) if latest else 1
    req_for_review = list(result.get("matched") or []) + list(result.get("missing") or [])
    recruiter_rev = build_deterministic_recruiter_review(
        result["content"],
        {
            "title": job.title,
            "company": job.company,
            "description": job.description or "",
            "required_skills": req_for_review,
        },
        judge_score=result.get("judgeScore"),
        grounding_report=result.get("groundingReport"),
        ats_score=result.get("ats_score"),
    )
    row = Resume(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=master.profile_id,
        kind="tailored",
        version=version,
        job_id=job.id,
        approved=False,
        content=result["content"],
        ats_score=result["ats_score"],
        diff_vs_master=result["diff_vs_master"],
        language=result.get("language"),
        judge_score=result.get("judgeScore"),
        judge_feedback=result.get("judgeFeedback"),
        grounding_report=result.get("groundingReport"),
        recruiter_review=recruiter_rev,
    )
    result["recruiterReview"] = recruiter_rev
    db.add(row)
    _record_tailoring_run_success(
        db,
        user,
        job,
        master.profile_id,
        kind="resume",
        source_fingerprint=source_fingerprint or _source_fingerprint(master.content or {}, job),
        content=result["content"],
        result=result,
        artifact_key=row.pdf_artifact_key or row.docx_artifact_key,
        started_at=started_at or datetime.now(UTC),
    )
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="resume.tailored",
        entity_type="resume",
        entity_id=row.id,
        user_id=user.id,
        details={
            "job_id": job.id,
            "ats_score": result["ats_score"],
            "language": result.get("language"),
            "judge_score": result.get("judgeScore"),
            "judge_status": result.get("judgeStatus"),
        },
    )
    db.commit()
    db.refresh(row)
    result["resumeId"] = row.id
    result["version"] = row.version
    return row


def _persist_tailored_cover_letter(
    db: Session,
    user: Any,
    job: Job,
    master: Resume,
    profile_id: str | None,
    result: dict[str, Any],
    *,
    source_fingerprint: str | None = None,
    started_at: datetime | None = None,
) -> CoverLetter:
    latest = (
        db.query(CoverLetter)
        .filter(CoverLetter.user_id == user.id, CoverLetter.kind == "tailored")
        .order_by(CoverLetter.version.desc())
        .first()
    )
    version = (latest.version + 1) if latest else 1
    resolved_profile_id = master.profile_id or profile_id
    row = CoverLetter(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=resolved_profile_id,
        kind="tailored",
        version=version,
        job_id=job.id,
        approved=False,
        content=result["content"],
        language=result.get("language"),
        judge_score=result.get("judgeScore"),
        judge_feedback=result.get("judgeFeedback"),
        grounding_report=result.get("groundingReport"),
    )
    db.add(row)
    _record_tailoring_run_success(
        db,
        user,
        job,
        resolved_profile_id,
        kind="cover_letter",
        source_fingerprint=source_fingerprint or _source_fingerprint(master.content or {}, job),
        content=result["content"],
        result=result,
        artifact_key=row.pdf_artifact_key or row.docx_artifact_key,
        started_at=started_at or datetime.now(UTC),
    )
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="cover_letter.tailored",
        entity_type="cover_letter",
        entity_id=row.id,
        user_id=user.id,
        details={
            "job_id": job.id,
            "profile_id": resolved_profile_id,
            "language": result.get("language"),
            "judge_score": result.get("judgeScore"),
            "judge_status": result.get("judgeStatus"),
        },
    )
    db.commit()
    db.refresh(row)
    result["coverLetterId"] = row.id
    result["profileId"] = resolved_profile_id
    result["jobId"] = job.id
    return row


def ensure_resume_pdf_export(db: Session, user, resume: Resume, profile=None) -> tuple[bytes, str]:
    """Render/cache full V2-formatted resume PDF via doc_export and return (bytes, artifact_key)."""
    from .doc_export import get_or_create_document_export

    data, _mime, _name = get_or_create_document_export(
        db, str(user.id), "resume", resume, "pdf", profile=profile, user=user
    )
    return data, str(resume.pdf_artifact_key or "")


def tailor_resume(master_content: dict, job: dict) -> dict:
    """Deterministic synchronous helper preserved 100% compatible with existing evals."""
    master_text = _flatten(master_content)
    master_lower = master_text.lower()
    job_text = f"{job.get('title', '')} {job.get('description', '')}"
    required = [
        canonical_skill(s)
        for s in (job.get("required_skills") or extract_skills_from_text(job_text))
    ]
    matched = [s for s in required if s in master_lower]
    missing = [s for s in required if s not in master_lower]
    tailored = copy.deepcopy(master_content)
    tailored["tailored_for"] = job.get("title")
    tailored["highlighted_skills"] = matched
    tailored["gaps"] = missing
    diff = []
    if matched:
        diff.append({"field": "highlighted_skills", "before": "", "after": ", ".join(matched)})
    if missing:
        diff.append({"field": "gaps", "before": "", "after": ", ".join(missing)})
    return {
        "content": tailored,
        "diff_vs_master": diff,
        "ats_score": ats_score(len(matched), len(required)),
        "matched": matched,
        "missing": missing,
        "gaps": missing,
    }


def _emit(cb: Callable[[dict[str, Any]], Any] | None, event: dict[str, Any]) -> None:
    if cb is not None:
        cb(event)


def create_tailored_resume(
    db: Session,
    user: Any,
    job: Job,
    resume_id: str | None = None,
    profile_id: str | None = None,
    *,
    language_mode: str = "auto",
    progress_callback: Callable[[dict[str, Any]], Any] | None = None,
    litellm_fn: Any = None,
) -> tuple[Resume, dict[str, Any]]:
    """Run Plan -> Rewrite -> Verify -> Judge pipeline and persist a tailored Resume."""
    master = _resolve_master_resume(db, user, resume_id=resume_id, profile_id=profile_id)
    if not master:
        raise HTTPException(status_code=404, detail="No master resume to tailor from")

    started_at = datetime.now(UTC)
    fp = _source_fingerprint(master.content or {}, job)
    final_result: dict[str, Any] | None = None
    persisted: Resume | None = None
    for event in run_resume_tailor_pipeline(
        db,
        user,
        job,
        master.content or {},
        language_mode=language_mode,
        litellm_fn=litellm_fn,
    ):
        if event.get("stage") == "complete":
            final_result = event.pop("result")
            _assert_quality_gate(
                final_result,
                db=db,
                user=user,
                job=job,
                profile_id=master.profile_id,
                kind="resume",
                source_fingerprint=fp,
                started_at=started_at,
            )
            persisted = _persist_tailored_resume(
                db,
                user,
                job,
                master,
                final_result,
                source_fingerprint=fp,
                started_at=started_at,
            )
            event["resumeId"] = persisted.id
            event["language"] = final_result.get("language")
            event["atsScore"] = final_result.get("ats_score")
            event["judgeScore"] = final_result.get("judgeScore")
            event["judgeStatus"] = final_result.get("judgeStatus")
        _emit(progress_callback, event)

    if persisted is None or final_result is None:  # pragma: no cover — defensive guard
        raise HTTPException(status_code=500, detail="Tailoring pipeline did not finish")
    return persisted, final_result


def get_active_master_cover_letter(
    db: Session,
    user_id: str,
    profile_id: str | None = None,
) -> CoverLetter | None:
    """Return the latest master cover letter strictly scoped to the target or active profile."""
    uid = str(user_id)
    pid: str | None
    if profile_id is not None:
        pid = str(profile_id)
        prof = db.query(Profile).filter(Profile.id == pid, Profile.user_id == uid).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profile not found")
    else:
        prof = get_active_profile(db, uid)
        pid = prof.id if prof else None

    if pid is not None:
        scoped = (
            db.query(CoverLetter)
            .filter(
                CoverLetter.user_id == uid,
                CoverLetter.kind == "master",
                CoverLetter.profile_id == pid,
            )
            .order_by(CoverLetter.version.desc(), CoverLetter.created_at.desc())
            .first()
        )
        if scoped is not None:
            return scoped

    profiles = list_profiles_for_user(db, uid)
    is_primary_profile = not profiles or (pid is not None and profiles[0].id == pid)
    if is_primary_profile:
        return (
            db.query(CoverLetter)
            .filter(
                CoverLetter.user_id == uid,
                CoverLetter.kind == "master",
                CoverLetter.profile_id.is_(None),
            )
            .order_by(CoverLetter.version.desc(), CoverLetter.created_at.desc())
            .first()
        )
    return None


def next_master_cover_version(db: Session, user_id: str, profile_id: str) -> int:
    uid = str(user_id)
    latest = (
        db.query(CoverLetter)
        .filter(
            CoverLetter.user_id == uid,
            CoverLetter.kind == "master",
            CoverLetter.profile_id == profile_id,
        )
        .order_by(CoverLetter.version.desc())
        .first()
    )
    if latest is not None:
        return int(latest.version) + 1
    profiles = list_profiles_for_user(db, uid)
    if not profiles or profiles[0].id == profile_id:
        legacy = (
            db.query(CoverLetter)
            .filter(
                CoverLetter.user_id == uid,
                CoverLetter.kind == "master",
                CoverLetter.profile_id.is_(None),
            )
            .order_by(CoverLetter.version.desc())
            .first()
        )
        if legacy is not None:
            return int(legacy.version) + 1
    return 1


def create_tailored_cover_letter(
    db: Session,
    user: Any,
    job: Job,
    resume_id: str | None = None,
    profile_id: str | None = None,
    *,
    language_mode: str = "auto",
    progress_callback: Callable[[dict[str, Any]], Any] | None = None,
    litellm_fn: Any = None,
) -> tuple[CoverLetter, dict[str, Any]]:
    """Generate and persist an evidence-grounded CoverLetter for ``job``."""
    master = _resolve_master_resume(db, user, resume_id=resume_id, profile_id=profile_id)
    if not master:
        raise HTTPException(status_code=404, detail="No master resume to tailor cover letter from")

    resolved_profile_id = master.profile_id or profile_id
    master_cover_row = get_active_master_cover_letter(
        db, str(user.id), profile_id=resolved_profile_id
    )

    started_at = datetime.now(UTC)
    fp = _source_fingerprint(
        master.content or {},
        job,
        master_cover_content=master_cover_row.content if master_cover_row else None,
    )
    _emit(
        progress_callback,
        {
            "stage": "plan",
            "status": "completed",
            "detail": f"Preparing grounded cover letter for {job.title} at {job.company}.",
            "progress": 20,
        },
    )
    _emit(
        progress_callback,
        {
            "stage": "rewrite",
            "status": "running",
            "detail": "Drafting cover letter from master resume evidence…",
            "progress": 45,
        },
    )
    result = run_cover_letter_tailor_pipeline(
        db,
        user,
        job,
        master.content or {},
        master_cover_content=master_cover_row.content if master_cover_row else None,
        language_mode=language_mode,
        litellm_fn=litellm_fn,
    )
    _emit(
        progress_callback,
        {
            "stage": "verify",
            "status": "completed",
            "detail": result["groundingReport"]["summary"],
            "progress": 75,
        },
    )
    _emit(
        progress_callback,
        {
            "stage": "judge",
            "status": result.get("judgeStatus", "deterministic"),
            "detail": "Semantic quality check completed.",
            "progress": 90,
            "judgeScore": result.get("judgeScore"),
        },
    )
    _assert_quality_gate(
        result,
        db=db,
        user=user,
        job=job,
        profile_id=resolved_profile_id,
        kind="cover_letter",
        source_fingerprint=fp,
        started_at=started_at,
    )
    row = _persist_tailored_cover_letter(
        db,
        user,
        job,
        master,
        profile_id,
        result,
        source_fingerprint=fp,
        started_at=started_at,
    )
    _emit(
        progress_callback,
        {
            "stage": "complete",
            "status": "completed",
            "detail": "Tailored cover letter ready.",
            "progress": 100,
            "coverLetterId": row.id,
            "language": result.get("language"),
            "judgeScore": result.get("judgeScore"),
            "judgeStatus": result.get("judgeStatus"),
        },
    )
    return row, result


def stream_tailor_job_events(
    db: Session,
    user: Any,
    job: Job,
    resume_id: str | None = None,
    profile_id: str | None = None,
    language_mode: str = "auto",
    include_cover_letter: bool = False,
    *,
    litellm_fn: Any = None,
) -> Iterator[dict[str, Any]]:
    """Yield SSE progress events across Plan -> Rewrite -> Verify -> Judge -> Complete."""
    try:
        master = _resolve_master_resume(db, user, resume_id=resume_id, profile_id=profile_id)
        if not master:
            yield {
                "stage": "error",
                "status": "failed",
                "detail": "No master resume to tailor from",
                "progress": 0,
            }
            return

        resume_row: Resume | None = None
        resume_result: dict[str, Any] | None = None
        started_at = datetime.now(UTC)
        fp = _source_fingerprint(master.content or {}, job)

        for event in run_resume_tailor_pipeline(
            db,
            user,
            job,
            master.content or {},
            language_mode=language_mode,
            litellm_fn=litellm_fn,
        ):
            if event.get("stage") == "complete":
                resume_result = event.pop("result")
                qr = resume_result.get("qualityReport") or {}
                if qr and qr.get("publishable") is False:
                    remediation = "; ".join(
                        f"[{i.get('code')}] {i.get('message')}"
                        for i in (qr.get("hard_issues") or [])[:5]
                    ) or "Document did not pass the hard quality gates."
                    _record_tailoring_run_failure(
                        db,
                        user,
                        job,
                        master.profile_id,
                        kind="resume",
                        source_fingerprint=fp,
                        result=resume_result,
                        error_message=remediation,
                        started_at=started_at,
                    )
                    yield {
                        "stage": "error",
                        "code": "QUALITY_GATE",
                        "status": "failed",
                        "detail": remediation,
                        "qualityReport": qr,
                        "progress": 100,
                    }
                    return
                if include_cover_letter:
                    # Persist the resume only after the cover letter also succeeds — no
                    # partial save or "Resume tailored" audit when the cover fails.
                    continue
                resume_row = _persist_tailored_resume(
                    db,
                    user,
                    job,
                    master,
                    resume_result,
                    source_fingerprint=fp,
                    started_at=started_at,
                )
                event["resumeId"] = resume_row.id
                event["language"] = resume_result.get("language")
                event["atsScore"] = resume_result.get("ats_score")
                event["atsBefore"] = resume_result.get("atsBefore")
                event["atsAfter"] = resume_result.get("atsAfter")
                event["judgeScore"] = resume_result.get("judgeScore")
                event["judgeStatus"] = resume_result.get("judgeStatus")
                event["groundingReport"] = resume_result.get("groundingReport")
                event["qualityReport"] = resume_result.get("qualityReport")
            elif include_cover_letter and isinstance(event.get("progress"), int):
                event["progress"] = min(65, int(event["progress"] * 0.65))
            yield event

        if include_cover_letter and resume_result is not None:
            cover_events: list[dict[str, Any]] = []
            cover_row, cover_result = create_tailored_cover_letter(
                db,
                user,
                job,
                resume_id=resume_id,
                profile_id=profile_id,
                language_mode=language_mode,
                progress_callback=cover_events.append,
                litellm_fn=litellm_fn,
            )
            resume_row = _persist_tailored_resume(
                db,
                user,
                job,
                master,
                resume_result,
                source_fingerprint=fp,
                started_at=started_at,
            )
            for c_ev in cover_events:
                if c_ev.get("stage") == "complete":
                    c_ev["resumeId"] = resume_row.id
                    c_ev["coverLetterId"] = cover_row.id
                    c_ev["language"] = resume_result.get("language")
                    c_ev["atsScore"] = resume_result.get("ats_score")
                    c_ev["atsBefore"] = resume_result.get("atsBefore")
                    c_ev["atsAfter"] = resume_result.get("atsAfter")
                    c_ev["judgeScore"] = resume_result.get("judgeScore")
                    c_ev["judgeStatus"] = resume_result.get("judgeStatus")
                    c_ev["groundingReport"] = resume_result.get("groundingReport")
                    c_ev["qualityReport"] = resume_result.get("qualityReport")
                    c_ev["coverJudgeScore"] = cover_result.get("judgeScore")
                    c_ev["coverJudgeStatus"] = cover_result.get("judgeStatus")
                elif isinstance(c_ev.get("progress"), int):
                    c_ev["progress"] = 65 + int(c_ev["progress"] * 0.3)
                yield c_ev
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and exc.detail.get("code") == "QUALITY_GATE":
            yield {
                "stage": "error",
                "code": "QUALITY_GATE",
                "status": "failed",
                "detail": str(exc.detail.get("remediation") or exc.detail.get("message") or "QUALITY_GATE"),
                "qualityReport": exc.detail.get("qualityReport"),
                "progress": 100,
            }
            return
        yield {
            "stage": "error",
            "status": "failed",
            "detail": redact_text(str(exc.detail)) or type(exc).__name__,
            "progress": 0,
        }
    except Exception as exc:  # noqa: BLE001 — yield scrubbed error event rather than breaking SSE
        yield {
            "stage": "error",
            "status": "failed",
            "detail": redact_text(str(exc)) or type(exc).__name__,
            "progress": 0,
        }


def patch_resume_bullet_in_db(
    db: Session,
    user: Any,
    *,
    new_text: str,
    resume_id: str | None = None,
    job_id: str | None = None,
    experience_index: int = 0,
    bullet_index: int = 0,
) -> tuple[Resume, dict[str, Any]]:
    """Surgically patch one resume bullet with fact_provenance grounding against master."""
    from .bullet_patcher import BULLET, Block, normalize_block_text
    from .fact_provenance import (
        build_ground_corpus,
        find_ungrounded_facts,
        flatten_structured_text,
        sanitize_text_injections,
        summarize,
    )

    uid = str(user.id)
    target: Resume | None = None
    if resume_id:
        target = db.query(Resume).filter(Resume.id == str(resume_id), Resume.user_id == uid).first()
    elif job_id:
        target = (
            db.query(Resume)
            .filter(Resume.user_id == uid, Resume.job_id == str(job_id), Resume.kind == "tailored")
            .order_by(Resume.version.desc(), Resume.created_at.desc())
            .first()
        )
    if target is None:
        target = (
            db.query(Resume)
            .filter(Resume.user_id == uid, Resume.kind == "tailored")
            .order_by(Resume.version.desc(), Resume.created_at.desc())
            .first()
        ) or get_active_master_resume(db, uid)
    if target is None:
        raise ValueError("No resume found to patch.")

    master = get_active_master_resume(db, uid, profile_id=target.profile_id) or target
    master_text = flatten_structured_text(master.content or {})
    job = db.query(Job).filter(Job.id == target.job_id).first() if target.job_id else None

    clean_text, inj = sanitize_text_injections(new_text)
    if inj or not clean_text:
        raise ValueError("Replacement text contains disallowed control tags or is empty.")

    normalized = normalize_block_text(Block.make("resume", BULLET, bullet_index, "- item", 0), clean_text)
    bullet_clean = normalized.lstrip("*-+ ").strip()

    corpus = build_ground_corpus(
        master_resume=master_text,
        job_title=getattr(job, "title", "") or "",
        job_company=getattr(job, "company", "") or "",
        profile={},
    )
    prov = find_ungrounded_facts(bullet_clean, corpus)
    if prov["total"] > 0:
        raise ValueError(f"Ungrounded facts in bullet patch: {summarize(prov)}")

    updated_content = copy.deepcopy(target.content or {})
    exp = updated_content.get("experience")
    if not isinstance(exp, list) or experience_index < 0 or experience_index >= len(exp):
        raise ValueError(f"experience_index {experience_index} out of range.")
    entry = exp[experience_index]
    if not isinstance(entry, dict):
        raise TypeError(f"experience[{experience_index}] is not a structured role entry.")

    bullets = list(entry.get("bullets") or [])
    if not bullets and entry.get("detail"):
        bullets = [str(entry["detail"]).strip()]
    if bullet_index < 0 or bullet_index >= len(bullets):
        raise ValueError(f"bullet_index {bullet_index} out of range (role has {len(bullets)} bullets).")

    old_bullet = str(bullets[bullet_index])
    old_joined = " ".join(str(b).strip() for b in (entry.get("bullets") or []) if str(b).strip())
    bullets[bullet_index] = bullet_clean
    entry["bullets"] = bullets
    if isinstance(entry.get("detail"), str) and entry["detail"].strip() == old_joined:
        entry.pop("detail", None)
    target.content = updated_content
    target.pdf_artifact_key = None
    target.docx_artifact_key = None
    write_audit(
        db,
        actor=f"user:{uid}",
        action="resume.bullet_patched",
        entity_type="resume",
        entity_id=target.id,
        user_id=uid,
        details={"experience_index": experience_index, "bullet_index": bullet_index},
    )
    db.commit()
    db.refresh(target)
    return target, {
        "resumeId": target.id,
        "experienceIndex": experience_index,
        "bulletIndex": bullet_index,
        "before": old_bullet,
        "after": bullet_clean,
    }
