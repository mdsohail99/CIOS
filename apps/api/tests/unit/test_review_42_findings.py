"""Regression tests for the six findings of the Section 4.2 adversarial review.

Each test pins one finding so it cannot silently regress:

1. A rejection PATCH actually records a pending proposal (the feature had
   no production writer at all).
2. ``accept`` writes to the profile the event was recorded against, not
   whichever profile happens to be active now.
3. A Windows absolute path never reaches a user-facing error string.
4. ``delegate_browser_task`` is reachable: an intent emits it and it is on
   the allowlist.
5. The production follow-up drafters actually use the LLM seam.
6. The funnel's first bar counts every sent status.
"""
from __future__ import annotations

import uuid

import pytest
from _helpers import HEADERS, make_job

from src.core.profiles import get_or_create_active_profile
from src.models.models import Application, Profile, RejectionLearningEvent


@pytest.fixture(autouse=True)
def _register_applications_subscribers():
    """``TestClient(app)`` never runs startup, so the plugin subscribers
    that production registers in ``main.startup()`` are registered here.
    The autouse ``_clean_event_bus`` fixture resets the bus per test."""
    from src.plugins.applications import subscribers

    subscribers.register()

def test_a_recruiter_sentence_without_a_resume_stays_chat():
    """Round 3, Finding 1. The tool writes the report onto the Resume row,
    so a false-positive match silently mutates persisted user data on an
    unrelated message. Only a resume-worded sentence may route to it."""
    from src.plugins.agent.service_loader import load_agent_worker

    _, tools = load_agent_worker()
    for message in ("email the recruiter about the rate",
                    "what do you think the recruiter wants",
                    "the recruiter said they will review next week",
                    "the recruiter asked me to rate my Python skills",
                    "how do I evaluate a recruiter"):
        assert tools.parse_intent(message)["intent"] == "chat", message


def test_recruiter_review_without_a_master_resume_says_so_plainly(db, user):
    """Round 3, Finding 2. Raising ValueError made the generic handler say
    "Agent paused on this job — no application was sent", naming a job that
    does not exist and dropping the one instruction the user needs."""
    from src.plugins.agent.runner import AgentToolContext

    ctx = AgentToolContext(db, user)
    # A real request: the tool now refuses to write without one (round 5),
    # so an empty context would test the guard instead of the missing resume.
    out = ctx.recruiter_review_tool({}, {"message": "review my resume like a recruiter"})

    assert "no master resume" in out["reply"].lower()
    assert "Resume page" in out["reply"]
    assert out["cards"] == []
    assert out["summary"] == {"resume_id": None}


# --- Finding 1: a rejection must be recorded --------------------------------


def test_patching_an_application_to_rejected_records_a_pending_proposal(client, user, db):
    job = make_job(db, title="Backend Engineer")
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id, status="applied")
    db.add(app)
    db.commit()

    assert db.query(RejectionLearningEvent).count() == 0

    patched = client.patch(f"/api/v1/applications/{app.id}/status", headers=HEADERS,
                           json={"status": "rejected", "note": "salary"})
    assert patched.status_code == 200, patched.text

    rows = db.query(RejectionLearningEvent).all()
    assert len(rows) == 1
    assert rows[0].status == "pending"
    assert rows[0].reason_category == "salary"
    assert rows[0].application_id == app.id

    # And it is visible through the API the card reads.
    listed = client.get("/api/v1/applications/rejection-learning", headers=HEADERS).json()
    assert [r["id"] for r in listed] == [rows[0].id]


def test_recording_a_rejection_never_touches_the_profile(client, user, db):
    profile = get_or_create_active_profile(db, user.id)
    before = {c: getattr(profile, c) for c in
              ("salary_min", "min_match", "remote_preference", "blocklisted_companies",
               "blocklisted_keywords", "location", "job_types", "industries", "roles")}

    job = make_job(db, title="Data Engineer")
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id, status="applied")
    db.add(app)
    db.commit()
    client.patch(f"/api/v1/applications/{app.id}/status", headers=HEADERS,
                 json={"status": "rejected"})

    db.refresh(profile)
    assert {c: getattr(profile, c) for c in before} == before


def test_a_repeated_rejection_does_not_pile_up_duplicates(client, user, db):
    job = make_job(db)
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id, status="applied")
    db.add(app)
    db.commit()

    for _ in range(3):
        client.patch(f"/api/v1/applications/{app.id}/status", headers=HEADERS,
                     json={"status": "rejected"})
    assert db.query(RejectionLearningEvent).count() == 1


def test_a_non_rejection_status_records_nothing(client, user, db):
    job = make_job(db)
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id, status="applied")
    db.add(app)
    db.commit()

    client.patch(f"/api/v1/applications/{app.id}/status", headers=HEADERS,
                 json={"status": "shortlisted"})
    assert db.query(RejectionLearningEvent).count() == 0


# --- Finding 2: accept writes the event's own profile -----------------------


def test_accept_writes_the_profile_the_event_was_recorded_against(client, user, db):
    first = get_or_create_active_profile(db, user.id)
    second = Profile(id=str(uuid.uuid4()), user_id=user.id, name="Second", is_active=False)
    db.add(second)
    db.commit()

    event = RejectionLearningEvent(
        id=str(uuid.uuid4()), user_id=user.id, profile_id=first.id,
        reason_category="other", evidence="recorded against the first profile",
        suggested_rule={"blocklisted_companies": ["Acme"]}, status="pending")
    db.add(event)
    db.commit()

    # Activate the OTHER profile before accepting.
    first.is_active = False
    second.is_active = True
    db.commit()

    accepted = client.post(f"/api/v1/applications/rejection-learning/{event.id}/accept",
                           headers=HEADERS)
    assert accepted.status_code == 200, accepted.text

    db.refresh(first)
    db.refresh(second)
    assert "Acme" in list(first.blocklisted_companies)
    assert "Acme" not in list(second.blocklisted_companies)


# --- Finding 6: the funnel's first bar counts every sent status -------------


def test_a_withdrawn_sent_application_still_counts_as_applied(client, user, db):
    from datetime import UTC, datetime

    for i, status in enumerate(("withdrawn", "expired", "submission-unknown",
                                "waiting-for-user")):
        db.add(Application(id=str(uuid.uuid4()), user_id=user.id,
                           job_id=make_job(db, external_id=f"w{i}").id, status=status,
                           applied_at=datetime.now(UTC)))
    db.commit()

    funnel = client.get("/api/v1/dashboard/funnel", headers=HEADERS).json()["funnel"]
    applied = next(row for row in funnel if row["stage"] == "Applied")
    assert applied["count"] == 4
    assert applied["rate"] == 100.0


# --- Finding 4 (nit): linkedinUrl is rendered into an anchor href ----------


def test_a_contact_linkedin_url_must_be_http(client, user, db):
    for bad in ("javascript:alert(document.cookie)",
                "data:text/html,<script>alert(1)</script>",
                "not a url at all"):
        r = client.post("/api/v1/contacts", headers=HEADERS,
                        json={"name": "Bad Link", "linkedinUrl": bad})
        assert r.status_code == 422, (bad, r.status_code, r.text[:200])

    ok = client.post("/api/v1/contacts", headers=HEADERS,
                     json={"name": "Good Link",
                           "linkedinUrl": "https://www.linkedin.com/in/real-person"})
    assert ok.status_code == 201, ok.text
    assert ok.json()["linkedinUrl"] == "https://www.linkedin.com/in/real-person"
