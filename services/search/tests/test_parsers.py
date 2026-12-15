"""Parser tests — Adzuna API payloads, salary/posted-date parsing, JSON-LD,
and block-detection helpers. No network access in any test."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from cios_search.parsers import (
    AdzunaParser,
    BlockedError,
    _job_from_json_ld,
    _json_ld_job_postings,
    content_hash,
    currency_for_location,
    detect_block,
    parse_posted_at,
    parse_salary,
)

ADZUNA_JOB = {
    "id": 53123456,
    "title": "Software Engineer",
    "description": "Build software with Python and React in Perth. " * 4,
    "company": {"display_name": "Acme Pty Ltd"},
    "location": {"display_name": "Perth, Western Australia"},
    "redirect_url": "https://www.adzuna.com.au/details/53123456",
    "salary_min": 110000, "salary_max": 140000, "salary_is_predicted": 0,
    "created": "2026-11-29T02:15:00Z",
    "contract_time": "full_time", "contract_type": "permanent",
    "category": {"label": "IT Jobs", "tag": "it-jobs"},
}

JSON_LD = """<html><head><script type="application/ld+json">
{"@type": "JobPosting", "title": "Software Developer",
 "description": "Develop web apps in Perth with Python and React. Full description here for testing.",
 "hiringOrganization": {"name": "Beta Corp"},
 "jobLocation": {"address": {"addressLocality": "Perth", "addressRegion": "WA"}},
 "datePosted": "2026-11-28",
 "employmentType": "FULL_TIME",
 "baseSalary": {"value": {"minValue": 100000, "maxValue": 130000, "unitText": "YEAR"}},
 "url": "https://example.invalid/job/42"}
</script></head><body></body></html>"""


def test_adzuna_parser_full_payload():
    job = AdzunaParser().parse_listing(ADZUNA_JOB)
    assert job["source"] == "adzuna"
    assert job["external_id"] == "53123456"
    assert job["title"] == "Software Engineer"
    assert job["company"] == "Acme Pty Ltd"
    assert job["salary_currency"] == "AUD"
    assert job["salary_min"] == 110000 and job["salary_max"] == 140000
    assert job["pay_period"] == "year"  # Adzuna salaries are annual
    assert job["posted_at"] == datetime(2026, 11, 29, 2, 15, tzinfo=UTC)
    assert job["url"] == "https://www.adzuna.com.au/details/53123456"
    assert job["job_type"] == "full-time"
    assert job["industry"] == "IT Jobs"
    assert job["content_hash"] == content_hash(
        "Software Engineer", "Acme Pty Ltd", "Perth, Western Australia",
        ADZUNA_JOB["description"], "110000 140000")


def test_adzuna_parser_no_salary():
    raw = dict(ADZUNA_JOB, salary_min=None, salary_max=None, created=None)
    job = AdzunaParser().parse_listing(raw)
    assert job["salary_min"] is None and job["salary_max"] is None
    assert job["pay_period"] is None and job["posted_at"] is None


def test_currency_follows_the_listing_not_a_default():
    # Explicit country wins: a gb search pays in GBP even for a Perth
    # payload location (the payload location is the listing text, the
    # country is where the search ran).
    assert AdzunaParser().parse_listing(ADZUNA_JOB, country="gb")["salary_currency"] == "GBP"
    assert AdzunaParser().parse_listing(ADZUNA_JOB, country="US")["salary_currency"] == "USD"
    # No country: the listing's own location decides (Perth -> AUD).
    assert AdzunaParser().parse_listing(ADZUNA_JOB)["salary_currency"] == "AUD"
    us = dict(ADZUNA_JOB, location={"display_name": "New York, NY"})
    assert AdzunaParser().parse_listing(us)["salary_currency"] == "USD"


def test_currency_for_location_never_guesses():
    assert currency_for_location("Perth, WA") == "AUD"
    assert currency_for_location("New York, NY") == "USD"
    assert currency_for_location("Berlin, DE") == "EUR"
    assert currency_for_location("Remote") is None
    assert currency_for_location("Somewhere Unknown") is None
    assert currency_for_location("") is None
    assert currency_for_location(None) is None


def test_json_ld_uses_declared_currency_when_present():
    html = JSON_LD.replace('"minValue": 100000', '"minValue": 90000, "currency": "EUR"')
    postings = _json_ld_job_postings(html)
    assert len(postings) == 1
    job = _job_from_json_ld("direct", postings[0])
    assert job["salary_currency"] == "EUR"


@pytest.mark.parametrize("text,expected", [
    ("$120,000 - $140,000 per year", (120000, 140000, "year")),
    ("$60 - $80 per hour", (60, 80, "hour")),
    ("$1,500 per week", (1500, 1500, "week")),
    ("$90k - $110k p.a.", (90000, 110000, "year")),
    ("$10,000 per month", (10000, 10000, "month")),
    ("$2,000 per fortnight", (1000, 1000, "week")),  # fortnight -> weekly equivalent
    ("Competitive salary", (None, None, None)),
    ("", (None, None, None)),
    (None, (None, None, None)),
])
def test_parse_salary(text, expected):
    assert parse_salary(text) == expected


def test_parse_posted_at():
    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    assert parse_posted_at("2026-11-28", now) == datetime(2026, 11, 28, tzinfo=UTC)
    assert parse_posted_at("2 days ago", now) == datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    assert parse_posted_at("30d+", now) == datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
    assert parse_posted_at("Just posted", now) == now
    assert parse_posted_at("Yesterday", now) == datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    assert parse_posted_at(None, now) is None
    assert parse_posted_at("not a date", now) is None


def test_json_ld_job_posting_extraction():
    postings = _json_ld_job_postings(JSON_LD)
    assert len(postings) == 1
    job = _job_from_json_ld("direct", postings[0])
    assert job["title"] == "Software Developer"
    assert job["company"] == "Beta Corp"
    assert job["salary_min"] == 100000 and job["salary_max"] == 130000
    assert job["pay_period"] == "year"
    assert job["job_type"] == "full-time"
    assert job["posted_at"] == datetime(2026, 11, 28, tzinfo=UTC)


def test_block_markers_raise_and_are_never_solved():
    html = "<html><body>Please verify you are human — captcha required</body></html>"
    with pytest.raises(BlockedError):
        detect_block(html)
