"""Tests for the inbound CIOS MCP server (Streamable HTTP /mcp + stdio bridge)."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from _helpers import HEADERS, TestingSession, app, make_job
from fastapi.testclient import TestClient

from src.models.models import AuditLog


def test_mcp_requires_auth():
    client = TestClient(app)
    resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert resp.status_code == 401


def test_mcp_initialize_tools_list_and_call_end_to_end(monkeypatch):
    client = TestClient(app)

    init = client.post(
        "/mcp",
        headers=HEADERS,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test-harness", "version": "1.0"}},
        },
    )
    assert init.status_code == 200
    session_id = init.headers.get("Mcp-Session-Id")
    assert session_id
    body = init.json()
    assert body["result"]["protocolVersion"] == "2025-03-26"
    assert body["result"]["serverInfo"]["name"] == "cios"

    notif = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert notif.status_code == 202

    listed = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    assert listed.status_code == 200
    tools_by_name = {t["name"]: t for t in listed.json()["result"]["tools"]}
    tool_names = set(tools_by_name)
    assert len(tool_names) == 54
    assert tools_by_name["search_jobs"]["annotations"]["readOnlyHint"] is True
    assert tools_by_name["search_jobs"]["annotations"]["destructiveHint"] is False
    assert tools_by_name["submit_application"]["annotations"]["destructiveHint"] is True
    assert tools_by_name["submit_application"]["annotations"]["readOnlyHint"] is False
    assert tools_by_name["get_email_status"]["annotations"]["readOnlyHint"] is True
    assert tools_by_name["get_channels_status"]["annotations"]["readOnlyHint"] is True
    assert tools_by_name["get_mobile_access_status"]["annotations"]["readOnlyHint"] is True
    for expected in (
        "search_jobs",
        "get_applications",
        "tailor_resume",
        "apply_to_job",
        "browser_open_job",
        "list_profiles",
        "discover_jobs",
        "list_resumes",
        "get_resume",
        "submit_application",
        "get_system_health",
        "agent_chat",
        "get_dashboard_summary",
        "get_email_status",
        "sync_emails",
        "list_email_updates",
        "list_calendar_events",
        "get_channels_status",
        "test_telegram_channel",
        "poll_telegram_channel",
        "whatsapp_pairing",
        "propose_channel_approval",
        "get_mobile_access_status",
        "manage_mobile_access",
        "create_mobile_pair_token",
        "save_job",
        "get_salary_insight",
        "compare_offers",
        "browser_control",
    ):
        assert expected in tool_names

    health_call = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_system_health", "arguments": {}},
        },
    )
    assert health_call.status_code == 200
    call_res = health_call.json()["result"]
    assert call_res["isError"] is False
    assert call_res["structuredContent"]["service"] == "cios-api"

    with TestingSession() as db:
        audit = (
            db.query(AuditLog)
            .filter(AuditLog.action == "mcp.server.get_system_health")
            .order_by(AuditLog.created_at.desc())
            .first()
        )
        assert audit is not None

    # Guarded action: submit_application refuses without confirm=true
    denied_submit = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "submit_application", "arguments": {"application_id": "app-1", "confirm": False}},
        },
    )
    assert denied_submit.status_code == 200
    assert denied_submit.json()["result"]["isError"] is True
    assert "confirm=true" in denied_submit.json()["result"]["content"][0]["text"]

    # Input validation: missing required fields & unexpected extra keys
    missing_arg = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={
            "jsonrpc": "2.0",
            "id": 41,
            "method": "tools/call",
            "params": {"name": "get_job", "arguments": {}},
        },
    )
    assert missing_arg.json()["result"]["isError"] is True
    assert "missing required field" in missing_arg.json()["result"]["content"][0]["text"]

    extra_arg = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={
            "jsonrpc": "2.0",
            "id": 42,
            "method": "tools/call",
            "params": {"name": "get_system_health", "arguments": {"bogus": 1}},
        },
    )
    assert extra_arg.json()["result"]["isError"] is True
    assert "unexpected parameter" in extra_arg.json()["result"]["content"][0]["text"]

    # Parameterized resource templates + prompts
    with TestingSession() as db:
        job = make_job(db, title="MCP Platform Engineer", company="CIOS Labs")
        job_id = job.id

    templates = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={"jsonrpc": "2.0", "id": 43, "method": "resources/templates/list"},
    )
    assert templates.status_code == 200
    tpl_uris = {t["uriTemplate"] for t in templates.json()["result"]["resourceTemplates"]}
    assert {"cios://job/{job_id}", "cios://resume/{resume_id}"} <= tpl_uris

    job_res = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={"jsonrpc": "2.0", "id": 44, "method": "resources/read", "params": {"uri": f"cios://job/{job_id}"}},
    )
    assert job_res.status_code == 200
    assert "MCP Platform Engineer" in job_res.json()["result"]["contents"][0]["text"]

    prompts = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={"jsonrpc": "2.0", "id": 45, "method": "prompts/list"},
    )
    assert prompts.status_code == 200
    prompt_names = {p["name"] for p in prompts.json()["result"]["prompts"]}
    assert {"job-hunt-brief", "tailor-and-check", "interview-prep-session", "weekly-pipeline-review"} <= prompt_names

    prompt_get = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={
            "jsonrpc": "2.0",
            "id": 46,
            "method": "prompts/get",
            "params": {"name": "tailor-and-check", "arguments": {"job_id": job_id}},
        },
    )
    assert prompt_get.status_code == 200
    assert job_id in prompt_get.json()["result"]["messages"][0]["content"]["text"]

    prompt_missing = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={"jsonrpc": "2.0", "id": 47, "method": "prompts/get", "params": {"name": "tailor-and-check"}},
    )
    assert prompt_missing.status_code == 200
    assert prompt_missing.json()["error"]["code"] == -32602

    # Resources list + read
    res_list = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={"jsonrpc": "2.0", "id": 5, "method": "resources/list"},
    )
    assert res_list.status_code == 200
    uris = {r["uri"] for r in res_list.json()["result"]["resources"]}
    assert "cios://dashboard" in uris

    res_read = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={"jsonrpc": "2.0", "id": 6, "method": "resources/read", "params": {"uri": "cios://dashboard"}},
    )
    assert res_read.status_code == 200
    contents = res_read.json()["result"]["contents"]
    assert contents[0]["mimeType"] == "application/json"

    # Test discover_jobs tool schema & DiscoverJobsIn import via dryRun
    import importlib
    jobs_router = importlib.import_module("src.plugins.jobs.router")

    monkeypatch.setattr(
        jobs_router,
        "_run_search_discover",
        lambda *_a, **_kw: {
            "ingestedNew": 0, "updated": 0, "skipped": 0, "mergedDuplicates": 0,
            "sourcesRun": ["remoteok"], "sourceTelemetry": [], "errors": [], "message": "ok",
        },
    )
    discover_call = client.post(
        "/mcp",
        headers={**HEADERS, "Mcp-Session-Id": session_id},
        json={
            "jsonrpc": "2.0",
            "id": 48,
            "method": "tools/call",
            "params": {"name": "discover_jobs", "arguments": {"query": "python", "dryRun": True}},
        },
    )
    assert discover_call.status_code == 200
    assert discover_call.json()["result"]["isError"] is False
    assert discover_call.json()["result"]["structuredContent"]["sourcesRun"] == ["remoteok"]

    # Exercise new email, calendar, channels, mobile access, save_job, and browser_control tools
    for tool_name, args in (
        ("get_email_status", {}),
        ("list_email_updates", {}),
        ("list_calendar_events", {}),
        ("get_channels_status", {}),
        ("whatsapp_pairing", {"action": "status"}),
        ("get_mobile_access_status", {}),
        ("browser_control", {"action": "status"}),
        ("save_job", {"job_id": job_id}),
    ):
        r = client.post(
            "/mcp",
            headers={**HEADERS, "Mcp-Session-Id": session_id},
            json={
                "jsonrpc": "2.0",
                "id": 90,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": args},
            },
        )
        assert r.status_code == 200
        assert r.json()["result"]["isError"] is False, (tool_name, r.json())

    closed = client.delete("/mcp", headers={**HEADERS, "Mcp-Session-Id": session_id})
    assert closed.status_code == 204


def test_stdio_bridge_resolves_desktop_token_and_forwards_jsonrpc(tmp_path: Path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[4]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from scripts import mcp_server as stdio_bridge

    desktop_dir = tmp_path / "app.cios.desktop"
    desktop_dir.mkdir(parents=True)
    (desktop_dir / "install-token").write_text("desktop-secret-token-xyz", encoding="utf-8")

    monkeypatch.delenv("CIOS_INSTALL_TOKEN", raising=False)
    monkeypatch.setenv("CIOS_APP_DATA_DIR", str(desktop_dir))
    assert stdio_bridge.resolve_install_token() == "desktop-secret-token-xyz"

    # Exercise stdio forwarding against TestClient via a fake httpx.Client
    tc = TestClient(app)

    class _FakeResp:
        def __init__(self, r):
            self.status_code = r.status_code
            self.headers = r.headers
            self._r = r

        def json(self):
            return self._r.json()

    class _FakeHttpxClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, headers=None):
            assert url == "http://127.0.0.1:8000/mcp"
            req_headers = {**HEADERS}
            if headers and headers.get("Mcp-Session-Id"):
                req_headers["Mcp-Session-Id"] = headers["Mcp-Session-Id"]
            return _FakeResp(tc.post("/mcp", json=json, headers=req_headers))

    monkeypatch.setattr(stdio_bridge.httpx, "Client", _FakeHttpxClient)
    stdin_data = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}) + "\n"
    )
    emitted: list[dict] = []
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_data))
    monkeypatch.setattr(stdio_bridge, "_write_stdout_json", emitted.append)

    rc = stdio_bridge.main(["--url", "http://127.0.0.1:8000"])
    assert rc == 0
    assert len(emitted) == 2
    assert emitted[0]["id"] == 1
    assert emitted[0]["result"]["serverInfo"]["name"] == "cios"
    assert emitted[1] == {"jsonrpc": "2.0", "id": 2, "result": {}}


def test_tool_plugin_map_and_browser_control_guards(db, user, monkeypatch):
    import pytest

    from src.mcp.server import _TOOL_PLUGIN_MAP
    from src.plugins.agent import browser_store
    from src.plugins.agent.runner import AgentToolContext

    for tool_name in ("draft_followup", "list_contacts", "create_contact", "manage_contacts"):
        assert _TOOL_PLUGIN_MAP.get(tool_name) == "applications"

    class _FakeSess:
        run_id = "guard-sess-1"
        user_id = str(user.id)
        live = True

        def click_by_user(self, _sel):
            raise AssertionError("click_by_user should never be reached")

        def fill_by_user(self, _sel, _val):
            raise AssertionError("fill_by_user should never be reached")

        def to_dict(self):
            return {"browserRunId": self.run_id}

    monkeypatch.setattr(browser_store, "get", lambda _rid: _FakeSess())
    ctx = AgentToolContext(db, user)

    for tok in ("submit", "confirm", "send", "apply", "finish", "complete", "finalize"):
        with pytest.raises(ValueError, match="NO-SUBMIT"):
            ctx.browser_control_tool(
                {"action": "click", "run_id": "guard-sess-1", "selector": f"button.{tok}-btn"},
                {},
            )

    for ftype in ("password", "file", "hidden", "submit", "button", "image", "reset"):
        with pytest.raises(ValueError, match="sensitive field"):
            ctx.browser_control_tool(
                {"action": "fill", "run_id": "guard-sess-1", "selector": f"input[type='{ftype}']", "value": "x"},
                {},
            )
    with pytest.raises(ValueError, match="sensitive field"):
        ctx.browser_control_tool(
            {"action": "fill", "run_id": "guard-sess-1", "selector": "#secret", "field_type": "password", "value": "x"},
            {},
        )
