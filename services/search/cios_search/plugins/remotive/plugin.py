"""Remotive plugin — Tier C (public remote/tech job API).

GET https://remotive.com/api/remote-jobs?limit=50&search={query}

Remotive is a remote-only job board, so every listing is remote. The
feed includes an HTML description; when it is >= 40 chars the listing
is marked ``detail_fetched`` so the pipeline skips a detail fetch.

Salaries in the feed are strings (e.g. "$80,000 - $120,000"); they are
parsed with the shared salary parser and reported as stated, in USD
(the ``$`` amounts on this US-centric remote board), with no currency
conversion. ``pay_period`` is "annual" / "monthly" / None only.

No CAPTCHA / Cloudflare bypass: on HTTP 403/429 (or any transport
error) the plugin sets ``last_block_reason`` and returns [].
"""
from __future__ import annotations

import html as _html
import re
import time
from datetime import UTC
from typing import ClassVar

import httpx

from cios_search.parsers import (
    content_hash,
    has_explicit_usd,
    parse_job_type,
    parse_posted_at,
    parse_salary,
)
from cios_search.plugins.sdk.http import make_client

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_API_URL = "https://remotive.com/api/remote-jobs"
_HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "application/json"}
_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _TAG_RE.sub(" ", _html.unescape(str(text)))
    return " ".join(cleaned.split())


def _posted_iso(raw: str | None) -> str:
    parsed = parse_posted_at(str(raw) if raw else None)
    if parsed is None:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _pay_period(period: str | None) -> str | None:
    return {"year": "annual", "month": "monthly"}.get(period or "")


class RemotivePlugin(JobSourcePlugin):
    """Public Remotive API plugin (Tier C, global, priority 20)."""

    NAME = "remotive"
    VERSION = "1.0.0"
    TIER = "C"
    REGIONS: ClassVar[list[str]] = ["global"]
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
        """One Remotive ``jobs[]`` record -> canonical job dict."""
        if not isinstance(raw, dict):
            return None
        title = str(raw.get("title") or "").strip()
        company = str(raw.get("company_name") or "").strip()
        url = str(raw.get("url") or "").strip()
        if not title or not company or not url:
            return None
        location = str(raw.get("candidate_required_location") or "").strip()
        description = _strip_html(raw.get("description"))
        salary_text = str(raw.get("salary") or "")
        salary_min, salary_max, period = parse_salary(salary_text)
        salary_text_for_hash = " ".join(
            str(v) for v in (salary_min, salary_max) if v is not None)
        job_type = parse_job_type(
            str(raw.get("job_type") or "").replace("_", "-") or None)
        job = {
            "source": self.NAME,
            "external_id": str(raw.get("id") or url),
            "content_hash": content_hash(title, company, location,
                                         description, salary_text_for_hash),
            "title": title,
            "company": company,
            "location": location,
            "remote": True,  # Remotive lists remote-only roles.
            "job_type": job_type,
            "industry": str(raw.get("category") or "").strip() or None,
            "salary_min": salary_min,
            "salary_max": salary_max,
            "pay_period": _pay_period(period),
            "salary_currency": "USD" if has_explicit_usd(salary_text) else None,
            "description": description,
            "posted_at": _posted_iso(raw.get("publication_date")),
            "url": url,
        }
        if len(description) >= 40:
            job["detail_fetched"] = True
        return job

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """Search Remotive (server-side ``search``) -> canonical jobs."""
        self.last_block_reason = None
        params: dict = {"limit": 50}
        if query:
            params["search"] = query
        with self._client() as client:
            payload = self._get_json(client, _API_URL, params=params)
        if not isinstance(payload, dict):
            return []
        jobs: list[dict] = []
        for raw in payload.get("jobs") or []:
            job = self.parse_listing(raw)
            if job is None:
                continue
            if company and company.lower() not in job["company"].lower():
                continue
            jobs.append(job)
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """Remotive has no public JSON detail endpoint. If the listing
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


PLUGIN = RemotivePlugin
