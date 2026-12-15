"""Adzuna plugin — Tier A (official Adzuna Jobs API).

Uses ``cios_search.client.fetch_adzuna`` with per-user vault credentials
(passed explicitly by the API discovery path) or the vault/env fallback.
When no credentials are configured, sets ``last_error`` and returns ``[]``
cleanly without setting ``last_block_reason`` so the circuit breaker is
never tripped.
"""
from __future__ import annotations

from typing import ClassVar

from cios_search.client import adzuna_credentials_from_vault, fetch_adzuna
from cios_search.parsers import COUNTRY_CURRENCY, resolve_country
from cios_search.plugins._common import BasePlugin
from cios_search.plugins.sdk.dates import normalize_posted_at
from cios_search.registry import SourceBlocked, SourceNotEnabled

ADZUNA_SUPPORTED_COUNTRIES: frozenset[str] = frozenset({
    "at", "au", "be", "br", "ca", "ch", "de", "es", "fr",
    "gb", "in", "it", "mx", "nl", "nz", "pl", "sg", "us", "za",
})


def _resolve_adzuna_country(country: str | None, location: str) -> str:
    """Resolve Adzuna country code: explicit ``country`` -> ``resolve_country(location)``
    -> fallback ``"us"`` when location is empty, remote, or unmapped."""
    if country:
        code = str(country).strip().lower()
        if code in ADZUNA_SUPPORTED_COUNTRIES and code.upper() in COUNTRY_CURRENCY:
            return code
    resolved = resolve_country(location or "")
    if resolved:
        code = resolved.strip().lower()
        if code in ADZUNA_SUPPORTED_COUNTRIES and code.upper() in COUNTRY_CURRENCY:
            return code
    return "us"


def _redact(text: str, *secrets: str) -> str:
    out = text or ""
    for secret in secrets:
        if secret and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


class AdzunaPlugin(BasePlugin):
    """Official Adzuna Jobs API plugin (Tier A, global, priority 15)."""

    NAME = "adzuna"
    VERSION = "1.0.0"
    TIER = "A"
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY = 15
    ENABLED = True
    RATE_LIMIT_SECONDS = 1.0

    def discover_jobs(
        self,
        query: str,
        location: str = "",
        company: str = "",
        companies: list[dict] | None = None,
        *,
        app_id: str = "",
        api_key: str = "",
        country: str | None = None,
        results_per_page: int = 20,
        max_pages: int = 1,
        **_kwargs,
    ) -> list[dict]:
        """Search Adzuna's official API -> canonical job dicts."""
        self.last_block_reason = None
        self.last_error = None
        if not self.ENABLED:
            return []

        resolved_app_id = (app_id or "").strip()
        resolved_api_key = (api_key or "").strip()
        if not resolved_app_id or not resolved_api_key:
            vault_id, vault_key = adzuna_credentials_from_vault()
            resolved_app_id = resolved_app_id or (vault_id or "").strip()
            resolved_api_key = resolved_api_key or (vault_key or "").strip()

        if not resolved_app_id or not resolved_api_key:
            self.last_error = "Adzuna API credentials are not configured."
            return []

        resolved_country = _resolve_adzuna_country(country, location)
        try:
            raw_jobs = fetch_adzuna(
                country=resolved_country,
                query=query or "software developer",
                where=location,
                app_id=resolved_app_id,
                api_key=resolved_api_key,
                results_per_page=results_per_page,
                max_pages=max_pages,
            )
        except SourceBlocked as exc:
            self.last_block_reason = _redact(str(exc), resolved_app_id, resolved_api_key) or "blocked"
            return []
        except SourceNotEnabled as exc:
            self.last_error = _redact(str(exc), resolved_app_id, resolved_api_key)
            return []
        except Exception as exc:  # noqa: BLE001 — plugin failure degrades cleanly
            self.last_error = _redact(f"{type(exc).__name__}: {exc}", resolved_app_id, resolved_api_key)
            return []

        company_filter = (company or "").strip().lower()
        out: list[dict] = []
        for job in raw_jobs:
            if company_filter and company_filter not in (job.get("company") or "").lower():
                continue
            item = dict(job)
            item["posted_at"] = normalize_posted_at(item.get("posted_at"))
            if len(item.get("description") or "") >= 40:
                item["detail_fetched"] = True
            out.append(item)
        return out


PLUGIN = AdzunaPlugin
