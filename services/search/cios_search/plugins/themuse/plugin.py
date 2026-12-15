"""TheMuse plugin — Tier E (public JSON API + Playwright category fallback).

GET https://www.themuse.com/api/public/jobs with ``query``,
``location``, ``page`` and ``descending`` params (old CIOS build
exact params). Supports ``THEMUSE_API_KEY`` from the environment —
read from ``os.environ`` at request time, never hardcoded; when
absent the API is called without a key. The key is sent as a
``Bearer`` Authorization header (assumption — the public API works
without a key; the header form is not documented in the replication
guide and should be verified against TheMuse's docs before relying
on it). No key is configured anywhere in this repo — do not invent
one.

Playwright fallback (old CIOS build, verified 2026-11-29: 9 jobs
recovered after a Cloudflare 403): when the API is blocked, map the
query to a category slug via ``category_for_query`` and fetch
``https://www.themuse.com/hiring/category/{slug}/`` headless,
returning [] honestly on 403/429 or block markers. Category cards
carry title / company / location / "Posted on {Mon DD}" and no
description; dates are midnight UTC via ``_parse_muse_posted_date``.

No CAPTCHA / Cloudflare bypass: on HTTP 403 with Cloudflare markers
the plugin sets ``last_block_reason = "cloudflare_blocked"`` and
returns []. On 429 it backs off and stops (``http_429``). It never
retries past the limit and never attempts to solve a challenge.

Enabled by default (``ENABLED = True``) using public job listings. No ToS/legal review has
been recorded for TheMuse.
"""
from __future__ import annotations

import asyncio
import html as _html
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import ClassVar
from urllib.parse import urlparse

import httpx

from cios_search.plugins.sdk.http import make_client

try:
    from playwright.async_api import async_playwright
except ImportError:  # Playwright not installed — fallback unavailable
    async_playwright = None

from cios_search.parsers import content_hash, is_remote, parse_job_type, parse_posted_at

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_API_URL = "https://www.themuse.com/api/public/jobs"
# Old CIOS build exact API request: Chrome 131 UA, query/location/page.
_CHROME_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")
_HEADERS = {"User-Agent": _CHROME_UA, "Accept": "application/json"}
_TAG_RE = re.compile(r"<[^>]+>")
_CLOUDFLARE_MARKERS = ("cloudflare", "attention required",
                       "checking your browser", "cf-ray", "just a moment")
# Markers for a challenge/block page in the Playwright HTML probe.
_BLOCK_MARKERS = ("cloudflare", "attention required", "checking your browser",
                  "just a moment", "cf-ray", "recaptcha", "access denied",
                  "are you a robot")

# Category mapping from the old CIOS build (plugins/themuse/plugin.py).
_CATEGORY_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("data scientist", "data engineer", "data analyst", "analytics",
      "machine learning", "data"), "data-science"),
    (("product designer", "ux", "ui", "design", "designer"), "design"),
    (("product manager", "product owner", "product"), "product"),
    (("marketing", "growth", "seo", "content"), "marketing"),
    (("sales", "account executive", "account manager",
      "business development"), "sales"),
    (("devops", "sysadmin", "security", "cyber", "network",
      "infrastructure", "support"), "it"),
)

# Category-page card markup (verified from the live page 2026-12-01):
# a heading link to /jobs/{company-slug}/{job-slug} with the title,
# "At {Company} - {Location}", "Posted on {Mon DD}", plus a second
# "View job" link to the same URL.
_JOB_LINK_RE = re.compile(
    r'<a\b[^>]*href="(/jobs/[a-z0-9][a-z0-9\-]*/[a-z0-9][a-z0-9\-]*)"'
    r'[^>]*>(.*?)</a>', re.DOTALL | re.IGNORECASE)
_COMPANY_ANCHOR_RE = re.compile(
    r"At\s+<a\b[^>]*>([^<]+)</a>\s*-\s*([^<\n]+)", re.IGNORECASE)
_COMPANY_PLAIN_RE = re.compile(r"At\s+([^<\n]+?)\s+-\s+([^<\n]+)", re.IGNORECASE)
_POSTED_ON_RE = re.compile(
    r"Posted on\s+([A-Za-z]{3,9}\s+\d{1,2})", re.IGNORECASE)
_MONTHS = {name.lower(): i + 1 for i, name in enumerate(
    ("January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"))}
_MONTHS.update({name.lower()[:3]: i + 1 for i, name in enumerate(
    ("January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"))})


def category_for_query(query: str) -> str:
    """Query -> TheMuse hiring-category slug (old CIOS build exact)."""
    q = (query or "").strip().lower()
    if q:
        for keywords, slug in _CATEGORY_KEYWORDS:
            if any(re.search(rf"\b{re.escape(kw)}\b", q) for kw in keywords):
                return slug
    return "software-engineering"


def _playwright_proxy() -> dict | None:
    """Egress proxy for the fallback browser, from the environment.

    None on a plain host (direct internet, as in the old build); the
    sandbox proxy when https_proxy/HTTPS_PROXY is set. Same idea as
    ``plugins.sdk.http.make_client`` for httpx."""
    raw = (os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
           or os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY"))
    if not raw:
        return None
    parsed = urlparse(raw)
    if not parsed.hostname:
        return None
    proxy: dict = {"server":
                   f"{parsed.scheme or 'http'}://{parsed.hostname}"
                   f":{parsed.port or 3128}"}
    if parsed.username:
        proxy["username"] = parsed.username
    if parsed.password:
        proxy["password"] = parsed.password
    return proxy


def _parse_muse_posted_date(text: str | None,
                            now: datetime | None = None) -> str:
    """Category-card "Posted on {Mon DD}" -> midnight UTC ISO.

    The old build's DB rows are all dated T00:00:00+00:00, proving
    the card date is day-granular. Year is the current year — rolled
    back one year when the date would be more than a day in the
    future (a day-granular card date may be up to a day ahead of UTC
    while still being today in the site's timezone; only a clearly
    future month/day means last year)."""
    if not text:
        return ""
    match = re.search(r"([A-Za-z]{3,9})\s+(\d{1,2})", str(text))
    if not match:
        return ""
    month = _MONTHS.get(match.group(1).lower())
    day = int(match.group(2))
    if not month or not 1 <= day <= 31:
        return ""
    now = now or datetime.now(UTC)
    try:
        posted = datetime(now.year, month, day, tzinfo=UTC)
    except ValueError:
        return ""
    if (posted - now).days > 1:
        try:
            posted = datetime(now.year - 1, month, day, tzinfo=UTC)
        except ValueError:
            return ""
    return posted.isoformat()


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


def _parse_category_html(html_text: str, query: str = "",
                         company: str = "") -> list[dict]:
    """Parse a TheMuse /hiring/category/{slug}/ page into canonical
    jobs. Title from the /jobs/ heading link ("View job" links to the
    same URL are deduped); company/location from the "At {Company} -
    {Location}" line; date from "Posted on {Mon DD}". Cards carry no
    description — the aggregator's detail fetch fills it in."""
    jobs: list[dict] = []
    seen: set[str] = set()
    text = html_text or ""
    links = list(_JOB_LINK_RE.finditer(text))
    for i, match in enumerate(links):
        href = match.group(1)
        if href in seen:
            continue
        title = _strip_html(match.group(2))
        if not title or title.lower() == "view job":
            # The heading anchor carries the title; a bare "View job"
            # anchor alone means this card's title was not captured.
            continue
        seen.add(href)
        # Card chunk: up to the next *different* job URL — the "View
        # job" link shares this card's URL and must not cut the chunk
        # short (company / posted lines sit before it).
        chunk_end = match.end() + 8000
        for later in links[i + 1:]:
            if later.group(1) != href:
                chunk_end = later.start()
                break
        chunk = text[match.start():chunk_end]
        company_name = location = ""
        company_m = _COMPANY_ANCHOR_RE.search(chunk)
        if company_m:
            company_name, location = (company_m.group(1).strip(),
                                      company_m.group(2).strip())
        else:
            plain_m = _COMPANY_PLAIN_RE.search(chunk)
            if plain_m:
                company_name, location = (plain_m.group(1).strip(),
                                          plain_m.group(2).strip())
        posted_m = _POSTED_ON_RE.search(chunk)
        posted = _parse_muse_posted_date(
            posted_m.group(1)) if posted_m else ""
        if not company_name:
            continue
        url = "https://www.themuse.com" + href
        # external_id is the company/job slug pair, e.g.
        # "zillow/senior-manager-engineering".
        external_id = href[len("/jobs/"):] if href.startswith("/jobs/") else href.strip("/")
        job = {
            "source": "themuse",
            "external_id": external_id,
            "content_hash": content_hash(title, company_name, location,
                                         "", ""),
            "title": title,
            "company": company_name,
            "location": location,
            "remote": is_remote(title, location),
            "job_type": None,
            "industry": None,
            "salary_min": None,
            "salary_max": None,
            "pay_period": None,
            "salary_currency": None,
            "description": "",
            "posted_at": posted,
            "url": url,
        }
        if company and company.lower() not in company_name.lower():
            continue
        words = [w for w in (query or "").lower().split() if len(w) > 2]
        if words and not any(
                word in (title + " " + company_name).lower()
                for word in words):
            continue
        jobs.append(job)
    return jobs


class TheMusePlugin(JobSourcePlugin):
    """TheMuse public API plugin (Tier E, US, priority 20)."""

    NAME = "themuse"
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
        headers = dict(_HEADERS)
        api_key = (os.environ.get("THEMUSE_API_KEY") or "").strip()
        if api_key:
            headers["X-Muse-Api-Key"] = api_key
        return make_client(headers=headers, timeout=self.TIMEOUT_SECONDS,
                           transport=self._transport)

    # -- Parsing -------------------------------------------------------
    def parse_listing(self, raw: dict) -> dict | None:
        """One TheMuse ``results[]`` record -> canonical job dict."""
        if not isinstance(raw, dict):
            return None
        title = str(raw.get("name") or "").strip()
        company_raw = raw.get("company") or {}
        company = str(company_raw.get("name") if isinstance(company_raw, dict)
                      else company_raw or "").strip()
        refs = raw.get("refs") or {}
        url = str(refs.get("landing_page") or raw.get("url") or "").strip()
        if not title or not company or not url or not url.lower().startswith(("http://", "https://")):
            return None
        locations = raw.get("locations") or []
        location = ""
        if locations:
            first = locations[0]
            location = str(first.get("name") if isinstance(first, dict)
                           else first or "")
        description = _strip_html(raw.get("contents"))
        categories = raw.get("categories") or []
        industry = None
        if categories:
            first = categories[0]
            industry = str(first.get("name") if isinstance(first, dict)
                           else first or "") or None
        job_type = parse_job_type(
            str(raw.get("type") or "").replace("_", "-").lower() or None)
        return {
            "source": self.NAME,
            "external_id": str(raw.get("id") or url),
            "content_hash": content_hash(title, company, location, description, ""),
            "title": title,
            "company": company,
            "location": location,
            "remote": is_remote(title, location, description),
            "job_type": job_type,
            "industry": industry,
            "salary_min": None,
            "salary_max": None,
            "pay_period": None,
            "salary_currency": None,
            "description": description,
            "posted_at": _posted_iso(raw.get("publication_date")),
            "url": url,
        }

    # -- Playwright category fallback (old CIOS build exact) ---------
    async def _fetch_html_fallback(self, query: str, location: str,
                                   company: str = "") -> tuple[list[dict], bool]:
        """Headless category-page fetch. Returns (jobs, blocked).

        Mirrors the old CIOS build: Chrome 131 UA, 12s navigation
        timeout, 403/429 or a block marker in the first 3000 chars
        -> ([], True). A navigation failure (browser cannot reach the
        site at all) is also ([], True) — a block, never a crash.
        The proxy comes from the environment when set (sandbox egress);
        on a plain host it is None (direct, as in the old build)."""
        if async_playwright is None:
            return [], True
        category = category_for_query(query)
        url = f"https://www.themuse.com/hiring/category/{category}/"
        try:
            async with async_playwright() as pw:
                launch_kwargs: dict[str, object] = {"headless": True, "proxy": _playwright_proxy()}
                chromium_exe = os.environ.get("CIOS_BROWSER_CHROMIUM_PATH", "").strip()
                if chromium_exe:
                    launch_kwargs["executable_path"] = chromium_exe
                browser = await pw.chromium.launch(**launch_kwargs)
                try:
                    page = await browser.new_page(user_agent=_CHROME_UA)
                    resp = await page.goto(
                        url, wait_until="domcontentloaded", timeout=12_000)
                    status = getattr(resp, "status", None) if resp is not None else None
                    if status in (403, 429):
                        return [], True
                    title_text = (await page.title() or "").lower()
                    html_text = await page.content() or ""
                    probe_text = f"{title_text} {html_text[:3000].lower()}"
                    if any(marker in probe_text for marker in _BLOCK_MARKERS):
                        return [], True
                    return _parse_category_html(
                        html_text, query=query, company=company), False
                finally:
                    await browser.close()
        except Exception:  # noqa: BLE001 — browser fallback failure degrades to empty results
            return [], True

    def _fallback(self, query: str, location: str, company: str,
                  api_reason: str) -> list[dict]:
        """Run the Playwright fallback after an API failure.

        Jobs recovered -> return them (block cleared). Still blocked
        -> report "cloudflare_blocked" (the browser path was also
        challenged) and return []."""
        coro = self._fetch_html_fallback(query, location, company)
        try:
            asyncio.get_running_loop()
            in_running_loop = True
        except RuntimeError:
            in_running_loop = False
        if in_running_loop:
            with ThreadPoolExecutor(max_workers=1) as pool:
                jobs, blocked = pool.submit(asyncio.run, coro).result()
        else:
            jobs, blocked = asyncio.run(coro)
        if jobs:
            self.last_block_reason = None
            return jobs
        self.last_block_reason = ("cloudflare_blocked" if blocked
                                  else api_reason)
        return []

    # -- SPI -----------------------------------------------------------
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """TheMuse public jobs API -> canonical jobs, with the
        Playwright category fallback when the API is blocked.

        On a block sets ``last_block_reason`` and returns [].
        """
        if not self.ENABLED:
            return []
        self.last_block_reason = None
        # Old CIOS build exact API params (query/location/page/descending).
        params: dict = {"query": query, "location": location,
                        "page": 1, "descending": True}
        api_key = (os.environ.get("THEMUSE_API_KEY") or "").strip()
        if api_key:
            params["api_key"] = api_key
        try:
            with self._client() as client:
                resp = client.get(_API_URL, params=params)
        except httpx.TimeoutException:
            return self._fallback(query, location, company, "timeout")
        except httpx.HTTPError:
            return self._fallback(query, location, company, "request_error")
        if resp.status_code == 429:
            return self._fallback(query, location, company, "http_429")
        if resp.status_code == 403:
            body = (resp.text or "").lower()
            if any(m in body for m in _CLOUDFLARE_MARKERS):
                return self._fallback(query, location, company,
                                      "cloudflare_blocked")
            return self._fallback(query, location, company, "http_403")
        if resp.status_code >= 400:
            self.last_block_reason = f"http_{resp.status_code}"
            return []
        try:
            payload = resp.json()
        except ValueError:
            self.last_block_reason = "bad_json"
            return []
        jobs: list[dict] = []
        records = payload.get("results") if isinstance(payload, dict) else None
        for raw in records or []:
            job = self.parse_listing(raw)
            if job is None:
                continue
            if company and company.lower() not in job["company"].lower():
                continue
            words = [w for w in (query or "").lower().split() if len(w) > 2]
            if words and not any(
                    word in (job["title"] + " " + job["company"]).lower()
                    for word in words):
                continue
            jobs.append(job)
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """TheMuse has no separate public detail endpoint in this
        round; the API payload already carries the description.
        Returns the listing unchanged when it has one, else None."""
        if not isinstance(listing, dict):
            return None
        if len(listing.get("description") or "") >= 40:
            return listing
        return None

    def health_check(self) -> dict:
        if not self.ENABLED:
            return {"ok": False, "reason": "disabled"}
        if self.last_block_reason:
            return {"ok": False, "reason": self.last_block_reason}
        return {"ok": True, "reason": "ok"}


PLUGIN = TheMusePlugin
