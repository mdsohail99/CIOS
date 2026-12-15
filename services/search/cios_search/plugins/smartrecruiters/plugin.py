"""SmartRecruiters ATS board plugin (Tier A).

Public, unauthenticated JSON endpoint — no login, no credentials::

    GET https://api.smartrecruiters.com/v1/companies/{company}/postings?limit=50&q={query}

Response shape (verified live 2026-11-30 against SEEK):
``{"content": [{"id", "name", "company": {"identifier", "name"},
"location": {"city", "region", "country", "remote"}, "ref" (API detail
URL), "refNumber", "releasedDate", "typeOfEmployment": {"id", "label"},
"department", "function", "industry"}], "totalFound": N}``.

The list payload carries NO description and NO human apply URL:
``ref`` is the API detail URL and is stored as ``url`` so
``fetch_detail`` can resolve the real apply URL + description from
``GET /v1/companies/{company}/postings/{id}`` (verified live: returns
``applyUrl`` and ``jobAd: {"sections": [...]}``). The posted date is
``releasedDate`` (not ``updatedOn``).

Company identifiers are preserved exactly as given — they are NOT
lowercased, because SmartRecruiters identifiers are mixed-case
(e.g. ``SEEK``, ``RioTinto``, ``BoschGroup``).
"""
from __future__ import annotations

from typing import ClassVar

import httpx

from .._common import (
    MIN_SUMMARY_CHARS,
    BasePlugin,
    make_job,
    normalise_job_type,
    normalize_posted_at,
    resolve_slugs,
    software_industry,
    strip_html,
)

POSTINGS_URL = "https://api.smartrecruiters.com/v1/companies/{company}/postings"


def parse_job(raw: dict, company_name: str = "") -> dict:
    """Parse one SmartRecruiters posting -> canonical job dict.

    ``description`` is "" from a list payload; ``url`` is the API
    detail URL from ``ref`` (see ``fetch_detail``).
    """
    location = raw.get("location") or {}
    remote = False
    if isinstance(location, dict):
        remote = bool(location.get("remote"))
        parts = [location.get("city"), location.get("region"),
                 location.get("state"), location.get("country")]
        location_text = ", ".join(str(p) for p in parts if p)
    else:
        location_text = str(location or "")
    company = company_name
    raw_company = raw.get("company")
    if isinstance(raw_company, dict):
        company = str(raw_company.get("name") or "") or company
    elif isinstance(raw_company, str):
        company = raw_company or company
    title = str(raw.get("name") or "")
    industry = None
    raw_industry = raw.get("industry")
    if isinstance(raw_industry, dict):
        industry = str(raw_industry.get("label")
                       or raw_industry.get("id") or "") or None
    elif isinstance(raw_industry, str):
        industry = raw_industry or None
    if not industry:
        industry = software_industry(title)
    job_type = None
    raw_type = raw.get("typeOfEmployment")
    if isinstance(raw_type, dict):
        job_type = normalise_job_type(
            raw_type.get("label") or raw_type.get("id"))
    elif isinstance(raw_type, str):
        job_type = normalise_job_type(raw_type)
    ref = str(raw.get("ref") or "")
    url = ref if ref.startswith("http") else str(raw.get("applyUrl") or "")
    return make_job(
        source="smartrecruiters",
        external_id=raw.get("id") or raw.get("refNumber") or "",
        title=title,
        company=company,
        location=location_text,
        description="",
        url=url,
        posted_at=normalize_posted_at(
            raw.get("releasedDate") or raw.get("updatedOn")),
        job_type=job_type,
        industry=industry,
        remote=remote,
    )


class SmartRecruitersPlugin(BasePlugin):
    """SmartRecruiters public postings API."""

    NAME = "smartrecruiters"
    VERSION = "1.0.0"
    TIER = "A"
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY = 20
    ENABLED = True
    TIMEOUT_SECONDS = 30
    RATE_LIMIT_SECONDS = 1.0

    def discover_jobs(self, query, location="", company="", companies=None):
        self.last_block_reason = None
        self.last_error = None
        slugs, names = resolve_slugs(company, companies, "smartrecruiters")
        if not slugs:
            return []
        jobs: list[dict] = []
        seen: set[tuple[str, str]] = set()
        with self._client() as client:
            for slug in slugs:
                params = {"limit": 50}
                if query:
                    params["q"] = query
                # Slug used verbatim — never lowercased (mixed-case ids).
                resp = self._request(
                    client, "GET",
                    POSTINGS_URL.format(company=slug), params=params)
                if resp is None:
                    if self.last_block_reason:
                        return []
                    continue
                data = self._json(resp)
                if data is None:
                    if len(slugs) == 1:
                        return []
                    continue
                items = data.get("content", []) if isinstance(data, dict) else data
                if not isinstance(items, list):
                    continue
                for raw in items:
                    if not isinstance(raw, dict):
                        continue
                    job = parse_job(raw, company_name=names.get(slug, ""))
                    key = (job["source"], job["external_id"])
                    if key in seen:
                        continue
                    seen.add(key)
                    jobs.append(job)
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """Resolve the real apply URL + description from the detail
        endpoint (``listing["url"]`` is the API detail URL from ``ref``).

        Returns {"description", "url": applyUrl} or None. Never raises.
        """
        summary = (listing or {}).get("description") or ""
        url = (listing or {}).get("url") or ""
        if len(summary) >= MIN_SUMMARY_CHARS:
            return {"description": summary, "url": url}
        if not url:
            return None
        try:
            with self._client() as client:
                resp = self._request(client, "GET", url)
                if resp is None:
                    return None
                data = self._json(resp)
                if not isinstance(data, dict):
                    return None
                job_ad = data.get("jobAd") or {}
                parts: list[str] = []
                if isinstance(job_ad, dict):
                    for section in job_ad.get("sections") or []:
                        if isinstance(section, dict):
                            text = " ".join(
                                strip_html(v) for v in section.values()
                                if isinstance(v, str))
                            if text:
                                parts.append(text)
                        elif isinstance(section, str):
                            text = strip_html(section)
                            if text:
                                parts.append(text)
                description = " ".join(parts).strip()
                if not description:
                    return None
                apply_url = str(data.get("applyUrl")
                                or data.get("postingUrl") or url)
                return {"description": description, "url": apply_url}
        except (httpx.HTTPError, OSError, ValueError):
            return None


PLUGIN = SmartRecruitersPlugin
