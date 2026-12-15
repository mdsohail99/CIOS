"""Comprehensive unit tests for V2 -> V3 Backend Parity fixes (Workstreams 1-5)."""
from __future__ import annotations

import io
import json
import re
import sys
import types
import uuid
from decimal import Decimal
from typing import Any
from unittest import mock

import pytest
from _helpers import HEADERS, make_job, make_master_resume

from src.core.profiles import get_or_create_active_profile
from src.core.vault import llm_secret_name, set_secret
from src.models.models import AuditLog, Job, Profile, Resume
from src.plugins.agent import runner as agent_runner_mod
from src.plugins.agent.service_loader import load_agent_worker
from src.plugins.agent.services.browser_agent import (
    BrowserMission,
    _resolve_screening_fields_via_llm,
    _select_file_attachment,
)
from src.plugins.applications.services.rejection_learning import _infer_category
from src.plugins.jobs.services.job_quality import assess_job_quality
from src.plugins.jobs.services.strategy import compute_apply_strategy
from src.plugins.resume.services.doc_export import (
    _cover_content_to_markdown,
    _resume_content_to_markdown,
    export_document_bytes,
    verify_export_parity,
)
from src.plugins.resume.services.document_quality import (
    assess_document,
    cover_word_budget,
    resume_word_budget,
)
from src.plugins.resume.services.document_tailor import (
    _build_cover_tailor_prompt,
    _build_resume_tailor_prompt,
    _complete_with_budget_escalation,
    _deterministic_cover_content,
    _parse_and_sanitize_cover,
    _parse_resume_llm_response,
)
from src.plugins.resume.services.master_builder import build_deterministic_master_resume
from src.plugins.resume.services.parser import parse_resume_bytes
from src.plugins.resume.services.tailoring import get_active_master_cover_letter
from src.plugins.resume.services.tailoring_judge import JUDGE_MAX_TOKENS, judge_document
from src.services.gmail_sync import classify_email


def _enable_openai(client: Any, user: Any) -> None:
    r = client.put(
        "/api/v1/providers/openai/security",
        json={"enabled": True, "defaultModel": "gpt-4o-mini"},
        headers=HEADERS,
    )
    assert r.status_code == 200, r.text
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-parity-123456")


# ── Workstream 1: Resume Generation & Export ──────────────────────────────────


def test_resume_tailor_updates_bullets_skills_order_and_exports_with_2line_header(db: Any) -> None:
    master = {
        "name": "Alex Chen",
        "headline": "Backend Engineer",
        "email": "alex@example.com",
        "location": "Sydney, AU",
        "summary": "Backend engineer experienced with Python and PostgreSQL.",
        "skills": ["SQL", "Docker", "Python", "FastAPI"],
        "experience": [
            {
                "role": "Senior Backend Engineer",
                "company": "FinServe Corp",
                "location": "Sydney, AU",
                "dates": "2022 - Present",
                "bullets": [
                    "Built internal reporting scripts in SQL.",
                    "Reduced API latency by 40% using Python and FastAPI.",
                ],
                "detail": "Built internal reporting scripts in SQL.",
            }
        ],
    }
    job = make_job(db, title="FastAPI Engineer", company="Stripe", description="Need Python and FastAPI.")
    prompt = _build_resume_tailor_prompt(
        master_content=master,
        job=job,
        matched=["python", "fastapi"],
        missing=[],
        allowed_facts={"tech::python": "python", "tech::fastapi": "fastapi"},
        target_language="en",
    )
    assert '"bullets"' in prompt
    assert '"skills_order"' in prompt
    assert "<=25 words" in prompt

    llm_raw = json.dumps(
        {
            "summary": "Backend engineer targeting FastAPI Engineer at Stripe with Python and FastAPI.",
            "experience": [
                {
                    "index": 0,
                    "bullets": [
                        "Reduced API latency by 40% using Python and FastAPI.",
                        "Built internal reporting scripts in SQL.",
                    ],
                }
            ],
            "skills_order": ["FastAPI", "Python", "Docker", "SQL"],
            "highlighted_skills": ["FastAPI", "Python"],
        }
    )
    parsed = _parse_resume_llm_response(
        llm_raw,
        master,
        job_title="FastAPI Engineer",
        matched=["python", "fastapi"],
        missing=[],
        target_language="en",
    )
    assert parsed["experience"][0]["bullets"][0].startswith("Reduced API latency by 40%")
    assert parsed["skills"][:2] == ["FastAPI", "Python"]

    md = _resume_content_to_markdown(parsed)
    assert "**Senior Backend Engineer — FinServe Corp**\nSydney, AU | 2022 - Present" in md
    pdf_bytes = export_document_bytes("resume", parsed, "pdf")
    docx_bytes = export_document_bytes("resume", parsed, "docx")
    assert verify_export_parity(md, pdf_bytes, "pdf") is True
    assert verify_export_parity(md, docx_bytes, "docx") is True


def test_cover_prompt_word_budget_matches_quality_gate_budget() -> None:
    from src.plugins.resume.services.fact_provenance import (
        cover_content_to_text,
        flatten_structured_text,
    )

    job = Job(
        id=str(uuid.uuid4()), source="adzuna", external_id=str(uuid.uuid4()), content_hash="h",
        title="Senior Python Engineer", company="Nova Labs", location="Sydney, NSW",
        job_type="full-time", salary_currency="AUD", salary_min=1, salary_max=2, pay_period="year",
        salary_disclosed=True, description="Python, SQL and cloud delivery.", scam_signals=[],
        scam_score=0,
    )
    master = {
        "name": "Alex Chen",
        "summary": "Engineer delivering Python services.",
        "skills": ["Python"],
        "experience": [{
            "role": "Engineer",
            "company": "Acme",
            "bullets": ["Built Python services and data pipelines."] * 70,
        }],
    }
    master_cover = {
        "opening": "I build reliable Python systems.",
        "bodyParagraphs": ["Worked on PostgreSQL migrations and CI pipelines."] * 8,
        "closing": "Regards,\nAlex Chen",
    }
    combined = "\n".join(
        part for part in (
            flatten_structured_text(master),
            cover_content_to_text(master_cover),
        ) if part
    )
    floor, ceiling = cover_word_budget(combined)
    prompt = _build_cover_tailor_prompt(
        master_content=master,
        master_cover_content=master_cover,
        job=job,
        matched=["Python"],
        missing=[],
        candidate_name="Alex Chen",
        target_language="en",
    )
    target_line = next(ln for ln in prompt.splitlines() if "Length budget" in ln)
    match = re.search(r"(\d+)-(\d+) words total", target_line)
    assert match is not None
    t_lo, t_hi = int(match.group(1)), int(match.group(2))
    assert floor <= t_lo <= t_hi <= ceiling


def test_cover_short_draft_is_topped_up_to_quality_gate_floor() -> None:
    from src.plugins.resume.services.fact_provenance import (
        cover_content_to_text,
        flatten_structured_text,
    )
    from src.plugins.resume.services.tailoring_blocks import cover_dict_to_markdown

    job = Job(
        id=str(uuid.uuid4()), source="adzuna", external_id=str(uuid.uuid4()), content_hash="h",
        title="Senior Python Engineer", company="Nova Labs", location="Sydney, NSW",
        job_type="full-time", salary_currency="AUD", salary_min=1, salary_max=2, pay_period="year",
        salary_disclosed=True,
        description="Need Python, PostgreSQL and Docker for data pipeline delivery.",
        scam_signals=[], scam_score=0,
    )
    master = {
        "name": "Alex Chen",
        "summary": "Backend engineer delivering Python services and PostgreSQL data pipelines.",
        "skills": ["Python", "PostgreSQL", "Docker", "SQL", "FastAPI"],
        "experience": [
            {
                "role": "Senior Backend Engineer", "company": "Acme", "dates": "2021 - Present",
                "bullets": [
                    "Built Python services and data pipelines for reporting teams.",
                    "Reduced API latency by 40% with PostgreSQL indexing.",
                    "Automated CI deployments with Docker and GitHub Actions.",
                    "Migrated batch ETL jobs to scheduled workers with alerting.",
                ],
            },
            {
                "role": "Backend Engineer", "company": "Bluewave", "dates": "2018 - 2021",
                "bullets": [
                    "Designed FastAPI endpoints for internal billing workflows.",
                    "Implemented PostgreSQL schema migrations with rollback checks.",
                    "Added integration tests covering payment reconciliation paths.",
                ],
            },
            {
                "role": "Software Engineer", "company": "Cobalt Labs", "dates": "2016 - 2018",
                "bullets": [
                    "Maintained SQL reporting jobs for operations dashboards.",
                    "Containerized local development services using Docker Compose.",
                    "Built Python ingestion scripts for partner data feeds.",
                ],
            },
        ],
        "projects": [
            {"name": "Ledger API", "detail": "Built a Python and PostgreSQL reporting API with Docker packaging."},
        ],
        "education": [{"degree": "BSc Computer Science", "institution": "Sydney University", "year": "2016"}],
        "certifications": ["AWS Certified Developer"],
    }
    master_cover = {
        "opening": "I build reliable Python services and PostgreSQL data pipelines.",
        "bodyParagraphs": [
            "At Acme I delivered scheduled ETL jobs and reduced API latency with PostgreSQL indexing.",
            "At Bluewave I designed FastAPI endpoints and added integration tests for billing workflows.",
        ],
        "closing": "Kind regards,\nAlex Chen",
    }
    master_cover_text = cover_content_to_text(master_cover)
    combined = "\n".join(
        part for part in (flatten_structured_text(master), master_cover_text) if part
    )
    floor, ceiling = cover_word_budget(combined)
    raw = json.dumps({
        "greeting": "Dear Hiring Manager,",
        "opening": (
            "Built Python services and data pipelines aligns directly with the "
            "Senior Python Engineer role at Nova Labs."
        ),
        "bodyParagraphs": [
            "Delivered PostgreSQL pipelines and Python services for reporting workflows."
        ],
        "closing": "Thank you for considering my application to Nova Labs.\n\nKind regards,\nAlex Chen",
    })
    draft, _grounding = _parse_and_sanitize_cover(
        raw,
        master_content=master,
        master_cover_text=master_cover_text,
        job=job,
        matched=["Python", "PostgreSQL", "Docker"],
        candidate_name="Alex Chen",
        target_language="en",
    )
    cover_md = cover_dict_to_markdown(draft, candidate_name="Alex Chen")
    words = len(cover_md.split())
    assert floor <= words <= ceiling
    quality = assess_document(
        document_type="cover",
        candidate_text=cover_md,
        master_text=combined,
        target_company=job.company,
        target_role=job.title,
        target_language="en",
    )
    assert quality.publishable, [i.message for i in quality.hard_issues]


def test_word_budget_and_adaptive_token_escalation(client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    master_words = " ".join(["Python"] * 200)
    floor, ceiling = resume_word_budget(master_words)
    assert floor == 180 and ceiling == 220

    too_long = " ".join(["Python"] * 260)
    rep = assess_document(document_type="resume", candidate_text=f"# Alex\n\n{too_long}", master_text=f"# Alex\n\n{master_words}")
    assert any(i.code == "WORD_BUDGET" for i in rep.hard_issues)

    c_floor, c_ceil = cover_word_budget(" ".join(["word"] * 400))
    assert c_floor == 180 and c_ceil == 440

    _enable_openai(client, user)
    seen_budgets: list[int] = []

    def fake_complete(**kwargs: Any) -> Any:
        seen_budgets.append(int(kwargs["max_tokens"]))
        if len(seen_budgets) == 1:
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=""), finish_reason="length")],
                usage={"prompt_tokens": 50, "completion_tokens": kwargs["max_tokens"], "total_tokens": 50 + kwargs["max_tokens"]},
            )
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content='{"summary": "ok"}'), finish_reason="stop")],
            usage={"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
        )

    res = _complete_with_budget_escalation(
        db, user, task="tailoring", prompt="test", base_max_tokens=4096, litellm_fn=fake_complete
    )
    assert seen_budgets == [4096, 8192]
    assert res["content"] == '{"summary": "ok"}'

    # Judge uses 3000 base and retries at 6000 on length exhaustion
    assert JUDGE_MAX_TOKENS == 3000
    judge_budgets: list[int] = []

    def fake_judge(**kwargs: Any) -> Any:
        judge_budgets.append(int(kwargs["max_tokens"]))
        if len(judge_budgets) == 1:
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=""), finish_reason="length")],
                usage={},
            )
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content='{"score": 88, "verdict": "pass", "issues": []}'), finish_reason="stop")],
            usage={},
        )

    jres = judge_document(
        db, user, document_type="resume", candidate_text="# Alex", master_text="# Alex", litellm_fn=fake_judge
    )
    assert judge_budgets == [3000, 6000]
    assert jres.score == 88.0 and jres.passed is True


def test_patch_resume_inline_edit_invalidates_export_cache(client: Any, db: Any, user: Any) -> None:
    master = make_master_resume(db, user)
    master.pdf_artifact_key = f"users/{user.id}/documents/resume/{master.id}/export.pdf"
    master.docx_artifact_key = f"users/{user.id}/documents/resume/{master.id}/export.docx"
    db.commit()

    resp = client.patch(
        f"/api/v1/resumes/{master.id}",
        json={"content": {**(master.content or {}), "summary": "Updated summary via PATCH."}},
        headers=HEADERS,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["content"]["summary"] == "Updated summary via PATCH."
    assert body["pdfArtifactKey"] is None
    assert body["docxArtifactKey"] is None


# ── Workstream 2: Cover Letter Grounding, Cross-Profile Isolation & CRUD ──────


def test_cover_letter_profile_isolation_grounding_opener_and_crud(client: Any, db: Any, user: Any) -> None:
    prof_a = get_or_create_active_profile(db, user.id)
    prof_b = Profile(id=str(uuid.uuid4()), user_id=user.id, name="Data Profile", is_active=False)
    db.add(prof_b)
    db.commit()

    # Save master cover for Profile A via PUT /api/v1/cover-letters/master
    put_a = client.put(
        "/api/v1/cover-letters/master",
        json={"profileId": prof_a.id, "content": {"text": "Built FinLedger pipeline with 99.98% uptime."}},
        headers=HEADERS,
    )
    assert put_a.status_code == 200, put_a.text
    cov_a = put_a.json()
    assert cov_a["profileId"] == prof_a.id

    # Profile B must NOT inherit Profile A's master cover letter
    assert get_active_master_cover_letter(db, user.id, profile_id=prof_b.id) is None
    get_b = client.get(f"/api/v1/cover-letters/master?profileId={prof_b.id}", headers=HEADERS)
    assert get_b.status_code == 404

    # GET + PATCH master cover for Profile A
    get_a = client.get(f"/api/v1/cover-letters/master?profile_id={prof_a.id}", headers=HEADERS)
    assert get_a.status_code == 200
    patch_a = client.patch(
        f"/api/v1/cover-letters/{cov_a['id']}",
        json={"content": {"text": "Updated master cover text."}},
        headers=HEADERS,
    )
    assert patch_a.status_code == 200
    assert patch_a.json()["content"]["text"] == "Updated master cover text."

    # generate-master with saveAsDraft=True returns persisted CoverLetterOut
    gen = client.post(
        "/api/v1/cover-letters/generate-master",
        json={"notes": "Built Python microservices at Acme Corp reducing latency by 40%.", "saveAsDraft": True, "profileId": prof_b.id},
        headers=HEADERS,
    )
    assert gen.status_code == 200, gen.text
    gen_body = gen.json()
    assert gen_body["coverLetterId"] is not None
    assert gen_body["coverLetter"]["profileId"] == prof_b.id

    # Grounding includes master_cover facts & fallback opener avoids robotic "I am writing to..."
    job = make_job(db, title="Backend Engineer", company="Nova Labs", description="Need Python.")
    det = _deterministic_cover_content(
        master_content={"name": "Alex Chen", "skills": ["Python"], "experience": [{"role": "Engineer", "company": "Acme", "bullets": ["Cut API latency by 40%"]}]},
        job=job,
        matched=["python"],
        candidate_name="Alex Chen",
        target_language="en",
    )
    assert not det["opening"].lower().startswith("i am writing to")
    assert "Nova Labs" in det["opening"]

    # Closing name must appear only once in exported cover markdown
    cov_md = _cover_content_to_markdown(det, user=types.SimpleNamespace(name="Alex Chen", email="alex@example.com"))
    assert cov_md.count("Alex Chen") == 2  # once in header, once in signature

    # Fact present ONLY in master_cover survives _parse_and_sanitize_cover
    sanitized, report = _parse_and_sanitize_cover(
        json.dumps({
            "greeting": "Dear Hiring Manager,",
            "opening": "Building FinLedger maps directly to Backend Engineer at Nova Labs.",
            "bodyParagraphs": ["In FinLedger I maintained 99.98% uptime using Python."],
            "closing": "Kind regards,\nAlex Chen",
        }),
        master_content={"name": "Alex Chen", "skills": ["Python"], "experience": []},
        master_cover_text="Built FinLedger pipeline with 99.98% uptime.",
        job=job,
        matched=["python"],
        candidate_name="Alex Chen",
        target_language="en",
    )
    assert "99.98%" in sanitized["text"]
    assert report["grounded"] is True

    # Custom job document upload accepts .md and .txt
    up = client.post(
        f"/api/v1/jobs/{job.id}/documents/upload",
        data={"kind": "cover_letter"},
        files={"file": ("custom_cover.md", b"Dear Hiring Manager,\n\nGrounded note.", "text/markdown")},
        headers=HEADERS,
    )
    assert up.status_code == 201, up.text


def test_cover_content_to_text_dedupes_ui_shape_and_keeps_cover_under_budget() -> None:
    from src.plugins.resume.services.fact_provenance import cover_content_to_text

    body = "Built FinLedger pipeline with 99.98% uptime. " * 8
    text = cover_content_to_text(
        {"body": body.strip(), "text": body.strip(), "paragraphs": [body.strip(), body.strip()]}
    )
    assert text == body.strip()

    job = Job(
        id=str(uuid.uuid4()), source="adzuna", external_id=str(uuid.uuid4()), content_hash="h",
        title="Senior Python Engineer", company="Nova Labs", location="Sydney, NSW",
        job_type="full-time", salary_currency="AUD", salary_min=1, salary_max=2, pay_period="year",
        salary_disclosed=True, description="Python, React, SQL and cloud delivery.", scam_signals=[],
        scam_score=0,
    )
    master = {"name": "Alex Chen", "skills": ["Python", "React"], "experience": [
        {"role": "Engineer", "company": "Acme", "bullets": ["Cut API latency by 40%"]}
    ]}
    det = _deterministic_cover_content(
        master_content=master, job=job, matched=["python", "react"],
        candidate_name="Alex Chen", target_language="en", master_cover_text=body,
    )
    combined_words = len((body + " " + det["text"]).split())
    budget = cover_word_budget(body)
    assert combined_words <= budget[1] + 80, (combined_words, budget)
    report = assess_document(
        document_type="cover",
        candidate_text=det["text"],
        master_text=f"{body} {json.dumps(master)}",
        target_company=job.company,
        target_role=job.title,
    )
    assert report.publishable is True, report.hard_issues


def test_stream_tailor_defers_resume_when_cover_creation_fails(
    db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.resume.services import tailoring as tailoring_mod
    from src.plugins.resume.services.tailoring import stream_tailor_job_events

    make_master_resume(db, user)
    job = make_job(db, description="Needs python and react.")
    monkeypatch.setattr(
        tailoring_mod,
        "create_tailored_cover_letter",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("cover boom")),
    )
    events = list(
        stream_tailor_job_events(db, user, job, language_mode="auto", include_cover_letter=True)
    )
    assert events[-1]["stage"] == "error"
    assert db.query(Resume).filter(
        Resume.user_id == user.id, Resume.kind == "tailored", Resume.job_id == job.id
    ).count() == 0
    audits = db.query(AuditLog).filter(
        AuditLog.user_id == user.id, AuditLog.action == "resume.tailored"
    ).all()
    assert audits == []


# ── Workstream 3: Parser Fixes & Profile Extract-Resume Endpoint ──────────────


def test_parser_extracts_all_sections_and_profile_extract_resume_is_non_destructive(client: Any, db: Any, user: Any) -> None:
    md_resume = (
        "# Alex Chen\n"
        "Senior Backend Engineer\n"
        "Sydney, Australia | alex@example.com | +61 400 123 456 | https://linkedin.com/in/alexchen | https://github.com/alexchen\n\n"
        "## SUMMARY\n"
        "Backend engineer with 6+ years of experience building Python APIs.\n\n"
        "## EXPERIENCE\n"
        "**Senior Backend Engineer — FinServe Corp**\n"
        "Sydney, AU | 2020 - Present\n"
        "* Built FastAPI services handling 50k requests/day.\n\n"
        "## PROJECTS\n"
        "**OpenGateway** | https://github.com/alexchen/opengateway\n"
        "* Lightweight API gateway written in Python.\n\n"
        "## CERTIFICATIONS\n"
        "* AWS Certified Solutions Architect\n\n"
        "## LANGUAGES\n"
        "English, Mandarin\n"
    ).encode()

    parsed = parse_resume_bytes("alex.md", md_resume)
    assert parsed["location"] == "Sydney, Australia"
    assert "linkedin.com/in/alexchen" in parsed["linkedin"]
    assert "github.com/alexchen" in parsed["github"]
    assert parsed["portfolio"]
    assert len(parsed["projects"]) == 1
    assert parsed["certifications"] == [{"name": "AWS Certified Solutions Architect"}]
    assert parsed["languages"] == ["English", "Mandarin"]
    assert parsed["experience_years"] is not None and parsed["experience_years"] >= 5

    # master_builder reads profile.location (singular)
    prof = get_or_create_active_profile(db, user.id)
    prof.location = ["Melbourne, AU"]
    prof.roles = []
    db.commit()
    built = build_deterministic_master_resume("Built Python APIs.", profile=prof, user=user)
    assert built["location"] == "Melbourne, AU"

    # POST /api/v1/profiles/extract-resume returns preview without mutating Profile
    resp = client.post(
        "/api/v1/profiles/extract-resume",
        data={"use_llm": "false"},
        files={"file": ("alex.md", io.BytesIO(md_resume), "text/markdown")},
        headers=HEADERS,
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["mode"] == "deterministic"
    assert payload["extracted"]["fullName"] == "Alex Chen"
    assert "Sydney, Australia" in payload["extracted"]["location"]
    assert "linkedin.com/in/alexchen" in (payload["extracted"]["linkedinUrl"] or "")
    assert "roles" in payload["fieldsFound"]

    db.refresh(prof)
    assert prof.location == ["Melbourne, AU"]  # Profile NOT silently overwritten
    assert prof.roles == []


# ── Workstream 4: Chat Agent Persona, Context, Tools & SSE ────────────────────


def test_chat_agent_loads_copilot_persona_candidate_context_and_new_tools(db: Any, user: Any) -> None:
    graph, tools_mod = load_agent_worker()
    schema_names = {s["function"]["name"] for s in tools_mod.TOOL_SCHEMAS}
    assert schema_names == set(graph.PERMITTED_TOOLS)
    assert {"tailor_cover_letter", "tailor_patch_bullet", "ui_navigate", "check_posting", "get_job", "playbook_record_lesson"} <= schema_names

    persona = graph._load_chat_system_prompt()
    assert "CIOS Copilot" in persona
    assert "PROACTIVE FLAGS" in persona
    assert "EVIDENCE RULES" in persona

    # Candidate context includes profile + resume + active job
    prof = get_or_create_active_profile(db, user.id)
    prof.roles = ["Backend Engineer"]
    prof.salary_min = Decimal(140000)
    db.add(
        Resume(
            id=str(uuid.uuid4()),
            user_id=user.id,
            profile_id=prof.id,
            kind="master",
            version=1,
            approved=True,
            content={
                "name": "Alex Chen",
                "summary": "Python specialist.",
                "skills": ["Python", "FastAPI"],
                "experience": [{"role": "Engineer", "company": "Acme", "bullets": ["Built FastAPI services."]}],
            },
        )
    )
    job = make_job(db, title="Backend Engineer", company="Nova Labs", description="Python and FastAPI backend role.")
    db.commit()

    ctx_block = agent_runner_mod._build_candidate_context(db, user, {"jobId": job.id})
    assert "Backend Engineer" in ctx_block
    assert "Python specialist." in ctx_block
    assert "Nova Labs" in ctx_block

    # Exercise new tools directly through AgentToolContext
    tool_ctx = agent_runner_mod.AgentToolContext(db, user)
    nav = tool_ctx.ui_navigate_tool({"route": "/resume", "params": {"tab": "tailored"}}, {})
    assert nav["ui_action"] == {"type": "ui_navigate", "route": "/resume", "params": {"tab": "tailored"}}

    chk = tool_ctx.check_posting_tool({"job_id": job.id}, {})
    assert chk["summary"]["job_id"] == job.id
    assert chk["summary"]["quality_status"] in {"clean", "warning", "flagged", "expired"}

    got = tool_ctx.get_job_tool({"job_id": job.id}, {})
    assert got["summary"]["company"] == "Nova Labs"

    pb = tool_ctx.playbook_record_lesson_tool(
        {"ats_family": "copilot", "rule_key": "tone_pref", "resolution_pattern": "Prefer concise bullets under 20 words."},
        {},
    )
    assert pb["summary"]["saved"] is True

    # Single-intent routes through LLM tool loop when provider configured
    captured_msgs: list[Any] = []
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False

    def _fake_comp(**kw: Any) -> Any:
        captured_msgs.append(kw["messages"])
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(role="assistant", content="Verdict: looks solid.", tool_calls=None), finish_reason="stop")]
        )

    fake.completion = _fake_comp
    fake.completion_cost = lambda **kw: 0.002
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        r = graph.AgentRunner(
            tool_ctx.tools(), provider="openai", model="gpt-4o-mini"
        ).run("Show my applications", user_id=user.id, candidate_context=ctx_block)
    assert r["llm_status"] == "used"
    assert "CIOS Copilot" in captured_msgs[0][0]["content"]
    assert "Nova Labs" in captured_msgs[0][0]["content"]


# ── Workstream 5: SmartResolver, Quality, Strategy, Rejection, Email ──────────


def test_smart_resolver_and_workstream5_upgrades(db: Any, user: Any) -> None:
    class _FakeFormDecoder:
        @staticmethod
        def is_eeo_question(label: str) -> bool:
            return any(k in label.lower() for k in ("gender", "race", "veteran", "disability"))

    unresolved = [
        {"field_key": "degree", "label": "Highest degree earned", "type": "select", "options": ["Bachelor's", "Master's"]},
        {"field_key": "gender", "label": "Gender identity", "type": "select", "options": ["Male", "Female", "Decline"]},
        {"field_key": "visa", "label": "Will you require visa sponsorship?", "type": "select", "options": ["Yes", "No"]},
    ]
    llm_reply = json.dumps({
        "degree": {"decision": "FILL", "value": "bachelor's", "source": "resume"},
        "gender": {"decision": "FILL", "value": "Decline", "source": "profile"},
    })
    resolved, remaining = _resolve_screening_fields_via_llm(
        db,
        user,
        lambda _p: llm_reply,
        unresolved,
        candidate_facts={"summary": "BSc Computer Science", "skills": "Python"},
        mission=BrowserMission(job_url="https://example.com/apply", company="Acme", role="Engineer"),
        page_url="https://example.com/apply",
        form_decoder=_FakeFormDecoder(),
    )
    assert resolved == {"degree": "Bachelor's"}
    assert {r["field_key"] for r in remaining} == {"gender", "visa"}

    # File selector distinguishes cover letter input from resume input
    assert _select_file_attachment(
        db, user, BrowserMission(job_url="https://x.com", resume_file_path="/tmp/resume.pdf"),
        {"name": "resume_upload", "accept": ".pdf"}, "Upload Resume",
    ) == "/tmp/resume.pdf"
    assert _select_file_attachment(
        db, user, BrowserMission(job_url="https://x.com", resume_file_path="/tmp/resume.pdf"),
        {"name": "cover_letter_upload", "accept": ".pdf"}, "Upload Cover Letter",
    ) is None

    # Job quality trusted source exemption + confidence
    trusted_q = assess_job_quality({
        "title": "Backend Engineer",
        "company": "",
        "source": "greenhouse",
        "url": "https://boards.greenhouse.io/acme/jobs/123",
        "location": "Sydney",
        "description": "Build distributed Python and PostgreSQL services for our payments platform with full ownership across architecture, testing, and production reliability.",
    })
    assert "no-company-info" not in trusted_q["signals"]
    assert trusted_q["confidence"] == 0.9

    # Strategy evidence floor + upskill actions + holdUntil
    strat = compute_apply_strategy(
        80,
        missing_skills=["kubernetes", "terraform"],
        evidence_coverage=30.0,
    )
    assert strat["label"] == "hold"
    assert strat["holdUntil"] is not None
    assert [u["skill"] for u in strat["upskillActions"]] == ["kubernetes", "terraform"]

    # Rejection learning salary & location inference
    prof = Profile(id=str(uuid.uuid4()), user_id=user.id, name="P", location=["Sydney"], salary_min=Decimal(150000))
    low_sal_job = Job(id=str(uuid.uuid4()), source="test", external_id="1", content_hash="h1", title="Engineer", company="Co", location="Sydney", salary_min=Decimal(90000), description="Great team.")
    cat_s, _ = _infer_category(None, low_sal_job, prof)
    assert cat_s == "salary"

    wrong_loc_job = Job(id=str(uuid.uuid4()), source="test", external_id="2", content_hash="h2", title="Engineer", company="Co", location="Berlin", remote=False, description="Great team.")
    cat_l, _ = _infer_category(None, wrong_loc_job, prof)
    assert cat_l == "location"

    # Email assessment link classification
    kind, conf = classify_email("Your HackerRank Coding Challenge", "recruiting@acme.com", "Complete the online assessment within 72 hours.")
    assert kind == "assessment" and conf >= 0.80


def test_run_agent_chat_commits_agent_run_before_llm_releasing_sqlite_write_lock(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """SQLite must NOT hold an uncommitted writer lock across long AgentRunner.run() turns."""
    import sqlite3

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.models.models import Base, User

    db_file = tmp_path / "concurrent_agent.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False, "timeout": 1.0})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)

    with SessionLocal() as setup_db:
        u = User(id=str(uuid.uuid4()), email="locktest@example.com", name="Lock Test", password_hash="x")
        setup_db.add(u)
        setup_db.commit()
        user_id = u.id

    concurrent_write_ok = {"ok": False, "run_visible": False}
    graph_mod, _ = load_agent_worker()
    orig_run = graph_mod.AgentRunner.run

    def _spy_run(self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        # While AgentRunner.run is active, an independent SQLite connection MUST be able to
        # read the committed AgentRun(status='running') AND write without OperationalError: database is locked.
        conn = sqlite3.connect(str(db_file), timeout=0.5)
        try:
            row = conn.execute("SELECT status FROM agent_runs WHERE user_id = ?", (user_id,)).fetchone()
            concurrent_write_ok["run_visible"] = row is not None and row[0] == "running"
            conn.execute("UPDATE users SET name = 'Concurrent Writer OK' WHERE id = ?", (user_id,))
            conn.commit()
            concurrent_write_ok["ok"] = True
        finally:
            conn.close()
        return orig_run(self, *args, **kwargs)

    monkeypatch.setattr(graph_mod.AgentRunner, "run", _spy_run)

    with SessionLocal() as chat_db:
        u_obj = chat_db.query(User).filter(User.id == user_id).first()
        res = agent_runner_mod.run_agent_chat(chat_db, u_obj, "Hello there")
        assert res["status"] == "succeeded"

    assert concurrent_write_ok["run_visible"] is True
    assert concurrent_write_ok["ok"] is True

    # SQL / database-locked tracebacks never leak into sanitised step/error text
    raw_sql_err = "(sqlite3.OperationalError) database is locked [SQL: INSERT INTO agent_runs (id) VALUES (?)]"
    clean = agent_runner_mod.sanitise_step_detail(raw_sql_err)
    assert "sqlite3" not in clean.lower()
    assert "insert into" not in clean.lower()
    assert "database" in clean.lower()
    engine.dispose()
