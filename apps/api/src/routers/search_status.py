"""Job search source status (read-only).

Returns per-source status records from ``StateStore`` (key
``"search:source_status"``, multi-replica cloud path) with a read fallback
to ``services/search/status.json`` for standalone CLI runs. When neither has
recorded a run yet, every known source reports ``never-run``.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..core.adzuna_config import (
    ADZUNA_DISABLED_REASON,
    delete_user_adzuna_config,
    get_user_adzuna_config_summary,
    get_user_adzuna_credentials,
    save_user_adzuna_config,
)
from ..core.audit import write_audit
from ..core.database import get_db
from ..core.observability import get_logger
from ..core.paths import repo_root
from ..core.redaction import redact_text
from ..core.security import get_current_user
from ..core.state_store import get_state_store

router = APIRouter(tags=["Search"])
log = get_logger("cios-api.search_status")

SEARCH_STATUS_STATE_KEY = "search:source_status"
# CIOS_SEARCH_STATUS_FILE lets a test run (tests/e2e) point at its own status
# file instead of the real one a developer's fetch writes.
_STATUS_FILE = Path(os.environ.get("CIOS_SEARCH_STATUS_FILE") or
                    repo_root() / "services" / "search" / "status.json")

_KNOWN_SOURCES = (
    "linkedin", "adzuna",
    # Plugin system (services/search/cios_search/plugins/): the
    # ingestion runner writes one status entry per plugin.
    "greenhouse", "ashby", "lever", "smartrecruiters", "direct",
    "remotive", "himalayas", "remoteok", "arbeitnow",
    "hackernews", "idealist", "bayt", "themuse",
    "builtin", "ycombinator",
)

# Plain-language reasons for sources disabled in services/search/config/plugins.yaml
# or awaiting per-user credentials so /api/v1/search/status reports them honestly.
_DISABLED_DEFAULT_REASONS: dict[str, str] = {
    "adzuna": ADZUNA_DISABLED_REASON,
    "bayt": (
        "Uses a saved local browser profile. "
        "Click 'Open Bayt in browser' to verify or sign in once."
    ),
}


def _disabled_sources_map() -> dict[str, str]:
    """Return {source: reason} for sources currently disabled in search config."""
    disabled: dict[str, str] = {}
    search_dir = repo_root() / "services" / "search"
    plugins_yaml = search_dir / "config" / "plugins.yaml"
    if plugins_yaml.exists():
        try:
            import yaml
            data = yaml.safe_load(plugins_yaml.read_text(encoding="utf-8")) or {}
            plugins_cfg = data.get("plugins") or {}
            if isinstance(plugins_cfg, dict):
                for name, cfg in plugins_cfg.items():
                    if isinstance(cfg, dict) and cfg.get("enabled") is False:
                        key = str(name).strip().lower()
                        disabled[key] = _DISABLED_DEFAULT_REASONS.get(key, "Disabled in source configuration.")
        except Exception as exc:  # noqa: BLE001 — fallback to static defaults below
            log.debug("search_status_plugins_yaml_unreadable", exception_class=type(exc).__name__)
    disabled.setdefault("bayt", _DISABLED_DEFAULT_REASONS["bayt"])
    return disabled


class SourceStatusOut(BaseModel):
    source: str
    status: str
    fetched: int = 0
    ingestedNew: int = 0
    updated: int = 0
    skipped: int = 0
    mergedDuplicates: int = 0
    error: str | None = None
    startedAt: str | None = None
    finishedAt: str | None = None
    lastSuccessAt: str | None = None
    nextRunDue: str | None = None
    refreshIntervalHours: int = 6
    # Plugin system honesty fields (None for legacy sources).
    blocked: str | None = None  # _last_block_reason, e.g. cloudflare_blocked
    breaker: str | None = None  # CLOSED | OPEN | HALF_OPEN
    portalStatus: str | None = None  # ok | portal_unknown | company_scoped
    requiresHeadedBrowser: bool = False


class SearchStatusOut(BaseModel):
    sources: list[SourceStatusOut]


def _normalise_status_map(raw: object) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    return {
        str(name): dict(entry)
        for name, entry in raw.items()
        if name != "_totals" and isinstance(entry, dict)
    }


def read_search_status(status_file: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read per-source status from StateStore first, falling back to
    ``services/search/status.json`` only when StateStore has no entry."""
    state_entry = _normalise_status_map(get_state_store().get(SEARCH_STATUS_STATE_KEY))
    if state_entry:
        return state_entry
    target = status_file if status_file is not None else _STATUS_FILE
    try:
        return _normalise_status_map(json.loads(target.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def record_search_status(sources_map: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Merge per-source status entries into StateStore under ``search:source_status``."""
    store = get_state_store()
    merged = _normalise_status_map(store.get(SEARCH_STATUS_STATE_KEY))
    for name, entry in _normalise_status_map(sources_map).items():
        merged[name] = entry
    store.set(SEARCH_STATUS_STATE_KEY, merged)
    return merged


class AdzunaConfigOut(BaseModel):
    configured: bool
    appIdHint: str | None = None
    country: str | None = None
    supportedCountries: list[str] = Field(default_factory=list)


class AdzunaConfigIn(BaseModel):
    appId: str
    appKey: str
    country: str | None = None


class AdzunaTestOut(BaseModel):
    ok: bool
    message: str
    sampleCount: int = 0


class BaytOpenProfileOut(BaseModel):
    status: str
    message: str
    profileDir: str


def _clear_stale_adzuna_disabled_status() -> None:
    store = get_state_store()
    current = _normalise_status_map(store.get(SEARCH_STATUS_STATE_KEY))
    adz = current.get("adzuna")
    if isinstance(adz, dict) and (
        adz.get("status") == "disabled" or adz.get("error") == ADZUNA_DISABLED_REASON
    ):
        current.pop("adzuna", None)
        store.set(SEARCH_STATUS_STATE_KEY, current)


def _redact_secrets(text: str, *secrets: str) -> str:
    out = redact_text(text or "")
    for secret in secrets:
        if secret and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


def _load_fetch_adzuna():
    try:
        mod = importlib.import_module("cios_search.client")
    except ImportError:
        search_dir = repo_root() / "services" / "search"
        if (search_dir / "cios_search").is_dir() and str(search_dir) not in sys.path:
            sys.path.append(str(search_dir))
        mod = importlib.import_module("cios_search.client")
    return mod.fetch_adzuna


def _load_bayt_module():
    try:
        return importlib.import_module("cios_search.plugins.bayt.plugin")
    except ImportError:
        search_dir = repo_root() / "services" / "search"
        if (search_dir / "cios_search").is_dir() and str(search_dir) not in sys.path:
            sys.path.append(str(search_dir))
        return importlib.import_module("cios_search.plugins.bayt.plugin")


@router.get("/api/v1/search/status", response_model=SearchStatusOut)
def search_status(db: Session = Depends(get_db), user=Depends(get_current_user)):
    stored = read_search_status()
    disabled_map = _disabled_sources_map()
    app_id, api_key, _country = get_user_adzuna_credentials(db, str(user.id))
    adzuna_configured = bool(app_id and api_key)
    sources: list[SourceStatusOut] = []
    # Known sources first, then any other plugin the runner recorded.
    names = list(_KNOWN_SOURCES) + [n for n in stored if n not in _KNOWN_SOURCES]
    for name in names:
        entry = stored.get(name, {})
        stored_status = entry.get("status")
        error_val: str | None = None
        if name == "adzuna":
            if not adzuna_configured:
                status_val = "disabled"
                error_val = ADZUNA_DISABLED_REASON
            elif stored_status and str(stored_status) != "disabled":
                status_val = str(stored_status)
                raw_err = entry.get("error")
                error_val = str(raw_err) if raw_err is not None else None
                if error_val == ADZUNA_DISABLED_REASON:
                    error_val = None
            else:
                status_val = "never-run"
        elif stored_status:
            status_val = str(stored_status)
            raw_err = entry.get("error")
            error_val = str(raw_err) if raw_err is not None else None
        elif name in disabled_map:
            status_val = "disabled"
            error_val = disabled_map[name]
        else:
            status_val = "never-run"
            raw_err = entry.get("error")
            error_val = str(raw_err) if raw_err is not None else None
        sources.append(SourceStatusOut(
            source=name,
            status=status_val,
            fetched=int(entry.get("fetched", 0) or 0),
            ingestedNew=int(entry.get("ingested_new", 0) or 0),
            updated=int(entry.get("updated", 0) or 0),
            skipped=int(entry.get("skipped", 0) or 0),
            mergedDuplicates=int(entry.get("merged_duplicates", 0) or 0),
            error=error_val,
            startedAt=entry.get("started_at"),
            finishedAt=entry.get("finished_at") or entry.get("last_run"),
            lastSuccessAt=entry.get("last_success_at") or entry.get("last_success"),
            nextRunDue=entry.get("next_run_due"),
            refreshIntervalHours=int(entry.get("refresh_interval_hours", 6) or 6),
            blocked=entry.get("blocked"),
            breaker=entry.get("breaker"),
            portalStatus=entry.get("portal_status"),
            requiresHeadedBrowser=(name == "bayt"),
        ))
    return SearchStatusOut(sources=sources)


@router.get("/api/v1/search/adzuna/config", response_model=AdzunaConfigOut)
def get_adzuna_config(db: Session = Depends(get_db), user=Depends(get_current_user)):
    return AdzunaConfigOut(**get_user_adzuna_config_summary(db, str(user.id)))


@router.put("/api/v1/search/adzuna/config", response_model=AdzunaConfigOut)
def put_adzuna_config(
    body: AdzunaConfigIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    try:
        out = save_user_adzuna_config(
            db,
            str(user.id),
            body.appId,
            body.appKey,
            country=body.country,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _clear_stale_adzuna_disabled_status()
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="search.adzuna_configured",
        entity_type="search",
        entity_id=str(user.id),
        user_id=user.id,
        details={"country": out.get("country")},
    )
    db.commit()
    return AdzunaConfigOut(**out)


@router.delete("/api/v1/search/adzuna/config", response_model=AdzunaConfigOut)
def delete_adzuna_config(db: Session = Depends(get_db), user=Depends(get_current_user)):
    removed = delete_user_adzuna_config(db, str(user.id), commit=False)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="search.adzuna_disconnected",
        entity_type="search",
        entity_id=str(user.id),
        user_id=user.id,
        details={"removedSecrets": removed},
    )
    db.commit()
    return AdzunaConfigOut(**get_user_adzuna_config_summary(db, str(user.id)))


@router.post("/api/v1/search/bayt/open-profile", response_model=BaytOpenProfileOut)
def open_bayt_profile(user=Depends(get_current_user)):
    try:
        bayt = _load_bayt_module()
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Bayt search support is not installed.") from exc
    profile_dir = str(bayt.resolve_bayt_profile_dir())
    if not bayt.has_display_environment():
        raise HTTPException(
            status_code=503,
            detail="A desktop display is required to open the Bayt browser window.",
        )

    def _run() -> None:
        try:
            bayt.open_bayt_verification_window()
        except Exception:  # noqa: BLE001 — background window errors must not crash the server
            log.warning("bayt_open_profile_failed")

    threading.Thread(target=_run, daemon=True, name="bayt-open-profile").start()
    return BaytOpenProfileOut(
        status="opening",
        message=(
            "Opening Bayt in a browser window on this computer. Sign in or complete any "
            "verification there, then close the window."
        ),
        profileDir=profile_dir,
    )


@router.post("/api/v1/search/adzuna/test", response_model=AdzunaTestOut)
def test_adzuna_config(db: Session = Depends(get_db), user=Depends(get_current_user)):
    app_id, api_key, country = get_user_adzuna_credentials(db, str(user.id))
    if not app_id or not api_key:
        raise HTTPException(status_code=400, detail="Adzuna API credentials are not configured.")
    probe_country = country or "us"
    try:
        fetch_adzuna = _load_fetch_adzuna()
        jobs = fetch_adzuna(
            country=probe_country,
            query="software developer",
            where="",
            app_id=app_id,
            api_key=api_key,
            results_per_page=1,
            max_pages=1,
        )
        count = len(jobs)
        noun = "listing" if count == 1 else "listings"
        return AdzunaTestOut(
            ok=True,
            message=f"Adzuna API connection succeeded ({count} sample {noun} returned for {probe_country.upper()}).",
            sampleCount=count,
        )
    except Exception as exc:  # noqa: BLE001 — probe reports failures cleanly with secrets redacted
        safe_msg = _redact_secrets(str(exc), app_id, api_key) or "Adzuna connection test failed."
        return AdzunaTestOut(ok=False, message=safe_msg, sampleCount=0)
