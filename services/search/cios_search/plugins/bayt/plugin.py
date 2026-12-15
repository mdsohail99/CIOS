"""Bayt plugin — Tier E (HTML / JSON hybrid + structured browser-fallback hook).

Tier 1: ``GET https://www.bayt.com/en/jobs/api/search/`` (JSON).
Tier 2: HTTP HTML card parser fallback (``_BaytCardParser`` supporting both
``has-pointer-d`` / ``js-job-row`` and ``job-card`` markup, void-tag safe).
Tier 3: Optional structured headed-browser fallback hook (``browser_fallback``
callable injected at runtime by the desktop tier in Section 1.5).

DISABLED by default (``ENABLED = False``): headless requests are commonly
Cloudflare-blocked, so Bayt stays off until explicitly enabled with the
desktop headed-browser tier. Never bypasses CAPTCHA or Cloudflare challenges:
on HTTP 403 with Cloudflare markers the plugin sets
``last_block_reason = "cloudflare_blocked"`` and returns ``[]``.
"""
from __future__ import annotations

import contextlib
import html as _html
import os
import re
import shutil
import sys
import threading
from collections.abc import Callable
from datetime import UTC
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlencode, urljoin, urlparse

import httpx

from cios_search.parsers import content_hash, is_remote, parse_job_type, parse_posted_at
from cios_search.plugins.sdk.dates import normalize_posted_at
from cios_search.plugins.sdk.http import make_client

try:
    from ..sdk.base import JobSourcePlugin
except ImportError:  # pragma: no cover - SDK not on path
    JobSourcePlugin = object  # type: ignore[assignment,misc]

_API_URL = "https://www.bayt.com/en/jobs/api/search/"
_LIST_URL = "https://www.bayt.com/en/jobs/"
HEADED_BROWSER_REQUIRED = "headed_browser_required"
_CLOUDFLARE_CHALLENGE_MARKERS = (
    "cf-challenge",
    "just a moment",
    "attention required",
    "checking your browser",
)
_HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "application/json, text/html"}
_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
# One persistent Chrome profile directory cannot be opened twice at once
# (SingletonLock); discovery and manual verification share this lock.
_BAYT_PROFILE_LOCK = threading.Lock()


def has_display_environment() -> bool:
    """Return True when a desktop/GUI display (or Linux Xvfb/Wayland) is available."""
    for env_key in ("CIOS_HEADLESS_SERVER", "CIOS_HEADLESS_ONLY"):
        if os.environ.get(env_key, "").strip().lower() in ("1", "true", "yes"):
            return False
    if "DISPLAY" in os.environ and not os.environ["DISPLAY"].strip():
        if not sys.platform.startswith("linux"):
            return False
        return bool(os.environ.get("WAYLAND_DISPLAY", "").strip()) or bool(
            shutil.which("xvfb-run")
        )
    if sys.platform.startswith("linux"):
        return bool(
            os.environ.get("DISPLAY", "").strip()
            or os.environ.get("WAYLAND_DISPLAY", "").strip()
            or shutil.which("xvfb-run")
        )
    return True


def resolve_bayt_profile_dir() -> Path:
    """Resolve the persistent local Chromium profile directory for Bayt."""
    override = os.environ.get("CIOS_BAYT_PROFILE_DIR", "").strip()
    if override:
        profile_dir = Path(override).expanduser()
    else:
        app_data = os.environ.get("CIOS_APP_DATA_DIR", "").strip()
        if app_data:
            profile_dir = Path(app_data).expanduser() / "bayt-profile"
        elif sys.platform == "win32":
            local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
            base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
            profile_dir = base / "cios" / "bayt-profile"
        else:
            profile_dir = Path.home() / ".local" / "share" / "cios" / "bayt-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    return profile_dir


def _launch_persistent_chromium(playwright: Any, profile_dir: Path) -> Any:
    """Launch a headed persistent Chromium context using the Bayt profile dir."""
    launch_kwargs: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": False,
        "user_agent": _BROWSER_USER_AGENT,
    }
    chromium_exe = os.environ.get("CIOS_BROWSER_CHROMIUM_PATH", "").strip()
    if chromium_exe:
        launch_kwargs["executable_path"] = chromium_exe
        return playwright.chromium.launch_persistent_context(**launch_kwargs)
    try:
        return playwright.chromium.launch_persistent_context(channel="chrome", **launch_kwargs)
    except Exception:  # noqa: BLE001 — installed Chrome is optional; fall back to bundled Chromium
        return playwright.chromium.launch_persistent_context(**launch_kwargs)


def _context_page(context: Any) -> Any:
    pages = getattr(context, "pages", None)
    if pages:
        return pages[0]
    return context.new_page()


def _close_context_quietly(context: Any) -> None:
    # Already-closed window must not wedge the profile lock for later runs.
    with contextlib.suppress(Exception):
        context.close()


def open_bayt_verification_window(
    url: str = _LIST_URL, *, timeout_seconds: int = 180
) -> dict[str, Any]:
    """Open Bayt in the persistent headed profile for manual sign-in/verification.

    Never interacts with Cloudflare, CAPTCHA or Turnstile challenges: the user
    completes any prompt themselves and closes the window to save the session.
    """
    profile_dir = resolve_bayt_profile_dir()
    profile_str = str(profile_dir)
    if not has_display_environment():
        return {
            "status": "blocked",
            "blocked": HEADED_BROWSER_REQUIRED,
            "message": "A desktop display is required to open the Bayt browser window.",
            "profileDir": profile_str,
        }
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "status": "blocked",
            "blocked": HEADED_BROWSER_REQUIRED,
            "message": "Playwright is not installed, so the Bayt browser window cannot open.",
            "profileDir": profile_str,
        }
    if not _BAYT_PROFILE_LOCK.acquire(blocking=False):
        return {
            "status": "busy",
            "message": (
                "The Bayt browser profile is already in use. Close the open Bayt "
                "window and try again."
            ),
            "profileDir": profile_str,
        }
    try:
        try:
            with sync_playwright() as p:
                context = _launch_persistent_chromium(p, profile_dir)
                try:
                    page = _context_page(context)
                    page.set_default_timeout(30_000)
                    page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                    # Timeout leaves the window open; the finally block closes it anyway.
                    with contextlib.suppress(Exception):
                        context.wait_for_event("close", timeout=int(timeout_seconds) * 1000)
                finally:
                    _close_context_quietly(context)
        except Exception:  # noqa: BLE001 — missing browser binary/display degrades honestly
            return {
                "status": "error",
                "message": (
                    "Could not open the Bayt browser window. "
                    "Check that a desktop session is available."
                ),
                "profileDir": profile_str,
            }
    finally:
        _BAYT_PROFILE_LOCK.release()
    return {
        "status": "ok",
        "message": (
            "Bayt browser window closed. The saved local profile is reused for future "
            "Bayt searches."
        ),
        "profileDir": profile_str,
    }


def build_search_url(query: str, location: str = "", *, page: int = 1) -> str:
    """Build the Bayt HTML search results URL without hardcoded location defaults."""
    params: dict[str, str | int] = {}
    q_clean = (query or "").strip()
    loc_clean = (location or "").strip()
    if q_clean:
        params["keywords"] = q_clean
    if loc_clean:
        params["location"] = loc_clean
    if page > 1:
        params["page"] = page
    return f"{_LIST_URL}?{urlencode(params)}" if params else _LIST_URL
_TAG_RE = re.compile(r"<[^>]+>")
_CARD_HINTS = ("has-pointer-d", "js-job-row", "job-card")
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
})


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(_TAG_RE.sub(" ", _html.unescape(str(text))).split())


def _posted_iso(raw: Any) -> str:
    if raw in (None, ""):
        return ""
    norm = normalize_posted_at(raw)
    if norm:
        return norm
    parsed = parse_posted_at(str(raw))
    if parsed is None:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _abs_url(href: str) -> str:
    href = (href or "").strip()
    if not href:
        return ""
    joined = href if href.startswith(("http://", "https://")) else urljoin("https://www.bayt.com/", href)
    parsed = urlparse(joined)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return joined


def _job_id_from_url(url: str) -> str:
    """Extract the trailing numeric job id from a Bayt job URL."""
    m = re.search(r"-(\d+)/?$", url or "")
    return m.group(1) if m else ""


def _extract_date_from_card(card_text: str) -> str:
    """Pull relative posting date labels from a Bayt card's text."""
    m = re.search(
        r"(Today|Yesterday|\d+\s+(?:Minute|Hour|Day|Week|Month)s?\s+Ago)",
        card_text or "",
        re.IGNORECASE,
    )
    return m.group(1) if m else ""


def _extract_company_from_card(card_text: str) -> str:
    """Extract employer name from leading logo alt text (``Acme LLC logo ...``)."""
    m = re.match(r"\s*([^:]{2,80}?)\s+logo\b", card_text or "", re.IGNORECASE)
    return m.group(1).strip() if m else ""


def _card_summary(card_text: str) -> str:
    """Extract posting summary from card text without footer metadata."""
    head = card_text.split("\u2026")[0] if "\u2026" in (card_text or "") else (card_text or "")
    head = re.sub(r"^\s*[^:]{2,80}?\s+logo\s*", "", head, count=1, flags=re.IGNORECASE)
    return " ".join(head.split())[:400].strip()


def extract_json_jobs(data: Any) -> list[dict]:
    """Pull raw job dicts out of a Bayt API response (list, top-level, or nested dict)."""
    if isinstance(data, list):
        return [j for j in data if isinstance(j, dict)]
    if not isinstance(data, dict):
        return []
    for key in ("jobs", "results", "items", "data"):
        value = data.get(key)
        if isinstance(value, list):
            return [j for j in value if isinstance(j, dict)]
        if isinstance(value, dict):
            nested = value.get("jobs") or value.get("results") or value.get("items")
            if isinstance(nested, list):
                return [j for j in nested if isinstance(j, dict)]
    return []


class _BaytCardParser(HTMLParser):
    """Void-tag-safe HTMLParser extracting job cards from Bayt results pages."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict[str, str]] = []
        self._cur: dict[str, str] | None = None
        self._stack: list[tuple[str, str]] = []
        self._in_title_link = False
        self._in_heading = False
        self._skip_depth = 0

    def _start_card(self, tag: str, cls: str) -> bool:
        return (
            self._cur is None
            and tag in ("li", "div", "article", "section")
            and any(h in cls for h in _CARD_HINTS)
        )

    def _stack_has(self, hints: tuple[str, ...]) -> bool:
        return any(any(h in cls for h in hints) for _, cls in self._stack)

    def _finish_card(self) -> None:
        if self._cur and (self._cur["title"] or self._cur["url"]):
            self.cards.append(dict(self._cur))
        self._cur = None
        self._stack = []
        self._in_title_link = False
        self._in_heading = False
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = str(attr_map.get("class") or "")
        if tag in ("script", "style"):
            if self._cur is not None:
                self._skip_depth += 1
            return
        if self._cur is None:
            if self._start_card(tag, cls):
                self._cur = {
                    "title": "",
                    "url": "",
                    "company": "",
                    "location": "",
                    "date": "",
                    "description": "",
                }
                self._stack = [(tag, cls)]
            return
        if tag == "time" and not self._cur["date"]:
            dt = str(attr_map.get("datetime") or "").strip()
            if dt:
                self._cur["date"] = dt
        href = str(attr_map.get("href") or "").strip()
        if tag == "a" and ("/jobs/" in href or "/job/" in href) and not self._cur["url"]:
            resolved = _abs_url(href)
            if resolved.lower().startswith(("http://", "https://")):
                self._cur["url"] = resolved
                self._in_title_link = True
        if tag in ("h2", "h3"):
            self._in_heading = True
        if tag not in _VOID_TAGS:
            self._stack.append((tag, cls))

    def handle_data(self, data: str) -> None:
        if self._cur is None or self._skip_depth:
            return
        text = " ".join(data.split())
        if not text:
            return
        if not self._cur["title"] and (self._in_title_link or self._in_heading):
            self._cur["title"] = text
        elif not self._cur["company"] and self._stack_has(
            ("jbHeading", "t-org", "company-name", "company")
        ):
            self._cur["company"] = text
        elif not self._cur["location"] and self._stack_has(
            ("jbLoc", "job-location", "t-loc", "location")
        ):
            self._cur["location"] = text
        elif not self._cur["date"] and self._stack_has(("jbDate", "job-date", "t-time")):
            self._cur["date"] = text
        elif not self._cur["description"] and self._stack_has(("jbDesc", "job-desc", "summary")):
            self._cur["description"] = text

    def handle_endtag(self, tag: str) -> None:
        if self._cur is None:
            return
        if tag in ("script", "style"):
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if tag == "a" and self._in_title_link:
            self._in_title_link = False
        if tag in ("h2", "h3") and self._in_heading:
            self._in_heading = False
        if tag in _VOID_TAGS:
            return
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                break
        if not self._stack:
            self._finish_card()


class BaytPlugin(JobSourcePlugin):
    """Bayt job search plugin (Tier E, AE/SA/QA/KW/ME, priority 30)."""

    NAME = "bayt"
    VERSION = "1.0.0"
    TIER = "E"
    REGIONS: ClassVar[list[str]] = ["AE", "SA", "QA", "KW", "ME"]
    PRIORITY = 30
    ENABLED = False  # Headed-only; opt-in via headed_sources / allow_headed=True
    SUPPORTS_HEADED = True
    HEADED_BROWSER_REQUIRED = HEADED_BROWSER_REQUIRED
    TIMEOUT_SECONDS = 15
    RATE_LIMIT_SECONDS = 2.0

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        browser_fallback: Callable[[str, str], list[dict]] | None = None,
    ) -> None:
        super().__init__()
        self._transport = transport
        self._browser_fallback = browser_fallback
        self.last_block_reason: str | None = None

    def _client(self) -> httpx.Client:
        return make_client(
            headers=_HEADERS,
            timeout=self.TIMEOUT_SECONDS,
            transport=self._transport,
        )

    def _classify_block(self, resp: httpx.Response) -> str | None:
        if resp.status_code == 429:
            return "http_429"
        if resp.status_code == 403:
            body = (resp.text or "").lower()
            if any(
                m in body
                for m in ("cloudflare", "attention required", "checking your browser", "cf-ray", "cf-challenge")
            ):
                return "cloudflare_blocked"
            return "http_403"
        if resp.status_code >= 400:
            return f"http_{resp.status_code}"
        return None

    def _get(self, client: httpx.Client, url: str, params: dict | None = None):
        try:
            resp = client.get(url, params=params)
        except httpx.TimeoutException:
            self.last_block_reason = "timeout"
            return None
        except httpx.HTTPError:
            self.last_block_reason = "request_error"
            return None
        reason = self._classify_block(resp)
        if reason:
            self.last_block_reason = reason
            return None
        return resp

    def parse_listing(self, raw: dict) -> dict | None:
        """One Bayt JSON-API record -> canonical job dict."""
        if not isinstance(raw, dict):
            return None
        title = str(raw.get("title") or raw.get("job_title") or raw.get("jobTitle") or "").strip()
        raw_company = raw.get("company_name") or raw.get("company") or raw.get("companyName") or ""
        if isinstance(raw_company, dict):
            raw_company = raw_company.get("name") or ""
        company = str(raw_company).strip()
        url = _abs_url(
            str(raw.get("url") or raw.get("job_url") or raw.get("jobUrl") or raw.get("link") or "")
        )
        external_id = (
            str(raw.get("id") or raw.get("job_id") or raw.get("jobId") or "")
            or _job_id_from_url(url)
            or url
        )
        if not title or not url:
            return None
        raw_loc = raw.get("location") or raw.get("locationName") or raw.get("city") or raw.get("country") or ""
        if isinstance(raw_loc, dict):
            raw_loc = raw_loc.get("name") or ""
        location = str(raw_loc).strip()
        description = _strip_html(raw.get("description") or raw.get("summary"))
        posted_raw = (
            raw.get("posted_at")
            or raw.get("posting_date")
            or raw.get("postedDate")
            or raw.get("date_posted")
            or raw.get("date")
            or raw.get("created_at")
            or raw.get("createdAt")
        )
        currency = str(raw.get("salary_currency") or raw.get("currency") or "").strip().upper() or None
        return {
            "source": self.NAME,
            "external_id": external_id,
            "content_hash": content_hash(title, company, location, description, ""),
            "title": title,
            "company": company,
            "location": location,
            "remote": is_remote(title, location, description),
            "job_type": parse_job_type(
                str(raw.get("jobType") or raw.get("employment_type") or raw.get("type") or "")
                .replace("_", "-")
                or None
            ),
            "industry": None,
            "salary_min": None,
            "salary_max": None,
            "pay_period": None,
            "salary_currency": currency,
            "description": description,
            "posted_at": _posted_iso(posted_raw),
            "url": url,
        }

    def _parse_cards(self, html_text: str) -> list[dict]:
        """Parse Bayt search results HTML cards via void-tag-safe HTMLParser."""
        parser = _BaytCardParser()
        try:
            parser.feed(html_text or "")
            parser.close()
        except Exception:  # noqa: BLE001 — malformed HTML degrades cleanly
            return []
        jobs: list[dict] = []
        for card in parser.cards:
            title = card["title"].strip()
            url = card["url"].strip()
            if not title or not url:
                continue
            company = card["company"].strip()
            location = card["location"].strip()
            description = card["description"].strip()
            posted = _posted_iso(card["date"])
            external_id = _job_id_from_url(url) or url.rstrip("/").split("/")[-1] or url
            jobs.append({
                "source": self.NAME,
                "external_id": external_id,
                "content_hash": content_hash(title, company, location, description, ""),
                "title": title,
                "company": company,
                "location": location,
                "remote": is_remote(title, location, description),
                "job_type": None,
                "industry": None,
                "salary_min": None,
                "salary_max": None,
                "pay_period": None,
                "salary_currency": None,
                "description": description,
                "posted_at": posted,
                "url": url,
            })
        return jobs

    def _parse_browser_anchors(self, anchors: list[dict], location: str = "") -> list[dict]:
        """Normalize structured anchors returned by an injected headed-browser fallback."""
        jobs: list[dict] = []
        for item in anchors or []:
            if not isinstance(item, dict):
                continue
            url = _abs_url(str(item.get("url") or ""))
            job_id = _job_id_from_url(url)
            if not job_id or len(job_id) < 5 or "/jobs/" not in url:
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            card_text = str(item.get("card_text") or "")
            company = str(item.get("company") or _extract_company_from_card(card_text)).strip()
            description = str(item.get("description") or _card_summary(card_text)).strip()
            posted = _posted_iso(item.get("posted_at") or _extract_date_from_card(card_text))
            loc = str(item.get("location") or location or "").strip()
            jobs.append({
                "source": self.NAME,
                "external_id": job_id,
                "content_hash": content_hash(title, company, loc, description, ""),
                "title": title,
                "company": company,
                "location": loc,
                "remote": is_remote(title, loc, description),
                "job_type": None,
                "industry": None,
                "salary_min": None,
                "salary_max": None,
                "pay_period": None,
                "salary_currency": None,
                "description": description,
                "posted_at": posted,
                "url": url,
            })
        return jobs

    def _headed_playwright_fetch(
        self, query: str, location: str = "", *, max_pages: int = 2
    ) -> list[dict]:
        """Fetch Bayt search pages in a visible headed Chromium window.

        Lazily imports ``playwright.sync_api`` so headless API/unit installs
        without Playwright still import cleanly. Never bypasses Cloudflare or
        CAPTCHA gates; returns ``[]`` with ``last_block_reason`` set honestly.
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.last_block_reason = HEADED_BROWSER_REQUIRED
            return []

        collected: list[dict] = []
        seen_ids: set[str] = set()
        timeout_ms = int(self.TIMEOUT_SECONDS * 1000)

        profile_dir = resolve_bayt_profile_dir()
        try:
            with _BAYT_PROFILE_LOCK, sync_playwright() as p:
                context = _launch_persistent_chromium(p, profile_dir)
                try:
                    page = _context_page(context)
                    page.set_default_timeout(timeout_ms)
                    for page_num in range(1, max(1, max_pages) + 1):
                        url = build_search_url(query, location, page=page_num)
                        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                        html_body = (page.content() or "").lower()
                        title_text = (page.title() or "").lower()
                        combined = f"{title_text}\n{html_body[:2000]}"
                        if any(marker in combined for marker in _CLOUDFLARE_CHALLENGE_MARKERS):
                            self.last_block_reason = "cloudflare_blocked"
                            return []
                        anchors = page.evaluate(
                            """() => Array.from(document.querySelectorAll('a[href*="/jobs/"]')).map(a => {
                                const card = a.closest('li, article, div.has-pointer-d, div.job-card, section') || a.parentElement;
                                const companyEl = card ? card.querySelector('.jbHeading, .t-org, .company-name, .company') : null;
                                const locEl = card ? card.querySelector('.jbLoc, .job-location, .t-loc, .location') : null;
                                const dateEl = card ? card.querySelector('.jbDate, .job-date, .t-time, time') : null;
                                return {
                                    title: (a.innerText || a.textContent || '').trim(),
                                    url: a.href || a.getAttribute('href') || '',
                                    card_text: card ? (card.innerText || card.textContent || '').trim() : '',
                                    company: companyEl ? (companyEl.innerText || companyEl.textContent || '').trim() : '',
                                    location: locEl ? (locEl.innerText || locEl.textContent || '').trim() : '',
                                    posted_at: dateEl ? (dateEl.getAttribute('datetime') || dateEl.innerText || dateEl.textContent || '').trim() : '',
                                };
                            })"""
                        )
                        parsed = self._parse_browser_anchors(
                            anchors if isinstance(anchors, list) else [],
                            location=location,
                        )
                        if not parsed:
                            break
                        added = 0
                        for item in parsed:
                            dedup_key = item["external_id"] or item["url"]
                            if dedup_key not in seen_ids:
                                seen_ids.add(dedup_key)
                                collected.append(item)
                                added += 1
                        if added == 0:
                            break
                finally:
                    _close_context_quietly(context)
        except Exception:  # noqa: BLE001 — missing browser binary/display degrades honestly
            if not self.last_block_reason:
                self.last_block_reason = HEADED_BROWSER_REQUIRED
            return []
        return collected

    def discover_jobs(
        self, query: str, location: str = "", company: str = "", **kwargs
    ) -> list[dict]:
        """Bayt JSON API -> HTTP HTML card fallback -> headed Playwright / browser_fallback."""
        allow_headed = bool(kwargs.get("allow_headed", False))
        if not self.ENABLED and not allow_headed:
            return []
        self.last_block_reason = None

        if allow_headed:
            if not has_display_environment():
                self.last_block_reason = HEADED_BROWSER_REQUIRED
                return []
            if self._browser_fallback is not None:
                raw_anchors = self._browser_fallback(query, location)
                jobs = self._parse_browser_anchors(raw_anchors, location=location)
                if jobs:
                    self.last_block_reason = None
                return [j for j in jobs if not company or company.lower() in j["company"].lower()]
            if self._transport is None:
                max_pages = int(kwargs.get("max_pages", 2))
                jobs = self._headed_playwright_fetch(query, location, max_pages=max_pages)
                return [j for j in jobs if not company or company.lower() in j["company"].lower()]

        params: dict[str, str] = {}
        if query:
            params["keywords"] = query
        if location:
            params["location"] = location

        jobs = []
        with self._client() as client:
            resp = self._get(client, _API_URL, params=params)
            if resp is not None:
                try:
                    payload = resp.json()
                except ValueError:
                    payload = None
                records = extract_json_jobs(payload)
                jobs = [j for j in (self.parse_listing(r) for r in records) if j is not None]
            if not jobs:
                api_block_reason = self.last_block_reason
                self.last_block_reason = None
                html_resp = self._get(client, _LIST_URL, params=params)
                if html_resp is not None:
                    jobs = self._parse_cards(html_resp.text)
                if not jobs and not self.last_block_reason and api_block_reason:
                    self.last_block_reason = api_block_reason

        if not jobs and self._browser_fallback is not None:
            raw_anchors = self._browser_fallback(query, location)
            jobs = self._parse_browser_anchors(raw_anchors, location=location)
            if jobs:
                self.last_block_reason = None

        return [j for j in jobs if not company or company.lower() in j["company"].lower()]

    def fetch_detail(self, listing: dict) -> dict | None:
        if not isinstance(listing, dict):
            return None
        if len(listing.get("description") or "") >= 40:
            return listing
        return None

    def health_check(self) -> dict:  # type: ignore[override]
        if not self.ENABLED:
            return {"ok": False, "reason": "disabled"}
        if self.last_block_reason:
            return {"ok": False, "reason": self.last_block_reason}
        return {"ok": True, "reason": "ok"}


PLUGIN = BaytPlugin
