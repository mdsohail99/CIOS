"""Plugin manifest system (spec §17): manifest validation, registry
load, toggle behaviour, permission enforcement, central-config-only
storage, and plugin-to-plugin isolation guards.

Uses the shared in-memory-DB fixtures from conftest.py (throwaway test
DB only — never the real cios.db).
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from src.core.event_bus import EVENTS
from src.core.plugins import (
    ManifestError,
    PluginPermissionError,
    PluginRegistry,
    UnknownPluginError,
    load_manifests,
)
from src.models.models import ConfigEntry

HERE = Path(__file__).resolve().parent
SRC = HERE.parent.parent / "src"
PLUGIN_ROOT = SRC / "plugins"

EXPECTED_IDS = {"dashboard", "jobs", "applications", "resume", "interview",
                "skills", "settings", "activity", "agent", "channels"}
CORE_IDS = {"dashboard", "settings", "activity"}
TOGGLEABLE_IDS = EXPECTED_IDS - CORE_IDS

HEADERS = {"X-CIOS-Install-Token": "test-install-token-01"}


def _valid_manifest(**overrides):
    data = {"id": "test-plugin", "name": "Test", "version": "1.0.0",
            "routes": [{"path": "/api/v1/test", "methods": ["GET"], "kind": "api"}],
            "permissions": ["jobs.read"]}
    data.update(overrides)
    return data


def _registry_from(manifests: dict) -> PluginRegistry:
    # load_manifests() globs <dir>/*/manifest.json (design §1), so the
    # fixture manifests live one directory per plugin id.
    import tempfile
    tmp = tempfile.mkdtemp()
    for pid, data in manifests.items():
        pdir = Path(tmp, pid)
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    return PluginRegistry(load_manifests(tmp))


# --- manifest validation ------------------------------------------------

def test_registry_loads_all_nine_manifests():
    from src.core.plugins import get_registry
    registry = get_registry()
    assert set(registry.manifests) == EXPECTED_IDS
    assert all(m.version == "1.0.0" for m in registry.all())


def test_manifests_describe_real_routes_and_permissions():
    from src.core.plugins import get_registry
    registry = get_registry()
    for manifest in registry.all():
        assert manifest.routes, manifest.id
        assert manifest.permissions, manifest.id
        assert manifest.name
        # Every declared event must exist on the bus (this caught
        # "application.prepared" being published but undeclared).
        assert set(manifest.events_published) <= EVENTS, manifest.id
        assert set(manifest.events_subscribed) <= EVENTS, manifest.id
        # Dependencies must resolve to real plugins, with no cycles.
        assert set(manifest.dependencies) <= EXPECTED_IDS, manifest.id
    core = {m.id for m in registry.all() if m.core}
    assert core == CORE_IDS
    assert all(not m.toggleable for m in registry.all() if m.core)
    assert all(m.toggleable for m in registry.all() if not m.core)


@pytest.mark.parametrize("bad,reason", [
    ({"id": "Bad_ID"}, "id must be lowercase slug"),
    ({"version": "1.0"}, "version must be semver"),
    ({"permissions": ["jobs.read", "teleport"]}, "unknown permission"),
    ({"permissions": ["jobs.read", "jobs.read"]}, "duplicate permission"),
    ({"dependencies": ["no-such-plugin"]}, "unknown dependency"),
    ({"dependencies": ["test-plugin"]}, "self dependency"),
    ({"core": True, "toggleable": True}, "core plugin must not be toggleable"),
    ({"routes": []}, "at least one route"),
    ({"routes": [{"path": "api/v1/test", "methods": ["GET"], "kind": "api"}]},
     "api route must start with /api/v1/"),
    ({"routes": [{"path": "/api/v1/test", "methods": ["FLY"], "kind": "api"}]},
     "unknown method"),
    ({"events_published": ["no.such.event"]}, "unknown event"),
    ({"config_schema": {"x": {"type": "integer", "default": "nope"}}},
     "default must match type"),
    ({"config_schema": {"x": {"type": "string", "default": "a", "enum": ["b"]}}},
     "default must be in enum"),
    ({"config_schema": {"x": {"type": "mystery", "default": 1}}},
     "unknown config type"),
    ({"surprise_field": 1}, "unknown manifest field is rejected"),
])
def test_manifest_validation_rejects(bad, reason):
    with pytest.raises(ManifestError):
        _registry_from({"test-plugin": _valid_manifest(**bad)})


def test_manifest_validation_rejects_dependency_cycle():
    a = _valid_manifest(id="a", dependencies=["b"])
    b = _valid_manifest(id="b", dependencies=["a"])
    with pytest.raises(ManifestError, match="cycle"):
        _registry_from({"a": a, "b": b})


def test_manifest_validation_rejects_duplicate_id(tmp_path):
    # With id==dirname enforced, two different directories cannot hold
    # the same id — the duplicate guard is defense-in-depth, exercised
    # here via a second real directory carrying the same manifest.
    # shutil.copytree (not symlink_to): Windows needs Developer Mode or
    # admin rights to create symlinks (WinError 1314).
    (tmp_path / "test-plugin").mkdir()
    (tmp_path / "test-plugin" / "manifest.json").write_text(json.dumps(_valid_manifest()), encoding="utf-8")
    shutil.copytree(tmp_path / "test-plugin", tmp_path / "two")
    with pytest.raises(ManifestError, match="duplicate"):
        load_manifests(tmp_path)


def test_manifest_validation_rejects_id_directory_mismatch(tmp_path):
    # Manifest id must equal its package directory name (design §1).
    (tmp_path / "wrong-dir").mkdir()
    (tmp_path / "wrong-dir" / "manifest.json").write_text(
        json.dumps(_valid_manifest(id="test-plugin")), encoding="utf-8")
    with pytest.raises(ManifestError, match="does not match directory"):
        load_manifests(tmp_path)


def test_manifest_validation_rejects_bad_json(tmp_path):
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "manifest.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ManifestError):
        load_manifests(tmp_path)


# --- permission enforcement ----------------------------------------------

def test_require_permission_grants_only_manifest_permissions():
    from src.core.plugins import get_registry
    registry = get_registry()
    registry.require_permission("jobs", "jobs.read")  # granted: no raise
    with pytest.raises(PluginPermissionError):
        registry.require_permission("jobs", "applications.write")
    with pytest.raises(PluginPermissionError):
        registry.require_permission("jobs", "not.a.permission")
    with pytest.raises(UnknownPluginError):
        registry.require_permission("no-such-plugin", "jobs.read")


# --- toggle behaviour (HTTP) ----------------------------------------------

def test_list_plugins_returns_manifests_with_flags(client, user):
    resp = client.get("/api/v1/plugins", headers=HEADERS)
    assert resp.status_code == 200
    rows = {r["pluginId"]: r for r in resp.json()}
    assert set(rows) == EXPECTED_IDS
    assert rows["jobs"]["name"] == "Jobs"
    assert rows["jobs"]["enabled"] is True
    assert rows["jobs"]["permissions"] == ["jobs.read", "jobs.write"]
    assert rows["dashboard"]["core"] is True
    assert rows["dashboard"]["toggleable"] is False
    assert rows["agent"]["name"] == "Assistant"  # id 'agent', display name Assistant
    assert rows["interview"]["name"] == "Interviews"


def test_toggle_round_trip_persists_in_config_entry(client, user, db):
    resp = client.post("/api/v1/plugins/jobs/toggle", json={"enabled": False}, headers=HEADERS)
    assert resp.status_code == 200
    assert resp.json() == {"pluginId": "jobs", "enabled": False}
    row = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id,
                                       ConfigEntry.plugin_id == "jobs",
                                       ConfigEntry.key == "enabled").first()
    assert row is not None and row.value == {"enabled": False}
    listed = {r["pluginId"]: r["enabled"] for r in client.get("/api/v1/plugins", headers=HEADERS).json()}
    assert listed["jobs"] is False
    client.post("/api/v1/plugins/jobs/toggle", json={"enabled": True}, headers=HEADERS)
    listed = {r["pluginId"]: r["enabled"] for r in client.get("/api/v1/plugins", headers=HEADERS).json()}
    assert listed["jobs"] is True


@pytest.mark.parametrize("pid", ["auth", "core", "dashboard", "settings", "activity"])
def test_toggle_core_plugin_is_forbidden(client, pid):
    resp = client.post(f"/api/v1/plugins/{pid}/toggle", json={"enabled": False}, headers=HEADERS)
    assert resp.status_code == 403


def test_toggle_unknown_plugin_is_404_and_stores_nothing(client, user, db):
    resp = client.post("/api/v1/plugins/not-a-plugin/toggle", json={"enabled": False}, headers=HEADERS)
    assert resp.status_code == 404
    rows = db.query(ConfigEntry).filter(ConfigEntry.plugin_id == "not-a-plugin").all()
    assert rows == []


def test_plugin_detail_and_feature_flags(client):
    resp = client.get("/api/v1/plugins/jobs", headers=HEADERS)
    assert resp.status_code == 200
    assert resp.json()["pluginId"] == "jobs"
    assert client.get("/api/v1/plugins/nope", headers=HEADERS).status_code == 404
    flags = client.get("/api/v1/feature-flags", headers=HEADERS)
    assert flags.status_code == 200
    assert set(flags.json()["flags"]) == EXPECTED_IDS
    assert all(flags.json()["flags"].values())


def test_require_enabled_follows_toggle(client, user, db):
    from src.core.plugins import get_registry
    registry = get_registry()
    assert registry.is_enabled(db, user.id, "jobs") is True
    registry.require_enabled(db, user.id, "jobs")
    client.post("/api/v1/plugins/jobs/toggle", json={"enabled": False}, headers=HEADERS)
    assert registry.is_enabled(db, user.id, "jobs") is False
    with pytest.raises(PluginPermissionError):
        registry.require_enabled(db, user.id, "jobs")
    with pytest.raises(UnknownPluginError):
        registry.is_enabled(db, user.id, "nope")


# --- per-plugin config: central ConfigEntry only ---------------------------

def test_plugin_config_get_returns_defaults(client):
    resp = client.get("/api/v1/plugins/jobs/config", headers=HEADERS)
    assert resp.status_code == 200
    config = resp.json()["config"]
    assert config["resultsPerPage"] == 20
    assert config["locations"] == []
    assert config["minMatch"] is None
    assert config["salaryMustBeDisclosed"] is False
    assert client.get("/api/v1/plugins/nope/config", headers=HEADERS).status_code == 404


def test_plugin_config_put_declared_key_stores_one_config_entry_row(client, user, db):
    resp = client.put("/api/v1/plugins/jobs/config", json={"config": {"resultsPerPage": 50}},
                      headers=HEADERS)
    assert resp.status_code == 200
    assert resp.json()["config"]["resultsPerPage"] == 50
    rows = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id,
                                        ConfigEntry.plugin_id == "jobs",
                                        ConfigEntry.key == "config").all()
    assert len(rows) == 1
    assert rows[0].value == {"resultsPerPage": 50}
    # A second PUT merges into the same row; no second row appears.
    # (The endpoint runs on its own session, so expire this session's
    # cached copy before re-reading.)
    client.put("/api/v1/plugins/jobs/config", json={"config": {"resultsPerPage": 25}}, headers=HEADERS)
    db.expire_all()
    rows = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id,
                                        ConfigEntry.plugin_id == "jobs",
                                        ConfigEntry.key == "config").all()
    assert len(rows) == 1 and rows[0].value == {"resultsPerPage": 25}
    assert rows[0].version == 2
    # GET reflects the stored value.
    assert client.get("/api/v1/plugins/jobs/config", headers=HEADERS).json()["config"]["resultsPerPage"] == 25


def test_plugin_config_put_applications_declared_key(client, user, db):
    resp = client.put("/api/v1/plugins/applications/config",
                      json={"config": {"followUpAfterDays": 14}}, headers=HEADERS)
    assert resp.status_code == 200
    assert resp.json()["config"]["followUpAfterDays"] == 14


@pytest.mark.parametrize("body,reason", [
    ({"config": {"noSuchKey": 1}}, "undeclared key"),
    ({"config": {"resultsPerPage": "fifty"}}, "wrong type"),
    ({"config": {"resultsPerPage": 0}}, "below minimum"),
    ({"config": {"resultsPerPage": 101}}, "above maximum"),
    ({"config": {"resultsPerPage": True}}, "bool is not an integer"),
    ({"config": {"locations": ["Sydney"]}}, "core-owned key must use PATCH /settings"),
])
def test_plugin_config_put_rejects_and_stores_nothing(client, user, db, body, reason):
    resp = client.put("/api/v1/plugins/jobs/config", json=body, headers=HEADERS)
    assert resp.status_code == 422, reason
    rows = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id,
                                        ConfigEntry.plugin_id == "jobs",
                                        ConfigEntry.key == "config").all()
    assert rows == [], reason


def test_plugin_config_put_unknown_plugin_is_404(client):
    assert client.put("/api/v1/plugins/nope/config", json={"config": {}},
                      headers=HEADERS).status_code == 404


def test_no_plugin_config_is_stored_outside_config_entry():
    """Static guard: the only places that construct a ConfigEntry row
    are the central config paths — the plugin registry, the settings
    router (toggles / provider + MCP catalog seeds, alert sink), the jobs router
    (saved-job data rows, not config), the learning router
    (learning-provider catalog seeds, same central pattern as LLM
    providers), the digest service (delivery-dedupe flags, data not
    config), the MCP client registry, the Gmail sync service
    (per-user gmail.send consent record, same central pattern — the
    OAuth callback records what Google actually granted for that user),
    the calendar service (per-user calendar.events consent record,
    same central pattern as the Gmail send record), and the auth
    provider module (install-level sign-in provider choice + fields,
    ADR-027 — the same central pattern: the choice is stored in the
    central config table, never in a plugin-local store; auth is core,
    not a plugin).
    A plugin must never gain its own settings store; adding a new
    ConfigEntry construction site fails this test until the allowlist
    is reviewed."""
    allowed = {
        SRC / "core" / "plugins.py",
        SRC / "core" / "auth_providers.py",
        SRC / "plugins" / "settings" / "subrouters" / "preferences.py",
        SRC / "plugins" / "settings" / "subrouters" / "providers.py",
        SRC / "plugins" / "settings" / "subrouters" / "sources.py",
        SRC / "plugins" / "jobs" / "router.py",
        SRC / "plugins" / "skills" / "router.py",
        SRC / "plugins" / "jobs" / "services" / "digest.py",
        SRC / "mcp" / "client.py",
        SRC / "services" / "gmail_sync.py",
        SRC / "services" / "calendar.py",
    }
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        if "ConfigEntry(id=" in path.read_text(encoding="utf-8") and path not in allowed:
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == []


def test_no_router_imports_another_router():
    """Static guard for plugin-to-plugin isolation: routers may import
    core, models, schemas, serializers and services — never another
    router module. (Fixed 2026-12-01: settings no longer imports the
    applications router's serializer; it lives in serializers.py.)"""
    offenders = []
    for path in sorted((SRC / "routers").glob("*.py")):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if re.match(r"from \.(\w+) import", stripped) or stripped.startswith("from ..routers"):
                offenders.append(f"{path.name}: {stripped}")
    assert offenders == []


def test_agent_runner_does_not_import_any_router():
    """The agent plugin previously imported the settings router for
    the provider catalog; the catalog now lives in core. The Gmail
    sync implementation moved to services/gmail_sync.py (design §8),
    so no module in src may import a router module any more — the
    digest service's old ``routers.email`` import is gone with its
    move into the jobs plugin."""
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "main.py":
            continue  # core wiring: main mounts every router, by design
        text = path.read_text(encoding="utf-8")
        if "routers.email" in text or "routers.settings" in text or "routers.applications" in text:
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == []
