"""Greenhouse ATS board plugin (Tier A).

Public, unauthenticated JSON endpoint — no login, no credentials::

    GET https://boards-api.greenhouse.io/v1/boards/{board}/jobs

The boards API returns the board's jobs in a single response (no
documented paging parameters); we cap at 60 jobs per board and apply a
local keyword title filter on the query words.

Response shape (verified live 2026-11-30 against the Datadog board):
``{"jobs": [{"id", "title", "company_name", "location": {"name"},
"absolute_url", "updated_at", "first_published"}]}``. The list
payload carries NO ``content`` (description) and NO per-job company
object — ``company_name`` is a top-level field per job. The full
description lives behind the detail endpoint
``GET /v1/boards/{board}/jobs/{id}`` (verified live: returns the same
record plus ``content`` HTML), which ``fetch_detail`` uses.
"""
from __future__ import annotations

import logging
import re
from typing import ClassVar

import httpx

from .._common import (
    MIN_SUMMARY_CHARS,
    BasePlugin,
    make_job,
    normalize_posted_at,
    resolve_slugs,
    software_industry,
    strip_html,
    title_matches_query,
)
from ..sdk.detail import fetch_job_detail

log = logging.getLogger(__name__)

BOARDS_URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
_DETAIL_URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}"
_TOTAL_LIMIT = 60


def parse_job(raw: dict, company_name: str = "") -> dict:
    """Parse one Greenhouse board job record -> canonical job dict.

    ``description`` is "" from a list payload (the list carries no
    ``content``); see ``fetch_detail`` for the detail endpoint.
    """
    location = raw.get("location") or {}
    if isinstance(location, dict):
        location = location.get("name") or ""
    title = str(raw.get("title") or "")
    description = strip_html(raw.get("content") or "")
    company = str(raw.get("company_name") or "") or company_name
    raw_company = raw.get("company")
    if isinstance(raw_company, dict):
        company = str(raw_company.get("name") or "") or company
    elif isinstance(raw_company, str):
        company = raw_company or company
    return make_job(
        source="greenhouse",
        external_id=raw.get("id", ""),
        title=title,
        company=company,
        location=location,
        description=description,
        url=str(raw.get("absolute_url") or ""),
        posted_at=normalize_posted_at(raw.get("first_published") or raw.get("updated_at")),
        industry=software_industry(title),
    )


class GreenhousePlugin(BasePlugin):
    """Greenhouse public job-board API."""

    NAME = "greenhouse"
    VERSION = "1.0.0"
    TIER = "A"
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY = 10
    ENABLED = True
    TIMEOUT_SECONDS = 30
    RATE_LIMIT_SECONDS = 0.25

    def discover_jobs(self, query, location="", company="", companies=None):
        self.last_block_reason = None
        self.last_error = None
        slugs, names = resolve_slugs(company, companies, "greenhouse")
        if not slugs:
            return []
        jobs: list[dict] = []
        seen: set[tuple[str, str]] = set()
        with self._client() as client:
            for slug in slugs:
                resp = self._request(client, "GET", BOARDS_URL.format(board=slug))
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
                for raw in items[:_TOTAL_LIMIT]:
                    if not isinstance(raw, dict):
                        continue
                    job = parse_job(raw, company_name=names.get(slug, ""))
                    if query and not title_matches_query(job["title"], query):
                        continue
                    key = (job["source"], job["external_id"])
                    if key in seen:
                        continue
                    seen.add(key)
                    jobs.append(job)
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """Full description for one listing.

        Returns the description already carried by the listing when it is
        >= 40 chars. Otherwise tries the boards-API detail endpoint
        (board + id parsed from the board URL), then falls back to the
        shared HTML detail extractor. Returns None when nothing is found.
        """
        summary = (listing or {}).get("description") or ""
        url = (listing or {}).get("url") or ""
        if len(summary) >= MIN_SUMMARY_CHARS:
            return {"description": summary, "url": url}
        match = re.search(r"boards\.greenhouse\.io/([^/?#]+)/jobs/(\d+)", url)
        if match:
            board, job_id = match.groups()
            try:
                with self._client() as client:
                    resp = self._request(
                        client, "GET",
                        _DETAIL_URL.format(board=board, job_id=job_id))
                    if resp is not None:
                        data = self._json(resp)
                        if isinstance(data, dict):
                            desc = strip_html(data.get("content") or "")
                            if desc:
                                return {"description": desc, "url": url}
            except (httpx.HTTPError, OSError, ValueError) as exc:
                log.debug("greenhouse.detail_endpoint_failed board=%s error=%s",
                          board, type(exc).__name__)
        try:
            with self._client() as client:
                return fetch_job_detail(listing, timeout=self.TIMEOUT_SECONDS,
                                        client=client)
        except (httpx.HTTPError, OSError, ValueError):
            return None


PLUGIN = GreenhousePlugin
