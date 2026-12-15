"""Event-bus subscribers (design §6.2, wave-2c).

MOVE, DON'T ADD: S1–S6 must write the byte-identical audit row the
publisher used to write inline. These tests assert row counts and
contents after a full prepare → submit flow and after each of the
other publisher flows, so a duplicated row (inline + subscriber) or
a missing row (inline removed, subscriber never fired) fails.

The publish/audit edits in the publishers live in wave-2a's files
(H2). The tests register the subscribers explicitly (the one-line
``register_all_subscribers`` call in ``main.startup()`` is H3, also
2a's) and run against the DESIGNED payloads, so they are green once
H2/H3 land. A failure here with the pre-2a publishers still in place
is reported as pending-on-2a, not as a 2c defect.

``job.saved`` and ``email.synced`` are publish-only in wave 1: the
tests assert the event IS published and NO audit row is written.
"""
from __future__ import annotations

import uuid

import pytest
from _helpers import HEADERS, TestingSession, make_job, make_master_resume, set_auto_mode

from src.core.audit import verify_chain
from src.core.event_bus import _subscribers, publish, reset, subscribe
from src.core.plugins import get_registry
from src.core.subscribers import register_all_subscribers
from src.models.models import Application, AuditLog, FollowUp, Job


@pytest.fixture(autouse=True)
def _registered_subscribers():
    reset()
    register_all_subscribers(get_registry())
    yield
    reset()


def _audit_rows(db, action: str) -> list[AuditLog]:
    return db.query(AuditLog).filter(AuditLog.action == action).order_by(AuditLog.seq).all()


def _apply(client, job_id, mode="auto", key="key-1"):
    return client.post(f"/api/v1/jobs/{job_id}/apply", json={"mode": mode},
                       headers={**HEADERS, "Idempotency-Key": key})


# --- Direct subscriber tests: designed payload -> byte-identical row ---

def test_s1_prepared_writes_identical_row(db, user):
    job = make_job(db)
    publish("application.prepared", {
        "application_id": "app-1", "job_id": job.id, "user_id": user.id,
        "mode": "auto", "status": "ready-to-submit", "prepared_today": 1, "db": db})
    db.commit()
    rows = _audit_rows(db, "application.prepared")
    assert len(rows) == 1
    row = rows[0]
    assert row.actor == f"user:{user.id}"
    assert row.entity_type == "application" and row.entity_id == "app-1"
    assert row.details == {"job_title": "Software Engineer", "job_company": "Acme Pty Ltd",
                           "subject": "Software Engineer — Acme Pty Ltd",
                           "job_id": job.id, "mode": "auto", "status": "ready-to-submit",
                           "prepared_today": 1, "submitted": False}


def test_s2_submitted_writes_identical_row_user(db, user):
    job = make_job(db)
    publish("application.submitted", {
        "application_id": "app-1", "job_id": job.id, "user_id": user.id,
        "mode": "auto", "submitted_by": "user", "db": db})
    db.commit()
    rows = _audit_rows(db, "application.submitted")
    assert len(rows) == 1
    assert rows[0].actor == f"user:{user.id}"
    assert rows[0].entity_id == "app-1"
    assert rows[0].details == {"job_title": "Software Engineer", "job_company": "Acme Pty Ltd",
                               "subject": "Software Engineer — Acme Pty Ltd",
                               "job_id": job.id, "mode": "auto", "submitted_by": "user"}


def test_s2_submitted_agent_actor(db, user):
    job = make_job(db)
    publish("application.submitted", {
        "application_id": "app-1", "job_id": job.id, "user_id": user.id,
        "mode": "auto", "submitted_by": "agent", "db": db})
    db.commit()
    rows = _audit_rows(db, "application.submitted")
    assert len(rows) == 1
    assert rows[0].actor == "agent:auto-submit"
    assert rows[0].details["submitted_by"] == "agent"


def test_s3_status_changed_writes_identical_row(db, user):
    publish("application.status_changed", {
        "application_id": "app-1", "job_id": "job-1", "user_id": user.id,
        "from": "pending-approval", "to": "acknowledged", "db": db})
    db.commit()
    rows = _audit_rows(db, "application.status_changed")
    assert len(rows) == 1
    assert rows[0].actor == f"user:{user.id}"
    assert rows[0].entity_type == "application" and rows[0].entity_id == "app-1"
    assert rows[0].details == {"from": "pending-approval", "to": "acknowledged"}


def test_s4_resume_updated_writes_identical_row(db, user):
    publish("resume.updated", {
        "resume_id": "res-1", "user_id": user.id,
        "kind": "master", "version": 2, "db": db})
    db.commit()
    rows = _audit_rows(db, "resume.updated")
    assert len(rows) == 1
    assert rows[0].actor == f"user:{user.id}"
    assert rows[0].entity_type == "resume" and rows[0].entity_id == "res-1"
    assert rows[0].details == {"kind": "master", "version": 2}


def test_s5_mode_changed_keeps_settings_action(db, user):
    # Audit action stays "settings.mode_changed"; the *event* name is
    # "mode.changed". Do not rename either.
    publish("mode.changed", {
        "user_id": user.id, "settings_id": "set-1",
        "from": "review", "to": "auto", "db": db})
    db.commit()
    rows = _audit_rows(db, "settings.mode_changed")
    assert len(rows) == 1
    assert rows[0].actor == f"user:{user.id}"
    assert rows[0].entity_type == "settings" and rows[0].entity_id == "set-1"
    assert rows[0].details == {"from": "review", "to": "auto"}


def test_s6_follow_up_approved_writes_identical_row(db, user):
    publish("follow_up.approved", {
        "follow_up_id": "fu-1", "application_id": "app-1",
        "user_id": user.id, "db": db})
    db.commit()
    rows = _audit_rows(db, "follow_up.approved")
    assert len(rows) == 1
    assert rows[0].actor == f"user:{user.id}"
    assert rows[0].entity_type == "follow_up" and rows[0].entity_id == "fu-1"
    assert rows[0].details == {"application_id": "app-1"}


def test_subscriber_without_db_session_writes_nothing(db, user):
    publish("application.prepared", {
        "application_id": "app-1", "job_id": "job-1", "user_id": user.id,
        "mode": "auto", "status": "ready-to-submit", "prepared_today": 1})
    db.commit()
    assert db.query(AuditLog).count() == 0


# --- Full-flow tests: row counts and contents match pre-move behaviour ---

def test_full_prepare_then_submit_flow_audit_rows(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    # Review prepare (never auto-submits): the user Submit below is the
    # submission under test, so its audit row must be the user's.
    r = _apply(client, job.id, mode="review", key="flow-1")
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]
    r = client.post(f"/api/v1/applications/{app_id}/submit", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "applied"

    prepared = _audit_rows(db, "application.prepared")
    assert len(prepared) == 1, "exactly one prepared row: no duplicate inline + subscriber"
    assert prepared[0].actor == f"user:{user.id}"
    assert prepared[0].entity_type == "application" and prepared[0].entity_id == app_id
    assert prepared[0].details == {"job_title": "Software Engineer", "job_company": "Acme Pty Ltd",
                                    "subject": "Software Engineer — Acme Pty Ltd",
                                    "job_id": job.id, "mode": "review",
                                    "status": "pending-approval", "prepared_today": 0,
                                    "submitted": False}
    submitted = _audit_rows(db, "application.submitted")
    assert len(submitted) == 1
    assert submitted[0].actor == f"user:{user.id}"
    assert submitted[0].entity_id == app_id
    assert submitted[0].details == {"job_title": "Software Engineer", "job_company": "Acme Pty Ltd",
                                    "subject": "Software Engineer — Acme Pty Ltd",
                                    "job_id": job.id, "mode": "review",
                                    "submitted_by": "user"}
    ok, msg = verify_chain(db)
    assert ok, msg


def test_status_change_flow_audit_row(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="review", key="flow-status-1")
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]
    r_sub = client.post(f"/api/v1/applications/{app_id}/submit", headers=HEADERS)
    assert r_sub.status_code == 200, r_sub.text
    r = client.patch(f"/api/v1/applications/{app_id}/status",
                     json={"status": "acknowledged"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    rows = _audit_rows(db, "application.status_changed")
    assert len(rows) == 1
    assert rows[0].entity_id == app_id
    assert rows[0].details == {"job_title": "Software Engineer", "job_company": "Acme Pty Ltd",
                               "subject": "Software Engineer — Acme Pty Ltd",
                               "from": "applied", "to": "acknowledged"}


def test_snapshot_keeps_job_named_after_application_and_job_deleted(client, db, user):
    # MED-5: the Activity feed must still name the job after the
    # application is gone (e2e reset clears applications while audit
    # rows remain). The snapshot is stored at write time, so deleting
    # the application AND the job must not turn the rows into
    # "Application no longer available".
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="review", key="flow-snapshot-1")
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]
    r = client.post(f"/api/v1/applications/{app_id}/submit", headers=HEADERS)
    assert r.status_code == 200, r.text
    db.query(Application).filter(Application.id == app_id).delete()
    db.query(Job).filter(Job.id == job.id).delete()
    db.commit()
    rows = client.get("/api/v1/audit-log", headers=HEADERS).json()["items"]
    app_rows = [row for row in rows if row["entityId"] == app_id]
    assert len(app_rows) == 2, app_rows
    for row in app_rows:
        assert row["details"].get("subject") == "Software Engineer — Acme Pty Ltd", row
        assert row["details"].get("job_title") == "Software Engineer", row
        assert row["details"].get("job_company") == "Acme Pty Ltd", row
    ok, msg = verify_chain(db)
    assert ok, msg


def test_resume_update_flow_audit_row(client, db, user):
    make_master_resume(db, user, approved=True)
    r = client.put("/api/v1/resumes/master",
                   json={"content": {"name": "Test User", "skills": ["python"]}},
                   headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2
    rows = _audit_rows(db, "resume.updated")
    assert len(rows) == 1
    assert rows[0].entity_id == r.json()["id"]
    assert rows[0].details == {"kind": "master", "version": 2}


def test_mode_change_flow_audit_row(client, db, user):
    r = client.patch("/api/v1/settings", json={"mode": "auto"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "auto"
    rows = _audit_rows(db, "settings.mode_changed")
    assert len(rows) == 1
    assert rows[0].details == {"from": "review", "to": "auto"}
    # The separate settings.updated row stays inline — it is not a bus event.
    assert len(_audit_rows(db, "settings.updated")) == 1


def test_follow_up_approve_flow_audit_row(client, db, user):
    make_master_resume(db, user, approved=True)
    job = make_job(db)
    r = _apply(client, job.id, mode="review", key="flow-fu-1")
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]
    fu = FollowUp(id=str(uuid.uuid4()), user_id=user.id, application_id=app_id,
                  subject="Follow-up", body="Hello", status="draft")
    db.add(fu)
    db.commit()
    r = client.post(f"/api/v1/follow-ups/{fu.id}/approve", headers=HEADERS)
    assert r.status_code == 200, r.text
    rows = _audit_rows(db, "follow_up.approved")
    assert len(rows) == 1
    assert rows[0].entity_type == "follow_up" and rows[0].entity_id == fu.id
    assert rows[0].details == {"application_id": app_id}


# --- Publish-only events: published, no subscriber writes a row ---

def test_job_saved_is_published_but_writes_no_audit_row(client, db, user):
    seen: list[dict] = []
    subscribe("job.saved", lambda event, payload: seen.append(payload))
    job = make_job(db)
    before = db.query(AuditLog).count()
    r = client.post(f"/api/v1/jobs/{job.id}/save", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json() == {"jobId": job.id, "saved": True}
    assert len(seen) == 1
    assert seen[0]["job_id"] == job.id and seen[0]["user_id"] == user.id
    assert seen[0]["saved"] is True
    assert db.query(AuditLog).count() == before
    assert _audit_rows(db, "job.saved") == []


def test_email_synced_is_published_but_writes_no_audit_row(client, db, user, monkeypatch):
    from src.core.vault import gmail_secret_name
    from src.services.email_scheduler import run_scheduled_gmail_sync
    from src.services.gmail_sync import _load_gmail_client

    client_gmail = _load_gmail_client()

    class _FakeMessages:
        def list(self, userId=None, maxResults=None):
            class _Call:
                def execute(self):
                    return {"messages": [{"id": "fake-gmail-ack-1"}]}
            return _Call()

        def get(self, userId=None, id=None, format=None):
            class _Call:
                def execute(self):
                    return {"snippet": "We received your application",
                            "payload": {"headers": [
                                {"name": "Subject", "value": "Thank you for applying"},
                                {"name": "From", "value": "hiring@acme.example"}]}}
            return _Call()

    class _FakeService:
        def users(self):
            return self

        def messages(self):
            return _FakeMessages()

    monkeypatch.setattr(client_gmail, "get_gmail_service", lambda refresh_token: _FakeService())
    monkeypatch.setenv(f"CIOS_SECRET_{gmail_secret_name(str(user.id)).upper()}",
                       "fake-refresh-token")
    seen: list[dict] = []
    subscribe("email.synced", lambda event, payload: seen.append(payload))
    before = db.query(AuditLog).count()
    result = run_scheduled_gmail_sync(session_factory=TestingSession)
    assert result == {"usersSynced": 1, "usersSkipped": 0}
    assert len(seen) == 1
    assert seen[0]["user_id"] == user.id
    assert seen[0]["processed"] == 1
    assert db.query(AuditLog).count() == before
    assert _audit_rows(db, "email.synced") == []


# --- Bus mechanics: reset() and import side-effect freedom ---

def test_event_bus_reset_clears_subscribers():
    called: list[str] = []
    subscribe("application.prepared", lambda event, payload: called.append(event))
    reset()
    publish("application.prepared", {"application_id": "x"})
    assert called == []


def test_importing_subscribers_module_subscribes_nothing():
    import importlib

    reset()
    assert _subscribers.get("application.prepared", []) == []
    module = importlib.import_module("src.plugins.activity.subscribers")
    # Reload re-executes the module top level: if importing subscribed
    # anything, the handler would appear here without register().
    importlib.reload(module)
    assert _subscribers.get("application.prepared", []) == []
    module.register()
    assert len(_subscribers.get("application.prepared", [])) == 1
    reset()


def test_register_all_subscribers_registers_activity_events():
    reset()
    register_all_subscribers(get_registry())
    for event in ("resume.updated",
                  "mode.changed", "follow_up.approved"):
        assert len(_subscribers.get(event, [])) == 1, event
    # application.prepared has TWO subscribers: the activity audit row AND
    # the channels plugin's auto-propose approval card push.
    assert len(_subscribers.get("application.prepared", [])) == 2
    # application.status_changed has TWO subscribers: the activity audit
    # row AND the applications plugin's rejection learning (Section 4.2
    # — core publishes, the plugin records the pending proposal).
    assert len(_subscribers.get("application.status_changed", [])) == 2
    # application.submitted has TWO subscribers: the activity audit
    # row AND the agent session-close (re-audit item 8 — the close
    # moved behind the Event Bus instead of an inline core→plugin
    # import in core/apply.py).
    assert len(_subscribers.get("application.submitted", [])) == 2
    # No subscriber for the publish-only events in wave 1.
    assert _subscribers.get("job.saved", []) == []
    assert _subscribers.get("email.synced", []) == []


def test_failing_subscriber_never_breaks_publisher(caplog):
    # Pin the capture level for this logger: the assertion is about the
    # bus logging the failure, so it must not depend on whatever log
    # level an earlier test in the process left behind.
    import logging

    caplog.set_level(logging.DEBUG, logger="src.core.event_bus")
    subscribe("application.prepared", lambda event, payload: 1 / 0)
    publish("application.prepared", {"application_id": "x"})
    assert "event_bus_handler_failed" in caplog.text


# --- Agent subscriber: session close on application.submitted --------
# (re-audit item 8: the close moved out of core/apply.py — which
# imported the agent plugin — behind the Event Bus.)

def test_agent_subscriber_closes_sessions_on_submitted(db, user, tmp_path):
    """Publishing application.submitted closes the submitted job's
    browser sessions and deletes their temp resume files, and leaves
    sessions for other jobs untouched. The module fixture already
    registered all subscribers (as main.startup() does)."""
    import os
    from types import SimpleNamespace

    from src.plugins.agent import browser_store

    job = make_job(db)
    other_job = make_job(db)
    closed: list[str] = []

    def _fake_session(run_id, job_id):
        return SimpleNamespace(
            run_id=run_id, user_id=user.id, job_id=job_id,
            close=lambda: closed.append(run_id))

    run_id = str(uuid.uuid4())
    other_run_id = str(uuid.uuid4())
    browser_store.register(_fake_session(run_id, job.id))
    browser_store.register(_fake_session(other_run_id, other_job.id))
    try:
        temp_file = tmp_path / "cios-resume-agent-subscriber.txt"
        temp_file.write_text("Test User resume")
        browser_store.register_resume_file(run_id, str(temp_file))
        assert os.path.isfile(temp_file)

        publish("application.submitted", {
            "application_id": "app-1", "job_id": job.id, "user_id": user.id,
            "mode": "review", "submitted_by": "user",
            "db": db})
        db.commit()

        assert browser_store.get(run_id) is None
        assert run_id in closed
        assert not os.path.exists(temp_file)
        assert browser_store.resume_files(run_id) == []
        assert browser_store.get(other_run_id) is not None
        assert other_run_id not in closed
    finally:
        browser_store.close_session(run_id)
        browser_store.close_session(other_run_id)


def test_agent_subscriber_close_failure_never_breaks_submit(monkeypatch, caplog):
    """The close can never fail the submit: even if the store raises,
    the handler swallows it (and publish() would catch it too)."""
    from src.plugins.agent import browser_store

    called: list[tuple[str, str | None]] = []

    def _boom(user_id, job_id):
        called.append((user_id, job_id))
        raise RuntimeError("boom")

    monkeypatch.setattr(browser_store, "close_sessions_for_job", _boom)
    with caplog.at_level("WARNING"):
        publish("application.submitted", {
            "application_id": "app-1", "job_id": "job-1", "user_id": "user-1",
            "mode": "review", "submitted_by": "user",
            "db": None})
    assert called == [("user-1", "job-1")]
    assert any("submitted_session_close_failed" in r.message for r in caplog.records)


def test_importing_agent_subscribers_module_subscribes_nothing():
    """Importing plugins/agent/subscribers.py must not subscribe
    anything; only calling register() does (same rule as activity)."""
    import importlib

    reset()
    module = importlib.import_module("src.plugins.agent.subscribers")
    importlib.reload(module)
    assert _subscribers.get("application.submitted", []) == []
    module.register()
    assert len(_subscribers.get("application.submitted", [])) == 1
    reset()
