"""Cached, SSRF-guarded official careers portal & embedded ATS discovery.

Given a company not in static ``adapters.yaml``, probes clean candidate
official careers URLs within a bounded <=5s budget, inspects HTML and redirect
URLs for embedded ATS portals (Greenhouse, Lever, Ashby, SmartRecruiters,
Workday), and caches hits locally under ``CIOS_DATA_DIR``.

Never bypasses CAPTCHAs or Cloudflare challenges: any HTTP 403/429 or
challenge page stops that lookup path honestly.
"""
from __future__ import annotations

import html as html_lib
import ipaddress
import json
import logging
import os
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from cios_search.plugins.sdk.company_registry import slug_variants
from cios_search.plugins.sdk.http import make_client
from cios_search.plugins.sdk.intent import (
    canonical_company_alias,
    normalize_company,
    strip_company_noise,
)

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": "CIOSBot/1.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_DEFAULT_BUDGET_S = 4.5
_MAX_BUDGET_S = 5.0
_CACHE_TTL_SECONDS = 7 * 24 * 3600
_PRIVATE_SUFFIXES = ("localhost", ".local", ".internal", ".localdomain")

_CHALLENGE_MARKERS = (
    "just a moment",
    "cf-challenge",
    "attention required",
    "verify you are human",
    "g-recaptcha",
    "hcaptcha",
    "turnstile",
    "anomaly-modal",
)

_CAREERS_URL_HINTS = ("career", "careers", "jobs", "hiring", "join-us", "work-with-us")
_CAREERS_TEXT_HINTS = (
    "open positions",
    "open roles",
    "job openings",
    "current openings",
    "join our team",
    "view jobs",
    "search jobs",
    "careers at",
    "we're hiring",
    "we are hiring",
)
_BAD_PAGE_HINTS = ("page not found", "404 not found", "domain is for sale", "domain parked")
_HTML_TAG_RE = re.compile(r"<(?:!doctype|html|head|body|title|a\b|div\b|main\b)", re.IGNORECASE)

ATS_FINGERPRINTS: dict[str, dict[str, list[str]]] = {
    "greenhouse": {
        "hosts": ["boards.greenhouse.io", "job-boards.greenhouse.io"],
        "dom": ["Powered by Greenhouse"],
    },
    "lever": {
        "hosts": ["jobs.lever.co"],
        "dom": ["Powered by Lever"],
    },
    "ashby": {
        "hosts": ["jobs.ashbyhq.com"],
        "dom": ["Powered by Ashby"],
    },
}

_EXTENDED_PORTAL_FAMILIES: dict[str, dict[str, list[str]]] = {
    "workday": {
        "hosts": ["myworkdayjobs.com", "myworkdaysite.com", ".workday.com"],
        "dom": ["Powered by Workday", "myworkdayjobs.com"],
    },
    "icims": {
        "hosts": ["icims.com"],
        "dom": ["Powered by iCIMS", "icims.com"],
    },
    "smartrecruiters": {
        "hosts": ["jobs.smartrecruiters.com", "smartrecruiters.com"],
        "dom": ["Powered by SmartRecruiters", "smartrecruiters.com"],
    },
}

_ATS_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "workday",
        "official_api",
        re.compile(
            r"https?://[\w-]+\.wd[\w-]*\.myworkdayjobs\.com/"
            r"(?:wday/cxs/[\w-]+/[^/?#\"'\s<>]+/jobs|(?:[a-z]{2}-[a-zA-Z]{2}/)?[^/?#\"'\s<>]+)",
            re.IGNORECASE,
        ),
    ),
    (
        "greenhouse",
        "ats",
        re.compile(
            r"https?://(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/"
            r"(?:embed/job_board\?[^\"'\s<>]*?for=([A-Za-z0-9_-]+)|([A-Za-z0-9_-]+)(?:/jobs)?)",
            re.IGNORECASE,
        ),
    ),
    (
        "greenhouse",
        "ats",
        re.compile(
            r"https?://boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)",
            re.IGNORECASE,
        ),
    ),
    (
        "lever",
        "ats",
        re.compile(
            r"https?://(?:jobs(?:\.eu)?\.lever\.co|api\.lever\.co/v0/postings)/([A-Za-z0-9_.-]+)",
            re.IGNORECASE,
        ),
    ),
    (
        "ashby",
        "ats",
        re.compile(
            r"https?://(?:jobs\.ashbyhq\.com|api\.ashbyhq\.com/posting-api/job-board)/([A-Za-z0-9_.-]+)",
            re.IGNORECASE,
        ),
    ),
    (
        "smartrecruiters",
        "ats",
        re.compile(
            r"https?://(?:jobs\.smartrecruiters\.com|careers\.smartrecruiters\.com|"
            r"api\.smartrecruiters\.com/v1/companies)/([A-Za-z0-9_.-]+)",
            re.IGNORECASE,
        ),
    ),
)
_INVALID_BOARDS = frozenset({"embed", "jobs", "v1", "v0", "postings", "posting-api", "apply"})


def _is_private_ip(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
        return (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
        )
    except ValueError:
        return False


def reject_private_or_invalid(url: str) -> str | None:
    """Return a reason string if ``url`` is non-http(s) or targets a private host, else None."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return "invalid URL"
    if parsed.scheme not in ("http", "https"):
        return "non-http(s) scheme"
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return "missing host"
    if _is_private_ip(host):
        return f"private host {host}"
    if host in ("localhost", "metadata.google.internal") or host.endswith(_PRIVATE_SUFFIXES):
        return f"private host {host}"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port)
    except OSError:
        infos = []
    for info in infos:
        ip_str = str(info[4][0]).split("%", 1)[0]
        if _is_private_ip(ip_str):
            return f"private resolved IP {ip_str}"
    return None


def detect_portal_family(url: str, body_text: str = "") -> str:
    """Return canonical ATS or extended portal family name, or '' if unrecognized."""
    host = url.split("://", 1)[-1].split("/", 1)[0].lower() if url else ""
    for mapping in (ATS_FINGERPRINTS, _EXTENDED_PORTAL_FAMILIES):
        for name, markers in mapping.items():
            if host and any(h in host for h in markers.get("hosts", [])):
                return name
    for mapping in (ATS_FINGERPRINTS, _EXTENDED_PORTAL_FAMILIES):
        for name, markers in mapping.items():
            if body_text and any(m in body_text for m in markers.get("dom", [])):
                return name
    return ""


def default_cache_path() -> Path:
    """Default cache path respecting ``CIOS_DATA_DIR`` / per-user OS app-data dir."""
    base = os.environ.get("CIOS_DATA_DIR", "").strip()
    if base:
        root = Path(base).expanduser()
    elif os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "CIOS"
    else:
        xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
        root = (Path(xdg).expanduser() if xdg else (Path.home() / ".cache")) / "cios"
    return root / "cache" / "discovered_portals.json"


def _cache_key(company: str) -> str:
    resolved = canonical_company_alias(company) or company
    key = strip_company_noise(resolved) or normalize_company(resolved)
    return key.strip().lower()


def _read_cache(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(path: Path, cache: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(path.parent, 0o700)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
        if os.name != "nt":
            os.chmod(tmp, 0o600)
        tmp.replace(path)
    except OSError as exc:
        logger.debug("portal_discovery cache write failed: %s", type(exc).__name__)


def _get_cached_target(path: Path, key: str) -> dict[str, Any] | None:
    cache = _read_cache(path)
    entry = cache.get(key)
    if not isinstance(entry, dict):
        return None

    cached_at = entry.get("cached_at")
    if isinstance(cached_at, str) and cached_at:
        try:
            dt = datetime.fromisoformat(cached_at)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            if (datetime.now(UTC) - dt).total_seconds() > _CACHE_TTL_SECONDS:
                return None
        except ValueError:
            pass

    target = entry.get("target") if "target" in entry else entry
    if not isinstance(target, dict) or not target.get("strategy"):
        return None
    portal = str(target.get("portal") or "")
    if portal and reject_private_or_invalid(portal):
        return None
    return {k: v for k, v in target.items() if k != "cached_at"}


def _save_cached_target(path: Path, key: str, target: dict[str, Any]) -> None:
    cache = _read_cache(path)
    cache[key] = {
        "cached_at": datetime.now(UTC).isoformat(),
        "target": target,
    }
    _write_cache(path, cache)


def _is_challenged(status_code: int, text: str) -> bool:
    if status_code in (403, 429):
        return True
    head = (text or "")[:4000].lower()
    return any(marker in head for marker in _CHALLENGE_MARKERS)


def _looks_like_careers_page(html_text: str, final_url: str) -> bool:
    if not final_url or reject_private_or_invalid(final_url):
        return False
    if not _HTML_TAG_RE.search(html_text or ""):
        return False
    low_html = (html_text or "").lower()
    title_match = re.search(r"<title[^>]*>(.*?)</title>", low_html, re.DOTALL)
    title = title_match.group(1) if title_match else ""
    if any(bad in title for bad in _BAD_PAGE_HINTS):
        return False
    low_url = final_url.lower()
    if any(h in low_url for h in _CAREERS_URL_HINTS) and len(low_html.strip()) > 100:
        return True
    return any(h in low_html for h in _CAREERS_TEXT_HINTS)


def detect_embedded_ats(html_text: str, final_url: str = "") -> dict[str, Any] | None:
    """Inspect redirect URL and HTML for embedded ATS or careers portal signals.

    Returns a structured target dict (``strategy: "ats" | "official_api" | "agentic"``)
    or None if no embedded ATS or careers portal signal is found.
    """
    unescaped = html_lib.unescape(html_text or "")
    haystack = f"{final_url}\n{unescaped}"

    for ats_name, strategy, pattern in _ATS_PATTERNS:
        for match in pattern.finditer(haystack):
            matched_url = match.group(0).rstrip(".,;)")
            if reject_private_or_invalid(matched_url):
                continue
            if ats_name == "workday":
                return {
                    "strategy": "official_api",
                    "ats": "workday",
                    "portal": matched_url,
                }
            board = next((g for g in match.groups() if g), "")
            board = board.strip("/").strip()
            if not board or board.lower() in _INVALID_BOARDS:
                continue
            return {
                "strategy": strategy,
                "ats": ats_name,
                "board": board,
                "portal": matched_url,
            }

    family = detect_portal_family(final_url, unescaped)
    if family and final_url and not reject_private_or_invalid(final_url):
        if family == "workday":
            strategy = "official_api" if ".myworkdayjobs.com" in final_url.lower() else "agentic"
            return {"strategy": strategy, "ats": "workday", "portal": final_url}
        if family in ATS_FINGERPRINTS:
            for_match = re.search(r"[?&]for=([A-Za-z0-9_-]+)", haystack)
            if for_match:
                return {
                    "strategy": "ats",
                    "ats": family,
                    "board": for_match.group(1),
                    "portal": final_url,
                }
        return {"strategy": "agentic", "ats": family, "portal": final_url}

    if _looks_like_careers_page(unescaped, final_url):
        return {"strategy": "agentic", "portal": final_url}
    return None


def candidate_careers_urls(company: str) -> list[str]:
    """Generate clean, SSRF-safe candidate official careers URLs for a company."""
    slugs = slug_variants(company)[:2]
    urls: list[str] = []
    for slug in slugs:
        compact = slug.replace("-", "")
        for host_slug in dict.fromkeys((slug, compact)):
            if not host_slug:
                continue
            for template in (
                f"https://careers.{host_slug}.com",
                f"https://{host_slug}.com/careers",
                f"https://www.{host_slug}.com/careers",
                f"https://jobs.{host_slug}.com",
            ):
                if template not in urls and reject_private_or_invalid(template) is None:
                    urls.append(template)
    return urls[:8]


def _fetch_and_inspect(client: httpx.Client, url: str, timeout: float) -> dict[str, Any] | None:
    current_url = url
    for _hop in range(5):
        if reject_private_or_invalid(current_url):
            return None
        try:
            resp = client.get(current_url, headers=_HEADERS, timeout=timeout, follow_redirects=False)
        except TypeError:
            # Mock httpx clients without follow_redirects kwarg in unit tests.
            try:
                resp = client.get(current_url, headers=_HEADERS, timeout=timeout)
            except httpx.HTTPError:
                return None
        except httpx.HTTPError:
            return None
        if 300 <= resp.status_code < 400 and resp.headers.get("location"):
            from urllib.parse import urljoin

            current_url = urljoin(current_url, resp.headers["location"])
            continue
        final_url = str(getattr(resp, "url", None) or current_url)
        if reject_private_or_invalid(final_url):
            return None
        text = getattr(resp, "text", "") or ""
        if _is_challenged(resp.status_code, text):
            return None
        if resp.status_code != 200:
            return None
        return detect_embedded_ats(text, final_url)
    return None


def discover_company_portal(
    company: str,
    *,
    cache_path: Path | str | None = None,
    timeout_s: float = _DEFAULT_BUDGET_S,
    transport: httpx.BaseTransport | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any] | None:
    """Discover a company's official careers portal or embedded ATS board.

    Strictly bounded (<= 5s), anonymous HTTP only, and SSRF-guarded via
    :func:`reject_private_or_invalid`. Caches discovered portals in JSON.
    """
    if not (company or "").strip():
        return None
    key = _cache_key(company)
    if not key:
        return None

    resolved_cache = Path(cache_path) if cache_path is not None else default_cache_path()
    cached = _get_cached_target(resolved_cache, key)
    if cached is not None:
        return cached

    budget = min(max(float(timeout_s), 0.5), _MAX_BUDGET_S)
    deadline = time.monotonic() + budget
    candidates = candidate_careers_urls(company)
    if not candidates:
        return None

    own_client = client is None
    active_client = client or make_client(
        headers=dict(_HEADERS),
        timeout=min(2.5, budget),
        transport=transport,
        follow_redirects=True,
    )

    result: dict[str, Any] | None = None
    agentic_candidate: dict[str, Any] | None = None
    try:
        with ThreadPoolExecutor(max_workers=min(4, len(candidates))) as pool:
            futures = []
            for url in candidates:
                rem = deadline - time.monotonic()
                if rem <= 0.1:
                    break
                futures.append(pool.submit(_fetch_and_inspect, active_client, url, min(2.0, rem)))
            for fut in as_completed(futures, timeout=max(0.1, deadline - time.monotonic())):
                try:
                    hit = fut.result()
                except Exception as exc:  # noqa: BLE001 — isolated candidate failure
                    logger.debug("portal_discovery candidate failed: %s", type(exc).__name__)
                    continue
                if not isinstance(hit, dict):
                    continue
                if hit.get("strategy") in ("ats", "official_api"):
                    result = hit
                    break
                if agentic_candidate is None:
                    agentic_candidate = hit
    except TimeoutError:
        logger.debug("portal_discovery timed out for '%s' (budget=%.1fs)", company, budget)
    finally:
        if own_client:
            active_client.close()

    if result is None:
        result = agentic_candidate
    if result and result.get("portal") and reject_private_or_invalid(str(result["portal"])):
        return None
    if result:
        _save_cached_target(resolved_cache, key, result)
    return result
