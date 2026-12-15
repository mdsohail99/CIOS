"""Config fields for observability (W1-I follow-up): Sentry DSN and
OTLP export endpoint, visible in config instead of env-only.

The fields mirror exactly what observability.py reads from the
environment at call time (CIOS_* canonical, standard name as
fallback); no DSN/endpoint configured still means a clean no-op.
These tests construct Settings fresh (pydantic-settings reads the
environment at instantiation), so env set here is picked up.
"""
from __future__ import annotations

from src.core.config import Settings

_SECRETS = {"install_token": "x" * 16, "jwt_secret": "y" * 16}


def test_defaults_are_empty_no_op(monkeypatch):
    monkeypatch.delenv("CIOS_SENTRY_DSN", raising=False)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monkeypatch.delenv("CIOS_OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    s = Settings(**_SECRETS)
    assert s.sentry_dsn == ""
    assert s.otel_exporter_otlp_endpoint == ""


def test_cios_names_win_over_standard_fallback(monkeypatch):
    monkeypatch.setenv("CIOS_SENTRY_DSN", "https://cios@example.com/1")
    monkeypatch.setenv("SENTRY_DSN", "https://std@example.com/1")
    monkeypatch.setenv("CIOS_OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://other:4318")
    s = Settings(**_SECRETS)
    assert s.sentry_dsn == "https://cios@example.com/1"
    assert s.otel_exporter_otlp_endpoint == "http://localhost:4318"


def test_standard_names_are_honoured_as_fallback(monkeypatch):
    monkeypatch.delenv("CIOS_SENTRY_DSN", raising=False)
    monkeypatch.setenv("SENTRY_DSN", "https://std@example.com/1")
    monkeypatch.delenv("CIOS_OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://other:4318")
    s = Settings(**_SECRETS)
    assert s.sentry_dsn == "https://std@example.com/1"
    assert s.otel_exporter_otlp_endpoint == "http://other:4318"
