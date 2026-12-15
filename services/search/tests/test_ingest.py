"""Ingestion tests — upsert/dedupe/merge against a throwaway SQLite DB
via the real API models, plus the disabled-source run summary. No network."""
from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from cios_search import client as search_client
from cios_search.parsers import AdzunaParser
from cios_search.registry import SOURCES

SEARCH_ROOT = Path(__file__).resolve().parents[1]


def _load_ingest():
    spec = importlib.util.spec_from_file_location(
        "cios_ingest", SEARCH_ROOT / "cios_search" / "ingest.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sample_jobs():
    adzuna = AdzunaParser().parse_listing({
        "id": 11, "title": "Software Engineer", "description": "Build software. " * 10,
        "company": {"display_name": "Acme Pty Ltd"},
        "location": {"display_name": "Perth, WA"},
        "redirect_url": "https://www.adzuna.com.au/details/11",
        "salary_min": 110000, "salary_max": 130000, "created": "2026-11-29T00:00:00Z",
        "contract_time": "full_time"})
    return [adzuna]


@pytest.fixture()
def db_setup(tmp_path):
    ingest = _load_ingest()
    db_url = f"sqlite:///{tmp_path}/test.db"
    SessionLocal, Job, _init = ingest._load_api_models(db_url)
    _init()
    return ingest, SessionLocal, Job


def test_upsert_new_skip_and_content_change(db_setup):
    ingest, SessionLocal, Job = db_setup
    db = SessionLocal()
    now = datetime.now(UTC)
    jobs = _sample_jobs()
    assert ingest.upsert_jobs(db, Job, jobs, now)["ingested_new"] == 1
    # Same canonical identity: skipped, fetched_at refreshed.
    assert ingest.upsert_jobs(db, Job, jobs, now)["skipped"] == 1
    assert db.query(Job).count() == 1
    # Same external_id, changed description -> new row, old inactive.
    changed = [dict(jobs[0], description=jobs[0]["description"] + " Extra detail added.")]
    from cios_search.parsers import content_hash
    changed[0]["content_hash"] = content_hash(
        changed[0]["title"], changed[0]["company"], changed[0]["location"],
        changed[0]["description"], "110000 130000")
    assert ingest.upsert_jobs(db, Job, changed, now)["updated"] == 1
    rows = db.query(Job).all()
    assert len(rows) == 2
    old, new = sorted(rows, key=lambda r: r.is_active)  # inactive first
    assert old.is_active is False and new.is_active is True
    assert new.description.endswith("Extra detail added.")
    db.close()


def test_upsert_keeps_the_parsers_currency_never_aud(db_setup):
    """The ingest used to force every row to AUD, overwriting even the
    plugins' own USD/None currencies. A USD job now stores USD, and a
    job with no currency stores NULL — never a guessed currency."""
    ingest, SessionLocal, Job = db_setup
    db = SessionLocal()
    now = datetime.now(UTC)
    usd = dict(_sample_jobs()[0], external_id="20",
               location="New York, NY", salary_currency="USD")
    from cios_search.parsers import content_hash
    usd["content_hash"] = content_hash(
        usd["title"], usd["company"], usd["location"],
        usd["description"], "110000 130000")
    unknown = dict(_sample_jobs()[0], external_id="21", location="Remote",
                   salary_currency=None, salary_min=None, salary_max=None)
    unknown["content_hash"] = content_hash(
        unknown["title"], unknown["company"], unknown["location"],
        unknown["description"], "")
    counts = ingest.upsert_jobs(db, Job, [usd, unknown], now)
    assert counts["ingested_new"] == 2
    rows = {r.external_id: r for r in db.query(Job).all()}
    assert rows["20"].salary_currency == "USD"
    assert rows["21"].salary_currency is None
    db.close()


def test_cross_source_duplicate_merges(db_setup):
    ingest, SessionLocal, Job = db_setup
    db = SessionLocal()
    now = datetime.now(UTC)
    jobs = _sample_jobs()
    ingest.upsert_jobs(db, Job, jobs, now)
    remotive_twin = dict(jobs[0], source="remotive", external_id="999",
                         url="https://remotive.com/remote-jobs/software-dev/999")
    from cios_search.parsers import content_hash
    remotive_twin["content_hash"] = content_hash(
        remotive_twin["title"], remotive_twin["company"], remotive_twin["location"],
        remotive_twin["description"], "110000 130000")
    counts = ingest.upsert_jobs(db, Job, [remotive_twin], now)
    assert counts["merged_duplicates"] == 1
    rows = db.query(Job).all()
    assert len(rows) == 2
    duplicate = next(r for r in rows if r.source == "remotive")
    canonical = next(r for r in rows if r.source == "adzuna")
    assert duplicate.duplicate_of_job_id == canonical.id
    assert duplicate.is_active is False
    assert "duplicate-posting" in (duplicate.scam_signals or [])
    assert canonical.is_active is True
    # Job search only shows the canonical row.
    assert db.query(Job).filter(Job.is_active.is_(True)).count() == 1
    db.close()


def test_scam_signals_stored_kebab_case(db_setup):
    ingest, SessionLocal, Job = db_setup
    db = SessionLocal()
    now = datetime.now(UTC)
    scammy = dict(_sample_jobs()[0], external_id="12",
                  description="Pay to apply now! Send money upfront. " * 3,
                  company="")
    from cios_search.parsers import content_hash
    scammy["content_hash"] = content_hash(
        scammy["title"], scammy["company"], scammy["location"],
        scammy["description"], "110000 130000")
    ingest.upsert_jobs(db, Job, [scammy], now)
    row = db.query(Job).filter(Job.external_id == "12").first()
    assert "pay-to-apply" in row.scam_signals
    assert "no-company-info" in row.scam_signals
    assert row.scam_score > 0 and row.salary_currency == "AUD"
    assert row.pay_period == "year" and row.fetched_at is not None
    if hasattr(Job, "quality_status"):
        assert row.quality_status == "flagged"
    db.close()


def test_run_ingest_all_disabled_reports_zero(tmp_path, monkeypatch):
    ingest = _load_ingest()
    monkeypatch.setitem(SOURCES["adzuna"], "enabled", False)
    summary = ingest.run_ingest(
        query="software developer", location="Perth, WA",
        database_url=f"sqlite:///{tmp_path}/empty.db",
        status_file=tmp_path / "status.json")
    assert summary["totals"] == {"ingested_new": 0, "updated": 0, "skipped": 0,
                                 "merged_duplicates": 0}
    assert summary["sources"] == {}  # no source enabled -> nothing attempted


def test_run_ingest_dry_run_with_enabled_source(tmp_path, monkeypatch):
    ingest = _load_ingest()
    monkeypatch.setitem(SOURCES["adzuna"], "enabled", True)
    monkeypatch.setitem(search_client.FETCHERS, "adzuna",
                        lambda **kwargs: _sample_jobs())
    summary = ingest.run_ingest(
        sources=["adzuna"], query="software developer", location="Perth, WA",
        database_url=f"sqlite:///{tmp_path}/dry.db", dry_run=True,
        status_file=tmp_path / "status.json")
    entry = summary["sources"]["adzuna"]
    assert entry["status"] == "ok" and entry["fetched"] == 1
    assert entry["ingested_new"] == 1  # dry-run counts what would be written
    assert "error" not in entry or entry["error"] is None


def test_run_ingest_writes_real_rows(tmp_path, monkeypatch):
    ingest = _load_ingest()
    db_path = tmp_path / "real.db"
    monkeypatch.setitem(SOURCES["adzuna"], "enabled", True)
    monkeypatch.setitem(search_client.FETCHERS, "adzuna",
                        lambda **kwargs: _sample_jobs())
    summary = ingest.run_ingest(
        sources=["adzuna"], query="software developer", location="Perth, WA",
        database_url=f"sqlite:///{db_path}",
        status_file=tmp_path / "status.json")
    assert summary["totals"]["ingested_new"] == 1
    stored = json.loads((tmp_path / "status.json").read_text())
    assert stored["adzuna"]["status"] == "ok"
    assert stored["adzuna"]["last_success_at"]
    SessionLocal, Job, _init = ingest._load_api_models(f"sqlite:///{db_path}")
    db = SessionLocal()
    rows = db.query(Job).all()
    assert len(rows) == 1 and rows[0].source == "adzuna"
    assert rows[0].fetched_at is not None
    db.close()
