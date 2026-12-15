"""Section 4.2: CRM contacts, rejection learning, career advisor, funnel.

Every test here pins a rule from the plan that a reviewer will probe:
contacts are caller-scoped, a rejection suggestion never touches the
Profile until ``accept`` is called, the career advisor never invents a
score, and the funnel is cumulative over SENT applications only.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from _helpers import HEADERS, TestingSession, make_job, make_master_resume

from src.core.profiles import get_or_create_active_profile
from src.models.models import (
    Application,
    ApplicationBatch,
    FollowUp,
    MarketSkill,
    NetworkingContact,
    RejectionLearningEvent,
    Skill,
)
from src.plugins.applications.services.follow_up import (
    llm_follow_up_draft,
    overdue_follow_ups,
)

# --- contacts ---------------------------------------------------------------


def test_contacts_crud_is_scoped_to_the_caller(client, user, db):
    created = client.post("/api/v1/contacts", headers=HEADERS, json={
        "name": "Dana Recruiter", "role": "Talent Partner", "company": "Acme",
        "linkedinUrl": "https://www.linkedin.com/in/dana",
        "email": "dana@acme.example", "tags": ["recruiter"],
    })
    assert created.status_code == 201, created.text
    contact_id = created.json()["id"]
    assert created.json()["outreachStatus"] == "not-contacted"

    listed = client.get("/api/v1/contacts", headers=HEADERS)
    assert listed.status_code == 200
    assert [c["id"] for c in listed.json()] == [contact_id]

    patched = client.patch(f"/api/v1/contacts/{contact_id}", headers=HEADERS,
                           json={"outreachStatus": "replied"})
    assert patched.status_code == 200, patched.text
    # A PATCH that omits a field must not blank it.
    assert patched.json()["outreachStatus"] == "replied"
    assert patched.json()["company"] == "Acme"

    assert client.delete(f"/api/v1/contacts/{contact_id}", headers=HEADERS).status_code == 204
    assert client.get("/api/v1/contacts", headers=HEADERS).json() == []


def test_a_contact_can_link_only_to_the_callers_own_application(client, user, db):
    job = make_job(db)
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id, status="applied")
    db.add(app)
    db.commit()

    ok = client.post("/api/v1/contacts", headers=HEADERS,
                     json={"name": "Linked", "applicationId": app.id})
    assert ok.status_code == 201, ok.text
    assert ok.json()["applicationId"] == app.id

    missing = client.post("/api/v1/contacts", headers=HEADERS,
                          json={"name": "Dangling", "applicationId": str(uuid.uuid4())})
    assert missing.status_code == 404


def test_an_unknown_outreach_status_is_rejected(client, user, db):
    bad = client.post("/api/v1/contacts", headers=HEADERS,
                      json={"name": "Bad Status", "outreachStatus": "ghosted"})
    assert bad.status_code == 422


def test_another_users_contact_is_invisible(client, user, db):
    from src.models.models import User

    other = User(id=str(uuid.uuid4()), email="other@example.com", name="Other")
    db.add(other)
    db.commit()
    foreign = NetworkingContact(id=str(uuid.uuid4()), user_id=other.id, name="Not Yours")
    db.add(foreign)
    db.commit()

    assert client.get("/api/v1/contacts", headers=HEADERS).json() == []
    assert client.patch(f"/api/v1/contacts/{foreign.id}", headers=HEADERS,
                        json={"outreachStatus": "sent"}).status_code == 404
    assert client.delete(f"/api/v1/contacts/{foreign.id}", headers=HEADERS).status_code == 404


# --- rejection learning -----------------------------------------------------


def _seed_event(db, user, *, rule=None, status="pending"):
    event = RejectionLearningEvent(
        id=str(uuid.uuid4()), user_id=user.id, reason_category="salary",
        evidence="The posting listed 60k against your 120k floor.",
        suggested_rule=rule if rule is not None else {"salary_min": 60000},
        status=status)
    db.add(event)
    db.commit()
    return event


def _profile_snapshot(profile):
    return {c: getattr(profile, c) for c in
            ("salary_min", "min_match", "remote_preference", "blocklisted_companies",
             "blocklisted_keywords", "location", "job_types", "industries", "roles")}


def test_creating_a_rejection_event_never_touches_the_profile(client, user, db):
    profile = get_or_create_active_profile(db, user.id)
    before = _profile_snapshot(profile)

    _seed_event(db, user, rule={"salary_min": 60000, "blocklisted_companies": ["Acme"]})
    _seed_event(db, user, rule={"remote_preference": "remote"})
    _seed_event(db, user, rule={"blocklisted_keywords": ["unpaid"]})

    listed = client.get("/api/v1/applications/rejection-learning", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 3
    assert all(row["status"] == "pending" for row in listed.json())

    db.refresh(profile)
    assert _profile_snapshot(profile) == before


def test_accept_applies_the_rule_and_is_audited(client, user, db):
    profile = get_or_create_active_profile(db, user.id)
    event = _seed_event(db, user, rule={"salary_min": 60000,
                                        "blocklisted_companies": ["Acme"],
                                        "not_a_real_column": "ignored"})

    accepted = client.post(f"/api/v1/applications/rejection-learning/{event.id}/accept",
                           headers=HEADERS)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"

    db.refresh(profile)
    assert float(profile.salary_min) == 60000.0
    assert "Acme" in list(profile.blocklisted_companies)
    # An unknown key is ignored, never raised on.
    assert not hasattr(profile, "not_a_real_column")

    from src.models.models import AuditLog

    actions = [row.action for row in db.query(AuditLog).all()]
    assert "application.rejection_rule_accepted" in actions


def test_dismiss_never_touches_the_profile(client, user, db):
    profile = get_or_create_active_profile(db, user.id)
    before = _profile_snapshot(profile)
    event = _seed_event(db, user, rule={"salary_min": 60000})

    dismissed = client.post(f"/api/v1/applications/rejection-learning/{event.id}/dismiss",
                            headers=HEADERS)
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json()["status"] == "dismissed"

    db.refresh(profile)
    assert _profile_snapshot(profile) == before


def test_a_second_decision_is_a_conflict(client, user, db):
    event = _seed_event(db, user)
    assert client.post(f"/api/v1/applications/rejection-learning/{event.id}/accept",
                       headers=HEADERS).status_code == 200
    assert client.post(f"/api/v1/applications/rejection-learning/{event.id}/accept",
                       headers=HEADERS).status_code == 409
    assert client.post(f"/api/v1/applications/rejection-learning/{event.id}/dismiss",
                       headers=HEADERS).status_code == 409


def test_another_users_event_is_a_404(client, user, db):
    from src.models.models import User

    other = User(id=str(uuid.uuid4()), email="other2@example.com", name="Other")
    db.add(other)
    db.commit()
    foreign = _seed_event(db, other)

    assert client.get("/api/v1/applications/rejection-learning", headers=HEADERS).json() == []
    assert client.post(f"/api/v1/applications/rejection-learning/{foreign.id}/accept",
                       headers=HEADERS).status_code == 404


def test_listing_puts_pending_first(client, user, db):
    dismissed = _seed_event(db, user, status="dismissed")
    pending = _seed_event(db, user)
    accepted = _seed_event(db, user, status="accepted")

    rows = client.get("/api/v1/applications/rejection-learning", headers=HEADERS).json()
    assert [r["id"] for r in rows] == [pending.id, accepted.id, dismissed.id]


# --- career advisor ---------------------------------------------------------


def _seed_market(db, names_and_scores):
    for name, score in names_and_scores:
        skill = Skill(id=str(uuid.uuid4()), name=name)
        db.add(skill)
        db.flush()
        db.add(MarketSkill(id=str(uuid.uuid4()), skill_id=skill.id, location="Perth",
                           demand_score=score, postings_count=score))
    db.commit()


def test_readiness_is_the_share_of_demanded_skills_matched(client, user, db):
    make_master_resume(db, user)  # python, react, sql
    _seed_market(db, [("python", 90), ("react", 80), ("kubernetes", 70), ("go", 30)])

    out = client.get("/api/v1/skills/career-advisor", headers=HEADERS)
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["matched"] == ["python", "react"]
    assert body["missing"] == ["go", "kubernetes"]
    assert body["coverage"] == pytest.approx(0.5)
    assert body["readinessScore"] == 50
    assert body["roadmap"][0]["skill"] == "kubernetes"  # highest demand first
    assert body["roadmap"][0]["priority"] == "high"
    assert body["roadmap"][0]["demandScore"] == 70.0


def test_the_roadmap_is_ordered_by_demand_then_lift(client, user, db):
    make_master_resume(db, user)
    _seed_market(db, [("python", 90), ("kubernetes", 55), ("go", 55), ("rust", 20)])

    roadmap = client.get("/api/v1/skills/career-advisor", headers=HEADERS).json()["roadmap"]
    scores = [step["demandScore"] for step in roadmap]
    assert scores == sorted(scores, reverse=True)
    assert [s["priority"] for s in roadmap] == ["medium", "medium", "low"]


def test_no_market_data_scores_zero_and_says_so(client, user, db):
    make_master_resume(db, user)

    body = client.get("/api/v1/skills/career-advisor", headers=HEADERS).json()
    assert body["readinessScore"] == 0
    assert body["coverage"] == 0.0
    assert body["roadmap"] == []
    assert "No market skill data" in body["summary"]


# --- dashboard funnel -------------------------------------------------------


def _sent_app(db, user, job, status, *, days_ago=0):
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id, status=status,
                      applied_at=datetime.now(UTC) - timedelta(days=days_ago))
    db.add(app)
    db.commit()
    return app


def test_the_funnel_counts_only_sent_applications_and_is_cumulative(client, user, db):
    adzuna = make_job(db, source="adzuna", external_id="a1")
    seek = make_job(db, source="seek", external_id="s1")

    _sent_app(db, user, adzuna, "applied")
    _sent_app(db, user, seek, "shortlisted")
    _sent_app(db, user, make_job(db, source="seek", external_id="s2"), "interview")
    _sent_app(db, user, make_job(db, source="adzuna", external_id="a2"), "offer")
    # Unsent: prepared only, must never appear in the funnel.
    db.add(Application(id=str(uuid.uuid4()), user_id=user.id,
                       job_id=make_job(db, external_id="a3").id, status="draft"))
    db.commit()

    body = client.get("/api/v1/dashboard/funnel", headers=HEADERS).json()
    stages = {row["stage"]: row for row in body["funnel"]}
    assert [row["stage"] for row in body["funnel"]] == ["Applied", "Shortlisted",
                                                       "Interview", "Offer"]
    assert stages["Applied"]["count"] == 4
    assert stages["Shortlisted"]["count"] == 3
    assert stages["Interview"]["count"] == 2
    assert stages["Offer"]["count"] == 1
    assert stages["Applied"]["rate"] == 100.0
    assert stages["Offer"]["rate"] == 25.0
    counts = [row["count"] for row in body["funnel"]]
    assert counts == sorted(counts, reverse=True)


def test_source_effectiveness_is_per_source(client, user, db):
    _sent_app(db, user, make_job(db, source="adzuna", external_id="x1"), "applied")
    _sent_app(db, user, make_job(db, source="adzuna", external_id="x2"), "interview")
    _sent_app(db, user, make_job(db, source="seek", external_id="x3"), "rejected")

    sources = client.get("/api/v1/dashboard/funnel", headers=HEADERS).json()["sources"]
    assert [s["source"] for s in sources] == ["adzuna", "seek"]  # applied desc
    adzuna = sources[0]
    # "applied" is sent-but-silent: it counts as applied, never as a response.
    assert (adzuna["applied"], adzuna["responded"], adzuna["interviews"]) == (2, 1, 1)
    assert adzuna["responseRate"] == 50.0
    assert sources[1]["responded"] == 1  # a rejection is still a response


def test_source_effectiveness_does_not_count_silence_as_a_reply(client, user, db):
    """"no-response" means nobody replied: counting it would report a
    silent source as a 100% response rate."""
    _sent_app(db, user, make_job(db, source="seek", external_id="n1"), "rejected")
    for i in range(3):
        _sent_app(db, user, make_job(db, source="seek", external_id=f"n{i + 2}"), "no-response")

    seek = client.get("/api/v1/dashboard/funnel", headers=HEADERS).json()["sources"][0]
    assert (seek["applied"], seek["responded"], seek["interviews"]) == (4, 1, 0)
    assert seek["responseRate"] == 25.0


def test_active_batch_is_the_newest_non_terminal_one(client, user, db):
    assert client.get("/api/v1/dashboard/funnel", headers=HEADERS).json()["activeBatch"] is None

    db.add(ApplicationBatch(id=str(uuid.uuid4()), user_id=user.id, mode="review",
                            status="completed", max_items=5, total=5, completed=5))
    running = ApplicationBatch(id=str(uuid.uuid4()), user_id=user.id, mode="auto",
                               status="running", max_items=3, total=3, completed=1)
    db.add(running)
    db.commit()

    active = client.get("/api/v1/dashboard/funnel", headers=HEADERS).json()["activeBatch"]
    assert active["id"] == running.id
    assert active["status"] == "running"
    assert active["counts"]["completed"] == 1


# --- follow-up drafting -----------------------------------------------------


def test_overdue_only_covers_sent_apps_past_the_window_with_no_chase():
    now = datetime(2026, 1, 20, tzinfo=UTC)

    class _App:
        def __init__(self, app_id, status, days_ago):
            self.id = app_id
            self.status = status
            self.applied_at = now - timedelta(days=days_ago)

    old = _App("old", "applied", 10)
    fresh = _App("fresh", "applied", 2)
    chased = _App("chased", "applied", 12)
    rejected = _App("rejected", "rejected", 30)

    overdue = overdue_follow_ups([old, fresh, chased, rejected], followed_up_ids={"chased"},
                                 now=now)
    assert [a.id for a in overdue] == ["old"]


def test_llm_draft_falls_back_to_the_template():
    subject, body, source = llm_follow_up_draft("Engineer", "Acme", "Sam")
    assert source == "template"
    assert "Engineer" in subject and "Sam" in body

    def _boom(*_args):
        raise RuntimeError("provider down")

    assert llm_follow_up_draft("Engineer", "Acme", "Sam", drafter=_boom)[2] == "template"

    def _good(*_args):
        return "Custom subject", "Custom body"

    assert llm_follow_up_draft("Engineer", "Acme", "Sam", drafter=_good) == (
        "Custom subject", "Custom body", "llm")


def test_the_overdue_route_lists_only_unchased_sent_applications(client, user, db):
    job = make_job(db)
    old = _sent_app(db, user, job, "applied", days_ago=10)
    _sent_app(db, user, make_job(db, external_id="fresh"), "applied", days_ago=1)

    rows = client.get("/api/v1/applications/follow-ups/overdue", headers=HEADERS)
    assert rows.status_code == 200, rows.text
    assert [r["id"] for r in rows.json()] == [old.id]

    db.add(FollowUp(id=str(uuid.uuid4()), user_id=user.id, application_id=old.id,
                    subject="s", body="b", status="sent", sent_at=datetime.now(UTC)))
    db.commit()
    assert client.get("/api/v1/applications/follow-ups/overdue", headers=HEADERS).json() == []


# --- assistant SSE ----------------------------------------------------------


def test_the_stream_is_eventsource_and_ends_with_done(client, user, db, monkeypatch):
    import sys

    # The package __init__ rebinds `router` to the APIRouter, so reach the
    # module through sys.modules to patch its internals.
    agent_router = sys.modules["src.plugins.agent.router"]

    monkeypatch.setattr(agent_router, "_stream_db_session", TestingSession)
    response = client.post("/api/v1/agent/chat/stream", headers=HEADERS,
                           json={"message": "help"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")

    body = response.text
    assert "event: token" in body
    assert "event: done" in body
    # The offline fallback is honest about not using an LLM.
    assert '"llmStatus": "not_used"' in body


def test_the_stream_opens_with_a_started_frame(client, user, db, monkeypatch):
    """The turn is buffered, so the client sees no bytes until it finishes.
    Without a handshake frame its "stream never opened" fallback re-runs the
    turn — doubling writes, audit rows and LLM spend."""
    import sys

    agent_router = sys.modules["src.plugins.agent.router"]
    monkeypatch.setattr(agent_router, "_stream_db_session", TestingSession)

    response = client.post("/api/v1/agent/chat/stream", headers=HEADERS,
                           json={"message": "help"})
    assert response.status_code == 200, response.text
    body = response.text
    assert body.startswith("event: started"), body[:80]
    # The handshake precedes every other frame.
    assert body.index("event: started") < body.index("event: token")


def test_the_streamed_text_matches_the_non_streaming_reply(client, user, db, monkeypatch):
    import sys

    # The package __init__ rebinds `router` to the APIRouter, so reach the
    # module through sys.modules to patch its internals.
    agent_router = sys.modules["src.plugins.agent.router"]

    monkeypatch.setattr(agent_router, "_stream_db_session", TestingSession)
    streamed = client.post("/api/v1/agent/chat/stream", headers=HEADERS,
                           json={"message": "help"}).text
    tokens = []
    for block in streamed.split("\n\n"):
        if block.startswith("event: token"):
            payload = block.split("data: ", 1)[1]
            tokens.append(__import__("json").loads(payload)["text"])
    streamed_reply = "".join(tokens).strip()

    plain = client.post("/api/v1/agent/chat", headers=HEADERS,
                        json={"message": "help"}).json()["reply"]
    assert streamed_reply == plain.strip()


def test_a_secret_never_appears_in_a_streamed_frame(client, user, db, monkeypatch):
    secret = "sk-live-abcdef0123456789abcdef"
    import sys

    # The package __init__ rebinds `router` to the APIRouter, so reach the
    # module through sys.modules to patch its internals.
    agent_router = sys.modules["src.plugins.agent.router"]

    monkeypatch.setattr(agent_router, "_stream_db_session", TestingSession)
    # The route holds its own reference to run_agent_chat, so patch there.
    monkeypatch.setattr(agent_router, "run_agent_chat",
                        lambda *a, **k: {"run_id": "r1", "status": "succeeded",
                                         "intent": "chat", "reply": f"your key is {secret}",
                                         "steps": [], "cards": [], "llm_status": "used"})
    body = client.post("/api/v1/agent/chat/stream", headers=HEADERS,
                       json={"message": "help"}).text
    assert secret not in body


def test_offer_crud_single_detail_and_fx_normalized_comparison(client, user, db, monkeypatch):
    import sys

    from src.core.fx import FxRates

    app_router = sys.modules["src.plugins.applications.router"]

    monkeypatch.setattr(
        app_router,
        "get_rates",
        lambda base: FxRates(
            base=base,
            rates={"USD": 1.0, "AUD": 1.54} if base == "USD" else {"USD": 0.65, "AUD": 1.0},
            as_of="2026-12-08",
            source="test",
            fetched_at=0.0,
        ),
    )

    j1 = make_job(db, title="Staff Eng US", salary_currency="USD", salary_min=140_000, salary_max=160_000)
    j2 = make_job(db, title="Staff Eng AU", salary_currency="AUD", salary_min=170_000, salary_max=190_000)

    a1 = client.post(
        f"/api/v1/jobs/{j1.id}/apply",
        json={"mode": "review"},
        headers={**HEADERS, "Idempotency-Key": "b06-offer-1"},
    ).json()
    a2 = client.post(
        f"/api/v1/jobs/{j2.id}/apply",
        json={"mode": "review"},
        headers={**HEADERS, "Idempotency-Key": "b06-offer-2"},
    ).json()

    assert client.post(f"/api/v1/applications/{a1['id']}/submit", headers=HEADERS).status_code == 200
    assert client.post(f"/api/v1/applications/{a2['id']}/submit", headers=HEADERS).status_code == 200
    assert client.patch(
        f"/api/v1/applications/{a1['id']}/status", json={"status": "offer"}, headers=HEADERS
    ).status_code == 200
    assert client.patch(
        f"/api/v1/applications/{a2['id']}/status", json={"status": "offer"}, headers=HEADERS
    ).status_code == 200

    # Single-application offer detail (used by /applications/:id without 422!)
    r_single = client.get(f"/api/v1/applications/{a1['id']}/offer", headers=HEADERS)
    assert r_single.status_code == 200, r_single.text
    assert r_single.json()["salary"]["max"] == 160_000

    # Upsert offer terms
    r_put = client.put(
        f"/api/v1/applications/{a1['id']}/offer",
        json={"currency": "USD", "min": 150_000, "max": 160_000, "leaveDays": 25, "remote": True, "growthNotes": "Equity"},
        headers=HEADERS,
    )
    assert r_put.status_code == 200
    assert r_put.json()["leaveDays"] == 25

    # Compare by Application.id (160k USD = ~246k AUD > 190k AUD -> USD offer ranks #1!)
    r_cmp = client.get(
        "/api/v1/offers/compare",
        params={"offerIds": f"{a2['id']},{a1['id']}"},
        headers=HEADERS,
    )
    assert r_cmp.status_code == 200, r_cmp.text
    offers = r_cmp.json()["offers"]
    assert len(offers) == 2
    assert offers[0]["applicationId"] == a1["id"]
    assert offers[1]["applicationId"] == a2["id"]


def test_accepting_rejection_learning_rule_syncs_active_profile_to_settings(client, user, db):
    from src.core.profiles import get_or_create_active_profile
    from src.models.models import RejectionLearningEvent, Settings

    prof = get_or_create_active_profile(db, user.id)
    ev = RejectionLearningEvent(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=prof.id,
        reason_category="salary",
        evidence="Salary below target",
        suggested_rule={"salary_min": 145_000},
        status="pending",
    )
    db.add(ev)
    db.commit()

    r = client.post(f"/api/v1/applications/rejection-learning/{ev.id}/accept", headers=HEADERS)
    assert r.status_code == 200, r.text
    db.expire_all()
    s = db.query(Settings).filter(Settings.user_id == user.id).one()
    assert float(s.salary_min) == 145_000.0


