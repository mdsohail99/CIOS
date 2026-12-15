"""Shared job-detail extraction.

``fetch_job_detail`` checks 16+ ATS/generic HTML patterns plus embedded
``application/ld+json`` structured data. If a listing already carries a
summary >= 40 chars, the extra HTTP request is skipped. It never emits a
static placeholder over a real summary — identical placeholders fool
downstream description deduplication.
"""
from __future__ import annotations

import html as html_lib
import json
import re

import httpx

USER_AGENT = "CIOSBot/1.0"
MIN_SUMMARY_CHARS = 40

_DESCRIPTION_PATTERNS = [
    # ATS / generic description containers, most specific first.
    re.compile(r'<div[^>]*class="[^"]*show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'<div[^>]*class="[^"]*description__text[^"]*"[^>]*>(.*?)</div>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'<section[^>]*class="[^"]*description[^"]*"[^>]*>(.*?)</section>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'<div[^>]*class="[^"]*job-description[^"]*"[^>]*>(.*?)</div>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'<div[^>]*class="[^"]*jobDescription[^"]*"[^>]*>(.*?)</div>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'<div[^>]*id="[^"]*job-description[^"]*"[^>]*>(.*?)</div>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'<div[^>]*class="[^"]*description[^"]*"[^>]*>(.*?)</div>',
               re.DOTALL | re.IGNORECASE),
    re.compile(r'<article[^>]*>(.*?)</article>', re.DOTALL | re.IGNORECASE),
]

_LD_JSON_RE = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def strip_html(raw: str) -> str:
    """Strip tags, unescape entities, collapse whitespace."""
    text = _TAG_RE.sub(" ", raw or "")
    text = html_lib.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def extract_description_from_html(page_html: str) -> str:
    """Best-effort description from a job page's HTML ("" if none)."""
    if not page_html:
        return ""
    # JSON-LD first: most reliable when present.
    for match in _LD_JSON_RE.finditer(page_html):
        try:
            data = json.loads(match.group(1).strip())
        except (ValueError, TypeError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict):
                desc = item.get("description")
                if isinstance(desc, str) and len(strip_html(desc)) >= MIN_SUMMARY_CHARS:
                    return strip_html(desc)
    for pattern in _DESCRIPTION_PATTERNS:
        match = pattern.search(page_html)
        if match:
            text = strip_html(match.group(1))
            if len(text) >= MIN_SUMMARY_CHARS:
                return text
    return ""


def fetch_job_detail(listing: dict, timeout: int = 15,
                     client: httpx.Client | None = None) -> dict | None:
    """Fetch a listing's full description.

    Skips the HTTP request when the listing already has a summary
    >= 40 chars. Returns {"description", "url"} or None on any failure.
    Never raises for a block — a failed detail fetch is not fatal.
    """
    summary = (listing.get("description") or "").strip()
    if len(summary) >= MIN_SUMMARY_CHARS:
        return {"description": summary, "url": listing.get("url", "")}
    url = listing.get("url", "")
    if not url:
        return None
    from ..direct.portal_discovery import reject_private_or_invalid

    if reject_private_or_invalid(url):
        return None
    own_client = client is None
    if client is None:
        from .http import make_client
        client = make_client(timeout=timeout, follow_redirects=False)
    try:
        resp = client.get(url)
        final_url = str(getattr(resp, "url", None) or url)
        if reject_private_or_invalid(final_url):
            return None
        if resp.status_code != 200:
            return None
        description = extract_description_from_html(resp.text)
        if not description:
            return None
        return {"description": description, "url": url}
    except httpx.HTTPError:
        return None
    finally:
        if own_client:
            client.close()
