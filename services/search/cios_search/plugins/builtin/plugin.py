"""BuiltIn plugin — Tier E (HTML job search).

GET https://builtin.com/jobs — scrapes the HTML job cards matching
``id="job-card-(\\d+)"`` (BuiltIn's REST and GraphQL APIs had
server-side bugs, so the HTML cards are the source). Returns up to
20 listings. Title/company/location/url/date are parsed from each
card's markup with regex — the title anchor is
``data-id="job-card-title"`` (the first ``<a>`` is the company-logo
image link and strips to empty), the company is
``data-id="company-title"`` and the location follows the
``fa-location-dot`` icon.

Enabled by default (``ENABLED = True``) using public job listings. No ToS/legal review has
been recorded for BuiltIn.

Confirmation 2026-12-01 (old CIOS agent's exact answers): BuiltIn
matches our rebuild already — verify it still returns jobs live in
the dry-run; no code change needed.

No CAPTCHA / Cloudflare bypass: on HTTP 403/429 (or a block marker
in the page) the plugin sets ``last_block_reason`` honestly
(``cloudflare_blocked`` / ``http_403`` / ``http_429``) and returns [].
It never retries past the limit and never attempts to solve a
challenge. HTML endpoints drift — if the card markup changes, this
parser returns [] rather than inventing listings.
"""
from __future__ import annotations

import html as _html
import re
from datetime import UTC
from typing import ClassVar

import httpx

from cios_search.parsers import (
    content_hash,
    has_explicit_usd,
    is_remote,
    parse_posted_at,
    parse_salary,
)
from cios_search.plugins.sdk.http import make_client

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_LIST_URL = "https://builtin.com/jobs"
_HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "text/html"}
_TAG_RE = re.compile(r"<[^>]+>")
_CARD_ID_RE = re.compile(r'id="job-card-(\d+)"')
_HREF_RE = re.compile(r'href="([^"]+)"', re.IGNORECASE)
_TIME_RE = re.compile(r'<time[^>]*datetime="([^"]+)"', re.IGNORECASE)
# Live markup (2026-11-30): title anchor carries data-id="job-card-title",
# company anchor data-id="company-title", location follows the
# fa-location-dot icon. The first <a> in a card is the company-logo
# image link (empty text) and must never be taken as the title.
_TITLE_ANCHOR_RE = re.compile(
    r'<a\b[^>]*data-id="job-card-title"[^>]*>(.*?)</a>', re.DOTALL | re.IGNORECASE)
_TITLE_ANCHOR_TAG_RE = re.compile(
    r'<a\b[^>]*data-id="job-card-title"[^>]*>', re.DOTALL | re.IGNORECASE)
_COMPANY_ANCHOR_RE = re.compile(
    r'<a\b[^>]*data-id="company-title"[^>]*>(.*?)</a>', re.DOTALL | re.IGNORECASE)
_LOCATION_ICON_RE = re.compile(
    r'fa-location-dot.*?<span[^>]*>([^<]+)</span>', re.DOTALL | re.IGNORECASE)
_SALARY_RANGE_RE = re.compile(
    r"\$?[\d,]+(?:\.\d+)?\s*[kK]\s*-\s*\$?[\d,]+(?:\.\d+)?\s*[kK]")
_CLOUDFLARE_MARKERS = ("cloudflare", "attention required",
                       "checking your browser", "cf-ray", "just a moment")
_CAPTCHA_MARKERS = ("recaptcha", "g-recaptcha", "captcha")
_MAX_JOBS = 20


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(_TAG_RE.sub(" ", _html.unescape(str(text))).split())


def _posted_iso(raw) -> str:
    parsed = parse_posted_at(str(raw) if raw not in (None, "") else None)
    if parsed is None:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _field(chunk: str, *class_names: str) -> str:
    """First text inside an element whose class contains one of the names."""
    for name in class_names:
        m = re.search(r'class="[^"]*' + re.escape(name) + r'[^"]*"[^>]*>([^<]+)<',
                      chunk, re.IGNORECASE)
        if m:
            return _strip_html(m.group(1))
    return ""


def _data_id_anchor(chunk: str, pattern: re.Pattern) -> tuple[str, str]:
    """(href, text) of a ``data-id`` anchor, or ("", "") when absent."""
    m = pattern.search(chunk)
    if not m:
        return "", ""
    tag_m = _TITLE_ANCHOR_TAG_RE.search(chunk) if pattern is _TITLE_ANCHOR_RE else None
    href = ""
    if tag_m:
        href_m = _HREF_RE.search(tag_m.group(0))
        href = href_m.group(1) if href_m else ""
    return href, _strip_html(m.group(1))


def _job_link(chunk: str) -> tuple[str, str]:
    """Fallback title link for legacy markup: first anchor whose href
    is a ``/job/`` link and whose text is non-empty (skips the
    company-logo image link, whose text strips to empty)."""
    for m in re.finditer(r'<a\b[^>]*>(.*?)</a>', chunk, re.DOTALL | re.IGNORECASE):
        href_m = _HREF_RE.search(m.group(0))
        href = href_m.group(1) if href_m else ""
        text = _strip_html(m.group(1))
        if href.startswith("/job/") and text:
            return href, text
    return "", ""


class BuiltInPlugin(JobSourcePlugin):
    """BuiltIn HTML job-card plugin (Tier E, US, priority 20)."""

    NAME = "builtin"
    VERSION = "1.0.0"
    TIER = "E"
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
    def _client(self) -> httpx.Client:
        return make_client(headers=_HEADERS,
                           timeout=self.TIMEOUT_SECONDS,
                           transport=self._transport)

    # -- Parsing -------------------------------------------------------
    def _parse_cards(self, html: str) -> list[dict]:
        """Regex over ``id="job-card-(\\d+)"`` cards -> canonical jobs."""
        matches = list(_CARD_ID_RE.finditer(html or ""))
        jobs: list[dict] = []
        for i, match in enumerate(matches):
            if len(jobs) >= _MAX_JOBS:
                break
            chunk = html[match.start():
                         matches[i + 1].start() if i + 1 < len(matches)
                         else match.start() + 8000]
            card_id = match.group(1)
            # Title: the data-id="job-card-title" anchor. Fall back to the
            # first non-empty /job/ link (legacy fixture markup). Never
            # the first <a> in the card — that is the company-logo link.
            href, title = _data_id_anchor(chunk, _TITLE_ANCHOR_RE)
            if not title:
                href, title = _job_link(chunk)
            if not href:
                href_m = _HREF_RE.search(chunk)
                href = href_m.group(1) if href_m else ""
            url = ("https://builtin.com" + href) if href.startswith("/") else href
            if not url:
                url = f"https://builtin.com/job/{card_id}"
            _, company = _data_id_anchor(chunk, _COMPANY_ANCHOR_RE)
            if not company:
                company = _field(chunk, "company")
            loc_m = _LOCATION_ICON_RE.search(chunk)
            location = _strip_html(loc_m.group(1)) if loc_m else ""
            if not location:
                location = _field(chunk, "location")
            time_m = _TIME_RE.search(chunk)
            posted = _posted_iso(time_m.group(1)) if time_m else ""
            if not posted:
                rel_m = re.search(r"(\d+\+?\s*(?:minute|hour|day|week|month)s?\s*ago"
                                  r"|just posted|today|yesterday)",
                                  chunk, re.IGNORECASE)
                posted = _posted_iso(rel_m.group(1)) if rel_m else ""
            salary_text = _field(chunk, "salary")
            if not salary_text:
                range_m = _SALARY_RANGE_RE.search(_strip_html(chunk))
                salary_text = range_m.group(0) if range_m else ""
            salary_min, salary_max, pay_period = parse_salary(salary_text)
            if not title:
                continue
            jobs.append({
                "source": self.NAME,
                "external_id": card_id,
                "content_hash": content_hash(title, company, location, "", ""),
                "title": title,
                "company": company,
                "location": location,
                "remote": is_remote(title, location),
                "job_type": None,
                "industry": None,
                "salary_min": salary_min,
                "salary_max": salary_max,
                "pay_period": pay_period,
                "salary_currency": "USD" if (salary_min is not None and has_explicit_usd(salary_text)) else None,
                "description": "",
                "posted_at": posted,
                "url": url,
            })
        return jobs

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """BuiltIn jobs list page -> canonical jobs (cap 20).

        Disabled by default: returns [] without any HTTP request.
        On a block sets ``last_block_reason`` and returns [].
        """
        if not self.ENABLED:
            return []
        self.last_block_reason = None
        params: dict = {}
        if query:
            params["search"] = query
        if location:
            params["location"] = location
        try:
            with self._client() as client:
                resp = client.get(_LIST_URL, params=params)
        except httpx.TimeoutException:
            self.last_block_reason = "timeout"
            return []
        except httpx.HTTPError:
            self.last_block_reason = "request_error"
            return []
        body = (resp.text or "").lower()
        if resp.status_code == 429:
            self.last_block_reason = "http_429"
            return []
        if resp.status_code == 403:
            if any(m in body for m in _CLOUDFLARE_MARKERS):
                self.last_block_reason = "cloudflare_blocked"
            elif any(m in body for m in _CAPTCHA_MARKERS):
                self.last_block_reason = "recaptcha_required"
            else:
                self.last_block_reason = "http_403"
            return []
        if resp.status_code >= 400:
            self.last_block_reason = f"http_{resp.status_code}"
            return []
        if any(m in body for m in _CAPTCHA_MARKERS):
            self.last_block_reason = "recaptcha_required"
            return []
        jobs = self._parse_cards(resp.text)
        return [j for j in jobs
                if not company or company.lower() in j["company"].lower()]

    def fetch_detail(self, listing: dict) -> dict | None:
        """No BuiltIn detail fetch in this round; cards carry no
        description. Returns None (the aggregator's shared detail
        fetcher handles the generic case)."""
        return None

    def health_check(self) -> dict:
        if not self.ENABLED:
            return {"ok": False, "reason": "disabled"}
        if self.last_block_reason:
            return {"ok": False, "reason": self.last_block_reason}
        return {"ok": True, "reason": "ok"}


PLUGIN = BuiltInPlugin
