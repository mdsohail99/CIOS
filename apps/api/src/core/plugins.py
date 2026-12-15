"""Plugin manifest system (spec §17, as actually built 2026-12-01).

What this is
------------
A manifest + registry for the nine product sections (Dashboard, Jobs,
Applications, Resume, Interviews, Skills, Settings, Activity,
Assistant). Each section has one JSON manifest in
``plugins/<id>/manifest.json`` declaring what already exists: id, name,
version, routes (API + UI), permissions, config schema, dependencies,
and the events it publishes/subscribes to. The registry loads and
validates every manifest at startup; an invalid manifest fails loudly
(``ManifestError`` raised from ``get_registry()`` / app startup) —
never silently skipped.

What this is NOT (honest scope)
--------------------------------
* **Closed-packed code packages.** Each of the nine sections IS a
  package: backend code lives in ``apps/api/src/plugins/<id>/``
  (``manifest.json``, ``router.py``, ``services/``, ``__init__.py``)
  and the registry globs ``plugins/*/manifest.json`` and mounts the
  router by convention (``src.plugins.<id>.router``). The manifest's
  ``frontend`` field records the section's new frontend package
  directory (``apps/web/src/plugins/<id>/``).
* **Not per-user / per-plan feature flags.** The enabled flag is one
  per-user flag per plugin (``ConfigEntry`` key ``"enabled"``), read
  by the frontend from ``GET /api/v1/plugins`` / ``GET
  /api/v1/feature-flags``. There is no plan tier, so there is nothing
  per-plan to flag against yet.
* **Not a sandbox.** In-process Python cannot prevent a module from
  importing another module. Permission enforcement happens at the
  boundaries core controls: manifest validation at load, toggle
  validation (unknown plugin -> 404, core plugin -> 403), config
  writes validated against the manifest schema (undeclared key, wrong
  type or out-of-range value -> rejected, nothing stored), and
  ``require_permission`` / ``require_enabled`` gates that plugin code
  and endpoints call — ``require_permission`` is also available as a
  FastAPI dependency (``require_permission(plugin_id, permission,
  *roles)``) so sensitive request paths enforce the manifest
  permission at request time, with an optional owner/admin role
  check on top. Direct cross-module imports are guarded by a
  static test (``tests/unit/test_plugins.py``) plus the audit in
  ``docs/architecture/plugins.md`` — not by the runtime.

Central-config-only storage
---------------------------
Per-plugin config is stored ONLY in the central ``ConfigEntry`` table
(no per-plugin settings file, table, or side store):

* key ``"enabled"`` — the feature flag (one row per user per plugin).
* key ``"config"`` — one row per user per plugin holding the validated
  ``config_entry``-stored keys from the manifest's ``config_schema``.
* Keys whose ``storage`` is ``"core.settings"`` already live in the
  core ``settings`` table (automation / search preferences owned by
  core, e.g. ``mode``, ``locations``); the registry reads them for
  ``GET .../config`` but refuses to write them there — writes go
  through ``PATCH /api/v1/settings``. Plugins never store their own
  settings anywhere else; see ``docs/architecture/plugins.md``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import Request
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from ..models.models import ConfigEntry, Settings
from .event_bus import EVENTS

PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "plugins"

# Permissions a plugin may be granted. A manifest may only list
# permissions from this vocabulary; anything else fails validation.
PERMISSIONS = frozenset({
    "dashboard.read",
    "jobs.read", "jobs.write",
    "applications.read", "applications.write", "applications.submit",
    "resume.read", "resume.write", "resume.tailor",
    "interviews.read", "interviews.write",
    "skills.read",
    "settings.read", "settings.write",
    "activity.read",
    "agent.chat", "agent.browser",
    "email.read",
    "providers.read", "providers.write",
    "mcp.call",
    "channels.read", "channels.write",
    "config.read", "config.write",
    "events.publish", "events.subscribe",
})

# Plugin ids that are core and can never be toggled off, even though
# they have manifests. "auth" and "core" have no manifest (auth is
# core, not a plugin — spec §6) and are blocked by the toggle endpoint
# itself; the core manifests below are blocked by the registry.
CORE_PLUGIN_IDS = frozenset({"dashboard", "settings", "activity"})

_ID_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_CONFIG_TYPES = ("string", "integer", "number", "boolean", "string_list", "object")


class ManifestError(ValueError):
    """A manifest is invalid, or a manifest rule was violated.

    Raised at load time (startup fails loudly) and at the config/toggle
    boundary. A ``ValueError`` subclass so callers can catch it as a
    plain validation failure; the API layer maps it to 422/403/404.
    """


class UnknownPluginError(ManifestError):
    """No manifest with this id exists."""


class PluginPermissionError(ManifestError):
    """The plugin does not hold the permission, or is core / disabled."""


class ConfigField(BaseModel):
    model_config = {"extra": "forbid"}

    type: str
    default: object = None
    description: str = ""
    storage: str = "config_entry"  # config_entry | core.settings
    minimum: float | None = None
    maximum: float | None = None
    enum: list[str] | None = None

    @field_validator("type")
    @classmethod
    def _type(cls, v: str) -> str:
        if v not in _CONFIG_TYPES:
            raise ValueError(f"unknown config type {v!r}; expected one of {sorted(_CONFIG_TYPES)}")
        return v

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str) -> str:
        if v not in ("config_entry", "core.settings"):
            raise ValueError(f"unknown config storage {v!r}; expected 'config_entry' or 'core.settings'")
        return v

    @model_validator(mode="after")
    def _default_matches(self) -> ConfigField:
        if self.default is not None and not _value_matches_type(self.default, self.type):
            raise ValueError(f"default {self.default!r} does not match type {self.type!r}")
        if self.enum is not None:
            if self.type != "string":
                raise ValueError("enum is only valid for type 'string'")
            if self.default is not None and self.default not in self.enum:
                raise ValueError(f"default {self.default!r} is not in enum {self.enum}")
        if self.minimum is not None and self.type not in ("integer", "number"):
            raise ValueError("minimum is only valid for integer/number config")
        if self.maximum is not None and self.type not in ("integer", "number"):
            raise ValueError("maximum is only valid for integer/number config")
        return self


class ManifestRoute(BaseModel):
    model_config = {"extra": "forbid"}

    path: str
    methods: list[str] = Field(default_factory=lambda: ["GET"])
    kind: str = "api"  # api | ui | ws

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in ("api", "ui", "ws"):
            raise ValueError(f"unknown route kind {v!r}; expected 'api', 'ui', or 'ws'")
        return v

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if not v.startswith("/"):
            raise ValueError(f"route path {v!r} must start with '/'")
        return v

    @model_validator(mode="after")
    def _api_prefix(self) -> ManifestRoute:
        if self.kind in ("api", "ws") and not (
            self.path.startswith("/api/v1/") or self.path.startswith("/auth/")
        ):
            raise ValueError(f"{self.kind} route {self.path!r} must start with /api/v1/ or /auth/")
        if self.kind == "ws":
            if not self.methods or any(m != "WS" for m in self.methods):
                raise ValueError(f"ws route {self.path!r} must declare methods ['WS'], got {self.methods}")
        elif any(m not in ("GET", "POST", "PUT", "PATCH", "DELETE") for m in self.methods):
            raise ValueError(f"unknown method in {self.methods}")
        return self


class ManifestFrontend(BaseModel):
    model_config = {"extra": "forbid"}

    # UI route, or null when the section has no page of its own
    # (Assistant is a docked panel, not a page).
    route: str | None = None
    page: str | None = None
    feature_dir: str | None = None
    note: str = ""


class PluginManifest(BaseModel):
    """One section's manifest. ``extra='forbid'``: an unknown field is
    a validation failure, not something silently ignored."""
    model_config = {"extra": "forbid"}

    id: str
    name: str
    description: str = ""
    version: str
    core: bool = False
    toggleable: bool = True
    routes: list[ManifestRoute] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    config_schema: dict[str, ConfigField] = Field(default_factory=dict)
    dependencies: list[str] = Field(default_factory=list)
    events_published: list[str] = Field(default_factory=list)
    events_subscribed: list[str] = Field(default_factory=list)
    frontend: ManifestFrontend = Field(default_factory=ManifestFrontend)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"plugin id {v!r} must match ^[a-z][a-z0-9-]*$")
        if len(v) > 40:
            raise ValueError("plugin id must be at most 40 characters")
        return v

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        if not _VERSION_RE.match(v):
            raise ValueError(f"plugin version {v!r} must be semver X.Y.Z")
        return v

    @field_validator("permissions")
    @classmethod
    def _permissions(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - PERMISSIONS)
        if unknown:
            raise ValueError(f"unknown permissions: {unknown}; allowed: {sorted(PERMISSIONS)}")
        if len(v) != len(set(v)):
            raise ValueError("duplicate permission in manifest")
        return v

    @field_validator("events_published", "events_subscribed")
    @classmethod
    def _events(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - EVENTS)
        if unknown:
            raise ValueError(f"unknown events: {unknown}; known events: {sorted(EVENTS)}")
        return v

    @model_validator(mode="after")
    def _cross_checks(self) -> PluginManifest:
        if self.core and self.toggleable:
            raise ValueError(f"core plugin {self.id!r} must not be toggleable")
        if self.id in self.dependencies:
            raise ValueError(f"plugin {self.id!r} cannot depend on itself")
        if len(self.dependencies) != len(set(self.dependencies)):
            raise ValueError(f"plugin {self.id!r} lists a dependency twice")
        if not self.routes:
            raise ValueError(f"plugin {self.id!r} must declare at least one route")
        return self


def _value_matches_type(value: object, type_name: str) -> bool:
    # bool is a subclass of int: check it first, always.
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "string_list":
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if type_name == "object":
        return isinstance(value, dict)
    return False


def _validate_config_value(key: str, field: ConfigField, value: object) -> None:
    """Fail loudly on a config value the manifest does not allow.

    Raises ``ManifestError`` (mapped to 422 by the API layer). Nothing
    is stored when this raises — the caller must validate before any
    write, so a violation can never half-persist.
    """
    if value is None:
        return  # null clears / means "no value"; defaults apply on read
    if not _value_matches_type(value, field.type):
        raise ManifestError(f"config key {key!r} must be {field.type}, got {type(value).__name__}")
    if field.enum is not None and value not in field.enum:
        raise ManifestError(f"config key {key!r} must be one of {field.enum}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if field.minimum is not None and value < field.minimum:
            raise ManifestError(f"config key {key!r} must be >= {field.minimum}")
        if field.maximum is not None and value > field.maximum:
            raise ManifestError(f"config key {key!r} must be <= {field.maximum}")


# Settings-table columns backing the manifest keys whose storage is
# "core.settings": manifest key -> (Settings attribute, default).
# These preferences already live in the core settings table; the
# registry reads them for GET .../config but never writes them — a
# write is rejected with a pointer to PATCH /api/v1/settings.
CORE_SETTINGS_ATTRS: dict[str, tuple[str, object]] = {
    "mode": ("mode", "review"),
    "autoCapPerDay": ("auto_cap_per_day", 10),
    "autoStopped": ("auto_stopped", False),
    "minMatch": ("min_match", None),
    "salaryMin": ("salary_min", None),
    "salaryMustBeDisclosed": ("salary_must_be_disclosed", False),
    "allowAutoApplyUndisclosedSalary": ("allow_auto_apply_undisclosed_salary", False),
    "locations": ("locations", []),
    "jobTypes": ("job_types", []),
    "notificationPreferences": ("notification_preferences", {}),
}


def _load_manifest_file(path: Path) -> PluginManifest:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"manifest {path.name} is not readable JSON: {exc}") from exc
    try:
        return PluginManifest.model_validate(data)
    except ValidationError as exc:
        raise ManifestError(f"manifest {path.name} is invalid: {exc}") from exc


def load_manifests(directory: Path | str = PLUGIN_ROOT) -> dict[str, PluginManifest]:
    """Load + validate every ``*/manifest.json`` under ``directory``.

    Fails loudly on: unreadable/invalid JSON, duplicate ids, a manifest
    id that does not match its directory name, unknown dependencies,
    self-dependencies, dependency cycles, core plugins marked
    toggleable, unknown permissions/events, and config defaults that do
    not match their declared type. Returns ``{}`` only when the
    directory holds no manifests at all (callers that need the nine
    product sections treat an empty registry as an error).
    """
    directory = Path(directory)
    if not directory.is_dir():
        raise ManifestError(f"plugin manifest directory {directory} does not exist")
    manifests: dict[str, PluginManifest] = {}
    for path in sorted(directory.glob("*/manifest.json")):
        manifest = _load_manifest_file(path)
        if manifest.id in manifests:
            raise ManifestError(f"duplicate plugin id {manifest.id!r} in {path.name}")
        if manifest.id != path.parent.name:
            raise ManifestError(
                f"manifest id {manifest.id!r} does not match directory {path.parent.name!r} in {path}")
        manifests[manifest.id] = manifest
    for manifest in manifests.values():
        for dep in manifest.dependencies:
            if dep not in manifests:
                raise ManifestError(
                    f"plugin {manifest.id!r} depends on unknown plugin {dep!r}")
    # Dependency cycles: a cycle means no load order exists.
    visiting: set[str] = set()
    visited: set[str] = set()

    def _visit(pid: str, stack: list[str]) -> None:
        if pid in visited:
            return
        if pid in visiting:
            raise ManifestError(
                f"plugin dependency cycle: {' -> '.join(stack + [pid])}")
        visiting.add(pid)
        for dep in manifests[pid].dependencies:
            _visit(dep, stack + [pid])
        visiting.discard(pid)
        visited.add(pid)

    for pid in manifests:
        _visit(pid, [])
    return manifests


class PluginRegistry:
    """The loaded manifests plus the central-config flag/config access.

    All per-plugin state reads/writes go through here and land in
    ``ConfigEntry`` — see the module docstring. ``db`` is a SQLAlchemy
    session; the registry never opens its own session.
    """

    def __init__(self, manifests: dict[str, PluginManifest]):
        self.manifests = dict(manifests)

    # -- lookup ------------------------------------------------------
    def get(self, plugin_id: str) -> PluginManifest:
        try:
            return self.manifests[plugin_id]
        except KeyError:
            raise UnknownPluginError(f"unknown plugin {plugin_id!r}") from None

    def all(self) -> list[PluginManifest]:
        return [self.manifests[pid] for pid in sorted(self.manifests)]

    def router_module(self, plugin_id: str):
        """The plugin's router module, by convention:
        ``src.plugins.<id>.router`` exposing ``router`` (design §1/§5.1).
        No manifest field is needed for routing; the route-agreement
        test enforces that the module's routes match the manifest."""
        import importlib

        return importlib.import_module(f".plugins.{plugin_id}.router", "src")

    def is_core(self, plugin_id: str) -> bool:
        return self.get(plugin_id).core

    # -- permissions ---------------------------------------------------
    def require_permission(self, plugin_id: str, permission: str) -> None:
        """Fail loudly when a plugin acts outside its manifest.

        Raises ``PluginPermissionError`` when the plugin id is unknown,
        the permission is not in the manifest, or the permission is
        not in the known vocabulary at all.
        """
        if permission not in PERMISSIONS:
            raise PluginPermissionError(f"unknown permission {permission!r}")
        manifest = self.get(plugin_id)
        if permission not in manifest.permissions:
            raise PluginPermissionError(
                f"plugin {plugin_id!r} does not hold permission {permission!r}; "
                f"its manifest grants {sorted(manifest.permissions)}")

    # -- feature flags (per-user enabled state) ------------------------
    def _enabled_row(self, db, user_id: str, plugin_id: str):
        return db.query(ConfigEntry).filter(
            ConfigEntry.user_id == user_id, ConfigEntry.plugin_id == plugin_id,
            ConfigEntry.key == "enabled").first()

    def enabled_map(self, db, user_id: str) -> dict[str, bool]:
        rows = db.query(ConfigEntry).filter(
            ConfigEntry.user_id == user_id, ConfigEntry.key == "enabled").all()
        stored = {r.plugin_id: bool((r.value or {}).get("enabled", True)) for r in rows}
        return {pid: stored.get(pid, True) for pid in self.manifests}

    def is_enabled(self, db, user_id: str, plugin_id: str) -> bool:
        self.get(plugin_id)  # unknown plugin fails loudly, never defaults on
        return self.enabled_map(db, user_id)[plugin_id]

    def require_enabled(self, db, user_id: str, plugin_id: str) -> None:
        if not self.is_enabled(db, user_id, plugin_id):
            raise PluginPermissionError(f"plugin {plugin_id!r} is disabled for this user")


    def set_enabled(self, db, user_id: str, plugin_id: str, enabled: bool,
                    updated_by: str) -> None:
        """Persist the feature flag. Core plugins cannot be toggled;
        unknown plugins cannot be toggled either (previously any
        string was accepted and stored). Caller writes the audit row.
        """
        manifest = self.get(plugin_id)
        if manifest.core or not manifest.toggleable:
            raise PluginPermissionError(
                f"plugin {plugin_id!r} is core and cannot be toggled off")
        row = self._enabled_row(db, user_id, plugin_id)
        if row:
            row.value = {"enabled": bool(enabled)}
            row.version += 1
            row.updated_by = updated_by
        else:
            import uuid as _uuid
            db.add(ConfigEntry(id=str(_uuid.uuid4()), user_id=user_id, plugin_id=plugin_id,
                               key="enabled", value={"enabled": bool(enabled)},
                               updated_by=updated_by))

    def feature_flags(self, db, user_id: str) -> dict[str, bool]:
        return self.enabled_map(db, user_id)

    # -- per-plugin config (central ConfigEntry only) ------------------
    def _config_row(self, db, user_id: str, plugin_id: str):
        return db.query(ConfigEntry).filter(
            ConfigEntry.user_id == user_id, ConfigEntry.plugin_id == plugin_id,
            ConfigEntry.key == "config").first()

    def _core_settings_values(self, db, user_id: str) -> dict[str, object]:
        row = db.query(Settings).filter(Settings.user_id == user_id).first()
        values: dict[str, object] = {}
        for key, (attr, default) in CORE_SETTINGS_ATTRS.items():
            raw = getattr(row, attr, None) if row is not None else None
            values[key] = default if raw is None else raw
        return values

    def get_plugin_config(self, db, user_id: str, plugin_id: str) -> dict[str, object]:
        """Effective config: manifest defaults, overlaid with stored
        values. ``config_entry`` keys come from the plugin's ``config``
        ConfigEntry row; ``core.settings`` keys are read from the core
        settings table (never written by plugins)."""
        manifest = self.get(plugin_id)
        row = self._config_row(db, user_id, plugin_id)
        stored = (row.value or {}) if row is not None else {}
        if not isinstance(stored, dict):
            stored = {}
        core_values = self._core_settings_values(db, user_id)
        out: dict[str, object] = {}
        for key, field in manifest.config_schema.items():
            if field.storage == "core.settings":
                out[key] = core_values.get(key, field.default)
            else:
                out[key] = stored.get(key, field.default)
        return out

    def set_plugin_config(self, db, user_id: str, plugin_id: str,
                          values: dict, updated_by: str) -> dict[str, object]:
        """Validate-then-store plugin config. Only ``config_entry``
        keys from the manifest's schema are accepted; anything else
        raises ``ManifestError`` and nothing is stored:

        * unknown key -> rejected (a plugin cannot invent settings);
        * ``core.settings`` key -> rejected with a pointer to
          ``PATCH /api/v1/settings`` (that table is core-owned);
        * wrong type / out-of-range / off-enum -> rejected.
        """
        manifest = self.get(plugin_id)
        if not isinstance(values, dict):
            raise ManifestError("config must be an object")
        for key, value in values.items():
            field = manifest.config_schema.get(key)
            if field is None:
                raise ManifestError(
                    f"plugin {plugin_id!r} has no declared config key {key!r}; "
                    f"declared keys: {sorted(manifest.config_schema)}")
            if field.storage != "config_entry":
                raise ManifestError(
                    f"config key {key!r} is owned by core settings; "
                    f"change it via PATCH /api/v1/settings, not plugin config")
            _validate_config_value(key, field, value)
        row = self._config_row(db, user_id, plugin_id)
        merged = dict((row.value or {}) if row else {})
        merged.update(values)
        if row:
            row.value = merged
            row.version += 1
            row.updated_by = updated_by
        else:
            import uuid as _uuid
            db.add(ConfigEntry(id=str(_uuid.uuid4()), user_id=user_id, plugin_id=plugin_id,
                               key="config", value=merged, updated_by=updated_by))
        # Flush so the re-read below sees the new/updated row even on
        # sessions with autoflush off (the caller still owns commit).
        db.flush()
        return self.get_plugin_config(db, user_id, plugin_id)


_REGISTRY: PluginRegistry | None = None


def get_registry() -> PluginRegistry:
    """The process-wide registry, loaded once at first use.

    Loads (and validates) the manifests from ``PLUGIN_ROOT``. An
    invalid manifest raises ``ManifestError`` here — app startup calls
    this explicitly so a bad manifest fails the boot, loudly, instead
    of serving a half-registered plugin system.
    """
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = PluginRegistry(load_manifests(PLUGIN_ROOT))
    return _REGISTRY


def reset_registry() -> None:
    """Test-only: drop the cached registry so the next ``get_registry``
    call reloads the manifests from disk."""
    global _REGISTRY
    _REGISTRY = None


def require_plugin_enabled(plugin_id: str):
    """Return a FastAPI router dependency enforcing the feature flag.

    A disabled toggleable plugin's endpoints answer 403 (``FORBIDDEN``)
    instead of serving data — this is what makes the Settings toggles
    real. Core plugins are never passed here (they cannot be toggled,
    and their routers stay ungated), and the settings router — which
    serves ``GET /api/v1/plugins`` / ``/api/v1/feature-flags`` — is
    never gated either, so the UI can always learn the flag state.
    The ``database`` / ``security`` imports are local: this module is
    imported at app boot before those are safe to import at top level.
    """
    from fastapi import Depends, HTTPException

    from .database import get_db
    from .security import get_current_user

    def _require_plugin_enabled(db=Depends(get_db), user=Depends(get_current_user)):
        try:
            get_registry().require_enabled(db, user.id, plugin_id)
        except PluginPermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from None

    return _require_plugin_enabled


def require_permission(plugin_id: str, permission: str, *roles: str):
    """Return a FastAPI dependency enforcing a manifest permission on
    the request path (spec §17: previously unit-tested only, with zero
    request-path call sites).

    Two checks, in order:

    1. Plugin capability — ``registry.require_permission(plugin_id,
       permission)``: 403 when the serving plugin's manifest does not
       grant ``permission`` (unknown plugin, unknown permission, or
       ungranted permission all refuse). This answers "may this
       surface do this at all", and it is what makes narrowing a
       manifest actually refuse traffic.
    2. Caller role — only when ``roles`` are given: the JWT role (or
       ``owner`` for the local-install token, decided exactly as
       ``security.require_role`` decides it). 403 when the caller's
       role is not listed. This is the user half: install-wide
       operations pass ``("owner", "admin")``; a signed-in user
       acting on their own data passes no roles.

    ``Request`` is imported at module top level (not inside this
    factory): the module uses ``from __future__ import annotations``,
    so the ``request: Request`` annotation is a string that FastAPI
    resolves via module globals — a locally-imported ``Request``
    would not resolve and FastAPI would treat ``request`` as a
    required query parameter instead of the request object.

    No permission is invented here: ``permission`` must already be in
    the ``PERMISSIONS`` vocabulary and granted by the plugin's
    manifest, or the endpoint refuses every caller. Returns the
    authenticated user, so it can replace ``get_current_user`` /
    ``require_role`` in an endpoint's ``user`` parameter, or be used
    as an extra ``_perm`` dependency alongside them.
    """
    from fastapi import Depends, HTTPException

    from .security import get_current_user

    def _require_permission(request: Request, user=Depends(get_current_user)):
        try:
            get_registry().require_permission(plugin_id, permission)
        except ManifestError as exc:
            # PluginPermissionError (ungranted / unknown permission)
            # and UnknownPluginError are both ManifestErrors: either
            # way the endpoint refuses the caller with 403.
            raise HTTPException(status_code=403, detail=str(exc)) from None
        if roles:
            role = getattr(request.state, "role", "user")
            if role not in roles:
                raise HTTPException(status_code=403, detail="Insufficient role")
        return user

    return _require_permission
