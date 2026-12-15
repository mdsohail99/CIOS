"""Shared helpers for the Tier A (ATS board) + direct plugins.

Every plugin subclasses :class:`BasePlugin` (which subclasses the SDK's
``JobSourcePlugin``) and returns canonical job dicts built with
:meth:`make_job`, which goes through ``sdk.models.JobListing.to_dict``
so the shape matches ``services/search/cios_search/parsers.py`` exactly.

Rules enforced here, not per plugin:
- One ``httpx.Client`` per ``discover_jobs`` call, headers
  ``{"User-Agent": "CIOSBot/1.0", "Accept": "application/json"}``.
- ``RATE_LIMIT_SECONDS`` sleep between requests to the same host.
- Blocks (HTTP 403 / 429 / timeout / transport error) set
  ``last_block_reason`` and make ``discover_jobs`` return ``[]``.
  NEVER raise out of ``discover_jobs`` for a block, NEVER bypass a
  CAPTCHA / Cloudflare challenge.
- ``posted_at`` is a UTC ISO-8601 string or ``""`` — never a guessed date.
- ``description`` is ``""`` when unknown — never a static placeholder.
"""
from __future__ import annotations

import re
import time

import httpx

from cios_search.parsers import (
    content_hash,
    currency_for_location,
    is_remote,
    normalise_location,
    parse_job_type,
)

from .sdk.base import JobSourcePlugin
from .sdk.dates import normalize_posted_at
from .sdk.detail import MIN_SUMMARY_CHARS, strip_html
from .sdk.http import make_client
from .sdk.models import JobListing

__all__ = [
    "HEADERS",
    "MIN_SUMMARY_CHARS",
    "BasePlugin",
    "JobListing",
    "content_hash",
    "is_remote",
    "location_matches",
    "make_job",
    "normalise_job_type",
    "normalize_posted_at",
    "resolve_slugs",
    "software_industry",
    "strip_html",
    "title_matches_query",
]

HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "application/json"}

# Titles / queries that mark a posting as software-industry. Only used to
# set ``industry="software"``; anything else leaves industry None.
_SOFTWARE_KEYWORDS = (
    "software", "engineer", "developer", "devops", "data scientist",
    "data engineer", "platform", "backend", "back-end", "frontend",
    "front-end", "full-stack", "full stack", "mobile", "sre",
    "site reliability", "machine learning", "qa engineer",
    "test engineer", "security engineer", "cloud engineer",
    "systems engineer", "solutions engineer",
)

_BLOCK_REASONS = ("http_403", "http_429", "timeout", "request_error")


def software_industry(title: str | None, query: str | None = "") -> str | None:
    """Return "software" when the title/query looks like a software role."""
    text = f"{title or ''} {query or ''}".lower()
    return "software" if any(k in text for k in _SOFTWARE_KEYWORDS) else None


def normalise_job_type(text: str | None) -> str | None:
    """Parse a job-type string ("FullTime", "full_time", "Full-time", ...)."""
    if not text:
        return None
    cleaned = re.sub(r"(?<!^)(?=[A-Z])", "-", str(text))
    cleaned = cleaned.replace("_", "-").replace(" ", "-").lower()
    return parse_job_type(cleaned)


def title_matches_query(title: str | None, query: str | None) -> bool:
    """Local keyword title filter: any query word (>= 2 chars) in the title."""
    words = [w for w in re.findall(r"[a-z0-9+#.]+", (query or "").lower())
             if len(w) >= 2]
    if not words:
        return True
    lowered = (title or "").lower()
    return any(w in lowered for w in words)


def location_matches(job_location: str | None, location: str | None,
                     allow_remote: bool = False) -> bool:
    """Local location filter.

    Empty ``location`` matches everything. A remote job only matches a
    location query when ``allow_remote`` is True (or the query itself is
    for remote work). Otherwise the query must appear in the job location.
    """
    if not (location or "").strip():
        return True
    want = location.strip().lower()
    job = (job_location or "").lower()
    if want in ("remote", "anywhere", "wfh", "work from home", "work-from-home"):
        return "remote" in job or "work from home" in job or "wfh" in job
    if "remote" in job and not allow_remote:
        return False
    return want in job


def resolve_slugs(company: str | None, companies: list[dict] | None,
                  key: str) -> tuple[list[str], dict[str, str]]:
    """Resolve which board slugs a discover call should hit.

    Returns ``(slugs, names)`` where ``names`` maps slug -> display name
    from the registry ("" when the company was given as a bare slug).
    Empty when there is nothing to query: a bare ``company`` slug wins,
    otherwise slugs come from the ``companies`` registry list; with
    neither, the caller must return [] (ATS boards are company-scoped).
    Slugs are returned exactly as given — never lowercased, so mixed-case
    identifiers (e.g. SmartRecruiters ``SEEK``) survive.
    """
    if company:
        return [company], {}
    if not companies:
        return [], {}
    slugs: list[str] = []
    names: dict[str, str] = {}
    for entry in companies:
        if not isinstance(entry, dict):
            continue
        slug = entry.get(key)
        if slug:
            slug = str(slug)
            slugs.append(slug)
            names[slug] = str(entry.get("name") or "")
    return slugs, names


def make_job(*, source: str, external_id, title, company, location,
             description, url, posted_at: str = "", remote: bool | None = None,
             job_type: str | None = None, industry: str | None = None,
             salary_min: float | None = None, salary_max: float | None = None,
             pay_period: str | None = None, salary_currency: str | None = None,
             detail_fetched: bool = False) -> dict:
    """Build one canonical job dict (same shape as ``parsers.py``).

    ``content_hash`` is SHA-256 of (title, company, location, description)
    via ``parsers.content_hash``. ``salary_currency`` is the currency of
    the listing: an explicit value wins, else it is derived from the
    job's location, else None — never guessed, never defaulted to any
    one country's currency. ``posted_at`` must already be a UTC
    ISO-8601 string or "".
    """
    title = str(title or "")
    company = str(company or "")
    location = normalise_location(str(location or ""))
    description = str(description or "")
    url = str(url or "")
    if remote is None:
        remote = is_remote(title, location, description)
    if salary_currency is None:
        salary_currency = currency_for_location(location)
    listing = JobListing(
        source=source,
        external_id=str(external_id or url or ""),
        content_hash=content_hash(title, company, location, description, ""),
        title=title,
        company=company,
        location=location,
        remote=bool(remote),
        job_type=job_type,
        industry=industry,
        salary_min=salary_min,
        salary_max=salary_max,
        pay_period=pay_period,
        salary_currency=salary_currency,
        description=description,
        posted_at=posted_at or "",
        url=url,
        detail_fetched=bool(detail_fetched),
    )
    return listing.to_dict()


class BasePlugin(JobSourcePlugin):
    """HTTP plumbing shared by the Tier A / direct plugins.

    ``transport`` is an optional ``httpx`` transport (used by tests with
    ``httpx.MockTransport`` so no test ever touches the network).
    """

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        super().__init__()
        self._transport = transport
        self._last_request_at: float | None = None
        #: Last non-fatal per-board error (e.g. "http_404", "bad_json").
        #: Unlike ``last_block_reason`` it does not fail the whole call.
        self.last_error: str | None = None

    def _client(self) -> httpx.Client:
        # make_client handles the sandbox egress proxy + CA bundle;
        # transport passthrough keeps MockTransport tests working.
        return make_client(headers=dict(HEADERS), timeout=self.TIMEOUT_SECONDS,
                           transport=self._transport, follow_redirects=True)

    def _throttle(self) -> None:
        if self._last_request_at is None:
            self._last_request_at = time.monotonic()
            return
        wait = self.RATE_LIMIT_SECONDS - (time.monotonic() - self._last_request_at)
        if wait > 0:
            time.sleep(wait)
        self._last_request_at = time.monotonic()

    def _request(self, client: httpx.Client, method: str, url: str,
                 **kwargs) -> httpx.Response | None:
        """One throttled request. Returns None on any failure — never raises.

        Blocks (403 / 429 / timeout / transport error) set
        ``last_block_reason``; other HTTP error statuses set ``last_error``.
        """
        self._throttle()
        try:
            resp = client.request(method, url, **kwargs)
        except httpx.DecodingError:
            # A response body that cannot be decoded (e.g. a large
            # gzipped body with a reused/broken decompressor — the
            # old agent's DecodingError diagnosis for amazon.jobs).
            # This is a decode failure, not a block: record it in
            # last_error so the caller can retry uncompressed
            # (Accept-Encoding: identity).
            self.last_error = "decoding_error"
            return None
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
            self.last_error = f"http_{resp.status_code}"
            return None
        return resp

    def _json(self, resp: httpx.Response):
        """Parse a JSON body, or None (sets ``last_error``) when unparseable."""
        try:
            return resp.json()
        except ValueError:
            self.last_error = "bad_json"
            return None

    def health_check(self) -> dict:
        """``{"ok": bool, "reason": str}`` — the plugin contract shape.

        NOTE: the SDK base class returns a ``HealthStatus`` dataclass;
        this override returns the plain-dict shape the plugin contract
        specifies. The aggregator should accept either.
        """
        if not self.ENABLED:
            return {"ok": False, "reason": "disabled"}
        if self.last_block_reason:
            return {"ok": False, "reason": self.last_block_reason}
        return {"ok": True, "reason": "ok"}
