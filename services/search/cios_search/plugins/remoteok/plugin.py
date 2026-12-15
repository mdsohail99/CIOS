"""RemoteOK plugin — Tier C (public remote/tech job API).

GET https://remoteok.com/api

GOTCHA: ``data[0]`` is always a legal-notice metadata dict, so this
plugin iterates ``data[1:]`` only. Entries missing a position or a
company are skipped. The feed includes an HTML description; when it
is >= 40 chars the listing is marked ``detail_fetched`` so the
pipeline skips a detail fetch.

``salary_min`` / ``salary_max`` are reported as stated with
``salary_currency`` "USD" and ``pay_period`` "annual" (the salary
fields on this board are annual USD ranges); no currency conversion
is ever applied. The API ignores search parameters, so results are
filtered locally on the query words (title/company/tags).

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

_API_URL = "https://remoteok.com/api"
_HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "application/json"}
_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _TAG_RE.sub(" ", _html.unescape(str(text)))
    return " ".join(cleaned.split())


def _posted_iso(raw) -> str:
    """Epoch seconds or an ISO string -> UTC ISO string."""
    if isinstance(raw, (int, float)) and raw:
        try:
            return datetime.fromtimestamp(float(raw), tz=UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    if isinstance(raw, str) and raw.strip().isdigit():
        try:
            return datetime.fromtimestamp(float(raw.strip()), tz=UTC).isoformat()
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


class RemoteOKPlugin(JobSourcePlugin):
    """Public RemoteOK API plugin (Tier C, global, priority 25)."""

    NAME = "remoteok"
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
        """One RemoteOK record -> canonical job dict.

        ``raw`` must be a real job record, never ``data[0]`` (the
        legal-notice metadata dict). Entries missing position/company
        are skipped (None)."""
        if not isinstance(raw, dict):
            return None
        title = str(raw.get("position") or "").strip()
        company = str(raw.get("company") or "").strip()
        url = str(raw.get("url") or raw.get("apply_url") or "").strip()
        if url.startswith("/"):
            url = "https://remoteok.com" + url
        if not title or not company or not url:
            return None
        location = str(raw.get("location") or "").strip()
        description = _strip_html(raw.get("description"))
        salary_min = raw.get("salary_min")
        salary_max = raw.get("salary_max")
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
        tags = raw.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        job_type = None
        for tag in tags:
            job_type = parse_job_type(str(tag).replace("_", "-") or None)
            if job_type:
                break
        explicit_currency = str(raw.get("currency") or raw.get("salary_currency") or "").strip().upper() or None
        job = {
            "source": self.NAME,
            "external_id": str(raw.get("id") or url),
            "content_hash": content_hash(title, company, location,
                                         description, salary_text_for_hash),
            "title": title,
            "company": company,
            "location": location,
            "remote": True,  # RemoteOK lists remote-only roles.
            "job_type": job_type,
            "industry": None,
            "salary_min": salary_min,
            "salary_max": salary_max,
            "pay_period": "annual" if has_salary else None,
            "salary_currency": explicit_currency if has_salary else None,
            "description": description,
            "posted_at": _posted_iso(raw.get("date") or raw.get("epoch")),
            "url": url,
        }
        if len(description) >= 40:
            job["detail_fetched"] = True
        return job

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """Fetch the feed, skip ``data[0]`` (legal notice), and filter
        locally on the query words in title/company/tags."""
        self.last_block_reason = None
        words = _query_words(query)
        with self._client() as client:
            payload = self._get_json(client, _API_URL)
        if not isinstance(payload, list):
            return []
        jobs: list[dict] = []
        for raw in payload[1:]:  # data[0] is always the legal notice.
            job = self.parse_listing(raw)
            if job is None:
                continue
            tags = raw.get("tags") or []
            haystack = f"{job['title']} {job['company']} {' '.join(map(str, tags))}"
            if not _matches_query(haystack, words):
                continue
            if company and company.lower() not in job["company"].lower():
                continue
            jobs.append(job)
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """RemoteOK has no public JSON detail endpoint. If the listing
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
            payload = self._get_json(client, _API_URL)
        if payload is None:
            return {"ok": False, "reason": self.last_block_reason or "request_error"}
        return {"ok": True, "reason": "ok"}


PLUGIN = RemoteOKPlugin
