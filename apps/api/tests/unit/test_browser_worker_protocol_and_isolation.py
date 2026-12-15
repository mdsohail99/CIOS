"""Tests for Section 3.1 BrowserWorker Protocol, Profile Isolation, CDP Screencast & Native Input."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from src.plugins.agent.services.browser_worker import (
    BrowserFrame,
    BrowserSessionMeta,
    BrowserWorker,
    LocalPlaywrightBrowserWorker,
    get_browser_worker,
    resolve_user_profile_dir,
)


def _load_worker() -> Any:
    from src.plugins.agent.service_loader import load_browser_worker

    return load_browser_worker()


def test_browser_worker_protocol_and_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    adapter = get_browser_worker()
    assert isinstance(adapter, BrowserWorker)
    assert isinstance(adapter, LocalPlaywrightBrowserWorker)

    session = adapter.create_session(user_id="user-alpha", job_id="job-1", job_title="Backend Engineer")
    try:
        meta = BrowserSessionMeta.from_session(session)
        assert meta.user_id == "user-alpha"
        assert meta.viewport_width == 1280
        assert meta.viewport_height == 800
        assert meta.can_go_back is False
        assert meta.can_go_forward is False

        snap = session.to_dict()
        for key in (
            "runId",
            "userId",
            "jobId",
            "jobTitle",
            "applicationId",
            "status",
            "control",
            "paused",
            "currentUrl",
            "live",
            "liveError",
            "dryRun",
            "steps",
            "latestScreenshotId",
            "latestScreenshot",
            "screenshotCount",
            "canGoBack",
            "canGoForward",
            "viewportWidth",
            "viewportHeight",
        ):
            assert key in snap
        assert "profileDir" not in snap
        assert "profile_dir" not in snap
    finally:
        adapter.close_session(session)


def test_per_user_profile_isolation_owner_acl_and_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    worker = _load_worker()

    with pytest.raises(ValueError):
        worker.get_user_browser_profile_dir("")

    p_a1 = resolve_user_profile_dir("user-alice")
    p_a2 = resolve_user_profile_dir("user-alice")
    p_b = resolve_user_profile_dir("user-bob")
    p_trav = resolve_user_profile_dir("../../etc/passwd")

    assert p_a1 == p_a2
    assert p_a1 != p_b
    assert p_a1.is_dir() and p_b.is_dir() and p_trav.is_dir()
    base = (tmp_path / "profiles").resolve()
    assert base in p_a1.parents and base in p_b.parents and base in p_trav.parents

    if os.name == "posix":
        assert (p_a1.stat().st_mode & 0o777) == 0o700
    elif os.name == "nt":
        acl = subprocess.run(["icacls", str(p_a1)], capture_output=True, text=True, check=True).stdout
        assert "Everyone" not in acl and "BUILTIN\\Users" not in acl

    # Persistent profile survives session.close() across runs for cookies/SSO retention
    cookie_marker = p_a1 / "Cookies.sqlite"
    cookie_marker.write_text("session-cookie-placeholder")
    session = worker.BrowserSession(user_id="user-alice", dry_run=True)
    session.close()
    assert cookie_marker.is_file()
    assert "profile retained" in session.steps[-1]["detail"]


def test_capture_frame_dry_run_and_degraded_returns_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    adapter = get_browser_worker()
    session = adapter.create_session(user_id="user-dry", dry_run=True)
    try:
        assert adapter.capture_frame(session) is None
        sc = adapter.start_screencast(session)
        assert sc["active"] is False
        assert sc["live"] is False
    finally:
        adapter.close_session(session)


def test_toolbar_navigation_and_guards_without_live_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", "/nonexistent/cios-chromium")
    adapter = get_browser_worker()
    session = adapter.create_session(user_id="user-nav")
    try:
        # Agent cannot call user-only input or toolbar controls before take-over
        with pytest.raises(RuntimeError, match="User control required"):
            adapter.dispatch_mouse(session, "move", 10, 20)
        with pytest.raises(RuntimeError, match="User control required"):
            adapter.dispatch_key(session, "press", "Enter")
        with pytest.raises(RuntimeError, match="User control required"):
            adapter.insert_text(session, "123456")
        with pytest.raises(RuntimeError, match="User control required"):
            adapter.go_back(session)
        with pytest.raises(RuntimeError, match="User control required"):
            adapter.go_forward(session)
        with pytest.raises(RuntimeError, match="User control required"):
            adapter.reload(session)

        # Navigate degrades cleanly without leaking raw profile_dir
        snap = session.navigate("https://example.com/jobs/1")
        assert snap["status"] == "waiting-for-user"
        assert str(tmp_path) not in (snap["liveError"] or "")

        session.take_over()
        session.navigate_by_user("https://example.com/jobs/2")
        assert session.can_go_back is True
        assert session.can_go_forward is False

        back_snap = adapter.go_back(session)
        assert back_snap["currentUrl"] == "https://example.com/jobs/1"
        assert back_snap["canGoBack"] is False
        assert back_snap["canGoForward"] is True

        fwd_snap = adapter.go_forward(session)
        assert fwd_snap["currentUrl"] == "https://example.com/jobs/2"
        assert fwd_snap["canGoBack"] is True
        assert fwd_snap["canGoForward"] is False

        rel_snap = adapter.reload(session)
        assert rel_snap["currentUrl"] == "https://example.com/jobs/2"
        assert any(s["action"] == "go-back" for s in rel_snap["steps"])
        assert any(s["action"] == "go-forward" for s in rel_snap["steps"])
        assert any(s["action"] == "reload" for s in rel_snap["steps"])

        # NO-SUBMIT enforcement stays strict on click()
        session.hand_back()
        with pytest.raises(ValueError, match="submit"):
            session.click("button[type=submit]")
    finally:
        adapter.close_session(session)


def test_cdp_screencast_ack_and_native_input_dispatch_with_fake_cdp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise the real thread-marshalled CDP screencast + Input.dispatch* paths with a fake CDPSession."""
    import queue as queue_mod

    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    adapter = get_browser_worker()
    session = adapter.create_session(user_id="user-cdp")

    sent_cdp_calls: list[tuple[str, dict[str, Any]]] = []
    handlers: dict[str, Any] = {}
    nav_history: list[str] = []

    class _FakeCDP:
        def on(self, event: str, fn: Any) -> None:
            handlers[event] = fn

        def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            sent_cdp_calls.append((method, dict(params or {})))
            if method == "Page.startScreencast" and "Page.screencastFrame" in handlers:
                handlers["Page.screencastFrame"](
                    {
                        "sessionId": 42,
                        "data": "ZmFrZS1qcGVn",
                        "metadata": {"deviceWidth": 1280, "deviceHeight": 800, "timestamp": 123.4},
                    }
                )
            return {}

        def detach(self) -> None:
            sent_cdp_calls.append(("CDP.detach", {}))

    class _FakeContext:
        def new_cdp_session(self, _page: Any) -> _FakeCDP:
            return _FakeCDP()

    class _FakePage:
        url = "https://example.com/form"
        context = _FakeContext()

        def screenshot(self, **_kwargs: Any) -> bytes:
            return b"\xff\xd8\xff\xe0fake-jpeg-bytes"

        def goto(self, url: str, **_kwargs: Any) -> None:
            nav_history.append(url)
            self.url = url

        def go_back(self, **_kwargs: Any) -> None:
            self.url = "https://example.com/start"

        def go_forward(self, **_kwargs: Any) -> None:
            self.url = "https://example.com/form"

        def reload(self, **_kwargs: Any) -> None:
            pass

    q: queue_mod.Queue[Any] = queue_mod.Queue()
    stop_event = threading.Event()
    fake_page = _FakePage()

    def _runner() -> None:
        while not stop_event.is_set():
            item = q.get()
            if item is None:
                break
            fn, fut = item
            try:
                fut.set_result(fn(fake_page))
            except (RuntimeError, ValueError, TypeError, AssertionError) as exc:
                fut.set_exception(exc)

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    session._browser_queue = q
    session._browser_thread = thread
    session._page = object()
    session.live = True

    received_frames: list[BrowserFrame] = []
    try:
        sc = adapter.start_screencast(session, on_frame=received_frames.append)
        assert sc["active"] is True
        assert sc["transport"] == "cdp"
        assert received_frames and received_frames[0].data == "ZmFrZS1qcGVn"
        assert ("Page.screencastFrameAck", {"sessionId": 42}) in sent_cdp_calls

        grabbed = adapter.capture_frame(session)
        assert grabbed is not None
        assert grabbed.mime_type == "image/jpeg"
        assert grabbed.width == 1280 and grabbed.height == 800

        session.take_over()
        adapter.dispatch_mouse(session, "down", 120.5, 240.0, button="left", click_count=1)
        adapter.dispatch_mouse(session, "wheel", 120.5, 240.0, delta_y=180.0)
        adapter.dispatch_key(session, "press", "Enter")
        adapter.insert_text(session, "482910")

        methods = [m for m, _ in sent_cdp_calls]
        assert "Input.dispatchMouseEvent" in methods
        assert "Input.dispatchKeyEvent" in methods
        assert ("Input.insertText", {"text": "482910"}) in sent_cdp_calls

        adapter.stop_screencast(session)
        assert ("Page.stopScreencast", {}) in sent_cdp_calls
    finally:
        stop_event.set()
        q.put(None)
        thread.join(timeout=2)
        time.sleep(0.01)


def test_chromium_path_resolves_frozen_bundle_with_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _load_worker()
    fake_chrome = tmp_path / "ms-playwright" / "chromium-1255" / "chrome-win64" / "chrome.exe"
    fake_chrome.parent.mkdir(parents=True)
    fake_chrome.write_bytes(b"")

    monkeypatch.delenv("CIOS_BROWSER_CHROMIUM_PATH", raising=False)
    monkeypatch.setattr(worker.sys, "_MEIPASS", str(tmp_path), raising=False)
    assert worker._chromium_path() == str(fake_chrome)

    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", "/custom/override/chrome")
    assert worker._chromium_path() == "/custom/override/chrome"
