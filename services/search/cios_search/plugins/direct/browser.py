"""Read-only headless browser reader for agentic company career portals.

Ported from V2 ``plugins/direct/browser.py`` with V3 safety defaults:
- STRICTLY READ-ONLY: navigates and reads rendered links via the CDP
  accessibility tree (``Accessibility.getFullAXTree``) first, falling back
  to a DOM anchor scan. No clicks, typing, form fills, or ``webdriver``
  evasion/spoofing.
- SSRF-guarded end to end: initial URL, Playwright subresource requests,
  final post-redirect URL, and extracted posting URLs are all checked via
  ``portal_discovery.reject_private_or_invalid``.
- Fail-closed on bot/auth walls: HTTP 403/429, Cloudflare challenges,
  CAPTCHA gates, and login walls stop immediately with an explicit block
  reason and ``[]``. Never bypasses challenges.
- Bounded timeout (<= 20s) and posting cap. Degrades gracefully returning
  ``([], "playwright_unavailable")`` when Playwright/Chromium is absent, or
  ``([], "browser_disabled")`` when ``CIOS_DIRECT_BROWSER_ENABLED=0``.
"""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

from .._common import make_job, software_industry, title_matches_query
from .portal_discovery import reject_private_or_invalid

logger = logging.getLogger(__name__)

HYDRATION_WAIT_MS = 2_000
DEFAULT_TIMEOUT_MS = 15_000
MAX_TIMEOUT_MS = 20_000
DEFAULT_MAX_JOBS = 100
MAX_JOBS_CAP = 200
TEXT_CAP = 12_000

_DISABLED_VALUES = frozenset({"0", "false", "no", "off"})

# Anchor labels that are navigation chrome, not job postings.
NAV_LABEL_STOPWORDS = frozenset({
    "home", "about", "about us", "contact", "contact us", "login", "log in",
    "sign in", "sign up", "register", "privacy", "privacy policy", "terms",
    "terms of use", "terms of service", "cookies", "cookie policy", "careers",
    "jobs", "all jobs", "search", "search jobs", "menu", "back", "next",
    "previous", "apply", "apply now", "learn more", "read more", "faq",
    "blog", "news", "help", "support", "english", "saved jobs", "job alerts",
    "talent community", "accessibility",
})

# Standard headless browser context options (no automation-masking scripts).
CONTEXT_OPTIONS: dict[str, Any] = {
    "user_agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "locale": "en-US",
    "viewport": {"width": 1280, "height": 800},
    "extra_http_headers": {
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    },
}

# Landmark roles whose descendants are page chrome, not postings.
AX_CHROME_ROLES = frozenset({"navigation", "banner", "contentinfo"})

# Ancestor roles that wrap one job card; their text carries metadata.
AX_CARD_ROLES = frozenset({"listitem", "row", "article", "cell", "group"})
AX_CARD_TEXT_CAP = 400
AX_CARD_TEXT_TAIL = 160

_CHROME_SECTIONS = frozenset({"nav", "header", "footer", "navigation", "banner", "contentinfo"})
_DIGITS_ONLY = re.compile(r"^[\d\s.,:/\-]+$")

_JOB_QUERY_PARAM_RE = re.compile(
    r"[?&](?:job_?id|gh_jid|req_?id|position_?id|posting_?id)=",
    re.IGNORECASE,
)
_JOB_URL_RE = re.compile(
    r"(?:/jobs?(?:/|$|\?)|/positions?(?:/|$|\?)|/openings?(?:/|$|\?)|"
    r"/roles?(?:/|$|\?)|/vacanc(?:y|ies)(?:/|$|\?)|/requisitions?(?:/|$|\?)|"
    r"/postings?(?:/|$|\?)|/opportunit(?:y|ies)(?:/|$|\?)|/details?(?:/|$|\?)|"
    r"/apply(?:/|$|\?)|/careers?/[\w.-]*\d[\w.-]*|"
    r"[?&](?:job_?id|gh_jid|req_?id|position_?id|posting_?id)=)",
    re.IGNORECASE,
)
_BARE_INDEX_PATH_RE = re.compile(
    r"^(?:/[a-z]{2}(?:-[a-z]{2})?)?/(?:careers?|jobs?|openings?|positions?|roles?|vacancies)/?$",
    re.IGNORECASE,
)
_NON_JOB_TAIL_SEGMENTS = frozenset({
    "about", "about-us", "contact", "contact-us", "login", "log-in",
    "signin", "sign-in", "signup", "sign-up", "register", "privacy",
    "privacy-policy", "terms", "terms-of-use", "terms-of-service", "cookies",
    "cookie-policy", "faq", "help", "support", "blog", "news", "press",
    "saved-jobs", "job-alerts", "talent-community", "accessibility", "legal",
    "investors", "benefits", "culture", "teams", "departments",
})

_CLOUDFLARE_MARKERS = (
    "just a moment",
    "cf-challenge",
    "cf-turnstile",
    "attention required",
    "checking your browser",
    "verify you are human",
    "cdn-cgi/challenge-platform",
)
_CAPTCHA_MARKERS = (
    "g-recaptcha",
    "hcaptcha",
    "px-captcha",
    "arkose",
    "complete the captcha",
    "solve the captcha",
    "bot detection",
)
_LOGIN_PATH_RE = re.compile(
    r"/(?:login|signin|sign-in|sso|oauth|auth/login)(?:/|$)",
    re.IGNORECASE,
)
_LOGIN_TITLE_RE = re.compile(r"^(?:sign in|log in|login|single sign[- ]on)\b", re.IGNORECASE)
_LOGIN_BODY_MARKERS = (
    "sign in to continue",
    "log in to view",
    "please log in",
    "please sign in to apply",
    "authentication required",
)

_DOM_SCAN_JS = r"""(() => {
    const out = [];
    for (const el of document.querySelectorAll('a[href]')) {
        if (el.closest('nav, header, footer')) continue;
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') continue;
        if (el.getClientRects().length === 0) continue;
        let card = el.parentElement;
        let cardText = '';
        let location = '';
        for (let i = 0; i < 10 && card; i++) {
            const t = (card.innerText || '').replace(/\s+/g, ' ').trim();
            if (t.length >= 600) break;
            if (t.length > cardText.length) cardText = t;
            if (!location) {
                const locEl = card.querySelector(
                    '[data-location], [class*="location" i], [aria-label*="location" i]'
                );
                if (locEl) {
                    const locText = (locEl.innerText || locEl.getAttribute('data-location') || '')
                        .replace(/\s+/g, ' ').trim();
                    if (locText && locText.length <= 120) location = locText;
                }
            }
            card = card.parentElement;
        }
        out.push({
            href: el.getAttribute('href') || '',
            label: (el.innerText || '').trim(),
            location,
            card_text: cardText,
        });
    }
    return out;
})()"""

PageFetcher = Callable[[str, int], dict[str, Any]]


def is_browser_enabled() -> bool:
    """Return False when the ``CIOS_DIRECT_BROWSER_ENABLED`` kill switch is off."""
    raw = (os.environ.get("CIOS_DIRECT_BROWSER_ENABLED") or "").strip().lower()
    return raw not in _DISABLED_VALUES


def _clamp_timeout_ms(timeout_ms: int) -> int:
    try:
        value = int(timeout_ms)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_MS
    return max(1_000, min(value, MAX_TIMEOUT_MS))


def _clamp_max_jobs(max_jobs: int) -> int:
    try:
        value = int(max_jobs)
    except (TypeError, ValueError):
        value = DEFAULT_MAX_JOBS
    return max(1, min(value, MAX_JOBS_CAP))


def _compact_text(s: str, cap: int = TEXT_CAP) -> str:
    text = re.sub(r"[ \t\u00a0]+", " ", s or "").strip()
    return text[:cap] + "…" if len(text) > cap else text


def _canonical_url(url: str) -> str:
    clean, _frag = urldefrag((url or "").strip())
    return clean.rstrip("/")


def _is_job_url(url: str, portal_url: str) -> bool:
    """Return True when ``url`` matches V2/V3 career-posting URL heuristics."""
    if not url or _canonical_url(url) == _canonical_url(portal_url):
        return False
    parsed = urlparse(url)
    path = parsed.path or ""
    path_and_query = f"{path}?{parsed.query}" if parsed.query else path
    if not _JOB_URL_RE.search(path_and_query):
        return False
    has_job_param = bool(_JOB_QUERY_PARAM_RE.search(f"?{parsed.query}")) if parsed.query else False
    if _BARE_INDEX_PATH_RE.match(path) and not has_job_param:
        return False
    tail = next((seg.lower() for seg in reversed(path.split("/")) if seg), "")
    return not (tail in _NON_JOB_TAIL_SEGMENTS and not has_job_param)


def detect_block_reason(
    status: int | None = None,
    title: str = "",
    html_or_text: str = "",
    final_url: str = "",
) -> str | None:
    """Detect HTTP/Cloudflare/CAPTCHA/login walls without bypassing them."""
    head = f"{title or ''}\n{(html_or_text or '')[:8_000]}".lower()
    if any(marker in head for marker in _CLOUDFLARE_MARKERS):
        return "cloudflare_blocked"
    if status == 429:
        return "http_429"
    if status == 403:
        return "http_403"
    if any(marker in head for marker in _CAPTCHA_MARKERS):
        return "captcha_blocked"
    if final_url and _LOGIN_PATH_RE.search(urlparse(final_url).path or ""):
        return "login_required"
    if title and _LOGIN_TITLE_RE.search(title.strip()):
        return "login_required"
    if any(marker in head for marker in _LOGIN_BODY_MARKERS):
        return "login_required"
    return None


def _ax_value(field: Any) -> str:
    if isinstance(field, dict):
        value = field.get("value")
        return value if isinstance(value, str) else ""
    return field if isinstance(field, str) else ""


def _ax_url(node: dict[str, Any]) -> str:
    for prop in node.get("properties") or []:
        if isinstance(prop, dict) and prop.get("name") == "url":
            return _ax_value(prop.get("value")).strip()
    return ""


def _ax_ancestors(node: dict[str, Any], by_id: dict[Any, dict[str, Any]]):
    seen: set[Any] = set()
    parent_id = node.get("parentId")
    for _ in range(50):
        parent = by_id.get(parent_id)
        if parent is None or parent_id in seen:
            return
        seen.add(parent_id)
        yield parent
        parent_id = parent.get("parentId")


def _ax_card_text(
    node: dict[str, Any],
    by_id: dict[Any, dict[str, Any]],
    children: dict[Any, list[dict[str, Any]]],
) -> str:
    card = next(
        (a for a in _ax_ancestors(node, by_id) if _ax_value(a.get("role")) in AX_CARD_ROLES),
        None,
    )
    if card is None:
        return ""
    parts: list[str] = []
    queue = [card]
    budget = 60
    while queue and budget > 0:
        current = queue.pop(0)
        budget -= 1
        for text in (_ax_value(current.get("name")), _ax_value(current.get("value"))):
            if text and text not in parts:
                parts.append(text)
        queue.extend(children.get(current.get("nodeId"), []))
    text = " ".join(parts)
    if len(text) <= AX_CARD_TEXT_CAP:
        return _compact_text(text, AX_CARD_TEXT_CAP)
    head = AX_CARD_TEXT_CAP - AX_CARD_TEXT_TAIL - 2
    return (
        _compact_text(text[:head], AX_CARD_TEXT_CAP)
        + " … "
        + _compact_text(text[-AX_CARD_TEXT_TAIL:], AX_CARD_TEXT_CAP)
    )


def ax_nodes_to_anchors(
    nodes: list[dict[str, Any]] | None,
    max_jobs: int = DEFAULT_MAX_JOBS,
) -> list[dict[str, Any]]:
    """Convert CDP Accessibility AXNodes into anchor dicts, dropping page chrome."""
    limit = _clamp_max_jobs(max_jobs)
    valid = [n for n in (nodes or []) if isinstance(n, dict) and n.get("nodeId")]
    by_id = {n["nodeId"]: n for n in valid}
    children: dict[Any, list[dict[str, Any]]] = {}
    for n in valid:
        children.setdefault(n.get("parentId"), []).append(n)

    anchors: list[dict[str, Any]] = []
    for node in valid:
        if _ax_value(node.get("role")) != "link":
            continue
        label = _compact_text(_ax_value(node.get("name")), 200)
        if len(label) < 3 or _DIGITS_ONLY.match(label):
            continue
        url = _ax_url(node)
        if not url:
            continue
        if any(_ax_value(a.get("role")) in AX_CHROME_ROLES for a in _ax_ancestors(node, by_id)):
            continue
        anchors.append({
            "href": url,
            "label": label,
            "card_text": _ax_card_text(node, by_id, children),
        })
        if len(anchors) >= limit:
            break
    return anchors


def normalize_listing(
    anchors: list[dict[str, Any]] | None,
    final_url: str,
    max_jobs: int = DEFAULT_MAX_JOBS,
    *,
    query: str = "",
    filter_job_urls: bool = True,
) -> dict[str, Any]:
    """Keep visible, non-chrome, SSRF-safe job anchors deduplicated by URL."""
    limit = _clamp_max_jobs(max_jobs)
    jobs: list[dict[str, str]] = []
    seen: set[str] = set()
    guard_cache: dict[str, str | None] = {}

    for anchor in anchors or []:
        if not isinstance(anchor, dict):
            continue
        if anchor.get("in_chrome"):
            continue
        section = str(anchor.get("section") or "").strip().lower()
        if section in _CHROME_SECTIONS:
            continue
        raw_label = str(
            anchor.get("label") or anchor.get("text") or anchor.get("title") or ""
        )
        label = re.sub(r"\s+", " ", raw_label).strip()
        if len(label) < 3 or _DIGITS_ONLY.match(label):
            continue
        if label.lower() in NAV_LABEL_STOPWORDS:
            continue
        if query and not title_matches_query(label, query):
            continue

        href = str(anchor.get("href") or anchor.get("url") or "").strip()
        if not href:
            continue
        try:
            url, _frag = urldefrag(urljoin(final_url, href))
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https"):
                continue
        except ValueError:
            continue

        host_key = f"{parsed.scheme}://{parsed.netloc.lower()}"
        if host_key not in guard_cache:
            guard_cache[host_key] = reject_private_or_invalid(url)
        if guard_cache[host_key]:
            continue
        if filter_job_urls and not _is_job_url(url, final_url):
            continue

        dedup_key = _canonical_url(url)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        loc = re.sub(r"\s+", " ", str(anchor.get("location") or "")).strip()
        card_text = _compact_text(str(anchor.get("card_text") or ""), AX_CARD_TEXT_CAP)
        jobs.append({
            "title": label,
            "url": url,
            "location": loc,
            "card_text": card_text,
        })
        if len(jobs) >= limit:
            break

    return {"url": final_url, "jobs": jobs}


def _is_playwright_missing_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        hint in msg
        for hint in ("executable doesn't exist", "playwright install", "browser not found")
    )


def _default_playwright_fetch(url: str, timeout_ms: int) -> dict[str, Any]:
    """Read-only headless Chromium fetch via Playwright (no stealth/evasion)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"url": url, "jobs": [], "error": "playwright_unavailable"}

    clamped_timeout = _clamp_timeout_ms(timeout_ms)
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True)
            except Exception as exc:  # noqa: BLE001 — degrade gracefully when Chromium is absent
                if _is_playwright_missing_error(exc):
                    return {"url": url, "jobs": [], "error": "playwright_unavailable"}
                return {"url": url, "jobs": [], "error": f"browser_launch_error: {str(exc)[:120]}"}
            context = None
            try:
                context = browser.new_context(**CONTEXT_OPTIONS)

                def _guard_route(route: Any) -> None:
                    req_url = getattr(getattr(route, "request", None), "url", "") or ""
                    if req_url and reject_private_or_invalid(req_url):
                        route.abort()
                    else:
                        route.continue_()

                context.route("**/*", _guard_route)
                page = context.new_page()
                page.set_default_timeout(clamped_timeout)
                resp = page.goto(url, wait_until="domcontentloaded", timeout=clamped_timeout)
                status = getattr(resp, "status", None) if resp is not None else None
                wait_ms = min(HYDRATION_WAIT_MS, max(200, clamped_timeout // 4))
                page.wait_for_timeout(wait_ms)

                final_url = str(page.url or url)
                final_guard = reject_private_or_invalid(final_url)
                if final_guard:
                    return {
                        "url": final_url,
                        "jobs": [],
                        "error": f"ssrf_blocked: {final_guard}",
                    }

                title = str(page.title() or "")
                html_text = str(page.content() or "")
                block = detect_block_reason(status, title, html_text, final_url)
                if block:
                    return {
                        "url": final_url,
                        "status": status,
                        "title": title,
                        "html": html_text[:8_000],
                        "anchors": [],
                        "error": block,
                    }

                ax_nodes: list[dict[str, Any]] = []
                try:
                    cdp = context.new_cdp_session(page)
                    ax = cdp.send("Accessibility.getFullAXTree")
                    if isinstance(ax, dict):
                        ax_nodes = ax.get("nodes") or []
                except Exception as exc:  # noqa: BLE001 — fall back to DOM scan
                    logger.debug("AXTree read failed for %s (%s) — using DOM scan", url, exc)

                anchors: list[dict[str, Any]] = []
                if not ax_nodes_to_anchors(ax_nodes, max_jobs=MAX_JOBS_CAP):
                    raw = page.evaluate(_DOM_SCAN_JS)
                    if isinstance(raw, list):
                        anchors = raw

                return {
                    "url": final_url,
                    "status": status,
                    "title": title,
                    "html": html_text[:8_000],
                    "ax_nodes": ax_nodes,
                    "anchors": anchors,
                }
            finally:
                if context is not None:
                    context.close()
                browser.close()
    except Exception as exc:  # noqa: BLE001 — never crash search on browser errors
        if _is_playwright_missing_error(exc):
            return {"url": url, "jobs": [], "error": "playwright_unavailable"}
        logger.warning("agentic browser extract failed for %s: %s", url, type(exc).__name__)
        return {"url": url, "jobs": [], "error": f"navigation_error: {str(exc)[:120]}"}


def extract_listing(
    url: str,
    timeout: int = DEFAULT_TIMEOUT_MS,
    max_jobs: int = DEFAULT_MAX_JOBS,
    *,
    query: str = "",
    page_fetcher: PageFetcher | None = None,
) -> dict[str, Any]:
    """Read a single careers SPA page and return ``{url, jobs, block_reason, error}``."""
    if not is_browser_enabled():
        return {"url": url, "jobs": [], "block_reason": "browser_disabled", "error": "browser_disabled"}

    guard = reject_private_or_invalid(url)
    if guard:
        reason = f"ssrf_blocked: {guard}"
        return {"url": url, "jobs": [], "block_reason": reason, "error": reason}

    clamped_timeout = _clamp_timeout_ms(timeout)
    clamped_max_jobs = _clamp_max_jobs(max_jobs)
    fetcher = page_fetcher or _default_playwright_fetch

    try:
        payload = fetcher(url, clamped_timeout)
    except Exception as exc:  # noqa: BLE001 — isolate injected or Playwright failures
        reason = f"browser_error: {str(exc)[:120]}"
        return {"url": url, "jobs": [], "block_reason": reason, "error": reason}

    if not isinstance(payload, dict):
        return {"url": url, "jobs": [], "block_reason": "invalid_response", "error": "invalid_response"}

    final_url = str(payload.get("url") or url)
    final_guard = reject_private_or_invalid(final_url)
    if final_guard:
        reason = f"ssrf_blocked: {final_guard}"
        return {"url": final_url, "jobs": [], "block_reason": reason, "error": reason}

    explicit_error = payload.get("error") or payload.get("block_reason")
    if explicit_error:
        reason = str(explicit_error)
        return {"url": final_url, "jobs": [], "block_reason": reason, "error": reason}

    block = detect_block_reason(
        status=payload.get("status"),
        title=str(payload.get("title") or ""),
        html_or_text=str(payload.get("html") or payload.get("text") or ""),
        final_url=final_url,
    )
    if block:
        return {"url": final_url, "jobs": [], "block_reason": block, "error": block}

    ax_anchors = ax_nodes_to_anchors(payload.get("ax_nodes") or [], clamped_max_jobs)
    anchors = ax_anchors if ax_anchors else (payload.get("anchors") or [])
    normalized = normalize_listing(
        anchors,
        final_url,
        max_jobs=clamped_max_jobs,
        query=query,
        filter_job_urls=True,
    )
    return {
        "url": normalized["url"],
        "jobs": normalized["jobs"],
        "block_reason": None,
        "error": None,
    }


def fetch_agentic_portal_jobs(
    portal_url: str,
    query: str = "",
    location: str = "",
    company: str = "",
    *,
    max_jobs: int = DEFAULT_MAX_JOBS,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    page_fetcher: PageFetcher | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch canonical ``direct`` job dicts from an agentic SPA careers portal.

    Returns ``(jobs, block_reason)``. Never raises for blocks or missing
    Playwright/Chromium, and never bypasses login/CAPTCHA/Cloudflare walls.
    """
    del location  # Reserved for caller signature symmetry; never fabricated onto jobs.
    result = extract_listing(
        portal_url,
        timeout=timeout_ms,
        max_jobs=max_jobs,
        query=query,
        page_fetcher=page_fetcher,
    )
    block_reason = result.get("block_reason") or result.get("error")
    if block_reason:
        return [], str(block_reason)

    jobs: list[dict[str, Any]] = []
    for item in result.get("jobs") or []:
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url:
            continue
        jobs.append(
            make_job(
                source="direct",
                external_id=url,
                title=title,
                company=company,
                location=str(item.get("location") or ""),
                description="",
                url=url,
                posted_at="",
                industry=software_industry(title, query),
            )
        )
    return jobs, None
