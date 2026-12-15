"""Calendar flow (spec §16.8) + voice TTS (spec §16.10).

Fixture emails and faked HTTP/calendar services only — never a real
Gmail account, calendar, or OpenAI call. A fake TTS provider is
registered ONLY inside these tests (same pattern as
test_learning_voice.py) and unregistered afterwards.
"""
from __future__ import annotations

import base64
import uuid

import httpx
import pytest
from _helpers import HEADERS

from src.core.vault import calendar_secret_name, set_secret
from src.models.models import CalendarEvent, Email, Interview, VoiceSession
from src.plugins.interview.services import voice as voice_svc
from src.plugins.interview.services.voice import TTSResult, register_tts_provider
from src.services import calendar as cal
from src.services.gmail_sync import handle_interview_invite, process_email

# ---------------------------------------------------------------------------
# Fixture invites
# ---------------------------------------------------------------------------

INVITE_AWS = ("Hi, we would like to invite you to interview on Friday, "
              "5 December 2026 at 2:00 PM AWST. Location: Level 2, 100 Main "
              "Street. Join: https://zoom.us/j/123456789")
INVITE_ISO = ("Your interview is scheduled for 2026-12-10T09:30:00+08:00. "
              "Duration: 45 minutes. https://meet.google.com/abc-defg-hij")
INVITE_LABELLED = ("Date: December 5, 2026\nTime: 10:30 AM\n"
                   "Location: Our Perth office")
INVITE_NO_DATE = ("We would like to invite you to interview. "
                  "More details to follow.")
INVITE_DATE_ONLY = "Please attend on 5 December 2026."
INVITE_MULTI_TIME = ("Date: December 5, 2026. Our office hours are 9:00 "
                     "to 5:00 and lunch is 12:30.")


def _email(db, user, gmail_id="gmail-invite-1", subject="Interview invitation — Software Engineer",
           sender="hiring@acme.example", application_id=None):
    row = Email(id=str(uuid.uuid4()), user_id=user.id, gmail_id=gmail_id,
                application_id=application_id, kind="interview", confidence=0.88,
                subject=subject, sender=sender)
    db.add(row)
    db.commit()
    return row


class FakeGoogleService:
    """Fake googleapiclient service: records the insert body."""

    def __init__(self):
        self.inserted: list[dict] = []

    def events(self):
        return self

    def insert(self, calendarId=None, body=None):
        self.inserted.append({"calendarId": calendarId, "body": body})

        class _Call:
            def execute(self):
                return {"id": "google-event-123"}

        return _Call()


class FakeMcpClient:
    def __init__(self):
        self.calls: list[dict] = []

    def call_tool(self, server_id, tool, arguments=None, **kwargs):
        self.calls.append({"server_id": server_id, "tool": tool, "arguments": arguments})
        return {"server_id": server_id, "tool": tool, "result": '{"id": "mcp-event-9"}'}


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def test_parse_weekday_date_time_tz_location_link():
    parsed = cal.parse_interview_invite(
        "Interview invitation — Software Engineer", "hiring@acme.example", INVITE_AWS)
    assert parsed.parseable is True
    assert (parsed.starts_at.year, parsed.starts_at.month, parsed.starts_at.day) == (2026, 12, 5)
    assert (parsed.starts_at.hour, parsed.starts_at.minute) == (14, 0)
    assert parsed.ends_at is not None and parsed.ends_at.hour == 15
    assert parsed.location == "Level 2, 100 Main Street"
    assert parsed.meeting_link == "https://zoom.us/j/123456789"
    assert parsed.company == "Acme"
    assert parsed.role == "Software Engineer"
    assert parsed.note == ""  # timezone was stated


def test_parse_iso_datetime_and_duration():
    parsed = cal.parse_interview_invite(
        "Interview — Data Analyst", "recruiter@globex.example", INVITE_ISO)
    assert parsed.parseable is True
    assert (parsed.starts_at.hour, parsed.starts_at.minute) == (9, 30)
    assert (parsed.ends_at.hour, parsed.ends_at.minute) == (10, 15)  # 45 minutes
    assert parsed.meeting_link == "https://meet.google.com/abc-defg-hij"


def test_parse_labelled_date_time_lines_no_tz_says_utc():
    parsed = cal.parse_interview_invite("Interview invitation", "hiring@acme.example", INVITE_LABELLED)
    assert parsed.parseable is True
    assert (parsed.starts_at.hour, parsed.starts_at.minute) == (10, 30)
    assert "UTC" in parsed.note


def test_parse_no_date_is_unparseable_not_invented():
    parsed = cal.parse_interview_invite("Interview invitation", "hiring@acme.example", INVITE_NO_DATE)
    assert parsed.parseable is False
    assert parsed.starts_at is None
    assert "No date or time" in parsed.reason


def test_parse_date_only_is_unparseable():
    parsed = cal.parse_interview_invite("Interview invitation", "hiring@acme.example", INVITE_DATE_ONLY)
    assert parsed.parseable is False
    assert "no time" in parsed.reason


def test_parse_multiple_times_is_unparseable():
    parsed = cal.parse_interview_invite("Interview invitation", "hiring@acme.example", INVITE_MULTI_TIME)
    assert parsed.parseable is False
    assert "more than one time" in parsed.reason


# ---------------------------------------------------------------------------
# Invite -> event (local, Google fake, MCP fake, dedupe, unparsed)
# ---------------------------------------------------------------------------


def test_invite_creates_local_event_with_reminder_when_nothing_connected(db, user):
    email = _email(db, user)
    outcome = handle_interview_invite(db, user, email, INVITE_AWS)
    assert outcome["status"] == "created"
    assert outcome["provider"] == "local"
    row = db.query(CalendarEvent).filter(CalendarEvent.user_id == user.id).one()
    assert row.starts_at is not None
    assert row.reminder_minutes == 30
    assert row.location == "Level 2, 100 Main Street"
    assert row.source_gmail_id == "gmail-invite-1"
    assert row.status == "created"


def test_invite_dedupes_on_gmail_id(db, user):
    email = _email(db, user)
    first = handle_interview_invite(db, user, email, INVITE_AWS)
    second = handle_interview_invite(db, user, email, INVITE_AWS)
    assert first["created"] is True
    assert second["created"] is False
    assert second["eventId"] == first["eventId"]
    assert db.query(CalendarEvent).filter(CalendarEvent.user_id == user.id).count() == 1


def test_unparseable_invite_recorded_honestly_no_time_invented(db, user):
    email = _email(db, user)
    outcome = handle_interview_invite(db, user, email, INVITE_NO_DATE)
    assert outcome["status"] == "unparsed"
    row = db.query(CalendarEvent).filter(CalendarEvent.user_id == user.id).one()
    assert row.status == "unparsed"
    assert row.starts_at is None
    assert "No date or time" in (row.parse_note or "")
    assert db.query(Interview).count() == 0  # no interview time invented


def test_invite_links_interview_row_and_publishes_scheduled(db, user):
    from src.core import event_bus

    seen: list[dict] = []
    event_bus.subscribe("interview.scheduled", lambda e, p: seen.append(p))
    try:
        from _helpers import make_job

        job = make_job(db)
        app_id = str(uuid.uuid4())
        from src.models.models import Application

        db.add(Application(id=app_id, user_id=user.id, job_id=job.id, status="applied"))
        db.commit()
        email = _email(db, user, application_id=app_id)
        outcome = handle_interview_invite(db, user, email, INVITE_AWS)
        assert outcome["status"] == "created"
        interview = db.query(Interview).filter(Interview.application_id == app_id).one()
        assert interview.scheduled_at is not None
        assert interview.location == "Level 2, 100 Main Street"
        assert interview.calendar_event_id == outcome["eventId"]
        assert len(seen) == 1
        assert seen[0]["application_id"] == app_id
    finally:
        event_bus.reset()


def test_google_backend_creates_event_with_reminder(db, user):
    email = _email(db, user)
    service = FakeGoogleService()
    backend = cal.GoogleCalendarBackend(user.id, service=service)
    outcome = handle_interview_invite(db, user, email, INVITE_ISO, backend=backend)
    assert outcome["status"] == "created"
    assert outcome["provider"] == "google-calendar"
    assert len(service.inserted) == 1
    body = service.inserted[0]["body"]
    assert service.inserted[0]["calendarId"] == "primary"
    assert body["reminders"]["overrides"] == [{"method": "popup", "minutes": 30}]
    assert body["start"]["dateTime"].startswith("2026-12-10T09:30")
    row = db.query(CalendarEvent).filter(CalendarEvent.user_id == user.id).one()
    assert row.external_event_id == "google-event-123"


def test_mcp_backend_creates_event(db, user):
    email = _email(db, user)
    fake = FakeMcpClient()
    backend = cal.McpCalendarBackend(user.id, db, client=fake)
    outcome = handle_interview_invite(db, user, email, INVITE_AWS, backend=backend)
    assert outcome["status"] == "created"
    assert outcome["provider"] == "mcp-calendar"
    assert fake.calls[0]["tool"] == "calendar.create"
    assert fake.calls[0]["arguments"]["reminderMinutes"] == 30
    row = db.query(CalendarEvent).filter(CalendarEvent.user_id == user.id).one()
    assert row.external_event_id == "mcp-event-9"


def test_backend_failure_recorded_not_raised(db, user):
    class _Failing:
        id = "google-calendar"
        name = "Google Calendar"

        def create_event(self, parsed, *, reminder_minutes):
            raise RuntimeError("calendar API down")

    email = _email(db, user)
    outcome = handle_interview_invite(db, user, email, INVITE_AWS, backend=_Failing())
    assert outcome["status"] == "failed"
    row = db.query(CalendarEvent).filter(CalendarEvent.user_id == user.id).one()
    assert row.status == "failed"
    assert "calendar API down" in (row.parse_note or "")
    assert row.starts_at is not None  # the real time is kept for retry


def test_process_email_with_body_runs_calendar_flow(db, user):
    email = process_email(db, user, gmail_id="gmail-invite-9",
                          subject="Interview invitation — Software Engineer",
                          sender="hiring@acme.example",
                          snippet="We would like to invite you to interview",
                          body=INVITE_AWS)
    assert email.kind == "interview"
    row = db.query(CalendarEvent).filter(
        CalendarEvent.source_gmail_id == "gmail-invite-9").one()
    assert row.status == "created"


def test_process_email_without_body_stores_email_only(db, user):
    process_email(db, user, gmail_id="gmail-invite-10",
                  subject="Interview invitation — Software Engineer",
                  sender="hiring@acme.example",
                  snippet="We would like to invite you to interview")
    assert db.query(CalendarEvent).count() == 0


# ---------------------------------------------------------------------------
# Calendar API: status / events / push / from-email / OAuth connect
# ---------------------------------------------------------------------------


def test_calendar_status_reports_not_connected(client, db, user):
    r = client.get("/api/v1/calendar/status", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["connected"] is False
    assert r.json()["googleConnected"] is False
    assert r.json()["reminderMinutes"] == 30


def test_calendar_status_reports_google_connected(client, db, user, monkeypatch):
    monkeypatch.setenv(f"CIOS_SECRET_{calendar_secret_name(user.id).upper()}", "fake-cal-token")
    r = client.get("/api/v1/calendar/status", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["googleConnected"] is True
    assert r.json()["connected"] is True


def test_calendar_events_list_only_own_rows(client, db, user):
    email = _email(db, user)
    handle_interview_invite(db, user, email, INVITE_AWS)
    handle_interview_invite(db, user, _email(db, user, gmail_id="gmail-invite-2"), INVITE_NO_DATE)
    r = client.get("/api/v1/calendar/events", headers=HEADERS)
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) == 2
    assert rows[0]["status"] == "created"  # timed events first
    assert rows[1]["status"] == "unparsed"
    assert rows[1]["parseNote"]


def test_push_local_event_to_google_backend(client, db, user, monkeypatch):
    email = _email(db, user)
    outcome = handle_interview_invite(db, user, email, INVITE_AWS)
    event_id = outcome["eventId"]
    service = FakeGoogleService()
    monkeypatch.setattr(cal, "_resolve_backend",
                        lambda db_, user_id: cal.GoogleCalendarBackend(user_id, service=service))
    try:
        r = client.post(f"/api/v1/calendar/events/{event_id}/push", headers=HEADERS)
        assert r.status_code == 200, r.text
        assert r.json()["provider"] == "google-calendar"
        assert len(service.inserted) == 1
        row = db.query(CalendarEvent).filter(CalendarEvent.id == event_id).one()
        assert row.external_event_id == "google-event-123"
        # Idempotent: a second push does not create another event.
        r2 = client.post(f"/api/v1/calendar/events/{event_id}/push", headers=HEADERS)
        assert r2.status_code == 200, r2.text
        assert r2.json()["created"] is False
        assert len(service.inserted) == 1
    finally:
        monkeypatch.undo()


def test_push_unparsed_event_is_refused(client, db, user):
    email = _email(db, user)
    outcome = handle_interview_invite(db, user, email, INVITE_NO_DATE)
    r = client.post(f"/api/v1/calendar/events/{outcome['eventId']}/push", headers=HEADERS)
    assert r.status_code == 409, r.text


def test_push_without_calendar_connected_is_409(client, db, user):
    email = _email(db, user)
    outcome = handle_interview_invite(db, user, email, INVITE_AWS)
    r = client.post(f"/api/v1/calendar/events/{outcome['eventId']}/push", headers=HEADERS)
    assert r.status_code == 409, r.text
    assert "No calendar is connected" in r.json()["message"]


def test_from_email_refetches_body_and_creates_event(client, db, user, monkeypatch):
    from src.routers.email import _load_gmail_client

    email = process_email(db, user, gmail_id="gmail-invite-20",
                          subject="Interview invitation — Software Engineer",
                          sender="hiring@acme.example",
                          snippet="We would like to invite you to interview")
    assert db.query(CalendarEvent).count() == 0

    encoded = base64.urlsafe_b64encode(INVITE_AWS.encode()).decode()

    class _Get:
        def execute(self):
            return {"payload": {"parts": [{"mimeType": "text/plain",
                                           "body": {"data": encoded}}]}}

    class _Messages:
        def get(self, userId=None, id=None, format=None):
            assert id == "gmail-invite-20"
            return _Get()

    class _Users:
        def messages(self):
            return _Messages()

    class _Service:
        def users(self):
            return _Users()

    gmail_client = _load_gmail_client()
    monkeypatch.setattr(gmail_client, "get_gmail_service", lambda refresh_token=None, **kw: _Service())
    monkeypatch.setenv(f"CIOS_SECRET_GMAIL_OAUTH_REFRESH_TOKEN_{user.id.upper()}".replace("-", "_"),
                       "fake-refresh-token")
    # Vault env fallback for the per-user Gmail token name.
    from src.core.vault import gmail_secret_name

    monkeypatch.setenv(f"CIOS_SECRET_{gmail_secret_name(user.id).upper()}", "fake-refresh-token")
    r = client.post(f"/api/v1/calendar/from-email/{email.id}", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "created"
    row = db.query(CalendarEvent).filter(
        CalendarEvent.source_gmail_id == "gmail-invite-20").one()
    assert row.starts_at is not None


def test_calendar_oauth_connect_requests_calendar_scope_only(client, monkeypatch):
    monkeypatch.setenv("CIOS_GMAIL_CLIENT_ID", "fake-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("CIOS_SECRET_GMAIL_CLIENT_SECRET", "fake-client-secret")
    r = client.get("/api/v1/calendar/oauth/connect?format=json", headers=HEADERS)
    assert r.status_code == 200, r.text
    url = r.json()["authUrl"]
    assert url.startswith("https://accounts.google.com/o/oauth2/auth")
    assert "calendar.events" in url
    assert "gmail.readonly" not in url
    assert "gmail.send" not in url


def test_calendar_disconnect_clears_only_own_token(client, db, user, monkeypatch):
    set_secret(calendar_secret_name(user.id), "fake-cal-token")
    r = client.post("/api/v1/calendar/oauth/disconnect", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["connected"] is False
    r2 = client.get("/api/v1/calendar/status", headers=HEADERS)
    assert r2.json()["googleConnected"] is False


# ---------------------------------------------------------------------------
# Gmail sync hook: interview body fetched, counts reported
# ---------------------------------------------------------------------------


def test_sync_hook_creates_event_and_reports_counts(db, user, monkeypatch):
    from src.routers.email import _load_gmail_client

    messages = [
        {"id": "fake-gmail-int-1", "subject": "Interview invitation — Software Engineer",
         "sender": "hiring@acme.example", "snippet": "We would like to invite you to interview"},
    ]
    encoded = base64.urlsafe_b64encode(INVITE_AWS.encode()).decode()

    class _Call:
        def __init__(self, payload):
            self._payload = payload

        def execute(self):
            return self._payload

    class _Messages:
        def list(self, userId=None, maxResults=None):
            return _Call({"messages": [{"id": m["id"]} for m in messages]})

        def get(self, userId=None, id=None, format=None):
            msg = next(m for m in messages if m["id"] == id)
            if format == "full":
                return _Call({"payload": {"parts": [{"mimeType": "text/plain",
                                                    "body": {"data": encoded}}]}})
            return _Call({"snippet": msg["snippet"], "payload": {"headers": [
                {"name": "Subject", "value": msg["subject"]},
                {"name": "From", "value": msg["sender"]}]}})

    class _Service:
        def users(self):
            return self

        def messages(self):
            return _Messages()

    client_mod = _load_gmail_client()
    monkeypatch.setattr(client_mod, "get_gmail_service",
                        lambda refresh_token=None, **kw: _Service())
    from src.core.vault import gmail_secret_name

    monkeypatch.setenv(f"CIOS_SECRET_{gmail_secret_name(user.id).upper()}", "fake-refresh-token")
    result = client_mod.sync_gmail_for_user(
        db, user, process_email=process_email,
        refresh_token="fake-refresh-token", on_interview=handle_interview_invite)
    assert result["emailsProcessed"] == 1
    assert result["calendarEventsCreated"] == 1
    assert result["calendarInvitesUnparsed"] == 0
    # A second sync dedupes: no second event, no second count.
    result2 = client_mod.sync_gmail_for_user(
        db, user, process_email=process_email,
        refresh_token="fake-refresh-token", on_interview=handle_interview_invite)
    assert result2["calendarEventsCreated"] == 0
    assert db.query(CalendarEvent).count() == 1


# ---------------------------------------------------------------------------
# TTS: provider registry, key round-trip, speak endpoint
# ---------------------------------------------------------------------------


class FakeTTSProvider:
    id = "fake-tts"
    name = "Fake TTS"
    requires_key = True
    env_var = "TTS_FAKE_API_KEY"

    def vault_key_name(self, user_id: str) -> str:
        return voice_svc.tts_secret_name(user_id, self.id)

    def synthesize(self, text: str, *, api_key: str, voice: str | None = None) -> TTSResult:
        assert api_key == "fake-tts-key"
        return TTSResult(audio=b"FAKE-MP3-" + text.encode(), content_type="audio/mpeg",
                         provider_id=self.id, voice=voice or "alloy")


@pytest.fixture()
def fake_tts_provider():
    register_tts_provider(FakeTTSProvider())
    yield
    voice_svc._TTS_REGISTRY.pop("fake-tts", None)


def test_voice_status_lists_tts_providers(client, fake_tts_provider):
    r = client.get("/api/v1/voice/status", headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["canSpeak"] is False  # no key stored yet
    tts = {p["id"]: p for p in body["ttsProviders"]}
    assert "openai-tts" in tts
    assert "fake-tts" in tts
    assert tts["openai-tts"]["configured"] is False


def test_tts_key_round_trip_and_revoke(client, fake_tts_provider):
    r = client.post("/api/v1/voice/tts/fake-tts/key", headers=HEADERS,
                    json={"apiKey": "fake-tts-key"})
    assert r.status_code == 200, r.text
    assert r.json()["hasApiKey"] is True
    r = client.get("/api/v1/voice/tts/fake-tts/key", headers=HEADERS)
    assert r.json()["hasApiKey"] is True
    r = client.get("/api/v1/voice/status", headers=HEADERS)
    assert r.json()["canSpeak"] is True
    r = client.delete("/api/v1/voice/tts/fake-tts/key", headers=HEADERS)
    assert r.json()["hasApiKey"] is False
    r = client.get("/api/v1/voice/status", headers=HEADERS)
    assert r.json()["canSpeak"] is False


def test_tts_unknown_provider_is_404(client):
    r = client.post("/api/v1/voice/tts/nope/key", headers=HEADERS, json={"apiKey": "x"})
    assert r.status_code == 404, r.text


def test_speak_without_key_is_409(client, fake_tts_provider):
    r = client.post("/api/v1/voice/speak", headers=HEADERS,
                    json={"text": "Tell us about yourself."})
    assert r.status_code == 409, r.text
    assert "Settings" in r.json()["message"]


def test_speak_returns_audio_and_stores_nothing(client, db, user, fake_tts_provider):
    client.post("/api/v1/voice/tts/fake-tts/key", headers=HEADERS, json={"apiKey": "fake-tts-key"})
    r = client.post("/api/v1/voice/speak", headers=HEADERS,
                    json={"text": "Tell us about yourself.", "providerId": "fake-tts"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("audio/mpeg")
    assert r.headers["cache-control"] == "no-store"
    assert r.content == b"FAKE-MP3-Tell us about yourself."
    # Audio is per-session: no voice session row, no audio anywhere.
    assert db.query(VoiceSession).count() == 0


def test_speak_empty_and_too_long_are_422(client, fake_tts_provider):
    r = client.post("/api/v1/voice/speak", headers=HEADERS, json={"text": "   "})
    assert r.status_code == 422, r.text
    r = client.post("/api/v1/voice/speak", headers=HEADERS, json={"text": "x" * 4001})
    assert r.status_code == 422, r.text


def test_openai_tts_provider_calls_speech_endpoint(monkeypatch):
    captured: dict = {}

    class _Resp:
        status_code = 200
        content = b"\x00\x01mp3bytes"

        def json(self):
            return {}

    def _fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        assert headers["Authorization"] == "Bearer sk-test"
        return _Resp()

    monkeypatch.setattr(httpx, "post", _fake_post)
    provider = voice_svc.get_tts_provider("openai-tts")
    assert provider is not None
    result = provider.synthesize("Hello.", api_key="sk-test", voice="nova")
    assert result.audio == b"\x00\x01mp3bytes"
    assert result.content_type == "audio/mpeg"
    assert result.voice == "nova"
    assert captured["url"] == "https://api.openai.com/v1/audio/speech"
    assert captured["json"]["model"] == "tts-1"


def test_openai_tts_rejects_unknown_voice(monkeypatch):
    provider = voice_svc.get_tts_provider("openai-tts")
    assert provider is not None
    with pytest.raises(voice_svc.TTSError, match="Unknown voice"):
        provider.synthesize("Hello.", api_key="sk-test", voice="not-a-voice")


def test_openai_tts_401_is_honest_error(monkeypatch):
    class _Resp:
        status_code = 401
        content = b""

        def json(self):
            return {}

    monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp())
    provider = voice_svc.get_tts_provider("openai-tts")
    assert provider is not None
    with pytest.raises(voice_svc.TTSError, match="401"):
        provider.synthesize("Hello.", api_key="bad-key")


def test_confirming_interview_email_reuses_parsed_interview_and_supports_secondary_provider(
    client, db, user
):
    from _helpers import make_job

    from src.models.models import Application, CalendarEvent, Email, Interview

    job = make_job(db, title="Systems Engineer", company="Acme")
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id, status="applied", mode="review")
    em = Email(
        id=str(uuid.uuid4()),
        user_id=user.id,
        application_id=app.id,
        provider="outlook",
        gmail_id="outlook-msg-b09",
        kind="interview",
        subject="Interview invitation on 2027-02-15 10:00 UTC",
        sender="talent@acme.example",
        status_proposed="interview",
    )
    db.add_all([app, em])
    db.commit()

    # Non-Gmail invite works on /api/v1/calendar/from-email/{id} without Gmail secret
    r_cal = client.post(f"/api/v1/calendar/from-email/{em.id}", headers=HEADERS)
    assert r_cal.status_code == 200, r_cal.text

    # Confirming the interview email must NOT duplicate Interview or CalendarEvent rows
    r_conf = client.post(
        f"/api/v1/email/updates/{em.id}/confirm",
        json={"confirm": True, "applicationId": app.id, "status": "interview"},
        headers=HEADERS,
    )
    assert r_conf.status_code == 200, r_conf.text

    db.expire_all()
    interviews = db.query(Interview).filter(Interview.application_id == app.id).all()
    events = db.query(CalendarEvent).filter(CalendarEvent.user_id == user.id).all()
    assert len(interviews) == 1
    assert len(events) == 1
    assert events[0].interview_id == interviews[0].id
    assert interviews[0].calendar_event_id == events[0].id

