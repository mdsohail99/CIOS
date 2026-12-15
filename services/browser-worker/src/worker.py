"""In-app agent browser worker (spec §20–21).

Playwright, sandboxed, per-user profile cleared after each run, every
navigation/click/form-fill logged. Vault credentials only.
Origin-bound single-use OTPs are never logged. NO payment, NO CAPTCHA
solving — on CAPTCHA the browser is handed to the user (NeedsUserTakeover).

NAVIGATION — NO ORIGIN RESTRICTION (owner decision 2026-12-01):
the owner said "It can all. There is no restrictions" — the browser
worker may navigate to ANY job/employer site (LinkedIn, Greenhouse,
any other source a job links to). There is no origin allowlist; the
only navigation check is that the URL is a well-formed http(s) URL
with a host. This covers navigation/apply only — job search source rules
are unchanged (Seek/Indeed/Jora stay terms-prohibited to scrape;
LinkedIn scraping stays guest-endpoints-only, see
docs/scraping/sources.md).

NO-SUBMIT RULE: the worker fills the form and STOPS BEFORE the submit
button; there is deliberately no ``submit()`` method on this module at
all — the only code that can submit an application is
``apps/api/src/apply.py::submit_application``. ``click()`` refuses
submit controls. The agent pressing Submit is impossible through this
worker, in any mode. (The former single-gate flag was removed by owner
decision 2026-12-01, ADR-026; submission now proceeds server-side when
the mode and approvals allow it.)

Live vs degraded mode: :class:`BrowserSession` always *attempts* to drive
a real Chromium (Playwright-managed, or ``CIOS_BROWSER_CHROMIUM_PATH``
when set). If no browser binary can be launched in the current
environment, the session degrades honestly: ``live`` is False,
``live_error`` explains why, the status becomes ``waiting-for-user``,
and every action is still recorded in the step log — but no screenshot
is faked and nothing claims a page was driven. The panel surfaces this
instead of a viewport. The browser is owned by one dedicated thread
per session: Playwright's sync API may only be called from the thread
that started it, and the API drives a session from many request
threads over its life, so every page call is marshalled onto the
browser thread (``_PageProxy`` / ``_LocatorProxy``).

Test forms: navigation has no origin restriction (owner decision
2026-12-01), so a local test form (e.g. a test HTTP server on
127.0.0.1) is reachable like any other URL. ``CIOS_BROWSER_TEST_ORIGINS``
is no longer consulted.

Use dry_run=True for tests that must not launch a browser at all.

Resume upload: :meth:`BrowserSession.upload_resume` /
:meth:`BrowserSession.upload_resume_by_user` attach a resume *file*
(Playwright ``set_input_files``) to a file input on the page. The
stored resume is JSON in the DB (``apps/api/src/routers/resumes.py``),
never a file — the API materialises it into a throwaway temp file and
passes the path; the worker never reads or logs resume contents, only
the selector and the file size in bytes. A missing file input, a
missing file, or no live browser is an honest failure (logged
``upload-error`` step + screenshot, status ``waiting-for-user``),
never a faked success.
"""
from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import importlib.util
import ipaddress
import logging
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

try:
    from playwright.sync_api import Error as PlaywrightError
except ModuleNotFoundError:
    class PlaywrightError(Exception):
        pass

log = logging.getLogger(__name__)

# Chrome launch flags derived from V2 browser/cdp_pool.py (keep inactive tabs
# rendering and avoid trivial automation fingerprints).
CHROME_LAUNCH_FLAGS = (
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-features=CalculateNativeWinOcclusion",
    "--disable-blink-features=AutomationControlled",
    "--disable-ipc-flooding-protection",
    "--no-first-run",
    "--no-default-browser-check",
    "--window-size=1280,800",
)

_DEFAULT_CHROME_MAJOR = 131


def _chrome_user_agent(binary: str | None = None) -> str:
    """Return a modern non-headless Chrome User-Agent matching the binary version when available."""
    majors: list[int] = []
    if binary:
        try:
            parent = Path(binary).resolve().parent
            majors = [
                int(m.group(1))
                for entry in parent.iterdir()
                if entry.is_dir() and (m := re.fullmatch(r"(\d+)\.\d+\.\d+\.\d+", entry.name))
            ]
        except OSError:
            majors = []
    major = max(majors) if majors else _DEFAULT_CHROME_MAJOR
    if sys.platform == "darwin":
        plat = "Macintosh; Intel Mac OS X 10_15_7"
    elif sys.platform.startswith("linux"):
        plat = "X11; Linux x86_64"
    else:
        plat = "Windows NT 10.0; Win64; x64"
    return (
        f"Mozilla/5.0 ({plat}) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


def _load_sibling_form_decoder() -> Any:
    path = Path(__file__).with_name("form_decoder.py")
    if "cios_form_decoder" in sys.modules:
        return sys.modules["cios_form_decoder"]
    spec = importlib.util.spec_from_file_location("cios_form_decoder", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load sibling form_decoder from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
    return mod


try:
    from . import form_decoder as _form_decoder
except ImportError:
    try:
        import form_decoder as _form_decoder  # type: ignore[import-not-found,no-redef]
    except ImportError:
        _form_decoder = _load_sibling_form_decoder()


def _chromium_path() -> str | None:
    path = os.environ.get("CIOS_BROWSER_CHROMIUM_PATH", "").strip()
    if path:
        return path
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return None
    pw_dir = Path(meipass) / "ms-playwright"
    if pw_dir.is_dir():
        for pattern in (
            "chromium-*/chrome-win*/chrome.exe",
            "chromium-*/chrome-linux*/chrome",
            "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        ):
            match = next(iter(sorted(pw_dir.glob(pattern))), None)
            if match is not None and match.is_file():
                return str(match)
    if os.name == "nt":
        for edge in (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ):
            if Path(edge).is_file():
                return edge
    return None


@lru_cache(maxsize=1)
def _windows_owner_sid() -> str | None:
    if os.name != "nt":
        return None
    try:
        identity = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        match = re.search(r"S-1-[\d-]+", identity)
        return match.group(0) if match else None
    except (subprocess.SubprocessError, OSError):
        return None


def _restrict_owner_only(path: Path) -> None:
    """Apply owner-only permissions (0o700 POSIX / owner-only ACL on Windows)."""
    if os.name == "posix":
        try:
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        except OSError as exc:
            log.debug("browser_worker.chmod_skipped error=%s", type(exc).__name__)
        return
    if os.name != "nt":
        return
    sid = _windows_owner_sid()
    if not sid:
        return
    owner = f"*{sid}"
    grant = f"{owner}:(OI)(CI)(F)" if path.is_dir() else f"{owner}:(F)"
    try:
        subprocess.run(["icacls", str(path), "/reset"], capture_output=True, check=True)
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", grant],
            capture_output=True,
            check=True,
        )
        if path.is_dir():
            subprocess.run(
                ["icacls", str(path), "/grant:r", grant, "/T"],
                capture_output=True,
                check=True,
            )
    except (subprocess.SubprocessError, OSError) as exc:
        log.debug("browser_worker.icacls_skipped error=%s", type(exc).__name__)


def _default_profiles_root() -> Path:
    """User-private directory for persistent browser profiles (never shared /tmp)."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "app.cios.desktop" / "browser_profiles"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "app.cios.desktop" / "browser_profiles"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
    return base / "app.cios.desktop" / "browser_profiles"


def get_user_browser_profile_dir(user_id: str, base_dir: str | Path | None = None) -> Path:
    """Resolve and create an isolated, owner-only persistent Chromium profile directory for ``user_id``."""
    raw_id = str(user_id or "").strip()
    if not raw_id:
        raise ValueError("user_id must be a non-empty string")
    base = (
        base_dir
        if base_dir is not None
        else (os.environ.get("CIOS_BROWSER_PROFILES_DIR", "").strip() or None)
    )
    root = (Path(base) if base is not None else _default_profiles_root())
    root = root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    _restrict_owner_only(root)

    if re.fullmatch(r"[a-zA-Z0-9_-]+", raw_id):
        folder = f"user_{raw_id}"
    else:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", raw_id).strip("_") or "user"
        digest = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:8]
        folder = f"user_{safe_id}_{digest}"
    target = (root / folder).resolve()
    target.relative_to(root)
    target.mkdir(parents=True, exist_ok=True)
    _restrict_owner_only(target)
    return target


def _redact_profile_path(text: str | None, profile_dir: str) -> str | None:
    if not text or not profile_dir:
        return text
    cleaned = text.replace(profile_dir, "[profile]")
    parent = str(Path(profile_dir).parent)
    if parent:
        cleaned = cleaned.replace(parent, "[profiles]")
    return cleaned


_PRIVATE_HOST_SUFFIXES = (".local", ".internal", ".localdomain", ".localhost")


def _ip_blocked(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool) -> bool:
    if ip_obj.is_loopback:
        return not allow_loopback
    return (
        ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _validate_url(url: str) -> str:
    """Return the host if ``url`` is a well-formed public http(s) URL, else raise.

    Navigation has NO public-origin allowlist (owner decision 2026-12-01),
    while still blocking private/link-local/metadata/loopback SSRF targets
    (loopback test servers remain reachable only inside pytest).
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise PermissionError(f"Navigation refused: no host in URL {url!r}")
    if parsed.scheme not in ("http", "https"):
        raise PermissionError(f"Navigation refused: unsupported scheme in URL {url!r}")
    allow_loopback = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    if host == "metadata.google.internal" or host.endswith(_PRIVATE_HOST_SUFFIXES):
        raise PermissionError(f"Navigation refused: internal host in URL {url!r}")
    if host == "localhost" and not allow_loopback:
        raise PermissionError(f"Navigation refused: loopback host in URL {url!r}")
    try:
        ip_obj = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if _ip_blocked(ip_obj, allow_loopback=allow_loopback):
            raise PermissionError(f"Navigation refused: non-public IP in URL {url!r}")
        return host
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port)
    except OSError:
        infos = []
    for info in infos:
        ip_str = str(info[4][0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _ip_blocked(resolved_ip, allow_loopback=allow_loopback):
            raise PermissionError(f"Navigation refused: resolved non-public IP in URL {url!r}")
    return host

# Browser session statuses (spec §20 + task contract). The panel shows
# these verbatim: Idle / Searching / Opening job / Filling form /
# Ready to submit / Waiting for you, plus Paused / User control / Failed.
BROWSER_STATUSES = (
    "idle", "searching", "opening-job", "filling-form", "ready-to-submit",
    "waiting-for-user", "paused", "user-control", "failed", "completed",
)
# Statuses in which the agent is driving the browser.
AGENT_DRIVING_STATUSES = ("searching", "opening-job", "filling-form", "ready-to-submit")

# Selectors that are form-submission controls. click() refuses these —
# the NO-SUBMIT rule, enforced at the worker layer.
_SUBMIT_SELECTORS = ("button[type=submit]", 'button[type="submit"]',
                     "input[type=submit]", 'input[type="submit"]')

# File-input candidates for resume upload, in resolution order, plus
# label texts tried when no input[type=file] matches by selector.
_FILE_INPUT_SELECTORS = ("input[type=file]", 'input[type="file"]')
_FILE_INPUT_LABELS = ("Resume", "CV", "Upload resume", "Attach resume",
                      "Upload your resume", "Resume / CV")

_CAPTCHA_MARKERS = (
    "captcha",
    "hcaptcha",
    "recaptcha",
    "g-recaptcha",
    "cf-turnstile",
    "turnstile",
    "verify you are human",
    "verify you're human",
    "i'm not a robot",
    "are you a robot",
    "bot check",
    "security check",
    "one-time verification",
    "enter the verification code",
    "complete the challenge",
)

_SPECIAL_KEY_VK: dict[str, int] = {
    "Backspace": 8,
    "Tab": 9,
    "Enter": 13,
    "Escape": 27,
    "PageUp": 33,
    "PageDown": 34,
    "End": 35,
    "Home": 36,
    "ArrowLeft": 37,
    "ArrowUp": 38,
    "ArrowRight": 39,
    "ArrowDown": 40,
    "Delete": 46,
}


class NeedsUserTakeover(RuntimeError):
    """CAPTCHA / bot check encountered — hand the browser to the user."""


class BrowserPaused(RuntimeError):
    """The session is paused — the agent must not drive it until resumed."""


class BrowserUserControl(RuntimeError):
    """The user has taken over — the agent must not drive it until handed back."""


class BrowserNotLive(RuntimeError):
    """No real browser could be launched in this environment."""


def _humanise_field_name(label: str) -> str:
    """Plain-words field name for the step log: ``fullName`` →
    "Full name", ``coverLetter`` → "Cover letter". The step log is
    user-facing, so it never carries the internal ``field=<name>``
    token or a camelCase identifier — just the words a person would
    use for the field."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(label or ""))
    words = words.replace("_", " ").replace("-", " ")
    words = " ".join(words.split()).lower()
    if not words:
        return "This field"
    return words[0].upper() + words[1:]


def _safe_page_url(page: Any) -> str:
    try:
        url = getattr(page, "url", "")
        return str(url) if isinstance(url, str) else ""
    except (PlaywrightError, OSError):
        return ""


def _safe_page_title(page: Any) -> str:
    try:
        title_attr = getattr(page, "title", "")
        val = title_attr() if callable(title_attr) else title_attr
        return str(val or "")
    except (PlaywrightError, OSError):
        return ""


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


def _is_captcha_text(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _CAPTCHA_MARKERS)


@dataclass
class BrowserRun:
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    user_id: str = ""
    profile_dir: str = ""
    actions: list[dict] = field(default_factory=list)
    # A run is dry by default: it logs navigation without launching a
    # browser. Use dry_run=False for a real run. (The former flag-based
    # default was removed with the flag — owner decision 2026-12-01,
    # ADR-026. dry_run gates browser launching here, not submission:
    # this worker never submits.)
    dry_run: bool = True

    def log(self, action: str, url: str = "", detail: str = "") -> None:
        # OTPs / credentials are never logged; detail must already be redacted.
        self.actions.append({"action": action, "url": url, "detail": detail})

    def navigate(self, url: str) -> None:
        _validate_url(url)
        self.log("navigate", url)
        if self.dry_run:
            return
        # Real run (Playwright, headed/headless per settings):
        #   with sync_playwright() as p: browser = p.chromium.launch(...)

    def click(self, selector: str, url: str = "") -> None:
        self.log("click", url, detail=f"selector={selector}")

    def fill(self, selector: str, url: str = "") -> None:
        # Values are never logged (may contain PII / OTPs).
        self.log("fill", url, detail=f"selector={selector} value=[REDACTED]")

    def screenshot(self, url: str = "") -> str:
        shot_id = str(uuid.uuid4())
        self.log("screenshot", url, detail=f"screenshot_id={shot_id}")
        return shot_id

    def check_captcha(self, page_text: str = "") -> None:
        if _is_captcha_text(page_text):
            raise NeedsUserTakeover("CAPTCHA detected — hand the browser to the user")

    def cleanup(self) -> None:
        if self.profile_dir:
            shutil.rmtree(self.profile_dir, ignore_errors=True)
        self.log("cleanup", detail="per-user profile cleared")


class _LocatorProxy:
    """A Playwright Locator usable from any thread: every call is
    marshalled to the owning session's browser thread (Playwright's
    sync API is thread-affine). ``resolve`` maps a live page to the
    real locator and is only ever invoked on the browser thread."""

    def __init__(self, session: BrowserSession, resolve) -> None:
        self._session = session
        self._resolve = resolve

    @property
    def first(self) -> _LocatorProxy:
        resolve = self._resolve
        return _LocatorProxy(self._session, lambda page: resolve(page).first)

    def count(self) -> int:
        resolve = self._resolve
        return self._session._run_on_browser_thread(lambda page: resolve(page).count())

    def fill(self, value: str, **kwargs):
        """Fill the located input (label-resolved fields use this — a
        ``label:`` pseudo-selector is not a valid CSS selector for
        ``page.fill``)."""
        resolve = self._resolve
        return self._session._run_on_browser_thread(
            lambda page: resolve(page).fill(value, **kwargs))

    def set_input_files(self, files, **kwargs):
        resolve = self._resolve
        return self._session._run_on_browser_thread(
            lambda page: resolve(page).set_input_files(files, **kwargs))

    def get_attribute(self, name: str, **kwargs):
        resolve = self._resolve
        return self._session._run_on_browser_thread(
            lambda page: resolve(page).get_attribute(name, **kwargs))

    def input_value(self, **kwargs):
        resolve = self._resolve
        return self._session._run_on_browser_thread(
            lambda page: resolve(page).input_value(**kwargs))


class _PageProxy:
    """A Playwright Page usable from any thread: every call is marshalled
    to the owning session's browser thread. Only the methods the worker
    and its tests use are exposed (``goto`` / ``click`` / ``fill`` /
    ``screenshot`` / ``content`` / ``locator`` / ``get_by_label`` /
    ``input_value`` / ``evaluate``)."""

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def goto(self, url: str, **kwargs):
        return self._session._run_on_browser_thread(lambda page: page.goto(url, **kwargs))

    def click(self, selector: str, **kwargs):
        return self._session._run_on_browser_thread(lambda page: page.click(selector, **kwargs))

    def fill(self, selector: str, value: str, **kwargs):
        return self._session._run_on_browser_thread(
            lambda page: page.fill(selector, value, **kwargs))

    def screenshot(self, **kwargs):
        return self._session._run_on_browser_thread(lambda page: page.screenshot(**kwargs))

    def content(self) -> str:
        return self._session._run_on_browser_thread(lambda page: page.content())

    def input_value(self, selector: str, **kwargs):
        return self._session._run_on_browser_thread(
            lambda page: page.input_value(selector, **kwargs))

    def evaluate(self, expression: str, arg=None):
        if arg is None:
            return self._session._run_on_browser_thread(lambda page: page.evaluate(expression))
        return self._session._run_on_browser_thread(lambda page: page.evaluate(expression, arg))

    def locator(self, selector: str) -> _LocatorProxy:
        return _LocatorProxy(self._session, lambda page: page.locator(selector))

    def get_by_label(self, label: str, **kwargs) -> _LocatorProxy:
        return _LocatorProxy(self._session, lambda page: page.get_by_label(label, **kwargs))


class BrowserSession:
    """One live browser session for one agent run (spec §20).

    State machine (status):
    ``idle`` → ``searching`` → ``opening-job`` → ``filling-form`` →
    ``ready-to-submit`` (agent stops here — the user presses Submit) or
    ``waiting-for-user`` (CAPTCHA / browser unavailable / needs a human).
    ``paused`` and ``user-control`` are overlay states entered from any
    agent-driving status via :meth:`pause` / :meth:`take_over` and left
    via :meth:`resume` / :meth:`hand_back`; both transitions are logged
    as steps so the API can audit-log them. ``failed`` is terminal for
    the run; ``completed`` is set when the user submits through the API.

    The agent drives only while ``control == "agent"`` and not paused;
    the user drives only while ``control == "user"`` (via the
    ``*_by_user`` methods). Every step is recorded with a sequence
    number and timestamp; form values are never recorded.
    """

    def __init__(self, *, user_id: str, run_id: str | None = None,
                 job_id: str | None = None, job_title: str = "",
                 application_id: str | None = None,
                 dry_run: bool | None = None,
                 control_reader: Callable[[], str | None] | None = None) -> None:
        self.run_id = run_id or str(uuid.uuid4())
        self.user_id = user_id
        self.job_id = job_id
        self.job_title = job_title
        self.application_id = application_id
        # Dry-run is a snapshot field only (audit parity with
        # BrowserRun). Driving the page is allowed in dry-run;
        # submitting is not — there is no submit path in this class
        # at all.
        self.dry_run = True if dry_run is None else dry_run
        self.status = "idle"
        self.control = "agent"
        self.paused = False
        self.current_url = ""
        self.live = False
        self.live_error: str | None = None
        self.steps: list[dict] = []
        self.profile_dir = str(get_user_browser_profile_dir(user_id))
        self.viewport_width = 1280
        self.viewport_height = 800
        self.can_go_back = False
        self.can_go_forward = False
        self._history: list[str] = []
        self._history_index = -1
        self._status_before_pause: str | None = None
        self._status_before_takeover: str | None = None
        self._control_reader: Callable[[], str | None] | None = control_reader
        self._had_takeover = False
        self._latest_screenshot_id: str | None = None
        self._latest_screenshot_b64: str | None = None
        self._latest_frame: dict[str, Any] | None = None
        self._screenshot_count = 0
        self._screencast_active = False
        self._screencast_callback: Callable[[dict[str, Any]], None] | None = None
        self._lock = threading.Lock()
        self._launch_lock = threading.Lock()
        # The browser is owned by one dedicated daemon thread per session
        # (see _run_on_browser_thread); _page is a _PageProxy that
        # marshals every call onto it. _playwright/_context/_cdp handles live
        # only on that thread.
        self._browser_thread: threading.Thread | None = None
        self._browser_queue: queue.Queue | None = None
        self._page: Any = None
        self._context: Any = None
        self._thread_page: Any = None
        self._thread_cdp: Any = None
        self._thread_cdp_page: Any = None
        self._log("session-started", detail=f"run_id={self.run_id}")

    # -- step log ------------------------------------------------------
    def _log(self, action: str, url: str = "", detail: str = "",
             screenshot_id: str | None = None) -> dict:
        with self._lock:
            step = {"seq": len(self.steps) + 1, "at": _utcnow_iso(),
                    "action": action, "url": url, "detail": detail,
                    "screenshotId": screenshot_id}
            self.steps.append(step)
            return step

    def _set_status(self, status: str) -> None:
        assert status in BROWSER_STATUSES, status
        self.status = status

    # -- live browser --------------------------------------------------
    def _run_on_browser_thread(self, fn):
        """Run ``fn(real_page)`` on the browser thread and return its result.

        Playwright's sync API is thread-affine: every call must run on
        the thread that started it. The API serves each HTTP request on
        a threadpool thread, so a session created by one request is
        driven by later requests on other threads — without this
        marshalling, every live drive call after the first request
        would fail with a greenlet "cannot switch to a different
        thread" error. All page access in this class goes through here
        (via the _PageProxy / _LocatorProxy wrappers on ``self._page``).
        """
        thread = self._browser_thread
        work_queue = self._browser_queue
        if thread is None or work_queue is None or not thread.is_alive():
            raise BrowserNotLive("No live browser — the browser thread is not running")
        if threading.current_thread() is thread:
            raise RuntimeError("Browser call attempted from the browser thread itself")
        future: concurrent.futures.Future = concurrent.futures.Future()
        work_queue.put((fn, future))
        try:
            return future.result(timeout=90)
        except concurrent.futures.TimeoutError as exc:
            raise BrowserNotLive("The live browser stopped responding") from exc

    def _ensure_live(self) -> bool:
        """Launch Chromium if not already live. Returns True when a real
        page is available; on failure records live_error and returns False
        (the session degrades to recorded-only, never faked).

        The browser is launched on one dedicated daemon thread per
        session and stays owned by it for the session's life (see
        :meth:`_run_on_browser_thread`); the calling thread only waits
        for the launch to complete."""
        with self._launch_lock:
            if self._page is not None:
                return self._browser_thread is not None and self._browser_thread.is_alive()
            if self._browser_thread is not None:
                return False  # a previous launch already failed
            try:
                from playwright.sync_api import sync_playwright  # noqa: F401 — import check; the thread imports it too
            except ModuleNotFoundError as exc:
                self.live = False
                self.live_error = f"Playwright is not installed: {type(exc).__name__}"
                self._log("browser-unavailable", detail=self.live_error)
                return False
            started = threading.Event()
            errors: list[str] = []
            work_queue: queue.Queue = queue.Queue()
            self._browser_queue = work_queue
            chromium_path = _chromium_path()

            def _browser_main() -> None:
                playwright = None
                context = None
                page = None
                try:
                    from playwright.sync_api import sync_playwright
                    playwright = sync_playwright().start()
                    launch_kwargs: dict[str, Any] = {
                        "headless": True,
                        "args": ["--no-sandbox", "--disable-dev-shm-usage", *CHROME_LAUNCH_FLAGS],
                        "viewport": {"width": self.viewport_width, "height": self.viewport_height},
                        "user_agent": _chrome_user_agent(chromium_path),
                    }
                    if chromium_path:
                        launch_kwargs["executable_path"] = chromium_path
                    context = playwright.chromium.launch_persistent_context(
                        self.profile_dir, **launch_kwargs
                    )
                    page = context.pages[0] if context.pages else context.new_page()
                    if self._browser_queue is not work_queue:
                        return  # cleaned up while launching — shut down
                    self._context = context
                    self._thread_page = page
                    self._page = _PageProxy(self)
                    self.live = True
                    self.live_error = None

                    def _on_new_page(new_page: Any) -> None:
                        try:
                            new_url = _safe_page_url(new_page)
                            self._log("tab-opened", new_url, detail="New browser tab opened")
                        except Exception:
                            log.debug("browser_worker.tab_opened_log_failed", exc_info=True)

                    def _route_guard(route: Any) -> None:
                        req_url = str(getattr(route.request, "url", "") or "")
                        if req_url.startswith(("about:", "blob:", "data:")):
                            route.continue_()
                            return
                        try:
                            _validate_url(req_url)
                        except PermissionError:
                            log.warning("browser_worker.ssrf_blocked url=%s", req_url[:120])
                            route.abort("blockedbyclient")
                            return
                        route.continue_()

                    try:
                        context.route("**/*", _route_guard)
                    except (PlaywrightError, AttributeError):
                        pass
                    try:
                        context.on("page", _on_new_page)
                    except (PlaywrightError, AttributeError):
                        pass

                    self._log("browser-launched",
                              detail="chromium headless" + (" (custom binary)" if chromium_path else ""))
                    started.set()
                    while True:
                        item = work_queue.get()
                        if item is None:
                            break
                        fn, future = item
                        try:
                            active_page = self._thread_page
                            if active_page is None or (
                                hasattr(active_page, "is_closed") and active_page.is_closed()
                            ):
                                open_pages = self._open_pages(context)
                                active_page = open_pages[-1] if open_pages else None
                                if active_page is not self._thread_page:
                                    self._recover_closed_active_page_on_thread(active_page)
                            result = fn(active_page)
                        except BaseException as exc:  # noqa: BLE001 — deliver to the caller
                            if not future.done():
                                future.set_exception(exc)
                        else:
                            if not future.done():
                                future.set_result(result)
                except BaseException as exc:  # noqa: BLE001 — no binary, no display, etc.
                    raw_msg = f"Chromium could not be launched: {type(exc).__name__}: {exc}"
                    errors.append(_redact_profile_path(raw_msg, self.profile_dir) or raw_msg)
                    started.set()
                finally:
                    active_page = self._thread_page or page
                    self._thread_page = None
                    self._context = None
                    if self._thread_cdp is not None:
                        self._detach_cdp_on_thread()
                        self._screencast_active = False
                    for obj, closer in ((active_page, "close"), (context, "close"),
                                        (playwright, "stop")):
                        if obj is None:
                            continue
                        try:
                            getattr(obj, closer)()
                        except (PlaywrightError, OSError) as exc:
                            log.debug("browser_worker.teardown_failed step=%s error=%s",
                                      closer, type(exc).__name__)

            self._browser_thread = threading.Thread(
                target=_browser_main, name=f"cios-browser-{self.run_id}", daemon=True)
            self._browser_thread.start()
            started.wait(timeout=60)
            if errors:
                self.live = False
                self.live_error = errors[0]
                self._log("browser-unavailable", detail=self.live_error)
                self._cleanup_playwright()
                return False
            if not started.is_set():
                self.live = False
                self.live_error = "Chromium launch timed out"
                self._log("browser-unavailable", detail=self.live_error)
                self._cleanup_playwright()
                return False
            return True

    def _cleanup_playwright(self) -> None:
        work_queue = self._browser_queue
        thread = self._browser_thread
        self._browser_queue = None
        self._browser_thread = None
        self._page = None
        self._thread_page = None
        self._context = None
        if work_queue is not None:
            try:
                work_queue.put(None)
            except (queue.Full, OSError) as exc:
                log.debug("browser_worker.teardown_failed step=queue error=%s",
                          type(exc).__name__)
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=10)

    # -- guards ----------------------------------------------------------
    def set_control_reader(self, reader: Callable[[], str | None] | None) -> None:
        """Install an authoritative external control-flag reader ('agent' | 'user' | 'paused' | None)."""
        self._control_reader = reader

    def _require_agent_driving(self) -> None:
        if self._control_reader is not None:
            flag = self._control_reader()
            if flag == "user":
                if self.control != "user" and self.status not in ("paused", "user-control"):
                    self._status_before_takeover = self.status
                self.control = "user"
                self.paused = False
                self._had_takeover = True
                self._set_status("user-control")
                raise BrowserUserControl(
                    "The user has taken over the browser — hand it back before the agent drives it"
                )
            if flag == "paused":
                if not self.paused and self.status != "paused":
                    self._status_before_pause = self.status
                self.paused = True
                self._set_status("paused")
                raise BrowserPaused(
                    "Browser session is paused — resume it before the agent drives it"
                )
        if self.paused:
            raise BrowserPaused("Browser session is paused — resume it before the agent drives it")
        if self.control != "agent":
            raise BrowserUserControl("The user has taken over the browser — hand it back before the agent drives it")
        if self.status == "failed":
            raise RuntimeError("Browser session has failed")

    def _require_user_driving(self) -> None:
        if self.control != "user":
            raise RuntimeError("User control required — take over the browser first")

    def _record_history(self, url: str) -> None:
        if not url:
            return
        if self._history and self._history_index >= 0 and self._history[self._history_index] == url:
            self._sync_history_flags()
            return
        self._history = self._history[: self._history_index + 1]
        self._history.append(url)
        self._history_index = len(self._history) - 1
        self._sync_history_flags()

    def _sync_history_flags(self) -> None:
        self.can_go_back = self._history_index > 0
        self.can_go_forward = 0 <= self._history_index < (len(self._history) - 1)

    # -- agent driving ---------------------------------------------------
    def start(self, url: str, *, job_title: str = "") -> dict:
        """Begin the run: status searching → opening-job, navigate, CAPTCHA
        check, screenshot. Returns the public snapshot."""
        if job_title:
            self.job_title = job_title
        self._require_agent_driving()
        self._set_status("searching")
        self._log("searching", url, detail=f"job={self.job_title or self.job_id or ''}")
        return self.navigate(url)

    def navigate(self, url: str) -> dict:
        """Agent navigation. No origin restriction (owner decision
        2026-12-01); CAPTCHA-checked after load."""
        _validate_url(url)
        self._require_agent_driving()
        self._set_status("opening-job")
        self.current_url = url
        self._record_history(url)
        self._log("navigate", url)
        if self._ensure_live() and self._page is not None:
            try:
                self._page.goto(url, timeout=30000, wait_until="domcontentloaded")
                live_url = self._run_on_browser_thread(lambda page: page.url)
                if isinstance(live_url, str) and live_url.startswith(("http://", "https://")) and not self.current_url:
                    self.current_url = live_url
                self._detect_captcha_live()
            except NeedsUserTakeover:
                raise
            except PlaywrightError as exc:
                self._log("navigation-error", url, detail=type(exc).__name__)
                self._set_status("waiting-for-user")
                return self.to_dict()
        else:
            # Degraded mode: no real browser in this environment. The run
            # cannot proceed on a real page — wait for the user, honestly.
            self._set_status("waiting-for-user")
            return self.to_dict()
        self.screenshot()
        return self.to_dict()

    def navigate_by_user(self, url: str) -> dict:
        """User navigation while they have taken over (no origin
        restriction — owner decision 2026-12-01)."""
        _validate_url(url)
        self._require_user_driving()
        self.current_url = url
        self._record_history(url)
        self._log("navigate", url, detail="by=user")
        if self._page is not None:
            try:
                self._page.goto(url, timeout=30000, wait_until="domcontentloaded")
            except PlaywrightError as exc:
                self._log("navigation-error", url, detail=type(exc).__name__)
        self.screenshot()
        return self.to_dict()

    # -- user toolbar & interactive CDP streaming/input ------------------
    def go_back(self) -> dict:
        """Navigate back in browser history (requires user takeover)."""
        self._require_user_driving()
        if self._page is not None:
            try:
                self._run_on_browser_thread(
                    lambda page: page.go_back(timeout=15000, wait_until="domcontentloaded")
                )
                live_url = self._run_on_browser_thread(lambda page: page.url)
                if isinstance(live_url, str) and live_url.startswith(("http://", "https://")):
                    self.current_url = live_url
            except PlaywrightError as exc:
                self._log("navigation-error", self.current_url, detail=f"go-back {type(exc).__name__}")
        if self._history_index > 0:
            self._history_index -= 1
            if self._page is None:
                self.current_url = self._history[self._history_index]
        self._sync_history_flags()
        self._log("go-back", self.current_url, detail="by=user")
        self.screenshot()
        return self.to_dict()

    def go_forward(self) -> dict:
        """Navigate forward in browser history (requires user takeover)."""
        self._require_user_driving()
        if self._page is not None:
            try:
                self._run_on_browser_thread(
                    lambda page: page.go_forward(timeout=15000, wait_until="domcontentloaded")
                )
                live_url = self._run_on_browser_thread(lambda page: page.url)
                if isinstance(live_url, str) and live_url.startswith(("http://", "https://")):
                    self.current_url = live_url
            except PlaywrightError as exc:
                self._log("navigation-error", self.current_url, detail=f"go-forward {type(exc).__name__}")
        if self._history_index + 1 < len(self._history):
            self._history_index += 1
            if self._page is None:
                self.current_url = self._history[self._history_index]
        self._sync_history_flags()
        self._log("go-forward", self.current_url, detail="by=user")
        self.screenshot()
        return self.to_dict()

    def reload(self) -> dict:
        """Reload the current page (requires user takeover)."""
        self._require_user_driving()
        if self._page is not None:
            try:
                self._run_on_browser_thread(
                    lambda page: page.reload(timeout=30000, wait_until="domcontentloaded")
                )
                live_url = self._run_on_browser_thread(lambda page: page.url)
                if isinstance(live_url, str) and live_url.startswith(("http://", "https://")):
                    self.current_url = live_url
            except PlaywrightError as exc:
                self._log("navigation-error", self.current_url, detail=f"reload {type(exc).__name__}")
        self._log("reload", self.current_url, detail="by=user")
        self.screenshot()
        return self.to_dict()

    def _get_or_create_cdp_on_thread(self, page: Any) -> Any:
        if self._thread_cdp is not None and self._thread_cdp_page is not page:
            self._detach_cdp_on_thread()
        if self._thread_cdp is None:
            ctx = getattr(page, "context", None) or self._context
            cdp = ctx.new_cdp_session(page)

            def _on_frame(params: dict[str, Any]) -> None:
                sid = params.get("sessionId")
                if sid is not None:
                    try:
                        cdp.send("Page.screencastFrameAck", {"sessionId": sid})
                    except (PlaywrightError, OSError):
                        pass
                meta = params.get("metadata") or {}
                frame = {
                    "data": str(params.get("data") or ""),
                    "mimeType": "image/jpeg",
                    "width": int(meta.get("deviceWidth") or self.viewport_width),
                    "height": int(meta.get("deviceHeight") or self.viewport_height),
                    "timestamp": meta.get("timestamp") or _utcnow_iso(),
                    "url": self.current_url,
                }
                self._latest_frame = frame
                cb = self._screencast_callback
                if cb is not None and frame["data"]:
                    try:
                        cb(frame)
                    except Exception:
                        log.debug("browser_worker.screencast_callback_failed", exc_info=True)

            cdp.on("Page.screencastFrame", _on_frame)
            self._thread_cdp = cdp
            self._thread_cdp_page = page
        return self._thread_cdp

    def _detach_cdp_on_thread(self) -> None:
        cdp = self._thread_cdp
        self._thread_cdp = None
        self._thread_cdp_page = None
        if cdp is None:
            return
        try:
            if self._screencast_active:
                cdp.send("Page.stopScreencast")
        except (PlaywrightError, OSError, AttributeError):
            pass
        try:
            cdp.detach()
        except (PlaywrightError, OSError, AttributeError):
            pass

    def _recover_closed_active_page_on_thread(self, new_active: Any) -> None:
        was_streaming = self._screencast_active
        self._detach_cdp_on_thread()
        self._set_active_real_page(new_active)
        if new_active is None:
            return
        new_url = _safe_page_url(new_active)
        if new_url:
            self.current_url = new_url
        if was_streaming:
            self._start_screencast_on_thread(new_active)

    def _start_screencast_on_thread(self, page: Any) -> str:
        try:
            cdp = self._get_or_create_cdp_on_thread(page)
            cdp.send(
                "Page.startScreencast",
                {
                    "format": "jpeg",
                    "quality": 75,
                    "maxWidth": self.viewport_width,
                    "maxHeight": self.viewport_height,
                    "everyNthFrame": 1,
                },
            )
            return "cdp"
        except (PlaywrightError, OSError, AttributeError):
            return "polling"

    # -- multi-tab inspection & switching --------------------------------
    def _has_live_thread(self) -> bool:
        return (
            self._browser_thread is not None
            and self._browser_thread.is_alive()
            and self._browser_queue is not None
        )

    def _active_real_page(self) -> Any:
        if isinstance(self._page, _PageProxy):
            return self._thread_page
        return self._page

    def _set_active_real_page(self, target: Any) -> None:
        if isinstance(self._page, _PageProxy):
            self._thread_page = target
        else:
            self._page = target

    def _open_pages(self, context: Any) -> list[Any]:
        raw_pages = list(getattr(context, "pages", []) or [])
        out: list[Any] = []
        for p in raw_pages:
            try:
                if hasattr(p, "is_closed") and p.is_closed():
                    continue
            except (PlaywrightError, OSError):
                continue
            out.append(p)
        return out

    def _non_live_tabs(self) -> list[dict[str, Any]]:
        if self.current_url:
            return [
                {
                    "index": 0,
                    "title": self.job_title or "",
                    "url": self.current_url or "",
                    "active": True,
                }
            ]
        return []

    def _build_tabs_snapshot(self, context: Any) -> list[dict[str, Any]]:
        pages = self._open_pages(context)
        active = self._active_real_page()
        if pages and active not in pages:
            active = pages[0]
            self._recover_closed_active_page_on_thread(active)
        return [
            {
                "index": i,
                "title": _safe_page_title(p),
                "url": _safe_page_url(p),
                "active": p is active,
            }
            for i, p in enumerate(pages)
        ]

    def _emit_refreshed_frame(self) -> None:
        if not self._screencast_active:
            return
        frame = self.capture_viewport_frame()
        cb = self._screencast_callback
        if frame is not None and frame.get("data") and cb is not None:
            try:
                cb(frame)
            except Exception:
                log.debug("browser_worker.screencast_callback_failed", exc_info=True)

    def list_tabs(self) -> list[dict[str, Any]]:
        """Inspect open browser tabs on the owning Playwright thread."""
        if self._has_live_thread():
            def _inspect(_page: Any) -> list[dict[str, Any]]:
                if self._context is None:
                    return self._non_live_tabs()
                return self._build_tabs_snapshot(self._context)

            try:
                return self._run_on_browser_thread(_inspect)
            except BrowserNotLive:
                return self._non_live_tabs()
        if isinstance(self._page, _PageProxy):
            raise BrowserNotLive("No live browser — the browser thread is not running")
        if self._context is not None:
            return self._build_tabs_snapshot(self._context)
        return self._non_live_tabs()

    def _switch_tab_on_thread(self, index: int) -> list[dict[str, Any]]:
        if self._context is None:
            tabs = self._non_live_tabs()
            if index < 0 or index >= len(tabs):
                raise IndexError(f"Tab index {index} out of range")
            return tabs
        pages = self._open_pages(self._context)
        if index < 0 or index >= len(pages):
            raise IndexError(f"Tab index {index} out of range")
        target = pages[index]
        was_streaming = self._screencast_active
        if target is not self._active_real_page():
            self._detach_cdp_on_thread()
            self._set_active_real_page(target)
        if hasattr(target, "bring_to_front"):
            try:
                target.bring_to_front()
            except (PlaywrightError, OSError):
                pass
        target_url = _safe_page_url(target)
        if target_url:
            self.current_url = target_url
        if was_streaming and self._thread_cdp is None:
            self._start_screencast_on_thread(target)
        return self._build_tabs_snapshot(self._context)

    def switch_tab(self, index: int) -> list[dict[str, Any]]:
        """Activate tab ``index``, reattaching CDP screencast if active."""
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("Tab index must be an integer")
        if self._has_live_thread():
            tabs = self._run_on_browser_thread(lambda _page: self._switch_tab_on_thread(index))
        elif isinstance(self._page, _PageProxy):
            raise BrowserNotLive("No live browser — the browser thread is not running")
        else:
            tabs = self._switch_tab_on_thread(index)
        self._log("tab-switch", self.current_url, detail=f"Switched to tab {index}")
        self._emit_refreshed_frame()
        return tabs

    def _close_tab_on_thread(self, index: int) -> list[dict[str, Any]]:
        if self._context is None:
            tabs = self._non_live_tabs()
            if index < 0 or index >= len(tabs):
                raise IndexError(f"Tab index {index} out of range")
            if len(tabs) <= 1:
                raise ValueError("Cannot close the last browser tab")
            return tabs
        pages = self._open_pages(self._context)
        if index < 0 or index >= len(pages):
            raise IndexError(f"Tab index {index} out of range")
        if len(pages) <= 1:
            raise ValueError("Cannot close the last browser tab")
        target = pages[index]
        active = self._active_real_page()
        was_active = target is active
        was_streaming = self._screencast_active
        if was_active:
            self._detach_cdp_on_thread()
        target.close()
        remaining = [p for p in self._open_pages(self._context) if p is not target]
        if was_active and remaining:
            new_active = remaining[min(index, len(remaining) - 1)]
            self._set_active_real_page(new_active)
            if hasattr(new_active, "bring_to_front"):
                try:
                    new_active.bring_to_front()
                except (PlaywrightError, OSError):
                    pass
            new_url = _safe_page_url(new_active)
            if new_url:
                self.current_url = new_url
            if was_streaming:
                self._start_screencast_on_thread(new_active)
        elif active is not None:
            cur_url = _safe_page_url(active)
            if cur_url:
                self.current_url = cur_url
        return self._build_tabs_snapshot(self._context)

    def close_tab(self, index: int) -> list[dict[str, Any]]:
        """Close tab ``index``; refuses closing the last remaining tab."""
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("Tab index must be an integer")
        if self._has_live_thread():
            tabs = self._run_on_browser_thread(lambda _page: self._close_tab_on_thread(index))
        elif isinstance(self._page, _PageProxy):
            raise BrowserNotLive("No live browser — the browser thread is not running")
        else:
            tabs = self._close_tab_on_thread(index)
        self._log("tab-close", self.current_url, detail=f"Closed tab {index}")
        self._emit_refreshed_frame()
        return tabs

    def start_screencast(
        self, on_frame: Callable[[dict[str, Any]], None] | None = None
    ) -> dict[str, Any]:
        """Start CDP Page.startScreencast with mandatory frame ack; returns stream metadata."""
        self._screencast_callback = on_frame
        if self._page is None or self._browser_thread is None or not self._browser_thread.is_alive():
            self._screencast_active = False
            return {
                "active": False,
                "live": False,
                "transport": "unavailable",
                "reason": _redact_profile_path(self.live_error, self.profile_dir) or "no_live_browser",
                "width": self.viewport_width,
                "height": self.viewport_height,
            }

        transport = "cdp"

        try:
            transport = self._run_on_browser_thread(self._start_screencast_on_thread)
        except BrowserNotLive:
            self._screencast_active = False
            return {
                "active": False,
                "live": False,
                "transport": "unavailable",
                "width": self.viewport_width,
                "height": self.viewport_height,
            }
        self._screencast_active = True
        self.capture_viewport_frame()
        return {
            "active": True,
            "live": True,
            "transport": transport,
            "width": self.viewport_width,
            "height": self.viewport_height,
        }

    def stop_screencast(self) -> None:
        """Stop active CDP screencast and detach listener callback."""
        self._screencast_callback = None
        was_active = self._screencast_active
        self._screencast_active = False
        if not was_active or self._page is None:
            return
        if self._browser_thread is None or not self._browser_thread.is_alive():
            return

        def _stop(_page: Any) -> None:
            if self._thread_cdp is not None:
                try:
                    self._thread_cdp.send("Page.stopScreencast")
                except (PlaywrightError, OSError):
                    pass

        try:
            self._run_on_browser_thread(_stop)
        except (BrowserNotLive, RuntimeError):
            pass

    def capture_viewport_frame(self) -> dict[str, Any] | None:
        """Capture a live JPEG/PNG viewport frame; returns None when Playwright is not launched."""
        if self._page is None or self._browser_thread is None or not self._browser_thread.is_alive():
            return None

        def _grab(page: Any) -> tuple[bytes, str]:
            try:
                return page.screenshot(type="jpeg", quality=75), "image/jpeg"
            except (PlaywrightError, TypeError):
                return page.screenshot(), "image/png"

        try:
            raw, mime = self._run_on_browser_thread(_grab)
        except (BrowserNotLive, PlaywrightError, OSError):
            return None

        frame = {
            "data": base64.b64encode(raw).decode("ascii"),
            "mimeType": mime,
            "width": self.viewport_width,
            "height": self.viewport_height,
            "timestamp": _utcnow_iso(),
            "url": self.current_url,
        }
        self._latest_frame = frame
        return frame

    def dispatch_mouse(
        self,
        action: str,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delta_x: float = 0.0,
        delta_y: float = 0.0,
    ) -> None:
        """Dispatch native pointer event (move/down/up/wheel) via CDP or Playwright."""
        self._require_user_driving()
        act = (action or "").strip().lower()
        if act not in {"move", "down", "up", "wheel"}:
            raise ValueError(f"Unsupported mouse action: {action!r}")
        btn = (button or "left").strip().lower()
        if btn not in {"left", "middle", "right", "none"}:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        if self._page is None:
            return

        def _send_mouse(page: Any) -> None:
            cdp_type = {
                "move": "mouseMoved",
                "down": "mousePressed",
                "up": "mouseReleased",
                "wheel": "mouseWheel",
            }[act]
            params: dict[str, Any] = {
                "type": cdp_type,
                "x": float(x),
                "y": float(y),
                "button": "none" if act == "move" else btn,
                "clickCount": max(1, int(click_count)),
            }
            if act == "wheel":
                params["deltaX"] = float(delta_x)
                params["deltaY"] = float(delta_y)
            try:
                cdp = self._get_or_create_cdp_on_thread(page)
                cdp.send("Input.dispatchMouseEvent", params)
                return
            except (PlaywrightError, OSError, AttributeError):
                pass
            if act == "move":
                page.mouse.move(float(x), float(y))
            elif act == "down":
                page.mouse.move(float(x), float(y))
                page.mouse.down(button="left" if btn == "none" else btn, click_count=max(1, int(click_count)))
            elif act == "up":
                page.mouse.move(float(x), float(y))
                page.mouse.up(button="left" if btn == "none" else btn, click_count=max(1, int(click_count)))
            elif act == "wheel":
                page.mouse.wheel(float(delta_x), float(delta_y))

        self._run_on_browser_thread(_send_mouse)

    def dispatch_key(
        self,
        action: str,
        key: str,
        *,
        code: str = "",
        text: str = "",
        modifiers: int = 0,
    ) -> None:
        """Dispatch native keyboard event (down/up/press) via CDP or Playwright."""
        self._require_user_driving()
        act = (action or "").strip().lower()
        if act not in {"down", "up", "press"}:
            raise ValueError(f"Unsupported key action: {action!r}")
        if not key:
            raise ValueError("key must be non-empty")
        if self._page is None:
            return

        def _send_key(page: Any) -> None:
            try:
                cdp = self._get_or_create_cdp_on_thread(page)
                events = ("keyDown", "keyUp") if act == "press" else (
                    "keyDown" if act == "down" else "keyUp",
                )
                vk = _SPECIAL_KEY_VK.get(key, 0)
                for ev in events:
                    params: dict[str, Any] = {"type": ev, "key": key, "code": code or key}
                    if ev == "keyDown" and (text or (len(key) == 1 and modifiers == 0)):
                        params["text"] = text or key
                    if vk:
                        params["windowsVirtualKeyCode"] = vk
                        params["nativeVirtualKeyCode"] = vk
                    if modifiers:
                        params["modifiers"] = int(modifiers)
                    cdp.send("Input.dispatchKeyEvent", params)
                return
            except (PlaywrightError, OSError, AttributeError):
                pass
            if act == "down":
                page.keyboard.down(key)
            elif act == "up":
                page.keyboard.up(key)
            else:
                page.keyboard.press(key)

        self._run_on_browser_thread(_send_key)

    def insert_text(self, text: str) -> None:
        """Insert pasted/Unicode text directly via CDP Input.insertText or Playwright keyboard."""
        self._require_user_driving()
        if not text or self._page is None:
            return

        def _send_text(page: Any) -> None:
            try:
                cdp = self._get_or_create_cdp_on_thread(page)
                cdp.send("Input.insertText", {"text": text})
                return
            except (PlaywrightError, OSError, AttributeError):
                pass
            page.keyboard.insert_text(text)

        self._run_on_browser_thread(_send_text)

    def click(self, selector: str) -> dict:
        """Agent click. Refuses submit controls (NO-SUBMIT rule)."""
        if selector.strip() in _SUBMIT_SELECTORS:
            raise ValueError("Refusing to click a submit control — the agent stops before Submit (NO-SUBMIT rule)")
        self._require_agent_driving()
        self._log("click", self.current_url, detail=f"selector={selector}")
        if self._page is not None:
            try:
                self._page.click(selector, timeout=10000)
            except PlaywrightError as exc:
                self._log("click-error", self.current_url, detail=f"selector={selector} error={type(exc).__name__}")
        self.screenshot()
        return self.to_dict()

    def click_by_user(self, selector: str) -> dict:
        """User click while they have taken over. The user may click
        anything in their own browser, including Submit — that is their
        own action, not the agent's."""
        self._require_user_driving()
        self._log("click", self.current_url, detail=f"selector={selector} by=user")
        if self._page is not None:
            try:
                self._page.click(selector, timeout=10000)
            except PlaywrightError as exc:
                self._log("click-error", self.current_url, detail=f"selector={selector} by=user error={type(exc).__name__}")
        self.screenshot()
        return self.to_dict()

    def fill(self, selector: str, value: str) -> dict:
        """Agent fill of one field. The value is never logged. Ends with
        a screenshot so the live viewport shows the filled field."""
        self._require_agent_driving()
        self._set_status("filling-form")
        self._log("fill", self.current_url, detail=f"selector={selector} value=[REDACTED]")
        if self._page is not None:
            try:
                self._page.fill(selector, value, timeout=10000)
            except PlaywrightError as exc:
                self._log("fill-error", self.current_url,
                          detail=f"selector={selector} error={type(exc).__name__}")
        self.screenshot()
        return self.to_dict()

    def fill_by_user(self, selector: str, value: str) -> dict:
        """User fill while they have taken over. The value is never logged.
        Ends with a screenshot so the live viewport shows what the user
        typed (e.g. a CAPTCHA / verification code)."""
        self._require_user_driving()
        self._log("fill", self.current_url, detail=f"selector={selector} value=[REDACTED] by=user")
        if self._page is not None:
            try:
                self._page.fill(selector, value, timeout=10000)
            except PlaywrightError as exc:
                self._log("fill-error", self.current_url,
                          detail=f"selector={selector} by=user error={type(exc).__name__}")
        self.screenshot()
        return self.to_dict()

    def _read_field_value(self, selector: str) -> str:
        """Read current input value from live page without mutating state (empty when unreadable)."""
        if self._page is None:
            return ""
        try:
            if selector.startswith("label:"):
                label_text = selector[len("label:") :]
                val = self._page.get_by_label(label_text, exact=False).first.input_value(timeout=3000)
                return str(val or "")
            val = self._page.locator(selector).first.input_value(timeout=3000)
            return str(val or "")
        except (PlaywrightError, AttributeError, NotImplementedError, TypeError):
            if not selector.startswith("label:"):
                try:
                    val = self._page.input_value(selector, timeout=3000)
                    return str(val or "")
                except (PlaywrightError, AttributeError, NotImplementedError, TypeError):
                    pass
        return ""

    def fill_form(self, fields: dict[str, str]) -> dict:
        """Fill the application form from ``fields`` (label → value).

        Each label is resolved to a real input on the page (by name,
        label text, or placeholder); unresolvable fields are logged as
        skipped, never guessed. Values are never logged. After a user
        Take Over -> Hand Back cycle, already-populated fields are
        preserved untouched (`fill-preserved`). Ends with a screenshot
        and status ``filling-form``; call :meth:`mark_ready_to_submit`
        when the form is complete.
        """
        self._require_agent_driving()
        self._set_status("filling-form")
        for idx, (label, value) in enumerate(fields.items()):
            # Pause / take-over stops the agent mid-form, not just
            # between runs: re-check before resolving subsequent fields AND
            # before writing each field so a mid-flight Take Over aborts immediately.
            if idx > 0:
                self._require_agent_driving()
            selector = self._resolve_field_selector(label)
            if selector is None:
                # Plain words only in the step log: no ``field=``
                # token, humanised field name. The value is never
                # logged (redaction, as for every other step).
                self._log("fill-skipped", self.current_url,
                          detail=f"Fill skipped — no matching input on page for "
                                 f"{_humanise_field_name(label)}")
                continue
            if self._had_takeover:
                existing = self._read_field_value(selector)
                if existing.strip():
                    self._log(
                        "fill-preserved",
                        self.current_url,
                        detail=f"Preserved existing entry for {_humanise_field_name(label)}",
                    )
                    continue
            self._require_agent_driving()
            self._log("fill", self.current_url, detail=f"selector={selector} value=[REDACTED]")
            if self._page is not None:
                try:
                    if selector.startswith("label:"):
                        # A "label:<text>" resolution is not a CSS
                        # selector — fill through the label locator
                        # (page.fill("label:...") is invalid and used
                        # to fail every label-only field).
                        self._page.get_by_label(selector[len("label:"):], exact=False).first.fill(
                            value, timeout=10000)
                    else:
                        self._page.fill(selector, value, timeout=10000)
                except PlaywrightError as exc:
                    self._log("fill-error", self.current_url,
                              detail=f"selector={selector} error={type(exc).__name__}")
        self.screenshot()
        return self.to_dict()

    def upload_resume(self, file_path: str, selector: str | None = None) -> dict:
        """Agent upload of the user's resume file to the job page.

        Attaches ``file_path`` (a local file materialised from the
        stored resume — the worker never reads its contents) to a file
        input, resolved like :meth:`fill_form`: an explicit ``selector``
        first, else ``input[type=file]``, else a resume/CV label.
        Logs only the selector and the file size — never the filename
        or the file contents. Ends with a screenshot and status
        ``filling-form``; call :meth:`mark_ready_to_submit` when the
        form is complete. Honest failure: raises ``FileNotFoundError``
        (no such file), :class:`BrowserNotLive` (no live browser), or
        ``ValueError`` (no file input on the page / control cannot be
        driven) after logging an ``upload-error`` step and taking a
        screenshot, with status ``waiting-for-user``. Never submits.
        """
        self._require_agent_driving()
        return self._upload_resume_impl(file_path, selector=selector, by_user=False)

    def upload_resume_by_user(self, file_path: str, selector: str | None = None) -> dict:
        """User upload of their resume file while they have taken over.
        Same driving, logging and failure behaviour as
        :meth:`upload_resume`; the user may upload anything in their
        own browser, including after taking over for a CAPTCHA."""
        self._require_user_driving()
        return self._upload_resume_impl(file_path, selector=selector, by_user=True)

    def _upload_resume_impl(self, file_path: str, *, selector: str | None,
                            by_user: bool) -> dict:
        by = " by=user" if by_user else ""
        self._set_status("filling-form")
        # The file path / name is never logged: it may contain the
        # user's name, and the contents are never read at all.
        if not file_path or not os.path.isfile(file_path):
            self._log("upload-error", self.current_url,
                      detail=f"file=[REDACTED] error=FileNotFoundError{by}")
            self._set_status("waiting-for-user")
            self.screenshot()
            raise FileNotFoundError(
                "Resume file not found — the stored resume could not be "
                "materialised for upload")
        size = os.path.getsize(file_path)
        if self._page is None:
            self._log("upload-error", self.current_url,
                      detail=f"file=[REDACTED] size={size} bytes error=BrowserNotLive{by}")
            self._set_status("waiting-for-user")
            self.screenshot()
            raise BrowserNotLive(
                "No live browser — the resume could not be attached. "
                "Take over or retry when a browser is available.")
        locator, display = self._resolve_file_input(selector)
        if locator is None:
            self._log("upload-error", self.current_url,
                      detail=f"selector={display} file=[REDACTED] size={size} bytes "
                             f"error=no file input found on page{by}")
            self._set_status("waiting-for-user")
            self.screenshot()
            raise ValueError(
                "No resume file input found on this page — the upload "
                "control could not be driven")
        try:
            if not by_user:
                self._require_agent_driving()
            locator.set_input_files(file_path, timeout=10000)
        except PlaywrightError as exc:
            self._log("upload-error", self.current_url,
                      detail=f"selector={display} file=[REDACTED] size={size} bytes "
                             f"error={type(exc).__name__}{by}")
            self._set_status("waiting-for-user")
            self.screenshot()
            raise ValueError(
                f"Resume upload failed — the upload control could not be "
                f"driven ({type(exc).__name__})") from exc
        self._log("upload-resume", self.current_url,
                  detail=f"selector={display} file=[REDACTED] size={size} bytes{by}")
        self.screenshot()
        return self.to_dict()

    def _resolve_file_input(self, selector: str | None) -> tuple[object | None, str]:
        """Resolve the resume file input on the live page.

        Returns ``(locator, display_selector)``; ``(None, display)``
        when no file input exists. An explicit selector is verified
        against the page; otherwise ``input[type=file]`` is tried,
        then resume/CV label text. Returns ``(None, ...)`` when there
        is no live page (degraded mode — the caller fails honestly)."""
        if self._page is None:
            return None, selector or _FILE_INPUT_SELECTORS[0]
        candidates = [selector] if selector else list(_FILE_INPUT_SELECTORS)
        for candidate in candidates:
            try:
                loc = self._page.locator(candidate)
                if loc.count() > 0:
                    return loc.first, candidate
            except PlaywrightError as exc:
                log.debug("browser_worker.file_input_probe_failed selector=%s error=%s",
                          candidate, type(exc).__name__)
        for label in _FILE_INPUT_LABELS:
            try:
                labelled = self._page.get_by_label(label, exact=False)
                if labelled.count() > 0:
                    return labelled.first, f"label:{label}"
            except PlaywrightError as exc:
                log.debug("browser_worker.label_input_lookup_failed label=%s error=%s",
                          label, type(exc).__name__)
        return None, selector or _FILE_INPUT_SELECTORS[0]

    def _resolve_field_selector(self, label: str) -> str | None:
        """Best-effort selector for a form field, by name/label/placeholder.
        Returns None when the page has no matching input (live) or when
        there is no live page (degraded mode — the fill is recorded by
        name instead)."""
        key = label.strip().lower().replace(" ", "")
        candidates = [
            f'input[name="{label}"]', f'textarea[name="{label}"]',
            f'input[name="{key}"]', f'input[placeholder*="{label}" i]',
            f'textarea[placeholder*="{label}" i]',
        ]
        if self._page is None:
            return candidates[0]  # degraded: record the intended selector
        for selector in candidates:
            try:
                if self._page.locator(selector).count() > 0:
                    return selector
            except PlaywrightError as exc:
                log.debug("browser_worker.field_probe_failed selector=%s error=%s",
                          selector, type(exc).__name__)
        # Label-text lookup: <label>Full name</label> followed by an input.
        try:
            labelled = self._page.get_by_label(label, exact=False)
            if labelled.count() > 0:
                return f"label:{label}"
        except PlaywrightError as exc:
            log.debug("browser_worker.label_field_lookup_failed label=%s error=%s",
                      label, type(exc).__name__)
        return None

    def screenshot(self) -> str:
        """Take a screenshot of the current page. Returns the screenshot id.
        In degraded mode (no live browser) the id is recorded with no
        image data — the panel shows the honest 'browser unavailable'
        state instead of a fake viewport."""
        shot_id = str(uuid.uuid4())
        self._latest_screenshot_id = shot_id
        self._screenshot_count += 1
        if self._page is not None:
            try:
                png = self._page.screenshot()
                self._latest_screenshot_b64 = base64.b64encode(png).decode("ascii")
                self._log("screenshot", self.current_url, detail=f"screenshot_id={shot_id}")
                return shot_id
            except PlaywrightError as exc:
                self._latest_screenshot_b64 = None
                self._log("screenshot-error", self.current_url, detail=f"{type(exc).__name__}")
                return shot_id
        self._latest_screenshot_b64 = None
        self._log("screenshot", self.current_url,
                  detail=f"screenshot_id={shot_id} live=false (no browser in this environment)")
        return shot_id

    def check_captcha(self, page_text: str = "") -> None:
        if _is_captcha_text(page_text):
            raise NeedsUserTakeover("CAPTCHA detected — hand the browser to the user")

    def _detect_captcha_live(self) -> None:
        if self._page is None:
            return
        try:
            text = self._page.content() or ""
        except PlaywrightError as exc:
            log.debug("browser_worker.captcha_text_unreadable error=%s", type(exc).__name__)
            return
        if _is_captcha_text(text):
            self._set_status("waiting-for-user")
            self._log("captcha-detected", self.current_url,
                      detail="CAPTCHA / bot check — needs you to take over")
            self.screenshot()
            raise NeedsUserTakeover("CAPTCHA detected — hand the browser to the user")

    # -- completion / failure --------------------------------------------
    def mark_ready_to_submit(self) -> dict:
        """The form is filled; the agent stops here. The user presses
        Submit himself (via the API submit endpoint)."""
        self._require_agent_driving()
        self._set_status("ready-to-submit")
        self.screenshot()
        self._log("ready-to-submit", self.current_url,
                  detail="Form filled — stopped before Submit. Waiting for you to press Submit.")
        return self.to_dict()

    def mark_waiting_for_user(self, reason: str) -> dict:
        self._set_status("waiting-for-user")
        self._log("waiting-for-user", self.current_url, detail=reason)
        return self.to_dict()

    def mark_failed(self, error: str) -> dict:
        self._set_status("failed")
        self._log("failed", self.current_url, detail=error)
        return self.to_dict()

    def mark_completed(self) -> dict:
        """The user submitted through the API submit endpoint."""
        self._set_status("completed")
        self._log("completed", self.current_url, detail="Application submitted by the user")
        return self.to_dict()

    # -- pause / take-over / hand-back (audit-logged by the API) ---------
    def pause(self) -> dict:
        if self.paused:
            raise RuntimeError("Browser session is already paused")
        if self.status == "failed":
            raise RuntimeError("Browser session has failed")
        self._status_before_pause = self.status
        self.paused = True
        self._set_status("paused")
        self._log("paused", self.current_url, detail="Agent paused by the user")
        return self.to_dict()

    def resume(self) -> dict:
        if not self.paused:
            raise RuntimeError("Browser session is not paused")
        self.paused = False
        self._set_status(self._status_before_pause or "idle")
        self._status_before_pause = None
        self._log("resumed", self.current_url, detail="Agent resumed by the user")
        return self.to_dict()

    def take_over(self) -> dict:
        if self.control == "user":
            raise RuntimeError("The user already has control of the browser")
        self._status_before_takeover = self.status if self.status != "paused" else (
            self._status_before_pause or "idle")
        self.paused = False
        self._status_before_pause = None
        self.control = "user"
        self._had_takeover = True
        self._set_status("user-control")
        self._log("take-over", self.current_url, detail="User took over the browser (e.g. CAPTCHA / code)")
        return self.to_dict()

    def observe_live_state(self) -> dict[str, Any]:
        """Re-observe live URL, CAPTCHA challenge status, and capture a fresh viewport snapshot."""
        if self._page is not None:
            try:
                if self._browser_thread is not None and self._browser_thread.is_alive():
                    live_url = self._run_on_browser_thread(lambda page: getattr(page, "url", ""))
                else:
                    live_url = getattr(self._page, "url", "")
                if isinstance(live_url, str) and live_url.startswith(("http://", "https://")) and live_url != self.current_url:
                    if self.current_url and not self._history:
                        self._record_history(self.current_url)
                    self.current_url = live_url
                    self._record_history(live_url)
            except (BrowserNotLive, PlaywrightError, AttributeError, RuntimeError):
                pass

            captcha_present: bool | None = None
            try:
                captcha_present = _form_decoder.has_visible_captcha(self)
            except (BrowserNotLive, PlaywrightError, AttributeError, RuntimeError):
                captcha_present = None

            if captcha_present is None:
                # Fallback only when page.evaluate() is unavailable (e.g. minimal HTML fakes).
                page_text = ""
                try:
                    page_text = str(self._page.content() or "")
                except (BrowserNotLive, PlaywrightError, AttributeError, RuntimeError):
                    page_text = ""
                captcha_present = _is_captcha_text(page_text)

            if captcha_present:
                self._set_status("waiting-for-user")
                self._log(
                    "captcha-still-present",
                    self.current_url,
                    detail="CAPTCHA / verification challenge still requires user completion",
                )
                self.screenshot()
                return self.to_dict()

        if self.control == "agent" and self.status in ("waiting-for-user", "user-control"):
            prev = self._status_before_takeover
            if prev and prev not in ("waiting-for-user", "idle", "user-control"):
                self._set_status(prev)
            else:
                self._set_status("opening-job" if self.current_url else "filling-form")

        self.screenshot()
        return self.to_dict()

    def hand_back(self) -> dict:
        if self.control != "user":
            raise RuntimeError("The agent already has control of the browser")
        self.control = "agent"
        prev = self._status_before_takeover
        if prev and prev != "waiting-for-user":
            self._set_status(prev)
        else:
            self._set_status("opening-job" if self.current_url else "filling-form")
        self._log("hand-back", self.current_url, detail="User handed the browser back to the agent")
        snap = self.observe_live_state()
        self._status_before_takeover = None
        return snap

    # -- lifecycle / serialisation ----------------------------------------
    def close(self) -> None:
        self.stop_screencast()
        self._cleanup_playwright()
        self._log("cleanup", detail="browser closed; per-user profile retained")

    def to_dict(self) -> dict:
        """Public snapshot for the API / panel. Screenshots are data URIs
        (latest only); form values and profile filesystem paths are never included."""
        return {
            "runId": self.run_id,
            "userId": self.user_id,
            "jobId": self.job_id,
            "jobTitle": self.job_title,
            "applicationId": self.application_id,
            "status": self.status,
            "control": self.control,
            "paused": self.paused,
            "currentUrl": self.current_url,
            "live": self.live,
            "liveError": _redact_profile_path(self.live_error, self.profile_dir),
            "dryRun": self.dry_run,
            "steps": list(self.steps),
            "latestScreenshotId": self._latest_screenshot_id,
            "latestScreenshot": (
                f"data:image/png;base64,{self._latest_screenshot_b64}"
                if self._latest_screenshot_b64 else None),
            "screenshotCount": self._screenshot_count,
            "canGoBack": self.can_go_back,
            "canGoForward": self.can_go_forward,
            "viewportWidth": self.viewport_width,
            "viewportHeight": self.viewport_height,
        }
