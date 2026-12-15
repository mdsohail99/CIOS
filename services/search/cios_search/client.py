"""Job search client: robots.txt respect, per-source rate limits, dedupe.

NO CAPTCHA solving, NO credentialed access, NO bot-control bypass.
On a block (403/429) the source backs off and is paused; the UI shows
"Jobs from [source] are paused, last updated [time]".

Adzuna credentials come from the vault only (never hardcoded): the caller
passes app_id/api_key obtained via the API vault
(apps/api/src/core/vault.py ``get_secret("adzuna_app_id")`` /
``get_secret("adzuna_api_key")``), or ``adzuna_credentials_from_vault()``
reads the same names from the vault's env fallback
(CIOS_SECRET_ADZUNA_APP_ID / CIOS_SECRET_ADZUNA_API_KEY).
"""
from __future__ import annotations

import logging
import os
import time
import urllib.parse
import urllib.robotparser

import httpx

from .parsers import PARSERS
from .registry import SOURCES, SourceBlocked, SourceNotEnabled, require_enabled

log = logging.getLogger(__name__)

USER_AGENT = "CIOSBot/1.0"
ADZUNA_BASE = "https://api.adzuna.com/v1/api/jobs"
DEFAULT_RESULTS_PER_PAGE = 20
MAX_RESULTS_PER_PAGE = 50

_last_request: dict[str, float] = {}


def rate_limit_wait(source: str) -> float:
    """Seconds to wait before the next request to ``source`` (0 = go now)."""
    interval = SOURCES[source]["rate_limit_seconds"]
    last = _last_request.get(source, 0.0)
    return max(0.0, interval - (time.monotonic() - last))


def _respect_rate_limit(source: str) -> None:
    wait = rate_limit_wait(source)
    if wait > 0:
        time.sleep(wait)
    _last_request[source] = time.monotonic()


def robots_allowed(url: str, user_agent: str = USER_AGENT) -> bool:
    """True if the site's robots.txt allows ``user_agent`` to fetch ``url``.

    Fail closed on a fetched robots.txt that disallows the URL; fail open
    only when robots.txt itself cannot be retrieved at all (the fetch is
    still rate-limited). Note ``urllib.robotparser`` does not follow
    redirects, so robots.txt is fetched via httpx first.
    """
    try:
        parsed = urllib.parse.urlparse(url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        try:
            resp = httpx.get(robots_url, headers={"User-Agent": user_agent}, timeout=15,
                             follow_redirects=True)
            body = resp.text if resp.status_code == 200 else ""
        except httpx.HTTPError:
            return True
        if not body:
            return True
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(body.splitlines())
        return rp.can_fetch(user_agent, url)
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.debug("search.robots_check_failed url=%s error=%s", url, type(exc).__name__)
        return True


def _http_get(url: str, source: str, params: dict | None = None,
              max_retries: int = 3) -> httpx.Response:
    """GET with per-source rate limiting and backoff on 429/403.

    Backs off exponentially (2s, 4s, 8s) and then stops — never retries
    past the limit, never works around a block.
    """
    require_enabled(source)
    if not robots_allowed(url):
        raise SourceBlocked(f"robots.txt disallows fetching {url} as {USER_AGENT}")
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        _respect_rate_limit(source)
        try:
            resp = httpx.get(url, params=params, headers={"User-Agent": USER_AGENT},
                             timeout=30, follow_redirects=True)
        except httpx.HTTPError as exc:
            last_error = exc
            time.sleep(2 ** attempt)
            continue
        if resp.status_code in (429, 403):
            if attempt == max_retries:
                raise SourceBlocked(
                    f"{source} returned HTTP {resp.status_code} for {url} — "
                    "backing off and pausing the source (no bypass attempted)")
            time.sleep(2 ** (attempt + 1))
            continue
        resp.raise_for_status()
        return resp
    raise SourceBlocked(f"{source} request to {url} failed: {last_error}")


# ---------------------------------------------------------------------------
# Adzuna official API
# ---------------------------------------------------------------------------

def adzuna_credentials_from_vault() -> tuple[str, str]:
    """Read Adzuna credentials the way the API vault does (env fallback).

    Prefers the real vault when the API package is importable; otherwise
    reads CIOS_SECRET_ADZUNA_APP_ID / CIOS_SECRET_ADZUNA_API_KEY (the
    vault's own env names). Returns ("", "") when nothing is configured.
    Never logs or prints the values.
    """
    try:
        import sys
        vault_mod = sys.modules.get("src.core.vault")
        if vault_mod is not None and hasattr(vault_mod, "get_secret"):
            get_secret = vault_mod.get_secret
            return get_secret("adzuna_app_id") or "", get_secret("adzuna_api_key") or ""
    except (OSError, ValueError) as exc:
        log.debug("search.vault_credentials_unavailable error=%s", type(exc).__name__)
    return (os.environ.get("CIOS_SECRET_ADZUNA_APP_ID", "") or
            os.environ.get("ADZUNA_APP_ID", ""),
            os.environ.get("CIOS_SECRET_ADZUNA_API_KEY", "") or
            os.environ.get("ADZUNA_APP_KEY", ""))


def _adzuna_country(country: str | None, where: str) -> str:
    """Adzuna country code for a search: an explicit ``country`` wins,
    else the search location (``where``) is resolved to its country.
    Raises ValueError when neither gives a country Adzuna serves —
    there is no default country; a search with no country cannot run."""
    from .parsers import COUNTRY_CURRENCY, resolve_country

    if country:
        code = str(country).strip().lower()
        if code.upper() in COUNTRY_CURRENCY:
            return code
        raise ValueError(f"Adzuna does not serve country {country!r}")
    code = resolve_country(where or "")
    if code and code.upper() in COUNTRY_CURRENCY:
        return code.lower()
    raise ValueError(
        "Adzuna needs a country: pass country= or a location it can "
        f"resolve to one (got where={where!r})")


def _redact_adzuna_text(text: str, app_id: str, api_key: str) -> str:
    out = text or ""
    for secret in (api_key, app_id):
        if secret and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


def fetch_adzuna(country: str | None = None, query: str = "software developer",
                 where: str = "", app_id: str = "", api_key: str = "",
                 results_per_page: int = DEFAULT_RESULTS_PER_PAGE,
                 max_pages: int = 1, sort_by: str = "date") -> list[dict]:
    """Adzuna official API search.

    Credentials come from the vault — never hardcoded. ``results_per_page``
    is clamped to the API maximum of 50. ``country`` defaults to the
    country of ``where`` (the search location); salaries in the response
    are annual amounts in that country's currency (see AdzunaParser).
    ``sort_by="date"`` returns newest first, matching the 6h freshness target.
    """
    if not app_id or not api_key:
        app_id, api_key = adzuna_credentials_from_vault()
    if not app_id or not api_key:
        raise SourceNotEnabled("Adzuna API credentials are not configured in the vault")
    require_enabled("adzuna")
    country = _adzuna_country(country, where)
    results_per_page = max(1, min(int(results_per_page), MAX_RESULTS_PER_PAGE))
    jobs: list[dict] = []
    for page in range(1, max(1, int(max_pages)) + 1):
        _respect_rate_limit("adzuna")
        try:
            resp = httpx.get(f"{ADZUNA_BASE}/{country}/search/{page}",
                             params={"app_id": app_id, "app_key": api_key,
                                     "what": query, "where": where,
                                     "results_per_page": results_per_page,
                                     "sort_by": sort_by, "content-type": "application/json"},
                             headers={"User-Agent": USER_AGENT}, timeout=30)
        except httpx.HTTPError as exc:
            safe_msg = _redact_adzuna_text(str(exc), app_id, api_key)
            raise SourceBlocked(f"Adzuna API request failed: {safe_msg}") from None
        if resp.status_code == 401:
            raise SourceNotEnabled("Adzuna API credentials rejected (HTTP 401) — check the vault entry")
        if resp.status_code in (429, 403):
            raise SourceBlocked(f"Adzuna API returned HTTP {resp.status_code} — backing off")
        if resp.status_code >= 400:
            raise SourceBlocked(f"Adzuna API returned HTTP {resp.status_code}")
        page_results = resp.json().get("results", [])
        if not page_results:
            break
        jobs.extend(PARSERS["adzuna"].parse_listing(r, country=country) for r in page_results)
        if len(page_results) < results_per_page:
            break
    return dedupe_jobs(jobs)


FETCHERS = {"adzuna": fetch_adzuna}


def dedupe_jobs(jobs: list[dict]) -> list[dict]:
    """Dedupe on canonical identity (source, external_id, content_hash)."""
    seen: dict[tuple, dict] = {}
    for job in jobs:
        key = (job["source"], job["external_id"], job["content_hash"])
        seen.setdefault(key, job)
    return list(seen.values())
