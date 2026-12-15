"""Himalayas plugin — Tier C (public remote/tech job API).

GET https://himalayas.app/jobs/api?limit=50

The API ignores search parameters, so this plugin fetches the feed
and filters locally on the query words (title/company). The feed
includes an embedded description; when it is >= 40 chars the listing
is marked ``detail_fetched`` so the pipeline skips a detail fetch.

``minSalary`` / ``maxSalary`` are reported as stated with
``salary_currency`` "USD" and ``pay_period`` "annual" (the salary
fields on this board are annual USD ranges); no currency conversion
is ever applied. If a salary field is absent the salary fields are
None.

No CAPTCHA / Cloudflare bypass: on HTTP 403/429 (or any transport
error) the plugin sets ``last_block_reason`` and returns [].
"""
from __future__ import annotations

import html as _html
import re
import time
from datetime import UTC, datetime
from typing import ClassVar

import httpx

from cios_search.parsers import content_hash, parse_job_type, parse_posted_at
from cios_search.plugins.sdk.http import make_client

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_API_URL = "https://himalayas.app/jobs/api"
_HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "application/json"}
_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _TAG_RE.sub(" ", _html.unescape(str(text)))
    return " ".join(cleaned.split())


def _posted_iso(raw) -> str:
    """Epoch seconds (live ``pubDate`` is an int) or an ISO string."""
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
    parsed = parse_posted_at(str(raw) if raw else None)
    if parsed is None:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _query_words(query: str) -> list[str]:
    return [w for w in (query or "").lower().split() if len(w) > 2]


def _matches_query(text: str, words: list[str]) -> bool:
    """Any-word match, like the aggregator's strict_filter
    (``SearchIntent.title_matches``) and ``_common.title_matches_query``:
    "software developer" must still match a "Software Engineer"
    posting — the words are near-synonyms in job titles. The previous
    all-words match dropped every such posting (0 results for
    "software developer" on the live feed, 2026-11-30)."""
    if not words:
        return True
    haystack = text.lower()
    return any(word in haystack for word in words)


class HimalayasPlugin(JobSourcePlugin):
    """Public Himalayas API plugin (Tier C, global, priority 25)."""

    NAME = "himalayas"
    VERSION = "1.0.0"
    TIER = "C"
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY = 25
    ENABLED = True
    TIMEOUT_SECONDS = 15
    RATE_LIMIT_SECONDS = 1.0

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        super().__init__()
        self._transport = transport
        self.last_block_reason: str | None = None
        self._last_request_at = 0.0

    # -- HTTP plumbing -------------------------------------------------
    def _client(self) -> httpx.Client:
        return make_client(headers=_HEADERS,
                           timeout=self.TIMEOUT_SECONDS,
                           transport=self._transport)

    def _rate_limit(self) -> None:
        elapsed = time.monotonic() - self._last_request_at
        if elapsed < self.RATE_LIMIT_SECONDS:
            time.sleep(self.RATE_LIMIT_SECONDS - elapsed)
        self._last_request_at = time.monotonic()

    def _get_json(self, client: httpx.Client, url: str,
                  params: dict | None = None):
        """GET + decode JSON. On any block/error set last_block_reason
        and return None; never raise out of a discover call."""
        try:
            self._rate_limit()
            resp = client.get(url, params=params)
        except httpx.TimeoutException:
            self.last_block_reason = "timeout"
            return None
        except httpx.HTTPError:
            self.last_block_reason = "request_error"
            return None
        if resp.status_code == 403:
            self.last_block_reason = "http_403"
            return None
        if resp.status_code == 429:
            self.last_block_reason = "http_429"
            return None
        if resp.status_code >= 400:
            self.last_block_reason = f"http_{resp.status_code}"
            return None
        try:
            return resp.json()
        except ValueError:
            self.last_block_reason = "bad_json"
            return None

    # -- Parsing -------------------------------------------------------
    def parse_listing(self, raw: dict) -> dict | None:
        """One Himalayas ``jobs[]`` record -> canonical job dict."""
        if not isinstance(raw, dict):
            return None
        title = str(raw.get("title") or "").strip()
        company_raw = raw.get("companyName") or raw.get("company") or ""
        if isinstance(company_raw, dict):
            company = str(company_raw.get("name") or "").strip()
        else:
            company = str(company_raw).strip()
        url = str(raw.get("applicationLink") or raw.get("url") or "").strip()
        if not title or not company or not url:
            return None
        restrictions = raw.get("locationRestrictions") or []
        if isinstance(restrictions, str):
            restrictions = [restrictions]
        location = ", ".join(str(r).strip() for r in restrictions if str(r).strip())
        description = _strip_html(raw.get("description") or raw.get("excerpt"))
        salary_min = raw.get("minSalary")
        salary_max = raw.get("maxSalary")
        try:
            salary_min = float(salary_min) if salary_min is not None else None
        except (TypeError, ValueError):
            salary_min = None
        try:
            salary_max = float(salary_max) if salary_max is not None else None
        except (TypeError, ValueError):
            salary_max = None
        if salary_max is None:
            salary_max = salary_min
        has_salary = salary_min is not None or salary_max is not None
        salary_text_for_hash = " ".join(
            str(v) for v in (salary_min, salary_max) if v is not None)
        job_type_raw = raw.get("employmentType") or raw.get("jobType") or ""
        job_type = parse_job_type(str(job_type_raw).replace("_", "-") or None)
        explicit_currency = str(raw.get("currency") or raw.get("salary_currency") or "").strip().upper() or None
        job = {
            "source": self.NAME,
            "external_id": str(raw.get("guid") or raw.get("id") or url),
            "content_hash": content_hash(title, company, location,
                                         description, salary_text_for_hash),
            "title": title,
            "company": company,
            "location": location,
            "remote": True,  # Himalayas lists remote roles.
            "job_type": job_type,
            "industry": None,
            "salary_min": salary_min,
            "salary_max": salary_max,
            "pay_period": "annual" if has_salary else None,
            "salary_currency": explicit_currency if has_salary else None,
            "description": description,
            "posted_at": _posted_iso(raw.get("pubDate")),
            "url": url,
        }
        if len(description) >= 40:
            job["detail_fetched"] = True
        return job

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """Fetch the feed (API ignores search) and filter locally on
        the query words in title/company."""
        self.last_block_reason = None
        words = _query_words(query)
        with self._client() as client:
            payload = self._get_json(client, _API_URL, params={"limit": 50})
        if not isinstance(payload, dict):
            return []
        jobs: list[dict] = []
        for raw in payload.get("jobs") or []:
            job = self.parse_listing(raw)
            if job is None:
                continue
            if not _matches_query(f"{job['title']} {job['company']}", words):
                continue
            if company and company.lower() not in job["company"].lower():
                continue
            jobs.append(job)
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """Himalayas has no public JSON detail endpoint. If the listing
        already carries a usable description, return it unchanged;
        otherwise there is nothing further to fetch here (None)."""
        if not isinstance(listing, dict):
            return None
        if listing.get("detail_fetched") or len(listing.get("description") or "") >= 40:
            return listing
        return None

    def health_check(self) -> dict:
        """Lightweight liveness probe against the public API."""
        if not self.ENABLED:
            return {"ok": False, "reason": "disabled"}
        with self._client() as client:
            payload = self._get_json(client, _API_URL, params={"limit": 1})
        if payload is None:
            return {"ok": False, "reason": self.last_block_reason or "request_error"}
        return {"ok": True, "reason": "ok"}


PLUGIN = HimalayasPlugin
