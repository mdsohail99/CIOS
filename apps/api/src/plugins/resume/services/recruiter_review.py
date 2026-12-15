"""Recruiter Perspective & Trust Engine (V2 parity).

Simulates a senior technical recruiter's evaluation of an application against
the candidate's grounded resume:
  - Recruiter Trust Score (0-100): Evidence Coverage (30) + Tech Stack Alignment
    (30) + Portfolio/Impact Relevance (20) + Qualitative Audit (20 - penalties)
  - Decision verdict ("YES" | "MAYBE" | "NO")
  - Evidence-backed "Why Me?" bullets (<= 5, verified via fact_provenance)
  - Structured concerns with severity & honest defense strategy
  - Predicted technical, system-design, behavioral & concern-defense questions (>= 5)
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from ....core.audit import write_audit
from ....core.llm import LlmRouterError, PrivacyLockError, complete, resolve_task_route
from ....core.observability import get_logger
from ....models.models import Job, JobSkill, Resume, Skill
from ....services.matching import canonical_skill, extract_skills_from_text, match_score
from .document_tailor import (
    _extract_pii_map,
    _record_llm_cost_run,
    _strip_json_fences,
    _user_currency_code,
)
from .fact_provenance import (
    build_ground_corpus,
    find_ungrounded_facts,
    flatten_structured_text,
    sanitize_text_injections,
    strip_ungrounded_sentences,
)

log = get_logger(__name__)

_SEVERITIES = frozenset({"low", "medium", "high"})
_VERDICTS = frozenset({"YES", "MAYBE", "NO"})
_CATEGORIES = frozenset(
    {"technical", "system-design", "behavioral", "concern-defense", "role-specific"}
)
_CONCERN_AREA_LABELS = {
    "scope-seniority": "seniority and scope alignment",
    "impact-quantification": "quantified impact metrics",
    "grounding-cleanup": "ungrounded claims removed during tailoring",
    "domain-ramp": "domain scale and architectural trade-offs",
}
_OUTCOME_METRIC_RE = re.compile(
    r"(?<![A-Za-z0-9_.@-])"
    r"(?:"
    r"\$\s?\d+(?:[.,]\d+)?(?:\s?[kKmMbB](?:n)?)?\+?"
    r"|\d+(?:[.,]\d+)?%"
    r"|\d+(?:[.,]\d+)?\s?(?:percent|ms|s|sec|secs|x|k|K|m|M|b|B|bn|GB|TB|bps|rps|qps)(?![A-Za-z0-9_.-])"
    r"|\d+(?:[.,]\d+)?\+(?=\s|$|[,.;:])"
    r")"
)


def _humanize_concern_area(area: str) -> str:
    clean = area.strip()
    if clean.startswith("skill-gap:"):
        skill = clean.split(":", 1)[1].strip() or "the required skill"
        return f"the {skill} experience gap"
    return _CONCERN_AREA_LABELS.get(clean, clean.replace("-", " "))


def _extract_outcome_metrics(content: dict[str, Any]) -> list[str]:
    """Extract real quantitative outcomes from summary, experience details, and projects only."""
    fragments: list[str] = []
    summary = content.get("summary")
    if isinstance(summary, str) and summary.strip():
        fragments.append(summary)

    for exp in content.get("experience") or []:
        if not isinstance(exp, dict):
            continue
        for key in ("detail", "description"):
            val = exp.get(key)
            if isinstance(val, str) and val.strip():
                fragments.append(val)
        for key in ("bullets", "highlights"):
            items = exp.get(key)
            if isinstance(items, list):
                fragments.extend(str(item) for item in items if str(item).strip())

    for proj in content.get("projects") or []:
        if isinstance(proj, str) and proj.strip():
            fragments.append(proj)
        elif isinstance(proj, dict):
            for key in ("detail", "description", "summary"):
                val = proj.get(key)
                if isinstance(val, str) and val.strip():
                    fragments.append(val)
            bullets = proj.get("bullets")
            if isinstance(bullets, list):
                fragments.extend(str(item) for item in bullets if str(item).strip())

    seen: set[str] = set()
    found: list[str] = []
    for text in fragments:
        for match in _OUTCOME_METRIC_RE.finditer(text):
            token = match.group(0).strip()
            key = token.lower()
            if token and key not in seen:
                seen.add(key)
                found.append(token)
    return found


@dataclass
class RecruiterReviewReport:
    """Structured recruiter trust & question report."""

    trust_score: int
    verdict: str
    why_me: list[str] = field(default_factory=list)
    strengths: list[str] = field(default_factory=list)
    concerns: list[dict[str, Any]] = field(default_factory=list)
    predicted_questions: list[dict[str, Any]] = field(default_factory=list)
    summary: str = ""
    mode: str = "deterministic"
    generated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "trustScore": max(0, min(100, int(self.trust_score))),
            "verdict": self.verdict if self.verdict in _VERDICTS else "MAYBE",
            "whyMe": list(self.why_me[:5]),
            "strengths": list(self.strengths),
            "concerns": list(self.concerns),
            "predictedQuestions": list(self.predicted_questions),
            "summary": self.summary,
            "mode": self.mode,
            "generatedAt": self.generated_at,
        }


def _resume_skills(content: dict[str, Any], resume_text: str) -> list[str]:
    explicit = [str(s).strip() for s in (content.get("skills") or []) if str(s).strip()]
    highlighted = [str(s).strip() for s in (content.get("highlighted_skills") or []) if str(s).strip()]
    extracted = extract_skills_from_text(resume_text)
    merged: list[str] = []
    seen: set[str] = set()
    for raw in (*explicit, *highlighted, *extracted):
        c = canonical_skill(raw)
        if c and c not in seen:
            seen.add(c)
            merged.append(c)
    return merged


def _build_concerns(
    *,
    matched: list[str],
    missing: list[str],
    metrics: list[str] | set[str],
    experience: list[Any],
    job_title: str,
    grounding_report: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    concerns: list[dict[str, Any]] = []
    primary_anchor = ", ".join(matched[:2]) if matched else "core engineering projects"
    total_req = len(matched) + len(missing)

    for idx, skill in enumerate(missing[:4]):
        sev = "high" if (idx == 0 and total_req > 0 and len(matched) * 2 < total_req) else "medium"
        concerns.append(
            {
                "area": f"skill-gap:{skill}",
                "severity": sev,
                "detail": f"Job description calls for '{skill}', which is not evidenced in the resume.",
                "defenseStrategy": (
                    f"Be transparent that {skill} is not in recent production history; "
                    f"highlight adjacent delivery with {primary_anchor} and how quickly you ramped on new stacks."
                ),
            }
        )

    title_low = (job_title or "").lower()
    role_blob = " ".join(
        str(e.get("role") or e.get("title") or "") for e in experience if isinstance(e, dict)
    ).lower()
    if any(tok in title_low for tok in ("staff", "principal", "lead", "architect")) and not any(
        tok in role_blob for tok in ("staff", "principal", "lead", "architect")
    ):
        concerns.append(
            {
                "area": "scope-seniority",
                "severity": "medium",
                "detail": f"Target role '{job_title}' expects senior/staff ownership beyond titled past roles.",
                "defenseStrategy": (
                    "Prepare concrete examples from your actual roles showing architecture ownership, "
                    "cross-team technical mentoring, and production incident trade-offs."
                ),
            }
        )

    if not metrics:
        concerns.append(
            {
                "area": "impact-quantification",
                "severity": "low",
                "detail": "Resume bullets describe responsibilities without numeric latency, scale, or delivery metrics.",
                "defenseStrategy": (
                    "Bring 1-2 truthful before/after outcomes you directly measured in past work "
                    "(without guessing numbers)."
                ),
            }
        )

    if grounding_report and int(grounding_report.get("strippedCount") or 0) > 0:
        concerns.append(
            {
                "area": "grounding-cleanup",
                "severity": "low",
                "detail": "Draft tailoring removed ungrounded claims; verify final wording before submitting.",
                "defenseStrategy": "Stick strictly to the verified resume achievements during technical screening.",
            }
        )

    if not concerns:
        concerns.append(
            {
                "area": "domain-ramp",
                "severity": "low",
                "detail": "Core technical stack aligns; recruiter may still probe domain-specific scale and trade-offs.",
                "defenseStrategy": (
                    f"Walk through a real production system built with {primary_anchor}, "
                    "covering bottlenecks and testing strategy."
                ),
            }
        )

    return concerns


def _build_predicted_questions(
    *,
    matched: list[str],
    concerns: list[dict[str, Any]],
    experience: list[Any],
    job_title: str,
    job_company: str,
) -> list[dict[str, Any]]:
    questions: list[dict[str, Any]] = []
    seen_q: set[str] = set()

    def _add(
        question: str,
        category: str,
        suggested_answer: str,
        concern_flag: str | None = None,
    ) -> None:
        clean_q = question.strip()
        key = clean_q.lower()
        if not clean_q or key in seen_q:
            return
        seen_q.add(key)
        questions.append(
            {
                "question": clean_q,
                "category": category if category in _CATEGORIES else "technical",
                "suggestedAnswer": suggested_answer.strip(),
                "concernFlag": concern_flag,
                "source": "recruiter-review",
            }
        )

    primary_exp = next((e for e in experience if isinstance(e, dict)), {})
    exp_role = str(primary_exp.get("role") or primary_exp.get("title") or "your recent role").strip()
    exp_company = str(primary_exp.get("company") or "your previous company").strip()
    exp_detail = str(
        primary_exp.get("detail")
        or (primary_exp.get("bullets") or [""])[0]
        or "your core software engineering work"
    ).strip()

    for skill in matched[:2]:
        _add(
            f"Walk us through a challenging production issue or feature you delivered using {skill} at {exp_company}.",
            "technical",
            f"Anchor on your work as {exp_role} at {exp_company} ({exp_detail}), naming concrete debugging steps and test checks you ran.",
        )

    stack_label = ", ".join(matched[:3]) if matched else "your primary stack"
    _add(
        f"How would you design a reliable, maintainable service for {job_title or 'this role'} using {stack_label}?",
        "system-design",
        f"Base your design trade-offs on patterns you used at {exp_company} ({stack_label}): data boundaries, error handling, and observability.",
    )

    _add(
        f"Tell me about a time as {exp_role} at {exp_company} when requirements shifted late—how did you deliver cleanly?",
        "behavioral",
        f"Use STAR framing strictly from your {exp_company} experience ({exp_detail}), emphasizing scoping and verification.",
    )

    for c in concerns[:2]:
        area = str(c.get("area") or "")
        _add(
            f"How do you approach {_humanize_concern_area(area)} given the expectations for {job_title or 'this role'} at {job_company or 'the company'}?",
            "concern-defense",
            str(c.get("defenseStrategy") or ""),
            concern_flag=area,
        )

    _add(
        f"In your first 30-60 days as {job_title or 'engineer'} at {job_company or 'this team'}, how would you ramp into the codebase safely?",
        "role-specific",
        f"Explain reading tests/telemetry first, shipping small low-risk fixes with {stack_label}, and aligning on delivery metrics.",
    )

    extra_idx = 0
    fallback_bank = [
        (
            "What automated testing and code review practices did you rely on most in your previous team?",
            "technical",
            f"Reference unit/integration checks from your work at {exp_company}.",
        ),
        (
            f"Which part of your background from {exp_company} maps most directly to this {job_title or 'role'}?",
            "role-specific",
            f"Summarize {exp_detail} concisely and connect it to the core team problems in the listing.",
        ),
    ]
    while len(questions) < 5 and extra_idx < len(fallback_bank):
        q, cat, ans = fallback_bank[extra_idx]
        _add(q, cat, ans)
        extra_idx += 1

    return questions


def _build_why_me(
    *,
    matched: list[str],
    experience: list[Any],
    metrics: list[str] | set[str],
) -> list[str]:
    bullets: list[str] = []
    if matched:
        bullets.append(
            f"Direct hands-on match across {len(matched)} required stack skill(s): {', '.join(matched[:5])}."
        )
    for item in experience[:3]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or item.get("title") or "").strip()
        company = str(item.get("company") or "").strip()
        detail = str(item.get("detail") or (item.get("bullets") or [""])[0] or "").strip()
        if role and company:
            line = f"Verified track experience as {role} at {company}"
            if detail:
                line = f"{line}: {detail[:140]}"
            bullets.append(line)
    if metrics:
        sample = list(metrics) if isinstance(metrics, list) else sorted(metrics)
        bullets.append(
            f"Resume includes concrete measurable outcomes ({', '.join(sample[:4])})."
        )
    if not bullets:
        bullets.append("Relevant foundational background evidenced in the master resume.")
    return bullets[:5]


def build_deterministic_recruiter_review(
    resume_content: dict[str, Any],
    job: dict[str, Any],
    *,
    judge_score: float | None = None,
    grounding_report: dict[str, Any] | None = None,
    ats_score: float | None = None,
) -> dict[str, Any]:
    """Build a deterministic V2-parity RecruiterReviewReport dict from resume + job."""
    content = resume_content or {}
    resume_text = flatten_structured_text(content)
    title = str(job.get("title") or "Role").strip()
    company = str(job.get("company") or "Company").strip()
    description = str(job.get("description") or "").strip()

    req_raw = job.get("required_skills") or extract_skills_from_text(f"{title} {description}")
    required = [canonical_skill(str(s)) for s in req_raw if str(s).strip()]
    cand_skills = _resume_skills(content, resume_text)
    skill_pct, matched, missing = match_score(required, cand_skills)

    experience = list(content.get("experience") or [])
    projects = list(content.get("projects") or [])
    metrics = _extract_outcome_metrics(content)

    strengths: list[str] = []
    if matched:
        strengths.append(f"Matched required capabilities: {', '.join(matched[:6])}.")
    for item in experience[:2]:
        if isinstance(item, dict):
            r = str(item.get("role") or item.get("title") or "").strip()
            c = str(item.get("company") or "").strip()
            if r and c:
                strengths.append(f"Recent experience as {r} at {c}.")
    if metrics:
        strengths.append(f"Includes quantified metrics ({', '.join(metrics[:4])}).")
    if grounding_report is None or grounding_report.get("grounded", True):
        strengths.append("Every factual claim is grounded in the master resume.")

    concerns = _build_concerns(
        matched=matched,
        missing=missing,
        metrics=metrics,
        experience=experience,
        job_title=title,
        grounding_report=grounding_report,
    )
    why_me = _build_why_me(matched=matched, experience=experience, metrics=metrics)
    predicted_questions = _build_predicted_questions(
        matched=matched,
        concerns=concerns,
        experience=experience,
        job_title=title,
        job_company=company,
    )

    # V2 Trust Score formula (0-100):
    # Evidence Coverage (30) + Tech Stack Alignment (30) + Portfolio/Impact (20) + Qualitative Audit (20)
    richness_pct = 40.0
    if str(content.get("summary") or "").strip():
        richness_pct += 15.0
    if experience:
        richness_pct += 25.0
    if cand_skills:
        richness_pct += 10.0
    if metrics or content.get("education"):
        richness_pct += 10.0
    if grounding_report and not grounding_report.get("grounded", True):
        richness_pct = min(richness_pct, 55.0)
    elif grounding_report and int(grounding_report.get("strippedCount") or 0) > 0:
        richness_pct = max(60.0, richness_pct - 10.0)
    if judge_score is not None:
        richness_pct = (richness_pct * 0.6) + (max(0.0, min(100.0, float(judge_score))) * 0.4)
    evidence_pts = (min(100.0, richness_pct) / 100.0) * 30.0

    if required:
        tech_ratio = skill_pct / 100.0
    else:
        tech_ratio = 0.7 if any(w in resume_text.lower() for w in title.lower().split() if len(w) > 3) else 0.5
    if ats_score is not None:
        ats_norm = max(0.0, min(1.0, (float(ats_score) - 55.0) / 42.0))
        tech_ratio = (tech_ratio * 0.7) + (ats_norm * 0.3)
    tech_pts = max(0.0, min(30.0, tech_ratio * 30.0))

    if len(experience) + len(projects) >= 2 and metrics:
        portfolio_pts = 20.0
    elif len(experience) + len(projects) >= 2:
        portfolio_pts = 16.0
    elif len(experience) + len(projects) == 1:
        portfolio_pts = 12.0 if metrics else 10.0
    else:
        portfolio_pts = 4.0

    sev_penalty = {"high": 6.0, "medium": 4.0, "low": 1.5}
    penalties = sum(sev_penalty.get(str(c.get("severity", "medium")), 4.0) for c in concerns)
    qualitative_pts = max(0.0, min(20.0, 20.0 - penalties + min(4.0, len(strengths) * 1.2)))

    trust_score = max(0, min(100, round(evidence_pts + tech_pts + portfolio_pts + qualitative_pts)))
    high_concerns = sum(1 for c in concerns if c.get("severity") == "high")

    if trust_score >= 75 and high_concerns < 2:
        verdict = "YES"
    elif trust_score >= 50:
        verdict = "MAYBE"
    else:
        verdict = "NO"

    summary = (
        f"Recruiter trust score {trust_score}/100 ({verdict}) for {title} at {company}: "
        f"{len(matched)}/{len(required) if required else 0} listed skill matches, "
        f"{len(concerns)} screening consideration(s)."
    )

    return RecruiterReviewReport(
        trust_score=trust_score,
        verdict=verdict,
        why_me=why_me[:5],
        strengths=strengths,
        concerns=concerns,
        predicted_questions=predicted_questions,
        summary=summary,
        mode="deterministic",
    ).to_dict()


def _sanitize_ground_item(text: str, corpus: str, *, allow_missing_fallback: str = "") -> str:
    cleaned, _ = sanitize_text_injections(text)
    if not cleaned:
        return allow_missing_fallback
    grounded, _ = strip_ungrounded_sentences(cleaned, corpus, fallback="")
    return grounded or allow_missing_fallback


def _build_llm_prompt(resume_content: dict[str, Any], job_dict: dict[str, Any]) -> str:
    resume_json = json.dumps(resume_content or {}, ensure_ascii=False, indent=2)
    return (
        "You are a Senior Technical Recruiter reviewing a candidate application.\n"
        f"TARGET ROLE: {job_dict.get('title') or 'Role'}\n"
        f"TARGET COMPANY: {job_dict.get('company') or 'Company'}\n\n"
        "Rules (NO FABRICATION):\n"
        "- Ground 'whyMe' (3-5 bullets), 'strengths', 'summary', and 'suggestedAnswer' strictly in the resume.\n"
        "- NEVER invent employers, dates, metrics, degrees, or skills not present in the resume.\n"
        "- List real gaps or screening probes cleanly in 'concerns' and 'concern-defense' questions.\n"
        "- Produce at least 5 predictedQuestions across categories: technical, system-design, behavioral, concern-defense, role-specific.\n\n"
        f"=== CANDIDATE RESUME JSON ===\n{resume_json[:4000]}\n\n"
        f"=== JOB DESCRIPTION ===\n{str(job_dict.get('description') or '')[:2500]}\n\n"
        "Return ONLY valid JSON with exact shape:\n"
        '{"trustScore": <0-100 int>, "verdict": "YES"|"MAYBE"|"NO", '
        '"whyMe": ["..."], "strengths": ["..."], '
        '"concerns": [{"area": "...", "severity": "low"|"medium"|"high", "detail": "...", "defenseStrategy": "..."}], '
        '"predictedQuestions": [{"question": "...", "category": "...", "suggestedAnswer": "...", "concernFlag": null|"..."}], '
        '"summary": "..."}'
    )


def _merge_llm_recruiter_review(
    raw: str,
    det_report: dict[str, Any],
    resume_content: dict[str, Any],
    job_dict: dict[str, Any],
) -> dict[str, Any] | None:
    cleaned = _strip_json_fences(raw)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start:end + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None

    resume_text = flatten_structured_text(resume_content)
    corpus = build_ground_corpus(
        master_resume=resume_text,
        job_title=str(job_dict.get("title") or ""),
        job_company=str(job_dict.get("company") or ""),
        profile={},
    )

    raw_score = data.get("trustScore", det_report["trustScore"])
    if isinstance(raw_score, bool):
        trust_score = int(det_report["trustScore"])
    else:
        try:
            score_f = float(raw_score)
            trust_score = (
                max(0, min(100, round(score_f)))
                if math.isfinite(score_f)
                else int(det_report["trustScore"])
            )
        except (TypeError, ValueError):
            trust_score = int(det_report["trustScore"])

    verdict_raw = str(data.get("verdict") or det_report["verdict"]).strip().upper()
    verdict = verdict_raw if verdict_raw in _VERDICTS else det_report["verdict"]

    # Ground every whyMe bullet strictly against candidate corpus
    grounded_why: list[str] = []
    for item in data.get("whyMe") or []:
        safe = _sanitize_ground_item(str(item), corpus)
        if safe and find_ungrounded_facts(safe, corpus)["total"] == 0:
            grounded_why.append(safe)
    for fallback_b in det_report["whyMe"]:
        if len(grounded_why) >= 5:
            break
        if fallback_b not in grounded_why:
            grounded_why.append(fallback_b)

    grounded_strengths: list[str] = []
    for item in data.get("strengths") or []:
        safe = _sanitize_ground_item(str(item), corpus)
        if safe and find_ungrounded_facts(safe, corpus)["total"] == 0:
            grounded_strengths.append(safe)
    if not grounded_strengths:
        grounded_strengths = list(det_report["strengths"])

    sanitized_concerns: list[dict[str, Any]] = []
    for raw_c in data.get("concerns") or []:
        if not isinstance(raw_c, dict):
            continue
        area, _ = sanitize_text_injections(str(raw_c.get("area") or "screening-probe"))
        detail, _ = sanitize_text_injections(str(raw_c.get("detail") or ""))
        sev = str(raw_c.get("severity") or "medium").strip().lower()
        defense = _sanitize_ground_item(
            str(raw_c.get("defenseStrategy") or ""),
            corpus,
            allow_missing_fallback="Focus strictly on verified skills and honest ramp-up examples from your resume.",
        )
        if detail:
            sanitized_concerns.append(
                {
                    "area": area or "screening-probe",
                    "severity": sev if sev in _SEVERITIES else "medium",
                    "detail": detail,
                    "defenseStrategy": defense,
                }
            )
    if not sanitized_concerns:
        sanitized_concerns = list(det_report["concerns"])

    merged_questions: list[dict[str, Any]] = []
    seen_q: set[str] = set()
    for raw_q in data.get("predictedQuestions") or []:
        if not isinstance(raw_q, dict):
            continue
        q_txt, _ = sanitize_text_injections(str(raw_q.get("question") or ""))
        if not q_txt or q_txt.lower() in seen_q:
            continue
        cat = str(raw_q.get("category") or "technical").strip().lower()
        ans = _sanitize_ground_item(
            str(raw_q.get("suggestedAnswer") or ""),
            corpus,
            allow_missing_fallback="Answer directly using verified achievements and stack skills on your resume.",
        )
        flag = raw_q.get("concernFlag")
        clean_flag = sanitize_text_injections(str(flag))[0] if flag else None
        seen_q.add(q_txt.lower())
        merged_questions.append(
            {
                "question": q_txt,
                "category": cat if cat in _CATEGORIES else "technical",
                "suggestedAnswer": ans,
                "concernFlag": clean_flag or None,
                "source": "recruiter-review",
            }
        )

    for det_q in det_report["predictedQuestions"]:
        if len(merged_questions) >= 5:
            break
        q_low = str(det_q["question"]).lower()
        if q_low not in seen_q:
            seen_q.add(q_low)
            merged_questions.append(det_q)

    summary_clean = _sanitize_ground_item(
        str(data.get("summary") or ""),
        corpus,
        allow_missing_fallback=det_report["summary"],
    )

    return RecruiterReviewReport(
        trust_score=trust_score,
        verdict=verdict,
        why_me=grounded_why[:5],
        strengths=grounded_strengths,
        concerns=sanitized_concerns,
        predicted_questions=merged_questions,
        summary=summary_clean,
        mode="llm",
    ).to_dict()


def generate_recruiter_review(
    db: Session,
    user: Any,
    resume: Resume,
    job: Job | None = None,
    *,
    litellm_fn: Any = None,
) -> dict[str, Any]:
    """Generate and persist a Recruiter Review for ``resume`` (fail-safe deterministic fallback)."""
    resolved_job = job
    if resolved_job is None and getattr(resume, "job_id", None):
        resolved_job = db.query(Job).filter(Job.id == resume.job_id).first()

    req_skills: list[str] = []
    if resolved_job is not None:
        req_skills = [
            canonical_skill(r[0])
            for r in db.query(Skill.name)
            .join(JobSkill, JobSkill.skill_id == Skill.id)
            .filter(JobSkill.job_id == resolved_job.id)
            .all()
        ]

    content = resume.content if isinstance(resume.content, dict) else {}
    job_dict: dict[str, Any] = {
        "title": getattr(resolved_job, "title", None) or content.get("tailored_for") or "Target Role",
        "company": getattr(resolved_job, "company", None) or "Hiring Organization",
        "description": getattr(resolved_job, "description", None) or "",
        "required_skills": req_skills,
    }

    det_report = build_deterministic_recruiter_review(
        content,
        job_dict,
        judge_score=getattr(resume, "judge_score", None),
        grounding_report=getattr(resume, "grounding_report", None),
        ats_score=getattr(resume, "ats_score", None),
    )

    final_report = det_report
    task_name = "judge"
    try:
        route = resolve_task_route(db, user, task=task_name)
    except Exception:  # noqa: BLE001 — fall back deterministically if routing check errors
        route = {"status": "not_configured", "privacy_locked": False}

    route_status = str(route.get("status") or "")
    if not route.get("privacy_locked") and route_status not in ("not_configured", "blocked"):
        pii_values = _extract_pii_map(content, user)
        prompt = _build_llm_prompt(content, job_dict)
        try:
            resp = complete(
                db,
                user,
                task=task_name,
                prompt=prompt,
                temperature=0.1,
                max_tokens=1600,
                contains_resume=True,
                pii_values=pii_values,
                litellm_fn=litellm_fn,
            )
            currency = _user_currency_code(db, user)
            _record_llm_cost_run(
                db,
                user,
                kind="recruiter_review",
                provider=resp.get("provider"),
                model=resp.get("model"),
                cost_usd=float(resp.get("costUsd") or 0.0),
                currency=currency,
            )
            parsed = _merge_llm_recruiter_review(
                str(resp.get("content") or ""), det_report, content, job_dict
            )
            if parsed is not None:
                final_report = parsed
        except (PrivacyLockError, LlmRouterError, RuntimeError, ValueError, TypeError, TimeoutError, OSError) as exc:
            log.warning("resume.recruiter_review llm_fallback err=%s", type(exc).__name__)

    if hasattr(type(resume), "recruiter_review"):
        resume.recruiter_review = final_report

    write_audit(
        db,
        actor=f"user:{user.id}",
        action="resume.recruiter_reviewed",
        entity_type="resume",
        entity_id=resume.id,
        user_id=user.id,
        details={
            "job_id": getattr(resolved_job, "id", None),
            "trust_score": final_report["trustScore"],
            "verdict": final_report["verdict"],
            "mode": final_report["mode"],
        },
    )
    db.commit()
    db.refresh(resume)
    return final_report


__all__ = [
    "RecruiterReviewReport",
    "build_deterministic_recruiter_review",
    "generate_recruiter_review",
]
