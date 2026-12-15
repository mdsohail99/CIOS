"""Backend gaps + API hygiene (Track B workstream).

- Activity / audit list exposes date, actor, action, detail only: no
  trace_id / run_id / hash / prev_hash. Integrity is a boolean summary.
- Agent chat / run responses expose runId, never traceId.
- GET /api/v1/settings exposes everything the frontend fetches
  globally on app load (mode, cap, min_match, salary rules).
- Provider directory: 14 LLM + 6 MCP rows, seeded idempotently, so a
  reset still returns all 20 rows.
- Browser sessions are in-memory: with no live session the API
  returns 404 "No live session is running" (no stale session).
- Browser-worker origin allowlist mirrors apply.py's allowlist
  (incl. linkedin).
- REMOVED 2026-12-01 (owner decision "It can all. There is no
  restrictions"): browser navigation / apply has NO origin restriction
  — no worker origin allowlist, no apply source allowlist. Scraping
  rules are unchanged.
"""
from __future__ import annotations

import os
import sys

from _helpers import HEADERS, make_job

from src.core.audit import verify_chain, write_audit


def test_audit_list_strips_internal_fields(client, db, user):
    write_audit(db, actor=f"user:{user.id}", action="test.one", entity_type="test",
                entity_id="1", user_id=user.id, trace_id="trace-1", run_id="run-1")
    db.commit()
    r = client.get("/api/v1/audit-log", headers=HEADERS)
    assert r.status_code == 200
    assert len(r.json()["items"]) == 1
    entry = r.json()["items"][0]
    assert entry["actor"] == f"user:{user.id}"
    assert entry["action"] == "test.one"
    assert entry.get("createdAt")
    assert entry["details"] == {}
    for banned in ("traceId", "runId", "hash", "prevHash", "trace_id", "run_id"):
        assert banned not in entry, f"{banned} must not reach the UI"


def test_audit_integrity_is_boolean_only(client, db, user):
    write_audit(db, actor=f"user:{user.id}", action="test.one", entity_type="test",
                entity_id="1", user_id=user.id)
    write_audit(db, actor=f"user:{user.id}", action="test.two", entity_type="test",
                entity_id="2", user_id=user.id)
    db.commit()
    assert verify_chain(db)[0] is True  # chain itself intact in the DB
    r = client.get("/api/v1/audit-log/integrity", headers=HEADERS)
    assert r.status_code == 200
    assert r.json() == {"auditChainValid": True}


def test_agent_chat_response_has_no_trace_id(client, db, user):
    make_job(db)
    r = client.post("/api/v1/agent/chat", json={"message": "Find jobs"}, headers=HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert body.get("runId")
    assert "traceId" not in body and "trace_id" not in body
    # ... and the run detail endpoint does not leak it either.
    run = client.get(f"/api/v1/agent/runs/{body['runId']}", headers=HEADERS)
    assert run.status_code == 200
    assert "traceId" not in run.json() and "trace_id" not in run.json()


def test_settings_fetch_has_everything_frontend_needs(client, db, user):
    r = client.get("/api/v1/settings", headers=HEADERS)
    assert r.status_code == 200
    s = r.json()
    for field in ("mode", "autoCapPerDay", "autoAppliedToday", "autoStopped", "minMatch",
                  "salaryMin", "salaryMustBeDisclosed", "allowAutoApplyUndisclosedSalary",
                  "locations", "jobTypes", "notificationPreferences"):
        assert field in s, f"settings missing {field}"
    assert s["mode"] == "review"
    assert s["autoCapPerDay"] == 10
    # The former submission flag was removed (owner decision 2026-12-01,
    # ADR-026) and must not be exposed — no submission-related key at all.
    assert not any("submission" in k.lower() for k in s)


def test_provider_directory_returns_14_llm_rows(client, db, user):
    r = client.get("/api/v1/providers", headers=HEADERS)
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 14, [p["id"] for p in rows]
    ids = {p["id"] for p in rows}
    assert {"openai", "anthropic", "google-gemini", "meta", "mistral", "cohere", "xai",
            "deepseek", "ollama", "openrouter", "groq", "together", "lm-studio"} <= ids
    # Reset-proof: listing again (after wiping the seed rows) re-seeds.
    from src.models.models import ConfigEntry
    db.query(ConfigEntry).delete()
    db.commit()
    r2 = client.get("/api/v1/providers", headers=HEADERS)
    assert r2.status_code == 200 and len(r2.json()) == 14
    # Unknown provider stays 404; a known one toggles.
    assert client.put("/api/v1/providers/nope/security", json={"enabled": True},
                      headers=HEADERS).status_code == 404
    t = client.post("/api/v1/providers/openai/toggle", json={"enabled": True}, headers=HEADERS)
    assert t.status_code == 200 and t.json()["enabled"] is True


def test_mcp_directory_returns_6_rows(client, db, user):
    r = client.get("/api/v1/mcp/servers", headers=HEADERS)
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 6, [m["id"] for m in rows]
    ids = {m["id"] for m in rows}
    assert {"google-calendar", "gmail", "web-search", "github", "job-boards", "files"} == ids
    assert all(m["connected"] is False for m in rows)
    from src.models.models import ConfigEntry
    db.query(ConfigEntry).delete()
    db.commit()
    r2 = client.get("/api/v1/mcp/servers", headers=HEADERS)
    assert r2.status_code == 200 and len(r2.json()) == 6
    assert client.post("/api/v1/mcp/servers/nope/toggle", json={"enabled": True},
                       headers=HEADERS).status_code == 404
    t = client.post("/api/v1/mcp/servers/job-boards/toggle", json={"enabled": True}, headers=HEADERS)
    assert t.status_code == 200 and t.json()["connected"] is True


def test_browser_latest_is_honest_when_no_live_session(client, db, user):
    r = client.get("/api/v1/agent/browser", headers=HEADERS)
    assert r.status_code == 200
    assert r.json() == {"session": None}


def test_browser_worker_has_no_origin_allowlist_and_apply_has_no_source_allowlist():
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "..",
                                    "services", "browser-worker", "src"))
    import worker

    import src.core.apply as apply_mod
    # Owner decision 2026-12-01 ("It can all. There is no restrictions"):
    # browser navigation / apply has no origin restriction. Both
    # allowlists were removed — the worker navigates to any host
    # (LinkedIn, Greenhouse, any other site) and apply prepares a job
    # from any source. Scraping rules are unchanged (see
    # docs/scraping/sources.md) and are not covered here.
    assert not hasattr(worker, "ALLOWED_ORIGINS")
    assert not hasattr(apply_mod, "ALLOWED_AUTO_SOURCES")
    assert not hasattr(worker, "_check_allowlist")
    # Dry-run worker navigates to formerly-blocked hosts without refusal.
    run = worker.BrowserRun(user_id="u1")
    assert run.dry_run is True
    for url in ("https://www.linkedin.com/jobs/view/123",
                "https://job-boards.greenhouse.io/gitlab/jobs/8806017002",
                "https://evil.example.com/job/1"):
        run.navigate(url)
    assert [a["action"] for a in run.actions].count("navigate") == 3
