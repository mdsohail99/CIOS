"""Local stdio MCP server bridge for CIOS (dev web app + packaged desktop .exe).

Connects any stdio MCP harness (Claude Desktop, Cursor, Antigravity, Codex) to
the running local CIOS FastAPI server over Streamable HTTP (``POST /mcp``),
automatically discovering both the URL and ``X-CIOS-Install-Token`` from:
  1. Explicit CLI flags / env vars (``--url``, ``CIOS_MCP_URL``, ``CIOS_INSTALL_TOKEN``)
  2. Explicit desktop data dir (``CIOS_APP_DATA_DIR/install-token``)
  3. Source dev checkout (``apps/api/.env`` on ``127.0.0.1:8000``)
  4. Default packaged CIOS Desktop app-data (``app.cios.desktop/install-token``)

If the local API is not running yet during harness startup (``initialize``,
``tools/list``, ``resources/list``, ``prompts/list``), responds with CIOS's
metadata directly from ``src.mcp.server`` (when running from a source checkout)
so MCP clients still register CIOS cleanly before the app is launched.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx  # pyrefly: ignore[missing-import]

DEFAULT_API_URL = "http://127.0.0.1:8000"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _desktop_data_dir() -> Path:
    override = os.environ.get("CIOS_APP_DATA_DIR", "").strip()
    if override:
        return Path(override)
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        return base / "app.cios.desktop"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "app.cios.desktop"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
    return base / "app.cios.desktop"


def _read_dotenv_value(env_path: Path, key: str) -> str | None:
    if not env_path.is_file():
        return None
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == key:
            cleaned = v.strip().strip('"').strip("'")
            return cleaned or None
    return None


def _validate_target_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return cleaned
    if parsed.scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return cleaned
    raise ValueError(
        f"Refusing non-loopback HTTP MCP URL '{cleaned}'. Use http://127.0.0.1/... or https://..."
    )


def resolve_api_url(explicit_url: str | None = None) -> str:
    """Resolve the local CIOS API base URL."""
    for candidate in (
        explicit_url,
        os.environ.get("CIOS_MCP_URL"),
        os.environ.get("CIOS_API_URL"),
    ):
        if candidate and candidate.strip():
            return _validate_target_url(candidate)
    port = os.environ.get("CIOS_DESKTOP_API_PORT", "").strip()
    if port.isdigit():
        return f"http://127.0.0.1:{port}"
    return DEFAULT_API_URL


def resolve_install_token(explicit_token: str | None = None) -> str | None:
    """Resolve ``X-CIOS-Install-Token`` from env, explicit desktop data dir, dev `.env`, or default desktop data dir."""
    if explicit_token and explicit_token.strip():
        return explicit_token.strip()
    env_tok = os.environ.get("CIOS_INSTALL_TOKEN", "").strip()
    if env_tok:
        return env_tok
    if os.environ.get("CIOS_APP_DATA_DIR", "").strip():
        override_tok_file = _desktop_data_dir() / "install-token"
        if override_tok_file.is_file():
            tok = override_tok_file.read_text(encoding="utf-8", errors="ignore").strip()
            if tok:
                return tok
    dev_tok = _read_dotenv_value(_repo_root() / "apps" / "api" / ".env", "CIOS_INSTALL_TOKEN")
    if dev_tok:
        return dev_tok
    desktop_token_file = _desktop_data_dir() / "install-token"
    if desktop_token_file.is_file():
        tok = desktop_token_file.read_text(encoding="utf-8", errors="ignore").strip()
        if tok:
            return tok
    return None


def _offline_discovery_fallback(msg: Any) -> dict[str, Any] | None:
    """Serve read-only MCP discovery locally if the CIOS HTTP server is offline."""
    if not isinstance(msg, dict):
        return None
    method = msg.get("method")
    req_id = msg.get("id")
    if method not in (
        "initialize",
        "ping",
        "tools/list",
        "resources/list",
        "resources/templates/list",
        "prompts/list",
        "prompts/get",
    ):
        return None
    api_dir = _repo_root() / "apps" / "api"
    if not api_dir.is_dir():
        return None
    if str(api_dir) not in sys.path:
        sys.path.insert(0, str(api_dir))
    placeholders = {
        "CIOS_INSTALL_TOKEN": "mcp-discovery-placeholder-token-01",
        "CIOS_JWT_SECRET": "mcp-discovery-placeholder-secret-01",
        "CIOS_DATABASE_URL": "sqlite:///:memory:",
        "CIOS_VAULT_BACKEND": "env",
    }
    added_keys: list[str] = []
    for k, v in placeholders.items():
        if k not in os.environ:
            os.environ[k] = v
            added_keys.append(k)
    try:
        mcp_srv = importlib.import_module("src.mcp.server")

        reply, _ = mcp_srv.handle_jsonrpc_message(msg, db=None, user=None)  # type: ignore[arg-type]
        return reply
    except (ImportError, OSError, RuntimeError, ValueError):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "CIOS discovery failed"}}
    finally:
        for k in added_keys:
            os.environ.pop(k, None)


def _write_stdout_json(payload: dict | list) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="CIOS local stdio MCP bridge")
    parser.add_argument("--url", help="CIOS API base URL (default: http://127.0.0.1:8000)")
    parser.add_argument("--token", help="Override X-CIOS-Install-Token")
    parser.add_argument("--timeout", type=float, default=60.0, help="HTTP request timeout in seconds")
    args = parser.parse_args(argv)

    base_url = resolve_api_url(args.url)
    mcp_url = f"{base_url}/mcp"
    token = resolve_install_token(args.token)
    session_id: str | None = None

    with httpx.Client(timeout=args.timeout, trust_env=False) as client:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                _write_stdout_json(
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
                )
                continue

            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            if token:
                headers["X-CIOS-Install-Token"] = token
            if session_id:
                headers["Mcp-Session-Id"] = session_id

            req_id = msg.get("id") if isinstance(msg, dict) else None
            is_notification = isinstance(msg, dict) and ("id" not in msg or msg.get("id") is None)

            try:
                resp = client.post(mcp_url, json=msg, headers=headers)
            except httpx.HTTPError as exc:
                if is_notification:
                    continue
                fallback = _offline_discovery_fallback(msg)
                if fallback is not None:
                    _write_stdout_json(fallback)
                    continue
                _write_stdout_json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": -32000,
                            "message": (
                                f"Could not reach CIOS at {base_url}. "
                                f"Start CIOS Desktop or run start.bat first ({exc.__class__.__name__})."
                            ),
                        },
                    }
                )
                continue

            new_sid = resp.headers.get("Mcp-Session-Id")
            if new_sid:
                session_id = new_sid

            if resp.status_code in (202, 204) or is_notification:
                continue

            try:
                body = resp.json()
            except ValueError:
                body = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": f"CIOS HTTP {resp.status_code}: non-JSON response"},
                }

            if resp.status_code >= 400 and isinstance(body, dict) and "jsonrpc" not in body:
                detail = body.get("detail") or f"HTTP {resp.status_code}"
                body = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": f"CIOS rejected MCP request: {detail}"},
                }

            _write_stdout_json(body)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
