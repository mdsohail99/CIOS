"""Registry of live browser sessions (spec §20) backed by StateStore + ArtifactStorage.

Live Playwright objects remain in the process-local registry ``_sessions``
(they cannot be serialised), while routing/control metadata (``latest_by_user``,
``paused``, ``takeover``, registered ``artifact_keys`` / ``legacy_paths``) is
stored in :mod:`core.state_store`.

Resume upload files are materialised via :mod:`core.storage` (``ArtifactStorage``)
and stay alive for the whole session so Chromium can read them at submit time.
Closing the session (:func:`close_session` / :func:`remove`) deletes every
registered artifact key (with an ``os.unlink`` fallback for legacy raw paths).
"""
from __future__ import annotations

import glob
import os
import tempfile
import threading
import time
from collections.abc import Callable
from typing import Any

from ...core.state_store import get_state_store
from ...core.storage import get_artifact_storage

_lock = threading.Lock()
_sessions: dict[str, Any] = {}

# Orphaned legacy temp files older than this are swept.
RESUME_FILE_TTL_SECONDS = 24 * 3600
_META_TTL_SECONDS = 24 * 3600


def _latest_key(user_id: str) -> str:
    return f"browser:latest:{user_id}"


def _meta_key(run_id: str) -> str:
    return f"browser:meta:{run_id}"


CONTROL_AGENT = "agent"
CONTROL_USER = "user"
CONTROL_PAUSED = "paused"
_CONTROL_VALUES = (CONTROL_AGENT, CONTROL_USER, CONTROL_PAUSED)


def _control_key(run_id: str) -> str:
    return f"browser:control:{run_id}"


def control_of(session) -> str:
    """The session's control flag, in :data:`_CONTROL_VALUES` vocabulary."""
    if getattr(session, "control", CONTROL_AGENT) == "user":
        return CONTROL_USER
    if getattr(session, "paused", False):
        return CONTROL_PAUSED
    return CONTROL_AGENT


def set_control(run_id: str, value: str) -> None:
    """Write the run's control flag. Written *before* a transition so a
    browser thread already inside a fill sees Take Over immediately."""
    if value not in _CONTROL_VALUES:
        raise ValueError(f"Unknown browser control value: {value}")
    get_state_store().set(_control_key(run_id), value, ttl_seconds=_META_TTL_SECONDS)


def get_control(run_id: str) -> str | None:
    raw = get_state_store().get(_control_key(run_id))
    return raw if raw in _CONTROL_VALUES else None


def control_reader(run_id: str) -> Callable[[], str | None]:
    """Reader handed to the browser worker (``set_control_reader``)."""
    return lambda: get_control(run_id)


def _get_meta(run_id: str) -> dict[str, Any]:
    raw = get_state_store().get(_meta_key(run_id))
    if isinstance(raw, dict):
        return {
            "user_id": raw.get("user_id"),
            "paused": bool(raw.get("paused", False)),
            "takeover": bool(raw.get("takeover", False)),
            "ws_path": raw.get("ws_path"),
            "viewport_width": int(raw.get("viewport_width") or 1280),
            "viewport_height": int(raw.get("viewport_height") or 800),
            "can_go_back": bool(raw.get("can_go_back", False)),
            "can_go_forward": bool(raw.get("can_go_forward", False)),
            "artifact_keys": list(raw.get("artifact_keys") or []),
            "paths": list(raw.get("paths") or []),
        }
    return {
        "user_id": None,
        "paused": False,
        "takeover": False,
        "ws_path": None,
        "viewport_width": 1280,
        "viewport_height": 800,
        "can_go_back": False,
        "can_go_forward": False,
        "artifact_keys": [],
        "paths": [],
    }


def _set_meta(run_id: str, meta: dict[str, Any]) -> None:
    get_state_store().set(_meta_key(run_id), meta, ttl_seconds=_META_TTL_SECONDS)


def register(session) -> None:
    with _lock:
        _sessions[session.run_id] = session
        meta = _get_meta(session.run_id)
        meta["user_id"] = session.user_id
        meta["paused"] = bool(getattr(session, "paused", False))
        meta["takeover"] = getattr(session, "control", "agent") == "user"
        meta["ws_path"] = f"/api/v1/agent/browser/{session.run_id}/stream"
        meta["viewport_width"] = int(getattr(session, "viewport_width", 1280) or 1280)
        meta["viewport_height"] = int(getattr(session, "viewport_height", 800) or 800)
        meta["can_go_back"] = bool(getattr(session, "can_go_back", False))
        meta["can_go_forward"] = bool(getattr(session, "can_go_forward", False))
        _set_meta(session.run_id, meta)
        get_state_store().set(_latest_key(session.user_id), session.run_id, ttl_seconds=_META_TTL_SECONDS)
    set_control(session.run_id, control_of(session))


def sync_control_state(
    run_id: str,
    *,
    paused: bool | None = None,
    takeover: bool | None = None,
    ws_path: str | None = None,
    viewport_width: int | None = None,
    viewport_height: int | None = None,
    can_go_back: bool | None = None,
    can_go_forward: bool | None = None,
) -> None:
    """Persist updated pause / takeover / viewport metadata for ``run_id`` into StateStore."""
    with _lock:
        meta = _get_meta(run_id)
        if paused is not None:
            meta["paused"] = bool(paused)
        if takeover is not None:
            meta["takeover"] = bool(takeover)
        if ws_path is not None:
            meta["ws_path"] = ws_path
        if viewport_width is not None:
            meta["viewport_width"] = int(viewport_width)
        if viewport_height is not None:
            meta["viewport_height"] = int(viewport_height)
        if can_go_back is not None:
            meta["can_go_back"] = bool(can_go_back)
        if can_go_forward is not None:
            meta["can_go_forward"] = bool(can_go_forward)
        _set_meta(run_id, meta)


def get_control_state(run_id: str) -> dict[str, Any] | None:
    """Read persisted routing/control metadata for ``run_id`` from StateStore."""
    raw = get_state_store().get(_meta_key(run_id))
    return dict(raw) if isinstance(raw, dict) else None


def get(run_id: str):
    with _lock:
        return _sessions.get(run_id)


def latest_for_user(user_id: str):
    with _lock:
        run_id = get_state_store().get(_latest_key(user_id))
        return _sessions.get(run_id) if isinstance(run_id, str) else None


def list_for_user(user_id: str) -> list[Any]:
    """Return all registered live BrowserSessions belonging to ``user_id``."""
    uid = str(user_id)
    with _lock:
        return [s for s in _sessions.values() if str(getattr(s, "user_id", "")) == uid]


def register_resume_file(run_id: str, path: str, *, artifact_key: str | None = None) -> None:
    """Take ownership of a materialised resume file for a session.

    The file stays on disk until the session ends (see :func:`close_session`);
    Chromium reads the file's bytes at submit time, not at upload time.
    """
    with _lock:
        meta = _get_meta(run_id)
        if path and path not in meta["paths"]:
            meta["paths"].append(path)
        if artifact_key and artifact_key not in meta["artifact_keys"]:
            meta["artifact_keys"].append(artifact_key)
        _set_meta(run_id, meta)
    try:
        sweep_stale_resume_files()
    except Exception:  # noqa: BLE001, S110 — sweep is best-effort only
        pass


def resume_files(run_id: str) -> list[str]:
    """Materialised resume file paths currently owned by a session."""
    with _lock:
        return list(_get_meta(run_id)["paths"])


def discard_resume_files(run_id: str) -> int:
    """Delete every materialised resume artifact/file owned by a session.

    Deletes registered ``ArtifactStorage`` keys first, then falls back to
    ``os.unlink`` for any legacy raw filesystem paths. Returns how many
    files were deleted.
    """
    with _lock:
        meta = _get_meta(run_id)
        artifact_keys = list(meta["artifact_keys"])
        paths = list(meta["paths"])
        meta["artifact_keys"] = []
        meta["paths"] = []
        if meta.get("user_id") is not None or run_id in _sessions:
            _set_meta(run_id, meta)
        else:
            get_state_store().delete(_meta_key(run_id))

    storage = get_artifact_storage()
    deleted = 0
    handled_paths: set[str] = set()
    for key in artifact_keys:
        try:
            handled_paths.add(str(storage.local_path(key)))
        except (ValueError, NotImplementedError):
            pass
        try:
            if storage.delete(key):
                deleted += 1
        except (OSError, ValueError, NotImplementedError):
            pass

    for path in paths:
        if path in handled_paths and not os.path.exists(path):
            continue
        try:
            os.unlink(path)
            deleted += 1
        except OSError:
            pass
    return deleted


def sweep_stale_resume_files(max_age_seconds: int = RESUME_FILE_TTL_SECONDS,
                             temp_dir: str | None = None) -> int:
    """Best-effort sweep of orphaned legacy ``cios-resume-*.txt`` temp files.

    Deletes legacy temp files older than ``max_age_seconds`` that are not
    still registered to a live session. Never raises.
    """
    try:
        directory = temp_dir or tempfile.gettempdir()
        with _lock:
            live = {
                p
                for run_id in list(_sessions.keys())
                for p in _get_meta(run_id)["paths"]
            }
        now = time.time()
        deleted = 0
        for path in glob.glob(os.path.join(directory, "cios-resume-*.txt")):
            if path in live:
                continue
            try:
                if now - os.path.getmtime(path) > max_age_seconds:
                    os.unlink(path)
                    deleted += 1
            except OSError:
                pass
        return deleted
    except Exception:  # noqa: BLE001 — sweep must never break a request
        return 0


def close_session(run_id: str):
    """End a browser session: close its browser/profile, delete its
    materialised resume artifacts, and drop it from the registry and StateStore."""
    with _lock:
        session = _sessions.pop(run_id, None)
        store = get_state_store()
        if session is not None and store.get(_latest_key(session.user_id)) == run_id:
            store.delete(_latest_key(session.user_id))
    if session is not None:
        close = getattr(session, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001, S110 — best-effort teardown
                pass
    discard_resume_files(run_id)
    get_state_store().delete(_meta_key(run_id))
    get_state_store().delete(_control_key(run_id))
    return session


def remove(run_id: str) -> None:
    """Drop a session from the registry, closing it and deleting its
    materialised resume files (see :func:`close_session`)."""
    close_session(run_id)


def clear_all() -> int:
    """Test-only reset: close every registered session and empty the registry."""
    with _lock:
        run_ids = list(_sessions.keys())
    closed = 0
    for run_id in run_ids:
        try:
            if close_session(run_id) is not None:
                closed += 1
        except Exception:  # noqa: BLE001, S110 — best-effort teardown
            pass
    return closed


def close_sessions_for_job(user_id: str, job_id: str | None) -> int:
    """Close every live browser session of ``user_id`` for ``job_id``."""
    if not job_id:
        return 0
    with _lock:
        run_ids = [run_id for run_id, session in _sessions.items()
                   if getattr(session, "user_id", None) == user_id
                   and getattr(session, "job_id", None) == job_id]
    closed = 0
    for run_id in run_ids:
        try:
            if close_session(run_id) is not None:
                closed += 1
        except Exception:  # noqa: BLE001, S110 — best-effort teardown
            pass
    return closed
