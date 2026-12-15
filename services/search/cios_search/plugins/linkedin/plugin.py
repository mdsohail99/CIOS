"""LinkedIn plugin — Tier D (guest endpoints only, zero login).

ENABLED AT THE OWNER'S EXPLICIT DECISION ON 2026-11-30. The owner
explicitly accepted the ToS risk for guest-only collection. This
plugin is enabled on that basis alone: guest-only, no login, no user
account, no session cookies, no CAPTCHA/Cloudflare bypass. It sits
behind its own enable flag — flipping ``ENABLED`` to ``False`` (or
disabling it in the registry/config) switches it off instantly.

Endpoints (public guest HTML fragments, no authentication):
- Search: ``GET https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search``
- Detail: ``GET https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}``

Endpoint/parameter knowledge, recorded here as documentation (from
the CIOS replication guide, section 4):
- Pagination step is 10 (``_PAGE_SIZE = 10``), NOT 25; max 8 pages.
- Empty location only serves the server's default market (US), so an
  empty location triggers a global ``geoId`` sweep over 6 curated
  markets (US 103644278, AU 101452733, UK 101165590, CA 101174742,
  IN 102713980, SG 102454443), market by market.
- Anti-429: a single-flight lock serialises title/page requests,
  0.75s pause between requests, 429 retry up to 3 attempts (1.0s
  then 2.5s backoff), 25s search time budget that degrades
  gracefully (returns the pages gathered so far).
- Query params: ``sortBy="R"``, ``f_TPR="r2592000"`` (last 30 days),
  ``f_WT="2"`` when the location is remote/anywhere/work from
  home/wfh, ``geoId`` when sweeping a market.

NEVER bypass a CAPTCHA or Cloudflare challenge: on 403/429/block the
plugin sets ``last_block_reason`` and returns what was gathered; it
stops, does not retry around the block, and does not escalate. If
LinkedIn blocks, the circuit breaker disables the plugin and it
reports blocked.

``fetch_detail`` trap: downstream pipelines may overwrite a listing's
id with an internal DB UUID before calling ``fetch_detail``. Calling
``jobPosting/{uuid}`` would 404, so the real 8+ digit LinkedIn
posting id is ALWAYS extracted from ``listing["url"]`` first
(``/jobs/view/(?:[^/?#]*?-)?(\\d{8,})``) and only falls back to the
listing id with the ``"linkedin-"`` prefix stripped. An internal UUID
is NEVER used as the posting id.
"""
from __future__ import annotations

import html as _html
import logging
import random
import re
import threading
import time
from datetime import UTC
from typing import ClassVar

import httpx

from cios_search.job_fields import detect_salary
from cios_search.parsers import content_hash, is_remote, parse_posted_at
from cios_search.plugins.sdk.http import make_client
from cios_search.plugins.sdk.industry_titles import expand_titles

log = logging.getLogger(__name__)

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
_DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/120.0.0.0 Safari/537.36"),
    "Accept": "text/html",
    "Accept-Language": "en-US,en;q=0.5",
}
_TAG_RE = re.compile(r"<[^>]+>")
_URN_RE = re.compile(r"urn:li:jobPosting:(\d+)")
_URL_ID_RE = re.compile(r"/jobs/view/(?:[^/?#]*?-)?(\d{8,})")
# Description patterns, in order (see module docstring / guide §4.2.6).
_DESCRIPTION_PATTERNS = (
    re.compile(r'class="[^"]*show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'class="[^"]*description__text[^"]*"[^>]*>(.*?)</div>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'<div[^>]*class="[^"]*description[^"]*"[^>]*>(.*?)</div>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'<section[^>]*class="[^"]*description[^"]*"[^>]*>(.*?)</section>',
               re.DOTALL | re.IGNORECASE),
)
_REMOTE_LOCATIONS = {"remote", "anywhere", "work from home", "wfh"}
_SENIORITY_ALTS = {
    "junior": ["Graduate"],
    "graduate": ["Junior"],
    "entry-level": ["Graduate"],
    "entry": ["Graduate"],
    "senior": ["Lead"],
    "lead": ["Senior"],
    "principal": ["Staff"],
    "staff": ["Principal"],
}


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


def _extract(pattern: re.Pattern, chunk: str, group: int = 1) -> str:
    match = pattern.search(chunk)
    return _strip_html(match.group(group)) if match else ""


class LinkedInPlugin(JobSourcePlugin):
    """LinkedIn guest-search plugin (Tier D, global, priority 10).

    Enabled at the owner's explicit decision on 2026-11-30, accepting
    the ToS risk. Guest endpoints only; no login, no browser.
    """

    NAME = "linkedin"
    VERSION = "1.0.0"
    TIER = "D"
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY = 10
    ENABLED = True
    TIMEOUT_SECONDS = 30
    RATE_LIMIT_SECONDS = 0.75

    _PAGE_SIZE = 10
    _MAX_PAGES = 8
    _PAGE_DELAY_SECONDS = 0.75
    _SEARCH_TIME_BUDGET_SECONDS = 25.0
    _GLOBAL_GEO_IDS: ClassVar[dict[str, int]] = {
        "US": 103644278,
        "AU": 101452733,
        "UK": 101165590,
        "CA": 101174742,
        "IN": 102713980,
        "SG": 102454443,
    }

    def __init__(self, transport: httpx.BaseTransport | None = None,
                 sleep=None) -> None:
        super().__init__()
        self._transport = transport
        self._sleep = sleep if sleep is not None else time.sleep
        self._lock = threading.Lock()
        self.last_block_reason: str | None = None

    # -- HTTP plumbing -------------------------------------------------
    def _client(self) -> httpx.Client:
        return make_client(headers=_HEADERS,
                           timeout=self.TIMEOUT_SECONDS,
                           transport=self._transport)

    def _get(self, url: str, params: dict) -> httpx.Response | None:
        """Single-flight GET with the 429 retry loop (up to 3 attempts:
        1.0s then 2.5s backoff). Returns None on a block/error and sets
        ``last_block_reason``; never raises, never bypasses a block."""
        with self._lock:
            attempts = 0
            while True:
                attempts += 1
                try:
                    with self._client() as client:
                        resp = client.get(url, params=params)
                except httpx.TimeoutException:
                    self.last_block_reason = "timeout"
                    return None
                except httpx.HTTPError:
                    self.last_block_reason = "request_error"
                    return None
                if resp.status_code == 429 and attempts < 3:
                    self._sleep(1.0 if attempts == 1 else 2.5)
                    continue
                if resp.status_code == 429:
                    self.last_block_reason = "http_429"
                    return None
                if resp.status_code == 403:
                    body = (resp.text or "").lower()
                    if any(m in body for m in ("cloudflare", "attention required",
                                               "checking your browser")):
                        self.last_block_reason = "cloudflare_blocked"
                    elif "captcha" in body:
                        self.last_block_reason = "recaptcha_required"
                    else:
                        self.last_block_reason = "http_403"
                    return None
                if resp.status_code >= 400:
                    self.last_block_reason = f"http_{resp.status_code}"
                    return None
                return resp

    # -- Parsing -------------------------------------------------------
    def _parse_search_page(self, html: str, *, remote_tagged: bool = False) -> list[dict]:
        """Guest search-page cards -> canonical jobs.

        Cards are chunked on each ``urn:li:jobPosting:<id>``; within a
        chunk the title (``h3.base-search-card__title``), company
        (``h4.base-search-card__subtitle``), location
        (``span.job-search-card__location``), URL
        (``a.base-card__full-link``) and ``<time datetime>`` are read.
        """
        urns = list(_URN_RE.finditer(html or ""))
        jobs: list[dict] = []
        for i, match in enumerate(urns):
            chunk = html[match.start():
                         urns[i + 1].start() if i + 1 < len(urns)
                         else match.start() + 8000]
            job_id = match.group(1)
            title = _extract(re.compile(
                r'<h3[^>]*class="[^"]*base-search-card__title[^"]*"[^>]*>(.*?)</h3>',
                re.DOTALL | re.IGNORECASE), chunk)
            company = _extract(re.compile(
                r'<h4[^>]*class="[^"]*base-search-card__subtitle[^"]*"[^>]*>(.*?)</h4>',
                re.DOTALL | re.IGNORECASE), chunk)
            location = _extract(re.compile(
                r'<span[^>]*class="[^"]*job-search-card__location[^"]*"[^>]*>(.*?)</span>',
                re.DOTALL | re.IGNORECASE), chunk)
            url_m = re.search(
                r'<a[^>]*class="[^"]*base-card__full-link[^"]*"[^>]*href="([^"]+)"',
                chunk, re.IGNORECASE)
            if not url_m:
                url_m = re.search(r'href="([^"]*/jobs/view/[^"]+)"', chunk, re.IGNORECASE)
            url = _html.unescape(url_m.group(1)).strip() if url_m else ""
            if url.startswith("/"):
                url = "https://www.linkedin.com" + url
            if not url:
                url = f"https://www.linkedin.com/jobs/view/{job_id}/"
            time_m = re.search(r'<time[^>]*datetime="([^"]+)"', chunk, re.IGNORECASE)
            posted = _posted_iso(time_m.group(1)) if time_m else ""
            if not title:
                continue
            jobs.append({
                "source": self.NAME,
                "external_id": job_id,
                "content_hash": content_hash(title, company, location, "", ""),
                "title": title,
                "company": company,
                "location": location,
                "remote": remote_tagged or is_remote(title, location),
                "job_type": None,
                "industry": None,
                "salary_min": None,
                "salary_max": None,
                "pay_period": None,
                "salary_currency": None,
                "description": "",
                "posted_at": posted,
                "url": url,
            })
        return jobs

    def _parse_detail(self, html: str) -> str:
        """Job description via the 4 ordered regex patterns, HTML
        stripped, entities unescaped, capped at 5,000 chars."""
        for pattern in _DESCRIPTION_PATTERNS:
            match = pattern.search(html or "")
            if match:
                text = _strip_html(match.group(1))
                if text:
                    return text[:5000]
        return ""

    # -- Search core ---------------------------------------------------
    def _search_params(self, keywords: str, location: str,
                       start: int, geo_id: int | None) -> dict:
        params: dict = {"keywords": keywords, "start": start, "sortBy": "R",
                        "f_TPR": "r2592000"}
        if geo_id is not None:
            params["geoId"] = geo_id
            params["location"] = ""
        elif location:
            params["location"] = location
        if (location or "").strip().lower() in _REMOTE_LOCATIONS:
            params["f_WT"] = "2"
        return params

    def _fetch_pages(self, keywords: str, location: str,
                     geo_id: int | None, seen_ids: set,
                     deadline: float, *, max_pages: int | None = None) -> list[dict]:
        """Paginate one (title, market) stream: step 10, max 8 pages,
        stop early when a page yields 0 new ids, stop on block or when
        the 25s search budget is spent. Returns gathered jobs."""
        gathered: list[dict] = []
        first_request = True
        page_limit = max(1, min(max_pages, self._MAX_PAGES)) if max_pages is not None else self._MAX_PAGES
        for page in range(page_limit):
            if time.monotonic() > deadline:
                break
            if not first_request:
                jitter = random.uniform(0.0, 0.25) if self._PAGE_DELAY_SECONDS > 0 else 0.0
                self._sleep(self._PAGE_DELAY_SECONDS + jitter)
            first_request = False
            params = self._search_params(
                keywords, location, page * self._PAGE_SIZE, geo_id)
            resp = self._get(_SEARCH_URL, params)
            if resp is None:
                break  # blocked — last_block_reason is set; stop, don't retry
            new_jobs = [
                j for j in self._parse_search_page(
                    resp.text, remote_tagged=(params.get("f_WT") == "2")
                )
                if j["external_id"] not in seen_ids
            ]
            if not new_jobs:
                break  # 0 new ids on this page -> stop early
            for job in new_jobs:
                seen_ids.add(job["external_id"])
            gathered.extend(new_jobs)
        return gathered

    def _search_titles(self, query: str, location: str, company: str,
                       geo_id: int | None, deadline: float,
                       *, max_pages: int | None = None) -> list[dict]:
        """Run each expanded title through pagination, sharing one
        ``seen_ids`` set so a job found under two titles is kept once."""
        seen_ids: set[str] = set()
        gathered: list[dict] = []
        keywords_base = query.strip()
        titles = expand_titles(keywords_base) if keywords_base else [""]
        if max_pages == 1:
            titles = titles[:1]
        for title in titles:
            if time.monotonic() > deadline:
                break
            keywords = (f"{title} {company}".strip() if company else title)
            gathered.extend(self._fetch_pages(
                keywords, location, geo_id, seen_ids, deadline,
                max_pages=max_pages))
            if self.last_block_reason:
                break
        return gathered

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """Guest search. Empty location -> global geoId sweep (see
        ``discover_jobs_global_sweep``); otherwise a paginated search
        in that location. Returns gathered jobs on a block, never raises
        for one. Disabled instantly by flipping ``ENABLED`` to False."""
        if not self.ENABLED:
            return []
        self.last_block_reason = None
        max_pages = kwargs.get("max_pages")
        if max_pages is not None:
            budget = min(self._SEARCH_TIME_BUDGET_SECONDS, 10.0)
            deadline = time.monotonic() + budget
            loc = (location or "").strip()
            geo_id = None if loc else self._GLOBAL_GEO_IDS["US"]
            return self._search_titles(query, loc, company, geo_id, deadline, max_pages=max_pages)
        if not (location or "").strip():
            return self.discover_jobs_global_sweep(query, company=company)
        deadline = time.monotonic() + self._SEARCH_TIME_BUDGET_SECONDS
        return self._search_titles(query, location, company, None, deadline)

    def discover_jobs_global_sweep(self, query: str,
                                   company: str = "") -> list[dict]:
        """Flat-list form of the global sweep (consumes the streaming
        generator below)."""
        return [job for _market, _geo_id, jobs
                in self.stream_global_sweep(query, company=company)
                for job in jobs]

    def stream_global_sweep(self, query: str, company: str = ""):
        """Detached streaming sweep: yields ``(market, geo_id, jobs)``
        per market (US, AU, UK, CA, IN, SG), one market at a time, so
        the aggregator can stream each market's chunk through the
        pipeline without the global timeout cutting off later markets.
        A per-market failure skips that market, not the whole run.
        A block (403/429/CAPTCHA/Cloudflare) is source-wide: it ends
        the sweep after yielding that market's gathered jobs. A
        transient per-market failure (e.g. HTTP 500, timeout) skips
        the market without yielding it, is remembered as
        ``last_block_reason`` at the end of the sweep, and the sweep
        continues with the next market."""
        if not self.ENABLED:
            return
        deadline = time.monotonic() + self._SEARCH_TIME_BUDGET_SECONDS
        last_transient_reason: str | None = None
        for market, geo_id in self._GLOBAL_GEO_IDS.items():
            if time.monotonic() > deadline:
                break
            self.last_block_reason = None
            try:
                jobs = self._search_titles(query, "", company, geo_id, deadline)
            except Exception as exc:  # noqa: BLE001 — per-market failure skips that market
                log.debug("linkedin.market_sweep_failed market=%s error=%s",
                          market, type(exc).__name__)
                continue
            reason = self.last_block_reason
            if reason in ("http_403", "http_429", "cloudflare_blocked",
                          "recaptcha_required"):
                yield market, geo_id, jobs
                break  # source-wide block — stop the sweep
            if reason:
                # Transient per-market failure: skip the market, keep sweeping.
                last_transient_reason = reason
                continue
            yield market, geo_id, jobs
        if self.last_block_reason is None:
            self.last_block_reason = last_transient_reason

    def fetch_detail(self, listing: dict) -> dict | None:
        """Fetch the full description for one listing via the guest
        detail endpoint. The real 8+ digit posting id is extracted
        from ``listing["url"]`` first; only if the URL carries no id
        does it fall back to the listing id with ``"linkedin-"``
        stripped. An internal DB UUID is NEVER used as the posting id.
        Returns ``{**listing, "description": ...}`` or None."""
        if not self.ENABLED or not isinstance(listing, dict):
            return None
        job_id: str | None = None
        url = str(listing.get("url") or "")
        url_m = _URL_ID_RE.search(url)
        if url_m:
            job_id = url_m.group(1)
        if not job_id:
            raw_id = str(listing.get("id") or listing.get("external_id") or "")
            candidate = raw_id.removeprefix("linkedin-")
            if re.fullmatch(r"\d{8,}", candidate):
                job_id = candidate
        if not job_id:
            return None
        self.last_block_reason = None
        resp = self._get(_DETAIL_URL.format(job_id=job_id), {})
        if resp is None:
            return None
        description = self._parse_detail(resp.text)
        result = {
            **listing,
            "external_id": job_id,
            "description": description,
            "url": url or f"https://www.linkedin.com/jobs/view/{job_id}/",
        }
        if result.get("salary_min") is None and result.get("salary_max") is None and description:
            s_min, s_max = detect_salary(str(result.get("title") or ""), description)
            if s_min is not None:
                result["salary_min"] = s_min
            if s_max is not None:
                result["salary_max"] = s_max
        return result

    def health_check(self) -> dict:
        if not self.ENABLED:
            return {"ok": False, "reason": "disabled"}
        if self.last_block_reason:
            return {"ok": False, "reason": self.last_block_reason}
        return {"ok": True, "reason": "ok"}


PLUGIN = LinkedInPlugin
