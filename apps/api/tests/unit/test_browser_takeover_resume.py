"""Tests for Section 3.2 Instant Take Over Freeze, Hand-Back Re-Observe & Manual Edit Preservation."""
from __future__ import annotations

import queue as queue_mod
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from src.plugins.agent.services.browser_worker import get_browser_worker


def _load_worker() -> Any:
    from src.plugins.agent.service_loader import load_browser_worker

    return load_browser_worker()


def _attach_fake_live_page(session: Any, worker: Any, *, initial_url: str, initial_html: str) -> Any:
    """Attach a thread-backed fake Playwright page + _PageProxy to ``session``."""
    page_state: dict[str, Any] = {
        "url": initial_url,
        "html": initial_html,
        "inputs": {},
        "fill_calls": [],
        "click_calls": [],
        "screenshot_calls": 0,
    }

    class _FakeLocator:
        def __init__(self, selector: str) -> None:
            self.selector = selector

        @property
        def first(self) -> _FakeLocator:
            return self

        def count(self) -> int:
            return 1 if self.selector in page_state["inputs"] or self.selector.startswith("input[name=") else 0

        def fill(self, value: str, **_kwargs: Any) -> None:
            page_state["inputs"][self.selector] = value
            page_state["fill_calls"].append((self.selector, value))
            hook = page_state.get("on_fill")
            if callable(hook):
                hook(self.selector, value)

        def input_value(self, **_kwargs: Any) -> str:
            return str(page_state["inputs"].get(self.selector, ""))

    class _FakePage:
        @property
        def url(self) -> str:
            return str(page_state["url"])

        def content(self) -> str:
            return str(page_state["html"])

        def locator(self, selector: str) -> _FakeLocator:
            return _FakeLocator(selector)

        def get_by_label(self, label: str, **_kwargs: Any) -> _FakeLocator:
            return _FakeLocator(f"label:{label}")

        def fill(self, selector: str, value: str, **_kwargs: Any) -> None:
            _FakeLocator(selector).fill(value)

        def input_value(self, selector: str, **_kwargs: Any) -> str:
            return _FakeLocator(selector).input_value()

        def click(self, selector: str, **_kwargs: Any) -> None:
            page_state["click_calls"].append(selector)

        def screenshot(self, **_kwargs: Any) -> bytes:
            page_state["screenshot_calls"] += 1
            return f"fake-png-{page_state['screenshot_calls']}".encode()

    q: queue_mod.Queue[Any] = queue_mod.Queue()
    stop_ev = threading.Event()
    fake_page = _FakePage()

    def _runner() -> None:
        while not stop_ev.is_set():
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
    session._page = worker._PageProxy(session)
    session.live = True

    def _teardown() -> None:
        stop_ev.set()
        q.put(None)
        thread.join(timeout=2)
        time.sleep(0.01)

    return page_state, _teardown


def test_mid_fill_form_takeover_and_pause_abort_before_next_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Flipping control reader to 'user' after field 1 aborts BEFORE field 2 fills."""
    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    worker = _load_worker()
    adapter = get_browser_worker()
    control_state = {"mode": "agent"}

    session = adapter.create_session(user_id="user-freeze", dry_run=False)
    adapter.set_control_reader(session, lambda: control_state["mode"])
    page_state, teardown = _attach_fake_live_page(
        session,
        worker,
        initial_url="https://example.com/jobs/1",
        initial_html="<form><input name='fullName'><input name='email'></form>",
    )
    page_state["inputs"]['input[name="fullName"]'] = ""
    page_state["inputs"]['input[name="email"]'] = ""

    def _flip_on_first_fill(_selector: str, _value: str) -> None:
        if len(page_state["fill_calls"]) == 1:
            control_state["mode"] = "user"

    page_state["on_fill"] = _flip_on_first_fill

    try:
        with pytest.raises(worker.BrowserUserControl):
            session.fill_form({"fullName": "Alex Morgan", "email": "alex@example.com"})

        assert len(page_state["fill_calls"]) == 1
        assert page_state["inputs"]['input[name="fullName"]'] == "Alex Morgan"
        assert page_state["inputs"]['input[name="email"]'] == ""
        assert session.control == "user"
        assert session.status == "user-control"
        assert session._had_takeover is True

        # Hand back cleanly with updated control reader; mid-fill pause also aborts immediately
        control_state["mode"] = "agent"
        session.hand_back()
        page_state["fill_calls"].clear()
        page_state["inputs"]['input[name="email"]'] = ""
        page_state["inputs"]['input[name="phone"]'] = ""

        def _pause_on_fill(_selector: str, _value: str) -> None:
            if len(page_state["fill_calls"]) == 1:
                control_state["mode"] = "paused"

        page_state["on_fill"] = _pause_on_fill
        with pytest.raises(worker.BrowserPaused):
            session.fill_form({"email": "alex@example.com", "phone": "+61-400-000-111"})
        assert len(page_state["fill_calls"]) == 1
        assert session.paused is True
        assert session.status == "paused"
    finally:
        teardown()
        session._page = None
        session._browser_thread = None
        session._browser_queue = None


def test_takeover_handback_reobserves_live_dom_and_preserves_manual_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """hand_back() re-observes live URL/DOM & fresh screenshot; subsequent fill_form preserves user edits."""
    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    worker = _load_worker()
    adapter = get_browser_worker()
    session = adapter.create_session(user_id="user-preserve", dry_run=False)
    page_state, teardown = _attach_fake_live_page(
        session,
        worker,
        initial_url="https://example.com/jobs/apply/step1",
        initial_html="<form><input name='fullName'><input name='email'></form>",
    )
    page_state["inputs"]['input[name="fullName"]'] = ""
    page_state["inputs"]['input[name="email"]'] = ""

    try:
        session.current_url = "https://example.com/jobs/apply/step1"
        session._set_status("filling-form")
        session.take_over()
        before_shot = session.to_dict()["latestScreenshotId"]

        # Simulate user manually editing fullName and advancing URL during Take Over
        page_state["inputs"]['input[name="fullName"]'] = "Manual User Override"
        page_state["url"] = "https://example.com/jobs/apply/step2"

        handback_snap = session.hand_back()
        assert handback_snap["control"] == "agent"
        assert handback_snap["currentUrl"] == "https://example.com/jobs/apply/step2"
        assert handback_snap["status"] == "filling-form"
        assert handback_snap["latestScreenshotId"] != before_shot
        assert session.can_go_back is True

        # Subsequent agent fill_form MUST preserve Manual User Override and fill empty email
        session.fill_form({"fullName": "Agent Overwrite Attempt", "email": "alex@example.com"})
        assert page_state["inputs"]['input[name="fullName"]'] == "Manual User Override"
        assert page_state["inputs"]['input[name="email"]'] == "alex@example.com"
        preserved_steps = [s for s in session.steps if s["action"] == "fill-preserved"]
        assert len(preserved_steps) == 1
        assert "Full name" in preserved_steps[0]["detail"]
        assert "Manual User Override" not in str(session.steps)
        assert "alex@example.com" not in str(session.steps)

        obs_snap = adapter.observe_live_state(session)
        assert obs_snap["currentUrl"] == "https://example.com/jobs/apply/step2"
    finally:
        teardown()
        session._page = None
        session._browser_thread = None
        session._browser_queue = None


def test_captcha_detection_and_handback_reobserve_never_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CAPTCHA/bot challenges strictly transition to waiting-for-user without clicking or bypassing."""
    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    worker = _load_worker()
    adapter = get_browser_worker()
    session = adapter.create_session(user_id="user-captcha", dry_run=False)
    page_state, teardown = _attach_fake_live_page(
        session,
        worker,
        initial_url="https://example.com/apply",
        initial_html="<div class='cf-turnstile'>Verify you are human before continuing</div>",
    )

    try:
        # Normal application field label like "Verification code" must NOT false-trigger CAPTCHA
        session.check_captcha("<label>Verification code <input id='code-input'></label>")

        # Expanded markers DO trigger NeedsUserTakeover strictly without bypass
        for marker_html in (
            "<div class='hcaptcha'>hCaptcha challenge</div>",
            "<div class='g-recaptcha'>reCAPTCHA</div>",
            "<div class='cf-turnstile'>Verify you are human</div>",
            "<p>Bot check: enter the verification code shown below</p>",
        ):
            with pytest.raises(worker.NeedsUserTakeover):
                session.check_captcha(marker_html)

        # Live DOM CAPTCHA probe stops agent with status='waiting-for-user' and ZERO clicks
        session._set_status("opening-job")
        with pytest.raises(worker.NeedsUserTakeover):
            session._detect_captcha_live()
        assert session.status == "waiting-for-user"
        assert page_state["click_calls"] == []

        # Take Over + Hand Back while CAPTCHA is STILL active -> stays waiting-for-user, never bypasses
        session.take_over()
        still_blocked = session.hand_back()
        assert still_blocked["status"] == "waiting-for-user"
        assert any(s["action"] == "captcha-still-present" for s in still_blocked["steps"])
        assert page_state["click_calls"] == []

        # User completes challenge, CAPTCHA disappears, Take Over -> Hand Back re-observes clean form
        session.take_over()
        page_state["html"] = "<form><input name='fullName'><input name='email'></form>"
        resumed = adapter.observe_live_state(session)
        assert resumed["status"] == "user-control"
        handed_back = session.hand_back()
        assert handed_back["status"] in ("opening-job", "filling-form")
        assert page_state["click_calls"] == []
    finally:
        teardown()
        session._page = None
        session._browser_thread = None
        session._browser_queue = None


def test_hand_back_api_resumes_form_fill_and_preserves_manual_edits(
    client, db, user, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /hand-back automatically resumes filling empty fields and preserves manual edits when CAPTCHA clears."""
    from _helpers import HEADERS, make_job, make_master_resume

    from src.plugins.agent import browser_store

    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    worker = _load_worker()
    make_job(db)
    make_master_resume(db, user)

    session = worker.BrowserSession(
        user_id=user.id, job_id="job-1", job_title="Platform Engineer", dry_run=False
    )
    page_state, teardown = _attach_fake_live_page(
        session,
        worker,
        initial_url="https://example.com/apply",
        initial_html="<div id='human-gate'>Verify you are human</div><form><input name='fullName'><input name='email'></form>",
    )
    browser_store.register(session)
    session.set_control_reader(browser_store.control_reader(session.run_id))

    try:
        # 1. Agent hit CAPTCHA on load -> waiting-for-user.
        session.mark_waiting_for_user("CAPTCHA / bot check — needs you to take over")
        assert client.post(
            f"/api/v1/agent/browser/{session.run_id}/take-over", headers=HEADERS
        ).status_code == 200

        # Hand back while CAPTCHA still present -> stays waiting-for-user, does not fill.
        still_gate = client.post(
            f"/api/v1/agent/browser/{session.run_id}/hand-back", headers=HEADERS
        )
        assert still_gate.status_code == 200, still_gate.text
        assert still_gate.json()["status"] == "waiting-for-user"
        assert page_state["fill_calls"] == []

        # 2. User takes over, clears CAPTCHA, manually fills fullName, and hands back.
        assert client.post(
            f"/api/v1/agent/browser/{session.run_id}/take-over", headers=HEADERS
        ).status_code == 200
        page_state["html"] = "<form><input name='fullName'><input name='email'></form>"
        page_state["inputs"]['input[name="fullName"]'] = "Alex Manual"

        resumed = client.post(
            f"/api/v1/agent/browser/{session.run_id}/hand-back", headers=HEADERS
        )
        assert resumed.status_code == 200, resumed.text
        payload = resumed.json()
        assert payload["control"] == "agent"
        assert payload["status"] == "ready-to-submit", payload
        assert page_state["inputs"]['input[name="fullName"]'] == "Alex Manual"
        assert page_state["inputs"]['input[name="email"]'] == user.email
        actions = [s["action"] for s in payload["steps"]]
        assert "fill-preserved" in actions
        assert "fill" in actions
        assert "ready-to-submit" in actions
    finally:
        browser_store.remove(session.run_id)
        teardown()
        session._page = None
        session._browser_thread = None
        session._browser_queue = None

