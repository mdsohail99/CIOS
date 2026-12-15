"""Lever ATS board plugin (Tier A).

Public, unauthenticated JSON endpoint — no login, no credentials::

    GET https://api.lever.co/v0/postings/{slug}?mode=json&skip={offset}&limit=100

Parses ``categories`` (``location``, ``allLocations``, ``commitment``,
``team``, ``department``), ``workplaceType``, ``salaryRange`` (min/max/
interval/currency with strict currency honesty), ``descriptionPlain`` / HTML
fallback, ``hostedUrl`` / ``applyUrl``, and ``createdAt`` (epoch ms).
"""
from __future__ import annotations

import time
from typing import Any, ClassVar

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
from ..sdk.detail import fetch_job_detail

POSTINGS_URL = "https://api.lever.co/v0/postings/{slug}?mode=json"
_PAGE_SIZE = 100
_MAX_PAGES = 5
_MAX_429_RETRIES = 2

_INTERVAL_MAP = {
    "per-hour": "hour",
    "per-hour-usd": "hour",
    "hourly": "hour",
    "per-day": "day",
    "daily": "day",
    "per-week": "week",
    "weekly": "week",
    "per-month": "month",
    "monthly": "month",
    "per-year": "year",
    "per-year-salary": "year",
    "annual": "year",
    "annually": "year",
    "yearly": "year",
}


def location_candidates(raw: dict[str, Any]) -> list[str]:
    """Extract primary + ``allLocations`` entries with remote tagging."""
    cats = raw.get("categories") or {}
    if not isinstance(cats, dict):
        cats = {}
    workplace = str(raw.get("workplaceType") or "").strip().lower()
    raw_loc = str(cats.get("location") or raw.get("location") or "").strip()
    all_locs = [str(x).strip() for x in (cats.get("allLocations") or []) if str(x).strip()]

    candidates: list[str] = []
    for val in ([raw_loc] if raw_loc else []) + all_locs:
        if val and val not in candidates:
            candidates.append(val)
    if not candidates and workplace == "remote":
        candidates.append("Remote")
    return candidates


def _parse_salary_range(
    raw: dict[str, Any],
) -> tuple[float | None, float | None, str | None, str | None]:
    """Parse Lever's optional ``salaryRange`` object without guessing currency."""
    sr = raw.get("salaryRange")
    if not isinstance(sr, dict):
        return None, None, None, None

    def _num(val: Any) -> float | None:
        if val in (None, ""):
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    s_min = _num(sr.get("min"))
    s_max = _num(sr.get("max"))
    if s_min is None and s_max is None:
        return None, None, None, None
    if s_max is None:
        s_max = s_min
    interval_raw = str(sr.get("interval") or "").strip().lower()
    pay_period = _INTERVAL_MAP.get(interval_raw)
    currency_raw = str(sr.get("currency") or "").strip().upper()
    currency = currency_raw if len(currency_raw) == 3 and currency_raw.isalpha() else None
    return s_min, s_max, pay_period, currency


def parse_job(raw: dict, company_name: str = "") -> dict:
    """Parse one Lever posting -> canonical job dict."""
    categories = raw.get("categories") or {}
    if not isinstance(categories, dict):
        categories = {}
    title = str(raw.get("text") or "")
    description = strip_html(raw.get("descriptionPlain") or "")
    if not description:
        description = strip_html(raw.get("description") or "")
    locs = location_candidates(raw)
    location = locs[0] if locs else ""
    workplace = str(raw.get("workplaceType") or "").strip().lower()
    remote = workplace == "remote" or any("remote" in loc.lower() for loc in locs)
    salary_min, salary_max, pay_period, salary_currency = _parse_salary_range(raw)

    job = make_job(
        source="lever",
        external_id=raw.get("id", ""),
        title=title,
        company=company_name,
        location=location,
        description=description,
        url=str(raw.get("hostedUrl") or raw.get("applyUrl") or ""),
        posted_at=normalize_posted_at(raw.get("createdAt")),
        job_type=normalise_job_type(categories.get("commitment")),
        industry=software_industry(title),
        salary_min=salary_min,
        salary_max=salary_max,
        pay_period=pay_period,
        salary_currency=salary_currency if salary_currency is not None else "",
        remote=remote,
        detail_fetched=len(description) >= MIN_SUMMARY_CHARS,
    )
    # Currency honesty: if Lever did not state a currency, keep salary_currency None.
    if salary_currency is None:
        job["salary_currency"] = None
    return job


class LeverPlugin(BasePlugin):
    """Lever public postings API with pagination and bounded 429 backoff."""

    NAME = "lever"
    VERSION = "1.0.0"
    TIER = "A"
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY = 20
    ENABLED = True
    TIMEOUT_SECONDS = 30
    RATE_LIMIT_SECONDS = 1.0

    def _request_with_backoff(
        self, client: httpx.Client, url: str, *, params: dict[str, Any] | None = None
    ) -> httpx.Response | None:
        for attempt in range(_MAX_429_RETRIES + 1):
            resp = self._request(client, "GET", url, params=params)
            if resp is not None:
                return resp
            if self.last_block_reason == "http_429" and attempt < _MAX_429_RETRIES:
                self.last_block_reason = None
                if self.RATE_LIMIT_SECONDS > 0:
                    time.sleep(min(2.0, 0.5 * (attempt + 1)))
                continue
            return None
        return None

    def discover_jobs(self, query, location="", company="", companies=None):
        self.last_block_reason = None
        self.last_error = None
        slugs, names = resolve_slugs(company, companies, "lever")
        if not slugs:
            return []
        jobs: list[dict] = []
        seen: set[tuple[str, str]] = set()
        with self._client() as client:
            for slug in slugs:
                base_url = POSTINGS_URL.format(slug=slug)
                skip = 0
                for page in range(_MAX_PAGES):
                    params = {"skip": skip, "limit": _PAGE_SIZE} if page > 0 else None
                    resp = self._request_with_backoff(client, base_url, params=params)
                    if resp is None:
                        if self.last_block_reason:
                            return []
                        break
                    data = self._json(resp)
                    if data is None:
                        if len(slugs) == 1 and page == 0:
                            return []
                        break
                    if isinstance(data, dict):
                        items = data.get("data") or data.get("postings") or []
                    else:
                        items = data
                    if not isinstance(items, list) or not items:
                        break
                    added_on_page = 0
                    for raw in items:
                        if not isinstance(raw, dict):
                            continue
                        job = parse_job(raw, company_name=names.get(slug, ""))
                        key = (job["source"], job["external_id"])
                        if key in seen:
                            continue
                        seen.add(key)
                        jobs.append(job)
                        added_on_page += 1
                    if len(items) < _PAGE_SIZE or added_on_page == 0:
                        break
                    skip += len(items)
        return jobs

    def fetch_detail(self, listing: dict) -> dict | None:
        """Description already in the payload when ``detail_fetched`` is
        set; otherwise fall back to the shared HTML detail extractor."""
        summary = (listing or {}).get("description") or ""
        if len(summary) >= MIN_SUMMARY_CHARS:
            return {"description": summary, "url": listing.get("url", "")}
        try:
            with self._client() as client:
                return fetch_job_detail(listing, timeout=self.TIMEOUT_SECONDS, client=client)
        except (httpx.HTTPError, OSError, ValueError):
            return None


PLUGIN = LeverPlugin
