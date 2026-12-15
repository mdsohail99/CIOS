"""Idealist plugin — Tier C (public client-side Algolia index).

POST https://{app_id}-dsn.algolia.net/1/indexes/idealist7-production/query
with the ``filters=type:JOB`` filter sent as URL-encoded ``params``
in the JSON body, reusing Idealist's public client-side Algolia
credentials.

Credentials: the 32-character search-only key published in
Idealist's own page HTML, the same kind the old CIOS build hardcodes
as its default (verified live 2026-11-30 — 16 jobs). The 22-char key
scraped from the same page 403s ("Invalid Application-ID or API
key") and must NOT be used. The environment (``IDEALIST_APP_ID`` /
``IDEALIST_SEARCH_KEY``) overrides the defaults when set. The key is
search-only (read-only Algolia search on a public index), not an
account credential.

Parses ``hits[]``. Live hits (verified 2026-11-30) carry ``name``
(not ``title``), ``orgName`` (not ``company``), ``url`` as a locale
dict (``{"en": "/en/nonprofit-job/...", "es": ...}``), ``published``
as epoch seconds, location as ``city`` / ``state`` / ``country``,
``jobType`` as a list (``["FULL_TIME"]``), and salary as
``salaryMinimum`` / ``salaryMaximum`` / ``salaryCurrency`` /
``salaryPeriod``. The legacy ``title`` / ``company`` / string-``url``
shape is still accepted as a fallback.

Enabled by default (``ENABLED = True``) using public job listings. No ToS/legal review has
been recorded for Idealist.

No CAPTCHA / Cloudflare bypass: on HTTP 403/429 the plugin sets
``last_block_reason`` honestly (``http_403`` / ``http_429``) and
returns []. It never retries past the limit and never attempts to
solve a challenge.
"""
from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import ClassVar
from urllib.parse import urlencode

import httpx

from cios_search.parsers import content_hash, is_remote, parse_job_type, parse_posted_at
from cios_search.plugins.sdk.http import make_client

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_HEADERS = {"User-Agent": "CIOSBot/1.0", "Content-Type": "application/json"}
_INDEX = "idealist7-production"
# Public client-side Algolia credentials (see module docstring): the
# 32-char search-only key, NOT the 22-char page key (that one 403s).
# Env vars IDEALIST_APP_ID / IDEALIST_SEARCH_KEY override these.
_DEFAULT_APP_ID = "NSV3AUESS7"
_DEFAULT_SEARCH_KEY = "c2730ea10ab82787f2f3cc961e8c1e06"
_BASE_URL = "https://www.idealist.org"
_POSTED_KEYS = ("published", "posted_date", "postedDate", "date",
                "created_at", "createdAt", "postedAt")


def _posted_iso(raw) -> str:
    """Epoch seconds (live ``published``) or an ISO/relative string."""
    if isinstance(raw, (int, float)) and raw:
        try:
            return datetime.fromtimestamp(float(raw),
                                          tz=UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    if isinstance(raw, str) and raw.strip().isdigit():
        try:
            return datetime.fromtimestamp(float(raw.strip()),
                                          tz=UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    parsed = parse_posted_at(str(raw) if raw not in (None, "") else None)
    if parsed is None:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _locale_url(value, locale: str = "en") -> str:
    """Algolia ``url`` is a locale dict (``{"en": "/en/..."}``) on live
    hits, a plain string on legacy ones. Always returns an absolute
    idealist.org URL or ""."""
    if isinstance(value, dict):
        path = (value.get(locale) or value.get("en")
                or next((v for v in value.values() if v), ""))
        value = path
    value = str(value or "").strip()
    if not value:
        return ""
    if value.startswith("http"):
        return value
    return _BASE_URL + value if value.startswith("/") else _BASE_URL + "/" + value


def _location(raw: dict) -> str:
    """Live hits split location into city/state/country; legacy hits
    carry a single ``location`` / ``locations`` string."""
    parts = [
        str(raw.get("city") or "").strip(),
        str(raw.get("state") or raw.get("stateStr") or "").strip(),
        str(raw.get("country") or "").strip(),
    ]
    joined = ", ".join(p for p in parts if p)
    if joined:
        return joined
    return _name(raw.get("location") or raw.get("locations")).strip()


def _job_type(raw) -> str | None:
    """``jobType`` is a list (``["FULL_TIME"]``) on live hits."""
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    return parse_job_type(
        str(raw or "").replace("_", "-").lower() or None)


def _salary(raw: dict) -> tuple[float | None, float | None, str | None, str | None]:
    """Live salary fields; period is normalised to the canonical
    enum (``YEAR`` -> ``year``). Returns (min, max, period, currency)."""
    def _num(value):
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None
    salary_min = _num(raw.get("salaryMinimum"))
    salary_max = _num(raw.get("salaryMaximum"))
    if salary_max is None:
        salary_max = salary_min
    period_raw = str(raw.get("salaryPeriod") or "").strip().lower()
    period = period_raw if period_raw in (
        "hour", "day", "week", "month", "year") else None
    currency = str(raw.get("salaryCurrency") or "").strip().upper() or None
    if salary_min is None and salary_max is None:
        currency, period = None, None
    return salary_min, salary_max, period, currency


def _name(value) -> str:
    if isinstance(value, dict):
        return str(value.get("name") or value.get("title") or "")
    if isinstance(value, list):
        return str(value[0] if value else "")
    return str(value or "")


class IdealistPlugin(JobSourcePlugin):
    """Idealist Algolia-search plugin (Tier C, US, priority 20)."""

    NAME = "idealist"
    VERSION = "1.0.0"
    TIER = "C"
    REGIONS: ClassVar[list[str]] = ["US"]
    PRIORITY = 20
    ENABLED = True
    TIMEOUT_SECONDS = 15
    RATE_LIMIT_SECONDS = 1.0

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        super().__init__()
        self._transport = transport
        self.last_block_reason: str | None = None

    # -- HTTP plumbing -------------------------------------------------
    def _client(self, app_id: str, search_key: str) -> httpx.Client:
        headers = dict(_HEADERS)
        headers["X-Algolia-Application-Id"] = app_id
        headers["X-Algolia-API-Key"] = search_key
        return make_client(headers=headers, timeout=self.TIMEOUT_SECONDS,
                           transport=self._transport)

    # -- Parsing -------------------------------------------------------
    def parse_listing(self, raw: dict) -> dict | None:
        """One Idealist Algolia ``hits[]`` record -> canonical job dict."""
        if not isinstance(raw, dict):
            return None
        title = str(raw.get("name") or raw.get("title") or "").strip()
        company = str(raw.get("orgName") or "").strip() or _name(
            raw.get("company") or raw.get("organization")).strip()
        url = _locale_url(raw.get("url") or raw.get("link") or "")
        if not title or not url:
            return None
        location = _location(raw)
        posted_raw = next((raw.get(k) for k in _POSTED_KEYS
                           if raw.get(k) not in (None, "")), None)
        salary_min, salary_max, pay_period, salary_currency = _salary(raw)
        description = _name(raw.get("description")).strip()
        return {
            "source": self.NAME,
            "external_id": str(raw.get("objectID") or raw.get("id") or url),
            "content_hash": content_hash(title, company, location,
                                         description, ""),
            "title": title,
            "company": company,
            "location": location,
            "remote": is_remote(title, location) or str(
                raw.get("locationType") or "").strip().upper() == "REMOTE",
            "job_type": _job_type(raw.get("job_type") or raw.get("jobType")
                                  or raw.get("type")),
            "industry": _name(raw.get("category")) or None,
            "salary_min": salary_min,
            "salary_max": salary_max,
            "pay_period": pay_period,
            "salary_currency": salary_currency,
            "description": description,
            "posted_at": _posted_iso(posted_raw),
            "url": url,
        }

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """Idealist Algolia index -> canonical jobs.

        Returns [] without any HTTP request when disabled.
        Missing credentials -> [] with ``missing_credentials``.
        On a block sets ``last_block_reason`` and returns [].
        """
        if not self.ENABLED:
            return []
        self.last_block_reason = None
        # Env overrides the public defaults; an empty env value falls
        # back to the default (never to "missing_credentials" — the
        # defaults are always present, per the old CIOS build).
        app_id = os.environ.get("IDEALIST_APP_ID") or _DEFAULT_APP_ID
        search_key = os.environ.get("IDEALIST_SEARCH_KEY") or _DEFAULT_SEARCH_KEY
        if not app_id or not search_key:
            self.last_block_reason = "missing_credentials"
            return []
        params: dict = {"filters": "type:JOB", "hitsPerPage": 20}
        if query:
            params["query"] = query
        url = f"https://{app_id}-dsn.algolia.net/1/indexes/{_INDEX}/query"
        try:
            with self._client(app_id, search_key) as client:
                resp = client.post(url, json={"params": urlencode(params)})
        except httpx.TimeoutException:
            self.last_block_reason = "timeout"
            return []
        except httpx.HTTPError:
            self.last_block_reason = "request_error"
            return []
        if resp.status_code == 429:
            self.last_block_reason = "http_429"
            return []
        if resp.status_code == 403:
            self.last_block_reason = "http_403"
            return []
        if resp.status_code >= 400:
            self.last_block_reason = f"http_{resp.status_code}"
            return []
        try:
            payload = resp.json()
        except ValueError:
            self.last_block_reason = "bad_json"
            return []
        jobs: list[dict] = []
        records = payload.get("hits") if isinstance(payload, dict) else None
        for raw in records or []:
            job = self.parse_listing(raw)
            if job is None:
                continue
            if company and company.lower() not in job["company"].lower():
                continue
            jobs.append(job)
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """No separate Idealist detail fetch in this round; hits
        already carry the description. Returns None (the aggregator's
        shared detail fetcher handles the generic case)."""
        return None

    def health_check(self) -> dict:
        if not self.ENABLED:
            return {"ok": False, "reason": "disabled"}
        if self.last_block_reason:
            return {"ok": False, "reason": self.last_block_reason}
        return {"ok": True, "reason": "ok"}


PLUGIN = IdealistPlugin
