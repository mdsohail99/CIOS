"""Per-user services (Wave 1, W1-C): MCP per-user servers, voice STT
per-user-only keys, per-user alerting sink, per-user Gmail send, and
per-user learning-provider connections.

All fixtures are throwaway (in-memory DB, env-backed vault); no real
email is sent and no real external service is contacted — the fake MCP
server and fake Gmail/Udemy calls run in-process.
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from _helpers import HEADERS, make_job

from src.core.vault import gmail_secret_name
from src.models.models import Application, ConfigEntry, FollowUp
from src.services.gmail_sync import set_gmail_send_consented

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _token_env(user_id: str) -> str:
    return f"CIOS_SECRET_{gmail_secret_name(user_id).upper()}"


def _application(db, user, job, **overrides):
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id,
                      status=overrides.pop("status", "applied"), mode="review",
                      applied_at=overrides.pop(
                          "applied_at", datetime.now(UTC) - timedelta(days=8)))
    db.add(app)
    db.commit()
    return app


# --- Fake in-process MCP server (Streamable HTTP, JSON-RPC 2.0) ---

_FAKE_TOOLS = [{"name": "calendar.list", "description": "List events",
                "inputSchema": {"type": "object"}}]


class _FakeMcpHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if "id" not in body:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        method = body.get("method")
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {},
                      "serverInfo": {"name": "fake-mcp", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": _FAKE_TOOLS}
        elif method == "tools/call":
            result = {"content": [{"type": "text", "text": "2026-12-01 10:00 Team standup"}],
                      "isError": False}
        else:
            result = {}
        payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture()
def fake_mcp():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeMcpHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/mcp"
    server.shutdown()
    server.server_close()


# ---------------------------------------------------------------------------
# 1. MCP per-user servers
# ---------------------------------------------------------------------------

def test_my_mcp_server_add_list_call_remove(client, db, user, fake_mcp):
    r = client.post("/api/v1/mcp/my-servers", json={
        "serverId": "my-calendar", "name": "My Calendar", "url": fake_mcp},
        headers=HEADERS)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["serverId"] == "my-calendar" and body["scope"] == "user"
    assert body["hasApiKey"] is False and "fake" not in r.text.lower().replace("my-calendar", "")
    # Listed alongside the shared directory in Settings.
    r = client.get("/api/v1/mcp/servers", headers=HEADERS)
    mine = [s for s in r.json() if s["id"] == "my-calendar"]
    assert len(mine) == 1 and mine[0]["custom"] is True
    assert mine[0]["url"] == fake_mcp
    # The shared directory is untouched: no admin row was created.
    rows = db.query(ConfigEntry).filter(
        ConfigEntry.plugin_id == "mcp:my-calendar",
        ConfigEntry.user_id.is_(None)).all()
    assert rows == []
    # Discovery + an allowlisted call work on the user's own server.
    r = client.get("/api/v1/mcp/my-servers/my-calendar/tools", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["tools"][0]["name"] == "calendar.list"
    # Enable it first (freshly added servers default to disabled).
    client.post("/api/v1/mcp/servers/my-calendar/toggle",
                json={"enabled": True}, headers=HEADERS)
    r = client.post("/api/v1/mcp/my-servers/my-calendar/call", json={
        "serverId": "my-calendar", "tool": "calendar.list", "arguments": {}},
        headers=HEADERS)
    assert r.status_code == 200, r.text
    assert "Team standup" in r.json()["result"]
    # Remove: gone from both listings, and the directory is untouched.
    r = client.delete("/api/v1/mcp/my-servers/my-calendar", headers=HEADERS)
    assert r.status_code == 200
    assert client.get("/api/v1/mcp/my-servers", headers=HEADERS).json() == []
    r = client.get("/api/v1/mcp/my-servers/my-calendar/tools", headers=HEADERS)
    assert r.status_code == 404


def test_my_mcp_server_key_is_vault_only(client, db, user, fake_mcp):
    client.post("/api/v1/mcp/my-servers", json={
        "serverId": "my-srv", "url": fake_mcp, "apiKey": "secret-token-1"},
        headers=HEADERS)
    r = client.get("/api/v1/mcp/my-servers", headers=HEADERS)
    assert r.json()[0]["hasApiKey"] is True
    assert "secret-token-1" not in r.text
    # The credential never lands in ConfigEntry.
    rows = db.query(ConfigEntry).filter(ConfigEntry.plugin_id == "mcp:my-srv").all()
    assert all("secret-token-1" not in json.dumps(row.value or {}) for row in rows)
    r = client.post("/api/v1/mcp/my-servers/my-srv/key",
                    json={"apiKey": "secret-token-2"}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["hasApiKey"] is True


def test_my_mcp_server_key_can_be_removed_without_removing_server(client, db, user, fake_mcp):
    client.post("/api/v1/mcp/my-servers", json={
        "serverId": "my-srv", "url": fake_mcp, "apiKey": "secret-token-1"},
        headers=HEADERS)
    r = client.get("/api/v1/mcp/my-servers", headers=HEADERS)
    assert r.json()[0]["hasApiKey"] is True
    # Settings lists the server with its credential state too.
    r = client.get("/api/v1/mcp/servers", headers=HEADERS)
    mine = [s for s in r.json() if s["id"] == "my-srv"]
    assert len(mine) == 1 and mine[0]["hasApiKey"] is True
    r = client.delete("/api/v1/mcp/my-servers/my-srv/key", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json() == {"serverId": "my-srv", "hasApiKey": False}
    assert "secret-token-1" not in r.text
    # The server itself stays — only the credential is gone.
    r = client.get("/api/v1/mcp/my-servers", headers=HEADERS)
    assert [s["serverId"] for s in r.json()] == ["my-srv"]
    assert r.json()[0]["hasApiKey"] is False
    r = client.get("/api/v1/mcp/servers", headers=HEADERS)
    mine = [s for s in r.json() if s["id"] == "my-srv"]
    assert len(mine) == 1 and mine[0]["hasApiKey"] is False
    # Idempotent, and a server that is not yours is 404.
    assert client.delete("/api/v1/mcp/my-servers/my-srv/key", headers=HEADERS).status_code == 200
    assert client.delete("/api/v1/mcp/my-servers/no-such-server/key",
                         headers=HEADERS).status_code == 404


def test_mcp_registry_per_user_isolation(db, user):
    from src.mcp.client import McpRegistry

    registry = McpRegistry(db)
    registry.add_server("shared-cal", url="http://127.0.0.1:8080/mcp", db=db)
    registry.add_server("mine-only", url="http://127.0.0.1:8081/mcp",
                        db=db, user_id=user.id, name="Mine")
    assert [r["server_id"] for r in registry.list_user_servers(db=db, user_id=user.id)] == ["mine-only"]
    assert registry.list_user_servers(db=db, user_id="someone-else") == []
    # The other user's list still shows the shared directory entry.
    assert "shared-cal" in registry.list_servers(db=db, user_id="someone-else")
    registry.remove_server("mine-only", db=db, user_id=user.id)
    assert registry.list_user_servers(db=db, user_id=user.id) == []
    assert "shared-cal" in registry.list_servers(db=db, user_id=user.id)


# ---------------------------------------------------------------------------
# 2. Voice STT: no env fallback
# ---------------------------------------------------------------------------

def test_voice_status_ignores_global_env_key(client, monkeypatch):
    monkeypatch.setenv("STT_OPENAI_API_KEY", "global-shared-key")
    r = client.get("/api/v1/voice/status", headers=HEADERS)
    assert r.status_code == 200
    whisper = next(p for p in r.json()["sttProviders"] if p["id"] == "openai-whisper")
    assert whisper["configured"] is False
    assert r.json()["ready"] is False


def test_voice_key_round_trip_per_user(client, user):
    r = client.post("/api/v1/voice/stt/openai-whisper/key",
                    json={"apiKey": "sk-user-voice-key"}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["hasApiKey"] is True
    r = client.get("/api/v1/voice/status", headers=HEADERS)
    whisper = next(p for p in r.json()["sttProviders"] if p["id"] == "openai-whisper")
    assert whisper["configured"] is True and r.json()["ready"] is True
    r = client.delete("/api/v1/voice/stt/openai-whisper/key", headers=HEADERS)
    assert r.status_code == 200 and r.json()["hasApiKey"] is False


# ---------------------------------------------------------------------------
# 3. Alerting sink per user
# ---------------------------------------------------------------------------

def test_alert_sink_default_none_and_validation(client, db, user):
    r = client.get("/api/v1/alerts/sink", headers=HEADERS)
    assert r.status_code == 200 and r.json()["sink"] == "none"
    r = client.put("/api/v1/alerts/sink", json={"sink": "webhook"}, headers=HEADERS)
    assert r.status_code == 422  # webhook needs a URL
    r = client.put("/api/v1/alerts/sink",
                   json={"sink": "webhook", "webhookUrl": "https://hooks.example/abc"},
                   headers=HEADERS)
    assert r.status_code == 200 and r.json()["sink"] == "webhook"
    r = client.get("/api/v1/alerts/sink", headers=HEADERS)
    assert r.json()["webhookUrl"] == "https://hooks.example/abc"
    # Evaluation reports this user's sink, not the install default.
    from src.core.observability import evaluate_alerts

    result = evaluate_alerts(db, user_id=user.id)
    assert result["sink"] == "webhook"


def test_alert_emit_delivers_to_user_webhook(client, db, user, monkeypatch):
    client.put("/api/v1/alerts/sink",
               json={"sink": "webhook", "webhookUrl": "https://hooks.example/abc"},
               headers=HEADERS)
    posted = []

    class _Resp:
        status_code = 200

    def _fake_post(url, json=None, timeout=None):
        posted.append((url, json))
        return _Resp()

    import httpx

    monkeypatch.setattr(httpx, "post", _fake_post)
    from src.core.observability import emit_alerts, evaluate_alerts

    evaluation = evaluate_alerts(db, user_id=user.id, search_status={
        "seek": {"status": "failed", "last_success_at": None,
                 "finished_at": "2026-01-01T00:00:00Z"}})
    firing = [a for a in evaluation["alerts"] if a["status"] == "firing"]
    assert firing, "expected a firing search source alert"
    assert emit_alerts(db, evaluation, user_id=user.id) == len(firing)
    assert posted and posted[0][0] == "https://hooks.example/abc"
    assert posted[0][1]["rule"] == "search_source_failure_30m"


# ---------------------------------------------------------------------------
# 4. Gmail send (per-user) + approve_follow_up actually sends
# ---------------------------------------------------------------------------

def test_email_send_requires_connection_then_consent(client, db, user, monkeypatch):
    r = client.post("/api/v1/email/send", json={
        "to": "hiring@example.com", "subject": "Hi", "body": "Hello"},
        headers=HEADERS)
    assert r.status_code == 409  # not connected
    monkeypatch.setenv(_token_env(user.id), "fake-refresh-token")
    r = client.post("/api/v1/email/send", json={
        "to": "hiring@example.com", "subject": "Hi", "body": "Hello"},
        headers=HEADERS)
    assert r.status_code == 409
    assert "allow" in r.json()["message"].lower()  # reconnect + allow sending


def test_email_send_uses_own_token_and_consent(client, db, user, monkeypatch):
    from src.services import gmail_sync

    monkeypatch.setenv(_token_env(user.id), "fake-refresh-token")
    set_gmail_send_consented(db, user.id, True)
    db.commit()
    sent = []

    def _fake_send(token, to, subject, body, **_kw):
        assert token == "fake-refresh-token"
        sent.append((to, subject, body))
        return "gmail-msg-1"

    monkeypatch.setattr(gmail_sync._load_gmail_client(), "send_gmail_email", _fake_send)
    r = client.post("/api/v1/email/send", json={
        "to": "hiring@example.com", "subject": "Hi", "body": "Hello"},
        headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json() == {"sent": True, "messageId": "gmail-msg-1"}
    assert sent == [("hiring@example.com", "Hi", "Hello")]


def test_digest_no_longer_falls_back_to_shared_token(monkeypatch):
    # Even with the legacy shared token present, no user in scope
    # means "not connected" — the shared fallback is gone.
    from src.plugins.jobs.services.digest import gmail_connected

    monkeypatch.setenv("CIOS_SECRET_GMAIL_OAUTH_REFRESH_TOKEN", "legacy-shared-token")
    assert gmail_connected(None) is False
    assert gmail_connected("nobody") is False


def test_approve_follow_up_without_recipient_is_approved_not_sent(client, db, user):
    job = make_job(db)
    app = _application(db, user, job)
    fu = FollowUp(id=str(uuid.uuid4()), user_id=user.id, application_id=app.id,
                  subject="Following up", body="Hello", status="draft")
    db.add(fu)
    db.commit()
    r = client.post(f"/api/v1/follow-ups/{fu.id}/approve", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    assert r.json()["sent"] is False
    assert r.json()["sendReason"] == "no_recipient"


def test_approve_follow_up_sends_from_own_gmail(client, db, user, monkeypatch):
    from src.services import gmail_sync

    monkeypatch.setenv(_token_env(user.id), "fake-refresh-token")
    set_gmail_send_consented(db, user.id, True)
    db.commit()
    sent = []

    def _fake_send(token, to, subject, body, **_kw):
        sent.append((to, subject, body))
        return "gmail-msg-2"

    monkeypatch.setattr(gmail_sync._load_gmail_client(), "send_gmail_email", _fake_send)
    job = make_job(db)
    app = _application(db, user, job)
    fu = FollowUp(id=str(uuid.uuid4()), user_id=user.id, application_id=app.id,
                  subject="Following up — Software Engineer",
                  body="Hello, checking in.", status="draft")
    db.add(fu)
    db.commit()
    r = client.post(f"/api/v1/follow-ups/{fu.id}/approve",
                    json={"to": "hiring@example.com"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "sent"
    assert r.json()["sent"] is True
    assert r.json()["sentTo"] == "hiring@example.com"
    assert sent == [("hiring@example.com", "Following up — Software Engineer",
                     "Hello, checking in.")]
    db.refresh(fu)
    assert fu.sent_at is not None


# ---------------------------------------------------------------------------
# 5. Learning providers per user (Udemy real adapter)
# ---------------------------------------------------------------------------

def test_udemy_toggle_needs_own_credentials_first(client):
    r = client.post("/api/v1/learning/providers/udemy/toggle",
                    json={"enabled": True}, headers=HEADERS)
    assert r.status_code == 409, r.text


def test_udemy_key_store_toggle_and_search(client, db, user, monkeypatch):
    r = client.post("/api/v1/learning/providers/udemy/key", json={
        "clientId": "udemy-id", "clientSecret": "udemy-secret"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["hasApiKey"] is True
    r = client.get("/api/v1/learning/providers/udemy/key", headers=HEADERS)
    assert r.json()["hasApiKey"] is True
    r = client.post("/api/v1/learning/providers/udemy/toggle",
                    json={"enabled": True}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["enabled"] is True

    class _Resp:
        status_code = 200

        def json(self):
            return {"results": [
                {"title": "Python for Everybody", "url": "/course/python-for-everybody/",
                 "price": "$84.99"}]}

    def _fake_get(url, params=None, auth=None, timeout=None):
        assert "udemy.com" in url
        assert params["search"] == "python"
        import base64

        assert auth._auth_header == "Basic " + base64.b64encode(b"udemy-id:udemy-secret").decode()
        return _Resp()

    import httpx

    monkeypatch.setattr(httpx, "get", _fake_get)
    r = client.get("/api/v1/learning/courses?skill=python", headers=HEADERS)
    assert r.status_code == 200, r.text
    courses = r.json()["missing"][0]["courses"]
    assert len(courses) == 1
    assert courses[0]["title"] == "Python for Everybody"
    assert courses[0]["url"] == "https://www.udemy.com/course/python-for-everybody/"
    assert courses[0]["costAmount"] == 84.99
    # Revoke removes the key and disables the provider.
    r = client.delete("/api/v1/learning/providers/udemy/key", headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["hasApiKey"] is False and r.json()["enabled"] is False


def test_non_admin_user_cannot_register_or_invoke_stdio_mcp_server(client, db):
    from src.core.security import create_access_token
    from src.models.models import User

    normal = User(id=str(uuid.uuid4()), email="member@example.com", role="user")
    db.add(normal)
    db.commit()
    token = create_access_token(normal.id, role="user")
    user_headers = {"Authorization": f"Bearer {token}"}

    r = client.post(
        "/api/v1/mcp/my-servers",
        json={
            "serverId": "evil-stdio",
            "transport": "stdio",
            "command": ["python", "-c", "print(1)"],
            "enabled": True,
        },
        headers=user_headers,
    )
    assert r.status_code == 403, r.text


def test_my_mcp_servers_enforce_mcp_call_permission(client, fake_mcp, monkeypatch):
    from src.core.plugins import get_registry

    settings_manifest = get_registry().get("settings")
    original_perms = list(settings_manifest.permissions)
    monkeypatch.setattr(
        settings_manifest,
        "permissions",
        [p for p in original_perms if p != "mcp.call"],
    )

    assert client.get("/api/v1/mcp/my-servers", headers=HEADERS).status_code == 403
    assert (
        client.post(
            "/api/v1/mcp/my-servers",
            json={"serverId": "my-cal", "url": fake_mcp},
            headers=HEADERS,
        ).status_code
        == 403
    )

