"""Tests for Phase 1 Section 1.5 Step 1 — Headed Bayt Fetcher & headedSources pipeline."""
from __future__ import annotations

import sys
import types

import pytest

from cios_search import ingest as ingest_mod
from cios_search.plugins.bayt.plugin import (
    HEADED_BROWSER_REQUIRED,
    BaytPlugin,
    build_search_url,
    has_display_environment,
    open_bayt_verification_window,
    resolve_bayt_profile_dir,
)
from cios_search.plugins.sdk.registry import PluginRegistry


@pytest.fixture(autouse=True)
def _isolated_bayt_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("CIOS_BAYT_PROFILE_DIR", str(tmp_path / "bayt-profile"))


class _Visited(list):
    def __init__(self) -> None:
        super().__init__()
        self.launch_kwargs: list[dict] = []
        self.closed = 0


def _install_fake_playwright(
    monkeypatch,
    pages_by_url: dict[str, dict],
    *,
    fail_chrome_channel: bool = False,
    goto_error: bool = False,
):
    """Install a fake ``playwright.sync_api`` module returning deterministic DOM anchors."""
    visited = _Visited()

    class _FakePage:
        def __init__(self) -> None:
            self._cur = {"title": "", "html": "", "anchors": []}

        def set_default_timeout(self, _ms: int) -> None:
            return None

        def goto(self, url: str, **_kwargs) -> None:
            if goto_error:
                raise RuntimeError("navigation failed")
            visited.append(url)
            self._cur = pages_by_url.get(url, {"title": "", "html": "", "anchors": []})

        def content(self) -> str:
            return self._cur.get("html", "")

        def title(self) -> str:
            return self._cur.get("title", "")

        def evaluate(self, _script: str):
            return self._cur.get("anchors", [])

    class _FakeContext:
        def __init__(self) -> None:
            self.pages: list = []

        def new_page(self):
            return _FakePage()

        def wait_for_event(self, _event: str, timeout: int = 0) -> None:
            return None

        def close(self) -> None:
            visited.closed += 1

    class _FakeChromium:
        def launch_persistent_context(
            self,
            *,
            headless: bool = True,
            user_data_dir: str | None = None,
            channel: str | None = None,
            **kwargs,
        ):
            assert headless is False
            visited.launch_kwargs.append({
                "user_data_dir": user_data_dir,
                "channel": channel,
                **kwargs,
            })
            if channel == "chrome" and fail_chrome_channel:
                raise RuntimeError("Chrome is not installed")
            return _FakeContext()

    class _FakeManager:
        chromium = _FakeChromium()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    fake_sync_api = types.ModuleType("playwright.sync_api")
    fake_sync_api.sync_playwright = lambda: _FakeManager()  # type: ignore[attr-defined]
    fake_pkg = types.ModuleType("playwright")
    fake_pkg.sync_api = fake_sync_api  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync_api)
    return visited


def test_bayt_stays_disabled_by_default_and_detects_headless_env(monkeypatch):
    assert BaytPlugin.ENABLED is False
    assert BaytPlugin.SUPPORTS_HEADED is True

    # Explicit empty DISPLAY or CIOS_HEADLESS_SERVER=1 -> False & immediate block
    monkeypatch.setenv("DISPLAY", "")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr("cios_search.plugins.bayt.plugin.shutil.which", lambda _cmd: None)
    assert has_display_environment() is False

    plugin = BaytPlugin()
    assert plugin.discover_jobs("python", "Dubai", allow_headed=True) == []
    assert plugin.last_block_reason == HEADED_BROWSER_REQUIRED

    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setenv("CIOS_HEADLESS_SERVER", "1")
    assert has_display_environment() is False
    assert plugin.discover_jobs("python", "Dubai", allow_headed=True) == []
    assert plugin.last_block_reason == HEADED_BROWSER_REQUIRED


def test_build_search_url_respects_user_query_and_location_without_defaults():
    assert build_search_url("python") == "https://www.bayt.com/en/jobs/?keywords=python"
    assert build_search_url("python", "Dubai") == (
        "https://www.bayt.com/en/jobs/?keywords=python&location=Dubai"
    )
    assert build_search_url("python", "Riyadh", page=2) == (
        "https://www.bayt.com/en/jobs/?keywords=python&location=Riyadh&page=2"
    )
    assert build_search_url("", "") == "https://www.bayt.com/en/jobs/"


def test_bayt_headed_browser_fallback_and_multi_page_playwright(monkeypatch):
    monkeypatch.delenv("CIOS_HEADLESS_SERVER", raising=False)
    monkeypatch.delenv("CIOS_HEADLESS_ONLY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")

    # 1. Explicit browser_fallback hook in allow_headed mode
    hook_plugin = BaytPlugin(
        browser_fallback=lambda q, loc: [{
            "title": "Senior Python Engineer",
            "url": "https://www.bayt.com/en/uae/jobs/senior-python-5513081/",
            "card_text": "Acme Corp logo Build APIs in Dubai… 2 Days Ago",
        }]
    )
    jobs = hook_plugin.discover_jobs("python", "Dubai", allow_headed=True)
    assert len(jobs) == 1
    assert jobs[0]["external_id"] == "5513081"
    assert jobs[0]["company"] == "Acme Corp"
    assert jobs[0]["location"] == "Dubai"
    assert hook_plugin.last_block_reason is None

    # 2. Multi-page Playwright headed fetcher
    url_p1 = build_search_url("python", "Dubai", page=1)
    url_p2 = build_search_url("python", "Dubai", page=2)
    visited = _install_fake_playwright(
        monkeypatch,
        {
            url_p1: {
                "title": "Python Jobs in Dubai - Bayt.com",
                "html": "<html><body>Results page 1</body></html>",
                "anchors": [{
                    "title": "Python Engineer",
                    "url": "/en/uae/jobs/python-engineer-6000001/",
                    "company": "DesertTech",
                    "location": "Dubai, UAE",
                    "posted_at": "1 Day Ago",
                    "card_text": "DesertTech logo Build Python services… 1 Day Ago",
                }],
            },
            url_p2: {
                "title": "Python Jobs in Dubai - Page 2",
                "html": "<html><body>Results page 2</body></html>",
                "anchors": [{
                    "title": "Backend Python Developer",
                    "url": "/en/uae/jobs/backend-python-6000002/",
                    "company": "GulfCloud",
                    "location": "Dubai, UAE",
                    "posted_at": "2 Days Ago",
                    "card_text": "GulfCloud logo Cloud APIs… 2 Days Ago",
                }],
            },
        },
    )
    pw_plugin = BaytPlugin()
    pw_jobs = pw_plugin.discover_jobs("python", "Dubai", allow_headed=True, max_pages=2)
    assert visited == [url_p1, url_p2]
    assert [j["external_id"] for j in pw_jobs] == ["6000001", "6000002"]
    assert pw_plugin.last_block_reason is None


def test_bayt_headed_playwright_reports_cloudflare_blocked(monkeypatch):
    monkeypatch.delenv("CIOS_HEADLESS_SERVER", raising=False)
    monkeypatch.delenv("CIOS_HEADLESS_ONLY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")

    url_p1 = build_search_url("python", "Dubai", page=1)
    _install_fake_playwright(
        monkeypatch,
        {
            url_p1: {
                "title": "Just a moment...",
                "html": "<html><body><div id='cf-challenge'>Attention Required</div></body></html>",
                "anchors": [],
            },
        },
    )
    plugin = BaytPlugin()
    assert plugin.discover_jobs("python", "Dubai", allow_headed=True) == []
    assert plugin.last_block_reason == "cloudflare_blocked"


def test_run_discover_for_api_headed_sources_bayt_headless_records_blocked(monkeypatch):
    monkeypatch.setenv("DISPLAY", "")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr("cios_search.plugins.bayt.plugin.shutil.which", lambda _cmd: None)

    class _MemStore:
        def __init__(self) -> None:
            self.data: dict = {}

        def get(self, key: str):
            return self.data.get(key)

        def set(self, key: str, value) -> None:
            self.data[key] = value

    # Use an empty registry so no live network plugins run during unit test.
    empty_registry = PluginRegistry()
    empty_registry._plugins = {}
    empty_registry.errors = {}
    store = _MemStore()

    summary = ingest_mod.run_discover_for_api(
        None,
        None,
        query="python",
        location="Dubai",
        sources=["bayt"],
        headed_sources=["bayt"],
        state_store=store,
        dry_run=True,
        registry=empty_registry,
    )
    assert summary["sources"]["bayt"]["status"] == "blocked"
    assert summary["sources"]["bayt"]["blocked"] == HEADED_BROWSER_REQUIRED
    assert summary["sources"]["bayt"]["fetched"] == 0


def test_aggregator_auto_launches_bayt_browser_when_needed(monkeypatch):
    from cios_search.aggregator import JobAggregator

    monkeypatch.delenv("CIOS_HEADLESS_SERVER", raising=False)
    monkeypatch.delenv("CIOS_HEADLESS_ONLY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")

    calls: list[tuple[str, bool]] = []

    class _FakeBayt:
        NAME = "bayt"
        SUPPORTS_HEADED = True
        last_block_reason = None

        def discover_jobs(self, query, location="", company="", **kwargs):
            calls.append((location, bool(kwargs.get("allow_headed", False))))
            return []

    empty_registry = PluginRegistry()
    empty_registry._plugins = {}
    empty_registry.errors = {"test": "isolated"}
    agg = JobAggregator(empty_registry)
    monkeypatch.setattr(agg, "_load_headed_plugin", lambda name: _FakeBayt() if name == "bayt" else None)

    # Non-ME location does not launch Bayt automatically.
    agg.run("python", location="London")
    assert calls == []

    # ME location ("Dubai") automatically launches Bayt in headed mode.
    agg.run("python", location="Dubai")
    assert calls == [("Dubai", True)]

    # Explicit bayt source without headed_sources also auto-launches Bayt.
    calls.clear()
    agg.run("python", location="", plugin_names=["bayt"])
    assert calls == [("", True)]

    # Headless server suppresses auto-launch silently when location="Dubai".
    calls.clear()
    monkeypatch.setenv("DISPLAY", "")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr("cios_search.plugins.bayt.plugin.shutil.which", lambda _cmd: None)
    agg.run("python", location="Dubai")
    assert calls == []


def test_resolve_bayt_profile_dir_env_precedence(monkeypatch, tmp_path):
    import cios_search.plugins.bayt.plugin as bayt_mod

    override = tmp_path / "override"
    app_data = tmp_path / "appdata"

    monkeypatch.setenv("CIOS_BAYT_PROFILE_DIR", str(override))
    monkeypatch.setenv("CIOS_APP_DATA_DIR", str(app_data))
    assert resolve_bayt_profile_dir() == override
    assert override.is_dir()

    monkeypatch.delenv("CIOS_BAYT_PROFILE_DIR")
    assert resolve_bayt_profile_dir() == app_data / "bayt-profile"
    assert (app_data / "bayt-profile").is_dir()

    monkeypatch.delenv("CIOS_APP_DATA_DIR")
    monkeypatch.setattr(bayt_mod.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert resolve_bayt_profile_dir() == tmp_path / "local" / "cios" / "bayt-profile"

    monkeypatch.setattr(bayt_mod.sys, "platform", "linux")
    monkeypatch.setattr(bayt_mod.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    assert resolve_bayt_profile_dir() == (
        tmp_path / "home" / ".local" / "share" / "cios" / "bayt-profile"
    )


def test_bayt_headed_uses_persistent_profile_and_falls_back_from_chrome(monkeypatch, tmp_path):
    monkeypatch.delenv("CIOS_HEADLESS_SERVER", raising=False)
    monkeypatch.delenv("CIOS_HEADLESS_ONLY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    profile_dir = tmp_path / "persistent-profile"
    monkeypatch.setenv("CIOS_BAYT_PROFILE_DIR", str(profile_dir))

    url_p1 = build_search_url("python", "Dubai", page=1)
    visited = _install_fake_playwright(
        monkeypatch,
        {url_p1: {"title": "Python Jobs", "html": "<html></html>", "anchors": []}},
        fail_chrome_channel=True,
    )
    plugin = BaytPlugin()
    plugin.discover_jobs("python", "Dubai", allow_headed=True, max_pages=1)

    assert len(visited.launch_kwargs) == 2
    assert visited.launch_kwargs[0]["channel"] == "chrome"
    assert visited.launch_kwargs[1]["channel"] is None
    for kwargs in visited.launch_kwargs:
        assert kwargs["user_data_dir"] == str(profile_dir)
    assert visited.closed == 1


def test_bayt_headed_respects_chromium_path_override(monkeypatch, tmp_path):
    monkeypatch.delenv("CIOS_HEADLESS_SERVER", raising=False)
    monkeypatch.delenv("CIOS_HEADLESS_ONLY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", "C:/fake/chrome.exe")

    url_p1 = build_search_url("python", "Dubai", page=1)
    visited = _install_fake_playwright(
        monkeypatch,
        {url_p1: {"title": "Python Jobs", "html": "<html></html>", "anchors": []}},
    )
    plugin = BaytPlugin()
    plugin.discover_jobs("python", "Dubai", allow_headed=True, max_pages=1)

    assert len(visited.launch_kwargs) == 1
    assert visited.launch_kwargs[0]["executable_path"] == "C:/fake/chrome.exe"
    assert "channel" not in visited.launch_kwargs[0] or visited.launch_kwargs[0]["channel"] is None
    assert visited.closed == 1


def test_bayt_headed_closes_context_even_when_navigation_raises(monkeypatch):
    monkeypatch.delenv("CIOS_HEADLESS_SERVER", raising=False)
    monkeypatch.delenv("CIOS_HEADLESS_ONLY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")

    visited = _install_fake_playwright(monkeypatch, {}, goto_error=True)
    plugin = BaytPlugin()
    assert plugin.discover_jobs("python", "Dubai", allow_headed=True, max_pages=1) == []
    assert plugin.last_block_reason == HEADED_BROWSER_REQUIRED
    assert visited.closed == 1


def test_open_bayt_verification_window_headless_guard(monkeypatch, tmp_path):
    monkeypatch.setenv("CIOS_HEADLESS_SERVER", "1")
    profile_dir = tmp_path / "profile-headless"
    monkeypatch.setenv("CIOS_BAYT_PROFILE_DIR", str(profile_dir))

    result = open_bayt_verification_window()

    assert result["status"] == "blocked"
    assert result["blocked"] == HEADED_BROWSER_REQUIRED
    assert result["profileDir"] == str(profile_dir)


def test_open_bayt_verification_window_opens_persistent_profile_for_manual_login(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("CIOS_HEADLESS_SERVER", raising=False)
    monkeypatch.delenv("CIOS_HEADLESS_ONLY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    profile_dir = tmp_path / "profile-manual"
    monkeypatch.setenv("CIOS_BAYT_PROFILE_DIR", str(profile_dir))

    visited = _install_fake_playwright(monkeypatch, {})
    result = open_bayt_verification_window()

    assert result["status"] == "ok"
    assert result["profileDir"] == str(profile_dir)
    assert list(visited) == ["https://www.bayt.com/en/jobs/"]
    assert visited.launch_kwargs[0]["user_data_dir"] == str(profile_dir)
    assert visited.closed == 1


def test_bayt_http_and_headed_tiers_deduplicate_to_same_external_id():
    plugin = BaytPlugin()
    shared_url = "https://www.bayt.com/en/uae/jobs/backend-engineer-5473451/"
    card_jobs = plugin._parse_cards(
        '<li class="has-pointer-d">'
        '<a href="/en/uae/jobs/backend-engineer-5473451/">Backend Engineer</a>'
        "</li>"
    )
    anchor_jobs = plugin._parse_browser_anchors([{
        "title": "Backend Engineer",
        "url": shared_url,
    }])
    json_jobs = [plugin.parse_listing({"title": "Backend Engineer", "url": shared_url})]

    assert card_jobs[0]["external_id"] == "5473451"
    assert anchor_jobs[0]["external_id"] == "5473451"
    assert json_jobs[0] is not None
    assert json_jobs[0]["external_id"] == "5473451"


def test_bayt_profile_lock_guards_discovery_and_manual_open(monkeypatch, tmp_path):
    import cios_search.plugins.bayt.plugin as bayt_mod

    monkeypatch.delenv("CIOS_HEADLESS_SERVER", raising=False)
    monkeypatch.delenv("CIOS_HEADLESS_ONLY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    _install_fake_playwright(monkeypatch, {})

    # Manual verification returns a clean busy status when the lock is held.
    assert bayt_mod._BAYT_PROFILE_LOCK.acquire(blocking=False) is True
    try:
        busy = open_bayt_verification_window()
        assert busy["status"] == "busy"
        assert busy["profileDir"] == str(resolve_bayt_profile_dir())
    finally:
        bayt_mod._BAYT_PROFILE_LOCK.release()

    # Discovery holds the lock during launch and releases it afterwards.
    lock_states: list[bool] = []
    real_launch = bayt_mod._launch_persistent_chromium

    def _recording_launch(playwright, profile_dir):
        lock_states.append(bayt_mod._BAYT_PROFILE_LOCK.locked())
        return real_launch(playwright, profile_dir)

    monkeypatch.setattr(bayt_mod, "_launch_persistent_chromium", _recording_launch)
    url_p1 = build_search_url("python", "Dubai", page=1)
    _install_fake_playwright(
        monkeypatch,
        {url_p1: {"title": "Python Jobs", "html": "<html></html>", "anchors": []}},
    )
    BaytPlugin().discover_jobs("python", "Dubai", allow_headed=True, max_pages=1)

    assert lock_states == [True]
    assert bayt_mod._BAYT_PROFILE_LOCK.locked() is False
