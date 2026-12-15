"""Unit tests for PR 4: live SSE tool_start / tool_result / card / token streaming and cancellation."""
from __future__ import annotations

import json
import sys
import threading
import types
from unittest import mock

from _helpers import HEADERS

from src.plugins.agent.service_loader import load_agent_worker


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in raw.split("\n\n"):
        if not block.strip():
            continue
        ev = None
        data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:].strip()
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if ev is not None and isinstance(data, dict):
            frames.append((ev, data))
    return frames


def test_stream_emits_live_tool_start_and_tool_result_frames(client, db, user, monkeypatch):
    import importlib

    agent_router = importlib.import_module("src.plugins.agent.router")
    from src.plugins.agent import runner as runner_mod

    # Share the test SQLite session factory with the streaming thread
    monkeypatch.setattr(agent_router, "_stream_db_session", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    client.put(
        "/api/v1/providers/openai/security",
        json={"enabled": True, "defaultModel": "gpt-4o-mini"},
        headers=HEADERS,
    )
    client.post("/api/v1/providers/openai/key", json={"apiKey": "sk-test-stream-key"}, headers=HEADERS)

    tc = types.SimpleNamespace(
        id="c1",
        type="function",
        function=types.SimpleNamespace(name="search_jobs", arguments=json.dumps({"query": "python"})),
    )
    responses = [
        types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(role="assistant", content=None, tool_calls=[tc]), finish_reason="tool_calls")]),
        types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(role="assistant", content="Found 1 matching Python role.", tool_calls=None), finish_reason="stop")]),
    ]
    idx = {"i": 0}
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: responses[min(idx.update(i=idx["i"] + 1) or idx["i"] - 1, len(responses) - 1)]
    fake.completion_cost = lambda **kw: 0.01

    monkeypatch.setattr(
        runner_mod.AgentToolContext,
        "search_jobs_tool",
        lambda self, p, c: {
            "reply": "Found 1 Python role.",
            "cards": [{"title": "Senior Python Engineer", "company": "Canva"}],
            "summary": {"count": 1},
        },
    )

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        r = client.post(
            "/api/v1/agent/chat/stream",
            json={"message": "Find Python jobs and summarize them"},
            headers=HEADERS,
        )
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    event_names = [e for e, _ in frames]
    assert event_names[0] == "started"
    assert "tool_start" in event_names
    assert "tool_result" in event_names
    assert "card" in event_names
    assert "token" in event_names
    assert event_names[-1] == "done"
    assert event_names.index("tool_start") < event_names.index("tool_result") < event_names.index("done")
    done_payload = frames[-1][1]
    assert done_payload["threadId"]
    assert isinstance(done_payload["context"], dict)


def test_agent_runner_cancel_check_stops_multi_step_loop():
    graph, _ = load_agent_worker()
    cancel_flag = threading.Event()
    calls = []

    tc = types.SimpleNamespace(
        id="c1",
        type="function",
        function=types.SimpleNamespace(name="search_jobs", arguments=json.dumps({"query": "rust"})),
    )
    resp = types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=types.SimpleNamespace(role="assistant", content=None, tool_calls=[tc]), finish_reason="tool_calls")]
    )
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: calls.append(kw) or resp
    fake.completion_cost = lambda **kw: 0.01

    def _search_and_cancel(params, ctx):
        cancel_flag.set()
        return {"reply": "Step 1 done.", "summary": {"count": 1}}

    events: list[tuple[str, dict]] = []
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"search_jobs": _search_and_cancel},
            provider="openai",
            model="gpt-4o-mini",
        )
        res = runner.run(
            "Find rust roles and recommend one",
            user_id="u1",
            on_event=lambda ev, p: events.append((ev, p)),
            cancel_check=cancel_flag.is_set,
        )

    assert len(calls) == 1
    assert res["status"] == "cancelled"
    assert [ev for ev, _ in events][:2] == ["tool_start", "tool_result"]


def _stream_chunk(content=None, *, tool_calls=None, finish_reason=None):
    delta = types.SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = types.SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return types.SimpleNamespace(choices=[choice])


def _tc_delta(index: int, *, call_id=None, name=None, arguments=None):
    fn = types.SimpleNamespace(name=name, arguments=arguments)
    return types.SimpleNamespace(index=index, id=call_id, type="function", function=fn)


def test_stream_tokens_true_streams_prose_incrementally_and_restores_split_pii():
    """Phase 6.3: stream=True assembles streamed tool_calls without prose leaks,
    then streams final prose chunks incrementally with split <REDACTED_*> restoration."""
    graph, _ = load_agent_worker()
    calls: list[dict] = []

    turn1_chunks = [
        _stream_chunk(tool_calls=[_tc_delta(0, call_id="c1", name="search_jobs", arguments='{"qu')]),
        _stream_chunk(tool_calls=[_tc_delta(0, arguments='ery": "python"}')]),
        _stream_chunk(finish_reason="tool_calls"),
    ]
    turn2_chunks = [
        _stream_chunk("Hello "),
        _stream_chunk("<REDA"),
        _stream_chunk("CTED_EMAIL_1>"),
        _stream_chunk(", found 1 role!"),
        _stream_chunk(finish_reason="stop"),
    ]
    turn_streams = [iter(turn1_chunks), iter(turn2_chunks)]
    idx = {"i": 0}

    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False

    def _completion(**kw):
        calls.append(kw)
        s = turn_streams[min(idx["i"], len(turn_streams) - 1)]
        idx["i"] += 1
        return s

    fake.completion = _completion
    fake.completion_cost = lambda **kw: 0.01

    events: list[tuple[str, dict]] = []
    seen_queries: list[str] = []

    def _search(params, ctx):
        seen_queries.append(params.get("query", ""))
        return {"reply": "Found 1 Python role.", "summary": {"count": 1}}

    def _restore(val):
        if isinstance(val, str):
            return val.replace("<REDACTED_EMAIL_1>", "alice@example.com")
        return val

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"search_jobs": _search},
            provider="openai",
            model="gpt-4o-mini",
        )
        res = runner.run(
            "Find Python jobs and summarize them",
            user_id="u1",
            pii_restore=_restore,
            on_event=lambda ev, p: events.append((ev, p)),
            stream_tokens=True,
        )

    assert len(calls) == 2
    assert all(c.get("stream") is True for c in calls)
    assert seen_queries == ["python"]
    assert res["streamed_tokens"] is True

    token_chunks = [p["text"] for ev, p in events if ev == "token"]
    # Incremental chunks emitted (not one single lump) and split placeholder never leaked raw.
    assert len(token_chunks) >= 3
    assert all("<REDA" not in c and "CTED_EMAIL" not in c for c in token_chunks)
    assert "".join(token_chunks) == "Hello alice@example.com, found 1 role!"

    # Tool events preceded streamed prose tokens.
    ev_names = [ev for ev, _ in events]
    assert ev_names.index("tool_start") < ev_names.index("tool_result") < ev_names.index("token")


def test_sse_route_uses_true_streaming_without_duplicate_word_split_tokens(
    client, db, user, monkeypatch
):
    """End-to-end /api/v1/agent/chat/stream emits live token chunks once (no duplicate fallback)."""
    import importlib

    agent_router = importlib.import_module("src.plugins.agent.router")
    monkeypatch.setattr(agent_router, "_stream_db_session", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    user.email = "sara.stream@example.com"
    db.commit()
    client.put(
        "/api/v1/providers/openai/security",
        json={"enabled": True, "defaultModel": "gpt-4o-mini"},
        headers=HEADERS,
    )
    client.post(
        "/api/v1/providers/openai/key",
        json={"apiKey": "sk-test-live-delta-key-777"},
        headers=HEADERS,
    )
    client.put("/api/v1/providers/routing", json={"scrubPiiForCloud": True}, headers=HEADERS)

    calls: list[dict] = []
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False

    def _completion(**kw):
        import re

        calls.append(kw)
        # Echo back the actual scrubbed placeholder split across two chunks + an API key canary.
        user_msg = kw["messages"][-1]["content"]
        match = re.search(r"<REDACTED_[^>]+>", user_msg)
        assert match is not None, f"Expected PII placeholder in scrubbed user message: {user_msg}"
        placeholder = match.group(0)
        half = len(placeholder) // 2
        return iter(
            [
                _stream_chunk("Hi "),
                _stream_chunk(placeholder[:half]),
                _stream_chunk(placeholder[half:] + " "),
                _stream_chunk("ready! sk-test-live-delta-key-777"),
                _stream_chunk(finish_reason="stop"),
            ]
        )

    fake.completion = _completion
    fake.completion_cost = lambda **kw: 0.01

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        r = client.post(
            "/api/v1/agent/chat/stream",
            json={"message": "Say hi to sara.stream@example.com"},
            headers=HEADERS,
        )

    assert r.status_code == 200, r.text
    assert calls and calls[0].get("stream") is True
    assert "sk-test-live-delta-key-777" not in r.text
    frames = _parse_sse(r.text)
    token_texts = [p["text"] for ev, p in frames if ev == "token"]
    combined = "".join(token_texts)
    assert "sara.stream@example.com" in combined
    assert "ready!" in combined
    # Must NOT duplicate the reply via fallback word-splitting.
    assert combined.count("ready!") == 1
    assert frames[0][0] == "started"
    assert frames[-1][0] == "done"


def test_stream_tokens_mid_stream_cancellation():
    graph, _ = load_agent_worker()
    cancel_flag = threading.Event()
    yielded: list[str] = []

    def _chunk_gen():
        for part in ("First ", "Second ", "Third "):
            yielded.append(part)
            yield _stream_chunk(part)
        yield _stream_chunk(finish_reason="stop")

    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: _chunk_gen()
    fake.completion_cost = lambda **kw: 0.01

    received: list[str] = []

    def _on_event(ev, payload):
        if ev == "token":
            received.append(payload["text"])
            cancel_flag.set()

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner({}, provider="openai", model="gpt-4o-mini")
        res = runner.run(
            "Tell me a long story",
            user_id="u1",
            on_event=_on_event,
            cancel_check=cancel_flag.is_set,
            stream_tokens=True,
        )

    assert res["status"] == "cancelled"
    assert received == ["First "]
    assert len(yielded) <= 2


def test_stream_scrubs_bpe_split_secrets_across_chunk_boundaries():
    """Review Fix 2: BPE-split API keys (sk-, AQ., Bearer, custom resolved_key) never leak."""
    graph, _ = load_agent_worker()
    custom_key = "custom-vault-key-778899"
    chunks = [
        _stream_chunk("Key1: sk"),
        _stream_chunk("-live-secret123 "),
        _stream_chunk("Key2: AQ"),
        _stream_chunk(".VertexSecret456 "),
        _stream_chunk("Auth: Bear"),
        _stream_chunk("er tok_xyz789 "),
        _stream_chunk("Custom: custom-va"),
        _stream_chunk("ult-key-778899 done."),
        _stream_chunk(finish_reason="stop"),
    ]
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: iter(chunks)
    fake.completion_cost = lambda **kw: 0.01

    emitted: list[str] = []
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {},
            provider="openai",
            model="gpt-4o-mini",
            api_key_resolver=lambda: custom_key,
        )
        res = runner.run(
            "Check my keys",
            user_id="u1",
            on_event=lambda ev, p: emitted.append(p["text"]) if ev == "token" else None,
            stream_tokens=True,
        )

    combined = "".join(emitted)
    for leaked in (
        "secret123",
        "VertexSecret456",
        "tok_xyz789",
        "custom-vault-key-778899",
        "ult-key-778899",
    ):
        assert leaked not in combined
        assert leaked not in res["reply"]
    assert combined.count("[REDACTED]") >= 4
    assert "done." in combined


def test_stream_pre_tool_narration_then_must_stop_does_not_swallow_final_reply(
    client, db, user, monkeypatch
):
    """Review Fix 3: pre-tool narration + tool must_stop still emits the final tool status reply."""
    import importlib

    agent_router = importlib.import_module("src.plugins.agent.router")
    from src.plugins.agent import runner as runner_mod

    monkeypatch.setattr(agent_router, "_stream_db_session", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    client.put(
        "/api/v1/providers/openai/security",
        json={"enabled": True, "defaultModel": "gpt-4o-mini"},
        headers=HEADERS,
    )
    client.post("/api/v1/providers/openai/key", json={"apiKey": "sk-test-pretool-key"}, headers=HEADERS)

    # Turn 1 narrates prose first, then emits a browser_open_job tool call (which triggers must_stop).
    turn1 = [
        _stream_chunk("Opening the application page now..."),
        _stream_chunk(tool_calls=[_tc_delta(0, call_id="c1", name="browser_open_job", arguments='{"job_id":"j1"}')]),
        _stream_chunk(finish_reason="tool_calls"),
    ]
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: iter(turn1)
    fake.completion_cost = lambda **kw: 0.01

    monkeypatch.setattr(
        runner_mod.AgentToolContext,
        "browser_open_job_tool",
        lambda self, p, c: {
            "reply": "Opened job form — stopped before Submit.",
            "browser_run_id": "br-999",
            "summary": {"status": "ready-to-submit"},
        },
    )

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        r = client.post(
            "/api/v1/agent/chat/stream",
            json={"message": "Walk me through opening the browser for job j1"},
            headers=HEADERS,
        )

    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    combined_tokens = "".join(p["text"] for ev, p in frames if ev == "token")
    assert "Opening the application page now..." in combined_tokens
    assert "Opened job form — stopped before Submit." in combined_tokens


def test_stream_length_retry_clears_stale_deferred_prose():
    """Review Fix 3: finish_reason=='length' retry clears stale deferred_prose."""
    graph, _ = load_agent_worker()
    calls: list[dict] = []
    responses = [
        # Iteration 1 starts with ``` so prose is deferred, then truncates with finish_reason="length".
        iter([
            _stream_chunk("```markdown\nTruncated draft"),
            _stream_chunk(finish_reason="length"),
        ]),
        # Retry returns full extended completion.
        iter([
            _stream_chunk("Complete extended answer."),
            _stream_chunk(finish_reason="stop"),
        ]),
    ]
    idx = {"i": 0}
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False

    def _completion(**kw):
        calls.append(kw)
        s = responses[min(idx["i"], len(responses) - 1)]
        idx["i"] += 1
        return s

    fake.completion = _completion
    fake.completion_cost = lambda **kw: 0.01

    tokens: list[str] = []
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner({}, provider="openai", model="gpt-4o-mini")
        res = runner.run(
            "Give me interview tips",
            user_id="u1",
            on_event=lambda ev, p: tokens.append(p["text"]) if ev == "token" else None,
            stream_tokens=True,
        )

    assert len(calls) == 2
    assert calls[1]["max_tokens"] == 8192
    assert res["reply"] == "Complete extended answer."
    combined = "".join(tokens)
    assert "Truncated draft" not in combined
    assert "Complete extended answer." in combined


def test_stream_closes_iterator_on_mid_stream_cancellation():
    """Review Fix 4: underlying stream.close() is invoked on cancel/break."""
    graph, _ = load_agent_worker()
    cancel_flag = threading.Event()

    class _ClosableStream:
        def __init__(self):
            self.closed = False
            self._items = iter([_stream_chunk("Part 1 "), _stream_chunk("Part 2 ")])

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._items)

        def close(self):
            self.closed = True

    stream_obj = _ClosableStream()
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: stream_obj
    fake.completion_cost = lambda **kw: 0.01

    def _on_event(ev, _p):
        if ev == "token":
            cancel_flag.set()

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner({}, provider="openai", model="gpt-4o-mini")
        res = runner.run(
            "Tell me something",
            user_id="u1",
            on_event=_on_event,
            cancel_check=cancel_flag.is_set,
            stream_tokens=True,
        )

    assert res["status"] == "cancelled"
    assert stream_obj.closed is True


def test_stream_legacy_json_held_across_1_and_2_backtick_chunks():
    """Review Fix 5: 1-backtick and 2-backtick leading chunks hold legacy JSON without leaking."""
    graph, _ = load_agent_worker()
    chunks = [
        _stream_chunk("`"),
        _stream_chunk("`"),
        _stream_chunk('`json\n{"tool": "search_jobs", "params": {"query": "go"}}\n```'),
        _stream_chunk(finish_reason="stop"),
    ]
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: iter(chunks)
    fake.completion_cost = lambda **kw: 0.01

    seen_queries: list[str] = []
    token_events: list[str] = []
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"search_jobs": lambda p, c: seen_queries.append(p.get("query", "")) or {"reply": "Found 1 Go role."}},
            provider="ollama",
            model="llama3",
        )
        res = runner.run(
            "Find Go roles and recommend one",
            user_id="u1",
            on_event=lambda ev, p: token_events.append(p["text"]) if ev == "token" else None,
            stream_tokens=True,
        )

    assert seen_queries == ["go"]
    assert token_events == []
    assert res["streamed_tokens"] is False
    assert "Found 1 Go role." in res["reply"]


def test_stream_tool_call_deltas_without_index_do_not_clobber_and_preserve_psf():
    """Review Fix 7: index=None with distinct ids allocates separate slots; empty psf won't wipe thought_signature."""
    graph, _ = load_agent_worker()

    def _delta_no_index(*, call_id=None, name=None, arguments=None, psf=None):
        return types.SimpleNamespace(
            index=None,
            id=call_id,
            type="function",
            function=types.SimpleNamespace(name=name, arguments=arguments),
            provider_specific_fields=psf,
        )

    turn1 = [
        _stream_chunk(
            tool_calls=[
                _delta_no_index(
                    call_id="call_a",
                    name="search_jobs",
                    arguments='{"query":"python"}',
                    psf={"thought_signature": "sig-keep"},
                )
            ]
        ),
        _stream_chunk(
            tool_calls=[
                _delta_no_index(
                    call_id="call_a",
                    arguments="",
                    psf={},
                )
            ]
        ),
        _stream_chunk(
            tool_calls=[
                _delta_no_index(
                    call_id="call_b",
                    name="get_applications",
                    arguments="{}",
                )
            ]
        ),
        _stream_chunk(finish_reason="tool_calls"),
    ]
    turn2 = [
        _stream_chunk("Checked both jobs and applications."),
        _stream_chunk(finish_reason="stop"),
    ]
    calls: list[dict] = []
    streams = [iter(turn1), iter(turn2)]
    idx = {"i": 0}
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False

    def _completion(**kw):
        calls.append(kw)
        s = streams[min(idx["i"], len(streams) - 1)]
        idx["i"] += 1
        return s

    fake.completion = _completion
    fake.completion_cost = lambda **kw: 0.01

    ran_tools: list[str] = []
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {
                "search_jobs": lambda p, c: ran_tools.append("search_jobs") or {"reply": "1 job"},
                "get_applications": lambda p, c: ran_tools.append("get_applications") or {"reply": "1 app"},
            },
            provider="google-gemini",
            model="gemini-3-flash-preview",
        )
        res = runner.run(
            "Check jobs and applications",
            user_id="u1",
            on_event=lambda _ev, _p: None,
            stream_tokens=True,
        )

    assert ran_tools == ["search_jobs", "get_applications"]
    assert res["reply"] == "Checked both jobs and applications."
    turn2_assistant = calls[1]["messages"][2]
    assert len(turn2_assistant["tool_calls"]) == 2
    assert turn2_assistant["tool_calls"][0]["id"] == "call_a"
    assert turn2_assistant["tool_calls"][0]["provider_specific_fields"] == {"thought_signature": "sig-keep"}
    assert turn2_assistant["tool_calls"][1]["id"] == "call_b"
