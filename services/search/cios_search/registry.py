"""Job search source registry (docs/scraping/sources.md).

Adzuna is an active official API source — credentials come from the per-user
vault (or env fallback) and are never hardcoded. LinkedIn and all other live
job boards run through the plugin system under ``cios_search/plugins/``.
"""
from __future__ import annotations

# Target refresh cadence for every enabled source (spec §21 freshness SLA:
# new postings within 6h of publish).
REFRESH_INTERVAL_HOURS = 6
REFRESH_INTERVAL_SECONDS = REFRESH_INTERVAL_HOURS * 3600

SOURCES = {
    "adzuna": {
        "status": "active",
        "kind": "api",
        "rate_limit_seconds": 1,
        "enabled": True,
        "tos_review": "Official Adzuna API — user-supplied App ID and App Key stored in the vault.",
        "robots_txt": "N/A (official API)",
        "search_url": "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}",
        "freshness_sla_hours": 6,
    },
}


class SourceNotEnabled(RuntimeError):
    pass


class SourceBlocked(RuntimeError):
    """Source refused automated access (robots.txt, 403/429, CAPTCHA)."""


def require_enabled(source: str) -> None:
    cfg = SOURCES.get(source)
    if not cfg:
        raise SourceNotEnabled(f"Unknown source: {source}")
    if not cfg["enabled"]:
        raise SourceNotEnabled(f"Source {source} is {cfg['status']} — not enabled")


def enabled_sources() -> list[str]:
    return [name for name, cfg in SOURCES.items() if cfg["enabled"]]
