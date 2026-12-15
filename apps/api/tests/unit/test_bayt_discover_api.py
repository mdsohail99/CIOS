"""Bayt headed-browser discovery forwarding & headless degradation tests."""
from __future__ import annotations

import importlib
import threading
from types import SimpleNamespace as _NS

import pytest
from _helpers import HEADERS

from src.core.state_store import reset_state_store
from src.models.models import AuditLog


def test_discover_forwards_headed_sources(client, db, user, monkeypatch):
    jobs_router = importlib.import_module("src.plugins.jobs.router")
    captured: dict[str, object] = {}

    def _fake_run(_db, _job_model, *, query, location="", source=None,
                  sources=None, headed_sources=None, remote_only=False,
                  state_store=None, dry_run=False):
        captured.update(
            query=query,
            location=location,
            source=source,
            sources=sources,
            headed_sources=headed_sources,
            remote_only=remote_only,
        )
        return {
            "totals": {"ingested_new": 0, "updated": 0, "skipped": 0, "merged_duplicates": 0},
            "sources": {
                "bayt": {
                    "status": "blocked",
                    "fetched": 0,
                    "ingested_new": 0,
                    "updated": 0,
                    "skipped": 0,
                    "blocked": "headed_browser_required",
                }
            },
        }

    reset_state_store()
    try:
        monkeypatch.setattr(
            jobs_router,
            "_load_search_ingest",
            lambda: _NS(run_discover_for_api=_fake_run),
        )
        r = client.post(
            "/api/v1/jobs/discover",
            json={
                "query": "python developer",
                "location": "Dubai",
                "sources": ["remotive"],
                "headedSources": ["  Bayt ", "bayt"],
            },
            headers=HEADERS,
        )
        assert r.status_code == 200, r.text
        assert captured["sources"] == ["remotive"]
        assert captured["headed_sources"] == ["bayt"]
        audit = (
            db.query(AuditLog)
            .filter(AuditLog.action == "jobs.discover_run")
            .order_by(AuditLog.seq.desc())
            .first()
        )
        assert audit is not None
        assert audit.details["headed_sources"] == ["bayt"]
    finally:
        reset_state_store()


def test_discover_bayt_headed_headless_degrades_honestly_and_updates_status(
    client, db, user, monkeypatch
):
    jobs_router = importlib.import_module("src.plugins.jobs.router")
    search_ingest = jobs_router._load_search_ingest()
    if search_ingest is None:
        pytest.skip("cios_search package not available")

    monkeypatch.setenv("DISPLAY", "")
    monkeypatch.setenv("CIOS_HEADLESS_SERVER", "1")
    reset_state_store()
    try:
        r = client.post(
            "/api/v1/jobs/discover",
            json={
                "query": "software developer",
                "location": "Dubai",
                "sources": ["bayt"],
                "headedSources": ["bayt"],
            },
            headers=HEADERS,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        by_source = {t["source"]: t for t in body["sourceTelemetry"]}
        assert "bayt" in by_source, body
        assert by_source["bayt"]["status"] == "blocked"
        assert by_source["bayt"]["blocked"] == "headed_browser_required"

        status_r = client.get("/api/v1/search/status", headers=HEADERS)
        assert status_r.status_code == 200, status_r.text
        status_by_name = {s["source"]: s for s in status_r.json()["sources"]}
        assert status_by_name["bayt"]["requiresHeadedBrowser"] is True
        assert status_by_name["bayt"]["status"] == "blocked"
        assert status_by_name["bayt"]["blocked"] == "headed_browser_required"
    finally:
        reset_state_store()


def test_open_bayt_profile_headless_returns_503(client, user, monkeypatch, tmp_path):
    from src.routers import search_status as router_mod

    fake_mod = _NS(
        has_display_environment=lambda: False,
        resolve_bayt_profile_dir=lambda: tmp_path / "bayt-profile",
        open_bayt_verification_window=lambda: {"status": "ok"},
    )
    monkeypatch.setattr(router_mod, "_load_bayt_module", lambda: fake_mod)
    r = client.post("/api/v1/search/bayt/open-profile", headers=HEADERS)
    assert r.status_code == 503, r.text
    assert "display" in r.json()["message"].lower()


def test_open_bayt_profile_opens_window_and_returns_profile_dir(
    client, user, monkeypatch, tmp_path
):
    from src.routers import search_status as router_mod

    called = threading.Event()
    invocations: list[str] = []

    def _fake_open():
        invocations.append("called")
        called.set()
        return {"status": "ok"}

    fake_mod = _NS(
        has_display_environment=lambda: True,
        resolve_bayt_profile_dir=lambda: tmp_path / "bayt-profile",
        open_bayt_verification_window=_fake_open,
    )
    monkeypatch.setattr(router_mod, "_load_bayt_module", lambda: fake_mod)
    r = client.post("/api/v1/search/bayt/open-profile", headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "opening"
    assert body["profileDir"] == str(tmp_path / "bayt-profile")
    assert "close the window" in body["message"].lower()
    assert called.wait(timeout=5.0)
    assert invocations == ["called"]
