"""Y Combinator jobs plugin — Tier E (HTML job search).

GET https://www.ycombinator.com/jobs — no public REST API exists.
The page embeds one JSON object per job (``{"id", "title", "url":
"/companies/<slug>/jobs/...", "location", "type", "companyName",
"salaryRange", "lastActive", "createdAt", ...}``) in its HTML, and
that embedded JSON is the source — the old "•"-separated card-text
split mis-parsed the current markup (company came out as "Full-time",
location as "Engineering"). A legacy link-based parse is kept as a
fallback for markup without the embedded JSON. The full URL slug is
kept as ``external_id`` (e.g.
``companies/acme/jobs/software-engineer-abc123``) to avoid
per-company ID collisions.

URL note (verified 2026-11-30): https://www.ycombinator.com/jobs
returns HTTP 200 with 20 embedded job records — the 404
``{"message":"Not found"}`` seen in the earlier dry run does not
reproduce. https://www.workatastartup.com/jobs also returns 200 but
is JS-driven (no job links or job JSON in the HTML), so it is not a
usable HTML source; ycombinator.com/jobs stays the URL. If /jobs
404s again, that is a site-side change to report, not a URL to
guess.

Enabled by default (``ENABLED = True``) using public job listings. No ToS/legal review has
been recorded for Y Combinator.

Confirmation 2026-12-01 (old CIOS agent's exact answers): the old
build only had the "•"-split parser. Keep our newer embedded-JSON
parser with the "•"-split fallback (it is strictly better — the
"•"-split mis-parsed company/location on the current markup);
verify it still returns jobs live in the dry-run.

No CAPTCHA / Cloudflare bypass: on HTTP 403/429 (or a block marker
in the page) the plugin sets ``last_block_reason`` honestly
(``cloudflare_blocked`` / ``http_403`` / ``http_429``) and returns [].
It never retries past the limit and never attempts to solve a
challenge. HTML endpoints drift — if the card markup changes, this
parser returns [] rather than inventing listings.
"""
from __future__ import annotations

import html as _html
import json
import re
from datetime import UTC
from typing import ClassVar

import httpx

from cios_search.parsers import (
    content_hash,
    has_explicit_usd,
    is_remote,
    parse_job_type,
    parse_posted_at,
    parse_salary,
)
from cios_search.plugins.sdk.http import make_client

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_LIST_URL = "https://www.ycombinator.com/jobs"
_HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "text/html"}
_TAG_RE = re.compile(r"<[^>]+>")
_LINK_RE = re.compile(
    r'<a[^>]+href="(/companies/[^"]+/jobs/[^"]+)"[^>]*>(.*?)</a>',
    re.DOTALL | re.IGNORECASE)
# Start of an embedded job JSON object: {"id":<int>,"title":...
_JOB_JSON_RE = re.compile(r'\{"id":\d+,"title":')
# YC relative dates are bare durations ("4 days", "8 months") with no
# "ago"; parse_posted_at needs the "ago" (or an "Xd" prefix) to parse.
_BARE_DURATION_RE = re.compile(
    r"^\s*\d+\+?\s*(?:minute|hour|day|week|month)s?\s*$", re.IGNORECASE)
_BATCH_RE = re.compile(r"\b[SW]\d{2}\b")
_DATE_RE = re.compile(r"\d+\+?\s*(?:minute|hour|day|week|month)s?\s*ago"
                      r"|just posted|today|yesterday", re.IGNORECASE)
_CLOUDFLARE_MARKERS = ("cloudflare", "attention required",
                       "checking your browser", "cf-ray", "just a moment")
_CAPTCHA_MARKERS = ("recaptcha", "g-recaptcha", "captcha")


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(_TAG_RE.sub(" ", _html.unescape(str(text))).split())


def _posted_iso(raw) -> str:
    text = str(raw) if raw not in (None, "") else ""
    if _BARE_DURATION_RE.match(text):
        text = text.strip() + " ago"
    parsed = parse_posted_at(text or None)
    if parsed is None:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


class YCombinatorPlugin(JobSourcePlugin):
    """Y Combinator jobs HTML plugin (Tier E, global, priority 20)."""

    NAME = "ycombinator"
    VERSION = "1.0.0"
    TIER = "E"
    REGIONS: ClassVar[list[str]] = ["global"]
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
    def _job_from_record(self, record: dict) -> dict | None:
        """One embedded YC job JSON object -> canonical job dict."""
        if not isinstance(record, dict):
            return None
        title = str(record.get("title") or "").strip()
        company = str(record.get("companyName") or "").strip()
        href = str(record.get("url") or "").strip()
        if not title or not href:
            return None
        location = str(record.get("location") or "").strip()
        salary_range = str(record.get("salaryRange") or "")
        salary_min, salary_max, pay_period = parse_salary(salary_range)
        job_type = parse_job_type(
            str(record.get("type") or "").replace("_", "-").lower() or None)
        posted_raw = record.get("lastActive") or record.get("createdAt") or ""
        return {
            "source": self.NAME,
            "external_id": href.strip("/").strip(),
            "content_hash": content_hash(title, company, location, "", ""),
            "title": title,
            "company": company,
            "location": location,
            "remote": is_remote(title, location),
            "job_type": job_type,
            "industry": None,
            "salary_min": salary_min,
            "salary_max": salary_max,
            "pay_period": pay_period,
            "salary_currency": "USD" if (salary_min is not None and has_explicit_usd(salary_range)) else None,
            "description": "",
            "posted_at": _posted_iso(posted_raw),
            "url": "https://www.ycombinator.com" + href,
        }

    def _parse_cards(self, html: str) -> list[dict]:
        """Embedded job JSON first; legacy "•" link parse as fallback.

        The page HTML-escapes the JSON (``&quot;``), so it is
        unescaped before scanning for ``{"id":<int>,"title":...}``
        objects, each decoded with ``JSONDecoder.raw_decode``."""
        jobs: list[dict] = []
        seen: set[str] = set()
        text = _html.unescape(html or "")
        decoder = json.JSONDecoder()
        for match in _JOB_JSON_RE.finditer(text):
            try:
                record, _ = decoder.raw_decode(text[match.start():])
            except ValueError:
                continue
            job = self._job_from_record(record)
            if job is None or job["external_id"] in seen:
                continue
            seen.add(job["external_id"])
            jobs.append(job)
        if jobs:
            return jobs
        return self._parse_cards_legacy(html)

    def _parse_cards_legacy(self, html: str) -> list[dict]:
        """Regex over YC job links; each card's trailing text is split
        on "•" into company / batch / date / salary / location."""
        links = list(_LINK_RE.finditer(html or ""))
        jobs: list[dict] = []
        seen: set[str] = set()
        for i, match in enumerate(links):
            href, anchor_text = match.group(1), match.group(2)
            external_id = href.strip("/").strip()
            if not external_id or external_id in seen:
                continue
            seen.add(external_id)
            title = _strip_html(anchor_text)
            chunk = html[match.end():
                         links[i + 1].start() if i + 1 < len(links)
                         else match.end() + 4000]
            tail = _strip_html(chunk)
            company = location = posted_raw = salary_text = ""
            for part in [p.strip() for p in tail.split("•") if p.strip()]:
                if "$" in part and not salary_text:
                    salary_text = part
                elif _BATCH_RE.search(part):
                    continue  # batch (S24/W25) — no canonical field for it
                elif _DATE_RE.search(part) and not posted_raw:
                    posted_raw = _DATE_RE.search(part).group(0)
                elif not company:
                    company = part
                elif not location:
                    location = part
            salary_min, salary_max, pay_period = parse_salary(salary_text)
            if not title:
                continue
            jobs.append({
                "source": self.NAME,
                "external_id": external_id,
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
                "posted_at": _posted_iso(posted_raw),
                "url": "https://www.ycombinator.com" + href,
            })
        return jobs

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """YC jobs page -> canonical jobs.

        Returns [] without any HTTP request when disabled.
        On a block sets ``last_block_reason`` and returns [].
        """
        if not self.ENABLED:
            return []
        self.last_block_reason = None
        try:
            with self._client() as client:
                resp = client.get(_LIST_URL)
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
        words = [w for w in (query or "").lower().split() if len(w) > 2]
        return [j for j in jobs
                if (not company or company.lower() in j["company"].lower())
                and (not words or any(
                    word in (j["title"] + " " + j["company"]).lower()
                    for word in words))]

    def fetch_detail(self, listing: dict) -> dict | None:
        """No YC detail fetch in this round; cards carry no
        description. Returns None (the aggregator's shared detail
        fetcher handles the generic case)."""
        return None

    def health_check(self) -> dict:
        if not self.ENABLED:
            return {"ok": False, "reason": "disabled"}
        if self.last_block_reason:
            return {"ok": False, "reason": self.last_block_reason}
        return {"ok": True, "reason": "ok"}


PLUGIN = YCombinatorPlugin
