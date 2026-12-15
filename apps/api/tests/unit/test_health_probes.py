"""Liveness/readiness probes (Phase 0.2).

`/health/live` must never touch the database; `/health/ready` must report
degraded (503) instead of a false 200 when the DB is unreachable.
"""
from __future__ import annotations

from _helpers import TestingSession
from sqlalchemy.exc import OperationalError

import src.main as main_module


def test_health_live_is_alive_and_db_free(client):
    overrides = main_module.app.dependency_overrides.copy()
    try:
        r = client.get("/health/live")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "alive"
        assert body["service"] == "cios-api"
        assert "checks" not in body  # no DB/plugin probe on the liveness path
    finally:
        main_module.app.dependency_overrides.clear()
        main_module.app.dependency_overrides.update(overrides)


def test_health_ready_reports_db_and_plugin_checks(client, monkeypatch):
    overrides = main_module.app.dependency_overrides.copy()
    try:
        monkeypatch.setattr(main_module, "SessionLocal", TestingSession)
        r = client.get("/health/ready")
        assert r.status_code == 200
        assert r.json()["status"] == "ready"
        assert r.json()["checks"] == {"database": "ok", "plugins": "ok"}
    finally:
        main_module.app.dependency_overrides.clear()
        main_module.app.dependency_overrides.update(overrides)


def test_health_ready_is_503_when_db_unreachable(client, monkeypatch):
    class _Broken:
        def __call__(self):
            raise OperationalError("SELECT 1", {}, RuntimeError("database is unreachable"))

    overrides = main_module.app.dependency_overrides.copy()
    try:
        monkeypatch.setattr(main_module, "SessionLocal", _Broken())
        r = client.get("/health/ready")
        assert r.status_code == 503
        body = r.json()
        assert body["status"] == "degraded"
        assert body["checks"]["database"] == "error"
    finally:
        main_module.app.dependency_overrides.clear()
        main_module.app.dependency_overrides.update(overrides)
