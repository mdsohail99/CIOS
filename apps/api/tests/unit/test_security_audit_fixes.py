"""Regression tests for security audit boundary fixes."""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
from _helpers import HEADERS, make_job
from fastapi.testclient import TestClient

from src.core.apply import apply_to_job
from src.core.security import claim_single_use_token, create_access_token, create_refresh_token
from src.models.models import CoverLetter, Profile, User
from src.plugins.agent.runner import AgentToolContext
from src.plugins.resume.services.doc_export import _rich_segments


def test_alert_sink_rejects_ssrf_loopback_and_metadata(client: TestClient) -> None:
    for bad in ("http://127.0.0.1:8000/hook", "http://169.254.169.254/latest/meta-data/", "http://localhost:9000/x"):
        resp = client.put(
            "/api/v1/alerts/sink",
            json={"sink": "webhook", "webhookUrl": bad},
            headers=HEADERS,
        )
        assert resp.status_code == 422, bad


def test_mobile_access_mutations_require_owner_role(client: TestClient, db) -> None:
    other = User(id=str(uuid.uuid4()), email=f"u-{uuid.uuid4().hex[:8]}@example.com", role="user", auth_provider="local")
    db.add(other)
    db.commit()
    token = create_access_token(uuid.UUID(other.id), "user")
    user_headers = {"Authorization": f"Bearer {token}"}
    for path in ("/api/v1/mobile-access/enable", "/api/v1/mobile-access/disable", "/api/v1/mobile-access/pair-token"):
        r = client.post(path, headers=user_headers)
        assert r.status_code == 403, (path, r.text)


def test_apply_to_job_rejects_foreign_cover_letter_id(db) -> None:
    from fastapi import HTTPException

    u1 = User(id=str(uuid.uuid4()), email=f"u1-{uuid.uuid4().hex[:6]}@example.com", role="owner", auth_provider="local")
    u2 = User(id=str(uuid.uuid4()), email=f"u2-{uuid.uuid4().hex[:6]}@example.com", role="user", auth_provider="local")
    db.add_all([u1, u2])
    db.flush()
    db.add(Profile(id=str(uuid.uuid4()), user_id=u1.id, name="P1", is_active=True))
    foreign_cl = CoverLetter(id=str(uuid.uuid4()), user_id=u2.id, kind="tailored", content="secret")
    job = make_job(db, title="Backend Engineer", company="Acme")
    db.add(foreign_cl)
    db.commit()

    with pytest.raises(HTTPException) as exc:
        apply_to_job(
            db,
            user=u1,
            job=job,
            mode="review",
            resume_id=None,
            cover_letter_id=foreign_cl.id,
            idempotency_key=f"idem-{uuid.uuid4().hex}",
        )
    assert exc.value.status_code == 404


def test_profile_and_export_urls_reject_unsafe_schemes(client: TestClient) -> None:
    bad = client.post(
        "/api/v1/profiles",
        json={"name": "SecTest", "linkedinUrl": "javascript:alert(1)"},
        headers=HEADERS,
    )
    assert bad.status_code == 422

    segs = _rich_segments("[click](javascript:alert(1)) and [ok](https://example.com)")
    targets = [t for _, _, t in segs if t is not None]
    assert targets == ["https://example.com"]


def test_mcp_http_csrf_content_type_and_cross_user_session_isolation(client: TestClient, db) -> None:
    bad_ctype = client.post("/mcp", content=b'{"jsonrpc":"2.0","id":1,"method":"ping"}', headers={**HEADERS, "Content-Type": "text/plain"})
    assert bad_ctype.status_code == 415

    init = client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init.status_code == 200
    sid = init.headers["Mcp-Session-Id"]

    other = User(id=str(uuid.uuid4()), email=f"m-{uuid.uuid4().hex[:8]}@example.com", role="user", auth_provider="local")
    db.add(other)
    db.commit()
    other_headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(other.id), 'user')}", "Mcp-Session-Id": sid}
    assert client.delete("/mcp", headers=other_headers).status_code == 404
    assert client.delete("/mcp", headers={**HEADERS, "Mcp-Session-Id": sid}).status_code == 204


def test_stdio_bridge_refuses_non_loopback_http_url() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from scripts import mcp_server as stdio_bridge

    with pytest.raises(ValueError, match="non-loopback"):
        stdio_bridge.resolve_api_url("http://evil.example.com:8000")
    assert stdio_bridge.resolve_api_url("http://127.0.0.1:8000") == "http://127.0.0.1:8000"


def test_agent_tools_confine_resume_upload_block_submit_and_sanitize_ui_nav(db, user, tmp_path) -> None:
    secret_file = tmp_path / ".env"
    secret_file.write_text("SECRET=1", encoding="utf-8")
    ctx = AgentToolContext(db, user)

    nav = ctx.ui_navigate_tool({"route": "/jobs", "params": {"q": "python", "bad": "java\tscript:alert(1)"}}, {})
    assert "bad" not in nav["summary"]["params"]
    assert nav["summary"]["params"]["q"] == "python"

    from src.plugins.agent import browser_store

    class _DummySession:
        run_id = "run-sec-1"
        user_id = str(user.id)
        status = "agent"

        def click_by_user(self, selector: str) -> dict:
            raise AssertionError(f"should not click {selector}")

        def to_dict(self) -> dict:
            return {"status": "agent"}

    browser_store.register(_DummySession())
    try:
        with pytest.raises(ValueError, match="NO-SUBMIT"):
            ctx.browser_control_tool({"action": "click", "run_id": "run-sec-1", "selector": "button[type=submit]"}, {})
    finally:
        browser_store.close_session("run-sec-1")

    from src.plugins.agent.runner import _resolve_resume_artifact_path

    assert _resolve_resume_artifact_path(db, user, _DummySession(), explicit_path=str(secret_file)) is None


def test_claim_single_use_token_prevents_replay(db, user) -> None:
    tok = create_refresh_token(uuid.UUID(user.id))
    assert claim_single_use_token(db, tok, user_id=str(user.id)) is True
    db.commit()
    assert claim_single_use_token(db, tok, user_id=str(user.id)) is False
