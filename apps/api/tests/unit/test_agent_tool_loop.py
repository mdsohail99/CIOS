"""Unit tests for PR 1: native multi-turn LiteLLM tool-calling loop in AgentRunner."""
from __future__ import annotations

import json
import sys
import types
from unittest import mock

import pytest
from _helpers import HEADERS

from src.plugins.agent.service_loader import load_agent_worker


def _tool_call_obj(call_id: str, name: str, params: dict, *, provider_specific_fields=None):
    fn = types.SimpleNamespace(name=name, arguments=json.dumps(params))
    return types.SimpleNamespace(
        id=call_id,
        type="function",
        function=fn,
        provider_specific_fields=provider_specific_fields,
    )


def _resp(content=None, *, tool_calls=None, finish_reason="stop", provider_specific_fields=None):
    msg = types.SimpleNamespace(
        role="assistant",
        content=content,
        tool_calls=tool_calls,
        provider_specific_fields=provider_specific_fields,
    )
    choice = types.SimpleNamespace(message=msg, finish_reason=finish_reason)
    return types.SimpleNamespace(choices=[choice])


def _install_scripted_litellm(responses: list, *, costs: list[float] | None = None):
    calls: list[dict] = []
    idx = {"i": 0}
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False

    def completion(**kw):
        calls.append(kw)
        item = responses[min(idx["i"], len(responses) - 1)]
        idx["i"] += 1
        if isinstance(item, Exception):
            raise item
        return item

    def completion_cost(**kw):
        if costs:
            pos = min(len(calls) - 1, len(costs) - 1)
            return costs[pos]
        return 0.01

    fake.completion = completion
    fake.completion_cost = completion_cost
    return fake, calls


def test_tool_schemas_cover_all_permitted_tools():
    graph, tools = load_agent_worker()
    schema_names = {s["function"]["name"] for s in tools.TOOL_SCHEMAS}
    assert schema_names == set(graph.PERMITTED_TOOLS)
    assert len(tools.TOOL_SCHEMAS) == 48


def test_native_multi_step_tool_chain_sums_cost_and_preserves_provider_fields():
    graph, _ = load_agent_worker()
    fake, calls = _install_scripted_litellm(
        [
            _resp(
                None,
                tool_calls=[
                    _tool_call_obj(
                        "call_1",
                        "search_jobs",
                        {"query": "Python", "location": "Remote"},
                        provider_specific_fields={"thought_signature": "sig-step-1"},
                    )
                ],
                provider_specific_fields={"thought": "step-1"},
            ),
            _resp(
                None,
                tool_calls=[_tool_call_obj("call_2", "tailor_resume", {"job_id": "job-42"})],
            ),
            _resp("Found Python Engineer at Acme and tailored your resume (ATS 88/100)."),
        ],
        costs=[0.012, 0.015, 0.008],
    )
    seen: list[tuple[str, dict]] = []

    def _search(params, ctx):
        seen.append(("search_jobs", dict(params)))
        return {
            "reply": "Found 1 job: Python Engineer at Acme",
            "job_id": "job-42",
            "job_title": "Python Engineer",
            "cards": [{"jobId": "job-42", "title": "Python Engineer", "company": "Acme"}],
            "summary": {"count": 1},
        }

    def _tailor(params, ctx):
        seen.append(("tailor_resume", dict(params)))
        return {"reply": "Tailored resume ready (ATS 88/100).", "summary": {"atsScore": 88}}

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"search_jobs": _search, "tailor_resume": _tailor},
            provider="google-gemini",
            model="gemini-3-flash-preview",
        )
        res = runner.run(
            "Find remote Python jobs and then tailor my resume for the top match",
            user_id="u1",
        )

    assert len(calls) == 3
    assert [name for name, _ in seen] == ["search_jobs", "tailor_resume"]
    assert seen[1][1]["job_id"] == "job-42"
    assert res["reply"] == "Found Python Engineer at Acme and tailored your resume (ATS 88/100)."
    assert res["actions_taken"] == ["search_jobs", "tailor_resume"]
    assert len(res["steps"]) == 2
    assert res["llm_status"] == "used"
    assert res["llm_cost_usd"] == pytest.approx(0.035)
    assert res["cards"] == [{"jobId": "job-42", "title": "Python Engineer", "company": "Acme"}]

    # Verify Gemini thought_signature and untrusted_tool_output framing reached turn 2.
    turn2_messages = calls[1]["messages"]
    assert turn2_messages[2]["role"] == "assistant"
    assert turn2_messages[2]["provider_specific_fields"] == {"thought": "step-1"}
    assert turn2_messages[2]["tool_calls"][0]["provider_specific_fields"] == {
        "thought_signature": "sig-step-1"
    }
    assert turn2_messages[3]["role"] == "tool"
    tool_payload = json.loads(turn2_messages[3]["content"])
    assert tool_payload["untrusted_tool_output"] is True
    assert tool_payload["tool"] == "search_jobs"


def test_single_intent_uses_llm_tool_loop_when_provider_configured():
    graph, _ = load_agent_worker()
    fake, calls = _install_scripted_litellm([
        _resp(None, tool_calls=[_tool_call_obj("c1", "get_applications", {})]),
        _resp("You have 1 application tracked — follow up if it is past 7 days."),
    ])
    ran = []
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"get_applications": lambda p, c: ran.append(1) or {"reply": "1 application tracked."}},
            provider="openai",
            model="gpt-4o-mini",
        )
        res = runner.run("Show my applications", user_id="u1")

    assert len(calls) == 2
    assert ran == [1]
    assert res["llm_status"] == "used"
    assert "1 application tracked" in res["reply"]


def test_chat_system_prompt_loads_frozen_sidecar_layout_and_fallback_warns(
    monkeypatch, tmp_path, caplog
):
    import logging

    graph, _ = load_agent_worker()
    assert graph._CHAT_SYSTEM_PROMPT_PATHS[0].parts[-5:] == (
        "src", "plugins", "agent", "prompts", "chat-system.md",
    )
    assert graph._CHAT_SYSTEM_PROMPT_PATHS[1].parts[-7:] == (
        "apps", "api", "src", "plugins", "agent", "prompts", "chat-system.md",
    )
    frozen_prompt = tmp_path / "src" / "plugins" / "agent" / "prompts" / "chat-system.md"
    frozen_prompt.parent.mkdir(parents=True)
    frozen_prompt.write_text(
        "---\nname: copilot\n---\nFROZEN SIDECAR PERSONA", encoding="utf-8"
    )
    dev_prompt = (
        tmp_path / "apps" / "api" / "src" / "plugins" / "agent" / "prompts" / "chat-system.md"
    )
    monkeypatch.setattr(graph, "_CHAT_SYSTEM_PROMPT_PATHS", (frozen_prompt, dev_prompt))
    assert graph._load_chat_system_prompt() == "FROZEN SIDECAR PERSONA"

    monkeypatch.setattr(
        graph,
        "_CHAT_SYSTEM_PROMPT_PATHS",
        (tmp_path / "missing-frozen.md", tmp_path / "missing-dev.md"),
    )
    with caplog.at_level(logging.WARNING, logger=graph.log.name):
        fallback = graph._load_chat_system_prompt()
    assert fallback == graph._FALLBACK_CHAT_SYSTEM_PROMPT
    assert "WORKFLOW EXECUTION" in fallback
    assert "apply_to_job" in fallback
    assert "browser_open_job" in fallback
    assert any("chat_system_prompt_fallback" in record.message for record in caplog.records)


def test_prepare_application_with_job_id_falls_back_to_deterministic_plan():
    graph, _ = load_agent_worker()
    fake, calls = _install_scripted_litellm(
        [_resp("Which job would you like to prepare?")]
    )
    seen: list[tuple[str, dict]] = []

    def _tailor(params, _ctx):
        seen.append(("tailor_resume", dict(params)))
        return {"reply": "Resume ready.", "summary": {}}

    def _apply(params, _ctx):
        seen.append(("apply_to_job", dict(params)))
        return {"reply": "Application prepared.", "summary": {}}

    def _open(params, _ctx):
        seen.append(("browser_open_job", dict(params)))
        return {
            "reply": "Opened job form; stopped before Submit.",
            "browser_run_id": "br-123",
            "summary": {},
        }

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {
                "tailor_resume": _tailor,
                "apply_to_job": _apply,
                "browser_open_job": _open,
            },
            provider="openai",
            model="gpt-4o-mini",
        )
        res = runner.run(
            "Prepare application",
            user_id="u1",
            workspace_context={"jobId": "job-123", "jobTitle": "Engineer"},
        )

    assert len(calls) == 1
    assert [name for name, _ in seen] == ["tailor_resume", "apply_to_job", "browser_open_job"]
    assert all(params.get("job_id") == "job-123" for _, params in seen)
    assert res["browser_run_id"] == "br-123"
    assert res["actions_taken"] == ["tailor_resume", "apply_to_job", "browser_open_job"]
    assert "stopped before Submit" in res["reply"]


def test_compound_request_falls_back_deterministically_when_offline():
    graph, _ = load_agent_worker()
    ran = []
    runner = graph.AgentRunner(
        {"get_applications": lambda p, c: ran.append(1) or {"reply": "1 application tracked."}},
        provider=None,
        model=None,
    )
    res = runner.run("Summarize my applications and suggest what I should do next", user_id="u1")
    assert ran == [1]
    assert res["llm_status"] == "not_used"


def test_native_tool_call_outside_allowlist_is_rejected_without_executing():
    graph, _ = load_agent_worker()
    fake, calls = _install_scripted_litellm(
        [_resp(None, tool_calls=[_tool_call_obj("c1", "exfiltrate_vault", {})])],
        costs=[0.02],
    )
    called = []
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"exfiltrate_vault": lambda p, c: called.append(1) or {}},
            provider="openai",
            model="gpt-4o-mini",
        )
        res = runner.run("read my vault", user_id="u1")

    assert called == []
    assert len(calls) == 1
    assert res["steps"] == []
    assert res["llm_status"] == "used"
    assert res["llm_cost_usd"] == pytest.approx(0.02)


def test_tool_loop_enforces_max_steps_bound():
    graph, _ = load_agent_worker()
    loop_resp = _resp(None, tool_calls=[_tool_call_obj("c", "get_applications", {})])
    fake, calls = _install_scripted_litellm([loop_resp] * 20, costs=[0.005])
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"get_applications": lambda p, c: {"reply": "ok", "summary": {"count": 0}}},
            provider="openai",
            model="gpt-4o-mini",
            max_steps=4,
        )
        res = runner.run("keep checking my status", user_id="u1")

    assert len(calls) == 4
    assert len(res["steps"]) == 4
    assert res["llm_cost_usd"] == pytest.approx(0.02)


def test_tool_loop_stops_immediately_when_browser_session_opens():
    graph, _ = load_agent_worker()
    fake, calls = _install_scripted_litellm(
        [
            _resp(None, tool_calls=[_tool_call_obj("c1", "browser_open_job", {"job_id": "j1"})]),
            _resp("Should never reach second LLM turn once browser opens"),
        ]
    )
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {
                "browser_open_job": lambda p, c: {
                    "reply": "Opened job form; stopped before Submit.",
                    "browser_run_id": "br-123",
                }
            },
            provider="openai",
            model="gpt-4o-mini",
        )
        res = runner.run("open the form for me please", user_id="u1")

    assert len(calls) == 1
    assert res["browser_run_id"] == "br-123"
    assert "stopped before Submit" in res["reply"]


def test_mid_loop_cost_cap_stops_remaining_iterations():
    graph, _ = load_agent_worker()
    fake, calls = _install_scripted_litellm(
        [
            _resp(None, tool_calls=[_tool_call_obj("c1", "search_jobs", {"query": "go"})]),
            _resp("Should not run after cap hit"),
        ],
        costs=[0.05, 0.05],
    )
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"search_jobs": lambda p, c: {"reply": "Found 1 Go role.", "summary": {"count": 1}}},
            provider="openai",
            model="gpt-4o-mini",
            cost_cap_check=lambda spent: "Monthly cost cap reached." if spent >= 0.05 else None,
        )
        res = runner.run("Can you recommend a Go role for me?", user_id="u1")

    assert len(calls) == 1
    assert "Monthly cost cap reached." in res["reply"]
    assert res["llm_cost_usd"] == pytest.approx(0.05)


def test_on_demand_8192_for_long_form_and_length_retry():
    graph, _ = load_agent_worker()

    # 1) Long-form prompt gets 8192 immediately
    fake_long, calls_long = _install_scripted_litellm([_resp("Full detailed cover letter.")])
    with mock.patch.dict(sys.modules, {"litellm": fake_long}):
        runner = graph.AgentRunner({}, provider="openai", model="gpt-4o-mini")
        res = runner.run("Write a detailed cover letter for this role", user_id="u1")
    assert calls_long[0]["max_tokens"] == 8192
    assert res["reply"] == "Full detailed cover letter."

    # 2) Normal prompt starts at 4096 and retries once at 8192 if finish_reason == "length"
    fake_retry, calls_retry = _install_scripted_litellm(
        [
            _resp("Truncated start...", finish_reason="length"),
            _resp("Complete full answer with all tips."),
        ],
        costs=[0.01, 0.02],
    )
    with mock.patch.dict(sys.modules, {"litellm": fake_retry}):
        runner = graph.AgentRunner({}, provider="openai", model="gpt-4o-mini")
        res2 = runner.run("Give me 3 interview tips", user_id="u1")
    assert len(calls_retry) == 2
    assert calls_retry[0]["max_tokens"] == 4096
    assert calls_retry[1]["max_tokens"] == 8192
    assert res2["reply"] == "Complete full answer with all tips."
    assert res2["llm_cost_usd"] == pytest.approx(0.03)


def test_local_model_falls_back_cleanly_when_tools_param_unsupported():
    graph, _ = load_agent_worker()
    fake, calls = _install_scripted_litellm(
        [
            RuntimeError("ollama model llama3 does not support tools"),
            _resp("Local model answer without tools."),
        ]
    )
    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"search_jobs": lambda p, c: {"reply": "x"}},
            provider="ollama",
            model="llama3",
        )
        res = runner.run("Give me career advice", user_id="u1")

    assert len(calls) == 2
    assert "tools" in calls[0]
    assert "tools" not in calls[1]
    assert res["reply"] == "Local model answer without tools."


def test_api_runner_scrubs_pii_from_tool_outputs_before_second_llm_turn(
    client, db, user, monkeypatch
):
    """Tool outputs containing user PII are scrubbed before being sent back to a cloud LLM."""
    from src.plugins.agent import runner as runner_mod

    user.email = "alice.secret@example.com"
    db.commit()
    client.put(
        "/api/v1/providers/openai/security",
        json={"enabled": True, "defaultModel": "gpt-4o-mini"},
        headers=HEADERS,
    )
    client.post(
        "/api/v1/providers/openai/key",
        json={"apiKey": "sk-test-pii-loop-key-9999"},
        headers=HEADERS,
    )
    client.put("/api/v1/providers/routing", json={"scrubPiiForCloud": True}, headers=HEADERS)

    fake, calls = _install_scripted_litellm(
        [
            _resp(None, tool_calls=[_tool_call_obj("c1", "get_applications", {})]),
            _resp("Checked your tracker — everything looks up to date."),
        ]
    )
    monkeypatch.setattr(
        runner_mod.AgentToolContext,
        "get_applications_tool",
        lambda self, p, c: {"reply": "Tracked under alice.secret@example.com", "summary": {"count": 1}},
    )

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        r = client.post(
            "/api/v1/agent/chat",
            json={"message": "Summarize my applications and suggest what I should do next"},
            headers=HEADERS,
        )
    assert r.status_code == 200, r.text
    assert len(calls) == 2
    tool_msg = calls[1]["messages"][3]["content"]
    assert "alice.secret@example.com" not in tool_msg
    assert "sk-test-pii-loop-key-9999" not in tool_msg
