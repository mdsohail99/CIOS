"""Smoke: health, auth required, jobs list, settings, audit log."""
from __future__ import annotations

from _helpers import HEADERS, make_job


def test_health(client):
    assert client.get("/health").status_code == 200


def test_jobs_requires_auth(client):
    assert client.get("/api/v1/jobs").status_code == 401


def test_jobs_list_with_auth(client, db, user):
    make_job(db)
    r = client.get("/api/v1/jobs", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 1
    assert r.json()["items"][0]["source"] == "adzuna"


def test_settings_roundtrip(client, db, user):
    r = client.patch("/api/v1/settings", json={"mode": "review", "autoCapPerDay": 5}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["autoCapPerDay"] == 5
    assert client.get("/api/v1/settings", headers=HEADERS).json()["mode"] == "review"


def test_settings_save_with_undisclosed_salary_flag_and_blocklist(client, db, user):
    # Regression (QA round 2, C1): the Settings UI always sends
    # allowAutoApplyUndisclosedSalary; the handler read the snake_case
    # attribute and every save failed with a 500 AttributeError.
    r = client.patch("/api/v1/settings", json={
        "mode": "review", "allowAutoApplyUndisclosedSalary": False,
        "blocklistedCompanies": ["Acme Pty Ltd"], "blocklistedKeywords": ["crypto"],
    }, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["allowAutoApplyUndisclosedSalary"] is False
    assert r.json()["blocklistedCompanies"] == ["Acme Pty Ltd"]
    assert r.json()["blocklistedKeywords"] == ["crypto"]
    again = client.get("/api/v1/settings", headers=HEADERS).json()
    assert again["blocklistedCompanies"] == ["Acme Pty Ltd"]


def test_clearing_profile_name_removes_it(client, db, user):
    # Regression (QA round 3): clearing "Your name" and saving reported
    # success while the old name stayed — null was treated as "no change".
    r = client.patch("/auth/me", json={"name": "QA Test Person"}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["name"] == "QA Test Person"
    r = client.patch("/auth/me", json={"name": ""}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["name"] is None
    assert client.get("/auth/me", headers=HEADERS).json()["name"] is None
    # Explicit null clears too; omitting the field leaves the name alone.
    client.patch("/auth/me", json={"name": "Back Again"}, headers=HEADERS)
    r = client.patch("/auth/me", json={"name": None}, headers=HEADERS)
    assert r.json()["name"] is None
    client.patch("/auth/me", json={"name": "Stays"}, headers=HEADERS)
    r = client.patch("/auth/me", json={}, headers=HEADERS)
    assert r.json()["name"] == "Stays"


def test_plugin_toggles_survive_reload(client, db, user):
    # Regression (QA round 3): the Settings page initialised every
    # plugin toggle to On and never loaded the stored state.
    r = client.get("/api/v1/plugins", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert {p["pluginId"]: p["enabled"] for p in r.json()}["jobs"] is True
    r = client.post("/api/v1/plugins/jobs/toggle", json={"enabled": False}, headers=HEADERS)
    assert r.status_code == 200, r.text
    states = {p["pluginId"]: p["enabled"] for p in client.get("/api/v1/plugins", headers=HEADERS).json()}
    assert states["jobs"] is False
    assert states["resume"] is True


def test_audit_log_readable(client, db, user):
    r = client.get("/api/v1/audit-log", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert "items" in r.json()
