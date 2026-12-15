"""Direct company portal plugin (Tier B) — official JSON APIs + ATS auto-discovery.

Company-scoped only: returns [] when ``company == ""``.

Supported paths (strictly anonymous HTTP, SSRF-guarded, zero CAPTCHA bypass):
1. Static adapter lookup via ``adapters.py`` / ``adapters.yaml``:
   - Amazon (and aliases such as AWS / Amazon Web Services) ->
     ``GET https://www.amazon.jobs/en/search.json`` (paged, max 500 results;
     sends ``Accept-Encoding: gzip, deflate`` with single ``identity`` retry
     on ``httpx.DecodingError``).
   - Workday CXS tenants (e.g. Nvidia, Stryker, or explicit ``workday=`` dict)
     -> ``POST https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs``
     with ``Origin`` / ``Referer`` headers (paged, max 100 results).
2. Cached, SSRF-guarded career-page auto-discovery via ``portal_discovery.py``:
   - Probes candidate official careers URLs within a <=5s budget, detects
     embedded Greenhouse / Lever / Ashby / SmartRecruiters / Workday portals,
     and delegates to the discovered ATS or Workday endpoint.
   - JS-only portals (``strategy == "agentic"``) use the read-only,
     SSRF-guarded headless browser reader (``browser.py``) with bounded timeout
     (<=20s), fail-closed handling on login/CAPTCHA/Cloudflare challenges, and
     graceful degradation when Playwright is unavailable or disabled via
     ``CIOS_DIRECT_BROWSER_ENABLED=0``.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import httpx

from .._common import (
    MIN_SUMMARY_CHARS,
    BasePlugin,
    make_job,
    normalise_job_type,
    normalize_posted_at,
    software_industry,
    strip_html,
)
from .adapters import get_adapter
from .browser import fetch_agentic_portal_jobs
from .portal_discovery import discover_company_portal, reject_private_or_invalid

AMAZON_SEARCH_URL = "https://www.amazon.jobs/en/search.json"
_AMAZON_PAGE_SIZE = 100
_AMAZON_MAX_RESULTS = 500
_AMAZON_HEADERS = {"Accept-Encoding": "gzip, deflate"}

_WORKDAY_PAGE_SIZE = 20
_WORKDAY_MAX_RESULTS = 100
_WORKDAY_MAX_RETRIES = 2
_WORKDAY_HOST_RE = re.compile(r"^wd[\w-]*$", re.IGNORECASE)

_WORKDAY_CXS_RE = re.compile(
    r"^https://([\w-]+)\.(wd[\w-]*)\.myworkdayjobs\.com/wday/cxs/([\w-]+)/([^/?#]+)/jobs",
    re.IGNORECASE,
)
_WORKDAY_PORTAL_RE = re.compile(
    r"^https://([\w-]+)\.(wd[\w-]*)\.myworkdayjobs\.com/(?:[a-z]{2}-[a-zA-Z]{2}/)?([^/?#]+)",
    re.IGNORECASE,
)


def parse_workday_url(url: str) -> dict[str, str] | None:
    """Derive ``{"tenant", "site", "host"}`` from a Workday careers or CXS URL."""
    if not isinstance(url, str) or not url or reject_private_or_invalid(url):
        return None
    m_cxs = _WORKDAY_CXS_RE.match(url)
    if m_cxs:
        return {
            "host": m_cxs.group(2).lower(),
            "tenant": m_cxs.group(3),
            "site": m_cxs.group(4),
        }
    m_portal = _WORKDAY_PORTAL_RE.match(url)
    if m_portal:
        return {
            "tenant": m_portal.group(1),
            "host": m_portal.group(2).lower(),
            "site": m_portal.group(3),
        }
    return None


def parse_amazon_job(raw: dict, query: str = "") -> dict:
    """Parse one amazon.jobs search.json record -> canonical job dict."""
    title = str(raw.get("job_title") or raw.get("title") or "")
    path = str(raw.get("job_path") or raw.get("url") or "")
    if path.startswith("/"):
        url = "https://www.amazon.jobs" + path
    elif path.startswith("http"):
        url = path
    else:
        url = ""
    external_id = str(
        raw.get("id_icims") or raw.get("id") or raw.get("job_id") or url
    )
    location = str(raw.get("normalized_location") or raw.get("location") or "")
    description = strip_html(
        raw.get("description_short") or raw.get("description") or ""
    )
    return make_job(
        source="direct",
        external_id=external_id,
        title=title,
        company=str(raw.get("company_name") or "Amazon"),
        location=location,
        description=description,
        url=url,
        posted_at=normalize_posted_at(
            raw.get("posted_date") or raw.get("postedDate")
        ),
        industry=software_industry(title, query),
    )


def parse_workday_posting(raw: dict, company: str = "", tenant: str = "",
                          site: str = "", host: str = "wd1") -> dict:
    """Parse one Workday CXS jobPosting record -> canonical job dict."""
    title = str(raw.get("title") or "")
    external_path = str(raw.get("externalPath") or "")
    base = f"https://{tenant}.{host}.myworkdayjobs.com"
    if external_path.startswith("/"):
        # Workday externalPath is relative to the site segment; omitting it 404s.
        if site and external_path != f"/{site}" and not external_path.startswith(f"/{site}/"):
            url = f"{base}/{site}{external_path}"
        else:
            url = base + external_path
    elif external_path.startswith("http"):
        url = external_path
    else:
        url = ""
    external_id = str(
        raw.get("jobReqId")
        or (external_path.rstrip("/").split("/")[-1] if external_path else "")
        or url
    )
    job_type = None
    for field in (raw.get("bulletFields") or []):
        job_type = normalise_job_type(field)
        if job_type:
            break
    return make_job(
        source="direct",
        external_id=external_id,
        title=title,
        company=company,
        location=str(raw.get("locationsText") or ""),
        description="",
        url=url,
        posted_at=normalize_posted_at(raw.get("postedOn")),
        job_type=job_type,
        industry=software_industry(title),
    )


class DirectPlugin(BasePlugin):
    """Direct company APIs (Amazon search.json, Workday CXS, and ATS auto-discovery)."""

    NAME = "direct"
    VERSION = "1.0.0"
    TIER = "B"
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY = 5
    ENABLED = True
    TIMEOUT_SECONDS = 30
    RATE_LIMIT_SECONDS = 1.0

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        page_fetcher: Callable[[str, int], dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(transport=transport)
        self._page_fetcher = page_fetcher

    def discover_jobs(
        self,
        query: str,
        location: str = "",
        company: str = "",
        companies: list[dict] | None = None,
        workday: dict[str, str] | None = None,
        cache_path: Path | str | None = None,
        **kwargs: Any,
    ) -> list[dict]:
        self.last_block_reason = None
        self.last_error = None
        if not company:
            return []
        with self._client() as client:
            if isinstance(workday, dict) and workday.get("tenant"):
                return self._discover_workday(query, location, company, workday, client)

            adapter = get_adapter(company)
            if adapter is not None:
                return self._dispatch_adapter(adapter, query, location, company, client)

            discovered = discover_company_portal(
                company,
                cache_path=cache_path,
                client=client,
            )
            if not discovered:
                return []
            if discovered.get("strategy") == "ats":
                return self._fetch_discovered_ats(discovered, query, location, company)
            if discovered.get("strategy") == "official_api":
                return self._dispatch_adapter(
                    {"name": company, "canonical": company.strip().lower(), **discovered},
                    query,
                    location,
                    company,
                    client,
                )
            if discovered.get("strategy") == "agentic":
                return self._fetch_agentic(
                    {"name": company, "canonical": company.strip().lower(), **discovered},
                    query,
                    location,
                    company,
                )
            return []

    def _dispatch_adapter(
        self, adapter: dict[str, Any], query: str, location: str, company: str, client
    ) -> list[dict]:
        strategy = adapter.get("strategy")
        portal = str(adapter.get("portal") or "")
        api = str(adapter.get("api") or "")
        for candidate_url in (api, portal):
            if candidate_url and reject_private_or_invalid(candidate_url):
                return []
        if strategy == "agentic":
            return self._fetch_agentic(adapter, query, location, company)
        if strategy != "official_api":
            return []
        if "amazon.jobs" in portal.lower() or "amazon.jobs" in api.lower():
            return self._discover_amazon(query, location, client)
        wd_params = parse_workday_url(api) or parse_workday_url(portal)
        if wd_params:
            display = str(adapter.get("name") or company)
            return self._discover_workday(query, location, display, wd_params, client)
        return []

    def _fetch_agentic(
        self, adapter: dict[str, Any], query: str, location: str, company: str
    ) -> list[dict]:
        portal = str(adapter.get("portal") or "")
        if not portal:
            self.last_block_reason = "missing_portal"
            return []
        display = str(adapter.get("name") or company)
        jobs, block_reason = fetch_agentic_portal_jobs(
            portal,
            query=query,
            location=location,
            company=display,
            page_fetcher=self._page_fetcher,
        )
        if block_reason:
            self.last_block_reason = block_reason
        return jobs

    def _fetch_discovered_ats(
        self, discovered: dict[str, Any], query: str, location: str, company: str
    ) -> list[dict]:
        ats = str(discovered.get("ats") or "").strip().lower()
        board = str(discovered.get("board") or company).strip()
        if not board:
            return []
        plugin: BasePlugin | None = None
        if ats == "greenhouse":
            from ..greenhouse.plugin import GreenhousePlugin

            plugin = GreenhousePlugin(transport=self._transport)
        elif ats == "lever":
            from ..lever.plugin import LeverPlugin

            plugin = LeverPlugin(transport=self._transport)
        elif ats == "ashby":
            from ..ashby.plugin import AshbyPlugin

            plugin = AshbyPlugin(transport=self._transport)
        elif ats == "smartrecruiters":
            from ..smartrecruiters.plugin import SmartRecruitersPlugin

            plugin = SmartRecruitersPlugin(transport=self._transport)
        if plugin is None:
            return []
        jobs = plugin.discover_jobs(query, location, company=board)
        if plugin.last_block_reason:
            self.last_block_reason = plugin.last_block_reason
        out: list[dict] = []
        for job in jobs:
            copied = dict(job)
            copied["source"] = "direct"
            if not copied.get("company") or copied["company"].lower() == board.lower():
                copied["company"] = company
            out.append(copied)
        return out

    def _discover_amazon(self, query, location, client):
        jobs: list[dict] = []
        seen: set[tuple[str, str]] = set()
        offset = 0
        while len(jobs) < _AMAZON_MAX_RESULTS:
            params = {
                "base_query": query,
                "sort": "recent",
                "result_limit": _AMAZON_PAGE_SIZE,
                "offset": offset,
            }
            if location:
                params["loc_query"] = location
            resp = self._request(
                client, "GET", AMAZON_SEARCH_URL, params=params, headers=_AMAZON_HEADERS
            )
            if resp is None and self.last_error == "decoding_error":
                self.last_error = None
                self.last_block_reason = None
                resp = self._request(
                    client,
                    "GET",
                    AMAZON_SEARCH_URL,
                    params=params,
                    headers={"Accept-Encoding": "identity"},
                )
            if resp is None:
                return [] if self.last_block_reason else jobs
            data = self._json(resp)
            if not isinstance(data, dict):
                break
            items = data.get("jobs") or []
            if not isinstance(items, list) or not items:
                break
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                job = parse_amazon_job(raw, query=query)
                key = (job["source"], job["external_id"])
                if key in seen:
                    continue
                seen.add(key)
                jobs.append(job)
            if len(items) < _AMAZON_PAGE_SIZE:
                break
            offset += len(items)
        return jobs

    def _discover_workday(self, query, location, company, workday, client):
        tenant = str(workday.get("tenant") or "")
        site = str(workday.get("site") or "")
        host = str(workday.get("host") or "wd1").lower()
        if not tenant or not site or not _WORKDAY_HOST_RE.match(host):
            return []
        base = f"https://{tenant}.{host}.myworkdayjobs.com"
        url = f"{base}/wday/cxs/{tenant}/{site}/jobs"
        if reject_private_or_invalid(url):
            return []
        headers = {"Origin": base, "Referer": f"{base}/{site}"}
        jobs: list[dict] = []
        seen: set[tuple[str, str]] = set()
        offset = 0
        total: int | None = None
        while len(jobs) < _WORKDAY_MAX_RESULTS:
            body = {
                "appliedFacets": {},
                "limit": _WORKDAY_PAGE_SIZE,
                "offset": offset,
                "searchText": query,
            }
            resp = self._workday_request(client, url, json=body, headers=headers)
            if resp is None:
                return [] if self.last_block_reason else jobs
            data = self._json(resp)
            if not isinstance(data, dict):
                break
            if total is None:
                total = data.get("total") or 0
            items = data.get("jobPostings") or []
            if not isinstance(items, list) or not items:
                break
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                job = parse_workday_posting(
                    raw, company=company, tenant=tenant, site=site, host=host
                )
                key = (job["source"], job["external_id"])
                if key in seen:
                    continue
                seen.add(key)
                jobs.append(job)
            offset += len(items)
            if total is not None and offset >= total:
                break
        return jobs

    def _workday_request(self, client, url: str, *, json: dict, headers: dict):
        """One Workday CXS POST with bounded retry backoff on 429/5xx."""
        for attempt in range(_WORKDAY_MAX_RETRIES + 1):
            resp = self._request(client, "POST", url, json=json, headers=headers)
            if resp is not None:
                return resp
            is_429 = self.last_block_reason == "http_429"
            is_5xx = bool(self.last_error and re.fullmatch(r"http_5\d\d", self.last_error))
            if (is_429 or is_5xx) and attempt < _WORKDAY_MAX_RETRIES:
                self.last_block_reason = None
                self.last_error = None
                time.sleep(0.5 * (attempt + 1))
                continue
            return None
        return None

    def fetch_detail(self, listing: dict) -> dict | None:
        """Return the description already on the listing when present."""
        summary = (listing or {}).get("description") or ""
        if len(summary) >= MIN_SUMMARY_CHARS or summary:
            return {"description": summary, "url": listing.get("url", "")}
        return None


PLUGIN = DirectPlugin
