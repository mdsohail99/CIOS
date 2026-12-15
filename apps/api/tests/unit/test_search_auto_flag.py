"""Search (profile rules by default), Auto/Hybrid guardrails, instant
stop, and agent submission (owner decision 2026-12-01, ADR-026).

In Auto/Hybrid mode a rule-matching prepare is submitted by the agent
itself (audit-logged, idempotent); Review mode never auto-submits.
No test ever submits to a real employer — agent submission here only
flips the local DB row to applied.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from _helpers import HEADERS, make_job, make_master_resume, set_auto_mode

from src.models.models import Application, ApplicationEvent, Settings


def _set_currency(db, user, code):
    """Set the user's explicit currency (the salary filter compares in
    the user's currency — AUD jobs need an AUD user for a
    same-currency comparison, not the USD fallback)."""
    from src.core.security import get_user_settings

    settings = get_user_settings(db, user.id)
    settings.currency = code
    db.commit()
    return settings


def _apply(client, job_id, mode="auto", key="k", body=None):
    payload = {"mode": mode}
    if body:
        payload.update(body)
    return client.post(f"/api/v1/jobs/{job_id}/apply", json=payload,
                       headers={**HEADERS, "Idempotency-Key": key})


def _search(client, **params):
    return client.get("/api/v1/jobs", params=params, headers=HEADERS)


def _set_profile(db, user, **kw):
    from src.models.models import Profile
    p = db.query(Profile).filter(Profile.user_id == user.id).first()
    if not p:
        p = Profile(id=str(uuid.uuid4()), user_id=user.id)
        db.add(p)
    for k, v in kw.items():
        setattr(p, k, v)
    db.commit()
    return p


# --- Search: filters, source + fetched date, pagination -------------------

def test_search_returns_source_and_fetched_date(client, db, user):
    job = make_job(db, source="seek")
    job.fetched_at = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)
    db.commit()
    r = _search(client)
    assert r.status_code == 200, r.text
    item = r.json()["items"][0]
    assert item["source"] == "seek"
    # SQLite stores datetimes naive; the instant is what matters.
    assert datetime.fromisoformat(item["fetchedAt"]).replace(tzinfo=UTC) == datetime(2026, 11, 30, 6, 0, tzinfo=UTC)


def test_search_filters_industry_company_source_salary_range_posted_date(client, db, user):
    _set_currency(db, user, "AUD")  # fixtures are AUD jobs; compare in AUD
    j1 = make_job(db, title="Software Engineer", company="Acme Pty Ltd", source="seek",
                  salary_min=90000, salary_max=120000)
    j1.industry = "software"
    j1.posted_at = datetime(2026, 11, 20, tzinfo=UTC)
    j2 = make_job(db, title="Nurse", company="Health Co", source="indeed",
                  salary_min=70000, salary_max=85000, location="Sydney, NSW")
    j2.industry = "healthcare"
    j2.posted_at = datetime(2026, 10, 1, tzinfo=UTC)
    db.commit()
    assert [i["id"] for i in _search(client, industry="software").json()["items"]] == [j1.id]
    assert [i["id"] for i in _search(client, company="Health").json()["items"]] == [j2.id]
    assert [i["id"] for i in _search(client, source="indeed").json()["items"]] == [j2.id]
    assert [i["id"] for i in _search(client, salaryMax=90000).json()["items"]] == [j2.id]
    assert [i["id"] for i in _search(client, salaryMin=100000).json()["items"]] == [j1.id]
    assert [i["id"] for i in _search(client, postedAfter="2026-11-01").json()["items"]] == [j1.id]
    assert [i["id"] for i in _search(client, postedBefore="2026-10-15").json()["items"]] == [j2.id]
    assert _search(client, postedAfter="not-a-date").status_code == 422


def test_search_radius_requires_location(client, db, user):
    make_job(db)
    assert _search(client, radiusKm=25).status_code == 422
    assert _search(client, radiusKm=25, location="Perth").status_code == 200


def test_search_pagination_limit_and_cursor(client, db, user):
    for _ in range(3):
        make_job(db)
    page1 = _search(client, limit=2).json()
    assert len(page1["items"]) == 2 and page1["pagination"]["hasMore"] is True
    page2 = _search(client, limit=2, cursor=page1["pagination"]["nextCursor"]).json()
    assert len(page2["items"]) == 1 and page2["pagination"]["hasMore"] is False


# --- Search: stored profile rules apply by default, callers only narrow ---

def test_search_enforces_stored_salary_disclosed_and_floor_by_default(client, db, user):
    s = set_auto_mode(db, user, cap=10)
    s.salary_must_be_disclosed = True
    s.salary_min = 100000
    s.currency = "AUD"  # fixtures are AUD jobs; compare in AUD
    db.commit()
    disclosed_low = make_job(db, salary_disclosed=True, salary_min=80000, salary_max=90000)
    undisclosed = make_job(db, salary_disclosed=False, salary_min=None, salary_max=None)
    good = make_job(db, salary_disclosed=True, salary_min=110000, salary_max=130000)
    ids = [i["id"] for i in _search(client).json()["items"]]
    assert ids == [good.id]
    # Caller passing onlyDisclosed=false must NOT widen past the stored rule.
    assert [i["id"] for i in _search(client, onlyDisclosed=False).json()["items"]] == [good.id]
    assert disclosed_low.id not in ids and undisclosed.id not in ids


def test_search_enforces_stored_min_match_by_default(client, db, user):
    make_master_resume(db, user, approved=True)  # skills: python, react, sql
    s = set_auto_mode(db, user, cap=10)
    s.min_match = 100
    db.commit()
    from src.models.models import JobSkill, Skill
    low = make_job(db, title="Go Engineer")
    go = Skill(id=str(uuid.uuid4()), name="go")
    db.add(go)
    db.commit()
    db.add(JobSkill(id=str(uuid.uuid4()), job_id=low.id, skill_id=go.id, required=True))
    db.commit()
    assert _search(client).json()["items"] == []
    # A caller minMatch below the stored floor cannot widen it either.
    assert _search(client, minMatch=0).json()["items"] == []


# --- Auto/Hybrid: re-check rules, undisclosed salary, instant stop --------

def test_hybrid_rule_mismatch_is_pending_and_consumes_no_cap(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    _set_profile(db, user, blocklisted_companies=["Acme Pty Ltd"])
    r = _apply(client, make_job(db).id, mode="hybrid", key="hyb-1")
    assert r.status_code == 201 and r.json()["status"] == "pending-approval"
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 0


def test_auto_undisclosed_salary_blocked_unless_explicitly_allowed(client, db, user):
    make_master_resume(db, user, approved=True)
    s = set_auto_mode(db, user, cap=10)
    job = make_job(db, salary_disclosed=False, salary_min=None, salary_max=None)
    r = _apply(client, job.id, mode="auto", key="und-1")
    assert r.status_code == 201 and r.json()["status"] == "pending-approval"
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 0
    s.allow_auto_apply_undisclosed_salary = True
    db.commit()
    job2 = make_job(db, salary_disclosed=False, salary_min=None, salary_max=None)
    r = _apply(client, job2.id, mode="auto", key="und-2")
    # Explicitly allowed (ADR-028): prepares as ready-to-submit (never prematurely applied).
    assert r.status_code == 201 and r.json()["status"] == "ready-to-submit"
    assert r.json()["appliedAt"] is None


def test_instant_stop_blocks_hybrid_and_auto_but_not_review(client, db, user):
    make_master_resume(db, user, approved=True)
    s = set_auto_mode(db, user, cap=10)
    s.auto_stopped = True
    db.commit()
    job = make_job(db)
    for mode in ("auto", "hybrid"):
        r = _apply(client, job.id, mode=mode, key=f"stop-{mode}")
        assert r.status_code == 403, r.text
        assert r.json()["code"] == "AUTO_STOPPED"
    assert db.query(Application).filter(Application.user_id == user.id).count() == 0
    # Review (user-initiated) still prepares.
    r = _apply(client, job.id, mode="review", key="stop-review")
    assert r.status_code == 201 and r.json()["status"] == "pending-approval"
    # Stopping is persisted via Settings PATCH and audit-logged.
    r = client.patch("/api/v1/settings", json={"autoStopped": False}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["autoStopped"] is False


def test_settings_no_longer_exposes_submission_flag(client, db, user):
    """The former submission flag was removed (owner decision 2026-12-01,
    ADR-026): neither Settings nor /api/v1/config exposes it."""
    r = client.get("/api/v1/settings", headers=HEADERS)
    assert r.status_code == 200
    # No submission-related key anywhere in Settings or config (the
    # former flag name is deliberately not spelled out here, so a repo
    # grep for it stays clean apart from ADR-026).
    assert not any("submission" in k.lower() for k in r.json())
    cfg = client.get("/api/v1/config", headers=HEADERS).json()
    assert not any("submission" in k.lower() for k in cfg["entries"].get("core", {}))


# --- Agent verified submission (ADR-028, amending ADR-026) ----------------


def test_auto_submits_rule_match_and_is_idempotent(client, db, user):
    from src.core.apply import submit_application

    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="auto", key="on-1")
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "ready-to-submit"
    assert r.json()["appliedAt"] is None
    # Cap still counted the prepare (user-timezone day).
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 1

    app_row = db.query(Application).filter(Application.id == r.json()["id"]).first()
    submitted = submit_application(
        db,
        user=user,
        application=app_row,
        submitted_by="agent",
        submission_receipt={"confirmed": True, "verified": True, "evidence": "Application submitted"},
    )
    assert submitted.status == "applied"
    assert submitted.applied_at is not None

    # Agent submission is audit-logged + event-logged as agent.
    events = db.query(ApplicationEvent).filter(
        ApplicationEvent.application_id == r.json()["id"], ApplicationEvent.event_type == "submitted").all()
    assert len(events) == 1 and events[0].actor == "agent:auto-submit"
    assert events[0].details["submitted_by"] == "agent"
    # Idempotency replay returns the same applied application, no duplicate.
    r2 = _apply(client, job.id, mode="auto", key="on-1")
    assert r2.status_code == 201 and r2.json()["id"] == r.json()["id"]
    assert r2.json()["status"] == "applied"
    assert db.query(Application).filter(Application.user_id == user.id).count() == 1


def test_review_never_auto_submits_and_mismatch_never_submits(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    r = _apply(client, make_job(db).id, mode="review", key="on-review")
    assert r.status_code == 201 and r.json()["status"] == "pending-approval"
    assert r.json()["appliedAt"] is None
    _set_profile(db, user, blocklisted_companies=["Acme Pty Ltd"])
    r = _apply(client, make_job(db).id, mode="auto", key="on-mismatch")
    assert r.status_code == 201 and r.json()["status"] == "pending-approval"
    assert r.json()["appliedAt"] is None


def test_agent_submit_rejected_when_stopped(client, db, user):
    make_master_resume(db, user, approved=True)
    s = set_auto_mode(db, user, cap=10)
    s.auto_stopped = True
    db.commit()
    r = _apply(client, make_job(db).id, mode="auto", key="on-stop")
    assert r.status_code == 403 and r.json()["code"] == "AUTO_STOPPED"
    assert db.query(Application).filter(Application.user_id == user.id).count() == 0


def test_user_submit_still_works(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    app = _apply(client, make_job(db).id, mode="review", key="user-sub-1").json()
    assert app["status"] == "pending-approval"
    r = client.post(f"/api/v1/applications/{app['id']}/submit", headers=HEADERS)
    assert r.status_code == 200 and r.json()["status"] == "applied"
    assert r.json()["appliedAt"] is not None


def test_status_patch_to_applied_goes_through_the_single_submit_gate(client, db, user):
    """PATCH .../status {applied} must not set applied directly: it is
    routed through submit_application, so applied_at is set and the
    submission is audit-logged like a user Submit."""
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    app = _apply(client, make_job(db).id, mode="review", key="patch-sub-1").json()
    assert app["status"] == "pending-approval"
    r = client.patch(f"/api/v1/applications/{app['id']}/status", json={"status": "applied"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "applied"
    assert r.json()["appliedAt"] is not None
    row = db.query(Application).filter(Application.id == app["id"]).first()
    assert row.status == "applied" and row.applied_at is not None
