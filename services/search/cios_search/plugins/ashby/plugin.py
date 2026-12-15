"""Ashby ATS board plugin (Tier A).

Public, unauthenticated JSON endpoint — no login, no credentials::

    GET https://api.ashbyhq.com/posting-api/job-board/{company}

Response shape (per the replication guide; see open questions below):
``{"jobs": [{"id", "title", "department", "location", "jobUrl",
"descriptionHtml", "publishedAt", "employmentType"}]}``.

Local filtering: dedupes job ids, keeps only jobs whose title relates
to the query (``title_matches_query``) and whose location matches
(``location_matches(allow_remote=False)`` — a remote posting does not
satisfy a location query).
"""
from __future__ import annotations

from typing import ClassVar

import httpx

from .._common import (
    MIN_SUMMARY_CHARS,
    BasePlugin,
    location_matches,
    make_job,
    normalise_job_type,
    normalize_posted_at,
    resolve_slugs,
    software_industry,
    strip_html,
    title_matches_query,
)
from ..sdk.detail import fetch_job_detail

JOB_BOARD_URL = "https://api.ashbyhq.com/posting-api/job-board/{company}"


def parse_job(raw: dict, company_name: str = "") -> dict:
    """Parse one Ashby job-board record -> canonical job dict."""
    title = str(raw.get("title") or "")
    description = strip_html(raw.get("descriptionHtml") or "")
    if not description:
        description = strip_html(raw.get("descriptionPlain") or "")
    location = raw.get("location") or ""
    if isinstance(location, dict):
        location = location.get("name") or " ".join(
            str(location.get(k) or "") for k in ("city", "region", "country")
            if location.get(k))
    is_remote = raw.get("isRemote")
    workplace = str(raw.get("workplaceType") or "")
    if isinstance(is_remote, bool):
        remote = is_remote
    else:
        remote = "remote" in workplace.lower() or "remote" in str(location).lower()
    return make_job(
        source="ashby",
        external_id=raw.get("id", ""),
        title=title,
        company=company_name,
        location=location,
        description=description,
        url=str(raw.get("jobUrl") or ""),
        posted_at=normalize_posted_at(
            raw.get("publishedAt") or raw.get("createdAt")),
        job_type=normalise_job_type(raw.get("employmentType")),
        industry=software_industry(title),
        remote=remote,
    )


class AshbyPlugin(BasePlugin):
    """Ashby public job-board API."""

    NAME = "ashby"
    VERSION = "1.0.0"
    TIER = "A"
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY = 20
    ENABLED = True
    TIMEOUT_SECONDS = 30
    RATE_LIMIT_SECONDS = 0.25

    def discover_jobs(self, query, location="", company="", companies=None):
        self.last_block_reason = None
        self.last_error = None
        slugs, names = resolve_slugs(company, companies, "ashby")
        if not slugs:
            return []
        jobs: list[dict] = []
        seen: set[tuple[str, str]] = set()
        with self._client() as client:
            for slug in slugs:
                resp = self._request(
                    client, "GET", JOB_BOARD_URL.format(company=slug))
                if resp is None:
                    if self.last_block_reason:
                        return []
                    continue
                data = self._json(resp)
                if data is None:
                    if len(slugs) == 1:
                        return []
                    continue
                items = data.get("jobs", []) if isinstance(data, dict) else data
                if not isinstance(items, list):
                    continue
                for raw in items:
                    if not isinstance(raw, dict):
                        continue
                    job = parse_job(raw, company_name=names.get(slug, ""))
                    if query and not title_matches_query(job["title"], query):
                        continue
                    if not location_matches(job["location"], location,
                                            allow_remote=False):
                        continue
                    key = (job["source"], job["external_id"])
                    if key in seen:
                        continue
                    seen.add(key)
                    jobs.append(job)
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """The board payload already carries the full description, so
        return it when present; otherwise fall back to the shared HTML
        detail extractor against the job URL."""
        summary = (listing or {}).get("description") or ""
        if len(summary) >= MIN_SUMMARY_CHARS:
            return {"description": summary, "url": listing.get("url", "")}
        try:
            with self._client() as client:
                return fetch_job_detail(listing, timeout=self.TIMEOUT_SECONDS,
                                        client=client)
        except (httpx.HTTPError, OSError, ValueError):
            return None


PLUGIN = AshbyPlugin
