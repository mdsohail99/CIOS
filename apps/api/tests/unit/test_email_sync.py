"""Gmail sync live path (fixtures/fakes only — never the real Gmail API).

Covers the audit fixes: the router loads services/email-sync by file
path (no ``services.email_sync`` import), sync with no token is an
honest 409 (not a silent 202/0), sync with a token + fake Gmail service
actually calls process_email and creates Email rows, the OAuth
connect/callback/disconnect flow stores the refresh token in the vault
only, and the background scheduler is registered and runnable.
"""
from __future__ import annotations

import os

import pytest
from _helpers import HEADERS, TestingSession

from src.core.config import settings
from src.core.vault import gmail_secret_name
from src.models.models import Email
from src.routers.email import _load_gmail_client, _register_oauth_state
from src.services.email_scheduler import (
    SCHEDULED_JOBS,
    is_scheduler_running,
    run_scheduled_gmail_sync,
    start_email_sync_scheduler,
    stop_email_sync_scheduler,
)

# Per-user vault token: the vault env fallback for
# gmail_secret_name(user.id) is CIOS_SECRET_<NAME> with the name
# upper-cased. Tokens are per-user — there is no shared token env.
LEGACY_TOKEN_ENV = "CIOS_SECRET_GMAIL_OAUTH_REFRESH_TOKEN"


def token_env(user_id: str) -> str:
    """Env var holding one user's Gmail refresh token in tests."""
    return f"CIOS_SECRET_{gmail_secret_name(str(user_id)).upper()}"

MESSAGES = [
    {"id": "fake-gmail-ack-1", "subject": "Thank you for applying — Software Engineer",
     "sender": "hiring@acme.example", "snippet": "We received your application"},
    {"id": "fake-gmail-int-1", "subject": "Interview invitation — Software Engineer",
     "sender": "hiring@acme.example", "snippet": "We would like to invite you to interview"},
]


class _FakeMessages:
    def __init__(self, messages):
        self._messages = messages

    def list(self, userId=None, maxResults=None):
        messages = self._messages

        class _Call:
            def execute(self):
                return {"messages": [{"id": m["id"]} for m in messages]}

        return _Call()

    def get(self, userId=None, id=None, format=None):
        msg = next(m for m in self._messages if m["id"] == id)

        class _Call:
            def execute(self):
                return {"snippet": msg["snippet"], "payload": {"headers": [
                    {"name": "Subject", "value": msg["subject"]},
                    {"name": "From", "value": msg["sender"]}]}}

        return _Call()


class _FakeGmailService:
    """Minimal fake for the Gmail client calls sync_gmail_for_user makes."""

    def __init__(self, messages):
        self._messages = messages

    def users(self):
        return self

    def messages(self):
        return _FakeMessages(self._messages)


@pytest.fixture()
def _fake_gmail(monkeypatch):
    """Point the loaded gmail_client at the fake service (no network)."""
    client = _load_gmail_client()
    monkeypatch.setattr(client, "get_gmail_service",
                        lambda refresh_token=None, **kw: _FakeGmailService(MESSAGES))
    return client


@pytest.fixture()
def _no_token(monkeypatch):
    # Clear every Gmail token env (legacy shared name + all per-user
    # names) so no user is connected.
    for name in [n for n in os.environ if n.startswith("CIOS_SECRET_GMAIL_OAUTH_REFRESH_TOKEN")]:
        monkeypatch.delenv(name, raising=False)
    yield


def test_gmail_client_loads_by_file_path():
    # Bug 1 regression: the old `services.email_sync` import raised
    # ImportError. The loader must resolve the real hyphenated path.
    client = _load_gmail_client()
    assert hasattr(client, "sync_gmail_for_user")
    assert hasattr(client, "get_gmail_service")
    assert client.SCOPES == ["https://www.googleapis.com/auth/gmail.readonly",
                             "https://www.googleapis.com/auth/gmail.send"]


def test_sync_without_token_is_honest_409(client, db, user, _no_token):
    r = client.post("/api/v1/email/sync", headers=HEADERS)
    assert r.status_code == 409, r.text
    assert "not connected" in r.json()["message"].lower()
    assert db.query(Email).count() == 0


def test_email_status_reports_not_connected(client, _no_token):
    r = client.get("/api/v1/email/status", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["connected"] is False
    assert r.json()["syncIntervalMinutes"] == settings.email_sync_interval_minutes


def test_sync_with_token_creates_email_rows(client, db, user, monkeypatch, _fake_gmail):
    monkeypatch.setenv(token_env(user.id), "fake-refresh-token")
    r = client.post("/api/v1/email/sync", headers=HEADERS)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["emailsProcessed"] == 2
    assert body["updatesProposed"] == 2
    assert body["updatesAwaitingConfirmation"] == 1  # interview only
    assert "fake-refresh-token" not in r.text
    rows = db.query(Email).filter(Email.user_id == user.id).order_by(Email.gmail_id).all()
    assert [row.gmail_id for row in rows] == ["fake-gmail-ack-1", "fake-gmail-int-1"]
    assert {row.kind for row in rows} == {"acknowledgement", "interview"}


def test_sync_dedupes_on_gmail_id(client, db, user, monkeypatch, _fake_gmail):
    monkeypatch.setenv(token_env(user.id), "fake-refresh-token")
    assert client.post("/api/v1/email/sync", headers=HEADERS).status_code == 202
    assert client.post("/api/v1/email/sync", headers=HEADERS).status_code == 202
    assert db.query(Email).filter(Email.user_id == user.id).count() == 2


def test_oauth_connect_redirects_to_google(client, monkeypatch, _no_token):
    monkeypatch.setenv("CIOS_GMAIL_CLIENT_ID", "fake-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("CIOS_SECRET_GMAIL_CLIENT_SECRET", "fake-client-secret")
    r = client.get("/api/v1/email/oauth/connect", headers=HEADERS, follow_redirects=False)
    assert r.status_code == 307, r.text
    location = r.headers["location"]
    assert location.startswith("https://accounts.google.com/o/oauth2/auth")
    assert "gmail.readonly" in location
    assert "access_type=offline" in location


def test_oauth_connect_json_returns_auth_url(client, monkeypatch, _no_token):
    # The UI path: an authenticated fetch for ?format=json returns the
    # Google consent URL instead of a redirect (a browser navigation
    # cannot carry the Bearer token).
    monkeypatch.setenv("CIOS_GMAIL_CLIENT_ID", "fake-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("CIOS_SECRET_GMAIL_CLIENT_SECRET", "fake-client-secret")
    r = client.get("/api/v1/email/oauth/connect?format=json", headers=HEADERS)
    assert r.status_code == 200, r.text
    url = r.json()["authUrl"]
    assert url.startswith("https://accounts.google.com/o/oauth2/auth")
    assert "gmail.readonly" in url
    assert "access_type=offline" in url


def test_oauth_connect_without_client_config_is_409(client, monkeypatch):
    monkeypatch.delenv("CIOS_GMAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("CIOS_SECRET_GMAIL_CLIENT_SECRET", raising=False)
    r = client.get("/api/v1/email/oauth/connect", headers=HEADERS, follow_redirects=False)
    assert r.status_code == 409, r.text
    # Plain user words only: the frontend surfaces this detail verbatim,
    # so it must name no env var and no vault/secret name. (The app's
    # error handler reshapes HTTPException detail into {"code", "message"}.)
    detail = r.json()["message"]
    assert "CIOS_" not in detail
    assert "vault secret" not in detail
    assert "gmail_client_secret" not in detail
    assert "Gmail" in detail


def test_oauth_callback_stores_refresh_token_in_vault_only(client, db, user, monkeypatch, _fake_gmail):
    monkeypatch.setenv("CIOS_GMAIL_CLIENT_ID", "fake-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("CIOS_SECRET_GMAIL_CLIENT_SECRET", "fake-client-secret")
    monkeypatch.setattr(_fake_gmail, "exchange_code_for_refresh_token",
                        lambda flow, code: "fake-refresh-token-abc")
    state = _register_oauth_state(str(user.id))
    try:
        r = client.get(f"/api/v1/email/oauth/callback?code=fake-code&state={state}")
        assert r.status_code == 200, r.text
        assert r.json() == {"connected": True}
        assert "fake-refresh-token-abc" not in r.text
        # Per-user storage: the token lands under this user's vault
        # name only — the legacy shared name is never written.
        assert os.environ.get(token_env(user.id)) == "fake-refresh-token-abc"
        assert os.environ.get(LEGACY_TOKEN_ENV) is None
        # The stored token now makes the status endpoint report connected.
        assert client.get("/api/v1/email/status", headers=HEADERS).json()["connected"] is True
    finally:
        os.environ.pop(token_env(user.id), None)


def test_oauth_callback_rejects_bad_state(client):
    r = client.get("/api/v1/email/oauth/callback?code=fake-code&state=bogus-state")
    assert r.status_code == 400, r.text


def test_oauth_disconnect_clears_vault_token(client, db, user, monkeypatch, _fake_gmail):
    monkeypatch.setenv(token_env(user.id), "fake-refresh-token")
    monkeypatch.setattr(_fake_gmail, "revoke_refresh_token", lambda token: True)
    try:
        r = client.post("/api/v1/email/oauth/disconnect", headers=HEADERS)
        assert r.status_code == 200, r.text
        assert r.json() == {"connected": False}
        assert not os.environ.get(token_env(user.id))
        assert client.get("/api/v1/email/status", headers=HEADERS).json()["connected"] is False
    finally:
        os.environ.pop(token_env(user.id), None)


def test_oauth_disconnect_only_clears_own_token(client, db, user, monkeypatch, _fake_gmail):
    # Per-user isolation: disconnecting user A must not revoke or
    # clear user B's Gmail token.
    other_id = "other-user-id"
    monkeypatch.setenv(token_env(user.id), "fake-refresh-token-a")
    monkeypatch.setenv(token_env(other_id), "fake-refresh-token-b")
    monkeypatch.setattr(_fake_gmail, "revoke_refresh_token", lambda token: True)
    try:
        r = client.post("/api/v1/email/oauth/disconnect", headers=HEADERS)
        assert r.status_code == 200, r.text
        assert not os.environ.get(token_env(user.id))
        assert os.environ.get(token_env(other_id)) == "fake-refresh-token-b"
    finally:
        os.environ.pop(token_env(user.id), None)
        os.environ.pop(token_env(other_id), None)


def test_scheduler_job_registered():
    jobs = {job["name"]: job for job in SCHEDULED_JOBS}
    assert "gmail-sync" in jobs
    assert jobs["gmail-sync"]["interval_minutes"] == settings.email_sync_interval_minutes
    assert jobs["gmail-sync"]["handler"] is run_scheduled_gmail_sync


def test_scheduler_start_and_stop():
    try:
        thread = start_email_sync_scheduler(interval_minutes=60)
        assert thread is not None
        assert is_scheduler_running()
        # Second start is idempotent — same thread, not a second one.
        assert start_email_sync_scheduler(interval_minutes=60) is thread
    finally:
        stop_email_sync_scheduler()
    assert not is_scheduler_running()


def test_scheduled_run_with_token_syncs(db, user, monkeypatch, _fake_gmail):
    monkeypatch.setenv(token_env(user.id), "fake-refresh-token")
    result = run_scheduled_gmail_sync(session_factory=TestingSession)
    assert result == {"usersSynced": 1, "usersSkipped": 0}
    assert db.query(Email).filter(Email.user_id == user.id).count() == 2
    # Second pass dedupes — no duplicate Email rows.
    result = run_scheduled_gmail_sync(session_factory=TestingSession)
    assert result["usersSynced"] == 1
    assert db.query(Email).filter(Email.user_id == user.id).count() == 2


def test_scheduled_run_without_token_syncs_nobody(db, _no_token):
    result = run_scheduled_gmail_sync(session_factory=TestingSession)
    assert result == {"usersSynced": 0, "usersSkipped": 0}
    assert db.query(Email).count() == 0


def test_scheduled_run_only_syncs_users_with_their_own_token(db, user, monkeypatch, _fake_gmail):
    # Per-user isolation in the background scheduler: only the user
    # whose own token is in the vault gets synced — the other user's
    # inbox is never touched with the first user's token.
    import uuid as _uuid

    from src.models.models import User

    other = User(id=str(_uuid.uuid4()), email="other@cios.local", name="Other User",
                 auth_provider="local")
    db.add(other)
    db.commit()
    monkeypatch.setenv(token_env(user.id), "fake-refresh-token")
    try:
        result = run_scheduled_gmail_sync(session_factory=TestingSession)
        assert result == {"usersSynced": 1, "usersSkipped": 0}
        assert db.query(Email).filter(Email.user_id == user.id).count() == 2
        assert db.query(Email).filter(Email.user_id == other.id).count() == 0
    finally:
        os.environ.pop(token_env(user.id), None)


def test_confirm_interview_email_uses_local_provider_without_parsed_event(client, db, user):
    import uuid as _uuid

    from _helpers import HEADERS, make_job

    from src.models.models import Application, CalendarEvent

    job = make_job(db)
    app = Application(
        id=str(_uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        status="applied",
        mode="review",
    )
    email = Email(
        id=str(_uuid.uuid4()),
        user_id=user.id,
        gmail_id="msg-local-cal-1",
        subject="Interview invitation",
        sender="hr@example.com",
        kind="interview",
        status_proposed="interview",
        confirmed=False,
        dismissed=False,
    )
    db.add_all([app, email])
    db.commit()

    resp = client.post(
        f"/api/v1/email/updates/{email.id}/confirm",
        json={"confirm": True, "applicationId": app.id, "status": "interview"},
        headers=HEADERS,
    )
    assert resp.status_code == 200, resp.text
    ev = db.query(CalendarEvent).filter(CalendarEvent.user_id == user.id).one()
    assert ev.provider == "local"


def test_parse_ics_events_unfolding_tzid_utc_duration_and_links():
    from datetime import UTC, datetime

    from src.services.calendar import parse_ics_events

    ics_utc = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:interview-uid-123@acme.example\r\n"
        "SUMMARY:Technical Interview\\, Senior Backend\\; Acme\r\n"
        "DTSTART:20261215T063000Z\r\n"
        "DURATION:PT45M\r\n"
        "LOCATION:Remote (Zoom)\r\n"
        "DESCRIPTION:Join via https://zoom.us/j/\r\n"
        " 99988877766\\nPlease arrive 5 minutes early\\\\bring notes.\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:tzid-uid-456@acme.example\r\n"
        "SUMMARY:Panel Interview\r\n"
        "DTSTART;TZID=UTC:20261216T100000\r\n"
        "DTEND;TZID=UTC:20261216T113000\r\n"
        "DESCRIPTION:Meet link https://meet.google.com/abc-defg-hij\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:allday-uid-789@acme.example\r\n"
        "SUMMARY:Interview Day Placeholder\r\n"
        "DTSTART;VALUE=DATE:20261220\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:floating-uid-000@acme.example\r\n"
        "SUMMARY:Floating Sync\r\n"
        "DTSTART:20261221T140000\r\n"
        "DESCRIPTION:https://teams.microsoft.com/l/meetup-join/19%3aabc\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    events = parse_ics_events(ics_utc)
    assert len(events) == 4

    utc_ev = events[0]
    assert utc_ev["uid"] == "interview-uid-123@acme.example"
    assert utc_ev["summary"] == "Technical Interview, Senior Backend; Acme"
    assert utc_ev["starts_at"] == datetime(2026, 12, 15, 6, 30, tzinfo=UTC)
    assert utc_ev["ends_at"] == datetime(2026, 12, 15, 7, 15, tzinfo=UTC)
    assert utc_ev["meeting_link"] == "https://zoom.us/j/99988877766"
    assert "\nPlease arrive 5 minutes early\\bring notes." in utc_ev["description"]

    tz_ev = events[1]
    assert tz_ev["starts_at"] == datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    assert tz_ev["ends_at"] == datetime(2026, 12, 16, 11, 30, tzinfo=UTC)
    assert tz_ev["meeting_link"] == "https://meet.google.com/abc-defg-hij"

    all_day_ev = events[2]
    assert all_day_ev["all_day"] is True
    assert all_day_ev["starts_at"] is None
    assert all_day_ev["start_date"] == "2026-12-20"

    floating_ev = events[3]
    assert floating_ev["floating"] is True
    assert floating_ev["starts_at"] == datetime(2026, 12, 21, 14, 0)
    assert floating_ev["meeting_link"].startswith("https://teams.microsoft.com/l/meetup-join/")


def test_ics_invite_populates_calendar_event_and_never_guesses_all_day(db, user):
    import uuid as _uuid
    from datetime import UTC, datetime

    from src.models.models import CalendarEvent
    from src.services.calendar import create_calendar_event_for_invite, parse_interview_invite

    ics_body = (
        "BEGIN:VCALENDAR\n"
        "BEGIN:VEVENT\n"
        "UID:acme-inv-42\n"
        "SUMMARY:Backend Engineer Interview\n"
        "DTSTART:20261218T090000Z\n"
        "DTEND:20261218T100000Z\n"
        "DESCRIPTION:Join https://zoom.us/j/123456789\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    email = Email(
        id=str(_uuid.uuid4()),
        user_id=user.id,
        gmail_id="msg-ics-1",
        subject="Interview invitation",
        sender="careers@acme.example",
        kind="interview",
        status_proposed="interview",
        confirmed=False,
        dismissed=False,
    )
    db.add(email)
    db.commit()

    res = create_calendar_event_for_invite(db, user, email, ics_body)
    assert res["created"] is True
    assert res["status"] == "created"
    ev = db.query(CalendarEvent).filter(CalendarEvent.source_gmail_id == "msg-ics-1").one()
    assert ev.external_event_id == "acme-inv-42"
    assert ev.starts_at.replace(tzinfo=UTC) == datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    assert ev.ends_at.replace(tzinfo=UTC) == datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    assert "https://zoom.us/j/123456789" in (ev.description or "")

    # All-day .ics must stay unparsed instead of inventing a clock time.
    all_day_parsed = parse_interview_invite(
        "Interview day",
        "careers@acme.example",
        "",
        ics_content="BEGIN:VEVENT\nUID:ad-1\nDTSTART;VALUE=DATE:20261222\nEND:VEVENT\n",
    )
    assert all_day_parsed.parseable is False
    assert all_day_parsed.starts_at is None
    assert all_day_parsed.external_event_id == "ad-1"
