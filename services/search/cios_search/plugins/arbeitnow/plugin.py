"""Arbeitnow plugin — Tier C (public remote/tech job API).

GET https://www.arbeitnow.com/api/job-board-api?page=1..3 (100/page)

The public API ignores search/location parameters, so this plugin
fetches up to 3 pages and filters locally on the query words
(title/company), capped at 25 matches. The feed includes a
description; when it is >= 40 chars the listing is marked
``detail_fetched`` so the pipeline skips a detail fetch.

No salary fields are taken from this feed: no salary field is
documented for the public job-board API, so salary_min / salary_max
are None and ``salary_currency`` is None (never guessed).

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

from cios_search.parsers import content_hash, is_remote, parse_job_type, parse_posted_at
from cios_search.plugins.sdk.http import make_client

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_API_URL = "https://www.arbeitnow.com/api/job-board-api"
_HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "application/json"}
_TAG_RE = re.compile(r"<[^>]+>")
_MAX_PAGES = 3
_MAX_MATCHES = 25


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _TAG_RE.sub(" ", _html.unescape(str(text)))
    return " ".join(cleaned.split())


def _posted_iso(raw) -> str:
    """Epoch seconds (live ``created_at`` is an int) or an ISO string."""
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
    if not words:
        return True
    haystack = text.lower()
    return any(word in haystack for word in words)


class ArbeitnowPlugin(JobSourcePlugin):
    """Public Arbeitnow API plugin (Tier C, DE/AT/CH/EU, priority 20)."""

    NAME = "arbeitnow"
    VERSION = "1.0.0"
    TIER = "C"
    REGIONS: ClassVar[list[str]] = ["DE", "AT", "CH", "EU"]
    PRIORITY = 20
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
        """One Arbeitnow ``data[]`` record -> canonical job dict."""
        if not isinstance(raw, dict):
            return None
        title = str(raw.get("title") or "").strip()
        company = str(raw.get("company_name") or "").strip()
        url = str(raw.get("url") or "").strip()
        if not title or not company or not url:
            return None
        location = str(raw.get("location") or "").strip()
        description = _strip_html(raw.get("description"))
        job_types = raw.get("job_types") or []
        if isinstance(job_types, str):
            job_types = [job_types]
        job_type = None
        for raw_type in job_types:
            job_type = parse_job_type(str(raw_type).replace("_", "-") or None)
            if job_type:
                break
        remote_raw = raw.get("remote")
        remote = bool(remote_raw) if isinstance(remote_raw, bool) else \
            is_remote(title, location, description)
        job = {
            "source": self.NAME,
            "external_id": str(raw.get("slug") or raw.get("id") or url),
            "content_hash": content_hash(title, company, location,
                                         description, ""),
            "title": title,
            "company": company,
            "location": location,
            "remote": remote,
            "job_type": job_type,
            "industry": None,
            "salary_min": None,
            "salary_max": None,
            "pay_period": None,
            "salary_currency": None,
            "description": description,
            "posted_at": _posted_iso(raw.get("created_at")),
            "url": url,
        }
        if len(description) >= 40:
            job["detail_fetched"] = True
        return job

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """Fetch up to 3 pages (API ignores search) and filter locally
        on the query words in title/company, capped at 25 matches."""
        self.last_block_reason = None
        words = _query_words(query)
        jobs: list[dict] = []
        with self._client() as client:
            for page in range(1, _MAX_PAGES + 1):
                payload = self._get_json(client, _API_URL, params={"page": page})
                if not isinstance(payload, dict):
                    break
                records = payload.get("data") or []
                if not records:
                    break
                for raw in records:
                    job = self.parse_listing(raw)
                    if job is None:
                        continue
                    if not _matches_query(f"{job['title']} {job['company']}", words):
                        continue
                    if company and company.lower() not in job["company"].lower():
                        continue
                    jobs.append(job)
                    if len(jobs) >= _MAX_MATCHES:
                        return jobs
                if self.last_block_reason:
                    break
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """Arbeitnow has no public JSON detail endpoint. If the listing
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
            payload = self._get_json(client, _API_URL, params={"page": 1})
        if payload is None:
            return {"ok": False, "reason": self.last_block_reason or "request_error"}
        return {"ok": True, "reason": "ok"}


PLUGIN = ArbeitnowPlugin
