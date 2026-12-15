"""Canonical URL normalization and similarity-based job deduplication."""
from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher
from typing import Any, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

T = TypeVar("T")

# Query parameters that identify a tracking/referral click, never a posting.
_TRACKING_PARAMS = frozenset({"gh_src", "ref", "source", "fbclid", "gclid"})


def normalize_job_url(url: str) -> str:
    """Canonical form of a job URL for deduplication.

    Lowercases the scheme/host, drops the fragment, trailing slash and
    click-tracking parameters, then sorts the meaningful ones. Unparseable
    input is returned trimmed so dedup never crashes on a bad listing.
    """
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMS
    )
    return urlunsplit((
        parts.scheme.lower(),
        parts.netloc.lower(),
        parts.path.rstrip("/"),
        urlencode(query),
        "",
    ))


def _field(job: Any, *names: str) -> str:
    if isinstance(job, dict):
        for name in names:
            val = job.get(name)
            if val not in (None, ""):
                return str(val)
        return ""
    for name in names:
        val = getattr(job, name, None)
        if val not in (None, ""):
            return str(val)
    return ""


class Deduplicator:
    """Two-pass job deduplicator: canonical URL hash + normalized title/company similarity."""

    SIMILARITY_THRESHOLD = 0.85

    _TITLE_NORMALIZATIONS = (
        (r"\bsr\.?\b", "senior"),
        (r"\bjr\.?\b", "junior"),
        (r"\bsde[-\s]*(i{1,3}|\d+)\b", "software development engineer"),
        (r"\bswe\b", "software engineer"),
        (r"\bmgr\b", "manager"),
    )

    def dedup(self, jobs: list[T]) -> list[T]:
        if not jobs:
            return []
        newest_first = sorted(jobs, key=lambda job: _field(job, "posted_at"), reverse=True)
        pass1 = self._dedup_by_url(newest_first)
        return self._dedup_by_similarity(pass1)

    def _dedup_by_url(self, jobs: list[T]) -> list[T]:
        seen_keys: set[str] = set()
        result: list[T] = []
        for job in jobs:
            norm_url = normalize_job_url(_field(job, "url"))
            if norm_url:
                key = "url:" + hashlib.sha256(norm_url.encode("utf-8")).hexdigest()
            else:
                key = (
                    f"id:{_field(job, 'source')}|{_field(job, 'external_id', 'id')}|"
                    f"{_field(job, 'content_hash')}"
                )
            if key not in seen_keys:
                seen_keys.add(key)
                result.append(job)
        return result

    def _normalize_title(self, title: str) -> str:
        normalized = title.lower().strip()
        for pattern, replacement in self._TITLE_NORMALIZATIONS:
            normalized = re.sub(pattern, replacement, normalized)
        return normalized

    def _extract_city(self, location: str) -> str:
        if not location:
            return ""
        return location.split(",")[0].strip().lower()

    def _locations_match(self, loc_a: str, loc_b: str) -> bool:
        city_a = self._extract_city(loc_a)
        city_b = self._extract_city(loc_b)
        if not city_a or not city_b:
            return True
        return city_a == city_b

    def _dedup_by_similarity(self, jobs: list[T]) -> list[T]:
        if len(jobs) <= 1:
            return jobs
        result: list[T] = []
        kept: list[T] = []
        for job in jobs:
            is_dup = False
            norm_title = self._normalize_title(_field(job, "title"))
            company = _field(job, "company", "company_name").lower()
            location = _field(job, "location")

            for existing in kept:
                existing_norm_title = self._normalize_title(_field(existing, "title"))
                existing_company = _field(existing, "company", "company_name").lower()
                title_sim = SequenceMatcher(None, norm_title, existing_norm_title).ratio()
                company_sim = SequenceMatcher(None, company, existing_company).ratio()
                if title_sim > self.SIMILARITY_THRESHOLD and company_sim > self.SIMILARITY_THRESHOLD:
                    if not self._locations_match(location, _field(existing, "location")):
                        continue
                    is_dup = True
                    break

            if not is_dup:
                kept.append(job)
                result.append(job)
        return result
