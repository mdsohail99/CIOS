"""Observability tests: metrics endpoint (real values, auth enforced),
OTel module init on/off, structured JSON logging fields, alert rules
firing on real state, request-metrics middleware.

The metrics router is NOT in main.py yet (another agent owns main.py),
so these tests mount it on a standalone app with the same DB override
as conftest — exactly the wiring the coordinator will apply.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from _helpers import HEADERS, _override_db, make_job
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.core.database import get_db
from src.core.observability import (
    ALERT_SINK,
    _otlp_signal_endpoint,
    configure_structured_logging,
    get_http_metrics,
    get_logger,
    init_sentry,
    init_tracing,
    record_request,
    render_prometheus_text,
    reset_request_metrics,
    setup_observability,
)
from src.models.models import AgentRun, Application, AuditLog, Email
from src.routers import metrics as metrics_router

NOW = datetime.now(UTC)


@pytest.fixture()
def obs_app():
    app = FastAPI()
    app.include_router(metrics_router.router)
    app.dependency_overrides[get_db] = _override_db
    return TestClient(app)


def _make_application(db, user, job, status="applied", mode="review"):
    app_row = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id,
                          status=status, mode=mode)
    db.add(app_row)
    db.commit()
    return app_row


def _make_run(db, user, status="succeeded", started_minutes_ago=5):
    run = AgentRun(id=str(uuid.uuid4()), user_id=user.id, trace_id=str(uuid.uuid4()),
                   kind="chat", status=status,
                   started_at=NOW - timedelta(minutes=started_minutes_ago),
                   ended_at=NOW if status != "running" else None)
    db.add(run)
    db.commit()
    return run


# --- Metrics endpoint -------------------------------------------------------

def test_metrics_requires_auth(obs_app):
    assert obs_app.get("/api/v1/metrics").status_code == 401


def test_metrics_returns_real_values(obs_app, db, user):
    job1 = make_job(db, source="adzuna")
    job2 = make_job(db, source="remotive")
    _make_application(db, user, job1, status="applied", mode="review")
    _make_application(db, user, job2, status="interview", mode="hybrid")
    _make_run(db, user, status="succeeded")
    _make_run(db, user, status="failed")

    r = obs_app.get("/api/v1/metrics", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert "text/plain" in r.headers["content-type"]
    body = r.text
    assert "cios_jobs_total 2" in body
    assert 'cios_jobs_by_source{source="adzuna"} 1' in body
    assert 'cios_jobs_by_source{source="remotive"} 1' in body
    assert 'cios_applications_by_status{status="applied"} 1' in body
    assert 'cios_applications_by_status{status="interview"} 1' in body
    assert 'cios_applications_by_mode{status="x"}' not in body
    assert 'cios_applications_by_mode{mode="review"} 1' in body
    assert 'cios_applications_by_mode{mode="hybrid"} 1' in body
    assert 'cios_agent_runs_by_status{status="succeeded"} 1' in body
    assert 'cios_agent_runs_by_status{status="failed"} 1' in body
    assert "cios_audit_chain_valid 1" in body
    # Values move when the underlying data moves (no seeded numbers).
    make_job(db, source="adzuna")
    body2 = obs_app.get("/api/v1/metrics", headers=HEADERS).text
    assert "cios_jobs_total 3" in body2
    assert 'cios_jobs_by_source{source="adzuna"} 2' in body2


def test_metrics_scoped_to_user(obs_app, db, user):
    job = make_job(db)
    _make_application(db, user, job, status="applied")
    other = Application(id=str(uuid.uuid4()), user_id=str(uuid.uuid4()), job_id=job.id,
                        status="offer", mode="auto")
    db.add(other)
    db.commit()
    body = obs_app.get("/api/v1/metrics", headers=HEADERS).text
    assert 'cios_applications_by_status{status="applied"} 1' in body
    assert 'cios_applications_by_status{status="offer"}' not in body


# --- Structured JSON logging -------------------------------------------------

def test_structured_json_log_fields(capsys):
    configure_structured_logging()
    get_logger("cios-test").info("hello-observability", request_id="req-123")
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()
             if line.strip().startswith("{")]
    matches = [entry for entry in lines if entry.get("message") == "hello-observability"]
    assert matches, "expected a JSON log line for hello-observability"
    entry = matches[-1]
    assert entry["level"] == "info"
    assert entry["logger"] == "cios-test"
    assert entry["request_id"] == "req-123"
    assert "timestamp" in entry  # ISO UTC timestamp


# --- OpenTelemetry module ----------------------------------------------------

def test_otel_init_off_is_clean_noop():
    result = init_tracing(enabled=False)
    assert result["enabled"] is False
    assert result["instrumented"] == []


def test_otel_init_on_initialises_cleanly():
    result = init_tracing(enabled=True)
    assert result["enabled"] is True
    assert isinstance(result["instrumented"], list)
    assert "reason" in result
    # Idempotent: a second call does not raise or re-install a provider.
    again = init_tracing(enabled=True)
    assert again["enabled"] is True


# --- Request metrics middleware ----------------------------------------------

def test_request_middleware_counts_real_requests():
    reset_request_metrics()
    app = FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    setup_observability(app)
    client = TestClient(app)
    assert client.get("/ping").status_code == 200
    assert client.get("/ping").status_code == 200
    assert client.get("/missing").status_code == 404
    metrics = get_http_metrics()
    assert metrics["total"] >= 3
    text = render_prometheus_text(
        {"jobs_total": 0, "jobs_active": 0, "jobs_by_source": {},
         "applications_by_status": {}, "applications_by_mode": {},
         "agent_runs_by_status": {}, "agent_runs_running": 0,
         "emails_total": 0, "audit_log_entries": 0},
        metrics, audit_chain_valid=True)
    assert 'cios_http_requests_total{method="GET",path="/ping",status="200"} 2' in text
    assert "cios_http_errors_total" in text
    reset_request_metrics()


def test_record_request_normalises_ids():
    reset_request_metrics()
    record_request("GET", f"/api/v1/agent/runs/{uuid.uuid4()}", 200, 0.01)
    record_request("GET", "/api/v1/agent/runs/123", 200, 0.01)
    metrics = get_http_metrics()
    assert metrics["total"] == 2
    assert len(metrics["counts"]) == 1  # both collapsed to {id}
    assert metrics["counts"][0]["path"] == "/api/v1/agent/runs/{id}"
    reset_request_metrics()


# --- Alert rules on real state -----------------------------------------------

def test_alerts_endpoint_requires_auth(obs_app):
    assert obs_app.get("/api/v1/alerts").status_code == 401


def test_alerts_endpoint_discloses_no_sink(obs_app, db, user):
    r = obs_app.get("/api/v1/alerts", headers=HEADERS)
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["sink"] == ALERT_SINK == "none"
    assert payload.get("sinkNote")
    assert payload["unevaluable"], "apply_failed/captcha must be listed as unevaluable"
    rules = {a["rule"]: a for a in payload["alerts"]}
    assert rules["search_source_failure_30m"]["status"] == "clear"
    assert rules["gmail_sync_down"]["status"] == "clear"  # Gmail not connected
    assert rules["agent_stuck"]["status"] == "clear"
    assert rules["audit_chain_broken"]["status"] == "clear"


def test_alert_search_source_failure_after_30_min(obs_app, db, user):
    from src.core.observability import evaluate_alerts

    old = (NOW - timedelta(hours=2)).isoformat()
    result = evaluate_alerts(db, search_status={
        "seek": {"status": "failed", "last_success_at": old, "finished_at": old}},
        gmail_connected=False)
    rules = {a["rule"]: a for a in result["alerts"]}
    assert rules["search_source_failure_30m"]["status"] == "firing"
    assert "seek" in rules["search_source_failure_30m"]["message"]

    recent = (NOW - timedelta(minutes=5)).isoformat()
    result = evaluate_alerts(db, search_status={
        "seek": {"status": "failed", "last_success_at": recent, "finished_at": recent}},
        gmail_connected=False)
    assert {a["rule"]: a for a in result["alerts"]}["search_source_failure_30m"]["status"] == "clear"


def test_alert_gmail_sync_down_when_connected_and_stale(db, user):
    from src.core.observability import evaluate_alerts

    # Connected, nothing ever received -> firing.
    result = evaluate_alerts(db, gmail_connected=True)
    assert {a["rule"]: a for a in result["alerts"]}["gmail_sync_down"]["status"] == "firing"
    # Connected, email received 5 minutes ago -> clear.
    db.add(Email(id=str(uuid.uuid4()), user_id=user.id, gmail_id="g-1",
                 received_at=NOW - timedelta(minutes=5)))
    db.commit()
    result = evaluate_alerts(db, gmail_connected=True)
    assert {a["rule"]: a for a in result["alerts"]}["gmail_sync_down"]["status"] == "clear"
    # Connected, last email 2 hours ago (2 x 15-min interval) -> firing.
    db.query(Email).delete()
    db.add(Email(id=str(uuid.uuid4()), user_id=user.id, gmail_id="g-2",
                 received_at=NOW - timedelta(hours=2)))
    db.commit()
    result = evaluate_alerts(db, gmail_connected=True)
    assert {a["rule"]: a for a in result["alerts"]}["gmail_sync_down"]["status"] == "firing"


def test_alert_agent_stuck_after_30_min(db, user):
    from src.core.observability import evaluate_alerts

    _make_run(db, user, status="running", started_minutes_ago=5)
    result = evaluate_alerts(db, gmail_connected=False)
    assert {a["rule"]: a for a in result["alerts"]}["agent_stuck"]["status"] == "clear"
    _make_run(db, user, status="running", started_minutes_ago=120)
    result = evaluate_alerts(db, gmail_connected=False)
    firing = [a for a in result["alerts"]
              if a["rule"] == "agent_stuck" and a["status"] == "firing"]
    assert len(firing) == 1
    assert "no application sent" in firing[0]["message"]


def test_alert_audit_chain_broken(db, user):
    from src.core.audit import write_audit
    from src.core.observability import evaluate_alerts

    write_audit(db, actor="system", action="test.event", entity_type="test",
                entity_id="1", user_id=user.id)
    db.commit()
    assert {a["rule"]: a for a in evaluate_alerts(db, gmail_connected=False)["alerts"]}[
        "audit_chain_broken"]["status"] == "clear"
    row = db.query(AuditLog).first()
    row.hash = "0" * 64
    db.commit()
    result = evaluate_alerts(db, gmail_connected=False)
    assert {a["rule"]: a for a in result["alerts"]}["audit_chain_broken"]["status"] == "firing"
    assert {a["rule"]: a for a in result["alerts"]}["audit_chain_broken"]["severity"] == "critical"


def test_alert_evaluate_emits_to_audit_log(obs_app, db, user):
    _make_run(db, user, status="running", started_minutes_ago=120)
    r = obs_app.post("/api/v1/alerts/evaluate", headers=HEADERS)
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["sink"] == "none"
    assert payload["emitted"] >= 1
    assert any(a["rule"] == "agent_stuck" for a in payload["firing"])
    rows = db.query(AuditLog).filter(AuditLog.action == "alert.firing").all()
    assert len(rows) >= 1
    assert rows[0].entity_type == "alert"


# --- Sentry ---------------------------------------------------------------

THROWAWAY_DSN = "https://public@example.com/1"


def test_sentry_init_off_without_dsn(monkeypatch):
    monkeypatch.delenv("CIOS_SENTRY_DSN", raising=False)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    result = init_sentry()
    assert result["enabled"] is False
    assert "not_configured" in result["reason"]


def test_sentry_init_on_with_throwaway_dsn():
    import sentry_sdk

    from src.core import observability

    try:
        result = init_sentry(dsn=THROWAWAY_DSN)
        assert result["enabled"] is True
        assert result["reason"] in ("initialised", "already_initialised")
        assert sentry_sdk.get_client().is_active()
    finally:
        # Disable again so no later test inherits an active client, and
        # reset the module flag so later tests see a clean slate.
        sentry_sdk.init()
        observability._SENTRY_STATE["initialised"] = False


def test_sentry_init_rejects_garbage_dsn():
    result = init_sentry(dsn="not-a-dsn")
    assert result["enabled"] is False


def test_setup_observability_reports_sentry_state():
    app = FastAPI()
    result = setup_observability(app)
    assert "sentry" in result
    assert result["sentry"]["enabled"] is False  # no DSN in the test env


# --- OpenTelemetry export ---------------------------------------------------
# init_tracing sets a process-global TracerProvider once, so the
# enabled cases run in a fresh subprocess (hermetic, order-free).

_OTEL_SNIPPET = (
    "import json, sys; sys.path.insert(0, r'{api_dir}'); "
    "from src.core.observability import init_tracing; "
    "print(json.dumps(init_tracing(enabled=True)))"
)


def _run_otel_subprocess(tmp_path, endpoint: str | None) -> dict:
    import pathlib

    api_dir = pathlib.Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["CIOS_INSTALL_TOKEN"] = "w1i-test-install-token-0123456789"
    env["CIOS_JWT_SECRET"] = "w1i-test-jwt-secret-0123456789"
    env["CIOS_DATABASE_URL"] = f"sqlite:///{tmp_path}/probe.db"
    env["CIOS_OTEL_ENABLED"] = "true"
    env.pop("CIOS_OTEL_EXPORTER_OTLP_ENDPOINT", None)
    env.pop("OTEL_EXPORTER_OTLP_ENDPOINT", None)
    if endpoint is not None:
        env["CIOS_OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint
    proc = subprocess.run(
        [sys.executable, "-c", _OTEL_SNIPPET.format(api_dir=api_dir)],
        env=env, cwd=str(tmp_path), capture_output=True, text=True, timeout=120,
        check=False)  # returncode is asserted below; do not raise here
    assert proc.returncode == 0, proc.stderr[-2000:]
    line = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")][-1]
    return json.loads(line)


def test_otel_enabled_without_endpoint_reports_no_export(tmp_path):
    result = _run_otel_subprocess(tmp_path, endpoint=None)
    assert result["enabled"] is True
    assert result["exporter"]["endpoint"] is None
    assert result["exporter"]["spans"] is False
    assert result["exporter"]["metrics"] is False
    assert "no_exporter_endpoint_configured" in result["exporter"]["reason"]


def test_otel_enabled_with_endpoint_wires_exporters(tmp_path):
    result = _run_otel_subprocess(
        tmp_path, endpoint="http://127.0.0.1:4318")
    assert result["enabled"] is True
    assert result["exporter"]["endpoint"] == "http://127.0.0.1:4318"
    assert result["exporter"]["traces_endpoint"] == "http://127.0.0.1:4318/v1/traces"
    assert result["exporter"]["metrics_endpoint"] == "http://127.0.0.1:4318/v1/metrics"
    assert result["exporter"]["spans"] is True
    assert result["exporter"]["metrics"] is True


def test_otlp_signal_endpoint_normalisation():
    assert _otlp_signal_endpoint("http://localhost:4318", "traces") == \
        "http://localhost:4318/v1/traces"
    assert _otlp_signal_endpoint("http://localhost:4318", "metrics") == \
        "http://localhost:4318/v1/metrics"
    assert _otlp_signal_endpoint("http://localhost:4318/v1/traces", "traces") == \
        "http://localhost:4318/v1/traces"
    assert _otlp_signal_endpoint("http://localhost:4318/v1/traces", "metrics") == \
        "http://localhost:4318/v1/metrics"
    assert _otlp_signal_endpoint("http://localhost:4318/v1/metrics", "traces") == \
        "http://localhost:4318/v1/traces"
