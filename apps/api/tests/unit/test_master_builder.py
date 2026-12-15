"""Phase 8.3 unit tests: AI Master Resume & Cover Letter Builder / Polisher."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from _helpers import HEADERS

from src.models.models import ConfigEntry, CoverLetter, Resume
from src.plugins.resume.services.master_builder import (
    _BANNED_COVER_OPENERS,
    HUMAN_COVER_LETTER_TEMPLATE,
    MASTER_COVER_SYSTEM_PROMPT,
    generate_master_cover_letter,
    generate_master_resume,
    validate_master_cover_letter,
)


def _mock_llm_response(content: str) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=150, total_tokens=250),
    )

RAW_NOTES = """
# Maya Patel
maya.patel@example.com | +61-400-222-333

## Summary
Backend engineer focused on Python and PostgreSQL services.

## Skills
Python, FastAPI, PostgreSQL, Docker

## Experience
Backend Engineer — Harbour Cloud (2022 - 2025)
- Built ingestion pipelines handling 5M events/day with 99.9% uptime.
- Reduced p95 query latency by 35% using PostgreSQL indexing.

## Education
BSc Computer Science — University of Melbourne (2021)
"""


def _valid_master_cover_letter() -> str:
    """Old-format cover letter (350+ words, grounded in RAW_NOTES) for validation tests."""
    return """Maya Patel
Melbourne | +61-400-222-333 | [Email](mailto:maya.patel@example.com)
[LinkedIn](https://linkedin.com/in/test-user)

Dear Pacific Horizon Hiring Team,

Building Python and PostgreSQL ingestion pipelines at Harbour Cloud that handled 5M events/day and cut p95 latency by 35% aligns directly with the Senior Backend Engineer role at Pacific Horizon. The work brought together careful data modeling, steady operational habits, and clear communication with the teams who depended on those pipelines every day. I enjoy turning complex data flows into dependable services that people can rely on, and I keep the needs of the people using the product at the center of every technical decision.

At Harbour Cloud, I designed FastAPI services with Docker so that releases stayed predictable and easy to support. I wrote integration tests around the most important paths, reviewed changes with care, and documented the decisions that mattered to the team. Those habits helped us catch problems early and keep the systems easy for others to maintain. I also made time to explain tradeoffs in plain language so that priorities stayed clear when deadlines were tight, which helped the team move with confidence instead of guesswork.

I also mentored two junior engineers and worked closely with product and operations partners to keep priorities clear. That experience taught me to ask useful questions, listen carefully, and leave systems simpler than I found them. I believe that strong engineering comes from consistent ownership and honest communication. When a teammate needs context, I try to share the reasoning behind a decision rather than only the final answer, so the team can make better choices together over time.

My day-to-day approach is practical and collaborative. I start by understanding how a system is used, then look for the simplest change that improves reliability or clarity. I write down tradeoffs, keep changes small, and measure the result before moving on. That discipline helps a team move quickly without creating avoidable surprises for customers or colleagues, and it keeps the work easy to review, test, and support after release.

Thank you for your consideration of my background. I would welcome the chance to discuss how my experience with Python, PostgreSQL, FastAPI, and Docker can support your engineering team at Pacific Horizon. I am ready to learn the details of your current platform and contribute to the next stage of your roadmap with the same care I bring to every service I build.

Kind regards,

Maya Patel"""


def _enable_mock_provider(db: Any, user_id: str, *, provider_id: str = "openai") -> None:
    db.add(
        ConfigEntry(
            user_id=user_id,
            plugin_id=f"provider:{provider_id}",
            key="security",
            value={"enabled": True, "defaultModel": "gpt-4o-mini"},
        )
    )
    db.commit()


def test_generate_master_resume_offline_deterministic_and_draft_persistence(
    client: Any, db: Any, user: Any
) -> None:
    """Offline fallback parses career notes into structured JSON and saves an unapproved draft."""
    resp = client.post(
        "/api/v1/resumes/generate-master",
        headers=HEADERS,
        json={
            "notes": RAW_NOTES,
            "targetRole": "Senior Backend Engineer",
            "saveAsDraft": True,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["usedLlm"] is False
    assert data["resumeId"] is not None
    assert isinstance(data["notes"], list) and data["notes"]

    content = data["content"]
    assert content["name"] == "Maya Patel"
    assert content["email"] == "maya.patel@example.com"
    assert any(s.lower() == "python" for s in content["skills"])
    assert any(s.lower() == "postgresql" for s in content["skills"])
    assert content["experience"]
    assert content["experience"][0]["company"] == "Harbour Cloud"
    assert content["education"]
    assert content["education"][0]["institution"] == "University of Melbourne"

    saved = db.query(Resume).filter(Resume.id == data["resumeId"]).first()
    assert saved is not None
    assert saved.kind == "master"
    assert saved.approved is False
    assert saved.user_id == user.id

    # saveAsDraft=False does not persist a new Resume row
    before_count = db.query(Resume).filter(Resume.user_id == user.id).count()
    resp_preview = client.post(
        "/api/v1/resumes/generate-master",
        headers=HEADERS,
        json={
            "notes": RAW_NOTES,
            "saveAsDraft": False,
        },
    )
    assert resp_preview.status_code == 200, resp_preview.text
    assert resp_preview.json()["resumeId"] is None
    assert db.query(Resume).filter(Resume.user_id == user.id).count() == before_count


def test_generate_master_resume_llm_strips_fabrications_and_scrubs_pii(
    db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mocked LLM call scrubs PII outbound and strips invented employers/degrees/skills."""
    _enable_mock_provider(db, user.id, provider_id="openai")
    from src.core.vault import set_secret

    set_secret(f"llm_{user.id}_openai", "sk-test-fake-key-123456")

    captured_messages: list[dict[str, Any]] = []

    def _fake_litellm(**kwargs: Any) -> dict[str, Any]:
        captured_messages.extend(kwargs.get("messages") or [])
        payload = {
            "name": "Maya Patel",
            "fullName": "Maya Patel",
            "headline": "Backend Engineer",
            "email": "maya.patel@example.com",
            "phone": "+61-400-222-333",
            "summary": "Backend engineer with Python and PostgreSQL delivery. Invented Kubernetes architect at Meta Corp.",
            "skills": ["Python", "PostgreSQL", "Rust", "Kubernetes"],
            "experience": [
                {
                    "role": "Backend Engineer",
                    "company": "Harbour Cloud",
                    "dates": "2022 - 2025",
                    "bullets": [
                        "Built ingestion pipelines handling 5M events/day with 99.9% uptime.",
                        "Migrated 900 servers at Google Cloud in 2019.",
                    ],
                },
                {
                    "role": "Staff Engineer",
                    "company": "Meta Corp",
                    "dates": "2018 - 2021",
                    "bullets": ["Invented role that was never in notes."],
                },
            ],
            "education": [
                {
                    "degree": "BSc Computer Science",
                    "institution": "University of Melbourne",
                    "year": "2021",
                },
                {
                    "degree": "PhD Machine Learning",
                    "institution": "Stanford University",
                    "year": "2017",
                },
            ],
        }
        return _mock_llm_response(json.dumps(payload))

    content, used_llm, notes = generate_master_resume(
        db,
        user,
        notes=RAW_NOTES,
        target_role="Backend Engineer",
        litellm_fn=_fake_litellm,
    )

    assert used_llm is True
    # Outbound cloud prompt must NOT contain raw email/phone PII
    joined_outbound = "\n".join(str(m.get("content") or "") for m in captured_messages)
    assert "maya.patel@example.com" not in joined_outbound
    assert "+61-400-222-333" not in joined_outbound

    # Grounding must preserve real employer/degree/skills and strip invented ones
    companies = [e["company"] for e in content["experience"]]
    assert "Harbour Cloud" in companies
    assert "Meta Corp" not in companies
    all_bullets = " ".join(b for e in content["experience"] for b in e.get("bullets") or [])
    assert "Google Cloud" not in all_bullets
    assert "5M events/day" in all_bullets

    institutions = [e["institution"] for e in content["education"]]
    assert "University of Melbourne" in institutions
    assert "Stanford University" not in institutions

    skills_low = {s.lower() for s in content["skills"]}
    assert "python" in skills_low
    assert "postgresql" in skills_low
    assert "rust" not in skills_low
    assert "kubernetes" not in skills_low
    assert "Meta Corp" not in content["summary"]
    assert notes  # diagnostics recorded stripped fabrications


def test_generate_master_resume_merges_existing_content_and_validates_empty(
    client: Any,
) -> None:
    """Polishing existingContent preserves untouched fields; empty payload returns 422."""
    r_bad = client.post(
        "/api/v1/resumes/generate-master",
        headers=HEADERS,
        json={"notes": "   "},
    )
    assert r_bad.status_code == 422

    r_polish = client.post(
        "/api/v1/resumes/generate-master",
        headers=HEADERS,
        json={
            "notes": "",
            "existingContent": {
                "name": "Liam Chen",
                "summary": "Platform engineer building FastAPI services.",
                "skills": ["Python", "FastAPI"],
                "experience": [
                    {
                        "role": "Platform Engineer",
                        "company": "Orbit Systems",
                        "dates": "2023 - 2025",
                        "bullets": ["Maintained CI/CD pipelines."],
                    }
                ],
            },
            "saveAsDraft": False,
        },
    )
    assert r_polish.status_code == 200, r_polish.text
    polished = r_polish.json()["content"]
    assert polished["name"] == "Liam Chen"
    assert polished["experience"][0]["company"] == "Orbit Systems"


def test_generate_master_cover_letter_offline_and_llm_grounding(
    client: Any, db: Any, user: Any
) -> None:
    """Cover letter endpoint works offline without cliches and grounds LLM prose."""
    resp = client.post(
        "/api/v1/cover-letters/generate-master",
        headers=HEADERS,
        json={
            "notes": "Built Python and PostgreSQL ingestion pipelines at Harbour Cloud handling 5M events/day and cutting p95 latency by 35%.",
            "targetRole": "Senior Backend Engineer",
            "company": "Pacific Horizon",
            "tone": "direct",
        },
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["usedLlm"] is False
    text = payload["content"]
    assert "Pacific Horizon" in text
    assert "Senior Backend Engineer" in text
    assert "Harbour Cloud" in text
    low = text.lower()
    for opener in _BANNED_COVER_OPENERS:
        assert opener not in low

    # Mocked LLM cover letter strips fabricated employer/metric sentence
    _enable_mock_provider(db, user.id, provider_id="openai")
    from src.core.vault import set_secret

    set_secret(f"llm_{user.id}_openai", "sk-test-fake-key-789012")

    def _fake_cover_llm(**_kwargs: Any) -> dict[str, Any]:
        letter = (
            "Dear Pacific Horizon Hiring Team,\n\n"
            "My work building Python and PostgreSQL ingestion pipelines at Harbour Cloud handling 5M events/day "
            "aligns directly with the Senior Backend Engineer role at Pacific Horizon.\n\n"
            "Reducing p95 latency by 35% kept services dependable under peak traffic. "
            "At Meta Corp in 2016 I also rewrote their Rust compiler for 100M users.\n\n"
            "Kind regards,"
        )
        return _mock_llm_response(letter)

    llm_text, used_llm = generate_master_cover_letter(
        db,
        user,
        notes="Built Python and PostgreSQL ingestion pipelines at Harbour Cloud handling 5M events/day and cutting p95 latency by 35%.",
        target_role="Senior Backend Engineer",
        company="Pacific Horizon",
        tone="professional",
        litellm_fn=_fake_cover_llm,
    )
    assert used_llm is True
    assert "Harbour Cloud" in llm_text
    assert "35%" in llm_text
    assert "Meta Corp" not in llm_text
    assert "Rust" not in llm_text


def test_generate_master_cover_letter_from_stored_master_resume(
    client: Any, db: Any, user: Any
) -> None:
    """Blank notes fall back to the stored master resume; missing master returns 400."""
    missing = client.post(
        "/api/v1/cover-letters/generate-master",
        headers=HEADERS,
        json={"targetRole": "Backend Engineer"},
    )
    assert missing.status_code == 400

    saved = client.put(
        "/api/v1/resumes/master",
        headers=HEADERS,
        json={
            "content": {
                "fullName": "Maya Patel",
                "summary": "Backend engineer focused on Python and PostgreSQL services.",
                "skills": ["Python", "PostgreSQL"],
                "experience": [
                    {
                        "role": "Backend Engineer",
                        "company": "Harbour Cloud",
                        "dates": "2022 - 2025",
                        "bullets": [
                            "Built ingestion pipelines handling 5M events/day with 99.9% uptime.",
                            "Reduced p95 query latency by 35% using PostgreSQL indexing.",
                        ],
                    }
                ],
                "education": [
                    {
                        "degree": "BSc Computer Science",
                        "institution": "University of Melbourne",
                        "year": "2021",
                    }
                ],
            }
        },
    )
    assert saved.status_code in (200, 201), saved.text

    generated = client.post(
        "/api/v1/cover-letters/generate-master",
        headers=HEADERS,
        json={"targetRole": "Senior Backend Engineer", "saveAsDraft": True},
    )
    assert generated.status_code == 200, generated.text
    body = generated.json()
    assert body["usedLlm"] is False
    assert "Harbour Cloud" in body["content"]
    assert "Senior Backend Engineer" in body["content"]
    assert "35%" in body["content"]
    assert body["coverLetterId"] is not None
    assert body["coverLetter"]["kind"] == "master"
    row = db.query(CoverLetter).filter(CoverLetter.id == body["coverLetterId"]).first()
    assert row is not None
    assert "Harbour Cloud" in row.content["text"]


def test_validate_master_cover_letter_matches_old_cios_rules() -> None:
    """Old CIOS HARD RULES, word band, forbidden terms, and placeholders are enforced."""
    assert MASTER_COVER_SYSTEM_PROMPT == HUMAN_COVER_LETTER_TEMPLATE
    assert "HARD RULES — apply to every letter, no exceptions" in HUMAN_COVER_LETTER_TEMPLATE
    assert "OUTPUT TEMPLATE — fill this exact shape" in HUMAN_COVER_LETTER_TEMPLATE

    valid = _valid_master_cover_letter()
    assert len(valid.split()) >= 350
    assert validate_master_cover_letter(valid) == []

    assert validate_master_cover_letter("") == ["cover letter is empty"]
    too_long = validate_master_cover_letter(valid + " " + "word " * 350)
    assert any(v.startswith("too long:") for v in too_long)

    bad = validate_master_cover_letter(
        "I am writing to express my interest. I leverage robust solutions to guarantee success "
        "at [Company Name] for the [Job Title] role. Dear [Hiring Manager],"
    )
    assert any(v.startswith("too short:") for v in bad)
    assert "forbidden opener phrase: 'i am writing to express my interest'" in bad
    assert "forbidden buzzword: 'leverage'" in bad
    assert "forbidden buzzword: 'robust'" in bad
    assert "review for unsupported absolute claim: 'guarantee'" in bad
    assert "contains an unfilled placeholder: '[company name]'" in bad
    assert "contains an unfilled placeholder: '[job title]'" in bad
    assert "contains an unfilled placeholder: '[hiring manager]'" in bad


def test_generate_master_cover_letter_uses_old_cios_template_validation_and_fix_loop(
    db: Any, user: Any
) -> None:
    """Old template is used, violations trigger the fix prompt, and valid old-format output is kept."""
    _enable_mock_provider(db, user.id, provider_id="openai")
    from src.core.vault import set_secret

    set_secret(f"llm_{user.id}_openai", "sk-test-fake-key-345678")

    master_content = {
        "fullName": "Maya Patel",
        "email": "maya.patel@example.com",
        "phone": "+61-400-222-333",
        "location": "Melbourne",
        "linkedin": "https://linkedin.com/in/test-user",
        "headline": "Backend Engineer",
        "skills": ["Python", "PostgreSQL", "FastAPI", "Docker"],
        "summary": "Backend engineer focused on Python and PostgreSQL services.",
        "experience": [
            {
                "role": "Backend Engineer",
                "company": "Harbour Cloud",
                "dates": "2022 - 2025",
                "bullets": [
                    "Built Python and PostgreSQL ingestion pipelines handling 5M events/day with 99.9% uptime.",
                    "Cut p95 latency by 35% using PostgreSQL indexing.",
                ],
            }
        ],
    }
    notes = (
        "Built Python and PostgreSQL ingestion pipelines at Harbour Cloud handling 5M events/day and "
        "cutting p95 latency by 35%. Designed FastAPI services with Docker and wrote integration tests. "
        "Mentored two junior engineers."
    )
    bad_letter = (
        "I am writing to express my interest in the role. I leverage robust solutions to guarantee "
        "success at [Company Name].\n\n"
        "Kind regards,\nMaya Patel"
    )
    valid_letter = _valid_master_cover_letter()

    captured_prompts: list[str] = []

    def _fake_cover_llm(**kwargs: Any) -> dict[str, Any]:
        messages = kwargs.get("messages") or []
        captured_prompts.append("\n".join(str(m.get("content") or "") for m in messages))
        content = bad_letter if len(captured_prompts) == 1 else valid_letter
        return _mock_llm_response(content)

    text, used_llm = generate_master_cover_letter(
        db,
        user,
        notes=notes,
        target_role="Senior Backend Engineer",
        company="Pacific Horizon",
        tone="professional",
        master_content=master_content,
        litellm_fn=_fake_cover_llm,
    )

    assert used_llm is True
    assert len(captured_prompts) == 2
    assert "HARD RULES — apply to every letter, no exceptions" in captured_prompts[0]
    assert "You are an expert career coach." in captured_prompts[0]
    assert "Strictly one full page (350-500 words)." in captured_prompts[0]
    assert "The cover letter below has compliance issues:" in captured_prompts[1]
    assert "Rewrite fixing ONLY those issues." in captured_prompts[1]
    assert "### Letter to fix:" in captured_prompts[1]
    assert "forbidden opener phrase" in captured_prompts[1]

    # Old-format header, salutation, and sign-off line breaks survive grounding.
    assert "Maya Patel\nMelbourne | +61-400-222-333" in text
    assert "[Email](mailto:maya.patel@example.com)" in text
    assert "[LinkedIn](https://linkedin.com/in/test-user)" in text
    assert "Dear Pacific Horizon Hiring Team," in text
    assert "Thank you for your consideration of my background." in text
    assert "Kind regards,\n\nMaya Patel" in text

    low = text.lower()
    assert "i am writing to express my interest" not in low
    assert "leverage" not in low
    assert "robust" not in low
    assert "guarantee" not in low
    assert "[company name]" not in low
    assert "Harbour Cloud" in text
    assert "35%" in text


def test_master_builder_respects_local_only_privacy_lock(db: Any, user: Any) -> None:
    """When Local-only Privacy Lock is enabled with a cloud provider, builder falls back offline."""
    _enable_mock_provider(db, user.id, provider_id="openai")
    db.add(
        ConfigEntry(
            user_id=user.id,
            plugin_id="llm",
            key="routing",
            value={"localOnlyPrivacyLock": True, "scrubPiiForCloud": True, "taskModels": {}},
        )
    )
    db.commit()

    def _must_not_call(**_kwargs: Any) -> Any:
        raise AssertionError("Cloud LLM must not be called when Privacy Lock is active")

    content, used_llm, notes = generate_master_resume(
        db,
        user,
        notes=RAW_NOTES,
        target_role="Backend Engineer",
        litellm_fn=_must_not_call,
    )
    assert used_llm is False
    assert content["name"] == "Maya Patel"
    assert any("Privacy Lock" in n for n in notes)

    cover_text, cover_used_llm = generate_master_cover_letter(
        db,
        user,
        notes="Built Python APIs at Harbour Cloud.",
        target_role="Backend Engineer",
        litellm_fn=_must_not_call,
    )
    assert cover_used_llm is False
    assert "Harbour Cloud" in cover_text


def test_master_resume_prompt_has_full_banned_list_and_bullet_rules() -> None:
    from src.plugins.resume.services.document_quality import FORBIDDEN_BUZZWORDS
    from src.plugins.resume.services.master_builder import (
        MASTER_RESUME_SYSTEM_PROMPT,
        RESUME_BULLET_FORMAT,
    )

    for phrase in FORBIDDEN_BUZZWORDS:
        assert phrase in MASTER_RESUME_SYSTEM_PROMPT, f"missing banned phrase: {phrase}"
    assert "Start with * (asterisk), not - (dash)" in RESUME_BULLET_FORMAT
    assert "Maximum 5 bullets per role." in MASTER_RESUME_SYSTEM_PROMPT


def test_master_cover_surfaces_violations_and_early_exit(db: Any, user: Any) -> None:
    from src.core.llm.router import LlmRouterError
    from src.core.vault import set_secret

    _enable_mock_provider(db, user.id, provider_id="openai")
    set_secret(f"llm_{user.id}_openai", "sk-test-fake-key-cover-exit")

    bad_letter = (
        "I am writing to express my interest in the role. I leverage robust solutions at [Company Name].\n\n"
        "Kind regards,\nMaya Patel"
    )
    calls = 0

    def _fail_on_retry(**_kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _mock_llm_response(bad_letter)
        raise LlmRouterError("provider down")

    res = generate_master_cover_letter(
        db,
        user,
        notes="Built Python APIs at Harbour Cloud.",
        target_role="Backend Engineer",
        company="Pacific Horizon",
        master_cover=bad_letter,
        return_dict=True,
        litellm_fn=_fail_on_retry,
    )
    assert isinstance(res, dict)
    assert res["violations"]
    assert any("forbidden opener" in v for v in res["violations"])
    assert res["early_exit_reason"]
    assert "LlmRouterError" in res["early_exit_reason"]


def test_generate_master_cover_endpoint_exposes_violations_and_early_exit(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Offline response always includes violations list & earlyExitReason field
    offline = client.post(
        "/api/v1/cover-letters/generate-master",
        headers=HEADERS,
        json={"notes": "Built Python APIs at Harbour Cloud.", "targetRole": "Backend Engineer"},
    )
    assert offline.status_code == 200, offline.text
    offline_body = offline.json()
    assert offline_body["violations"] == []
    assert offline_body["earlyExitReason"] is None

    # Mock service return to verify HTTP schema forwards violations & earlyExitReason verbatim
    import importlib

    resume_router = importlib.import_module("src.plugins.resume.router")
    monkeypatch.setattr(
        resume_router,
        "generate_master_cover_letter",
        lambda *_a, **_kw: {
            "cover_letter": "Draft cover letter.",
            "used_llm": True,
            "violations": ["forbidden buzzword: 'leverage'"],
            "early_exit_reason": "LlmRouterError: provider down",
        },
    )
    resp = client.post(
        "/api/v1/cover-letters/generate-master",
        headers=HEADERS,
        json={"notes": "Built Python APIs at Harbour Cloud.", "targetRole": "Backend Engineer"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["violations"] == ["forbidden buzzword: 'leverage'"]
    assert body["earlyExitReason"] == "LlmRouterError: provider down"


