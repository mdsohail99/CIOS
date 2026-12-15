"""Plugin toggle enforcement (spec §17): a disabled toggleable plugin's
API endpoints answer 403; core plugins stay ungated; the plugins-list
endpoints keep working while a plugin is disabled (they are how the UI
learns the flag state).
"""
from __future__ import annotations

import pytest
from _helpers import HEADERS, make_job, make_master_resume

# One representative endpoint per toggleable plugin, plus the status it
# returns while the plugin is enabled (no seed data needed, except
# resume which 404s without a master resume — the fixture seeds one).
TOGGLEABLE = [
    ("jobs", "GET", "/api/v1/jobs", 200),
    ("applications", "GET", "/api/v1/applications", 200),
    ("resume", "GET", "/api/v1/resumes/master", 200),
    ("interview", "GET", "/api/v1/voice/status", 200),
    ("skills", "GET", "/api/v1/skills/gap", 200),
    ("agent", "GET", "/api/v1/agent/browser", 200),
    ("channels", "GET", "/api/v1/channels/status", 200),
]


def _toggle(client, plugin_id, enabled):
    resp = client.post(f"/api/v1/plugins/{plugin_id}/toggle",
                       json={"enabled": enabled}, headers=HEADERS)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"pluginId": plugin_id, "enabled": enabled}


def _call(client, method, path):
    if method == "GET":
        return client.get(path, headers=HEADERS)
    raise AssertionError(method)


@pytest.mark.parametrize("plugin_id,method,path,enabled_status", TOGGLEABLE)
def test_disabled_plugin_endpoint_is_403_and_reenabling_restores_it(
        client, user, db, plugin_id, method, path, enabled_status):
    if plugin_id == "resume":
        make_master_resume(db, user)
    assert _call(client, method, path).status_code == enabled_status
    try:
        _toggle(client, plugin_id, False)
        resp = _call(client, method, path)
        assert resp.status_code == 403, resp.text
        assert resp.json()["code"] == "FORBIDDEN"
        # The list endpoints still answer while the plugin is disabled.
        assert client.get("/api/v1/plugins", headers=HEADERS).status_code == 200
        flags = client.get("/api/v1/feature-flags", headers=HEADERS)
        assert flags.status_code == 200
        assert flags.json()["flags"][plugin_id] is False
    finally:
        _toggle(client, plugin_id, True)
    assert _call(client, method, path).status_code == enabled_status


def test_disabled_plugin_blocks_writes_too(client, user, db):
    job = make_job(db)
    _toggle(client, "applications", False)
    try:
        resp = client.post(f"/api/v1/jobs/{job.id}/apply", json={"mode": "review"},
                           headers={**HEADERS, "Idempotency-Key": "enforcement-test-1"})
        assert resp.status_code == 403, resp.text
    finally:
        _toggle(client, "applications", True)


def test_core_plugins_stay_ungated_while_a_plugin_is_disabled(client, user, db):
    _toggle(client, "jobs", False)
    try:
        # Dashboard (core) and Activity (core) keep serving.
        assert client.get("/api/v1/dashboard/stats", headers=HEADERS).status_code == 200
        assert client.get("/api/v1/audit-log", headers=HEADERS).status_code == 200
        # Settings (core) still serves the toggle surface itself.
        assert client.get("/api/v1/settings", headers=HEADERS).status_code == 200
    finally:
        _toggle(client, "jobs", True)
