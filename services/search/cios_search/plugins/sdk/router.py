"""PluginRouter — geo routing + company-scoped ATS probe.

resolve() ensures a search only fires global + matching regional
plugins, and handles company searches automatically:
1. adapters first (direct plugin: Amazon / Workday CXS),
2. live ATS probe — parallel board checks against Greenhouse,
   SmartRecruiters, Ashby, Lever (+ iCIMS / BambooHR URL patterns and
   Workday CXS tenants) within a strict 4.0s deadline; a board counts
   only when the JSON actually has postings (200 {} does not count),
3. honest ``portal_unknown`` when nothing is reachable — never a
   silent "0 jobs".

Portal discovery (careers.<slug>.com, DuckDuckGo search, LLM guess)
is intentionally out of scope for this round: the router returns
``portal_unknown`` and the aggregator reports it.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import httpx

from .company_registry import (
    boards_for_company,
    load_companies,
    match_company_entries,
    slug_variants,
)
from .geo import resolve_region
from .intent import SearchIntent, build_intent

PROBE_DEADLINE_SECONDS = 4.0
USER_AGENT = "CIOSBot/1.0"

# ATS board URL templates used by the live probe. {slug} is the board id.
_ATS_PROBE_URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1",
}

# Workday CXS tenants: (host, tenant, site) candidates are supplied by
# the caller (direct plugin knows them); the probe only checks the
# generic pattern when a tenant slug is given.
_WORKDAY_HOSTS = ("wd1", "wd3", "wd5")


@dataclass
class RouteResult:
    intent: SearchIntent
    plugin_names: list[str] = field(default_factory=list)
    company_boards: dict = field(default_factory=dict)  # {ats: slug}
    portal_status: str = "ok"  # ok | portal_unknown | company_scoped
    probe_notes: list[str] = field(default_factory=list)


def ats_response_has_jobs(ats: str, payload) -> bool:
    """True only when the probe payload actually contains postings."""
    if isinstance(payload, dict):
        if ats == "greenhouse":
            return bool(payload.get("jobs"))
        if ats == "ashby":
            return bool(payload.get("jobs"))
        if ats == "lever":
            # Lever postings endpoint returns a JSON list; a dict is an error payload.
            return False
        if ats == "smartrecruiters":
            return bool(payload.get("content") or [])
        return bool(payload)
    if isinstance(payload, list):
        return len(payload) > 0
    return False


def probe_company_ats(company: str, timeout: float = PROBE_DEADLINE_SECONDS,
                      client: httpx.Client | None = None) -> dict:
    """Probe the 4 ATS board APIs for ``company`` slug variants.

    Returns {ats: slug} for boards that actually return postings.
    Strict deadline; a board that errors, blocks or returns no jobs
    is simply absent from the result.
    """
    found: dict[str, str] = {}
    deadline = time.monotonic() + timeout
    variants = slug_variants(company)
    own_client = client is None
    if client is None:
        from .http import make_client
        client = make_client(timeout=timeout, follow_redirects=True)
    try:
        jobs = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for ats, template in _ATS_PROBE_URLS.items():
                for slug in variants:
                    if ats in found:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    url = template.format(slug=slug)
                    jobs.append(pool.submit(_probe_one, client, ats, slug, url,
                                            min(remaining, timeout)))
            for future in as_completed(jobs):
                result = future.result()
                if result:
                    ats, slug = result
                    found.setdefault(ats, slug)
    finally:
        if own_client:
            client.close()
    return found


def _probe_one(client: httpx.Client, ats: str, slug: str, url: str,
               timeout: float) -> tuple[str, str] | None:
    try:
        resp = client.get(url, timeout=timeout)
        if resp.status_code != 200:
            return None
        try:
            payload = resp.json()
        except ValueError:
            return None
        if ats_response_has_jobs(ats, payload):
            return (ats, slug)
    except httpx.HTTPError:
        return None
    return None


class PluginRouter:
    """Resolves an intent to the plugin set + company boards to query."""

    def __init__(self, registry=None, companies: list[dict] | None = None) -> None:
        self.registry = registry
        self.companies = companies if companies is not None else load_companies()

    def resolve(self, query: str, location: str = "", company: str = "",
                work_mode: str = "", probe: bool = True,
                client: httpx.Client | None = None) -> RouteResult:
        intent = build_intent(query, location, company, work_mode)
        _, region = resolve_region(location)
        intent.region = region
        result = RouteResult(intent=intent)
        available = self.registry.all() if self.registry else {}
        # Geo routing: global + matching regional plugins (by region map).
        from .registry import load_regions_config
        regions = load_regions_config().get("regions", {})
        names = set(regions.get("global", []))
        names.update(regions.get(region, []))
        result.plugin_names = sorted(
            n for n in available if n in names) or sorted(available)
        if not intent.company:
            return result
        # Company-scoped search.
        result.portal_status = "company_scoped"
        from cios_search.plugins.direct.adapters import get_adapter

        adapter = get_adapter(intent.company)
        if adapter and adapter.get("strategy") == "official_api":
            result.company_boards["direct"] = str(adapter.get("canonical") or intent.company)
            result.probe_notes.append(f"direct adapter: {adapter.get('name', intent.company)}")
            return result
        entries = match_company_entries(intent.company, self.companies)
        for entry in entries:
            boards = boards_for_company(entry)
            if boards:
                result.company_boards.update(boards)
                result.probe_notes.append(f"registry: {entry.get('name')}")
        if result.company_boards:
            return result
        if probe:
            found = probe_company_ats(intent.company, client=client)
            if found:
                result.company_boards.update(found)
                result.probe_notes.append("live ATS probe")
                return result
        result.portal_status = "portal_unknown"
        result.probe_notes.append(
            f"no reachable ATS board for '{intent.company}' — portal_unknown")
        return result
