"""Request-path permission enforcement (S02) + per-user alert emit.

``core.plugins.require_permission`` was unit-tested only, with zero
request-path call sites. These tests prove the request-path wiring:

* the dependency itself refuses an ungranted / unknown permission and
  an unknown plugin, passes a granted one, and refuses a non-owner
  role on owner/admin paths while the install-token owner passes;
* every owner/admin-only endpoint refuses a regular (second
  registered) user with 403 and passes the owner;
* a regular user passes the permission gate on their own-data
  endpoints (data delete) and on the per-user alert emit path, but
  is still refused the install-wide evaluate;
* the per-user emit evaluates + emits only that user's alerts
  (their stuck runs fire for them and stay clear for the owner).
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from _helpers import HEADERS, make_job, make_master_resume
from fastapi import HTTPException
from starlette.requests import Request

from src.core.config import settings as app_settings
from src.core.plugins import PluginPermissionError, get_registry, require_permission
from src.models.models import AgentRun, AuditLog, User


@pytest.fixture(autouse=True)
def _no_rate_limit():
    """Rate limiting (10/min on /auth/register) is a shipped behaviour,
    not what these tests measure — and the bucket is shared across the
    whole pytest process. Disable it for this module so test count,
    not timing, decides the outcome."""
    old = app_settings.rate_limit_enabled
    app_settings.rate_limit_enabled = False
    yield
    app_settings.rate_limit_enabled = old


def _register(client, email):
    r = client.post("/auth/register",
                    json={"email": email, "password": "CorrectHorse123"})
    assert r.status_code == 201, r.text
    token = r.json()["accessToken"]
    client.cookies.clear()
    return token


def _two_users(client, db):
    """First registrant is owner, second is a regular user."""
    owner_token = _register(client, "perm-owner@example.com")
    user_token = _register(client, "perm-user@example.com")
    assert db.query(User).filter(User.email == "perm-owner@example.com").first().role == "owner"
    regular = db.query(User).filter(User.email == "perm-user@example.com").first()
    assert regular.role == "user"
    return ({"Authorization": f"Bearer {owner_token}"},
            {"Authorization": f"Bearer {user_token}"}, regular)


def _request(headers=None):
    return Request({"type": "http", "method": "GET", "path": "/",
                    "headers": headers or []})


# --- the dependency itself ----------------------------------------------

def test_dependency_refuses_ungranted_unknown_and_passes_granted(user):
    dep = require_permission("jobs", "applications.write")
    with pytest.raises(HTTPException) as ei:
        dep(_request(), user=user)
    assert ei.value.status_code == 403
    dep = require_permission("jobs", "not.a.permission")
    with pytest.raises(HTTPException) as ei:
        dep(_request(), user=user)
    assert ei.value.status_code == 403
    dep = require_permission("no-such-plugin", "jobs.read")
    with pytest.raises(HTTPException) as ei:
        dep(_request(), user=user)
    assert ei.value.status_code == 403
    # Granted: the jobs manifest holds jobs.read.
    dep = require_permission("jobs", "jobs.read")
    assert dep(_request(), user=user) is user


def test_dependency_refuses_regular_role_and_passes_install_token_owner(user):
    dep = require_permission("settings", "config.write", "owner", "admin")
    with pytest.raises(HTTPException) as ei:
        dep(_request(), user=user)
    assert ei.value.status_code == 403
    assert ei.value.detail == "Insufficient role"
    # Raw X-CIOS-Install-Token header without get_current_user validation
    # must NEVER elevate role on its own (P0 privilege-escalation fix).
    raw_header_req = _request([(b"x-cios-install-token", b"test-install-token-01")])
    with pytest.raises(HTTPException) as ei:
        dep(raw_header_req, user=user)
    assert ei.value.status_code == 403
    assert ei.value.detail == "Insufficient role"
    # Once get_current_user validates a loopback install token (or owner
    # JWT) and sets request.state.role = "owner", the owner check passes.
    owner_req = _request()
    owner_req.state.role = "owner"
    assert dep(owner_req, user=user) is user


def test_settings_manifest_grants_mcp_call_and_jobs_does_not():
    registry = get_registry()
    registry.require_permission("settings", "mcp.call")  # granted: no raise
    with pytest.raises(PluginPermissionError):
        registry.require_permission("jobs", "mcp.call")


# --- owner/admin-only endpoints: regular user refused, owner passes -----

OWNER_ONLY_REFUSALS = [
    ("POST", "/api/v1/admin/retention/purge", None),
    ("POST", "/api/v1/admin/backup", None),
    ("GET", "/api/v1/admin/backups", None),
    ("POST", "/api/v1/mcp/call",
     {"serverId": "x", "tool": "calendar.list", "arguments": {}}),
    ("POST", "/api/v1/mcp/servers",
     {"serverId": "perm-test", "transport": "http",
      "url": "http://127.0.0.1:9/mcp", "enabled": True}),
    ("GET", "/api/v1/mcp/servers/perm-test/tools", None),
    ("POST", "/api/v1/alerts/evaluate", None),
]


def _call(client, method, path, headers, body=None):
    if method == "GET":
        return client.get(path, headers=headers)
    return client.post(path, json=body, headers=headers)


def test_owner_only_endpoints_refuse_regular_user(client, db):
    _, user_headers, _regular = _two_users(client, db)
    for method, path, body in OWNER_ONLY_REFUSALS:
        r = _call(client, method, path, user_headers, body)
        assert r.status_code == 403, (method, path, r.text)
        assert r.json()["code"] == "FORBIDDEN"


def test_owner_only_endpoints_pass_for_owner(client, db, user):
    # Retention purge on the empty throwaway DB: nothing to purge.
    r = client.post("/api/v1/admin/retention/purge", headers=HEADERS)
    assert r.status_code == 202, r.text
    assert r.json()["purged"] == {"applications": 0, "resumes": 0,
                                  "voice_sessions": 0, "emails": 0, "jobs": 0}
    # Install-wide alert evaluate: all four rules evaluable, none firing.
    r = client.post("/api/v1/alerts/evaluate", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["scope"] == "install"
    assert r.json()["evaluated"] == 4 and r.json()["emitted"] == 0
    # MCP server administration: register passes the gate, and the
    # call to the (down) server fails honestly with 502, not 403.
    r = client.post("/api/v1/mcp/servers", json={
        "serverId": "perm-test", "transport": "http",
        "url": "http://127.0.0.1:9/mcp", "enabled": True}, headers=HEADERS)
    assert r.status_code == 201, r.text
    r = client.post("/api/v1/mcp/call", json={
        "serverId": "perm-test", "tool": "calendar.list", "arguments": {}},
        headers=HEADERS)
    assert r.status_code == 502, r.text


def test_admin_backup_endpoints_pass_for_owner(client, db, user, tmp_path, monkeypatch):
    import src.routers.data as data_router

    backup_dir = tmp_path / "backups"
    monkeypatch.setattr(data_router, "default_backup_dir", lambda: backup_dir)
    # Point the endpoint at a throwaway DB, never the real cios.db.
    throwaway = tmp_path / "throwaway.db"
    conn = sqlite3.connect(throwaway)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(data_router, "_backup_source_path", lambda: throwaway)
    assert client.get("/api/v1/admin/backups", headers=HEADERS).json() == {"backups": []}
    r = client.post("/api/v1/admin/backup", headers=HEADERS)
    assert r.status_code == 201, r.text
    assert r.json()["filename"].startswith("cios-backup-")
    assert len(client.get("/api/v1/admin/backups", headers=HEADERS).json()["backups"]) == 1


# --- own-data endpoints: a regular user passes the permission gate ------

def test_data_delete_passes_gate_for_regular_user(client, db):
    _, user_headers, _regular = _two_users(client, db)
    # confirm:false is refused by the endpoint's own validation (400),
    # which proves the request got past the permission gate (403 would
    # have come first). No data is deleted by this call.
    r = client.post("/api/v1/data/delete", json={"confirm": False}, headers=user_headers)
    assert r.status_code == 400, r.text
    assert client.post("/api/v1/data/delete", json={"confirm": False},
                       headers=HEADERS).status_code == 400


def test_plugin_write_endpoints_pass_gate_for_authorised_caller(client, db, user):
    job = make_job(db)
    make_master_resume(db, user, approved=True)
    # jobs.write: save a job.
    r = client.post(f"/api/v1/jobs/{job.id}/save", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json() == {"jobId": job.id, "saved": True}
    # applications.write: prepare an application in review mode.
    r = client.post(f"/api/v1/jobs/{job.id}/apply", json={"mode": "review"},
                    headers={**HEADERS, "Idempotency-Key": "perm-apply-1"})
    assert r.status_code == 201, r.text
    application_id = r.json()["id"]
    # applications.submit: the user submits their own application.
    r = client.post(f"/api/v1/applications/{application_id}/submit", headers=HEADERS)
    assert r.status_code == 200, r.text
    # resume.write: replace the master resume.
    r = client.put("/api/v1/resumes/master",
                   json={"content": {"name": "Test User", "skills": ["python"]}},
                   headers=HEADERS)
    assert r.status_code == 200, r.text
    # providers.write (skills plugin): disabling a learning provider.
    providers = client.get("/api/v1/learning/providers", headers=HEADERS).json()
    assert providers, "expected at least one learning provider"
    r = client.post(f"/api/v1/learning/providers/{providers[0]['id']}/toggle",
                    json={"enabled": False}, headers=HEADERS)
    assert r.status_code == 200, r.text
    # jobs.write: manual digest run (no saved searches: empty digests).
    r = client.post("/api/v1/digest/run", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["digests"] == []


# --- per-user alert emit ---------------------------------------------------

def _make_stuck_run(db, user):
    run = AgentRun(id=str(uuid.uuid4()), user_id=user.id, trace_id=str(uuid.uuid4()),
                   kind="chat", status="running",
                   started_at=datetime.now(UTC) - timedelta(minutes=120),
                   ended_at=None)
    db.add(run)
    db.commit()
    return run


def test_per_user_alert_emit(client, db):
    _, user_headers, regular = _two_users(client, db)
    # Install-wide evaluate stays owner/admin-gated for a regular user.
    r = client.post("/api/v1/alerts/evaluate", headers=user_headers)
    assert r.status_code == 403, r.text
    # The per-user path works for the owner with nothing firing.
    r = client.post("/api/v1/alerts/evaluate/mine", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["scope"] == "mine"
    assert r.json()["evaluated"] == 4 and r.json()["emitted"] == 0
    # The regular user's own stuck run fires for them only.
    _make_stuck_run(db, regular)
    r = client.post("/api/v1/alerts/evaluate/mine", headers=user_headers)
    assert r.status_code == 200, r.text
    assert r.json()["scope"] == "mine" and r.json()["sink"] == "none"
    assert r.json()["emitted"] >= 1
    assert any(a["rule"] == "agent_stuck" for a in r.json()["firing"])
    rows = db.query(AuditLog).filter(AuditLog.action == "alert.firing").all()
    assert rows, "per-user emit must write alert.firing audit rows"
    assert all(row.user_id == regular.id for row in rows)
    assert all(row.actor == f"user:{regular.id}" for row in rows)
    # The owner's own evaluation stays clear: the other user's stuck
    # run is not theirs and never fires for them.
    r = client.post("/api/v1/alerts/evaluate/mine", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["emitted"] == 0
    assert not any(a["rule"] == "agent_stuck" for a in r.json()["firing"])


# --- settings manifest narrowing + TrustedHostMiddleware -------------------

def _narrow_settings_manifest(monkeypatch, remove_permission: str) -> None:
    import src.core.plugins as plugins_mod

    base = plugins_mod.get_registry()
    settings_manifest = base.get("settings")
    narrowed = settings_manifest.model_copy(
        update={"permissions": [p for p in settings_manifest.permissions if p != remove_permission]}
    )
    manifests = dict(base.manifests)
    manifests["settings"] = narrowed
    monkeypatch.setattr(plugins_mod, "_REGISTRY", plugins_mod.PluginRegistry(manifests))


@pytest.mark.parametrize("removed_perm,method,path,body", [
    ("providers.write", "POST", "/api/v1/providers/openai/key", {"apiKey": "sk-test-123456"}),
    ("providers.write", "PUT", "/api/v1/providers/openai/security", {"enabled": True}),
    ("providers.write", "POST", "/api/v1/providers/openai/toggle", {"enabled": True}),
    ("providers.write", "DELETE", "/api/v1/providers/openai/key", None),
    ("settings.write", "PATCH", "/api/v1/settings", {"autoCapPerDay": 5}),
    ("settings.write", "POST", "/api/v1/saved-searches", {"name": "Py", "query": {"query": "python"}}),
    ("config.write", "POST", "/api/v1/plugins/jobs/toggle", {"enabled": False}),
    ("config.write", "PUT", "/api/v1/plugins/jobs/config", {"config": {"resultsPerPage": 25}}),
    ("config.write", "PUT", "/api/v1/alerts/sink", {"sink": "none"}),
    ("mcp.call", "POST", "/api/v1/mcp/servers/job-boards/toggle", {"enabled": True}),
    ("providers.read", "GET", "/api/v1/providers", None),
    ("settings.read", "GET", "/api/v1/settings", None),
    ("config.read", "GET", "/api/v1/plugins", None),
])
def test_narrowing_settings_manifest_refuses_endpoint(client, user, monkeypatch,
                                                      removed_perm, method, path, body):
    _narrow_settings_manifest(monkeypatch, removed_perm)
    r = client.request(method, path, json=body, headers=HEADERS)
    assert r.status_code == 403, (removed_perm, method, path, r.text)
    assert r.json()["code"] == "FORBIDDEN"


def test_trusted_host_middleware_rejects_evil_host_and_allows_local(client):
    bad = client.get("/health", headers={"Host": "evil.example"})
    assert bad.status_code == 400, bad.text
    assert "Invalid host header" in bad.text
    for allowed in ("127.0.0.1:8000", "localhost:8000", "[::1]:8000", "testserver"):
        ok = client.get("/health", headers={"Host": allowed})
        assert ok.status_code == 200, (allowed, ok.status_code, ok.text)


def test_voice_learning_and_admin_reset_enforce_permissions_and_roles(client, db, monkeypatch):
    import src.core.plugins as plugins_mod

    _, user_headers, _ = _two_users(client, db)
    assert client.post("/api/v1/admin/reset", headers=user_headers).status_code == 403

    base = plugins_mod.get_registry()
    manifests = dict(base.manifests)
    manifests["interview"] = base.get("interview").model_copy(
        update={"permissions": [p for p in base.get("interview").permissions if p != "providers.write"]}
    )
    manifests["skills"] = base.get("skills").model_copy(
        update={"permissions": [p for p in base.get("skills").permissions if p != "providers.write"]}
    )
    monkeypatch.setattr(plugins_mod, "_REGISTRY", plugins_mod.PluginRegistry(manifests))

    assert client.post("/api/v1/voice/stt/openai-whisper/key", json={"apiKey": "sk-1"}, headers=HEADERS).status_code == 403
    assert client.post("/api/v1/voice/tts/openai-tts/key", json={"apiKey": "sk-1"}, headers=HEADERS).status_code == 403
    assert client.post("/api/v1/learning/providers/udemy/key", json={"clientId": "a", "clientSecret": "b"}, headers=HEADERS).status_code == 403

