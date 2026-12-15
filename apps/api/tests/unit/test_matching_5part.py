"""Phase 1 Section 1.3 Step 1 tests: 5-part scoring, rapidfuzz search, N+1 SQL guard,
FX honesty, ISO 639-1 language detection/filtering, and rule narrowing.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from _helpers import HEADERS, make_job, make_master_resume
from sqlalchemy import event

from src.core.fx import FxRates, FxUnavailable
from src.core.security import get_user_settings
from src.models.models import JobSkill, Profile, Skill
from src.plugins.jobs.services.job_search import search_jobs
from src.services.matching import (
    ats_score,
    canonical_skill,
    detect_language,
    fuzzy_partial_ratio,
    fuzzy_ratio,
    match_score,
    score_job_5part,
    score_location_fit,
    score_salary_fit,
    score_seniority,
    score_tech_stack,
    score_title_match,
)


def _add_job_skills(db, job_id: str, skill_names: list[str]) -> None:
    existing = {s.name: s for s in db.query(Skill).filter(Skill.name.in_(skill_names)).all()}
    for name in skill_names:
        skill = existing.get(name)
        if skill is None:
            skill = Skill(id=str(uuid.uuid4()), name=name)
            db.add(skill)
            db.flush()
            existing[name] = skill
        db.add(JobSkill(id=str(uuid.uuid4()), job_id=job_id, skill_id=skill.id, required=True))
    db.commit()


# ---------------------------------------------------------------------------
# 1. Weighted 5-part scoring (complete & sparse profiles)
# ---------------------------------------------------------------------------

def test_5part_scoring_complete_and_sparse_profiles():
    job = {
        "title": "Senior Python Engineer",
        "description": "6+ years experience with Python, Kubernetes, PostgreSQL.",
        "location": "Sydney, NSW",
        "remote": False,
        "salary_max": 180000,
        "salary_currency": "AUD",
        "pay_period": "year",
    }
    complete_profile = {
        "roles": ["Senior Python Engineer"],
        "location": ["Sydney, NSW"],
        "remote_preference": "hybrid",
        "salary_min": 120000,
        "experience_years": 7,
    }
    settings = {"hours_per_week": 40}
    res = score_job_5part(
        job=job,
        required_skills=["python", "k8s", "postgres"],
        user_skills=["python", "kubernetes", "postgresql"],
        profile=complete_profile,
        settings=settings,
        user_currency="AUD",
    )
    assert res["score"] >= 85
    bd = res["breakdown"]
    assert bd["titleMatch"] == 100
    assert bd["techStack"] == 100
    assert bd["locationFit"] == 100
    assert bd["salaryFit"] == 75  # 180k / 120k * 50 = 75
    assert bd["seniority"] == 100

    # Sparse profile (no roles, location, salary_min, experience_years, remote_preference)
    # must agree cleanly with match_score: 100 on full/empty, 0 on mismatch.
    sparse = {
        "roles": [],
        "location": [],
        "remote_preference": None,
        "salary_min": None,
        "experience_years": None,
    }
    full = score_job_5part(
        job=job,
        required_skills=["python", "k8s"],
        user_skills=["python", "kubernetes"],
        profile=sparse,
        settings={"hours_per_week": 40},
        user_currency="USD",
    )
    assert full["score"] == 100
    assert full["breakdown"]["titleMatch"] is None
    assert full["breakdown"]["locationFit"] is None
    assert full["breakdown"]["salaryFit"] is None
    assert full["breakdown"]["seniority"] is None

    empty_skills = score_job_5part(
        job={"title": "Anything", "description": ""},
        required_skills=[],
        user_skills=[],
        profile=sparse,
        settings={},
        user_currency="USD",
    )
    assert empty_skills["score"] == match_score([], [])[0] == 100

    mismatch = score_job_5part(
        job=job,
        required_skills=["go", "rust"],
        user_skills=["python", "react"],
        profile=sparse,
        settings={},
        user_currency="USD",
    )
    assert mismatch["score"] == 0


def test_component_scorers_city_aliases_and_seniority_ladder():
    # City aliases: Bengaluru == Bangalore, NYC == New York, no default cities
    assert score_location_fit("Bengaluru, India", False, ["Bangalore"], "onsite")[0] == 100
    assert score_location_fit("New York, NY", False, ["NYC"], None)[0] == 100
    assert score_location_fit("Berlin, DE", False, [], None) == (None, "no_profile_locations")

    # Seniority ladder: 7 yrs = senior; Staff Accountant != tech staff
    assert score_seniority("Senior Backend Engineer", "", 7, [])[0] == 100
    assert score_seniority("Junior Backend Engineer", "", 7, [])[0] == 40
    assert score_seniority("Staff Accountant", "", 7, []) == (None, "no_level_indicator")
    assert score_title_match("Python Developer", ["Python Engineer"])[0] == 100
    assert ats_score(2, 2) == 97


# ---------------------------------------------------------------------------
# 2. rapidfuzz skill alias + fuzzy matching
# ---------------------------------------------------------------------------

def test_rapidfuzz_skill_aliases_and_typos():
    assert canonical_skill("k8s") == "kubernetes"
    assert canonical_skill("postgres") == "postgresql"
    assert fuzzy_ratio("kubernets", "kubernetes") >= 85
    assert fuzzy_partial_ratio("Sydny", "Sydney, NSW") >= 80

    score, label, matched, missing = score_tech_stack(
        ["k8s", "postgres", "terrafom"],
        "",
        ["kubernets", "postgresql", "terraform"],
    )
    assert score == 100
    assert label == "strong_match"
    assert len(matched) == 3
    assert missing == []


# ---------------------------------------------------------------------------
# 3. Typo-tolerant /api/v1/jobs search
# ---------------------------------------------------------------------------

def test_typo_tolerant_jobs_search_endpoint(client, db, user):
    make_job(db, title="Senior Python Engineer", company="Acme Corp", location="Sydney, NSW",
             description="Build scalable services with Python and FastAPI.")
    make_job(db, title="Registered Nurse", company="Health Co", location="Melbourne, VIC",
             description="Clinical patient care.")

    hit = client.get("/api/v1/jobs", params={"query": "Pyton Enginer"}, headers=HEADERS)
    assert hit.status_code == 200, hit.text
    titles = [item["title"] for item in hit.json()["items"]]
    assert titles == ["Senior Python Engineer"]

    loc_hit = client.get("/api/v1/jobs", params={"location": "Sydny"}, headers=HEADERS)
    assert loc_hit.status_code == 200
    assert [i["title"] for i in loc_hit.json()["items"]] == ["Senior Python Engineer"]

    miss = client.get("/api/v1/jobs", params={"query": "unmatched-xyz"}, headers=HEADERS)
    assert miss.status_code == 200
    assert miss.json()["items"] == []
    assert miss.json()["total"] == 0


# ---------------------------------------------------------------------------
# 4. N+1 SQL query count guard (100 jobs x 5 skills <= 6 SQL statements)
# ---------------------------------------------------------------------------

def test_search_jobs_batch_loads_skills_without_n_plus_1(db, user):
    make_master_resume(db, user, approved=True)
    skill_pool = ["python", "react", "sql", "kubernetes", "docker"]
    for name in skill_pool:
        if not db.query(Skill).filter(Skill.name == name).first():
            db.add(Skill(id=str(uuid.uuid4()), name=name))
    db.commit()
    skills_map = {s.name: s.id for s in db.query(Skill).filter(Skill.name.in_(skill_pool)).all()}

    for i in range(100):
        job = make_job(db, title=f"Python Engineer #{i}", external_id=f"bulk-{i}")
        for sname in skill_pool:
            db.add(JobSkill(id=str(uuid.uuid4()), job_id=job.id, skill_id=skills_map[sname], required=True))
    db.commit()
    # Ensure user's settings row exists and user is loaded (realistic request state)
    get_user_settings(db, user.id)
    db.refresh(user)

    statements: list[str] = []
    engine = db.get_bind()

    def _before_cursor_execute(_conn, _cursor, statement, _params, _context, _executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        page = search_jobs(db, user, limit=20)
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    assert page.total == 100
    assert len(page.items) == 20
    assert len(page.items[0].requiredSkills) == 5
    assert len(statements) <= 6, f"Expected <= 6 SQL queries, saw {len(statements)}: {statements}"


# ---------------------------------------------------------------------------
# 5. FX honesty in score_salary_fit
# ---------------------------------------------------------------------------

def test_score_salary_fit_fx_honesty(monkeypatch):
    from src.core import fx as core_fx

    # Live rates unavailable -> salaryFit is None (never 1:1!)
    monkeypatch.setattr(
        core_fx, "get_rates",
        lambda base: (_ for _ in ()).throw(FxUnavailable("offline")),
    )
    score, label = score_salary_fit(60_000, "EUR", "year", 50_000, "USD")
    assert score is None
    assert label == "fx_unavailable"

    # Unstated currency -> never assumed to match user currency
    score_none, label_none = score_salary_fit(60_000, None, "year", 50_000, "USD")
    assert score_none is None
    assert label_none == "currency_unpriced"

    # Valid FX conversion works honestly
    rates = FxRates(
        base="USD",
        rates={"USD": 1.0, "EUR": 0.92},
        as_of="2026-12-01",
        source="test",
        fetched_at=datetime.now(UTC),
    )
    monkeypatch.setattr(core_fx, "get_rates", lambda base: rates)
    conv_score, conv_label = score_salary_fit(60_000, "EUR", "year", 50_000, "USD")
    assert conv_score is not None and conv_score >= 60
    assert conv_label == "salary_above_min"


# ---------------------------------------------------------------------------
# 6. ISO 639-1 language detection, search filter & ingest tagging
# ---------------------------------------------------------------------------

def test_detect_language_and_search_filter(db, user):
    de_text = "Wir suchen einen Senior Softwareentwickler mit Erfahrung in Python und Kubernetes."
    fr_text = "Nous recherchons un ingénieur logiciel expérimenté pour rejoindre notre équipe."
    ar_text = "مطلوب مطور برمجيات للعمل عن بعد مع خبرة في بايثون"
    en_text = "We are looking for a Senior Python Engineer to join our platform team."

    assert detect_language(de_text) == "de"
    assert detect_language(fr_text) == "fr"
    assert detect_language(ar_text) == "ar"
    assert detect_language(en_text) == "en"

    make_job(db, title="Senior Softwareentwickler", description=de_text, external_id="lang-de")
    make_job(db, title="Ingénieur Logiciel", description=fr_text, external_id="lang-fr")
    make_job(db, title="Senior Python Engineer", description=en_text, external_id="lang-en")

    de_page = search_jobs(db, user, language="de")
    assert de_page.total == 1
    assert de_page.items[0].title == "Senior Softwareentwickler"

    ar_job = make_job(db, title="مطور برمجيات", description=ar_text, external_id="lang-ar")
    ar_page = search_jobs(db, user, language="ar")
    assert [i.id for i in ar_page.items] == [ar_job.id]


def test_upsert_jobs_tags_language(db):
    from cios_search.ingest import upsert_jobs

    from src.models.models import Job

    now = datetime.now(UTC)
    counts = upsert_jobs(
        db,
        Job,
        [
            {
                "source": "remotive",
                "external_id": "ing-de-1",
                "content_hash": "hash-de-1",
                "title": "Senior Softwareentwickler",
                "company": "BerlinTech",
                "location": "Berlin, DE",
                "description": "Wir suchen einen Senior Softwareentwickler mit Erfahrung in Python und Kubernetes.",
                "url": "https://example.com/de",
            },
            {
                "source": "remotive",
                "external_id": "ing-en-1",
                "content_hash": "hash-en-1",
                "title": "Python Engineer",
                "company": "GlobalTech",
                "location": "Remote",
                "description": "We are looking for an engineer to join our platform team.",
                "url": "https://example.com/en",
            },
        ],
        now,
    )
    assert counts["ingested_new"] == 2
    rows = {r.external_id: r for r in db.query(Job).filter(Job.external_id.in_(["ing-de-1", "ing-en-1"])).all()}
    assert rows["ing-de-1"].language == "de"
    assert rows["ing-en-1"].language == "en"


# ---------------------------------------------------------------------------
# 7. Server-side rule narrowing (profile.min_match=75 rejects minMatch=0)
# ---------------------------------------------------------------------------

def test_profile_min_match_cannot_be_widened_by_caller(client, db, user):
    make_master_resume(db, user, approved=True)  # python, react, sql
    prof = Profile(
        id=str(uuid.uuid4()),
        user_id=str(user.id),
        name="Strict",
        is_active=True,
        min_match=75,
    )
    db.add(prof)
    db.commit()

    low_job = make_job(db, title="Cobol Maintainer", description="Legacy mainframe", external_id="low-1")
    _add_job_skills(db, low_job.id, ["cobol", "jcl", "fortran", "pascal"])

    high_job = make_job(db, title="Python React Engineer", description="Python React SQL", external_id="high-1")
    _add_job_skills(db, high_job.id, ["python", "react", "sql"])

    r = client.get("/api/v1/jobs", params={"minMatch": 0}, headers=HEADERS)
    assert r.status_code == 200, r.text
    ids = [i["id"] for i in r.json()["items"]]
    assert high_job.id in ids
    assert low_job.id not in ids


# ---------------------------------------------------------------------------
# 8. Adversarial input hardening (bool / NaN / bad strings & currency norm)
# ---------------------------------------------------------------------------

def test_score_job_5part_rejects_bool_nan_and_bad_numeric_inputs():
    base_job = {
        "title": "Senior Python Engineer",
        "description": "Python",
        "salary_currency": "USD",
        "pay_period": "year",
    }
    valid_settings = {"salary_min": 100_000, "hours_per_week": 40}

    for bad_salary in (True, False, float("nan"), float("inf"), "bad", -10):
        res = score_job_5part(
            job={**base_job, "salary_max": bad_salary},
            required_skills=["python"],
            user_skills=["python"],
            profile={},
            settings=valid_settings,
            user_currency="USD",
        )
        assert res["breakdown"]["salaryFit"] is None, f"Failed for salary_max={bad_salary!r}"

    # Invalid profile.salary_min (bool or NaN) must NOT poison valid settings.salary_min
    for bad_profile_min in (True, float("nan"), "bad"):
        res = score_job_5part(
            job={**base_job, "salary_max": 150_000},
            required_skills=["python"],
            user_skills=["python"],
            profile={"salary_min": bad_profile_min, "experience_years": True},
            settings={"salary_min": 100_000, "hours_per_week": True},
            user_currency="USD",
        )
        assert res["breakdown"]["salaryFit"] == 75
        assert res["breakdown"]["seniority"] is None

    # hours_per_week=True must fall back to 40h/wk (not 1h/wk) for hourly jobs
    hourly_res = score_job_5part(
        job={**base_job, "salary_max": 75, "pay_period": "hourly"},
        required_skills=["python"],
        user_skills=["python"],
        profile={},
        settings={"salary_min": 100_000, "hours_per_week": True},
        user_currency="USD",
    )
    assert hourly_res["breakdown"]["salaryFit"] == 78  # 75 * 40 * 52 = 156,000 -> 1.56 * 50 = 78


def test_salary_fx_normalizes_currency_and_treats_blank_as_unpriced(monkeypatch):
    import src.plugins.jobs.services.job_search as js

    def _offline(_base):
        raise FxUnavailable("offline")

    monkeypatch.setattr(js, "get_rates", _offline)
    fx = js._SalaryFx("AUD")

    # Lowercase/padded same-currency matches cleanly without hitting FX
    assert fx.amount_in_user_currency(120_000, " aud ") == 120_000.0
    assert fx.skipped_unavailable is False
    assert fx.skipped_unpriced is False

    # Blank / whitespace currency is unpriced, NOT fx_unavailable
    assert fx.amount_in_user_currency(120_000, "") is None
    assert fx.amount_in_user_currency(120_000, "   ") is None
    assert fx.skipped_unpriced is True
    assert fx.skipped_unavailable is False


def test_ingest_populates_job_skills_market_skills_and_enforces_min_match(client, db, user):
    """Discovered jobs persist Skill, JobSkill, and MarketSkill rows so
    apply_to_job enforces min_match and /skills/gap + /skills/career-advisor
    return non-empty gaps and readiness."""
    from datetime import UTC, datetime

    from _helpers import HEADERS, make_master_resume, set_auto_mode
    from cios_search.ingest import upsert_jobs

    from src.models.models import Job, JobSkill, MarketSkill

    make_master_resume(db, user, approved=True)  # skills: python, react, sql
    s = set_auto_mode(db, user, cap=10)
    s.min_match = 80
    db.commit()

    upsert_jobs(
        db,
        Job,
        [
            {
                "source": "remotive",
                "external_id": "ing-skill-1",
                "content_hash": "hash-ing-skill-1",
                "title": "Senior Rust & Kubernetes Systems Engineer",
                "company": "InfraCo",
                "location": "Remote",
                "remote": True,
                "salary_currency": "AUD",
                "salary_min": 130_000,
                "salary_max": 160_000,
                "pay_period": "year",
                "description": "Build distributed systems in Rust, Go, Kubernetes, and Docker.",
            }
        ],
        datetime.now(UTC),
    )
    ingested = db.query(Job).filter(Job.external_id == "ing-skill-1").one()
    assert db.query(JobSkill).filter(JobSkill.job_id == ingested.id).count() >= 3
    assert db.query(MarketSkill).count() >= 3

    # Auto prepare MUST NOT bypass min_match=80 on a 0%-matching discovered job!
    r_apply = client.post(
        f"/api/v1/jobs/{ingested.id}/apply",
        json={"mode": "auto"},
        headers={**HEADERS, "Idempotency-Key": "b03-min-match-check"},
    )
    assert r_apply.status_code == 201, r_apply.text
    assert r_apply.json()["status"] == "pending-approval"

    gap = client.get("/api/v1/skills/gap", params={"jobId": ingested.id}, headers=HEADERS).json()
    assert "rust" in gap["missing"]
    assert "kubernetes" in gap["missing"]
    assert len(gap["marketDemand"]) >= 1

    advisor = client.get("/api/v1/skills/career-advisor", headers=HEADERS).json()
    assert len(advisor["roadmap"]) >= 1

