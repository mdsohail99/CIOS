"""Contract lockstep tests for docs/api/openapi.yaml and ADR-028 statuses (A-11)."""
from __future__ import annotations

from pathlib import Path

import yaml

from src.main import app
from src.schemas import STATUSES
from src.services.gmail_sync import STATUS_ORDER

OPENAPI_PATH = Path(__file__).resolve().parents[4] / "docs" / "api" / "openapi.yaml"


def test_openapi_yaml_matches_live_fastapi_paths_and_methods() -> None:
    assert OPENAPI_PATH.exists(), f"Missing {OPENAPI_PATH}"
    doc = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))
    live = app.openapi()

    doc_paths = doc.get("paths", {})
    live_paths = live.get("paths", {})
    assert set(doc_paths.keys()) == set(live_paths.keys())

    for path, ops in live_paths.items():
        live_methods = {m.lower() for m in ops if m.lower() in {"get", "post", "put", "patch", "delete"}}
        doc_methods = {m.lower() for m in doc_paths[path] if m.lower() in {"get", "post", "put", "patch", "delete"}}
        assert doc_methods == live_methods, f"Method mismatch on {path}: {doc_methods} != {live_methods}"


def test_adr_028_statuses_in_schemas_and_email_sync() -> None:
    for status in ("ready-to-submit", "waiting-for-user", "submission-unknown", "expired"):
        assert status in STATUSES
        assert status in STATUS_ORDER
