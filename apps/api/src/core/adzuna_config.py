"""Per-user Adzuna API configuration stored in Vault + ConfigEntry.

Secrets (``app_id``, ``api_key``) live strictly in the Vault under per-user
keys (``adzuna_app_id:{user_id}``, ``adzuna_api_key:{user_id}``) — never in
SQL, logs, or API responses. Optional default country lives in ``ConfigEntry``
scoped to ``user_id`` under ``plugin_id="search"``, ``key=f"adzuna_country:{user_id}"``.
"""
from __future__ import annotations

import os
import uuid
from typing import Any

from sqlalchemy.orm import Session

from ..models.models import ConfigEntry
from .vault import VaultError, delete_secret, get_secret, has_secret, set_secret

ADZUNA_SUPPORTED_COUNTRIES: tuple[str, ...] = (
    "at", "au", "be", "br", "ca", "ch", "de", "es", "fr",
    "gb", "in", "it", "mx", "nl", "nz", "pl", "sg", "us", "za",
)
ADZUNA_DISABLED_REASON = "Connect your Adzuna App ID and App Key below to enable."
_ADZUNA_PLUGIN_ID = "search"


def adzuna_app_id_secret_name(user_id: str) -> str:
    return f"adzuna_app_id:{user_id}"


def adzuna_api_key_secret_name(user_id: str) -> str:
    return f"adzuna_api_key:{user_id}"


def adzuna_country_config_key(user_id: str) -> str:
    return f"adzuna_country:{user_id}"


def mask_hint(val: str) -> str:
    """Return a safe masked hint for an Adzuna App ID (never full value)."""
    cleaned = (val or "").strip()
    if len(cleaned) <= 6:
        return "configured"
    return f"{cleaned[:2]}…{cleaned[-2:]}"


def normalize_adzuna_country(country: str | None) -> str | None:
    """Validate and normalise an optional Adzuna country code."""
    if country is None:
        return None
    cleaned = country.strip().lower()
    if not cleaned:
        return None
    if cleaned not in ADZUNA_SUPPORTED_COUNTRIES:
        raise ValueError(
            f"Unsupported Adzuna country '{country}'. "
            f"Supported: {', '.join(ADZUNA_SUPPORTED_COUNTRIES)}"
        )
    return cleaned


def get_user_adzuna_country(db: Session | None, user_id: str) -> str | None:
    if db is None or not user_id:
        return None
    row = (
        db.query(ConfigEntry)
        .filter(
            ConfigEntry.user_id == str(user_id),
            ConfigEntry.plugin_id == _ADZUNA_PLUGIN_ID,
            ConfigEntry.key == adzuna_country_config_key(str(user_id)),
        )
        .first()
    )
    if not row or not isinstance(row.value, dict):
        return None
    raw = row.value.get("country")
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower()
    return cleaned if cleaned in ADZUNA_SUPPORTED_COUNTRIES else None


def get_user_adzuna_credentials(
    db: Session | None,
    user_id: str,
) -> tuple[str, str, str | None]:
    """Return ``(app_id, api_key, country)`` for ``user_id``.

    Checks per-user Vault keys first, then global Vault/env fallback.
    Never logs or returns secrets in error messages.
    """
    uid = str(user_id)
    country = get_user_adzuna_country(db, uid)
    try:
        user_app_id = (get_secret(adzuna_app_id_secret_name(uid)) or "").strip()
        user_api_key = (get_secret(adzuna_api_key_secret_name(uid)) or "").strip()
        if user_app_id and user_api_key:
            return user_app_id, user_api_key, country

        global_app_id = (
            get_secret("adzuna_app_id")
            or os.environ.get("ADZUNA_APP_ID", "")
            or ""
        ).strip()
        global_api_key = (
            get_secret("adzuna_api_key")
            or os.environ.get("ADZUNA_APP_KEY", "")
            or ""
        ).strip()
        if global_app_id and global_api_key:
            return global_app_id, global_api_key, country
    except VaultError:
        return "", "", country
    return "", "", country


def save_user_adzuna_config(
    db: Session,
    user_id: str,
    app_id: str,
    api_key: str,
    country: str | None = None,
) -> dict[str, Any]:
    """Persist per-user Adzuna credentials in Vault and optional country in ConfigEntry."""
    uid = str(user_id)
    clean_id = (app_id or "").strip()
    clean_key = (api_key or "").strip()
    if not clean_id or not clean_key:
        raise ValueError("Both appId and appKey are required.")
    clean_country = normalize_adzuna_country(country)

    set_secret(adzuna_app_id_secret_name(uid), clean_id)
    set_secret(adzuna_api_key_secret_name(uid), clean_key)

    key = adzuna_country_config_key(uid)
    row = (
        db.query(ConfigEntry)
        .filter(
            ConfigEntry.user_id == uid,
            ConfigEntry.plugin_id == _ADZUNA_PLUGIN_ID,
            ConfigEntry.key == key,
        )
        .first()
    )
    if clean_country is not None:
        if row:
            row.value = {"country": clean_country}
            row.version += 1
            row.updated_by = f"user:{uid}"
        else:
            db.add(
                ConfigEntry(
                    id=str(uuid.uuid4()),
                    user_id=uid,
                    plugin_id=_ADZUNA_PLUGIN_ID,
                    key=key,
                    value={"country": clean_country},
                    updated_by=f"user:{uid}",
                )
            )
    elif row is not None:
        db.delete(row)
    db.commit()

    return {
        "configured": True,
        "appIdHint": mask_hint(clean_id),
        "country": clean_country,
        "supportedCountries": list(ADZUNA_SUPPORTED_COUNTRIES),
    }


def delete_user_adzuna_config(
    db: Session | None,
    user_id: str,
    *,
    commit: bool = True,
) -> int:
    """Remove per-user Adzuna Vault secrets and ConfigEntry.

    Returns the count of Vault secrets that existed and were deleted.
    Safe to call during GDPR erasure with ``commit=False``.
    """
    uid = str(user_id)
    removed = 0
    for secret_name in (adzuna_app_id_secret_name(uid), adzuna_api_key_secret_name(uid)):
        try:
            existed = has_secret(secret_name)
            delete_secret(secret_name)
            if existed:
                removed += 1
        except (OSError, RuntimeError, TypeError, ValueError, VaultError):
            pass

    if db is not None:
        (
            db.query(ConfigEntry)
            .filter(
                ConfigEntry.user_id == uid,
                ConfigEntry.plugin_id == _ADZUNA_PLUGIN_ID,
                ConfigEntry.key == adzuna_country_config_key(uid),
            )
            .delete(synchronize_session=False)
        )
        if commit:
            db.commit()
    return removed


def get_user_adzuna_config_summary(
    db: Session | None,
    user_id: str,
) -> dict[str, Any]:
    """Return safe, redacted Adzuna config status for ``user_id``."""
    app_id, api_key, country = get_user_adzuna_credentials(db, str(user_id))
    configured = bool(app_id and api_key)
    return {
        "configured": configured,
        "appIdHint": mask_hint(app_id) if configured else None,
        "country": country,
        "supportedCountries": list(ADZUNA_SUPPORTED_COUNTRIES),
    }
