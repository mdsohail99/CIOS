"""Export FastAPI's live OpenAPI 3.1.0 schema to ``docs/api/openapi.yaml``.

Usage:
    python scripts/export_openapi.py          # regenerate docs/api/openapi.yaml
    python scripts/export_openapi.py --check  # exit 1 if docs/api/openapi.yaml has drifted
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

# Ensure schema export works offline/in CI without touching a live DB or vault.
os.environ.setdefault("CIOS_INSTALL_TOKEN", "openapi-export-placeholder-token-value")
os.environ.setdefault("CIOS_JWT_SECRET", "openapi-export-placeholder-jwt-secret-value")
os.environ.setdefault("CIOS_DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("CIOS_VAULT_BACKEND", "env")

TARGET = REPO_ROOT / "docs" / "api" / "openapi.yaml"

_SPEC_DESCRIPTION = (
    "Career Intelligence Operating System — FastAPI backend (Track B).\n"
    "Auto-generated from FastAPI `app.openapi()` via `scripts/export_openapi.py`.\n"
    "Auth is CORE (ADR-006): every network-exposed endpoint requires a bearer token or\n"
    "HttpOnly session cookie, except the local per-install token flow on 127.0.0.1.\n"
    "Timestamps are absolute UTC (RFC 3339). Rate limits are per authenticated user.\n"
)


def build_openapi_dict() -> dict:
    from src.main import app

    app.openapi_schema = None
    spec = dict(app.openapi())
    spec["openapi"] = "3.1.0"
    info = dict(spec.get("info") or {})
    info["title"] = "CIOS API"
    info["version"] = info.get("version") or "1.1.0"
    info["description"] = _SPEC_DESCRIPTION
    spec["info"] = info
    spec["servers"] = [
        {
            "url": "http://127.0.0.1:8000",
            "description": "Local-first (Tauri) — binds 127.0.0.1 only, per-install token",
        }
    ]
    return spec


def render_yaml(spec: dict) -> str:
    return yaml.safe_dump(spec, sort_keys=True, allow_unicode=True, width=120)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export or verify docs/api/openapi.yaml")
    parser.add_argument("--check", action="store_true", help="Fail if docs/api/openapi.yaml is out of date")
    args = parser.parse_args(argv)

    rendered = render_yaml(build_openapi_dict())
    if args.check:
        if not TARGET.exists():
            print(f"MISSING: {TARGET}", file=sys.stderr)
            return 1
        current = TARGET.read_text(encoding="utf-8")
        if current != rendered:
            print(
                f"DRIFT: {TARGET} is out of sync with FastAPI app.openapi(). "
                "Run: python scripts/export_openapi.py",
                file=sys.stderr,
            )
            return 1
        print(f"OK: {TARGET} matches FastAPI app.openapi().")
        return 0

    TARGET.write_text(rendered, encoding="utf-8")
    print(f"Wrote {TARGET} ({len(rendered.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
