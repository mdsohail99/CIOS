"""Tests for Section 3.1: Browser Viewport WebSocket CDP relay, HTTP toolbar, and security."""
from __future__ import annotations

import uuid
from typing import Any

import pytest
from _helpers import HEADERS
from starlette.websockets import WebSocketDisconnect

from src.core.security import ACCESS_COOKIE, create_access_token
from src.models.models import AuditLog, User
from src.plugins.agent import browser_store
from src.plugins.agent.services.browser_worker import BrowserFrame


class _FakeBrowserSession:
    def __init__(self, user_id: str, run_id: str | None = None) -> None:
        self.run_id = run_id or str(uuid.uuid4())
        self.user_id = user_id
        self.job_id = None
        self.job_title = "Backend Engineer"
        self.application_id = None
        self.status = "running"
        self.control = "agent"
        self.paused = False
        self.live = True
        self.live_error = None
        self.dry_run = False
        self.viewport_width = 1280
        self.viewport_height = 800
        self._history = ["https://jobs.example.com/1"]
        self._history_index = 0
        self.current_url = self._history[0]
        self.can_go_back = False
        self.can_go_forward = False
        self.steps: list[dict[str, Any]] = []
        self.events: list[tuple[str, Any]] = []
        self.screencast_started = 0
        self.screencast_stopped = 0
        self._on_frame = None

    def _sync_history(self) -> None:
        self.can_go_back = self._history_index > 0
        self.can_go_forward = self._history_index + 1 < len(self._history)
        self.current_url = self._history[self._history_index]

    def pause(self) -> None:
        self.paused = True
        self.status = "paused"

    def resume(self) -> None:
        self.paused = False
        self.status = "running"

    def take_over(self) -> None:
        self.control = "user"
        self.status = "waiting-for-user"

    def hand_back(self) -> None:
        self.control = "agent"
        self.status = "running"

    def _require_user(self) -> None:
        if self.paused:
            raise RuntimeError("Browser session is paused")
        if self.control != "user":
            raise RuntimeError("User must take over before driving the browser")

    def navigate_by_user(self, url: str) -> None:
        self._require_user()
        self._history = self._history[: self._history_index + 1] + [url]
        self._history_index = len(self._history) - 1
        self._sync_history()
        self.events.append(("navigate", url))

    def go_back(self) -> dict[str, Any]:
        self._require_user()
        if self._history_index > 0:
            self._history_index -= 1
        self._sync_history()
        self.events.append(("back", self.current_url))
        return self.to_dict()

    def go_forward(self) -> dict[str, Any]:
        self._require_user()
        if self._history_index + 1 < len(self._history):
            self._history_index += 1
        self._sync_history()
        self.events.append(("forward", self.current_url))
        return self.to_dict()

    def reload(self) -> dict[str, Any]:
        self._require_user()
        self.events.append(("reload", self.current_url))
        return self.to_dict()

    def start_screencast(self, on_frame=None) -> dict[str, Any]:
        self.screencast_started += 1
        self._on_frame = on_frame
        if on_frame is not None:
            on_frame(
                {
                    "data": "AQIDBA==",
                    "mimeType": "image/jpeg",
                    "width": self.viewport_width,
                    "height": self.viewport_height,
                    "url": self.current_url,
                }
            )
        return {"active": True, "live": True, "transport": "cdp"}

    def stop_screencast(self) -> None:
        self.screencast_stopped += 1
        self._on_frame = None

    def capture_viewport_frame(self) -> dict[str, Any] | None:
        return {
            "data": "ZmFrZS1mcmFtZQ==",
            "mimeType": "image/jpeg",
            "width": self.viewport_width,
            "height": self.viewport_height,
            "url": self.current_url,
        }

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
        self._require_user()
        self.events.append(("mouse", action, x, y, button, click_count, delta_x, delta_y))

    def dispatch_key(
        self,
        action: str,
        key: str,
        *,
        code: str = "",
        text: str = "",
        modifiers: int = 0,
    ) -> None:
        self._require_user()
        self.events.append(("key", action, key, code, text, modifiers))

    def insert_text(self, text: str) -> None:
        self._require_user()
        self.events.append(("paste", text))

    def close(self) -> None:
        self.live = False

    def to_dict(self) -> dict[str, Any]:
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
            "liveError": self.live_error,
            "dryRun": self.dry_run,
            "steps": list(self.steps),
            "latestScreenshotId": None,
            "latestScreenshot": None,
            "screenshotCount": 0,
            "canGoBack": self.can_go_back,
            "canGoForward": self.can_go_forward,
            "viewportWidth": self.viewport_width,
            "viewportHeight": self.viewport_height,
        }


class _FakeWorker:
    def start_screencast(self, session: _FakeBrowserSession, on_frame=None) -> dict[str, Any]:
        def _adapt(raw: dict[str, Any]) -> None:
            if on_frame is not None:
                on_frame(BrowserFrame.from_dict(raw))

        return session.start_screencast(on_frame=_adapt if on_frame else None)

    def stop_screencast(self, session: _FakeBrowserSession) -> None:
        session.stop_screencast()

    def capture_frame(self, session: _FakeBrowserSession) -> BrowserFrame | None:
        raw = session.capture_viewport_frame()
        return BrowserFrame.from_dict(raw) if raw else None

    def dispatch_mouse(self, session: _FakeBrowserSession, action: str, x: float, y: float, **kw: Any) -> None:
        session.dispatch_mouse(action, x, y, **kw)

    def dispatch_key(self, session: _FakeBrowserSession, action: str, key: str, **kw: Any) -> None:
        session.dispatch_key(action, key, **kw)

    def insert_text(self, session: _FakeBrowserSession, text: str) -> None:
        session.insert_text(text)

    def go_back(self, session: _FakeBrowserSession) -> dict[str, Any]:
        return session.go_back()

    def go_forward(self, session: _FakeBrowserSession) -> dict[str, Any]:
        return session.go_forward()

    def reload(self, session: _FakeBrowserSession) -> dict[str, Any]:
        return session.reload()

    def navigate_by_user(self, session: _FakeBrowserSession, url: str) -> None:
        session.navigate_by_user(url)


@pytest.fixture()
def fake_browser(monkeypatch: pytest.MonkeyPatch, user: Any):
    import importlib

    agent_router = importlib.import_module("src.plugins.agent.router")

    browser_store.clear_all()
    session = _FakeBrowserSession(user.id)
    browser_store.register(session)
    monkeypatch.setattr(agent_router, "get_browser_worker", lambda: _FakeWorker())
    try:
        yield session
    finally:
        browser_store.clear_all()


def test_ws_rejects_cross_origin_cswsh_before_accept(client: Any, fake_browser: _FakeBrowserSession) -> None:
    with pytest.raises(WebSocketDisconnect) as exc_info, client.websocket_connect(
        f"/api/v1/agent/browser/{fake_browser.run_id}/stream",
        headers={**HEADERS, "Origin": "https://evil.example"},
    ):
        pass
    assert exc_info.value.code == 1008
    assert fake_browser.screencast_started == 0


def test_ws_rejects_unauthenticated_and_cross_site_cookie_before_accept(
    client: Any, db: Any, user: Any, fake_browser: _FakeBrowserSession
) -> None:
    with pytest.raises(WebSocketDisconnect) as exc_info, client.websocket_connect(
        f"/api/v1/agent/browser/{fake_browser.run_id}/stream"
    ):
        pass
    assert exc_info.value.code == 1008

    # Cookie auth without Origin and without Sec-Fetch-Site: same-origin must reject.
    token = create_access_token(uuid.UUID(user.id))
    with pytest.raises(WebSocketDisconnect) as exc_cookie, client.websocket_connect(
        f"/api/v1/agent/browser/{fake_browser.run_id}/stream",
        cookies={ACCESS_COOKIE: token},
        headers={"Sec-Fetch-Site": "cross-site"},
    ):
        pass
    assert exc_cookie.value.code == 1008
    assert fake_browser.screencast_started == 0


def test_ws_unknown_run_4404_and_cross_user_4403_leak_zero_frames(
    client: Any, db: Any, fake_browser: _FakeBrowserSession
) -> None:
    missing_id = str(uuid.uuid4())
    with client.websocket_connect(f"/api/v1/agent/browser/{missing_id}/stream", headers=HEADERS) as ws:
        with pytest.raises(WebSocketDisconnect) as exc_missing:
            ws.receive_json()
        assert exc_missing.value.code == 4404

    other_user = User(id=str(uuid.uuid4()), email="hijack@example.com", name="Attacker")
    db.add(other_user)
    db.commit()
    other_token = create_access_token(uuid.UUID(other_user.id))

    with client.websocket_connect(
        f"/api/v1/agent/browser/{fake_browser.run_id}/stream",
        headers={"Authorization": f"Bearer {other_token}"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect) as exc_hijack:
            ws.receive_json()
        assert exc_hijack.value.code == 4403
    assert fake_browser.screencast_started == 0


def test_ws_streams_session_frames_forwards_input_and_guards_agent_control(
    client: Any, fake_browser: _FakeBrowserSession
) -> None:
    with client.websocket_connect(
        f"/api/v1/agent/browser/{fake_browser.run_id}/stream",
        headers={**HEADERS, "Origin": "http://localhost:3000"},
    ) as ws:
        first = ws.receive_json()
        assert first["type"] == "session"
        assert first["session"]["runId"] == fake_browser.run_id
        assert first["session"]["wsPath"] == f"/api/v1/agent/browser/{fake_browser.run_id}/stream"
        assert first["session"]["viewportWidth"] == 1280
        assert first["session"]["viewportHeight"] == 800

        frame_msg = ws.receive_json()
        assert frame_msg["type"] == "frame"
        assert frame_msg["mime"] == "image/jpeg"
        assert frame_msg["devicePixelRatio"] == 1.0
        assert frame_msg["data"]

        # Drain queued screencast frame if both initial & callback frames arrived.
        ws.send_json({"type": "ping"})
        pong_or_frame = ws.receive_json()
        if pong_or_frame["type"] == "frame":
            pong_or_frame = ws.receive_json()
        assert pong_or_frame == {"type": "pong"}

        # While agent controls browser, input/toolbar returns error frame without mutating session.
        ws.send_json({"type": "mouse", "action": "down", "x": 100, "y": 200, "button": "left"})
        err_msg = ws.receive_json()
        assert err_msg["type"] == "error"
        assert "take over" in err_msg["message"].lower()
        assert fake_browser.control == "agent"
        assert fake_browser.events == []

        # Socket stays alive after error; take over and send input + toolbar commands.
        fake_browser.take_over()
        ws.send_json({"type": "mouse", "action": "down", "x": 640, "y": 400, "button": "left"})
        ws.send_json({"type": "key", "action": "down", "key": "a", "code": "KeyA", "text": "a"})
        ws.send_json({"type": "paste", "text": "998877"})
        ws.send_json({"type": "toolbar", "action": "navigate", "url": "https://jobs.example.com/2"})

        updated = ws.receive_json()
        assert updated["type"] == "session"
        assert updated["session"]["currentUrl"] == "https://jobs.example.com/2"
        assert updated["session"]["canGoBack"] is True
        assert updated["session"]["canGoForward"] is False

        next_frame = ws.receive_json()
        assert next_frame["type"] == "frame"

    assert fake_browser.screencast_started == 1
    assert fake_browser.screencast_stopped == 1
    assert ("mouse", "down", 640.0, 400.0, "left", 1, 0.0, 0.0) in fake_browser.events
    assert ("key", "down", "a", "KeyA", "a", 0) in fake_browser.events
    assert ("paste", "998877") in fake_browser.events


def test_http_browser_toolbar_back_forward_reload_and_state_store_sync(
    client: Any, db: Any, user: Any, fake_browser: _FakeBrowserSession
) -> None:
    # Requires user take-over (409 while agent is in control).
    assert client.post(f"/api/v1/agent/browser/{fake_browser.run_id}/back", headers=HEADERS).status_code == 409
    assert client.post(f"/api/v1/agent/browser/{fake_browser.run_id}/forward", headers=HEADERS).status_code == 409
    assert client.post(f"/api/v1/agent/browser/{fake_browser.run_id}/reload", headers=HEADERS).status_code == 409

    r_take = client.post(f"/api/v1/agent/browser/{fake_browser.run_id}/take-over", headers=HEADERS)
    assert r_take.status_code == 200
    assert r_take.json()["wsPath"] == f"/api/v1/agent/browser/{fake_browser.run_id}/stream"

    r_nav = client.post(
        f"/api/v1/agent/browser/{fake_browser.run_id}/navigate",
        json={"url": "https://jobs.example.com/step-2"},
        headers=HEADERS,
    )
    assert r_nav.status_code == 200
    assert r_nav.json()["canGoBack"] is True
    assert r_nav.json()["canGoForward"] is False

    r_back = client.post(f"/api/v1/agent/browser/{fake_browser.run_id}/back", headers=HEADERS)
    assert r_back.status_code == 200
    assert r_back.json()["currentUrl"] == "https://jobs.example.com/1"
    assert r_back.json()["canGoBack"] is False
    assert r_back.json()["canGoForward"] is True

    r_fwd = client.post(f"/api/v1/agent/browser/{fake_browser.run_id}/forward", headers=HEADERS)
    assert r_fwd.status_code == 200
    assert r_fwd.json()["currentUrl"] == "https://jobs.example.com/step-2"
    assert r_fwd.json()["canGoBack"] is True
    assert r_fwd.json()["canGoForward"] is False

    r_reload = client.post(f"/api/v1/agent/browser/{fake_browser.run_id}/reload", headers=HEADERS)
    assert r_reload.status_code == 200
    assert r_reload.json()["currentUrl"] == "https://jobs.example.com/step-2"

    meta = browser_store.get_control_state(fake_browser.run_id)
    assert meta is not None
    assert meta["ws_path"] == f"/api/v1/agent/browser/{fake_browser.run_id}/stream"
    assert meta["viewport_width"] == 1280
    assert meta["viewport_height"] == 800
    assert meta["can_go_back"] is True
    assert meta["can_go_forward"] is False
    assert meta["takeover"] is True

    actions = {
        row.action
        for row in db.query(AuditLog).filter(AuditLog.user_id == user.id, AuditLog.entity_id == fake_browser.run_id)
    }
    assert {"browser.user_back", "browser.user_forward", "browser.user_reload"} <= actions


def test_ws_accepts_subprotocol_bearer_from_tauri_origin_and_rejects_bad_token(
    client: Any, user: Any, fake_browser: _FakeBrowserSession
) -> None:
    token = create_access_token(uuid.UUID(user.id))
    with client.websocket_connect(
        f"/api/v1/agent/browser/{fake_browser.run_id}/stream",
        headers={"Origin": "http://tauri.localhost"},
        subprotocols=["cios-bearer", token],
    ) as ws:
        first = ws.receive_json()
        assert first["type"] == "session"
        assert first["session"]["runId"] == fake_browser.run_id

    with pytest.raises(WebSocketDisconnect) as exc_bad, client.websocket_connect(
        f"/api/v1/agent/browser/{fake_browser.run_id}/stream",
        headers={"Origin": "http://tauri.localhost"},
        subprotocols=["cios-bearer", "not-a-valid-jwt"],
    ):
        pass
    assert exc_bad.value.code == 1008
