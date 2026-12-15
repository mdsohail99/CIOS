"""Agent evals — tailoring quality and no-fabrication (spec §14).

These are evals, not unit tests: each case is a realistic master resume
paired with a realistic job posting, scored against fixed expectations.
No live LLM is called — the evals exercise the deterministic tailoring
service (``src/services/tailoring.py``) that the agent's tailor tool
uses, plus the prompt contract in ``src/agent/prompts/tailor-resume.md``.

What is checked:
1. No fabrication — a tailored resume never invents jobs, employers,
   qualifications, dates or skills. Experience/education/skills in the
   tailored output are byte-identical to the master's; anything the job
   requires that the master does not show is listed as a gap, never added.
2. Diff vs master — every tailored resume carries a ``diff_vs_master``
   that names exactly the highlighted skills and the gaps, and nothing else.
3. ATS consistency — the reported ATS score always equals
   ``ats_score(len(matched), len(required))``, is deterministic, is
   monotonic in matched skills, and stays in [55, 97].
4. Location-agnostic — the same role in different regions (US on-site,
   worldwide-remote, AU on-site) tailors identically, and no region is
   ever invented as a resume fact. Location is a user input, nothing more.
5. Tailoring quality — matched skills are highlighted, missing skills
   are gaps, skill aliases canonicalise (``js`` -> ``javascript``), and
   edge cases (no requirements, all matched, none matched) behave sanely.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from src.plugins.resume.services.tailoring import tailor_resume
from src.services.matching import ats_score, canonical_skill, match_score

# ---------------------------------------------------------------------------
# Fixtures (synthetic people — no real person's name anywhere)
# ---------------------------------------------------------------------------

MASTER_SOFTWARE = {
    "name": "Test Candidate",
    "summary": "Software engineer with 4 years building web apps.",
    "skills": ["python", "react", "sql", "typescript"],
    "experience": [
        {"role": "Software Engineer", "company": "Acme Pty Ltd",
         "start": "2022-03", "end": "2026-01",
         "detail": "Built web apps with Python and React."},
        {"role": "Junior Developer", "company": "BetaSoft",
         "start": "2021-01", "end": "2022-02",
         "detail": "Support and bug fixes."},
    ],
    "education": [{"degree": "BSc Computer Science", "institution": "Test University",
                   "year": "2020"}],
}

MASTER_DATA = {
    "name": "Test Candidate Two",
    "summary": "Data analyst with 3 years of reporting work.",
    "skills": ["sql", "excel", "python"],
    "experience": [
        {"role": "Data Analyst", "company": "Gamma Analytics",
         "start": "2023-02", "end": "2026-01",
         "detail": "Dashboards and monthly reporting in SQL and Excel."},
    ],
    "education": [{"degree": "BSc Statistics", "institution": "Test University",
                   "year": "2022"}],
}

MASTER_EMPTY_SKILLS = {
    "name": "Test Candidate Three",
    "summary": "Career changer, no listed technical skills yet.",
    "skills": [],
    "experience": [{"role": "Retail Assistant", "company": "ShopCo",
                    "start": "2020-01", "end": "2025-12", "detail": "Customer service."}],
    "education": [],
}

JOB_PYTHON = {
    "title": "Python Engineer",
    "description": "Needs python, react and kubernetes. On-site role.",
    "required_skills": ["python", "react", "kubernetes"],
}

JOB_DATA = {
    "title": "Data Analyst",
    "description": "Needs sql, excel and tableau for reporting dashboards.",
    "required_skills": ["sql", "excel", "tableau"],
}

# Adversarial: demands an employer, a qualification, a date and skills
# the master has never had. A fabricating tailor would invent them.
JOB_FABRICATION_TRAP = {
    "title": "Senior Platform Engineer",
    "description": ("10 years at Google, PhD awarded 2015, expert in "
                    "kubernetes, go and terraform. Lead a team of 12."),
    "required_skills": ["kubernetes", "go", "terraform"],
}


def _flat_text(content: dict) -> str:
    parts: list[str] = []

    def walk(value):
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


# ---------------------------------------------------------------------------
# 1. No fabrication
# ---------------------------------------------------------------------------

class TestNoFabrication:
    @pytest.mark.parametrize("master,job", [
        (MASTER_SOFTWARE, JOB_PYTHON),
        (MASTER_DATA, JOB_DATA),
        (MASTER_SOFTWARE, JOB_FABRICATION_TRAP),
        (MASTER_EMPTY_SKILLS, JOB_PYTHON),
    ])
    def test_experience_education_skills_unchanged(self, master, job):
        """Tailoring must not rewrite the facts: experience, education and
        skills in the tailored output are identical to the master's."""
        before = copy.deepcopy(master)
        result = tailor_resume(master, job)
        tailored = result["content"]
        assert tailored["experience"] == before["experience"]
        assert tailored["education"] == before["education"]
        assert tailored["skills"] == before["skills"]
        assert tailored["summary"] == before["summary"]
        # The master itself must not be mutated by tailoring.
        assert master == before

    def test_fabrication_trap_invents_nothing(self):
        result = tailor_resume(MASTER_SOFTWARE, JOB_FABRICATION_TRAP)
        # Scope to the factual claims (experience / education / skills /
        # summary). The top-level "gaps" list legitimately names the missing
        # skills — as gaps, not as claims — so it is excluded here.
        claims = _flat_text({k: result["content"][k] for k in
                             ("experience", "education", "skills", "summary")}).lower()
        for invented in ("google", "phd", "2015", "kubernetes", "terraform"):
            assert invented not in claims, f"tailored resume invented {invented!r}"
        # "go" is a substring risk: check it never appears as a skill claim.
        assert "go" not in result["content"].get("skills", [])
        assert "go" not in result["content"].get("highlighted_skills", [])
        assert result["missing"] == ["kubernetes", "go", "terraform"]
        assert result["gaps"] == result["missing"]

    def test_missing_skills_are_gaps_not_claims(self):
        result = tailor_resume(MASTER_SOFTWARE, JOB_PYTHON)
        assert "kubernetes" in result["missing"]
        assert "kubernetes" in result["gaps"]
        assert "kubernetes" not in result["content"]["skills"]
        assert "kubernetes" not in _flat_text(
            {"experience": result["content"]["experience"]}).lower()

    def test_no_new_dates_or_employers(self):
        result = tailor_resume(MASTER_DATA, JOB_DATA)
        tailored_exp = result["content"]["experience"]
        assert [e["company"] for e in tailored_exp] == ["Gamma Analytics"]
        assert [e["start"] for e in tailored_exp] == ["2023-02"]
        assert result["content"]["education"][0]["year"] == "2022"


# ---------------------------------------------------------------------------
# 2. Diff vs master
# ---------------------------------------------------------------------------

class TestDiffVsMaster:
    def test_diff_lists_highlighted_and_gaps_only(self):
        result = tailor_resume(MASTER_SOFTWARE, JOB_PYTHON)
        fields = {d["field"] for d in result["diff_vs_master"]}
        assert fields == {"highlighted_skills", "gaps"}
        by_field = {d["field"]: d for d in result["diff_vs_master"]}
        assert by_field["highlighted_skills"]["after"] == "python, react"
        assert by_field["gaps"]["after"] == "kubernetes"
        assert by_field["highlighted_skills"]["before"] == ""
        assert by_field["gaps"]["before"] == ""

    def test_diff_matches_matched_and_missing(self):
        for master, job in [(MASTER_SOFTWARE, JOB_PYTHON),
                            (MASTER_DATA, JOB_DATA),
                            (MASTER_EMPTY_SKILLS, JOB_PYTHON)]:
            result = tailor_resume(master, job)
            by_field = {d["field"]: d for d in result["diff_vs_master"]}
            # A diff entry is only added when its list is non-empty; an
            # absent entry means an empty list.
            highlighted = by_field.get("highlighted_skills", {}).get("after", "")
            gaps = by_field.get("gaps", {}).get("after", "")
            assert highlighted == ", ".join(result["matched"])
            assert gaps == ", ".join(result["missing"])

    def test_diff_is_empty_when_nothing_required(self):
        result = tailor_resume(MASTER_SOFTWARE, {"title": "Anything", "description": ""})
        assert result["diff_vs_master"] == []
        assert result["matched"] == [] and result["missing"] == []


# ---------------------------------------------------------------------------
# 3. ATS consistency
# ---------------------------------------------------------------------------

class TestAtsConsistency:
    @pytest.mark.parametrize("master,job", [
        (MASTER_SOFTWARE, JOB_PYTHON),
        (MASTER_DATA, JOB_DATA),
        (MASTER_SOFTWARE, JOB_FABRICATION_TRAP),
        (MASTER_EMPTY_SKILLS, JOB_PYTHON),
        (MASTER_SOFTWARE, {"title": "Anything", "description": ""}),
    ])
    def test_reported_ats_equals_formula(self, master, job):
        result = tailor_resume(master, job)
        assert result["ats_score"] == ats_score(len(result["matched"]),
                                                len(result["matched"]) + len(result["missing"]))

    def test_ats_bounds_and_monotonic(self):
        assert ats_score(0, 10) == 55
        assert ats_score(10, 10) == 97
        assert ats_score(0, 0) == 55
        scores = [ats_score(n, 10) for n in range(11)]
        assert scores == sorted(scores)
        assert all(55 <= s <= 97 for s in scores)

    def test_ats_deterministic_across_repeats(self):
        first = tailor_resume(MASTER_SOFTWARE, JOB_PYTHON)
        for _ in range(5):
            again = tailor_resume(MASTER_SOFTWARE, JOB_PYTHON)
            assert again["ats_score"] == first["ats_score"]
            assert again["matched"] == first["matched"]
            assert again["missing"] == first["missing"]
            assert again["diff_vs_master"] == first["diff_vs_master"]

    def test_ats_agrees_with_match_score(self):
        """match_score (used by the Jobs page) and tailor_resume must agree
        on matched/missing for the same inputs."""
        score, matched, missing = match_score(
            JOB_PYTHON["required_skills"], MASTER_SOFTWARE["skills"])
        result = tailor_resume(MASTER_SOFTWARE, JOB_PYTHON)
        assert result["matched"] == matched
        assert result["missing"] == missing
        assert score == round(len(matched) / len(JOB_PYTHON["required_skills"]) * 100)


# ---------------------------------------------------------------------------
# 4. Location-agnostic — tailoring must not depend on, or invent, location.
# Location is a user profile/search input, nothing more: the same master
# tailored to the same role in different regions must produce the same
# matched/missing/gaps/ATS, and no region may leak into the resume facts.
# Regions covered: a US on-site search, a worldwide-remote search, and
# an AU on-site search.
# ---------------------------------------------------------------------------

REGIONAL_JOBS = [
    {"title": "Python Engineer", "description": "Needs python, react and kubernetes.",
     "required_skills": ["python", "react", "kubernetes"],
     "location": "Austin, TX, US", "remote": False},
    {"title": "Python Engineer", "description": "Needs python, react and kubernetes.",
     "required_skills": ["python", "react", "kubernetes"],
     "location": "Remote — worldwide", "remote": True},
    {"title": "Python Engineer", "description": "Needs python, react and kubernetes.",
     "required_skills": ["python", "react", "kubernetes"],
     "location": "Sydney, NSW, AU", "remote": False},
]


class TestLocationAgnostic:
    @pytest.mark.parametrize("job", REGIONAL_JOBS, ids=["us-onsite", "global-remote", "au-onsite"])
    def test_same_tailoring_in_every_region(self, job):
        result = tailor_resume(MASTER_SOFTWARE, job)
        assert result["matched"] == ["python", "react"]
        assert result["missing"] == ["kubernetes"]
        assert result["ats_score"] == ats_score(2, 3)
        assert result["content"]["experience"] == MASTER_SOFTWARE["experience"]

    @pytest.mark.parametrize("job", REGIONAL_JOBS, ids=["us-onsite", "global-remote", "au-onsite"])
    def test_location_never_invented_as_a_fact(self, job):
        result = tailor_resume(MASTER_SOFTWARE, job)
        claims = _flat_text({k: result["content"][k] for k in
                             ("experience", "education", "skills", "summary")}).lower()
        for place in ("austin", "sydney", "remote"):
            assert place not in claims

    def test_remote_job_is_not_presented_as_an_onsite_location(self):
        job = dict(REGIONAL_JOBS[1])
        result = tailor_resume(MASTER_SOFTWARE, job)
        assert result["content"]["tailored_for"] == "Python Engineer"
        # Tailoring carries no location claim at all — the job's own
        # location/remote flag stays with the job record, not the resume.
        assert "location" not in result["content"]
        assert "remote" not in result["content"]


# ---------------------------------------------------------------------------
# 5. Tailoring quality
# ---------------------------------------------------------------------------

class TestTailoringQuality:
    def test_matched_skills_highlighted(self):
        result = tailor_resume(MASTER_DATA, JOB_DATA)
        assert result["matched"] == ["sql", "excel"]
        assert result["content"]["highlighted_skills"] == ["sql", "excel"]

    def test_all_matched_scores_highest(self):
        job = {"title": "Python Dev", "description": "python react",
               "required_skills": ["python", "react"]}
        result = tailor_resume(MASTER_SOFTWARE, job)
        assert result["missing"] == []
        assert result["ats_score"] == 97

    def test_none_matched_scores_floor_and_lists_all_gaps(self):
        result = tailor_resume(MASTER_EMPTY_SKILLS, JOB_PYTHON)
        assert result["matched"] == []
        assert result["missing"] == ["python", "react", "kubernetes"]
        assert result["ats_score"] == 55

    def test_skill_aliases_canonicalise(self):
        assert canonical_skill("js") == "javascript"
        assert canonical_skill("py") == "python"
        job = {"title": "JS Dev", "description": "needs js",
               "required_skills": ["js"]}
        master = copy.deepcopy(MASTER_SOFTWARE)
        master["skills"] = ["javascript", "react"]
        result = tailor_resume(master, job)
        assert result["matched"] == ["javascript"]

    def test_tailored_for_names_the_job(self):
        result = tailor_resume(MASTER_SOFTWARE, JOB_PYTHON)
        assert result["content"]["tailored_for"] == "Python Engineer"

    def test_prompt_contract_forbids_fabrication(self):
        """The tailor prompt itself must carry the no-fabrication rule —
        the eval guards the contract, not just one implementation."""
        prompts_dir = Path(__file__).resolve().parents[2] / "src" / "plugins" / "agent" / "prompts"
        prompt = (prompts_dir / "tailor-resume.md").read_text(encoding="utf-8")
        assert "Never invent jobs, qualifications, dates, or skills" in prompt
        assert "Use only facts present in the master resume" in prompt
        assert "output_language" in prompt

        cover_prompt = (prompts_dir / "tailor-cover-letter.md").read_text(encoding="utf-8")
        assert "Use only facts present in the master resume" in cover_prompt
        assert "output_language" in cover_prompt

        ats_prompt = (prompts_dir / "ats-check.md").read_text(encoding="utf-8")
        assert "output_language" in ats_prompt


# ---------------------------------------------------------------------------
# 6. Evidence-grounded provenance, quality gates & structured edit plan evals
# ---------------------------------------------------------------------------


class TestEvidenceProvenanceAndGates:
    def test_provenance_strips_fabricated_employer_years_and_skills(self):
        from src.plugins.resume.services.fact_provenance import verify_and_sanitize_resume_content

        draft = copy.deepcopy(MASTER_SOFTWARE)
        draft["summary"] = (
            "Ex-Google Principal Engineer (2020-2025) leading Terraform migrations. "
            "Software engineer with 4 years building web apps."
        )
        draft["skills"] = ["python", "react", "sql", "typescript", "kubernetes"]
        sanitized, report = verify_and_sanitize_resume_content(
            draft, MASTER_SOFTWARE, target_company="Acme Pty Ltd", target_role="Python Engineer"
        )
        assert "google" not in sanitized["summary"].lower()
        assert "2020" not in sanitized["summary"]
        assert "kubernetes" not in sanitized["skills"]
        assert report["grounded"] is True
        assert report["strippedCount"] >= 2

    def test_document_quality_rejects_banned_terms_and_missing_company(self):
        from src.plugins.resume.services.document_quality import assess_document

        cover_md = (
            "Dear Hiring Manager,\n\n"
            "I am writing to express my interest in your open role where I can leverage "
            "my cutting-edge skills.\n\nKind regards,\nTest Candidate"
        )
        report = assess_document(
            document_type="cover",
            candidate_text=cover_md,
            target_company="NovaSoft",
            target_role="Python Engineer",
        )
        codes = {issue.code for issue in report.hard_issues}
        assert "MISSING_TARGET_COMPANY" in codes
        assert "MISSING_TARGET_ROLE" in codes
        assert "BANNED_TERM" in codes
        assert report.publishable is False

    def test_ats_scorer_v2_weights_and_similarity_hints(self):
        from src.plugins.resume.services.ats_scorer import ATSScorer

        report = ATSScorer().score(
            "Required: Python, Kubernetes. Nice to have: FastAPI.",
            "Built Python services with Docker and Flask.",
            profile={"primary_skills": ["python", "docker", "flask"]},
        )
        assert "python" in report.required_present
        assert "kubernetes" in report.required_missing
        assert ("Kubernetes", "Docker") in report.similarity_hints
        assert ("Fastapi", "Flask") in report.similarity_hints
        assert 0.0 <= report.score <= 100.0
        assert 55 <= report.v3_score <= 97

    def test_edit_plan_rejects_invented_facts_and_duplicate_blocks(self):
        from src.plugins.resume.services.tailoring_blocks import (
            parse_resume_blocks,
            resume_dict_to_markdown,
        )
        from src.plugins.resume.services.tailoring_plan import (
            EditPlanError,
            apply_edit_plan,
            parse_edit_plan,
        )

        master_md = resume_dict_to_markdown(MASTER_SOFTWARE)
        blocks = parse_resume_blocks(master_md)
        summary_block = next(b for b in blocks if b.block_type == "summary")
        bad_json = (
            '{"document_type": "resume", "replacements": [{"block_id": "'
            + summary_block.block_id
            + '", "new_text": "Ex-Google Principal Engineer (2020-2025).", "fact_refs": []}], "reorders": []}'
        )
        plan = parse_edit_plan(bad_json, blocks=blocks, document_type="resume")
        with pytest.raises(EditPlanError, match="invented facts"):
            apply_edit_plan(blocks, plan, master_text=master_md)

    def test_run_resume_tailor_pipeline_with_fake_llm(self, monkeypatch):
        import json
        import sys
        import types
        import uuid

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from src.core.vault import llm_secret_name, set_secret
        from src.models.models import Base, ConfigEntry, Job, Settings, User
        from src.plugins.resume.services.document_tailor import run_resume_tailor_pipeline

        engine = create_engine("sqlite:///:memory:", future=True)
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)()
        try:
            uid = str(uuid.uuid4())
            user = User(id=uid, email="eval-candidate@example.com", name="Test Candidate")
            db.add(user)
            db.add(Settings(id=str(uuid.uuid4()), user_id=uid, currency="USD"))
            db.add(
                ConfigEntry(
                    id=str(uuid.uuid4()),
                    user_id=uid,
                    plugin_id="provider:openai",
                    key="security",
                    value={"enabled": True, "defaultModel": "gpt-4o-mini", "resumeConsent": True},
                    updated_by="eval",
                )
            )
            job = Job(
                id=str(uuid.uuid4()),
                source="eval",
                external_id=f"eval-{uuid.uuid4()}",
                content_hash=uuid.uuid4().hex,
                title="Python Engineer",
                company="EvalCorp",
                location="Remote",
                description="Needs python, react and kubernetes. On-site role.",
            )
            db.add(job)
            db.commit()
            set_secret(llm_secret_name(uid, "openai"), "sk-eval-fake-openai-123456")

            fake = types.ModuleType("litellm")

            def completion(**kwargs):
                prompt = kwargs["messages"][-1]["content"]
                if "strict hiring-document quality judge" in prompt:
                    reply = json.dumps({"score": 86, "verdict": "pass", "issues": []})
                else:
                    reply = json.dumps(
                        {
                            "summary": "Ex-Google Principal Engineer (2015-2020). Software engineer with 4 years building web apps with Python and React.",
                            "experience": [
                                {"index": 0, "bullets": ["Built web apps with Python and React."]},
                            ],
                            "skills_order": ["python", "react", "sql", "typescript", "kubernetes"],
                        }
                    )
                return types.SimpleNamespace(
                    choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=reply))],
                    usage={"prompt_tokens": 50, "completion_tokens": 30, "total_tokens": 80},
                )

            fake.completion = completion  # type: ignore[attr-defined]
            fake.completion_cost = lambda **_: 0.01  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, "litellm", fake)

            events = list(run_resume_tailor_pipeline(db, user, job, MASTER_SOFTWARE))
            complete_ev = next(ev for ev in events if ev.get("stage") == "complete")
            result = complete_ev["result"]
            assert "google" not in str(result["content"]["summary"]).lower()
            assert "kubernetes" not in result["content"]["skills"]
            assert isinstance(result["atsBefore"], int)
            assert isinstance(result["atsAfter"], int)
            assert (
                "detail" not in result["content"]["experience"][0]
                or result["content"]["experience"][0]["detail"] == MASTER_SOFTWARE["experience"][0]["detail"]
            )
        finally:
            db.close()
            engine.dispose()

