"""Sentry and OpenTelemetry wiring for the CIOS API.

Both are OFF unless the install configures them (DSN / OTLP endpoint);
every step is guarded and reports honestly instead of raising.
"""
from __future__ import annotations

from typing import cast

from ..config import settings
from . import metrics as _metrics
from .metrics import _read_env, log

# ---------------------------------------------------------------------------
# Sentry (spec §6/§9): error reporting, off unless a DSN is configured.
# ---------------------------------------------------------------------------
_SENTRY_STATE: dict = {"initialised": False}


def init_sentry(dsn: str | None = None) -> dict:
    """Initialise Sentry error reporting.

    The DSN is install-level config, read from the environment
    (``CIOS_SENTRY_DSN``, falling back to the standard ``SENTRY_DSN``);
    there is no default value and no owner key anywhere in code. With
    no DSN configured this is a clean no-op returning
    ``{"enabled": False, ...}`` and the app runs normally with no
    Sentry. Idempotent; never raises. ``dsn`` is a test hook — a
    throwaway DSN (``https://public@example.com/1``) proves
    initialisation without sending anything anywhere, since nothing is
    captured until an error actually occurs.
    """
    if dsn is None:
        # W1-F follow-up: config.py should gain `sentry_dsn: str = ""`
        # (env CIOS_SENTRY_DSN) and this should read settings.sentry_dsn.
        dsn = _read_env("CIOS_SENTRY_DSN", "SENTRY_DSN")
    if not dsn:
        return {"enabled": False,
                "reason": "sentry_dsn_not_configured (CIOS_SENTRY_DSN is empty)"}
    if _SENTRY_STATE["initialised"]:
        return {"enabled": True, "reason": "already_initialised"}
    try:
        import sentry_sdk
    except ImportError as exc:
        return {"enabled": False, "reason": f"sentry_sdk_not_installed: {exc}"}
    try:
        # send_default_pii=False: error reports must never carry user
        # data (resumes, emails) by default.
        sentry_sdk.init(dsn=dsn, environment=settings.environment,
                        send_default_pii=False)
    except Exception as exc:  # noqa: BLE001 — Sentry must never break startup
        log.warning("sentry_init_failed", error=str(exc))
        return {"enabled": False, "reason": f"sentry_init_failed: {exc}"}
    if not sentry_sdk.get_client().is_active():
        return {"enabled": False,
                "reason": "sentry_init_failed: DSN rejected (client inactive)"}
    _SENTRY_STATE["initialised"] = True
    log.info("sentry_enabled", environment=settings.environment)
    return {"enabled": True, "reason": "initialised"}


# ---------------------------------------------------------------------------
# OpenTelemetry (module only — main.py is owned by another agent)
# ---------------------------------------------------------------------------
_TRACING_STATE: dict = {"provider_set": False, "instrumented": [],
                        "meter_provider_set": False, "exporter": None}
# OTel counter for real HTTP requests (created when the MeterProvider is
# wired with an exporter; None otherwise — metrics stay in-app only).
_OTEL_HTTP_COUNTER = None


def _otlp_signal_endpoint(base: str, signal: str) -> str:
    """Per-signal OTLP/HTTP endpoint for a configured base.

    ``base`` may be a collector base URL (``http://localhost:4318``) or
    already a full signal URL (``.../v1/traces``). OTLP/HTTP uses one
    path per signal, so a traces URL is swapped to ``/v1/metrics`` for
    metrics rather than appended to."""
    base = base.rstrip("/")
    if base.endswith("/v1/traces"):
        return base if signal == "traces" else base[: -len("/v1/traces")] + "/v1/metrics"
    if base.endswith("/v1/metrics"):
        return base if signal == "metrics" else base[: -len("/v1/metrics")] + "/v1/traces"
    return f"{base}/v1/{signal}"


def _init_otlp_export() -> dict:
    """Attach OTLP/HTTP export to the tracing + metrics providers.

    The endpoint is install-level config (``CIOS_OTEL_EXPORTER_OTLP_ENDPOINT``,
    falling back to the standard ``OTEL_EXPORTER_OTLP_ENDPOINT``), never
    hardcoded. With no endpoint configured, tracing still initialises
    but nothing is exported — reported honestly in the returned dict.
    Never raises: a missing exporter package or an already-set meter
    provider is reported, not fatal.
    """
    endpoint = _read_env("CIOS_OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint:
        return {"endpoint": None, "spans": False, "metrics": False,
                "reason": "no_exporter_endpoint_configured "
                          "(CIOS_OTEL_EXPORTER_OTLP_ENDPOINT is empty); "
                          "spans are created but not exported"}
    traces_endpoint = _otlp_signal_endpoint(endpoint, "traces")
    metrics_endpoint = _otlp_signal_endpoint(endpoint, "metrics")
    result = {"endpoint": endpoint, "traces_endpoint": traces_endpoint,
              "metrics_endpoint": metrics_endpoint, "spans": False, "metrics": False,
              "reason": "initialised"}
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace import TracerProvider as _SdkTracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        # init_tracing installs the SDK TracerProvider before calling
        # here, so the provider owns add_span_processor; the API type
        # does not declare it, hence the cast.
        cast(_SdkTracerProvider, trace.get_tracer_provider()).add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=traces_endpoint)))
        result["spans"] = True
    except ImportError as exc:
        result["reason"] = f"otlp_span_exporter_not_installed: {exc}"
        log.warning("otel_span_exporter_unavailable", error=str(exc))
        return result
    except Exception as exc:  # noqa: BLE001 — export must never break startup
        result["reason"] = f"otlp_span_exporter_failed: {exc}"
        log.warning("otel_span_exporter_failed", error=str(exc))
        return result
    try:
        from opentelemetry import metrics as otel_metrics
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

        if not _TRACING_STATE["meter_provider_set"]:
            reader = PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=metrics_endpoint))
            otel_metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
            _TRACING_STATE["meter_provider_set"] = True
        meter = otel_metrics.get_meter_provider().get_meter("cios-api")
        _metrics._OTEL_HTTP_COUNTER = meter.create_counter(
            "cios.http.requests", description="HTTP requests observed by the API")
        result["metrics"] = True
    except Exception as exc:  # noqa: BLE001 — metrics export is best-effort
        result["reason"] = f"otlp_metric_exporter_failed: {exc}"
        log.warning("otel_metric_exporter_failed", error=str(exc))
    return result


def init_tracing(app=None, enabled: bool | None = None) -> dict:
    """Initialise OpenTelemetry tracing.

    ``enabled=None`` honours ``settings.otel_enabled`` (default OFF).
    OFF is a clean no-op returning ``{"enabled": False, ...}`` — it
    never imports the SDK. ON installs a ``TracerProvider`` exactly
    once per process and instruments FastAPI (``app``, if given) and
    SQLAlchemy; HTTPX instrumentation is attempted only if its
    package is installed. When an OTLP endpoint is configured
    (``CIOS_OTEL_EXPORTER_OTLP_ENDPOINT`` / ``OTEL_EXPORTER_OTLP_ENDPOINT``)
    an OTLP/HTTP span exporter and an OTLP metric exporter are also
    attached, so spans and the ``cios.http.requests`` counter actually
    leave the process; with no endpoint, tracing runs without export
    and the returned ``exporter`` dict says so. Every step is guarded:
    a missing package or an already-set provider is reported in the
    returned dict, never raised. Idempotent — a second call returns
    the existing state.
    """
    if enabled is None:
        enabled = bool(settings.otel_enabled)
    if not enabled:
        return {"enabled": False, "instrumented": [],
                "reason": "otel_disabled (CIOS_OTEL_ENABLED is false)"}
    if _TRACING_STATE["provider_set"]:
        return {"enabled": True, "instrumented": list(_TRACING_STATE["instrumented"]),
                "reason": "already_initialised",
                "exporter": _TRACING_STATE.get("exporter")}
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.trace import TracerProvider
    except ImportError as exc:
        return {"enabled": True, "instrumented": [],
                "reason": f"opentelemetry_not_installed: {exc}"}
    try:
        trace.set_tracer_provider(TracerProvider())
    except Exception as exc:  # noqa: BLE001 — OTel provider setup can fail in several ways; the reason is reported to the caller
        return {"enabled": True, "instrumented": list(_TRACING_STATE["instrumented"]),
                "reason": f"tracer_provider_already_set: {exc}"}
    _TRACING_STATE["provider_set"] = True
    # OTLP export (endpoint from env config, never hardcoded): spans and
    # the cios.http.requests counter leave the process only when an
    # endpoint is configured; otherwise tracing runs without export.
    _TRACING_STATE["exporter"] = _init_otlp_export()
    instrumented: list[str] = []
    if app is not None and not getattr(app.state, "_cios_otel_instrumented", False):
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

            FastAPIInstrumentor.instrument_app(app)
            app.state._cios_otel_instrumented = True
            instrumented.append("fastapi")
        except Exception as exc:  # noqa: BLE001 — report, don't crash startup
            log.warning("otel_fastapi_instrumentation_failed", error=str(exc))
    try:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        from ..database import engine

        SQLAlchemyInstrumentor().instrument(engine=engine)
        instrumented.append("sqlalchemy")
    except Exception as exc:  # noqa: BLE001
        log.warning("otel_sqlalchemy_instrumentation_failed", error=str(exc))
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()
        instrumented.append("httpx")
    except ImportError:
        # Not in requirements.txt — expected; recorded, not faked.
        log.info("otel_httpx_instrumentation_unavailable",
                 reason="opentelemetry-instrumentation-httpx is not installed")
    except Exception as exc:  # noqa: BLE001
        log.warning("otel_httpx_instrumentation_failed", error=str(exc))
    _TRACING_STATE["instrumented"] = instrumented
    log.info("otel_enabled", instrumented=instrumented,
             exporter=_TRACING_STATE["exporter"])
    return {"enabled": True, "instrumented": instrumented, "reason": "initialised",
            "exporter": _TRACING_STATE["exporter"]}



__all__ = ["_otlp_signal_endpoint", "init_sentry", "init_tracing"]
