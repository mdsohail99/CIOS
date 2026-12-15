"""Tests for job_quality (V2 posting_legitimacy.py parity + canonical kebab signals)."""
from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from _helpers import HEADERS, make_job

from src.plugins.jobs.services.job_quality import (
    CANONICAL_QUALITY_SIGNALS,
    QUALITY_STATUSES,
    assess_job_quality,
    classify_sponsorship,
    detect_reposts,
    normalize_company_name,
    parse_date,
    role_fuzzy_match,
    role_tokens,
    scam_signals_for,
)

SPECIFIC_DESC = (
    "We build distributed systems in Python and FastAPI, managing PostgreSQL "
    "and Kubernetes clusters with on-call rotation shared across the platform "
    "team, plus quarterly hack weeks and a defined growth path for every "
    "engineer in the organization."
)

GENERIC_DESC = (
    "We are looking for a dynamic candidate to join our team. Hiring "
    "immediately! We offer a fast-paced environment and an exciting "
    "opportunity for the right person. Seeking a dynamic professional who "
    "wants to be part of our team and grow with us in a great opportunity."
)


def _legit_job(**overrides):
    job = {
        "title": "Senior Backend Engineer",
        "company": "Acme",
        "location": "Sydney, NSW",
        "description": SPECIFIC_DESC,
        "posted_at": "2025-01-01",
    }
    job.update(overrides)
    return job


def _jrow(**overrides):
    data = {
        "title": "Backend Engineer Platform",
        "company_name": "Acme",
        "url": "https://x.com/1",
        "first_seen_at": "2026-01-01",
        "status": "added",
    }
    data.update(overrides)
    return data


def _repost_history(title="Senior Backend Engineer", company="Acme"):
    return [
        {"title": title, "company_name": company, "url": "https://x.com/a", "first_seen_at": "2025-01-01", "status": "added"},
        {"title": title, "company_name": company, "url": "https://x.com/b", "first_seen_at": "2025-01-15", "status": "added"},
    ]


# ---------------------------------------------------------------------------
# 1. Canonical Taxonomy & Backwards-Compatible scam_signals_for
# ---------------------------------------------------------------------------

def test_canonical_signals_are_strict_kebab_case():
    kebab = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
    assert len(CANONICAL_QUALITY_SIGNALS) == 12
    for sig in CANONICAL_QUALITY_SIGNALS:
        assert kebab.match(sig), sig
    assert QUALITY_STATUSES == {"clean", "warning", "flagged", "expired"}


def test_scam_signals_for_backwards_compatible():
    signals, score = scam_signals_for(
        "Work from home", "", "Pay to apply now, earn $5000 a day from home", ""
    )
    assert "no-company-info" in signals
    assert "pay-to-apply" in signals
    assert "vague-description" in signals
    assert "missing-location" in signals
    assert score == 60


# ---------------------------------------------------------------------------
# 2. V2 Role Tokens, Fuzzy Match, Date Parse, Company Name
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Senior Backend Engineer Payments", ["backend", "engineer", "payments"]),
        ("API Engineer", ["api", "engineer"]),
        ("SRE Platform", ["sre", "platform"]),
        ("Sênior Backend Engineer", ["backend", "engineer"]),
        ("", []),
        (None, []),
    ],
)
def test_role_tokens(raw, expected):
    assert role_tokens(raw) == expected
    assert "cicd" in role_tokens("CI/CD Engineer")
    mts = role_tokens("Member of Technical Staff, Backend")
    assert "engineer" in mts and "backend" in mts


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("Senior Backend Engineer Payments", "senior backend engineer payments", True),
        ("Rust", "rust", True),
        ("Senior Backend Engineer Payments", "Backend Engineer Payments Senior", True),
        ("Senior Backend Engineer", "Principal Backend Engineer", False),
        ("Senior Analytics Engineer", "Senior Staff Analytics Engineer", True),
        ("Associate Product Manager", "Product Manager", False),
        ("Junior Engineer", "Engineer", False),
        ("Senior Product Manager", "Product Manager", False),
        ("Senior Analytics Engineer", "Senior Analytics Engineer People Analytics", False),
        ("Senior Analytics Engineer", "Senior Analytics Engineer Platform", True),
        ("Software Engineer", "Software Developer", False),
        ("Product Manager Café", "Product Manager Cafe", True),
        ("", "", False),
        (None, None, False),
    ],
)
def test_role_fuzzy_match(a, b, expected):
    assert role_fuzzy_match(a, b) is expected


def test_normalize_company_name_and_parse_date():
    assert normalize_company_name("Acme Inc.") == "acme"
    assert normalize_company_name("Acme Technologies Inc.") == "acme"
    assert normalize_company_name("Acme (Example Group)") == "acme"
    assert normalize_company_name("Acme & Co") == normalize_company_name("Acme and Co")
    assert parse_date("2025-01-15T10:00:00Z").isoformat() == "2025-01-15"
    assert parse_date("2024-02-31") is None


# ---------------------------------------------------------------------------
# 3. Repost Detection (V2 matrix)
# ---------------------------------------------------------------------------

def test_detect_reposts_negative_and_positive_cases():
    assert detect_reposts(None) == []
    assert detect_reposts([]) == []
    assert detect_reposts([_jrow()]) == []
    # Outside 90-day window
    assert detect_reposts([
        _jrow(first_seen_at="2026-01-01"),
        _jrow(url="https://x.com/2", first_seen_at="2026-04-02"),
    ]) == []
    # Same URL = dedup, not repost
    assert detect_reposts([
        _jrow(url="https://x.com/1", first_seen_at="2026-01-01"),
        _jrow(url="https://x.com/1", first_seen_at="2026-02-01"),
    ]) == []
    # Skipped/removed rows ignored
    assert detect_reposts([
        _jrow(url="https://x.com/1", status="removed"),
        _jrow(url="https://x.com/2", first_seen_at="2026-02-01"),
    ]) == []

    # Valid cluster: legal suffix normalization + distinct URLs within 90d
    clusters = detect_reposts([
        _jrow(company_name="Acme Inc.", url="https://x.com/1", first_seen_at="2026-01-01"),
        _jrow(company_name="Acme", url="https://x.com/2", first_seen_at="2026-04-01"),
    ])
    assert len(clusters) == 1
    assert clusters[0]["days_span"] == 90
    assert clusters[0]["repost_count"] == 2


# ---------------------------------------------------------------------------
# 4. Sponsorship / Visa Mismatch
# ---------------------------------------------------------------------------

def test_classify_sponsorship_positive_negative_and_profile_override():
    for phrase in (
        "no sponsorship",
        "We do not offer visa sponsorship",
        "US citizens only",
        "no H-1B",
        "must be authorized to work",
        "will not sponsor",
    ):
        assert "visa-mismatch" in classify_sponsorship({"description": phrase}), phrase

    for positive in (
        "We sponsor conferences and community events for engineers.",
        "Sponsorship is provided for the right candidate.",
    ):
        assert classify_sponsorship({"description": positive}) == {}, positive

    # Explicit False disables blocker; True or unset flags it
    assert classify_sponsorship({"description": "no sponsorship"}, {"requires_sponsorship": False}) == {}
    assert "visa-mismatch" in classify_sponsorship({"description": "no sponsorship"}, {"requires_sponsorship": True})


# ---------------------------------------------------------------------------
# 5. Boilerplate, Salary, Expiry, Ghost Job & Override Precedence
# ---------------------------------------------------------------------------

def test_assess_job_quality_matrix():
    now = datetime(2025, 1, 20, tzinfo=UTC)

    # Clean job
    clean = assess_job_quality(_legit_job(), now=now)
    assert clean["signals"] == []
    assert clean["score"] == 0
    assert clean["quality_status"] == "clean"

    # Generic boilerplate (>=25% phrases) vs short boilerplate (<150 + phrase)
    bp_long = assess_job_quality(_legit_job(description=GENERIC_DESC), now=now)
    assert "boilerplate-description" in bp_long["signals"]
    assert bp_long["quality_status"] == "warning"

    bp_short = assess_job_quality(_legit_job(description="Join our team today!"), now=now)
    assert "boilerplate-description" in bp_short["signals"]
    assert "vague-description" in bp_short["signals"]

    # Unrealistic salary checks + bool/NaN guard
    hourly_high = assess_job_quality(
        _legit_job(salary_max=800, pay_period="hourly"), now=now
    )
    assert "unrealistic-salary" in hourly_high["signals"]

    low_annual = assess_job_quality(
        _legit_job(salary_min=10, salary_max=500, pay_period="year"), now=now
    )
    assert "unrealistic-salary" in low_annual["signals"]

    me_usd = assess_job_quality(
        _legit_job(salary_max=150_000, salary_currency="USD", location="Dubai, UAE"), now=now
    )
    assert "unrealistic-salary" in me_usd["signals"]

    nan_salary = assess_job_quality(
        _legit_job(salary_max=float("nan"), salary_min=True), now=now
    )
    assert "unrealistic-salary" not in nan_salary["signals"]

    # Suspicious contact + pay-to-apply => flagged
    flagged = assess_job_quality(
        _legit_job(description=SPECIFIC_DESC + " Contact via WhatsApp and Telegram. Pay to apply."),
        now=now,
    )
    assert {"pay-to-apply", "suspicious-contact"} <= set(flagged["signals"])
    assert flagged["quality_status"] == "flagged"

    # scam_override forces quality_status == "clean"
    overridden = assess_job_quality(
        _legit_job(description=SPECIFIC_DESC + " Pay to apply.", scam_override=True),
        now=now,
    )
    assert "pay-to-apply" in overridden["signals"]
    assert overridden["quality_status"] == "clean"


def test_expired_posting_and_ghost_job_rules():
    now = datetime(2025, 3, 1, tzinfo=UTC)

    # posted_at=None alone is NEVER expired
    undated = assess_job_quality(_legit_job(posted_at=None), now=now)
    assert "expired-posting" not in undated["signals"]
    assert undated["quality_status"] == "clean"

    # expires_at < now (handles naive datetime safely)
    expired_dt = assess_job_quality(
        _legit_job(posted_at=None, expires_at=datetime(2025, 2, 1)), now=now
    )
    assert "expired-posting" in expired_dt["signals"]
    assert expired_dt["quality_status"] == "expired"

    # posted_at > 30 days ago
    stale = assess_job_quality(_legit_job(posted_at="2025-01-01"), now=now)
    assert "expired-posting" in stale["signals"]
    assert stale["quality_status"] == "expired"

    # Explicit closed phrase
    closed = assess_job_quality(
        _legit_job(posted_at="2025-02-20", description=SPECIFIC_DESC + " This position has been filled."),
        now=now,
    )
    assert "expired-posting" in closed["signals"]

    # Repost + recent posted_at => repost-spam only (NOT ghost-job)
    repost_recent = assess_job_quality(
        _legit_job(posted_at="2025-02-20"),
        history=_repost_history(),
        now=now,
    )
    assert "repost-spam" in repost_recent["signals"]
    assert "ghost-job" not in repost_recent["signals"]

    # Repost + posted_at=None => repost-spam + ghost-job => flagged
    ghost_undated = assess_job_quality(
        _legit_job(posted_at=None),
        history=_repost_history(),
        now=now,
    )
    assert {"repost-spam", "ghost-job"} <= set(ghost_undated["signals"])
    assert ghost_undated["quality_status"] == "flagged"


# ---------------------------------------------------------------------------
# 6. Runtime job_search.py & cios_search parity
# ---------------------------------------------------------------------------

def test_search_endpoint_annotates_runtime_quality_and_visa(client, db, user):
    expired_at = datetime.now(UTC) - timedelta(days=2)
    make_job(
        db,
        title="Backend Engineer",
        company="Acme Corp",
        location="Sydney, NSW",
        description=SPECIFIC_DESC + " We do not offer visa sponsorship.",
        expires_at=expired_at,
        external_id=str(uuid.uuid4()),
    )
    r = client.get("/api/v1/jobs", headers=HEADERS)
    assert r.status_code == 200, r.text
    item = r.json()["items"][0]
    assert "visa-mismatch" in item["scamSignals"]
    assert "expired-posting" in item["scamSignals"]
    assert item["scamScore"] >= 30


def test_cios_search_scoring_parity():
    from cios_search.scoring import CANONICAL_QUALITY_SIGNALS as SEARCH_SIGNALS
    from cios_search.scoring import assess_job_quality as search_assess

    assert SEARCH_SIGNALS == CANONICAL_QUALITY_SIGNALS
    res = search_assess(
        {
            "title": "Engineer",
            "company": "Acme",
            "location": "Remote",
            "description": GENERIC_DESC + " No visa sponsorship.",
            "posted_at": "2025-01-01",
        },
        now="2025-03-01",
    )
    assert "boilerplate-description" in res["signals"]
    assert "visa-mismatch" in res["signals"]
    assert "expired-posting" in res["signals"]
    assert res["quality_status"] == "expired"
