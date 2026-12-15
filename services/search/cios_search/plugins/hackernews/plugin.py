"""HackerNews "Who is hiring?" plugin — Tier C (public API).

1. GET https://hn.algolia.com/api/v1/search_by_date with the EXACT
   thread title as the query — ``Who is hiring? (Month Year)`` —
   tags=story, hitsPerPage=5, walking backwards month by month up
   to 5 months from the current month (old CIOS build exact, except
   hitsPerPage: the old build used 1 and took hits[0], but live on
   2026-11-30 hits[0] for November is the spin-off while the
   canonical thread is hits[2] — so the top 5 are scanned for the
   first canonical title for the queried month). The relevance-
   sorted ``/search`` endpoint returns only old threads, and a bare
   "Who is hiring?" date-sorted search surfaces newer spin-off
   threads first, so the exact title per month is the only reliable
   lookup.
2. GET https://hn.algolia.com/api/v1/items/{thread_id} — parse up to
   500 top-level comments. Headers are "Company | Title | Location",
   "Company @ Title" or dash-separated; a comment is kept only if it
   parses into at least company + title. The job URL is the first http
   link in the comment, else the HN item URL. Posted date is the
   thread's created_at. Capped at 50 jobs.

   Comment IDs: /api/v1/items/{id} returns ``id`` on child comments,
   NOT ``objectID`` — read ``c.get("id") or c.get("objectID")`` or
   the comment URL is empty (old agent's exact flag, 2026-12-01).

NOTE: HN is a comment-thread source, not a structured job board —
posting quality varies, formats are inconsistent, and some comments
are discussion rather than job posts. Scam scoring downstream still
applies, and no salary is ever inferred from a comment.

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

from cios_search.parsers import content_hash, is_remote, parse_posted_at
from cios_search.plugins.sdk.http import make_client

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
_ITEM_URL = "https://hn.algolia.com/api/v1/items/{thread_id}"
_HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "application/json"}
_TAG_RE = re.compile(r"<[^>]+>")
_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
# Exact canonical monthly thread: "Who is hiring? (November 2026)".
# Spin-offs append extra text inside the parens (or after it) and are
# not the monthly thread even when newer.
_CANONICAL_THREAD_RE = re.compile(
    r"who is hiring\?\s*\((?:january|february|march|april|may|june|july"
    r"|august|september|october|november|december) \d{4}\)\s*$", re.IGNORECASE)
_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")
_MAX_MONTHS_BACK = 5
_MAX_COMMENTS = 500
_MAX_JOBS = 50


def _month_labels(now: datetime | None = None) -> list[str]:
    """Exact thread titles to try, current month backwards up to
    5 months: "Who is hiring? (December 2026)", ... (old build)."""
    now = now or datetime.now(UTC)
    labels: list[str] = []
    year, month = now.year, now.month
    for _ in range(_MAX_MONTHS_BACK):
        labels.append(f"Who is hiring? ({_MONTHS[month - 1]} {year})")
        month -= 1
        if month == 0:
            month, year = 12, year - 1
    return labels
# First lines that are thread housekeeping / discussion, never a job post.
_SKIP_HEADER_RES = (
    re.compile(r"^\s*(please|note|reminder|edit|update|ps\.?|meta)\b", re.IGNORECASE),
    re.compile(r"who is hiring", re.IGNORECASE),
)


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _TAG_RE.sub(" ", _html.unescape(str(text)))
    return " ".join(cleaned.split())


def _posted_iso(raw) -> str:
    """Thread created_at: Algolia ISO string or epoch seconds."""
    if raw is None:
        return ""
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=UTC).isoformat()
    parsed = parse_posted_at(str(raw))
    if parsed is None:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _first_link(raw_html: str | None, fallback_url: str) -> str:
    if raw_html:
        match = _URL_RE.search(_html.unescape(str(raw_html)))
        if match:
            return match.group(0).rstrip(".,)")
    return fallback_url


_PARAGRAPH_BREAK_RE = re.compile(r"</?p\b[^>]*>|<br\s*/?>|\r?\n", re.IGNORECASE)
_NON_LOCATION_SEGMENT_RE = re.compile(
    r"^(?:https?://\S+|\S+@\S+\.\S+|"
    r"(?:full|part)[\s-]*time|contract|permanent|internship|visa(?:\s+sponsored)?|"
    r"[\$€£₹]?\s*\d[\d,.]*\s*[kKmM]?(?:\s*[-–—to]+\s*[\$€£₹]?\s*\d[\d,.]*\s*[kKmM]?)?"
    r"(?:\s*(?:/\s*(?:yr|year|hr|hour|mo|month)|per\s+year|LPA|USD|EUR|GBP|AUD|CAD|INR))?"
    r"(?:\s*\+?\s*equity)?)$",
    re.IGNORECASE,
)
_MAX_LOCATION_LEN = 120


def _first_paragraph(raw_html: str | None) -> str:
    """Header line of an HN comment: the first non-empty paragraph before
    any ``<p>``, ``</p>``, ``<br>``, or newline break (HN Algolia HTML
    uses bare ``<p>`` separators without closing tags)."""
    if not raw_html:
        return ""
    for segment in _PARAGRAPH_BREAK_RE.split(str(raw_html)):
        header = _strip_html(segment)
        if header:
            return header
    return ""


def _split_header(header: str) -> tuple[str, str, str] | None:
    """Split a comment header into (company, title, location).

    Tries, in order: ``Company | Title | Location``, ``Company @
    Title [| Location]``, and dash-separated ``Company - Title -
    Location``. Returns None when no company + title can be found."""
    header = " ".join(header.split()).strip()
    if not header or any(rx.search(header) for rx in _SKIP_HEADER_RES):
        return None
    parts: list[str] = []
    if "@" in header:
        # "Company @ Title | Location" — split on the first @, then
        # split the remainder on pipes. Checked before "|" so a
        # combined "@ ... | ..." header does not mis-split.
        company, rest = header.split("@", 1)
        parts = [company.strip()] + [p.strip() for p in rest.split("|")]
    elif "|" in header:
        parts = [p.strip() for p in header.split("|")]
    elif " - " in header or " \u2014 " in header or " \u2013 " in header:
        parts = [p.strip() for p in
                 re.split(r"\s+(?:-|\u2014|\u2013)\s+", header)]
    if len(parts) < 2:
        return None
    company, title = parts[0], parts[1]
    loc_parts = [
        p for p in parts[2:]
        if p and len(p) <= _MAX_LOCATION_LEN and not _NON_LOCATION_SEGMENT_RE.match(p)
    ]
    location = " | ".join(loc_parts)
    if len(location) > _MAX_LOCATION_LEN:
        trimmed = location[:_MAX_LOCATION_LEN]
        location = trimmed.rsplit(" ", 1)[0].rstrip(" |,-") if " " in trimmed else trimmed
    # A location-looking second segment ("Remote", "Berlin") after a
    # pipe is still a location, not a title — require a real title.
    if not company or not title or len(title) < 3:
        return None
    if len(company) > 120 or len(title) > 200:
        return None
    return company, title, location


class HackerNewsPlugin(JobSourcePlugin):
    """HackerNews "Who is hiring?" thread plugin (Tier C, global, 30)."""

    NAME = "hackernews"
    VERSION = "1.0.0"
    TIER = "C"
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY = 30
    ENABLED = True
    TIMEOUT_SECONDS = 20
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
    def parse_comment(self, comment: dict, thread_posted_at: str) -> dict | None:
        """One top-level thread comment -> canonical job dict, or None
        when it does not parse into at least company + title."""
        if not isinstance(comment, dict):
            return None
        # /api/v1/items/{id} returns "id" on child comments, NOT
        # "objectID" — read "id" first or the comment URL is empty.
        comment_id = comment.get("id") or comment.get("objectID")
        if comment_id is None:
            return None
        raw_text = comment.get("text") or ""
        plain = _strip_html(raw_text)
        if not plain:
            return None
        header = _first_paragraph(raw_text)
        parsed = _split_header(header)
        if parsed is None:
            return None
        company, title, location = parsed
        item_url = f"https://news.ycombinator.com/item?id={comment_id}"
        url = _first_link(raw_text, item_url)
        description = plain
        job = {
            "source": self.NAME,
            "external_id": f"hn-{comment_id}",
            "content_hash": content_hash(title, company, location,
                                         description, ""),
            "title": title,
            "company": company,
            "location": location,
            "remote": is_remote(title, location, description),
            "job_type": None,
            "industry": None,
            "salary_min": None,
            "salary_max": None,
            "pay_period": None,
            "salary_currency": None,
            "description": description,
            "posted_at": thread_posted_at,
            "url": url,
        }
        if len(description) >= 40:
            job["detail_fetched"] = True
        return job

    def _find_thread(self, client: httpx.Client,
                     now: datetime | None = None) -> dict | None:
        """Exact-title month search (old CIOS build, with one live-
        proven adjustment): query ``Who is hiring? (Month Year)``
        for the current month backwards up to 5 months, tags=story.
        The old build used hitsPerPage=1 and took hits[0], but live
        on 2026-11-30 hits[0] for November is the spin-off ("Who Is
        Hiring? (November 2026 – We Give a Shit Edition)", Nov 19)
        while the canonical thread ("Ask HN: Who is hiring?
        (November 2026)", Nov 2, id 50338728) is hits[2] — so the
        search takes hitsPerPage=5 and picks the first hit whose
        title is the canonical thread FOR THE QUERIED MONTH. A
        spin-off top hit does not count, so the search walks on to
        the previous month. Returns the thread hit dict or None."""
        for label in _month_labels(now):
            search = self._get_json(client, _SEARCH_URL, params={
                "query": label, "tags": "story", "hitsPerPage": 5})
            if not isinstance(search, dict):
                return None  # block/error — already recorded, stop
            month_year = label[len("Who is hiring? ("):-1]
            for hit in search.get("hits") or []:
                if not isinstance(hit, dict):
                    continue
                title = str(hit.get("title") or "")
                # The hit must be the canonical thread FOR THE
                # QUERIED MONTH. Algolia ranks by keyword, so when
                # the current month's thread is not posted yet (it
                # goes up on the 1st in US time), the top hit is an
                # older month's canonical thread or a spin-off —
                # taking it would return months-old comments that
                # the 30-day freshness gate drops entirely.
                if (_CANONICAL_THREAD_RE.search(title)
                        and month_year.lower() in title.lower()):
                    return hit
        return None

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """Find the latest "Who is hiring?" thread by exact-title
        month search and parse its comments into jobs (capped at
        50). The user query is not sent to Algolia — the thread is
        the same for every query; local filtering below applies the
        query words to title/company."""
        self.last_block_reason = None
        with self._client() as client:
            thread = self._find_thread(client)
            if thread is None:
                return []
            thread_id = thread.get("objectID") or thread.get("id")
            if thread_id is None:
                return []
            thread_posted_at = _posted_iso(
                thread.get("created_at_i") if thread.get("created_at_i") is not None
                else thread.get("created_at"))
            items = self._get_json(client, _ITEM_URL.format(thread_id=thread_id))
        if not isinstance(items, dict):
            return []
        words = [w for w in (query or "").lower().split() if len(w) > 2]
        jobs: list[dict] = []
        for comment in (items.get("children") or [])[:_MAX_COMMENTS]:
            job = self.parse_comment(comment, thread_posted_at)
            if job is None:
                continue
            if words:
                haystack = f"{job['title']} {job['company']}".lower()
                # Any-word, matching the aggregator's strict_filter
                # (SearchIntent.title_matches): "software developer"
                # must still match a "Software Engineer" posting.
                if not any(word in haystack for word in words):
                    continue
            if company and company.lower() not in job["company"].lower():
                continue
            jobs.append(job)
            if len(jobs) >= _MAX_JOBS:
                break
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """No detail endpoint exists for HN comments — the comment text
        IS the description. Return the listing unchanged when it
        carries a usable description, else None."""
        if not isinstance(listing, dict):
            return None
        if listing.get("detail_fetched") or len(listing.get("description") or "") >= 40:
            return listing
        return None

    def health_check(self) -> dict:  # type: ignore[override]
        """Lightweight liveness probe against the Algolia search API."""
        if not self.ENABLED:
            return {"ok": False, "reason": "disabled"}
        with self._client() as client:
            payload = self._get_json(client, _SEARCH_URL, params={
                "query": "Who is hiring?", "tags": "story", "hitsPerPage": 1})
        if payload is None:
            return {"ok": False, "reason": self.last_block_reason or "request_error"}
        return {"ok": True, "reason": "ok"}


PLUGIN = HackerNewsPlugin
