"""Tests for Section 2.3 Recruiter Review Engine & Interview Prep Pack Upgrade."""
from __future__ import annotations

import ast
import json
import sys
import types
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from _helpers import HEADERS, make_job
from fastapi import HTTPException

from src.core.apply import apply_to_job
from src.core.llm import save_routing_config
from src.core.profiles import get_or_create_active_profile
from src.core.vault import llm_secret_name, set_secret
from src.models.models import (
    AgentRun,
    AuditLog,
    InterviewPrep,
    JobSkill,
    Resume,
    Skill,
)
from src.plugins.interview.services.prep import get_or_build_interview_prep
from src.plugins.resume.services.recruiter_review import (
    build_deterministic_recruiter_review,
    generate_recruiter_review,
)
from src.plugins.resume.services.tailoring import create_tailored_resume


def _enable_cloud_openai(client: Any, user: Any, *, cost_cap: float | None = None) -> None:
    payload: dict[str, Any] = {"enabled": True, "defaultModel": "gpt-4o-mini"}
    if cost_cap is not None:
        payload["costCapPerMonth"] = cost_cap
    r = client.put("/api/v1/providers/openai/security", json=payload, headers=HEADERS)
    assert r.status_code == 200, r.text
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-recruiter-12345")


def _install_fake_litellm(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    fake = types.ModuleType("litellm")

    def completion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        reply = handler(len(calls), kwargs)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=reply))],
            usage={"prompt_tokens": 120, "completion_tokens": 90, "total_tokens": 210},
        )

    fake.completion = completion  # type: ignore[attr-defined]
    fake.completion_cost = lambda **_: 0.01  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litellm", fake)
    return calls


def _make_resume_with_skills(db: Any, user: Any) -> Resume:
    profile = get_or_create_active_profile(db, user.id)
    row = Resume(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=profile.id,
        kind="master",
        version=1,
        approved=True,
        content={
            "name": "Jane Doe",
            "email": "jane.doe@example.com",
            "phone": "+61-400-111-222",
            "summary": "Backend Engineer with 4 years building Python and SQL APIs.",
            "skills": ["python", "sql", "react"],
            "experience": [
                {
                    "role": "Backend Engineer",
                    "company": "Acme Corp",
                    "start": "2022",
                    "end": "2026",
                    "detail": "Built FastAPI microservices reducing p95 latency by 35% across 120k daily users.",
                }
            ],
            "education": [{"degree": "BSc Computer Science", "institution": "State University", "year": "2021"}],
        },
    )
    db.add(row)
    db.commit()
    return row


def _attach_job_skills(db: Any, job: Any, names: list[str]) -> None:
    for name in names:
        skill = db.query(Skill).filter(Skill.name == name).first()
        if not skill:
            skill = Skill(id=str(uuid.uuid4()), name=name)
            db.add(skill)
            db.flush()
        db.add(JobSkill(id=str(uuid.uuid4()), job_id=job.id, skill_id=skill.id))
    db.commit()


def test_deterministic_recruiter_review_and_tailoring_persistence(db: Any, user: Any) -> None:
    """Deterministic review scores 0..100, produces <=5 grounded Why Me & >=5 questions, and auto-persists on tailor."""
    master = _make_resume_with_skills(db, user)
    job = make_job(
        db,
        title="Backend Python Engineer",
        company="Horizon Systems",
        description="Build Python and SQL APIs; Kubernetes and Terraform experience helpful.",
    )
    _attach_job_skills(db, job, ["python", "sql", "kubernetes"])

    # Direct deterministic builder check
    direct = build_deterministic_recruiter_review(
        master.content,
        {
            "title": job.title,
            "company": job.company,
            "description": job.description,
            "required_skills": ["python", "sql", "kubernetes"],
        },
    )
    assert isinstance(direct["trustScore"], int) and 0 <= direct["trustScore"] <= 100
    assert direct["verdict"] in {"YES", "MAYBE", "NO"}
    assert 1 <= len(direct["whyMe"]) <= 5
    assert len(direct["concerns"]) >= 1
    assert any(c["severity"] in {"low", "medium", "high"} and c["defenseStrategy"] for c in direct["concerns"])
    assert len(direct["predictedQuestions"]) >= 5
    assert all(q["source"] == "recruiter-review" for q in direct["predictedQuestions"])
    assert direct["mode"] == "deterministic"
    datetime.fromisoformat(direct["generatedAt"])

    # Offline create_tailored_resume auto-populates row.recruiter_review without LLM calls
    tailored_row, tailor_res = create_tailored_resume(db, user, job, resume_id=master.id)
    assert tailored_row.recruiter_review is not None
    assert tailored_row.recruiter_review["trustScore"] == tailor_res["recruiterReview"]["trustScore"]
    assert tailored_row.recruiter_review["mode"] == "deterministic"
    assert len(tailored_row.recruiter_review["predictedQuestions"]) >= 5

    # Explicit offline generate_recruiter_review persists & writes audit log
    persisted = generate_recruiter_review(db, user, master, job=job)
    assert persisted["mode"] == "deterministic"
    assert master.recruiter_review == persisted
    audit = (
        db.query(AuditLog)
        .filter(
            AuditLog.user_id == user.id,
            AuditLog.action == "resume.recruiter_reviewed",
            AuditLog.entity_id == master.id,
        )
        .first()
    )
    assert audit is not None
    assert audit.details["trust_score"] == persisted["trustScore"]


def test_llm_recruiter_review_scrubs_pii_and_strips_fabrications(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cloud LLM review scrubs PII outbound and strips fabricated companies/degrees/skills inbound."""
    master = _make_resume_with_skills(db, user)
    job = make_job(
        db,
        title="Platform Engineer",
        company="CloudScale Ltd",
        description="Python, SQL, Kubernetes, Go.",
    )
    _attach_job_skills(db, job, ["python", "sql", "kubernetes"])
    _enable_cloud_openai(client, user)
    save_routing_config(
        db,
        user.id,
        {
            "localOnlyPrivacyLock": False,
            "scrubPiiForCloud": True,
            "taskModels": {"judge": {"providerId": "openai", "model": "gpt-4o-mini"}},
        },
    )

    def _handler(_call_idx: int, kwargs: dict[str, Any]) -> str:
        outbound = json.dumps(kwargs["messages"])
        # PII scrubbing check
        assert "jane.doe@example.com" not in outbound
        assert "+61-400-111-222" not in outbound
        assert "Jane Doe" not in outbound
        return json.dumps(
            {
                "trustScore": 83,
                "verdict": "YES",
                "whyMe": [
                    "Ex-Google Principal Engineer (2020-2025) leading 200 engineers in Kubernetes.",
                    "Built FastAPI microservices at Acme Corp cutting p95 latency by 35%.",
                    "Holds a PhD in AI from MIT.",
                ],
                "strengths": [
                    "Strong Python and SQL backend track record at Acme Corp.",
                    "Architected Google Cloud clusters.",
                ],
                "concerns": [
                    {
                        "area": "skill-gap:kubernetes",
                        "severity": "medium",
                        "detail": "Kubernetes is required but missing from resume.",
                        "defenseStrategy": "Tell them you ran Google Kubernetes clusters in 2020. Focus on FastAPI microservices at Acme Corp.",
                    }
                ],
                "predictedQuestions": [
                    {
                        "question": "How did you cut p95 latency by 35% at Acme Corp?",
                        "category": "technical",
                        "suggestedAnswer": "Mention Google Cloud experience. Walk through FastAPI profiling and SQL query fixes at Acme Corp.",
                        "concernFlag": None,
                    }
                ],
                "summary": "Ex-Google Principal Engineer. Solid Python and SQL candidate at Acme Corp.",
            }
        )

    calls = _install_fake_litellm(monkeypatch, _handler)
    report = generate_recruiter_review(db, user, master, job=job)

    assert len(calls) == 1
    assert report["mode"] == "llm"
    assert report["trustScore"] == 83
    assert report["verdict"] == "YES"

    why_blob = " ".join(report["whyMe"]).lower()
    assert "google" not in why_blob
    assert "principal" not in why_blob
    assert "phd" not in why_blob
    assert "2020" not in why_blob
    assert "35%" in why_blob
    assert len(report["whyMe"]) <= 5

    assert "google" not in " ".join(report["strengths"]).lower()
    assert "google" not in report["predictedQuestions"][0]["suggestedAnswer"].lower()
    assert "google" not in report["concerns"][0]["defenseStrategy"].lower()
    assert "google" not in report["summary"].lower()
    assert len(report["predictedQuestions"]) >= 5  # topped up deterministically to >= 5


def test_recruiter_review_respects_privacy_lock_and_cost_cap(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Privacy Lock and monthly cost cap each prevent outbound LLM calls (call_count == 0)."""
    master = _make_resume_with_skills(db, user)
    job = make_job(db, description="Python and SQL APIs.")
    _enable_cloud_openai(client, user, cost_cap=1.0)

    calls = _install_fake_litellm(
        monkeypatch,
        lambda *_: (_ for _ in ()).throw(AssertionError("LLM must not be called when blocked/locked")),
    )

    # 1. Privacy Lock blocks cloud provider -> 0 outbound calls
    save_routing_config(
        db,
        user.id,
        {
            "localOnlyPrivacyLock": True,
            "scrubPiiForCloud": True,
            "taskModels": {"judge": {"providerId": "openai", "model": "gpt-4o-mini"}},
        },
    )
    r_locked = generate_recruiter_review(db, user, master, job=job)
    assert calls == []
    assert r_locked["mode"] == "deterministic"

    # 2. Monthly cost cap exceeded blocks cloud provider -> 0 outbound calls
    client.patch("/api/v1/settings", json={"currencyOverride": "USD"}, headers=HEADERS)
    save_routing_config(
        db,
        user.id,
        {
            "localOnlyPrivacyLock": False,
            "scrubPiiForCloud": True,
            "taskModels": {"judge": {"providerId": "openai", "model": "gpt-4o-mini"}},
        },
    )
    db.add(
        AgentRun(
            id=str(uuid.uuid4()),
            user_id=user.id,
            trace_id=str(uuid.uuid4()),
            kind="judge",
            status="succeeded",
            provider="openai",
            cost_usd=2.5,
            cost_amount=2.5,
            cost_currency="USD",
            started_at=datetime.now(UTC),
        )
    )
    db.commit()
    r_capped = generate_recruiter_review(db, user, master, job=job)
    assert calls == []
    assert r_capped["mode"] == "deterministic"


def test_interview_prep_reads_recruiter_review_upgrades_legacy_row_and_isolates_plugin(
    db: Any, user: Any
) -> None:
    """Interview Prep merges persisted Resume.recruiter_review, upgrades 1-question placeholders, and stays plugin-isolated."""
    master = _make_resume_with_skills(db, user)
    job = make_job(
        db,
        title="Backend Engineer",
        company="Velocity Corp",
        description="Build reliable Python, SQL and Kubernetes services.",
    )
    _attach_job_skills(db, job, ["python", "sql", "kubernetes"])

    tailored_row, _ = create_tailored_resume(db, user, job, resume_id=master.id)
    assert tailored_row.recruiter_review is not None

    app = apply_to_job(
        db,
        user=user,
        job=job,
        mode="review",
        resume_id=tailored_row.id,
        cover_letter_id=None,
        idempotency_key="prep-upgrade-1",
    )

    # Seed legacy 1-question placeholder InterviewPrep row
    legacy = InterviewPrep(
        id=str(uuid.uuid4()),
        user_id=user.id,
        application_id=app.id,
        questions=[{"question": "Tell us about yourself", "suggestedAnswer": "old", "source": "master-resume"}],
        company_research="",
        questions_to_ask=["Q?"],
        checklist=["C"],
    )
    db.add(legacy)
    db.commit()

    pack = get_or_build_interview_prep(db, user, app.id)
    assert pack["applicationId"] == app.id
    assert pack["resumeId"] == tailored_row.id
    assert len(pack["questions"]) >= 5
    categories = {q["category"] for q in pack["questions"]}
    assert "technical" in categories
    assert "concern-defense" in categories
    assert pack["concerns"] == tailored_row.recruiter_review["concerns"]
    assert pack["recruiterReviewSummary"] is not None
    assert pack["recruiterReviewSummary"]["trustScore"] == tailored_row.recruiter_review["trustScore"]
    assert "Velocity Corp" in pack["companyResearch"]
    assert "External web research was not run" in pack["companyResearch"]
    assert len(pack["questionsToAsk"]) >= 4
    assert len(pack["checklist"]) >= 4

    # Subsequent cached call returns persisted pack identically; refresh=True emits audit row
    cached = get_or_build_interview_prep(db, user, app.id, refresh=False)
    assert cached["questions"] == pack["questions"]
    refreshed = get_or_build_interview_prep(db, user, app.id, refresh=True)
    assert len(refreshed["questions"]) >= 5
    refresh_audit = (
        db.query(AuditLog)
        .filter(
            AuditLog.user_id == user.id,
            AuditLog.action == "interview.prep_refreshed",
        )
        .first()
    )
    assert refresh_audit is not None

    with pytest.raises(HTTPException) as exc_info:
        get_or_build_interview_prep(db, user, str(uuid.uuid4()))
    assert exc_info.value.status_code == 404

    # Strict plugin isolation AST assertion: plugins/interview never imports plugins.resume
    prep_path = Path(__file__).resolve().parents[2] / "src" / "plugins" / "interview" / "services" / "prep.py"
    src_txt = prep_path.read_text(encoding="utf-8")
    assert ".router" not in src_txt
    tree = ast.parse(src_txt)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert "plugins.resume" not in node.module
            assert "resume." not in node.module


def test_interview_prep_excludes_skill_gaps_from_master_questions_and_humanizes_concerns(
    db: Any, user: Any
) -> None:
    """Missing skills in metadata (`gaps`/`missing`) never leak into master-resume deep-dives or checklists."""
    profile = get_or_create_active_profile(db, user.id)
    tailored = Resume(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=profile.id,
        kind="tailored",
        version=1,
        approved=True,
        content={
            "name": "Alex Morgan",
            "email": "alex@example.com",
            "summary": "Backend Engineer specializing in Python and SQL services.",
            "skills": ["python", "sql"],
            "gaps": ["kubernetes"],
            "missing": ["kubernetes"],
            "tailored_for": {"company": "Harbour Cloud Systems", "title": "Platform Engineer"},
            "experience": [
                {
                    "role": "Backend Engineer",
                    "company": "Harbour Cloud Systems",
                    "start": "2022-03",
                    "end": "2025-09",
                    "detail": "Built Python and PostgreSQL ingestion pipelines processing 12M requests daily.",
                }
            ],
        },
        recruiter_review={
            "trustScore": 68,
            "verdict": "MAYBE",
            "whyMe": ["Direct hands-on match across python, sql."],
            "strengths": ["Matched required capabilities: python, sql."],
            "concerns": [
                {
                    "area": "skill-gap:kubernetes",
                    "severity": "high",
                    "detail": "Job calls for kubernetes which is not in the resume.",
                    "defenseStrategy": "Explain container fundamentals and rapid onboarding.",
                }
            ],
            "predictedQuestions": [
                {
                    "question": "How do you approach 'skill-gap:kubernetes' given role expectations?",
                    "category": "concern-defense",
                    "suggestedAnswer": "Be transparent about limited production history.",
                    "concernFlag": "skill-gap:kubernetes",
                    "source": "recruiter-review",
                },
                {
                    "question": "Walk us through 'skill-gap:kubernetes' readiness.",
                    "category": "concern-defense",
                    "suggestedAnswer": "Point to adjacent container delivery.",
                    "concernFlag": "skill-gap:kubernetes",
                    "source": "recruiter-review",
                },
            ],
            "summary": "MAYBE",
            "mode": "deterministic",
        },
    )
    db.add(tailored)
    db.commit()

    job = make_job(
        db,
        title="Platform Engineer",
        company="Harbour Cloud Systems",
        description="Own Python, SQL, and Kubernetes production infrastructure.",
    )
    _attach_job_skills(db, job, ["python", "sql", "kubernetes"])

    app = apply_to_job(
        db,
        user=user,
        job=job,
        mode="review",
        resume_id=tailored.id,
        cover_letter_id=None,
        idempotency_key="prep-gap-isolation-1",
    )
    pack = get_or_build_interview_prep(db, user, app.id, refresh=True)

    master_questions = [q for q in pack["questions"] if q.get("source") == "master-resume"]
    assert master_questions
    for q in master_questions:
        assert "kubernetes" not in q["question"].lower(), q["question"]

    for item in pack["checklist"]:
        assert "kubernetes" not in item.lower(), item

    for q in pack["questions"]:
        assert "skill-gap:" not in q["question"].lower(), q["question"]

    concern_flags = [
        q.get("concernFlag")
        for q in pack["questions"]
        if q.get("category") == "concern-defense" and q.get("concernFlag")
    ]
    assert concern_flags.count("skill-gap:kubernetes") == 1


def test_recruiter_review_excludes_date_and_email_digits_from_outcome_metrics(
    db: Any, user: Any
) -> None:
    """Recruiter review extracts quantified outcome units/currency and never leaks date/email digits."""
    profile = get_or_create_active_profile(db, user.id)
    resume = Resume(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=profile.id,
        kind="master",
        version=1,
        approved=True,
        content={
            "name": "Verify Candidate",
            "email": "verify23@example.com",
            "phone": "+61-400-123-456",
            "summary": "Distributed systems engineer building resilient Python APIs.",
            "skills": ["python", "sql"],
            "gaps": ["kubernetes"],
            "experience": [
                {
                    "role": "Senior Backend Engineer",
                    "company": "Harbour Cloud Systems",
                    "start": "2022-03",
                    "end": "2025-11",
                    "detail": "Scaled event workers to 12M requests/day with 99.95% uptime and 420ms p95 latency.",
                }
            ],
        },
    )
    db.add(resume)
    db.commit()

    job = make_job(
        db,
        title="Backend Engineer",
        company="Harbour Cloud Systems",
        description="Build Python, SQL, and Kubernetes systems.",
    )
    _attach_job_skills(db, job, ["python", "sql", "kubernetes"])

    det = build_deterministic_recruiter_review(
        resume.content,
        {
            "title": job.title,
            "company": job.company,
            "description": job.description,
            "required_skills": ["python", "sql", "kubernetes"],
        },
    )
    gen = generate_recruiter_review(db, user, resume, job=job)

    for report in (det, gen):
        metric_lines = [
            line
            for line in (*report["whyMe"], *report["strengths"])
            if "measurable outcomes" in line or "quantified metrics" in line
        ]
        assert metric_lines, f"Expected quantified metric line in {report['whyMe']} / {report['strengths']}"
        joined = " ".join(metric_lines)
        assert "12M" in joined
        assert "99.95%" in joined
        assert "420ms" in joined
        for leaked in ("03", "23", "11", "2022", "2025"):
            assert leaked not in joined, f"Unexpected date/email fragment {leaked!r} in {joined!r}"
        for q in report["predictedQuestions"]:
            assert "skill-gap:" not in q["question"].lower(), q["question"]
            assert "the kubernetes experience gap" in q["question"].lower() or q["concernFlag"] != "skill-gap:kubernetes"


def test_batch_attaches_tailored_docs_and_prep_upgrades_master_linked_app(
    db: Any, user: Any
) -> None:
    """BatchService attaches existing tailored Resume & CoverLetter for the job,
    and InterviewPrep resolves tailored RecruiterReview even if app.resume_id was Master."""
    from src.plugins.applications.services.batch_service import _run_batch, create_batch
    from src.plugins.resume.services.tailoring import create_tailored_cover_letter

    master = _make_resume_with_skills(db, user)
    job = make_job(
        db,
        title="Backend Engineer",
        company="ChainTest Co",
        description="Build Python and SQL services.",
    )
    tailored_res, _ = create_tailored_resume(db, user, job, resume_id=master.id)
    tailored_cov, _ = create_tailored_cover_letter(db, user, job, resume_id=master.id)

    batch = create_batch(
        db,
        user=user,
        mode="review",
        job_ids=[job.id],
        consent_confirmed=False,
    )
    _run_batch(db, batch_id=batch.id, user_id=str(user.id))
    db.expire_all()
    from src.models.models import Application

    app = db.query(Application).filter(Application.job_id == job.id, Application.user_id == user.id).one()
    assert app.resume_id == tailored_res.id
    assert app.cover_letter_id == tailored_cov.id

    # Even if an application pointed at master.id, prep.py resolves tailored_res
    app.resume_id = master.id
    db.commit()
    pack = get_or_build_interview_prep(db, user, app.id, refresh=True)
    assert pack["resumeId"] == tailored_res.id
    assert pack["recruiterReviewSummary"] is not None

