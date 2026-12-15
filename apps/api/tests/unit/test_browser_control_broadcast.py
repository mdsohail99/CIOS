"""Browser control-flag persistence + immediate WS session broadcast (spec §20).

The control flag lives in the StateStore (``browser:control:{run_id}``) so a
browser thread already inside a fill sees Take Over / pause on its next step,
and every open viewport stream gets the new session immediately instead of
waiting for the next poll or screencast frame.
"""
from __future__ import annotations

import asyncio

from _helpers import HEADERS, make_job, make_master_resume


def _start_session(client, db, user) -> str:
    job = make_job(db)
    make_master_resume(db, user)
    run_id = client.post(
        "/api/v1/agent/chat", json={"message": f"Apply to job {job.id}"}, headers=HEADERS
    ).json()["browserRunId"]
    assert run_id
    return run_id


class _RecordingStream:
    """Fake WS stream: collects payloads pushed by ``broadcast_session``."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.payloads: list[dict] = []

    async def send(self, payload: dict) -> None:
        self.payloads.append(payload)

    def drain(self) -> list[dict]:
        # Runs the scheduled loop callbacks (and the delivery task they
        # create) without blocking on anything else.
        self.loop.run_until_complete(asyncio.sleep(0.05))
        return self.payloads

    def close(self) -> None:
        self.loop.close()


def _control(run_id: str) -> str | None:
    from src.plugins.agent import browser_store

    return browser_store.get_control(run_id)


def _router_module():
    # ``src.plugins.agent.router`` is shadowed by the APIRouter the package
    # re-exports, so resolve the module itself by name.
    import importlib

    return importlib.import_module("src.plugins.agent.router")


def test_take_over_writes_control_flag_and_broadcasts_session(client, db, user):
    agent_router = _router_module()
    
    run_id = _start_session(client, db, user)
    assert _control(run_id) == "agent"

    stream = _RecordingStream()
    agent_router._register_stream(run_id, stream.loop, stream.send)
    try:
        r = client.post(f"/api/v1/agent/browser/{run_id}/take-over", headers=HEADERS)
        assert r.status_code == 200, r.text
        assert _control(run_id) == "user"

        payloads = stream.drain()
        session_frames = [p for p in payloads if p.get("type") == "session"]
        assert session_frames, payloads
        assert session_frames[-1]["session"]["control"] == "user"
    finally:
        agent_router._unregister_stream(run_id, stream.loop, stream.send)
        stream.close()


def test_hand_back_writes_agent_and_broadcasts_refreshed_session(client, db, user):
    agent_router = _router_module()
    
    run_id = _start_session(client, db, user)
    assert client.post(
        f"/api/v1/agent/browser/{run_id}/take-over", headers=HEADERS
    ).status_code == 200
    assert client.post(
        f"/api/v1/agent/browser/{run_id}/navigate",
        json={"url": "https://example.com/job/987"}, headers=HEADERS,
    ).status_code == 200

    stream = _RecordingStream()
    agent_router._register_stream(run_id, stream.loop, stream.send)
    try:
        r = client.post(f"/api/v1/agent/browser/{run_id}/hand-back", headers=HEADERS)
        assert r.status_code == 200, r.text
        assert _control(run_id) == "agent"

        frames = [p for p in stream.drain() if p.get("type") == "session"]
        assert frames, "hand-back must push the refreshed session"
        latest = frames[-1]["session"]
        assert latest["control"] == "agent"
        assert latest["currentUrl"] == "https://example.com/job/987"
    finally:
        agent_router._unregister_stream(run_id, stream.loop, stream.send)
        stream.close()


def test_pause_resume_write_control_flag_and_broadcast(client, db, user):
    agent_router = _router_module()
    
    run_id = _start_session(client, db, user)
    stream = _RecordingStream()
    agent_router._register_stream(run_id, stream.loop, stream.send)
    try:
        assert client.post(
            f"/api/v1/agent/browser/{run_id}/pause", headers=HEADERS
        ).status_code == 200
        assert _control(run_id) == "paused"

        assert client.post(
            f"/api/v1/agent/browser/{run_id}/resume", headers=HEADERS
        ).status_code == 200
        assert _control(run_id) == "agent"

        frames = [p["session"] for p in stream.drain() if p.get("type") == "session"]
        assert len(frames) == 2, frames
        assert frames[0]["status"] == "paused" and frames[0]["paused"] is True
        assert frames[1]["paused"] is False
    finally:
        agent_router._unregister_stream(run_id, stream.loop, stream.send)
        stream.close()


def test_rejected_transition_restores_previous_control_flag(client, db, user):
    run_id = _start_session(client, db, user)
    assert client.post(
        f"/api/v1/agent/browser/{run_id}/take-over", headers=HEADERS
    ).status_code == 200
    assert _control(run_id) == "user"

    # Taking over twice is a 409 and must not leave a half-written flag.
    assert client.post(
        f"/api/v1/agent/browser/{run_id}/take-over", headers=HEADERS
    ).status_code == 409
    assert _control(run_id) == "user"

    assert client.post(
        f"/api/v1/agent/browser/{run_id}/hand-back", headers=HEADERS
    ).status_code == 200
    assert _control(run_id) == "agent"
    # Handing back twice is a 409 and the flag stays "agent".
    assert client.post(
        f"/api/v1/agent/browser/{run_id}/hand-back", headers=HEADERS
    ).status_code == 409
    assert _control(run_id) == "agent"


def test_stream_registry_cleans_up_on_close(client, db, user):
    agent_router = _router_module()
    from src.plugins.agent import browser_store
    
    run_id = _start_session(client, db, user)
    stream = _RecordingStream()
    try:
        agent_router._register_stream(run_id, stream.loop, stream.send)
        assert agent_router._streams[run_id] == {(stream.loop, stream.send)}

        agent_router._unregister_stream(run_id, stream.loop, stream.send)
        assert run_id not in agent_router._streams

        # Broadcast with nobody listening is a no-op, never an exception.
        agent_router.broadcast_session(
            run_id, agent_router._session_out(browser_store.get(run_id))
        )
    finally:
        stream.close()


def test_close_session_drops_control_flag(client, db, user):
    from src.plugins.agent import browser_store

    run_id = _start_session(client, db, user)
    assert _control(run_id) == "agent"

    browser_store.close_session(run_id)
    assert _control(run_id) is None
