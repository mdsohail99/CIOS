"""Unit tests for PR 2: multi-conversation threads, compaction, context meter, and channel sync."""
from __future__ import annotations

import asyncio
import sys
import types
import uuid
from datetime import UTC, datetime, timedelta
from unittest import mock

from _helpers import HEADERS

from src.models.models import AgentThread, Application, Job
from src.plugins.agent.subscribers import register as register_agent_subscribers
from src.plugins.channels.services.dispatcher import ChannelDispatcher


def _fake_litellm(reply: str = "Got it, continuing from our chat."):
    calls: list[dict] = []
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False

    def completion(**kw):
        calls.append(kw)
        msg = types.SimpleNamespace(role="assistant", content=reply, tool_calls=None)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])

    fake.completion = completion
    fake.completion_cost = lambda **kw: 0.005
    return fake, calls


def _connect_openai(client):
    client.put(
        "/api/v1/providers/openai/security",
        json={"enabled": True, "defaultModel": "gpt-4o-mini"},
        headers=HEADERS,
    )
    client.post(
        "/api/v1/providers/openai/key",
        json={"apiKey": "sk-test-thread-key-9999"},
        headers=HEADERS,
    )


def test_multi_turn_memory_persists_and_forwards_history_to_llm(client, db, user):
    db.query(AgentThread).filter(AgentThread.user_id == user.id).delete()
    db.commit()
    _connect_openai(client)
    fake, calls = _fake_litellm("Here is tip #2 expanded in detail.")

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        r1 = client.post(
            "/api/v1/agent/chat",
            json={"message": "Give me 3 tips for backend interviews"},
            headers=HEADERS,
        )
        assert r1.status_code == 200, r1.text
        body1 = r1.json()
        assert body1["threadId"]
        assert body1["context"]["messageCount"] == 2
        assert body1["context"]["budgetTokens"] == 32000

        r2 = client.post(
            "/api/v1/agent/chat",
            json={"message": "Explain #2 in more detail", "threadId": body1["threadId"]},
            headers=HEADERS,
        )
        assert r2.status_code == 200, r2.text
        body2 = r2.json()
        assert body2["threadId"] == body1["threadId"]
        assert body2["context"]["messageCount"] == 4

    assert len(calls) == 2
    turn2_msgs = calls[1]["messages"]
    assert any("Give me 3 tips for backend interviews" in str(m.get("content", "")) for m in turn2_msgs)
    assert any("Here is tip #2 expanded in detail." in str(m.get("content", "")) for m in turn2_msgs)

    # Thread list shows the auto-titled conversation
    listed = client.get("/api/v1/agent/threads", headers=HEADERS)
    assert listed.status_code == 200
    data = listed.json()
    assert data["activeThreadId"] == body1["threadId"]
    assert data["threads"][0]["title"].startswith("Give me 3 tips")


def test_thread_lifecycle_new_switch_compact_clear_delete(client, db, user):
    _connect_openai(client)
    fake, _calls = _fake_litellm("Summary bullet points of earlier chat.")

    # Create first thread and add 3 turns (6 messages)
    t1_resp = client.post("/api/v1/agent/threads", json={}, headers=HEADERS)
    assert t1_resp.status_code == 200
    t1_id = t1_resp.json()["thread"]["id"]

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        for i in range(3):
            r = client.post(
                "/api/v1/agent/chat",
                json={"message": f"Discussion turn {i + 1} about backend roles", "threadId": t1_id},
                headers=HEADERS,
            )
            assert r.status_code == 200

        # Compact thread -> reduces messageCount and sets hasSummary=True
        comp = client.post(f"/api/v1/agent/threads/{t1_id}/compact", headers=HEADERS)
        assert comp.status_code == 200, comp.text
        assert comp.json()["context"]["hasSummary"] is True
        assert comp.json()["context"]["compacted"] is True
        assert comp.json()["context"]["messageCount"] < 6

    # Create a second thread and switch back to first
    t2_resp = client.post("/api/v1/agent/threads", json={"title": "Canva prep"}, headers=HEADERS)
    assert t2_resp.status_code == 200
    t2_id = t2_resp.json()["thread"]["id"]
    assert t2_id != t1_id

    sw = client.post(f"/api/v1/agent/threads/{t1_id}/activate", headers=HEADERS)
    assert sw.status_code == 200
    assert sw.json()["thread"]["isActive"] is True

    # Clear thread removes messages and summary
    cl = client.post(f"/api/v1/agent/threads/{t1_id}/clear", headers=HEADERS)
    assert cl.status_code == 200
    assert cl.json()["messages"] == []
    assert cl.json()["context"]["hasSummary"] is False
    assert cl.json()["context"]["messageCount"] == 0

    # Delete thread removes it and activates remaining thread
    dl = client.delete(f"/api/v1/agent/threads/{t1_id}", headers=HEADERS)
    assert dl.status_code == 200
    assert dl.json()["activeThreadId"] == t2_id
    assert all(t["id"] != t1_id for t in dl.json()["threads"])


def test_desktop_never_auto_rollovers_after_12h_idle(client, db, user):
    r1 = client.post("/api/v1/agent/chat", json={"message": "hello desktop"}, headers=HEADERS)
    tid = r1.json()["threadId"]
    th = db.query(AgentThread).filter(AgentThread.id == tid).first()
    assert th is not None
    th.last_message_at = datetime.now(UTC) - timedelta(hours=20)
    db.commit()

    r2 = client.post("/api/v1/agent/chat", json={"message": "still on desktop", "threadId": tid}, headers=HEADERS)
    assert r2.status_code == 200
    assert r2.json()["threadId"] == tid
    assert r2.json()["context"]["messageCount"] == 4


def test_telegram_status_handoff_and_12h_idle_continue_or_new(client, db, user):
    register_agent_subscribers()

    # Seed one tracked application for /status menu
    job = Job(
        id=str(uuid.uuid4()),
        external_id="canva-staff-1",
        content_hash="hash-canva-staff-1",
        title="Staff Backend Engineer",
        company="Canva",
        location="Remote",
        source="seek",
        url="https://example.com/jobs/canva-staff-backend",
        description="Distributed systems",
    )
    db.add(job)
    db.flush()
    db.add(Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id, status="interview"))
    db.commit()

    # 1) Create an active Web conversation
    r_web = client.post("/api/v1/agent/chat", json={"message": "Show my applications"}, headers=HEADERS)
    assert r_web.status_code == 200
    web_tid = r_web.json()["threadId"]

    sent: list[dict] = []

    class _FakeTg:
        configured = True
        allowed_user_id = "12345"
        chat_id = "12345"

        def is_allowed(self, sender_id):
            return str(sender_id) == "12345"

        async def answer_callback(self, qid, text=""):
            return {"ok": True}

        async def send(self, chat_id, text, *, reply_markup=None, parse_mode=None):
            sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
            return {"ok": True}

    disp = ChannelDispatcher(telegram_transport=_FakeTg())

    # 2) /status shows active chat + recent application + inline buttons
    status_res = asyncio.run(
        disp.process_telegram_update(
            db, user, {"message": {"from": {"id": 12345}, "chat": {"id": 12345}, "text": "/status"}}
        )
    )
    assert status_res["ok"] is True
    assert "Staff Backend Engineer at Canva" in status_res["reply"]
    assert "Active chat:" in status_res["reply"]
    assert status_res["reply_markup"] is not None

    # 3) Active (<12h) handoff from Web -> Telegram prepends continuing notice
    handoff_res = asyncio.run(
        disp.process_telegram_update(
            db, user, {"message": {"from": {"id": 12345}, "chat": {"id": 12345}, "text": "Show my applications"}}
        )
    )
    assert handoff_res["ok"] is True
    assert "Continuing active chat:" in handoff_res["reply"]

    # 4) Make active thread idle > 12h -> Telegram prompts Continue vs Start New Chat
    th = db.query(AgentThread).filter(AgentThread.id == web_tid).first()
    assert th is not None
    th.last_message_at = datetime.now(UTC) - timedelta(hours=14)
    db.commit()

    idle_res = asyncio.run(
        disp.process_telegram_update(
            db, user, {"message": {"from": {"id": 12345}, "chat": {"id": 12345}, "text": "Show my applications"}}
        )
    )
    assert idle_res["action"] == "thread_idle_prompt"
    assert "idle for over 12 hours" in idle_res["reply"]
    assert idle_res["reply_markup"] is not None

    # 5) Tap "Start New Chat" (th:new_run) -> creates new thread and runs pending message!
    cb_res = asyncio.run(
        disp.process_telegram_update(
            db,
            user,
            {
                "callback_query": {
                    "id": "q1",
                    "from": {"id": 12345},
                    "message": {"chat": {"id": 12345}},
                    "data": "th:new_run",
                }
            },
        )
    )
    assert cb_res["ok"] is True
    assert cb_res["action"] == "agent_chat"
    assert "Staff Backend Engineer" in cb_res["reply"]

    # Active thread is now a brand-new thread (old web thread preserved in history)
    listed = client.get("/api/v1/agent/threads", headers=HEADERS).json()
    assert listed["activeThreadId"] != web_tid
    assert len(listed["threads"]) >= 2
