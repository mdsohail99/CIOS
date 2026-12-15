"""BrowserWorker Protocol & LocalPlaywrightBrowserWorker adapter for the Browser Viewport.

Provides a clean transport-agnostic boundary so WebRTC or remote container
drivers can swap in behind :class:`BrowserWorker` without touching agent routes
or UI state contracts.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ..service_loader import load_browser_worker


@dataclass(slots=True)
class BrowserFrame:
    """Single Browser Viewport video/screenshot frame (base64-encoded image)."""

    data: str
    mime_type: str = "image/jpeg"
    width: int = 1280
    height: int = 800
    timestamp: str | float | None = None
    url: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> BrowserFrame:
        return cls(
            data=str(payload.get("data") or ""),
            mime_type=str(payload.get("mimeType") or "image/jpeg"),
            width=int(payload.get("width") or 1280),
            height=int(payload.get("height") or 800),
            timestamp=payload.get("timestamp"),
            url=str(payload.get("url") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "data": self.data,
            "mimeType": self.mime_type,
            "width": self.width,
            "height": self.height,
            "timestamp": self.timestamp,
            "url": self.url,
        }


@dataclass(slots=True)
class BrowserSessionMeta:
    """Public snapshot metadata for an active Browser Viewport session."""

    run_id: str
    user_id: str
    status: str = "idle"
    control: str = "agent"
    paused: bool = False
    current_url: str = ""
    live: bool = False
    can_go_back: bool = False
    can_go_forward: bool = False
    viewport_width: int = 1280
    viewport_height: int = 800
    job_id: str | None = None
    job_title: str = ""
    application_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_session(cls, session: Any) -> BrowserSessionMeta:
        snap = session.to_dict() if hasattr(session, "to_dict") else {}
        return cls(
            run_id=str(snap.get("runId") or getattr(session, "run_id", "")),
            user_id=str(snap.get("userId") or getattr(session, "user_id", "")),
            status=str(snap.get("status") or getattr(session, "status", "idle")),
            control=str(snap.get("control") or getattr(session, "control", "agent")),
            paused=bool(snap.get("paused", getattr(session, "paused", False))),
            current_url=str(snap.get("currentUrl") or getattr(session, "current_url", "")),
            live=bool(snap.get("live", getattr(session, "live", False))),
            can_go_back=bool(snap.get("canGoBack", getattr(session, "can_go_back", False))),
            can_go_forward=bool(snap.get("canGoForward", getattr(session, "can_go_forward", False))),
            viewport_width=int(
                snap["viewportWidth"]
                if snap.get("viewportWidth") is not None
                else (getattr(session, "viewport_width", 1280) or 1280)
            ),
            viewport_height=int(
                snap["viewportHeight"]
                if snap.get("viewportHeight") is not None
                else (getattr(session, "viewport_height", 800) or 800)
            ),
            job_id=snap.get("jobId", getattr(session, "job_id", None)),
            job_title=str(snap.get("jobTitle") or getattr(session, "job_title", "")),
            application_id=snap.get("applicationId", getattr(session, "application_id", None)),
        )


@runtime_checkable
class BrowserWorker(Protocol):
    """Transport-agnostic driver contract for Browser Viewport sessions."""

    def resolve_profile_dir(self, user_id: str, base_dir: str | Path | None = None) -> Path: ...

    def create_session(
        self,
        *,
        user_id: str,
        run_id: str | None = None,
        job_id: str | None = None,
        job_title: str = "",
        application_id: str | None = None,
        dry_run: bool | None = None,
    ) -> Any: ...

    def start_screencast(
        self,
        session: Any,
        on_frame: Callable[[BrowserFrame], None] | None = None,
    ) -> dict[str, Any]: ...

    def stop_screencast(self, session: Any) -> None: ...

    def capture_frame(self, session: Any) -> BrowserFrame | None: ...

    def dispatch_mouse(
        self,
        session: Any,
        action: str,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delta_x: float = 0.0,
        delta_y: float = 0.0,
    ) -> None: ...

    def dispatch_key(
        self,
        session: Any,
        action: str,
        key: str,
        *,
        code: str = "",
        text: str = "",
        modifiers: int = 0,
    ) -> None: ...

    def insert_text(self, session: Any, text: str) -> None: ...

    def go_back(self, session: Any) -> dict[str, Any]: ...

    def go_forward(self, session: Any) -> dict[str, Any]: ...

    def reload(self, session: Any) -> dict[str, Any]: ...

    def navigate_by_user(self, session: Any, url: str) -> dict[str, Any]: ...

    def list_tabs(self, session: Any) -> list[dict[str, Any]]: ...

    def switch_tab(self, session: Any, index: int) -> list[dict[str, Any]]: ...

    def close_tab(self, session: Any, index: int) -> list[dict[str, Any]]: ...

    def set_control_reader(
        self, session: Any, reader: Callable[[], str | None] | None
    ) -> None: ...

    def observe_live_state(self, session: Any) -> dict[str, Any]: ...

    def close_session(self, session: Any) -> None: ...


class LocalPlaywrightBrowserWorker:
    """In-process BrowserWorker backed by ``services/browser-worker``."""

    def _mod(self) -> Any:
        return load_browser_worker()

    def resolve_profile_dir(self, user_id: str, base_dir: str | Path | None = None) -> Path:
        return Path(self._mod().get_user_browser_profile_dir(user_id, base_dir=base_dir))

    def create_session(
        self,
        *,
        user_id: str,
        run_id: str | None = None,
        job_id: str | None = None,
        job_title: str = "",
        application_id: str | None = None,
        dry_run: bool | None = None,
    ) -> Any:
        return self._mod().BrowserSession(
            user_id=user_id,
            run_id=run_id,
            job_id=job_id,
            job_title=job_title,
            application_id=application_id,
            dry_run=dry_run,
        )

    def start_screencast(
        self,
        session: Any,
        on_frame: Callable[[BrowserFrame], None] | None = None,
    ) -> dict[str, Any]:
        adapter: Callable[[dict[str, Any]], None] | None = None
        if on_frame is not None:
            def _emit(raw: dict[str, Any]) -> None:
                on_frame(BrowserFrame.from_dict(raw))

            adapter = _emit
        return dict(session.start_screencast(on_frame=adapter))

    def stop_screencast(self, session: Any) -> None:
        session.stop_screencast()

    def capture_frame(self, session: Any) -> BrowserFrame | None:
        raw = session.capture_viewport_frame()
        return BrowserFrame.from_dict(raw) if isinstance(raw, dict) else None

    def dispatch_mouse(
        self,
        session: Any,
        action: str,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delta_x: float = 0.0,
        delta_y: float = 0.0,
    ) -> None:
        session.dispatch_mouse(
            action,
            x,
            y,
            button=button,
            click_count=click_count,
            delta_x=delta_x,
            delta_y=delta_y,
        )

    def dispatch_key(
        self,
        session: Any,
        action: str,
        key: str,
        *,
        code: str = "",
        text: str = "",
        modifiers: int = 0,
    ) -> None:
        session.dispatch_key(action, key, code=code, text=text, modifiers=modifiers)

    def insert_text(self, session: Any, text: str) -> None:
        session.insert_text(text)

    def go_back(self, session: Any) -> dict[str, Any]:
        return dict(session.go_back())

    def go_forward(self, session: Any) -> dict[str, Any]:
        return dict(session.go_forward())

    def reload(self, session: Any) -> dict[str, Any]:
        return dict(session.reload())

    def navigate_by_user(self, session: Any, url: str) -> dict[str, Any]:
        return dict(session.navigate_by_user(url))

    def list_tabs(self, session: Any) -> list[dict[str, Any]]:
        if hasattr(session, "list_tabs"):
            return list(session.list_tabs())
        current_url = str(getattr(session, "current_url", "") or "")
        if current_url:
            return [
                {
                    "index": 0,
                    "title": str(getattr(session, "job_title", "") or ""),
                    "url": current_url,
                    "active": True,
                }
            ]
        return []

    def switch_tab(self, session: Any, index: int) -> list[dict[str, Any]]:
        return list(session.switch_tab(index))

    def close_tab(self, session: Any, index: int) -> list[dict[str, Any]]:
        return list(session.close_tab(index))

    def set_control_reader(
        self, session: Any, reader: Callable[[], str | None] | None
    ) -> None:
        session.set_control_reader(reader)

    def observe_live_state(self, session: Any) -> dict[str, Any]:
        return dict(session.observe_live_state())

    def close_session(self, session: Any) -> None:
        session.close()


_DEFAULT_WORKER = LocalPlaywrightBrowserWorker()


def get_browser_worker() -> BrowserWorker:
    """Return the active :class:`BrowserWorker` implementation."""
    return _DEFAULT_WORKER


def resolve_user_profile_dir(user_id: str, base_dir: str | Path | None = None) -> Path:
    """Resolve and secure the persistent per-user Chromium profile directory."""
    return _DEFAULT_WORKER.resolve_profile_dir(user_id, base_dir=base_dir)
