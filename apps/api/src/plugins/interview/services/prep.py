"""Interview Prep Pack builder — grounded in stored Application, Job, and Resume evidence.

Isolated strictly inside plugins/interview: imports only core, models, and
core-owned services (never other plugins).
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ....core.audit import write_audit
from ....core.profiles import get_active_master_resume
from ....models.models import Application, InterviewPrep, Job, JobSkill, Resume, Skill
from ....services.matching import canonical_skill, extract_skills_from_text, match_score

_CATEGORIES = frozenset(
    {"technical", "system-design", "behavioral", "concern-defense", "role-specific"}
)
_METADATA_SKIP_KEYS = frozenset(
    {
        "gaps",
        "missing",
        "groundingReport",
        "judgeFeedback",
        "recruiterReview",
        "tailored_for",
        "language",
    }
)


_SKILL_GAP_SLUG_RE = re.compile(r"['\"]?skill-gap:([A-Za-z0-9_+.#-]+)['\"]?", re.IGNORECASE)


def _humanize_concern_area(area: str) -> str:
    clean = (area or "").strip()
    if clean.startswith("skill-gap:"):
        skill = clean.split(":", 1)[1].strip()
        return f"the {skill} experience gap" if skill else "skill gap"
    mapping = {
        "scope-seniority": "step-up in ownership and scope",
        "impact-quantification": "quantifiable production metrics",
        "grounding-cleanup": "claim verification",
        "domain-ramp": "domain-specific scale and trade-offs",
        "production-depth": "production reliability and trade-offs",
    }
    return mapping.get(clean, clean.replace("-", " "))


def _flatten_resume_text(content: Any) -> str:
    parts: list[str] = []

    def _walk(v: Any) -> None:
        if isinstance(v, dict):
            for k, val in v.items():
                if k in _METADATA_SKIP_KEYS:
                    continue
                _walk(val)
        elif isinstance(v, list):
            for item in v:
                _walk(item)
        elif isinstance(v, str) and v.strip():
            parts.append(v.strip())

    _walk(content)
    return "\n".join(parts)


def _resolve_resume_for_application(db: Session, user_id: str, app: Application) -> Resume | None:
    linked: Resume | None = None
    if getattr(app, "resume_id", None):
        linked = (
            db.query(Resume)
            .filter(Resume.id == app.resume_id, Resume.user_id == user_id)
            .first()
        )
        if linked is not None and (linked.kind == "tailored" or linked.recruiter_review):
            return linked

    if getattr(app, "job_id", None):
        tailored = (
            db.query(Resume)
            .filter(
                Resume.user_id == user_id,
                Resume.job_id == app.job_id,
                Resume.kind == "tailored",
            )
            .order_by(Resume.version.desc(), Resume.updated_at.desc())
            .first()
        )
        if tailored is not None:
            return tailored

    if linked is not None:
        return linked

    return get_active_master_resume(db, user_id, profile_id=getattr(app, "profile_id", None))


def _job_skills(db: Session, job: Job | None) -> list[str]:
    if job is None:
        return []
    req = [
        canonical_skill(r[0])
        for r in db.query(Skill.name)
        .join(JobSkill, JobSkill.skill_id == Skill.id)
        .filter(JobSkill.job_id == job.id)
        .all()
    ]
    if req:
        return req
    return extract_skills_from_text(f"{job.title} {job.description or ''}")


def _extract_resume_skills(content: dict[str, Any], resume_text: str) -> list[str]:
    raw = [str(s).strip() for s in (content.get("skills") or []) if str(s).strip()]
    raw.extend(str(s).strip() for s in (content.get("highlighted_skills") or []) if str(s).strip())
    raw.extend(extract_skills_from_text(resume_text))
    dedup: list[str] = []
    seen: set[str] = set()
    for s in raw:
        c = canonical_skill(s)
        if c and c not in seen:
            seen.add(c)
            dedup.append(c)
    return dedup


def _build_concerns(
    recruiter_review: dict[str, Any] | None,
    *,
    matched: list[str],
    missing: list[str],
) -> list[dict[str, Any]]:
    if recruiter_review and isinstance(recruiter_review.get("concerns"), list):
        out: list[dict[str, Any]] = []
        for item in recruiter_review["concerns"]:
            if isinstance(item, dict) and item.get("detail"):
                out.append(
                    {
                        "area": str(item.get("area") or "screening-probe"),
                        "severity": str(item.get("severity") or "medium"),
                        "detail": str(item["detail"]),
                        "defenseStrategy": str(item.get("defenseStrategy") or ""),
                    }
                )
        if out:
            return out

    anchor = ", ".join(matched[:2]) if matched else "core software experience"
    concerns: list[dict[str, Any]] = []
    for idx, gap in enumerate(missing[:4]):
        concerns.append(
            {
                "area": f"skill-gap:{gap}",
                "severity": "high" if idx == 0 and not matched else "medium",
                "detail": f"Listing requests '{gap}', which is absent from your resume.",
                "defenseStrategy": (
                    f"State honestly that {gap} is not in recent production work; connect "
                    f"your hands-on delivery in {anchor} and concrete ramp-up steps."
                ),
            }
        )
    if not concerns:
        concerns.append(
            {
                "area": "production-depth",
                "severity": "low",
                "detail": "Stack matches cleanly; interviewers will test scale, reliability, and trade-offs.",
                "defenseStrategy": f"Prepare concrete examples from {anchor} showing failure handling and metrics.",
            }
        )
    return concerns


def _recruiter_summary(recruiter_review: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(recruiter_review, dict):
        return None
    return {
        "trustScore": recruiter_review.get("trustScore"),
        "verdict": recruiter_review.get("verdict"),
        "whyMe": list(recruiter_review.get("whyMe") or [])[:5],
        "summary": str(recruiter_review.get("summary") or ""),
    }


def _build_prep_questions(
    *,
    recruiter_review: dict[str, Any] | None,
    concerns: list[dict[str, Any]],
    matched: list[str],
    job: Job | None,
    resume_content: dict[str, Any],
) -> list[dict[str, Any]]:
    questions: list[dict[str, Any]] = []
    seen_q: set[str] = set()
    seen_flags: set[str] = set()

    def _add(
        question: str,
        category: str,
        suggested_answer: str,
        *,
        concern_flag: str | None = None,
        source: str = "interview-prep",
    ) -> None:
        q_clean = question.strip()
        q_low = q_clean.lower()
        if not q_clean or q_low in seen_q:
            return
        if concern_flag:
            flag_low = concern_flag.strip().lower()
            if flag_low in seen_flags:
                return
            seen_flags.add(flag_low)
        seen_q.add(q_low)
        questions.append(
            {
                "question": q_clean,
                "category": category if category in _CATEGORIES else "technical",
                "suggestedAnswer": suggested_answer.strip(),
                "concernFlag": concern_flag,
                "source": source,
            }
        )

    if recruiter_review and isinstance(recruiter_review.get("predictedQuestions"), list):
        for pq in recruiter_review["predictedQuestions"]:
            if isinstance(pq, dict) and pq.get("question"):
                q_text = _SKILL_GAP_SLUG_RE.sub(r"the \1 experience gap", str(pq["question"]))
                _add(
                    q_text,
                    str(pq.get("category") or "technical"),
                    str(pq.get("suggestedAnswer") or ""),
                    concern_flag=str(pq["concernFlag"]) if pq.get("concernFlag") else None,
                    source=str(pq.get("source") or "recruiter-review"),
                )

    title = getattr(job, "title", None) or "this role"
    company = getattr(job, "company", None) or "the company"
    exp = [e for e in (resume_content.get("experience") or []) if isinstance(e, dict)]
    lead_exp = exp[0] if exp else {}
    lead_role = str(lead_exp.get("role") or lead_exp.get("title") or "your recent role").strip()
    lead_company = str(lead_exp.get("company") or "your previous team").strip()
    lead_detail = str(
        lead_exp.get("detail") or (lead_exp.get("bullets") or [""])[0] or "your verified resume projects"
    ).strip()

    for skill in matched[:2]:
        _add(
            f"Deep-dive on {skill}: what production bottlenecks did you solve using {skill} at {lead_company}?",
            "technical",
            f"Ground your answer strictly in {lead_role} at {lead_company}: {lead_detail}.",
            source="master-resume",
        )

    _add(
        f"System design for {title} at {company}: how would you architect a fault-tolerant workflow in {', '.join(matched[:3]) or 'your stack'}?",
        "system-design",
        f"Discuss data flow, failure retries, idempotency, and tests using patterns from {lead_company}.",
        source="job-listing",
    )

    _add(
        f"Behavioral STAR: describe a high-stakes bug or deadline during your time as {lead_role} at {lead_company}.",
        "behavioral",
        f"Stay anchored on real actions and measured outcomes from {lead_company} ({lead_detail}).",
        source="master-resume",
    )

    for c in concerns[:2]:
        area = str(c.get("area") or "")
        _add(
            f"How would you address {_humanize_concern_area(area)} when ramping into {title}?",
            "concern-defense",
            str(c.get("defenseStrategy") or ""),
            concern_flag=area,
            source="recruiter-review" if recruiter_review else "gap-analysis",
        )

    _add(
        f"How do you prioritize reliability vs speed in your first quarter as {title}?",
        "role-specific",
        "Explain establishing automated test/lint baselines first, shipping incremental milestones, and clarifying SLA targets.",
        source="job-listing",
    )

    return questions


def _build_company_research(job: Job | None, req_skills: list[str]) -> str:
    if job is None:
        return (
            "No stored job listing linked to this application. "
            "External web research was not run; add role details before the interview."
        )
    work_mode = "Remote" if getattr(job, "remote", False) else (job.location or "Location unspecified")
    parts = [
        f"Company: {job.company}",
        f"Role: {job.title} ({work_mode})",
    ]
    if getattr(job, "industry", None):
        parts.append(f"Industry: {job.industry}")
    if req_skills:
        parts.append(f"Listed stack requirements: {', '.join(req_skills[:8])}")
    desc_snippet = (job.description or "").strip().replace("\n", " ")[:320]
    if desc_snippet:
        parts.append(f"Listing excerpt: {desc_snippet}")
    parts.append(
        "External web research was not run; summary above reflects stored listing fields only."
    )
    return " | ".join(parts)


def _needs_upgrade(
    prep: InterviewPrep,
    *,
    refresh: bool,
    recruiter_review: dict[str, Any] | None,
) -> bool:
    if refresh:
        return True
    qs = prep.questions or []
    if len(qs) < 5:
        return True
    if not (prep.company_research or "").strip():
        return True
    if recruiter_review:
        existing_texts = {str(q.get("question") or "").strip().lower() for q in qs if isinstance(q, dict)}
        for pq in recruiter_review.get("predictedQuestions") or []:
            if (
                isinstance(pq, dict)
                and pq.get("question")
                and str(pq["question"]).strip().lower() not in existing_texts
            ):
                return True
    return False


def get_or_build_interview_prep(
    db: Session,
    user: Any,
    application_id: str,
    *,
    refresh: bool = False,
) -> dict[str, Any]:
    """Return existing rich InterviewPrep pack or generate/upgrade it cleanly."""
    app = (
        db.query(Application)
        .filter(Application.id == str(application_id), Application.user_id == user.id)
        .first()
    )
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")

    job = db.query(Job).filter(Job.id == app.job_id).first()
    resume = _resolve_resume_for_application(db, user.id, app)
    raw_rr = getattr(resume, "recruiter_review", None) if resume is not None else None
    recruiter_review = dict(raw_rr) if isinstance(raw_rr, dict) else None

    resume_content = resume.content if (resume is not None and isinstance(resume.content, dict)) else {}
    resume_text = _flatten_resume_text(resume_content)
    req_skills = _job_skills(db, job)
    cand_skills = _extract_resume_skills(resume_content, resume_text)
    _, matched, missing = match_score(req_skills, cand_skills)

    concerns = _build_concerns(recruiter_review, matched=matched, missing=missing)
    rr_summary = _recruiter_summary(recruiter_review)

    existing = (
        db.query(InterviewPrep)
        .filter(InterviewPrep.application_id == app.id, InterviewPrep.user_id == user.id)
        .first()
    )
    if existing is not None and not _needs_upgrade(
        existing, refresh=refresh, recruiter_review=recruiter_review
    ):
        return {
            "applicationId": app.id,
            "resumeId": resume.id if resume else None,
            "questions": existing.questions or [],
            "companyResearch": existing.company_research or "",
            "questionsToAsk": existing.questions_to_ask or [],
            "checklist": existing.checklist or [],
            "concerns": concerns,
            "recruiterReviewSummary": rr_summary,
        }

    questions = _build_prep_questions(
        recruiter_review=recruiter_review,
        concerns=concerns,
        matched=matched,
        job=job,
        resume_content=resume_content,
    )
    company_research = _build_company_research(job, req_skills)
    title = getattr(job, "title", None) or "this role"
    company = getattr(job, "company", None) or "the team"
    focus_concern = _humanize_concern_area(concerns[0]["area"]) if concerns else "onboarding"
    walkthrough_skills = ", ".join(matched[:3]) if matched else "your verified past experience"
    stack_question_topic = ", ".join(matched[:3]) if matched else "the team's production stack"

    questions_to_ask = [
        f"What architecture or delivery challenge is highest priority in the first 90 days for {title} at {company}?",
        f"How does the team measure success and test reliability for systems using {stack_question_topic}?",
        f"What support or pairing structure helps new hires ramp quickly on areas like {focus_concern}?",
        f"How do product, engineering, and stakeholders collaborate on technical trade-offs at {company}?",
    ]
    checklist = [
        "Review your 'Why Me?' talking points and verify every metric against your resume (zero improvisation).",
        "Practice honest, concrete defense responses for each flagged concern or missing stack requirement.",
        f"Prepare one end-to-end architecture walkthrough grounded in {walkthrough_skills}.",
        f"Confirm interview schedule, format, and interviewer context for {company}.",
    ]

    if existing is None:
        prep = InterviewPrep(
            id=str(uuid.uuid4()),
            user_id=user.id,
            application_id=app.id,
            questions=questions,
            company_research=company_research,
            questions_to_ask=questions_to_ask,
            checklist=checklist,
        )
        db.add(prep)
        action_name = "interview.prep_generated"
    else:
        existing.questions = questions
        existing.company_research = company_research
        existing.questions_to_ask = questions_to_ask
        existing.checklist = checklist
        prep = existing
        action_name = "interview.prep_refreshed"

    write_audit(
        db,
        actor=f"user:{user.id}",
        action=action_name,
        entity_type="interview_prep",
        entity_id=prep.id,
        user_id=user.id,
        details={
            "application_id": app.id,
            "resume_id": resume.id if resume else None,
            "question_count": len(questions),
            "concern_count": len(concerns),
            "has_recruiter_review": recruiter_review is not None,
        },
    )
    db.commit()
    db.refresh(prep)

    return {
        "applicationId": app.id,
        "resumeId": resume.id if resume else None,
        "questions": prep.questions or [],
        "companyResearch": prep.company_research or "",
        "questionsToAsk": prep.questions_to_ask or [],
        "checklist": prep.checklist or [],
        "concerns": concerns,
        "recruiterReviewSummary": rr_summary,
    }


__all__ = ["get_or_build_interview_prep"]
