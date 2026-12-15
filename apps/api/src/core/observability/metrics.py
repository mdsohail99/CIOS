"""Metrics and structured logging for the CIOS API.

In-memory request counters (real, process-lifetime, never seeded), the
structured JSON logging setup, the DB gauges and the hand-rendered
Prometheus exposition text.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from collections import defaultdict
from typing import Any

import structlog

from ..config import settings

log = structlog.get_logger("cios-observability")


def _read_env(*names: str) -> str:
    """First non-empty value among the given env names. Install-level
    config only — never a hardcoded default. The ``CIOS_*`` name is
    canonical (matching ``config.py``'s env prefix); the bare standard
    name (``SENTRY_DSN``, ``OTEL_EXPORTER_OTLP_ENDPOINT``) is honoured
    as a fallback so a standard DSN/endpoint works unchanged."""
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""

# OTel counter for real HTTP requests (set by tracing when the
# MeterProvider is wired with an exporter; None otherwise).
_OTEL_HTTP_COUNTER: Any = None

# ---------------------------------------------------------------------------
# Structured JSON logging
# ---------------------------------------------------------------------------
_LOGGING_CONFIGURED = False


class _NamedPrintLogger(structlog.PrintLogger):
    """A ``PrintLogger`` that carries the logger name: structlog's
    ``add_logger_name`` processor reads ``logger.name``, which the
    plain ``PrintLogger`` does not have."""

    def __init__(self, file=None, name="cios"):
        super().__init__(file=file)
        self.name = name or "cios"


def _logger_factory(name=None, *args, **kwargs):
    # structlog passes get_logger("some-name") through to the factory.
    return _NamedPrintLogger(name=name or "cios")


def _rename_event_to_message(_logger, _method_name, event_dict):
    """structlog calls the log text ``event``; the contract here (and in
    docs/observability/audit-log.md) calls it ``message``."""
    if "event" in event_dict:
        event_dict["message"] = event_dict.pop("event")
    return event_dict


def configure_structured_logging(level: str | None = None) -> None:
    """Configure structlog to emit one JSON object per line with
    ``timestamp`` (UTC ISO), ``level``, ``logger``, ``message`` and
    ``request_id``/``trace_id`` when bound via :func:`bind_request_context`.
    Idempotent: safe to call on every startup / test setup. Stdlib
    ``logging`` is left alone except for its level, so uvicorn's own
    output is not duplicated."""
    global _LOGGING_CONFIGURED
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_logger_name,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _rename_event_to_message,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, (level or settings.log_level or "INFO").upper(), logging.INFO)
        ),
        logger_factory=_logger_factory,
        cache_logger_on_first_use=False,
    )
    logging.getLogger("cios-api").setLevel(
        getattr(logging, (level or settings.log_level or "INFO").upper(), logging.INFO)
    )
    _LOGGING_CONFIGURED = True


def get_logger(name: str):
    """Return a structlog logger that emits the JSON format above."""
    if not _LOGGING_CONFIGURED:
        configure_structured_logging()
    return structlog.get_logger(name)


def bind_request_context(request_id: str | None = None, trace_id: str | None = None) -> None:
    """Bind request ids into every subsequent log line (contextvars)."""
    ctx = {}
    if request_id:
        ctx["request_id"] = request_id
    if trace_id:
        ctx["trace_id"] = trace_id
    if ctx:
        structlog.contextvars.bind_contextvars(**ctx)


def clear_request_context() -> None:
    structlog.contextvars.clear_contextvars()


# ---------------------------------------------------------------------------
# Request metrics (in-memory, process-lifetime, never seeded)
# ---------------------------------------------------------------------------
_LOCK = threading.Lock()
_REQUEST_COUNTS: dict[tuple[str, str, int], int] = defaultdict(int)
_REQUEST_DURATIONS: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0, 0.0])
# (method, path) -> [count, total_seconds]
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def normalize_path(path: str) -> str:
    """Collapse ids to ``{id}`` so per-entity paths do not explode
    metric cardinality (e.g. /api/v1/agent/runs/<uuid>)."""
    parts = []
    for seg in path.split("/"):
        if seg.isdigit() or _UUID_RE.fullmatch(seg):
            parts.append("{id}")
        else:
            parts.append(seg)
    return "/".join(parts)


def record_request(method: str, path: str, status_code: int, duration_seconds: float = 0.0) -> None:
    key = (method.upper(), normalize_path(path), int(status_code))
    with _LOCK:
        _REQUEST_COUNTS[key] += 1
        bucket = _REQUEST_DURATIONS[(method.upper(), normalize_path(path))]
        bucket[0] += 1
        bucket[1] += float(duration_seconds)
    # OTel metrics export (only when the MeterProvider was wired with an
    # exporter): the same real request, as an OTLP counter sample.
    if _OTEL_HTTP_COUNTER is not None:
        try:
            _OTEL_HTTP_COUNTER.add(1, {"method": method.upper(),
                                       "path": normalize_path(path),
                                       "status": str(int(status_code))})
        except Exception:  # noqa: BLE001, S110 — OTel must never break recording
            pass


def reset_request_metrics() -> None:
    """Tests only: clear the in-memory counters."""
    with _LOCK:
        _REQUEST_COUNTS.clear()
        _REQUEST_DURATIONS.clear()


def get_http_metrics() -> dict:
    """Snapshot of the request counters. Totals are process-lifetime
    counts of requests the middleware actually observed."""
    with _LOCK:
        counts = dict(_REQUEST_COUNTS)
        durations = {k: list(v) for k, v in _REQUEST_DURATIONS.items()}
    total = sum(counts.values())
    errors = sum(n for (_m, _p, s), n in counts.items() if s >= 500)
    by_status: dict[str, int] = {}
    for (_m, _p, s), n in counts.items():
        by_status[str(s)] = by_status.get(str(s), 0) + n
    return {
        "total": total,
        "errors_total": errors,
        "by_status": by_status,
        "counts": [
            {"method": m, "path": p, "status": s, "count": n}
            for (m, p, s), n in sorted(counts.items())
        ],
        "durations": [
            {"method": m, "path": p, "count": c, "total_seconds": round(t, 6),
             "avg_seconds": round(t / c, 6) if c else 0.0}
            for (m, p), (c, t) in sorted(durations.items())
        ],
    }


class RequestMetricsMiddleware:
    """Pure-ASGI middleware (no BaseHTTPMiddleware, so it also works
    when the app runs under TestClient). Binds ``trace_id`` /
    ``request_id`` into the log context and records every request.
    It never changes the response except to echo ``X-Trace-Id`` when
    the caller did not supply one."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        trace_id = headers.get("x-trace-id") or str(uuid.uuid4())
        request_id = str(uuid.uuid4())
        bind_request_context(request_id=request_id, trace_id=trace_id)
        start = time.monotonic()
        status_code = 500

        async def _send(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            record_request(
                scope.get("method", "?"), scope.get("path", "?"),
                status_code, time.monotonic() - start,
            )
            clear_request_context()


# ---------------------------------------------------------------------------
# DB metrics (real queries only) + Prometheus exposition rendering
# ---------------------------------------------------------------------------
def collect_db_metrics(db, user_id: str | None = None) -> dict:
    """Gauges from live tables. User-owned tables (applications, agent
    runs, emails) are scoped to ``user_id`` when given; jobs are shared
    listings and are always global. Nothing here is sampled or guessed."""
    from sqlalchemy import func

    from ...models.models import AgentRun, Application, AuditLog, Email, Job

    jobs_by_source = {
        row[0]: row[1]
        for row in db.query(Job.source, func.count(Job.id)).group_by(Job.source).all()
    }
    jobs_total = sum(jobs_by_source.values())
    jobs_active = db.query(func.count(Job.id)).filter(Job.is_active.is_(True)).scalar() or 0

    app_q = db.query(Application)
    run_q = db.query(AgentRun)
    email_q = db.query(Email)
    if user_id is not None:
        app_q = app_q.filter(Application.user_id == str(user_id))
        run_q = run_q.filter(AgentRun.user_id == str(user_id))
        email_q = email_q.filter(Email.user_id == str(user_id))
    applications_by_status = {
        row[0]: row[1]
        for row in app_q.with_entities(Application.status, func.count(Application.id))
        .group_by(Application.status).all()
    }
    applications_by_mode = {
        row[0]: row[1]
        for row in app_q.with_entities(Application.mode, func.count(Application.id))
        .group_by(Application.mode).all()
    }
    agent_runs_by_status = {
        row[0]: row[1]
        for row in run_q.with_entities(AgentRun.status, func.count(AgentRun.id))
        .group_by(AgentRun.status).all()
    }
    agent_runs_running = agent_runs_by_status.get("running", 0)
    emails_total = email_q.count()
    audit_entries = db.query(func.count(AuditLog.id)).scalar() or 0
    return {
        "jobs_total": jobs_total,
        "jobs_active": jobs_active,
        "jobs_by_source": jobs_by_source,
        "applications_total": sum(applications_by_status.values()),
        "applications_by_status": applications_by_status,
        "applications_by_mode": applications_by_mode,
        "agent_runs_total": sum(agent_runs_by_status.values()),
        "agent_runs_by_status": agent_runs_by_status,
        "agent_runs_running": agent_runs_running,
        "emails_total": emails_total,
        "audit_log_entries": audit_entries,
    }


def _label_value(value: str) -> str:
    return str(value).replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")


def render_prometheus_text(db_metrics: dict, http_metrics: dict,
                           audit_chain_valid: bool | None = None) -> str:
    """Render Prometheus exposition text (``text/plain; version=0.0.4``)
    from the real metric dicts. Hand-rendered: ``prometheus_client``
    is not a dependency."""
    lines: list[str] = []

    def gauge(name, help_text, value, labels=None):
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        label_str = ""
        if labels:
            label_str = "{" + ",".join(
                f'{k}="{_label_value(v)}"' for k, v in labels.items()) + "}"
        lines.append(f"{name}{label_str} {value}")

    def counter(name, help_text, value, labels=None):
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} counter")
        label_str = ""
        if labels:
            label_str = "{" + ",".join(
                f'{k}="{_label_value(v)}"' for k, v in labels.items()) + "}"
        lines.append(f"{name}{label_str} {value}")

    gauge("cios_jobs_total", "Jobs in the database, all sources.", db_metrics["jobs_total"])
    for source, count in sorted(db_metrics["jobs_by_source"].items()):
        gauge("cios_jobs_by_source", "Jobs ingested per source.", count, {"source": source})
    gauge("cios_jobs_active", "Active (not deactivated) jobs.", db_metrics["jobs_active"])
    for status, count in sorted(db_metrics["applications_by_status"].items()):
        gauge("cios_applications_by_status", "Applications per status.", count, {"status": status})
    for mode, count in sorted(db_metrics["applications_by_mode"].items()):
        gauge("cios_applications_by_mode", "Applications per mode.", count, {"mode": mode})
    for status, count in sorted(db_metrics["agent_runs_by_status"].items()):
        gauge("cios_agent_runs_by_status", "Agent runs per status.", count, {"status": status})
    gauge("cios_agent_runs_running", "Agent runs currently running.", db_metrics["agent_runs_running"])
    gauge("cios_emails_total", "Emails stored from Gmail sync.", db_metrics["emails_total"])
    gauge("cios_audit_log_entries", "Entries in the hash-chained audit log.", db_metrics["audit_log_entries"])
    if audit_chain_valid is not None:
        gauge("cios_audit_chain_valid", "1 when the audit hash chain verifies, else 0.",
              1 if audit_chain_valid else 0)
    for row in http_metrics["counts"]:
        counter("cios_http_requests_total", "HTTP requests observed by the metrics middleware.",
                row["count"], {"method": row["method"], "path": row["path"], "status": str(row["status"])})
    if not http_metrics["counts"]:
        # No samples at all: the middleware has observed no requests
        # yet (e.g. setup_observability not yet wired in main.py).
        # Emitting a zero-valued sample would invent a series, so the
        # HELP/TYPE lines above stand alone until a real request arrives.
        pass
    counter("cios_http_errors_total", "HTTP responses with status >= 500 observed by the middleware.",
            http_metrics["errors_total"])
    for row in http_metrics["durations"]:
        lines.append("# HELP cios_http_request_duration_seconds_total Total time spent handling requests.")
        lines.append("# TYPE cios_http_request_duration_seconds_total counter")
        lines.append(
            f'cios_http_request_duration_seconds_total{{method="{_label_value(row["method"])}",'
            f'path="{_label_value(row["path"])}"}} {row["total_seconds"]}')
    return "\n".join(lines) + "\n"



__all__ = [
    "RequestMetricsMiddleware",
    "bind_request_context",
    "clear_request_context",
    "collect_db_metrics",
    "configure_structured_logging",
    "get_http_metrics",
    "get_logger",
    "normalize_path",
    "record_request",
    "render_prometheus_text",
    "reset_request_metrics",
]
