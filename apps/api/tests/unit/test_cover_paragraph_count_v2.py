"""V2 paragraph-count parity for tailored cover letters."""
from __future__ import annotations

import json
import uuid

from src.models.models import Job
from src.plugins.resume.services.document_tailor import (
    _build_cover_tailor_prompt,
    _deterministic_cover_content,
    _parse_and_sanitize_cover,
)
from src.plugins.resume.services.tailoring_blocks import (
    cover_paragraph_count,
    cover_paragraph_targets,
    resume_dict_to_markdown,
)


def _job() -> Job:
    return Job(
        id=str(uuid.uuid4()), source="adzuna", external_id=str(uuid.uuid4()), content_hash="h",
        title="Backend Engineer", company="Nova Labs", location="Sydney, NSW",
        job_type="full-time", salary_currency="AUD", salary_min=1, salary_max=2, pay_period="year",
        salary_disclosed=True,
        description="Need Python, PostgreSQL and Docker for data pipeline delivery.",
        scam_signals=[], scam_score=0,
    )


def _master() -> dict:
    return {
        "name": "Alex Chen",
        "summary": "Backend engineer building Python data pipelines with PostgreSQL.",
        "skills": ["Python", "PostgreSQL", "Docker", "SQL"],
        "experience": [
            {
                "role": "Backend Engineer", "company": "Acme", "dates": "2021 - Present",
                "bullets": [
                    "Built Python services and data pipelines for reporting teams.",
                    "Reduced API latency by 40% with PostgreSQL indexing.",
                    "Automated CI deployments with Docker and GitHub Actions.",
                ],
            },
            {
                "role": "Software Engineer", "company": "Bluewave", "dates": "2018 - 2021",
                "bullets": [
                    "Designed FastAPI endpoints for internal billing workflows.",
                    "Implemented PostgreSQL schema migrations with rollback checks.",
                ],
            },
        ],
        "projects": [{"name": "Ledger API", "detail": "Built a Python and PostgreSQL reporting API."}],
        "certifications": ["AWS Certified Developer"],
    }


FIVE_PARA_MASTER_COVER = (
    "Alex Chen\nSydney, NSW\n\n"
    "Dear Hiring Manager,\n\n"
    "I build reliable Python services and PostgreSQL data pipelines.\n\n"
    "At Acme I built Python services and data pipelines for reporting teams.\n\n"
    "At Acme I reduced API latency by 40% with PostgreSQL indexing.\n\n"
    "At Acme I automated CI deployments with Docker and GitHub Actions.\n\n"
    "Thank you for considering my application to Nova Labs.\n\n"
    "Kind regards,\nAlex Chen"
)

FOUR_PARA_MASTER_COVER = (
    "Dear Hiring Manager,\n\n"
    "I build reliable Python services and PostgreSQL data pipelines.\n\n"
    "At Acme I built Python services and data pipelines for reporting teams.\n\n"
    "At Acme I reduced API latency by 40% with PostgreSQL indexing.\n\n"
    "Thank you for considering my application.\n\n"
    "Kind regards,\nAlex Chen"
)


def test_cover_paragraph_targets_matches_master() -> None:
    assert cover_paragraph_count(FIVE_PARA_MASTER_COVER) == 5
    assert cover_paragraph_targets(FIVE_PARA_MASTER_COVER) == (5, 3)
    assert cover_paragraph_targets(FOUR_PARA_MASTER_COVER) == (4, 2)
    assert cover_paragraph_targets("") == (5, 3)
    assert cover_paragraph_targets("Single short master paragraph.") == (3, 1)


def test_cover_prompt_requests_exact_master_paragraph_count() -> None:
    master_cover = {
        "body": FIVE_PARA_MASTER_COVER,
    }
    prompt = _build_cover_tailor_prompt(
        master_content=_master(),
        master_cover_content=master_cover,
        job=_job(),
        matched=["Python"],
        missing=[],
        candidate_name="Alex Chen",
        target_language="en",
    )
    assert "EXACTLY 3 body paragraphs" in prompt
    assert "exactly 5 content paragraphs total" in prompt
    assert "NEVER add or merge paragraphs" in prompt

    one_para = _build_cover_tailor_prompt(
        master_content=_master(),
        master_cover_content={"body": "Single grounded master paragraph about Python."},
        job=_job(),
        matched=["Python"],
        missing=[],
        candidate_name="Alex Chen",
        target_language="en",
    )
    assert "EXACTLY 1 body paragraph)" in one_para or "EXACTLY 1 body paragraph," in one_para


def test_cover_parser_merges_to_exact_paragraph_count_without_dropping_text() -> None:
    job = _job()
    raw = json.dumps({
        "greeting": "Dear Hiring Manager,",
        "opening": (
            "Built Python services and data pipelines aligns directly with the "
            "Backend Engineer role at Nova Labs."
        ),
        "bodyParagraphs": [
            "Built Python services and data pipelines for reporting teams.",
            "Reduced API latency by 40% with PostgreSQL indexing.",
            "Automated CI deployments with Docker and GitHub Actions.",
            "Built Python services with Docker and PostgreSQL.",
            "Reduced API latency with PostgreSQL indexing.",
        ],
        "closing": "Thank you for considering my application to Nova Labs.\n\nKind regards,\nAlex Chen",
    })
    draft, _report = _parse_and_sanitize_cover(
        raw,
        master_content=_master(),
        master_cover_text=FIVE_PARA_MASTER_COVER,
        job=job,
        matched=["Python", "PostgreSQL", "Docker"],
        candidate_name="Alex Chen",
        target_language="en",
    )
    assert len(draft["bodyParagraphs"]) == 3
    joined = " ".join(draft["bodyParagraphs"])
    assert "reporting teams" in joined
    assert "PostgreSQL" in joined
    assert "GitHub Actions" in joined
    assert cover_paragraph_count(draft["text"]) == 5


def test_cover_parser_pads_short_draft_and_top_up_keeps_count() -> None:
    job = _job()
    master = _master()
    raw = json.dumps({
        "greeting": "Dear Hiring Manager,",
        "opening": (
            "Built Python services and data pipelines aligns directly with the "
            "Backend Engineer role at Nova Labs."
        ),
        "bodyParagraphs": [
            "Built Python services and data pipelines for reporting teams."
        ],
        "closing": "Thank you for considering my application to Nova Labs.\n\nKind regards,\nAlex Chen",
    })
    draft, _report = _parse_and_sanitize_cover(
        raw,
        master_content=master,
        master_cover_text=FIVE_PARA_MASTER_COVER,
        job=job,
        matched=["Python", "PostgreSQL", "Docker"],
        candidate_name="Alex Chen",
        target_language="en",
    )
    assert len(draft["bodyParagraphs"]) == 3
    assert all(p.strip() for p in draft["bodyParagraphs"])
    assert cover_paragraph_count(draft["text"]) == 5


def test_deterministic_cover_matches_master_paragraph_count() -> None:
    job = _job()
    master = _master()

    det5 = _deterministic_cover_content(
        master_content=master, job=job, matched=["Python"], candidate_name="Alex Chen",
        target_language="en", master_cover_text=FIVE_PARA_MASTER_COVER,
    )
    assert len(det5["bodyParagraphs"]) == 3
    assert cover_paragraph_count(det5["text"]) == 5

    det4 = _deterministic_cover_content(
        master_content=master, job=job, matched=["Python"], candidate_name="Alex Chen",
        target_language="en", master_cover_text=FOUR_PARA_MASTER_COVER,
    )
    assert len(det4["bodyParagraphs"]) == 2
    assert cover_paragraph_count(det4["text"]) == 4

    det_default = _deterministic_cover_content(
        master_content=master, job=job, matched=["Python"], candidate_name="Alex Chen",
        target_language="en", master_cover_text="",
    )
    assert len(det_default["bodyParagraphs"]) == 3
    assert cover_paragraph_count(det_default["text"]) == 5


def test_tailoring_markdown_includes_projects_and_certifications() -> None:
    md = resume_dict_to_markdown(_master())
    assert "## PROJECTS" in md
    assert "**Ledger API**" in md
    assert "* Built a Python and PostgreSQL reporting API." in md
    assert "## CERTIFICATIONS" in md
    assert "* AWS Certified Developer" in md
