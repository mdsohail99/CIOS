"""Salary insights (wired to live jobs) + daily digest.

Covers: salary_insight computation from multi-region fixture jobs
(annualisation across pay periods, reliable/insufficient boundary),
the per-job and generic insight endpoints (serve + store rows),
digest matching (saved search -> new jobs only, no duplicates across
runs), digest scheduling registration, and Gmail-connected vs
not-connected behaviour (in-app fallback, never a fake "sent" claim).
No real Gmail, no network, no production DB — in-memory SQLite only.
"""
from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from _helpers import HEADERS, TestingSession, make_job

from src.models.models import ConfigEntry, Job, Notification, SalaryInsight, SavedSearch
from src.plugins.jobs.services.digest import (
    SCHEDULED_JOBS as DIGEST_SCHEDULED_JOBS,
)
from src.plugins.jobs.services.digest import (
    digest_due,
    is_digest_scheduler_running,
    list_digests,
    match_saved_search,
    run_daily_digest,
    run_digest_for_user,
    start_digest_scheduler,
    stop_digest_scheduler,
    try_send_digest_email,
)
from src.plugins.jobs.services.salary import salary_insight

TOKEN_ENV = "CIOS_SECRET_GMAIL_OAUTH_REFRESH_TOKEN"


# --- fixtures: multi-region live jobs --------------------------------

def _seed_jobs(db):
    """3x Software Engineer in Sydney, 2x in Melbourne, 1x Data Analyst
    in Sydney, 1x undisclosed in Sydney. Locations are inputs, never
    a hardcoded default — the cohort must not leak across regions."""
    jobs = {}
    for i, (lo, hi) in enumerate([(100_000, 130_000), (110_000, 140_000), (90_000, 120_000)]):
        jobs[f"syd{i}"] = make_job(db, title="Software Engineer", company=f"SydCo {i}",
                                  location="Sydney, NSW", salary_min=lo, salary_max=hi)
    for i, (lo, hi) in enumerate([(95_000, 125_000), (105_000, 135_000)]):
        jobs[f"mel{i}"] = make_job(db, title="Software Engineer", company=f"MelCo {i}",
                                   location="Melbourne, VIC", salary_min=lo, salary_max=hi)
    jobs["analyst"] = make_job(db, title="Data Analyst", company="DataCo",
                               location="Sydney, NSW", salary_min=80_000, salary_max=100_000)
    # Undisclosed-salary job with a different title: must pollute
    # neither the Software Engineer salary cohort nor the digest match.
    jobs["undisclosed"] = make_job(db, title="Product Manager", company="QuietCo",
                                   location="Sydney, NSW", salary_min=None, salary_max=None,
                                   salary_disclosed=False)
    # Keep digest fixtures inside the production 24-hour lookback regardless
    # of when the test suite is run.
    created_at = datetime.now(UTC) - timedelta(hours=1)
    for job in jobs.values():
        job.created_at = created_at
    db.commit()
    return jobs


def _job_dicts(db, jobs):
    return [{"salary_min": float(j.salary_min) if j.salary_min is not None else None,
             "salary_max": float(j.salary_max) if j.salary_max is not None else None,
             "salary_currency": j.salary_currency,
             "pay_period": j.pay_period} for j in jobs]


def _add_saved_search(db, user, name="Engineer search", query=None):
    row = SavedSearch(id=str(uuid.uuid4()), user_id=user.id, name=name,
                      query=query or {"query": "Software Engineer", "location": "Sydney, NSW"},
                      digest_enabled=True)
    db.add(row)
    db.commit()
    return row


# --- salary_insight: pure computation --------------------------------

def test_salary_insight_multi_region_median(db):
    jobs = _seed_jobs(db)
    syd = [jobs[k] for k in ("syd0", "syd1", "syd2")]
    insight = salary_insight("Software Engineer", "Sydney, NSW", _job_dicts(db, syd))
    assert insight["reliable"] is True
    assert insight["sample_size"] == 3  # listings, not salary endpoints
    assert insight["job_count"] == 3
    # Pooled yearly values: 90k,100k,110k,120k,130k,140k -> median 115k, range 90k-140k.
    assert insight["salary_median"] == 115_000
    assert insight["salary_min"] == 90_000
    assert insight["salary_max"] == 140_000


def test_salary_insight_melbourne_too_few_is_unreliable(db):
    jobs = _seed_jobs(db)
    mel = [jobs[k] for k in ("mel0", "mel1")]
    insight = salary_insight("Software Engineer", "Melbourne, VIC", _job_dicts(db, mel))
    assert insight["reliable"] is False
    assert insight["sample_size"] == 2
    assert insight["salary_min"] is None and insight["salary_median"] is None
    assert insight["salary_max"] is None
    assert "Not enough jobs" in insight["note"]


def test_salary_insight_annualises_pay_periods():
    jobs = [{"salary_min": 50, "salary_max": 60, "pay_period": "hour", "salary_currency": "USD"},
            {"salary_min": 2000, "salary_max": 2500, "pay_period": "week", "salary_currency": "USD"},
            {"salary_min": 120_000, "salary_max": 150_000, "pay_period": "year", "salary_currency": "USD"}]
    insight = salary_insight("Role", "Anywhere", jobs)
    assert insight["reliable"] is True
    assert insight["sample_size"] == 3
    # Default working week is 40h: 50/hr -> 104,000; 60/hr -> 124,800;
    # 2000/wk -> 104,000; 2500/wk -> 130,000; 120k; 150k.
    assert insight["salary_min"] == 104_000
    assert insight["salary_max"] == 150_000
    assert insight["salary_currency"] == "USD"


def test_salary_insight_hourly_uses_users_hours_per_week():
    jobs = [{"salary_min": 50, "salary_max": 60, "pay_period": "hour", "salary_currency": "EUR"},
            {"salary_min": 55, "salary_max": 65, "pay_period": "hour", "salary_currency": "EUR"},
            {"salary_min": 45, "salary_max": 55, "pay_period": "hour", "salary_currency": "EUR"}]
    insight = salary_insight("Role", "Anywhere", jobs, hours_per_week=38)
    # 38-hour week: 45/hr -> 88,920 is the lowest; 65/hr -> 128,440 highest.
    assert insight["salary_min"] == 45 * 38 * 52
    assert insight["salary_max"] == 65 * 38 * 52
    insight40 = salary_insight("Role", "Anywhere", jobs, hours_per_week=40)
    assert insight40["salary_min"] == 45 * 40 * 52
    assert insight40["salary_max"] == 65 * 40 * 52


def test_salary_insight_currency_is_the_cohorts_not_an_assumption():
    usd = [{"salary_min": 100_000, "salary_max": 130_000, "pay_period": "year", "salary_currency": "USD"},
           {"salary_min": 110_000, "salary_max": 140_000, "pay_period": "year", "salary_currency": "USD"},
           {"salary_min": 90_000, "salary_max": 120_000, "pay_period": "year", "salary_currency": "USD"}]
    insight = salary_insight("Software Engineer", "New York, NY", usd)
    assert insight["reliable"] is True
    assert insight["salary_currency"] == "USD"
    assert insight["salary_median"] == 115_000
    # A mixed cohort reports its most common currency.
    mixed = usd[:2] + [{"salary_min": 95_000, "salary_max": 125_000, "pay_period": "year",
                        "salary_currency": "EUR"}]
    assert salary_insight("Role", "Anywhere", mixed)["salary_currency"] == "USD"
    # An empty cohort falls back to the caller's currency, never AUD.
    empty = salary_insight("Role", "Nowhere", [], currency="EUR")
    assert empty["salary_currency"] == "EUR" and empty["reliable"] is False
    assert salary_insight("Role", "Nowhere", [])["salary_currency"] is None


def test_salary_insight_no_salary_data_is_unreliable():
    insight = salary_insight("Role", "Anywhere", [{"salary_min": None, "salary_max": None,
                                                   "pay_period": "year"}])
    assert insight["reliable"] is False and insight["sample_size"] == 0
    assert insight["salary_min"] is None


# --- salary insight endpoints -----------------------------------------

def test_job_salary_insight_endpoint_serves_and_stores(client, db, user):
    jobs = _seed_jobs(db)
    target = jobs["syd0"]
    r = client.get(f"/api/v1/jobs/{target.id}/salary-insight", headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["role"] == "Software Engineer" and body["location"] == "Sydney, NSW"
    assert body["reliable"] is True and body["jobCount"] == 3
    assert body["median"] == 115_000 and body["min"] == 90_000 and body["max"] == 140_000
    assert body["currency"] == "AUD"  # the fixture cohort's own currency, stored with the row
    assert "3 jobs with salary data" in body["note"]
    rows = db.query(SalaryInsight).filter(SalaryInsight.role == "Software Engineer",
                                          SalaryInsight.location == "Sydney, NSW").all()
    assert len(rows) == 1
    assert float(rows[0].salary_median) == 115_000 and rows[0].sample_size == 3
    assert rows[0].salary_currency == "AUD"
    # Second call refreshes the same row instead of piling up rows.
    r2 = client.get(f"/api/v1/jobs/{target.id}/salary-insight", headers=HEADERS)
    assert r2.status_code == 200
    assert db.query(SalaryInsight).filter(
        SalaryInsight.role == "Software Engineer",
        SalaryInsight.location == "Sydney, NSW").count() == 1


def test_job_salary_insight_insufficient_cohort_says_so(client, db, user):
    jobs = _seed_jobs(db)
    target = jobs["mel0"]
    r = client.get(f"/api/v1/jobs/{target.id}/salary-insight", headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reliable"] is False and body["jobCount"] == 2
    assert body["min"] is None and body["median"] is None and body["max"] is None
    assert "Not enough jobs" in body["note"]
    row = db.query(SalaryInsight).filter(SalaryInsight.location == "Melbourne, VIC").first()
    assert row is not None and row.salary_median is None  # stored, honestly null


def test_generic_salary_insights_endpoint_is_location_agnostic(client, db, user):
    _seed_jobs(db)
    r = client.get("/api/v1/salary-insights",
                   params={"role": "Data Analyst", "location": "Sydney, NSW"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["reliable"] is False  # only 1 Data Analyst listing
    r = client.get("/api/v1/salary-insights",
                   params={"role": "Software Engineer", "location": "Brisbane, QLD"},
                   headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["reliable"] is False and r.json()["jobCount"] == 0


def test_job_salary_insight_404(client, db, user):
    r = client.get(f"/api/v1/jobs/{uuid.uuid4()}/salary-insight", headers=HEADERS)
    assert r.status_code == 404


def test_salary_insight_usd_cohort_stores_usd_not_aud(client, db, user):
    """A non-AUD cohort stores and serves its own currency end to end:
    the old AUD check constraint would have rejected these rows."""
    for i, (lo, hi) in enumerate([(100_000, 130_000), (110_000, 140_000), (90_000, 120_000)]):
        make_job(db, title="Software Engineer", company=f"NYCo {i}",
                 location="New York, NY", salary_currency="USD",
                 salary_min=lo, salary_max=hi)
    target = db.query(Job).filter(Job.company == "NYCo 0").first()
    r = client.get(f"/api/v1/jobs/{target.id}/salary-insight", headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reliable"] is True and body["median"] == 115_000
    assert body["currency"] == "USD"
    row = db.query(SalaryInsight).filter(SalaryInsight.location == "New York, NY").first()
    assert row is not None and row.salary_currency == "USD"
    # The same job serves USD through the job serializer, not AUD.
    r = client.get(f"/api/v1/jobs/{target.id}", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["salary"]["currency"] == "USD"
    assert r.json()["salary"]["min"] == 100_000


def test_salary_insight_empty_cohort_uses_viewers_currency(client, db, user):
    """No listings at all: the stored row's currency is the viewing
    user's currency (their locale), never an assumed AUD."""
    r = client.patch("/api/v1/settings", json={"locale": "en-GB"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["currency"] == "GBP"
    r = client.get("/api/v1/salary-insights",
                   params={"role": "Software Engineer", "location": "Nowhere, XX"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["reliable"] is False and r.json()["currency"] == "GBP"
    row = db.query(SalaryInsight).filter(SalaryInsight.location == "Nowhere, XX").first()
    assert row is not None and row.salary_currency == "GBP"


# --- digest matching ----------------------------------------------------

def test_digest_matches_only_new_jobs_for_saved_search(db, user):
    jobs = _seed_jobs(db)
    search = _add_saved_search(db, user)
    since = datetime.now(UTC) - timedelta(hours=24)
    matches = match_saved_search(db, search, since)
    titles = {(m.title, m.location) for m in matches}
    # Sydney Software Engineers only — Melbourne + Data Analyst excluded.
    assert titles == {("Software Engineer", "Sydney, NSW")}
    assert {m.id for m in matches} == {jobs[k].id for k in ("syd0", "syd1", "syd2")}
    # A search for another location matches nothing here.
    other = _add_saved_search(db, user, name="Brisbane search",
                              query={"query": "Software Engineer", "location": "Brisbane, QLD"})
    assert match_saved_search(db, other, since) == []


def test_digest_matches_nothing_ingested_before_watermark(db, user):
    jobs = _seed_jobs(db)
    old = jobs["syd0"]
    old.created_at = datetime.now(UTC) - timedelta(days=2)
    db.commit()
    search = _add_saved_search(db, user)
    search.last_digest_at = datetime.now(UTC) - timedelta(days=1)
    db.commit()
    matches = match_saved_search(db, search, search.last_digest_at)
    assert old.id not in {m.id for m in matches}


# --- digest run: in-app delivery, no duplicates --------------------------

def test_digest_run_delivers_in_app_and_never_duplicates(client, db, user, monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    _seed_jobs(db)
    _search = _add_saved_search(db, user)
    result = run_digest_for_user(db, user, force=True)
    assert len(result["digests"]) == 1
    entry = result["digests"][0]
    assert entry["matchCount"] == 3 and entry["deliveredInApp"] is True
    assert entry["emailSent"] is False and entry["emailReason"] == "gmail_not_connected"
    assert db.query(Notification).filter(Notification.user_id == user.id,
                                         Notification.kind == "digest").count() == 1
    # Second run (forced past the due check): watermark advanced, so no
    # job is delivered twice and no second notification is created.
    result2 = run_digest_for_user(db, user, force=True)
    assert result2["digests"][0]["matchCount"] == 0
    assert db.query(Notification).filter(Notification.user_id == user.id,
                                         Notification.kind == "digest").count() == 1
    # ...and a brand-new matching job IS picked up next run.
    new_job = make_job(db, title="Software Engineer", company="NewCo",
                       location="Sydney, NSW", salary_min=100_000, salary_max=130_000)
    result3 = run_digest_for_user(db, user, force=True)
    assert result3["digests"][0]["matchCount"] == 1
    assert result3["digests"][0]["jobIds"] == [new_job.id]


def test_digest_endpoint_returns_in_app_digest_and_email_note(client, db, user, monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    _seed_jobs(db)
    _add_saved_search(db, user)
    run = client.post("/api/v1/digest/run", headers=HEADERS)
    assert run.status_code == 200, run.text
    assert run.json()["digests"][0]["emailSent"] is False
    r = client.get("/api/v1/digest", headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["emailConnected"] is False
    assert "needs Gmail connected" in body["emailNote"]
    assert "no email has been sent" in body["emailNote"].lower()
    assert len(body["digests"]) == 1
    assert body["digests"][0]["matchCount"] == 3
    assert body["digests"][0]["emailSent"] is False
    assert body["digests"][0]["emailReason"] == "gmail_not_connected"


# --- digest due / timezone ------------------------------------------------

def test_digest_due_uses_user_timezone_not_server_time():
    tz = ZoneInfo("Australia/Sydney")
    # 06:30 Sydney time: not due yet even though it is already 07:00+ in UTC.
    now = datetime(2026, 12, 1, 6, 30, tzinfo=tz).astimezone(UTC)
    assert digest_due(None, now, tz) is False
    # 07:30 Sydney, nothing sent today: due.
    now = datetime(2026, 12, 1, 7, 30, tzinfo=tz).astimezone(UTC)
    assert digest_due(None, now, tz) is True
    # Already sent today (Sydney day): not due again.
    sent = datetime(2026, 12, 1, 7, 5, tzinfo=tz).astimezone(UTC)
    assert digest_due(sent, now, tz) is False
    # Sent yesterday (Sydney day): due again.
    sent = datetime(2026, 11, 30, 7, 5, tzinfo=tz).astimezone(UTC)
    assert digest_due(sent, now, tz) is True


def test_digest_run_skips_not_due_users(db, user):
    _seed_jobs(db)
    _add_saved_search(db, user)
    # 06:00 UTC, no timezone stored -> default UTC, before 07:00 -> not due.
    now = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
    result = run_daily_digest(session_factory=TestingSession, now=now)
    assert result["usersProcessed"] == 1
    assert result["results"][0]["digests"] == []
    assert db.query(Notification).filter(Notification.kind == "digest").count() == 0


def test_digest_scheduler_registered_and_start_stop():
    jobs = {job["name"]: job for job in DIGEST_SCHEDULED_JOBS}
    assert "daily-digest" in jobs
    assert jobs["daily-digest"]["handler"] is run_daily_digest
    assert "07:00" in jobs["daily-digest"]["schedule"]
    try:
        thread = start_digest_scheduler(interval_minutes=60)
        assert thread is not None and is_digest_scheduler_running()
        assert start_digest_scheduler(interval_minutes=60) is thread
    finally:
        stop_digest_scheduler()
    assert not is_digest_scheduler_running()


# --- Gmail connected vs not ----------------------------------------------

def test_try_send_digest_email_without_gmail_is_honest(monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    outcome = try_send_digest_email("user@example.com", "subject", "body")
    assert outcome == {"sent": False, "reason": "gmail_not_connected"}


def test_try_send_digest_email_with_token_but_no_send_is_honest(db, user, monkeypatch):
    # Per-user token present, but the user never granted gmail.send —
    # must report unavailable, never claim a send.
    from src.core.vault import gmail_secret_name

    monkeypatch.setenv(f"CIOS_SECRET_{gmail_secret_name(user.id).upper()}",
                       "fake-refresh-token")
    outcome = try_send_digest_email("user@example.com", "subject", "body",
                                    user_id=user.id, db=db)
    assert outcome == {"sent": False, "reason": "gmail_send_not_available"}


def test_digest_run_with_injected_sender_reports_real_send(db, user, monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    _seed_jobs(db)
    _add_saved_search(db, user)
    sent = []

    def fake_sender(email, subject, body):
        sent.append((email, subject, body))
        return True

    result = run_digest_for_user(db, user, force=True, email_sender=fake_sender)
    entry = result["digests"][0]
    assert entry["emailSent"] is True and entry["emailReason"] is None
    assert len(sent) == 1 and sent[0][0] == user.email
    assert "3 new" in sent[0][1]
    assert "Software Engineer" in sent[0][2] and "SydCo" in sent[0][2]
    # The persisted in-app record agrees with the send outcome.
    digests = list_digests(db, user.id)
    assert len(digests) == 1 and digests[0].emailSent is True


def test_digest_run_with_failing_sender_still_delivers_in_app(db, user, monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    _seed_jobs(db)
    _add_saved_search(db, user)

    def failing_sender(email, subject, body):
        raise RuntimeError("SMTP down")

    result = run_digest_for_user(db, user, force=True, email_sender=failing_sender)
    entry = result["digests"][0]
    assert entry["deliveredInApp"] is True and entry["emailSent"] is False
    assert entry["emailReason"] == "send_failed"
    assert db.query(Notification).filter(Notification.kind == "digest").count() == 1


def test_list_digests_matches_naive_utc_created_at_across_local_timezones(db, user, monkeypatch):
    """SQLite returns naive UTC datetimes; 03:00 UTC must still resolve to the
    same UTC calendar day (never shifted -1 day on UTC+ hosts like UTC+08:00)."""
    search = _add_saved_search(db, user)
    naive_utc_0300 = datetime(2026, 12, 3, 3, 0, 0)
    db.add(Notification(
        id=str(uuid.uuid4()), user_id=user.id, kind="digest",
        title="Daily digest: Engineer search — 2 new job(s)",
        body="2 new job(s)", entity_type="saved_search", entity_id=search.id,
        created_at=naive_utc_0300, delivered_at=naive_utc_0300,
    ))
    db.add(ConfigEntry(
        id=str(uuid.uuid4()), user_id=user.id, plugin_id="digest",
        key=f"delivery:{search.id}:2026-12-03",
        value={"matchCount": 2, "jobIds": ["j1", "j2"],
               "emailSent": True, "emailReason": None,
               "deliveredInApp": True, "deliveredAt": "2026-12-03T03:00:00+00:00"},
        updated_by=f"user:{user.id}",
    ))
    db.commit()
    db.expire_all()

    old_tz = os.environ.get("TZ")
    if hasattr(time, "tzset"):
        monkeypatch.setenv("TZ", "Asia/Singapore")
        time.tzset()
    try:
        digests = list_digests(db, user.id)
        assert len(digests) == 1
        assert digests[0].matchCount == 2
        assert digests[0].jobIds == ["j1", "j2"]
        assert digests[0].emailSent is True
        assert digests[0].emailReason is None
        assert digest_due(naive_utc_0300, datetime(2026, 12, 3, 8, 0, tzinfo=UTC),
                          ZoneInfo("UTC")) is False
    finally:
        if hasattr(time, "tzset"):
            if old_tz is None:
                monkeypatch.delenv("TZ", raising=False)
            else:
                monkeypatch.setenv("TZ", old_tz)
            time.tzset()
