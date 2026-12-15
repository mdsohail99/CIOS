"""Observability core for the CIOS API (docs/observability/audit-log.md).

All real state, no fake numbers:

- Structured JSON logging (``metrics.py``): one JSON object per line
  with ``timestamp``/``level``/``logger``/``message`` plus
  ``request_id``/``trace_id`` when a request context is bound.
- Request metrics (``metrics.py``): in-memory, process-lifetime counters
  populated by ``RequestMetricsMiddleware``; never seeded or estimated.
- Sentry + OpenTelemetry (``tracing.py``): OFF unless a DSN / OTLP
  endpoint is configured; off is a clean no-op, and every guarded step
  reports its status in the returned dict rather than faking it.
- Alerts (``alerts.py``, spec §21): ``evaluate_alerts`` checks real
  state and returns firing/clear per rule. The default sink is in-app
  only (structured log + append-only audit log); a user may configure
  their own external sink in Settings. Two §21 rows have no source of
  truth in the database and are therefore NOT evaluated (see
  ``UNEVALUABLE_RULES``).
- DB metrics + Prometheus exposition text (``metrics.py``), rendered by
  hand from real queries (no ``prometheus_client`` dependency).

``setup_observability(app)`` is the single wiring call used by
``main.py``: structured JSON logging, Sentry, tracing and the request-
metrics middleware. Per-user sink configuration is read via
``get_alert_sink``.
"""
from __future__ import annotations

from .alerts import *
from .metrics import *
from .metrics import RequestMetricsMiddleware, configure_structured_logging
from .tracing import *
from .tracing import _SENTRY_STATE, _TRACING_STATE, init_sentry, init_tracing  # noqa: F401

# The two private state dicts are imported above only so tests and the
# aggregator can read the same process-wide objects.
__all__ = [
    "AGENT_STUCK_AFTER_MINUTES",
    "ALERT_RULES",
    "ALERT_SINK",
    "ALERT_SINKS",
    "ALERT_SINK_NOTE",
    "GMAIL_STALE_MULTIPLIER",
    "SEARCH_ALERT_AFTER_MINUTES",
    "UNEVALUABLE_RULES",
    "RequestMetricsMiddleware",
    "_otlp_signal_endpoint",
    "alert_sink_note",
    "bind_request_context",
    "clear_request_context",
    "collect_db_metrics",
    "configure_structured_logging",
    "emit_alerts",
    "evaluate_alerts",
    "get_alert_sink",
    "get_http_metrics",
    "get_logger",
    "init_sentry",
    "init_tracing",
    "normalize_path",
    "record_request",
    "render_prometheus_text",
    "reset_request_metrics",
    "setup_observability",
]


def setup_observability(app) -> dict:
    """The single wiring call for ``main.py``: structured JSON logging +
    Sentry (only when a DSN is configured) + OTel (honouring
    ``otel_enabled``) + request-metrics middleware. Idempotent per app."""
    configure_structured_logging()
    sentry = init_sentry()
    tracing = init_tracing(app)
    if not getattr(app.state, "_cios_observability_middleware", False):
        app.add_middleware(RequestMetricsMiddleware)
        app.state._cios_observability_middleware = True
    return {"logging": "structured_json", "sentry": sentry, "tracing": tracing,
            "request_metrics_middleware": True}

