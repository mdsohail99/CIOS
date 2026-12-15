"""Phase 10.1 tests: 2-pass Automation Rules Engine, Apply Strategy & server-side enforcement."""
from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from _helpers import HEADERS, make_job, make_master_resume, set_auto_mode
from fastapi import HTTPException
from sqlalchemy import delete

from src.core.apply import apply_to_job, submit_application
from src.core.config import settings as app_settings
from src.core.rules_engine import RuleEngine, evaluate_rules, load_user_rules
from src.models.models import Application, AutomationRule
from src.plugins.jobs.services.strategy import compute_apply_strategy


@pytest.fixture(autouse=True)
def _clean_automation_rules(db):
    db.execute(delete(AutomationRule))
    db.commit()
    yield
    db.execute(delete(AutomationRule))
    db.commit()


@pytest.fixture(autouse=True)
def _disable_rate_limits():
    old = app_settings.rate_limit_enabled
    app_settings.rate_limit_enabled = False
    yield
    app_settings.rate_limit_enabled = old


def _register_user(client, email: str) -> dict[str, str]:
    r = client.post(
        "/auth/register",
        json={"email": email, "password": "Password12345", "name": email.split("@")[0]},
    )
    assert r.status_code == 201, r.text
    token = r.json()["accessToken"]
    client.cookies.clear()
    return {"Authorization": f"Bearer {token}"}


def _rule_obj(
    rule_type: str,
    value: str,
    *,
    name: str | None = None,
    enabled: bool = True,
    rule_id: str | None = None,
) -> AutomationRule:
    return AutomationRule(
        id=rule_id or str(uuid.uuid4()),
        user_id="user-1",
        name=name or f"{rule_type}:{value}",
        rule_type=rule_type,
        value=value,
        enabled=enabled,
    )


# --- 1. Pure 2-pass RuleEngine unit tests -----------------------------------


def test_two_pass_rule_evaluation_listing_vs_detail():
    job = SimpleNamespace(
        title="Backend Engineer",
        company="MegaCorp Staffing LLC",
        description="Build distributed services with Go and Kubernetes. Requires unpaid overtime.",
        salary_min=Decimal(100000),
        salary_max=Decimal(120000),
        salary_disclosed=True,
    )
    desc_block = _rule_obj("block_keyword", "unpaid overtime", name="No unpaid overtime")
    req_py = _rule_obj("require_keyword", "python", name="Needs Python")
    disabled_rule = _rule_obj("block_company", "megacorp", name="Disabled block", enabled=False)

    engine = RuleEngine([desc_block, req_py, disabled_rule])

    # Pass 1 (listing): description-only block_keyword and require_keyword do NOT fire yet.
    listing_eval = engine.evaluate_listing(job)
    assert listing_eval.blocked is False
    assert listing_eval.blocked_reasons == []
    assert listing_eval.matched_rule_ids == []

    # Pass 2 (detail): both description block_keyword and missing require_keyword fire.
    detail_eval = engine.evaluate_detail(job)
    assert detail_eval.blocked is True
    assert len(detail_eval.blocked_reasons) == 2
    assert set(detail_eval.matched_rule_ids) == {desc_block.id, req_py.id}


def test_listing_pass_blocks_company_title_keyword_min_salary_and_auto_approves():
    job = SimpleNamespace(
        title="Senior PHP Consultant",
        company="Acme Staffing Inc",
        description="Legacy maintenance.",
        salary_min=Decimal(70000),
        salary_max=Decimal(85000),
        salary_disclosed=True,
    )
    rules = [
        _rule_obj("block_company", "acme staffing", name="Block staffing"),
        _rule_obj("block_keyword", "php", name="No PHP"),
        _rule_obj("min_salary", "100000", name="Floor 100k"),
        _rule_obj("auto_approve_company", "acme", name="Trusted Acme"),
    ]
    res = evaluate_rules(job, rules, pass_stage="listing")
    assert res.blocked is True
    assert res.auto_approved is True
    assert len(res.blocked_reasons) == 3
    assert len(res.matched_rule_ids) == 4


def test_require_keyword_all_must_match():
    job = SimpleNamespace(
        title="Python Engineer",
        company="GoodCo",
        description="FastAPI and PostgreSQL",
        salary_min=None,
        salary_max=None,
        salary_disclosed=False,
    )
    r1 = _rule_obj("require_keyword", "python", name="Req Python")
    r2 = _rule_obj("require_keyword", "rust", name="Req Rust")
    r_sal = _rule_obj("min_salary", "120000", name="Floor 120k")

    res = evaluate_rules(job, [r1, r2, r_sal], pass_stage="detail")
    assert res.blocked is True
    assert res.matched_rule_ids == [r2.id]
    assert "rust" in res.blocked_reasons[0].lower()

    # When both keywords exist, passes cleanly.
    job.description = "FastAPI, PostgreSQL, and Rust"
    ok = evaluate_rules(job, [r1, r2, r_sal], pass_stage="detail")
    assert ok.blocked is False
    assert ok.blocked_reasons == []


# --- 2. Apply Strategy classifier -------------------------------------------


def test_compute_apply_strategy_thresholds_and_overrides():
    # Blocked by rule overrides even a 95 match score.
    blocked_eval = evaluate_rules(
        SimpleNamespace(
            title="Staff Engineer",
            company="EvilCorp",
            description="Great role",
            salary_min=None,
            salary_max=None,
            salary_disclosed=False,
        ),
        [_rule_obj("block_company", "evilcorp", name="Block Evil")],
    )
    s_blocked = compute_apply_strategy(95, blocked_eval)
    assert s_blocked["label"] == "skip"
    assert len(s_blocked["blockedByRules"]) == 1
    assert s_blocked["reason"] == s_blocked["blockedByRules"][0]

    # High scam risk (>= 70) -> skip unless overridden.
    assert compute_apply_strategy(85, scam_score=70)["label"] == "skip"
    assert compute_apply_strategy(85, scam_score=70, scam_override=True)["label"] == "apply-now"

    # No score -> hold.
    assert compute_apply_strategy(None)["label"] == "hold"

    # Auto-approved strong match (>= 62).
    approved_eval = evaluate_rules(
        SimpleNamespace(
            title="Engineer",
            company="Stripe",
            description="",
            salary_min=None,
            salary_max=None,
            salary_disclosed=False,
        ),
        [_rule_obj("auto_approve_company", "stripe", name="Favorite")],
    )
    s_auto = compute_apply_strategy(62, approved_eval)
    assert s_auto["label"] == "apply-now"
    assert "Auto-approved" in s_auto["reason"]

    # Plain strong match, hold band (40-61), skip (< 40).
    assert compute_apply_strategy(62)["label"] == "apply-now"
    assert compute_apply_strategy(61)["label"] == "hold"
    assert compute_apply_strategy(40)["label"] == "hold"
    assert compute_apply_strategy(39)["label"] == "skip"

    # Critical required skill gap holds even a strong match (V2 parity).
    s_gap = compute_apply_strategy(80, missing_skills=["Kubernetes"], evidence_coverage=75.0)
    assert s_gap["label"] == "hold"
    assert s_gap["holdUntil"] is not None
    assert s_gap["upskillActions"][0]["skill"] == "Kubernetes"
    assert s_gap["upskillActions"][0]["urgency"] == "high"


def test_track_t3_alerts_blocked_and_strategy_wiring(db):
    from datetime import UTC, datetime, timedelta

    from src.core.observability.alerts import evaluate_alerts
    from src.plugins.jobs.router import DiscoverJobsIn
    from src.plugins.jobs.services.job_search import skill_gap_and_coverage

    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    res = evaluate_alerts(
        db,
        now=now,
        search_status={
            "bayt": {
                "status": "blocked",
                "last_success_at": (now - timedelta(minutes=45)).isoformat(),
            }
        },
        gmail_connected=False,
        sink={"sink": "none"},
    )
    search_alerts = [a for a in res["alerts"] if a["rule"] == "search_source_failure_30m"]
    assert any(a["status"] == "firing" and a["detail"]["source"] == "bayt" for a in search_alerts)

    # DiscoverJobsIn accepts optional company
    payload = DiscoverJobsIn(query="software engineer", company="Amazon")
    assert payload.company == "Amazon"

    # skill_gap_and_coverage computes real missing skills and coverage %
    job = SimpleNamespace(title="Backend Engineer", description="Python, Docker, Kubernetes")
    missing, coverage = skill_gap_and_coverage(job, ["python", "docker", "kubernetes"], ["python"])
    assert set(missing) == {"docker", "kubernetes"}
    assert coverage == 33.0


# --- 3. Rules CRUD API, validation & cross-user isolation -------------------


def test_rules_crud_validation_and_user_isolation(client, db, user):
    # Invalid min_salary rejected with 422.
    bad = client.post(
        "/api/v1/rules",
        json={"name": "Bad floor", "ruleType": "min_salary", "value": "not-a-number"},
        headers=HEADERS,
    )
    assert bad.status_code == 422
    neg = client.post(
        "/api/v1/rules",
        json={"name": "Negative floor", "ruleType": "min_salary", "value": "-500"},
        headers=HEADERS,
    )
    assert neg.status_code == 422

    # Create valid rule.
    created = client.post(
        "/api/v1/rules",
        json={
            "name": "Block BadCo",
            "ruleType": "block_company",
            "value": "BadCo",
            "enabled": True,
        },
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    rule = created.json()
    assert rule["name"] == "Block BadCo"
    assert rule["ruleType"] == "block_company"
    assert rule["enabled"] is True

    # List returns it.
    listed = client.get("/api/v1/rules", headers=HEADERS)
    assert listed.status_code == 200
    assert [r["id"] for r in listed.json()] == [rule["id"]]

    # Update name/enabled + validate min_salary transition.
    bad_patch = client.patch(
        f"/api/v1/rules/{rule['id']}",
        json={"ruleType": "min_salary"},
        headers=HEADERS,
    )
    assert bad_patch.status_code == 422

    patched = client.patch(
        f"/api/v1/rules/{rule['id']}",
        json={"name": "Block BadCo Updated", "enabled": False},
        headers=HEADERS,
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Block BadCo Updated"
    assert patched.json()["enabled"] is False

    # Cross-user isolation: another user cannot list, update, or delete this rule.
    other_headers = _register_user(client, "rules-other@example.com")
    assert client.get("/api/v1/rules", headers=other_headers).json() == []
    assert (
        client.patch(
            f"/api/v1/rules/{rule['id']}",
            json={"enabled": True},
            headers=other_headers,
        ).status_code
        == 404
    )
    assert client.delete(f"/api/v1/rules/{rule['id']}", headers=other_headers).status_code == 404

    # Owner deletes cleanly.
    deleted = client.delete(f"/api/v1/rules/{rule['id']}", headers=HEADERS)
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": rule["id"]}
    assert client.get("/api/v1/rules", headers=HEADERS).json() == []


# --- 4. Jobs endpoints attach strategy & reflect rules ----------------------


def test_jobs_list_and_detail_attach_strategy(client, db, user):
    make_master_resume(db, user, approved=True)
    j_ok = make_job(db, title="Python Backend Engineer", company="GoodCo")
    j_blocked = make_job(db, title="Python Backend Engineer", company="BlockedCorp")

    r_rule = client.post(
        "/api/v1/rules",
        json={"name": "Block BlockedCorp", "ruleType": "block_company", "value": "BlockedCorp"},
        headers=HEADERS,
    )
    assert r_rule.status_code == 201

    list_resp = client.get("/api/v1/jobs", headers=HEADERS)
    assert list_resp.status_code == 200
    items = {item["id"]: item for item in list_resp.json()["items"]}
    assert items[j_ok.id]["strategy"] is not None
    assert items[j_ok.id]["strategy"]["label"] in ("apply-now", "hold", "skip")
    assert items[j_blocked.id]["strategy"]["label"] == "skip"
    assert items[j_blocked.id]["strategy"]["blockedByRules"]

    detail_resp = client.get(f"/api/v1/jobs/{j_blocked.id}", headers=HEADERS)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["strategy"]["label"] == "skip"
    assert detail_resp.json()["strategy"]["blockedByRules"]


# --- 5. Server-side Auto/Hybrid enforcement (never bypassed) ----------------


def test_server_side_auto_and_hybrid_blocked_by_rule_while_review_allowed(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db, title="Senior Engineer", company="ForbiddenCo")

    r_rule = client.post(
        "/api/v1/rules",
        json={"name": "No ForbiddenCo", "ruleType": "block_company", "value": "ForbiddenCo"},
        headers=HEADERS,
    )
    assert r_rule.status_code == 201

    # Auto and Hybrid are hard-blocked with 403 code="rule_blocked" and create no Application.
    for mode in ("auto", "hybrid"):
        resp = client.post(
            f"/api/v1/jobs/{job.id}/apply",
            json={"mode": mode},
            headers={**HEADERS, "Idempotency-Key": f"rule-block-{mode}"},
        )
        assert resp.status_code == 403, resp.text
        assert resp.json()["code"] == "rule_blocked"
        assert "ForbiddenCo" in resp.json()["message"]
    assert db.query(Application).filter(Application.user_id == user.id).count() == 0

    # Review mode remains available for manual user review.
    rev = client.post(
        f"/api/v1/jobs/{job.id}/apply",
        json={"mode": "review"},
        headers={**HEADERS, "Idempotency-Key": "rule-block-review"},
    )
    assert rev.status_code == 201, rev.text
    assert rev.json()["status"] == "pending-approval"


def test_agent_submit_blocked_if_rule_added_after_prepare(db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db, title="Platform Engineer", company="LateBlockedCo")

    # Prepare succeeds before the rule exists.
    app = apply_to_job(
        db,
        user=user,
        job=job,
        mode="auto",
        resume_id=None,
        cover_letter_id=None,
        idempotency_key="late-rule-1",
    )
    assert app.status == "ready-to-submit"

    # Rule added before agent submission blocks submit_application(submitted_by="agent").
    db.add(
        AutomationRule(
            id=str(uuid.uuid4()),
            user_id=user.id,
            name="Block LateBlockedCo",
            rule_type="block_company",
            value="LateBlockedCo",
            enabled=True,
        )
    )
    db.commit()
    assert len(load_user_rules(db, user.id)) == 1

    with pytest.raises(HTTPException) as exc:
        submit_application(
            db,
            user=user,
            application=app,
            submitted_by="agent",
            submission_receipt={"confirmed": True, "verified": True},
        )
    assert exc.value.status_code == 403
    assert "LateBlockedCo" in str(exc.value.detail)


def test_min_salary_rule_annualizes_pay_periods_and_converts_fx():
    rule_100k = _rule_obj("min_salary", "100000", name="Floor 100k")

    # $80/hour * 40 * 52 = $166,400/year >= 100,000 -> passes.
    hourly_ok = SimpleNamespace(
        title="Contract Backend Engineer",
        company="GoodCo",
        description="Python",
        salary_min=Decimal(70),
        salary_max=Decimal(80),
        pay_period="hour",
        salary_currency="USD",
        salary_disclosed=True,
    )
    res_hourly_ok = evaluate_rules(hourly_ok, [rule_100k], user_currency="USD")
    assert res_hourly_ok.blocked is False

    # $40/hour * 40 * 52 = $83,200/year < 100,000 -> blocked.
    hourly_low = SimpleNamespace(
        title="Junior Contractor",
        company="LowCo",
        description="Python",
        salary_min=Decimal(35),
        salary_max=Decimal(40),
        pay_period="hourly",
        salary_currency="USD",
        salary_disclosed=True,
    )
    res_hourly_low = evaluate_rules(hourly_low, [rule_100k], user_currency="USD")
    assert res_hourly_low.blocked is True

    # Daily ($450/day * 260 = $117,000), weekly ($2000/wk * 52 = $104,000), monthly ($9000/mo * 12 = $108,000) pass.
    for amount, period in ((450, "day"), (2000, "week"), (9000, "month")):
        j = SimpleNamespace(
            title="Engineer",
            company="GoodCo",
            description="",
            salary_min=None,
            salary_max=Decimal(amount),
            pay_period=period,
            salary_currency="USD",
            salary_disclosed=True,
        )
        assert evaluate_rules(j, [rule_100k], user_currency="USD").blocked is False

    # FX conversion: 120,000 AUD with 1 USD = 1.5 AUD -> 80,000 USD < 100,000 USD -> blocked.
    aud_job = SimpleNamespace(
        title="Sydney Engineer",
        company="AusCo",
        description="",
        salary_min=Decimal(100000),
        salary_max=Decimal(120000),
        pay_period="year",
        salary_currency="AUD",
        salary_disclosed=True,
    )
    res_fx = evaluate_rules(
        aud_job,
        [rule_100k],
        user_currency="USD",
        fx_rates={"USD": 1.0, "AUD": 1.5},
    )
    assert res_fx.blocked is True


def test_browser_agent_complete_ready_step_blocks_submit_on_rule_stop_or_trash(
    db, user, monkeypatch
):
    from datetime import UTC, datetime

    from src.models.models import Settings
    from src.plugins.agent.services import browser_agent as ba_mod
    from src.plugins.agent.services.browser_agent import BrowserMission, BrowserSubAgent

    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db, title="Staff Engineer", company="GuardCo")
    app = apply_to_job(
        db,
        user=user,
        job=job,
        mode="auto",
        resume_id=None,
        cover_letter_id=None,
        idempotency_key="pre-submit-guard-1",
    )
    assert app.status == "ready-to-submit"

    submit_calls: list[str] = []

    class _FakeVerify:
        def validated_submit(self, session, *, before_snapshot=None):
            submit_calls.append("called")
            return {"confirmed": True, "verified": True}

        def confirmed_receipt(self, receipt):
            return True

    monkeypatch.setattr(ba_mod, "_load_submission_verify", lambda: _FakeVerify())

    class _FakeSession:
        def __init__(self) -> None:
            self.waiting_reasons: list[str] = []
            self.status = "filling-form"

        def mark_waiting_for_user(self, reason: str) -> None:
            self.waiting_reasons.append(reason)
            self.status = "waiting-for-user"

        def mark_ready_to_submit(self) -> None:
            self.status = "ready-to-submit"

        def to_dict(self) -> dict:
            return {"currentUrl": "https://example.com/apply"}

    mission = BrowserMission(
        job_url="https://example.com/apply",
        mode="auto",
        job_id=job.id,
        application_id=app.id,
        company=job.company,
        role=job.title,
    )
    agent = BrowserSubAgent()

    def _invoke(sess):
        return agent._complete_ready_step(
            db,
            user,
            sess,
            mission,
            SimpleNamespace(),
            cur_url="https://example.com/apply",
            ats_family="generic",
            steps_run=1,
            fields_filled=2,
            fields_preserved=0,
            needs_human=[],
            review_summary="done",
        )

    # 1. Blocking automation rule added after prepare -> validated_submit NEVER called.
    rule = AutomationRule(
        id=str(uuid.uuid4()),
        user_id=user.id,
        name="Block GuardCo",
        rule_type="block_company",
        value="GuardCo",
        enabled=True,
    )
    db.add(rule)
    db.commit()
    s1 = _FakeSession()
    res1 = _invoke(s1)
    assert res1.status == "waiting-for-user"
    assert submit_calls == []
    assert any("GuardCo" in r for r in s1.waiting_reasons)
    db.delete(rule)
    db.commit()

    # 2. auto_stopped enabled -> validated_submit NEVER called.
    settings = db.query(Settings).filter(Settings.user_id == user.id).first()
    settings.auto_stopped = True
    db.commit()
    s2 = _FakeSession()
    res2 = _invoke(s2)
    assert res2.status == "waiting-for-user"
    assert submit_calls == []
    assert any("stopped" in r.lower() for r in s2.waiting_reasons)
    settings.auto_stopped = False
    db.commit()

    # 3. Application soft-deleted (deleted_at set) -> validated_submit NEVER called.
    app.deleted_at = datetime.now(UTC)
    db.commit()
    s3 = _FakeSession()
    res3 = _invoke(s3)
    assert res3.status == "waiting-for-user"
    assert submit_calls == []
    assert any("trash" in r.lower() for r in s3.waiting_reasons)


def test_batch_preflight_and_runner_handle_rule_blocked_job_without_wedging(
    db, user, monkeypatch
):
    from src.plugins.applications.services import batch_service

    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    j_blocked = make_job(db, title="Backend Engineer", company="NoApplyCorp")
    j_ok = make_job(db, title="Backend Engineer", company="GoodApplyCorp")

    db.add(
        AutomationRule(
            id=str(uuid.uuid4()),
            user_id=user.id,
            name="Block NoApplyCorp",
            rule_type="block_company",
            value="NoApplyCorp",
            enabled=True,
        )
    )
    db.commit()

    # Preflight must flag the rule-blocked job while keeping the eligible job ok.
    pf = batch_service.preflight(db, user=user, mode="auto", job_ids=[j_blocked.id, j_ok.id])
    assert pf["blocked"] == 1
    assert pf["eligible"] == 1
    by_key = {c["key"]: c for c in pf["checks"]}
    assert by_key[f"job:{j_blocked.id}"]["ok"] is False
    assert "NoApplyCorp" in (by_key[f"job:{j_blocked.id}"]["detail"] or "")
    assert by_key[f"job:{j_ok.id}"]["ok"] is True

    # Running a batch containing both jobs marks the blocked job failed and still processes j_ok.
    monkeypatch.setattr(batch_service, "_submit_with_browser", lambda *_a, **_kw: None)
    batch = batch_service.create_batch(
        db,
        user=user,
        mode="auto",
        job_ids=[j_blocked.id, j_ok.id],
        consent_confirmed=True,
    )
    batch_service._run_batch(db, batch_id=batch.id, user_id=user.id)
    db.refresh(batch)
    assert batch.status == "completed"
    assert batch.failed == 1
    assert batch.ready_to_submit == 1
    serialized = batch_service.serialize_batch(batch, include_items=True)
    items_by_job = {it["jobId"]: it for it in serialized["items"]}
    assert items_by_job[j_blocked.id]["status"] == "failed"
    assert "blocked by automation rule" in (items_by_job[j_blocked.id].get("detail") or "").lower()
    assert items_by_job[j_ok.id]["status"] == "ready-to-submit"


def test_min_salary_rule_handles_non_finite_hours_overflow_and_missing_job_currency():
    rule_100k = _rule_obj("min_salary", "100000", name="Floor 100k")
    hourly_job = SimpleNamespace(
        title="Engineer",
        company="GoodCo",
        description="",
        salary_min=None,
        salary_max=Decimal(40),
        pay_period="hour",
        salary_currency="USD",
        salary_disclosed=True,
    )
    # inf / nan / <=0 hours_per_week safely fall back to 40h/week (40 * 40 * 52 = 83,200 < 100k).
    for bad_hpw in (float("inf"), float("nan"), -5, 0):
        assert evaluate_rules(hourly_job, [rule_100k], user_currency="USD", hours_per_week=bad_hpw).blocked is True

    # Annualization overflow to inf -> ignored cleanly instead of leaking inf.
    overflow_job = SimpleNamespace(
        title="Engineer",
        company="GoodCo",
        description="",
        salary_min=None,
        salary_max=1e308,
        pay_period="hour",
        salary_currency="USD",
        salary_disclosed=True,
    )
    assert evaluate_rules(overflow_job, [rule_100k], user_currency="USD").blocked is False

    # Missing job_currency when user_currency is set skips raw comparison; when user_currency is None, raw applies.
    no_ccy_low = SimpleNamespace(
        title="Engineer",
        company="GoodCo",
        description="",
        salary_min=None,
        salary_max=Decimal(50000),
        pay_period="year",
        salary_currency=None,
        salary_disclosed=True,
    )
    assert evaluate_rules(no_ccy_low, [rule_100k], user_currency="USD").blocked is False
    assert evaluate_rules(no_ccy_low, [rule_100k], user_currency=None).blocked is True


def test_trashed_application_guard_on_browser_resume_and_outcome(db, user, monkeypatch):
    from datetime import UTC, datetime

    from fastapi import HTTPException

    from src.core.apply import record_browser_outcome
    from src.plugins.agent import browser_store
    from src.plugins.agent.runner import AgentToolContext, continue_browser_fill
    from src.plugins.agent.services import browser_agent as ba_mod

    job = make_job(db, title="Backend Engineer", company="TrashGuardCo")
    app = Application(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        status="waiting-for-user",
        mode="auto",
        deleted_at=datetime.now(UTC),
    )
    db.add(app)
    db.commit()

    # 1. record_browser_outcome refuses trashed application with 409.
    with pytest.raises(HTTPException) as exc_info:
        record_browser_outcome(db, user=user, application=app, outcome="ready-to-submit")
    assert exc_info.value.status_code == 409

    # 2. continue_browser_fill & delegate_browser_task_tool clear verified application_id for trashed apps.
    seen_missions: list[object] = []

    class _FakeSubAgent:
        def run_mission(self, _db, _user, _session, mission):
            seen_missions.append(mission)
            return ba_mod.BrowserMissionResult(status="paused", summary="paused")

    monkeypatch.setattr("src.plugins.agent.runner.BrowserSubAgent", _FakeSubAgent)
    monkeypatch.setattr(ba_mod, "BrowserSubAgent", _FakeSubAgent, raising=False)

    class _FakeLiveSession:
        user_id = user.id
        run_id = "run-trashed-app-1"
        job_id = job.id
        job_title = job.title
        application_id = app.id
        current_url = job.url
        live = True
        status = "running"

        class _FakePage:
            def evaluate(self, *_a, **_kw):
                return {}

        _page = _FakePage()

        def _run_on_browser_thread(self, fn):
            return fn(self._page)

    sess = _FakeLiveSession()
    browser_store.register(sess)
    try:
        continue_browser_fill(db, user, sess, job=job)
        ctx = AgentToolContext(db, user)
        ctx.delegate_browser_task_tool({"browser_run_id": sess.run_id, "job_id": job.id}, {})
    finally:
        browser_store.remove(sess.run_id)

    assert len(seen_missions) == 2
    assert all(m.application_id is None for m in seen_missions)
    assert all(m.mode == "review" for m in seen_missions)
