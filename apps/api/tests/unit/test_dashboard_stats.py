"""Dashboard stats must count only what actually happened (QA milestone).

- sent: only applications with applied_at set (submitted through
  submit_application). A prepared app manually moved to Interview is
  still unsent.
- responded: only a SENT application in a response status — never from
  status alone on an unsent application.
- interviews: only a SENT application whose status is "interview".
  An unsent application moved to Interview is not an interview, and
  the count never claims a scheduled date (the Dashboard hint says
  "At interview stage", never "Scheduled").
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from _helpers import HEADERS, make_job

from src.models.models import Application, Interview


def _make_app(db, user, job, status="draft", applied_at=None):
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id,
                      status=status, applied_at=applied_at)
    db.add(app)
    db.commit()
    return app


def _stats(client):
    r = client.get("/api/v1/dashboard/stats", headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def test_prepared_app_moved_to_interview_counts_as_nothing_sent(client, db, user):
    """QA case: a never-submitted application (appliedAt null) manually
    stored as Interview must not count as sent, responded, or scheduled.
    The API FSM now rejects draft -> interview directly with 409."""
    app = _make_app(db, user, make_job(db))
    r = client.patch(f"/api/v1/applications/{app.id}/status",
                     json={"status": "interview"}, headers=HEADERS)
    assert r.status_code == 409, r.text
    app.status = "interview"
    db.commit()
    body = _stats(client)
    assert body["totalApplied"] == 0
    assert body["totalPrepared"] == 1
    assert body["responseRate"] == 0
    assert body["interviews"] == 0
    # /api/v1/state shares the same counts.
    state = client.get("/api/v1/state", headers=HEADERS)
    assert state.status_code == 200, state.text
    assert state.json()["stats"]["totalApplied"] == 0
    assert state.json()["stats"]["totalPrepared"] == 1
    assert state.json()["stats"]["interviews"] == 0
    assert state.json()["stats"]["responseRate"] == 0


def test_unsent_app_in_response_status_is_not_a_reply(client, db, user):
    _make_app(db, user, make_job(db), status="acknowledged", applied_at=None)
    body = _stats(client)
    assert body["totalApplied"] == 0
    assert body["responseRate"] == 0


def test_sent_app_counts_and_response_only_when_sent(client, db, user):
    now = datetime.now(UTC)
    sent = _make_app(db, user, make_job(db), status="applied", applied_at=now)
    body = _stats(client)
    assert body["totalApplied"] == 1 and body["totalPrepared"] == 0
    assert body["responseRate"] == 0  # applied, no reply yet
    # Moving the SENT app to Interview: still sent, now responded —
    # and now one interview at interview stage.
    r = client.patch(f"/api/v1/applications/{sent.id}/status",
                     json={"status": "interview"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    body = _stats(client)
    assert body["totalApplied"] == 1
    assert body["responseRate"] == 100
    assert body["interviews"] == 1
    # An unsent app in a response status alongside it changes nothing.
    _make_app(db, user, make_job(db), status="acknowledged", applied_at=None)
    body = _stats(client)
    assert body["totalApplied"] == 1
    assert body["responseRate"] == 100


def test_interviews_count_sent_apps_at_interview_stage_only(client, db, user):
    now = datetime.now(UTC)
    # Unsent app at interview stage: not an interview.
    _make_app(db, user, make_job(db), status="interview", applied_at=None)
    assert _stats(client)["interviews"] == 0
    # Sent app at interview stage: one interview. An Interview row
    # with no date changes nothing — the count is the sent application.
    app = _make_app(db, user, make_job(db), status="interview", applied_at=now)
    db.add(Interview(id=str(uuid.uuid4()), user_id=user.id, application_id=app.id))
    db.commit()
    assert _stats(client)["interviews"] == 1
    # A second sent app at interview stage counts again.
    _make_app(db, user, make_job(db), status="interview", applied_at=now)
    assert _stats(client)["interviews"] == 2
