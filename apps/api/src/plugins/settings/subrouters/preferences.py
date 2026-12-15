"""Settings preferences: settings, plugins/flags, saved searches, alerts
sink, central config."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ....core.audit import write_audit
from ....core.database import get_db
from ....core.event_bus import publish
from ....core.plugins import (
    ManifestError,
    PluginPermissionError,
    UnknownPluginError,
    get_registry,
    require_permission,
)
from ....core.profiles import (
    clean_str_list,
    get_account_timezone,
    get_active_profile,
    get_or_create_active_profile,
    sync_account_timezone,
    validate_remote_preference,
)
from ....core.security import get_current_user, get_user_settings
from ....core.user_prefs import (
    DEFAULT_HOURS_PER_WEEK,
    effective_currency,
    normalize_currency,
    normalize_hours_per_week,
    normalize_locale,
)
from ....models.models import ConfigEntry, ModeHistory, SavedSearch, Settings
from ....schemas import ConfigOut, SavedSearchInput, SavedSearchOut, SettingsInput, SettingsOut
from . import PluginConfigIn, PluginToggleIn

api = APIRouter(tags=["Settings"])


def settings_out(s: Settings, db=None) -> SettingsOut:
    # Job-targeting rules and blocklists live on the active Profile (with
    # Settings keeping mirrored fields for backward compatibility).
    # Timezone is account-wide across profiles.
    profile = get_active_profile(db, s.user_id) if db is not None else None
    tz = get_account_timezone(db, s.user_id) if db is not None else None
    return SettingsOut(mode=s.mode, autoCapPerDay=s.auto_cap_per_day, autoAppliedToday=s.auto_applied_today,
                       autoStopped=bool(s.auto_stopped), minMatch=s.min_match,
                       timezone=tz,
                       # Effective currency: explicit choice, else the
                       # locale's currency, else the global fallback.
                       # currencyOverride is the stored explicit choice
                       # (None = derive from locale).
                       currency=effective_currency(s.currency, s.locale),
                       currencyOverride=s.currency,
                       locale=s.locale,
                       hoursPerWeek=s.hours_per_week or DEFAULT_HOURS_PER_WEEK,
                       salaryMin=float(s.salary_min) if s.salary_min is not None else None,
                       salaryMustBeDisclosed=bool(s.salary_must_be_disclosed),
                       allowAutoApplyUndisclosedSalary=bool(s.allow_auto_apply_undisclosed_salary),
                       locations=list(s.locations or []), jobTypes=list(s.job_types or []),
                       notificationPreferences=dict(s.notification_preferences or {}),
                       blocklistedCompanies=list(profile.blocklisted_companies or []) if profile else [],
                       blocklistedKeywords=list(profile.blocklisted_keywords or []) if profile else [],
                       activeProfileId=profile.id if profile else None,
                       activeProfileName=profile.name if profile else None,
                       roles=list(profile.roles or []) if profile else [],
                       industries=list(profile.industries or []) if profile else [],
                       remotePreference=profile.remote_preference if profile else None)


@api.get("/api/v1/settings", response_model=SettingsOut)
def get_settings(db: Session = Depends(get_db), user=Depends(get_current_user),
                 _perm=Depends(require_permission("settings", "settings.read"))):
    return settings_out(get_user_settings(db, uuid.UUID(user.id)), db)


@api.patch("/api/v1/settings", response_model=SettingsOut)
def update_settings(body: SettingsInput, db: Session = Depends(get_db), user=Depends(get_current_user),
                    _perm=Depends(require_permission("settings", "settings.write"))):
    s = get_user_settings(db, uuid.UUID(user.id))
    old_mode = s.mode
    if body.mode is not None:
        if body.mode not in ("review", "hybrid", "auto"):
            raise HTTPException(status_code=422, detail="Invalid mode")
        s.mode = body.mode
    if body.autoCapPerDay is not None:
        s.auto_cap_per_day = body.autoCapPerDay
    if body.autoStopped is not None:
        s.auto_stopped = body.autoStopped
        write_audit(db, actor=f"user:{user.id}",
                    action="settings.auto_stopped" if body.autoStopped else "settings.auto_resumed",
                    entity_type="settings", entity_id=s.id, user_id=user.id,
                    details={"auto_stopped": body.autoStopped})
    if "minMatch" in body.model_fields_set:
        s.min_match = body.minMatch
    if "salaryMin" in body.model_fields_set:
        s.salary_min = Decimal(str(body.salaryMin)) if body.salaryMin is not None else None
    if body.salaryMustBeDisclosed is not None:
        s.salary_must_be_disclosed = body.salaryMustBeDisclosed
    if body.allowAutoApplyUndisclosedSalary is not None:
        s.allow_auto_apply_undisclosed_salary = body.allowAutoApplyUndisclosedSalary
    if body.locations is not None:
        s.locations = body.locations
    if body.jobTypes is not None:
        s.job_types = body.jobTypes
    if body.notificationPreferences is not None:
        s.notification_preferences = body.notificationPreferences
    # Currency / locale / working hours (per-user preferences, see
    # core/user_prefs.py). An explicitly sent null clears the choice
    # back to its default (locale-derived currency, browser locale);
    # an absent field leaves the stored value alone. Invalid values
    # are a 422, never silently stored.
    if "currencyOverride" in body.model_fields_set:
        raw = (body.currencyOverride or "").strip()
        try:
            s.currency = normalize_currency(raw) if raw else None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if "locale" in body.model_fields_set:
        raw = (body.locale or "").strip()
        try:
            s.locale = normalize_locale(raw) if raw else None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.hoursPerWeek is not None:
        try:
            s.hours_per_week = normalize_hours_per_week(body.hoursPerWeek)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    profile_fields = {
        "locations", "jobTypes", "salaryMin", "minMatch", "salaryMustBeDisclosed",
        "allowAutoApplyUndisclosedSalary", "blocklistedCompanies", "blocklistedKeywords",
        "profileName", "roles", "industries", "remotePreference", "timezone",
    }
    if body.model_fields_set & profile_fields:
        from ....core.apply import resolve_timezone

        profile = get_or_create_active_profile(db, user.id)
        if "profileName" in body.model_fields_set and body.profileName is not None:
            cleaned_pname = body.profileName.strip()
            if not cleaned_pname:
                raise HTTPException(status_code=422, detail="Profile name cannot be empty")
            profile.name = cleaned_pname
        if body.locations is not None:
            profile.location = clean_str_list(body.locations)
        if body.jobTypes is not None:
            profile.job_types = clean_str_list(body.jobTypes)
        if "salaryMin" in body.model_fields_set:
            profile.salary_min = s.salary_min
        if "minMatch" in body.model_fields_set:
            profile.min_match = s.min_match
        if body.salaryMustBeDisclosed is not None:
            profile.salary_must_be_disclosed = bool(s.salary_must_be_disclosed)
        if body.allowAutoApplyUndisclosedSalary is not None:
            profile.allow_auto_apply_undisclosed_salary = bool(s.allow_auto_apply_undisclosed_salary)
        if body.roles is not None:
            profile.roles = clean_str_list(body.roles)
        if body.industries is not None:
            profile.industries = clean_str_list(body.industries)
        if "remotePreference" in body.model_fields_set:
            profile.remote_preference = validate_remote_preference(body.remotePreference)
        if body.blocklistedCompanies is not None:
            profile.blocklisted_companies = body.blocklistedCompanies
        if body.blocklistedKeywords is not None:
            profile.blocklisted_keywords = body.blocklistedKeywords
        if "timezone" in body.model_fields_set:
            # IANA name only; null/empty clears it back to UTC. An
            # unknown name is a 422, never silently stored.
            try:
                resolve_timezone(body.timezone)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            sync_account_timezone(db, user.id, (body.timezone or "").strip() or None)
    if s.mode != old_mode:
        db.add(ModeHistory(id=str(uuid.uuid4()), user_id=user.id, mode=s.mode, changed_by=f"user:{user.id}"))
        # Bus event (design §6.2 S5): the activity subscriber writes the
        # settings.mode_changed audit row from this payload. The
        # settings.updated row below stays inline (not a bus event), as
        # does the ModeHistory row above.
        publish("mode.changed", {"user_id": user.id, "settings_id": s.id,
                                 "from": old_mode, "to": s.mode, "db": db})
    write_audit(db, actor=f"user:{user.id}", action="settings.updated", entity_type="settings",
                entity_id=s.id, user_id=user.id, details={"mode": s.mode, "auto_cap_per_day": s.auto_cap_per_day})
    db.commit()
    db.refresh(s)
    return settings_out(s, db)


def _plugin_out(manifest, enabled: bool) -> dict:
    """One plugin as the frontend sees it: manifest metadata (what the
    section is and what it may do) plus its live feature flag."""
    return {"pluginId": manifest.id, "name": manifest.name, "description": manifest.description,
            "version": manifest.version, "core": manifest.core, "toggleable": manifest.toggleable,
            "enabled": enabled, "routes": [{"path": r.path, "methods": r.methods, "kind": r.kind}
                                           for r in manifest.routes],
            "permissions": list(manifest.permissions),
            "configSchema": {k: {"type": f.type, "default": f.default, "description": f.description,
                                 "storage": f.storage, "minimum": f.minimum, "maximum": f.maximum,
                                 "enum": f.enum} for k, f in manifest.config_schema.items()},
            "dependencies": list(manifest.dependencies),
            "eventsPublished": list(manifest.events_published),
            "eventsSubscribed": list(manifest.events_subscribed),
            "frontend": {"route": manifest.frontend.route, "page": manifest.frontend.page,
                         "featureDir": manifest.frontend.feature_dir, "note": manifest.frontend.note}}


@api.get("/api/v1/plugins")
def list_plugins(db: Session = Depends(get_db), user=Depends(get_current_user),
                 _perm=Depends(require_permission("settings", "config.read"))):
    """All nine manifest plugins with their live per-user feature flag.
    The Settings page must load this — initialising every toggle to On
    in the UI silently disagrees with the server after any toggle
    (QA round 3). ``pluginId``/``enabled`` are kept for existing
    clients; the manifest fields are additive."""
    registry = get_registry()
    enabled = registry.enabled_map(db, user.id)
    return [_plugin_out(m, enabled[m.id]) for m in registry.all()]


@api.get("/api/v1/plugins/{plugin_id}")
def get_plugin(plugin_id: str, db: Session = Depends(get_db), user=Depends(get_current_user),
               _perm=Depends(require_permission("settings", "config.read"))):
    registry = get_registry()
    try:
        manifest = registry.get(plugin_id)
    except UnknownPluginError:
        raise HTTPException(status_code=404, detail="Unknown plugin") from None
    return _plugin_out(manifest, registry.is_enabled(db, user.id, plugin_id))


@api.post("/api/v1/plugins/{plugin_id}/toggle")
def toggle_plugin(plugin_id: str, body: PluginToggleIn, db: Session = Depends(get_db),
                  user=Depends(get_current_user),
                  _perm=Depends(require_permission("settings", "config.write"))):
    # Auth is core, not a plugin (spec §6): it has no manifest, and it
    # can never be toggled. "core" itself is likewise not a plugin.
    if plugin_id in ("auth", "core"):
        raise HTTPException(status_code=403, detail="Auth is core and cannot be toggled off")
    registry = get_registry()
    try:
        registry.set_enabled(db, user.id, plugin_id, body.enabled, updated_by=f"user:{user.id}")
    except UnknownPluginError:
        raise HTTPException(status_code=404, detail="Unknown plugin") from None
    except PluginPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    write_audit(db, actor=f"user:{user.id}", action="plugin.toggled", entity_type="plugin",
                entity_id=plugin_id, user_id=user.id, details={"enabled": body.enabled})
    db.commit()
    return {"pluginId": plugin_id, "enabled": body.enabled}


@api.get("/api/v1/feature-flags")
def list_feature_flags(db: Session = Depends(get_db), user=Depends(get_current_user),
                       _perm=Depends(require_permission("settings", "config.read"))):
    """Flat per-user feature flags, for the frontend: one boolean per
    plugin id. No per-plan flags exist yet (there is no plan tier) —
    see docs/architecture/plugins.md."""
    return {"flags": get_registry().feature_flags(db, user.id)}


@api.get("/api/v1/plugins/{plugin_id}/config")
def get_plugin_config(plugin_id: str, db: Session = Depends(get_db), user=Depends(get_current_user),
                      _perm=Depends(require_permission("settings", "config.read"))):
    """Effective config for one plugin: manifest defaults overlaid with
    centrally stored values (ConfigEntry for plugin keys, the core
    settings table for core.settings keys). Unknown plugin -> 404."""
    registry = get_registry()
    try:
        config = registry.get_plugin_config(db, user.id, plugin_id)
    except UnknownPluginError:
        raise HTTPException(status_code=404, detail="Unknown plugin") from None
    return {"pluginId": plugin_id, "config": config}


@api.put("/api/v1/plugins/{plugin_id}/config")
def put_plugin_config(plugin_id: str, body: PluginConfigIn, db: Session = Depends(get_db),
                      user=Depends(get_current_user),
                      _perm=Depends(require_permission("settings", "config.write"))):
    """Store plugin config — centrally, and only what the manifest
    declares. Undeclared keys, wrong types, out-of-range values and
    core-owned keys are rejected (422) and nothing is stored. The
    stored row is a single ConfigEntry (plugin_id, key "config")."""
    registry = get_registry()
    try:
        config = registry.set_plugin_config(db, user.id, plugin_id, body.config,
                                            updated_by=f"user:{user.id}")
    except UnknownPluginError:
        raise HTTPException(status_code=404, detail="Unknown plugin") from None
    except ManifestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    write_audit(db, actor=f"user:{user.id}", action="plugin.config_updated", entity_type="plugin",
                entity_id=plugin_id, user_id=user.id, details={"keys": sorted(body.config)})
    db.commit()
    return {"pluginId": plugin_id, "config": config}


@api.post("/api/v1/saved-searches", response_model=SavedSearchOut, status_code=201)
def add_saved_search(body: SavedSearchInput, db: Session = Depends(get_db), user=Depends(get_current_user),
                     _perm=Depends(require_permission("settings", "settings.write"))):
    row = SavedSearch(id=str(uuid.uuid4()), user_id=user.id, name=body.name, query=body.query,
                      digest_enabled=body.digestEnabled)
    db.add(row)
    db.commit()
    db.refresh(row)
    return SavedSearchOut(id=row.id, userId=row.user_id, name=row.name, query=row.query or {},
                          digestEnabled=bool(row.digest_enabled), createdAt=row.created_at)


@api.get("/api/v1/saved-searches")
def list_saved_searches(db: Session = Depends(get_db), user=Depends(get_current_user),
                        _perm=Depends(require_permission("settings", "settings.read"))):
    rows = db.query(SavedSearch).filter(SavedSearch.user_id == user.id).all()
    return [SavedSearchOut(id=r.id, userId=r.user_id, name=r.name, query=r.query or {},
                           digestEnabled=bool(r.digest_enabled), createdAt=r.created_at) for r in rows]


class AlertSinkIn(BaseModel):
    # Per-user alerting sink: "none" (in-app only, the default),
    # "email" (an email from the user's own Gmail), "webhook", or
    # "slack" (a webhook URL — Slack incoming webhooks use this).
    sink: str = "none"
    webhookUrl: str | None = None
    email: str | None = None


class AlertSinkOut(BaseModel):
    sink: str = "none"
    webhookUrl: str | None = None
    email: str | None = None
    note: str = ""


@api.get("/api/v1/alerts/sink", response_model=AlertSinkOut)
def get_alert_sink_setting(db: Session = Depends(get_db), user=Depends(get_current_user),
                           _perm=Depends(require_permission("settings", "config.read"))):
    """This user's alerting sink. "none" (in-app only) is the default
    when nothing is configured — alerts are always kept in the
    Activity / Audit page whatever the sink."""
    from ....core.observability import alert_sink_note, get_alert_sink

    sink = get_alert_sink(db, user.id)
    return AlertSinkOut(sink=sink["sink"], webhookUrl=sink.get("webhookUrl"),
                        email=sink.get("email"), note=alert_sink_note(sink))


@api.put("/api/v1/alerts/sink", response_model=AlertSinkOut)
def put_alert_sink_setting(body: AlertSinkIn, db: Session = Depends(get_db),
                           user=Depends(get_current_user),
                           _perm=Depends(require_permission("settings", "config.write"))):
    """Point this user's alerts at their own sink (or back to in-app
    only). A webhook/Slack sink needs a valid webhook URL; an email
    sink needs an address (sent from the user's own Gmail, so Gmail
    send access is needed for delivery). Only this user's setting
    changes — other users keep their own sink (or none)."""
    from ....core.observability import ALERT_SINKS, alert_sink_note

    sink = (body.sink or "none").strip().lower()
    if sink not in ALERT_SINKS:
        raise HTTPException(status_code=422, detail="Unknown alert sink")
    value: dict = {"sink": sink, "webhookUrl": None, "email": None}
    if sink in ("webhook", "slack"):
        from ....core.llm.probe import validate_url_safety

        url = (body.webhookUrl or "").strip()
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=422, detail="A webhook URL is required for this sink")
        safe, reason = validate_url_safety(url, allow_local=False, require_dns=False)
        if not safe:
            raise HTTPException(status_code=422, detail=reason)
        value["webhookUrl"] = url
    if sink == "email":
        email = (body.email or "").strip()
        if "@" not in email:
            raise HTTPException(status_code=422, detail="An email address is required for this sink")
        value["email"] = email
    row = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == "alerts",
        ConfigEntry.key == "sink").first()
    if row:
        row.value = value
        row.version += 1
    else:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user.id, plugin_id="alerts",
                           key="sink", value=value, updated_by=f"user:{user.id}"))
    write_audit(db, actor=f"user:{user.id}", action="alerts.sink_updated", entity_type="alerts",
                entity_id="sink", user_id=user.id, details={"sink": sink})
    db.commit()
    return AlertSinkOut(sink=sink, webhookUrl=value["webhookUrl"], email=value["email"],
                        note=alert_sink_note(value))


@api.get("/api/v1/config", response_model=ConfigOut)
def get_config(db: Session = Depends(get_db), user=Depends(get_current_user),
               _perm=Depends(require_permission("settings", "config.read"))):
    rows = db.query(ConfigEntry).filter((ConfigEntry.user_id == user.id) | (ConfigEntry.user_id.is_(None))).all()
    entries: dict = {}
    version = 1
    for r in rows:
        entries.setdefault(r.plugin_id, {})[r.key] = r.value
        version = max(version, r.version)
    return ConfigOut(version=version, updatedAt=datetime.now(UTC), entries=entries)
