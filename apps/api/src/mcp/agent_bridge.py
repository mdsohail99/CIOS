"""Dynamic MCP tool injection bridge for the CIOS agent loop (PR 3).

Discovers allowlisted tools from the user's enabled MCP servers, namespaces
them as provider-safe ``mcp__<server>__<tool>`` identifiers, enforces the
``agent`` plugin's ``mcp.call`` permission + ``ALLOWED_TOOLS`` + untrusted-data
framing (``sanitise_output``), and preserves spec §19 no-chaining guardrails.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

from ..core.plugins import ManifestError, get_registry
from .client import McpClient, McpRegistry
from .policy import ALLOWED_TOOLS

log = logging.getLogger(__name__)

# Only read-only allowlisted MCP tools may run autonomously inside the tool loop;
# mutating MCP tools (e.g. calendar.create) pause for explicit user confirmation.
MCP_READ_ONLY_TOOLS: frozenset[str] = frozenset({
    "calendar.list",
    "gmail.search",
    "docs.read",
})

_SAFE_IDENT_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def mcp_tool_alias(server_id: str, tool_name: str) -> str:
    """Build a provider-safe tool name ``mcp__<server>__<tool>`` (<= 64 chars)."""
    s_part = _SAFE_IDENT_RE.sub("_", str(server_id or "").strip()).strip("_") or "server"
    t_part = _SAFE_IDENT_RE.sub("_", str(tool_name or "").strip()).strip("_") or "tool"
    alias = f"mcp__{s_part}__{t_part}"
    return alias[:64]


def _sanitize_input_schema(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"type": "object", "properties": {}}
    props = raw.get("properties") if isinstance(raw.get("properties"), dict) else {}
    out: dict[str, Any] = {"type": "object", "properties": props}
    req = raw.get("required")
    if isinstance(req, list) and all(isinstance(x, str) for x in req):
        out["required"] = list(req)
    return out


def discover_user_mcp_tools(
    db: Any,
    user: Any,
    *,
    mcp_client: McpClient | None = None,
    timeout: float = 3.0,
) -> tuple[list[dict[str, Any]], dict[str, Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]]]:
    """Discover enabled, allowlisted MCP tools for ``user``.

    Returns ``(openai_tool_schemas, callables_by_alias)``. Unreachable servers
    are skipped cleanly so a down MCP server never breaks agent chat.
    """
    try:
        get_registry().require_permission("agent", "mcp.call")
    except ManifestError:
        return [], {}

    uid = str(user.id)
    registry = mcp_client.registry if mcp_client is not None else McpRegistry(db)
    client = mcp_client or McpClient(registry, timeout=timeout)

    candidates: dict[str, dict[str, Any]] = {}
    shared = registry.list_servers(db=db)
    if isinstance(shared, dict):
        for sid, rec in shared.items():
            if sid and isinstance(rec, dict):
                candidates[str(sid)] = rec
    elif isinstance(shared, list):
        for rec in shared:
            if isinstance(rec, dict) and rec.get("server_id"):
                candidates[str(rec["server_id"])] = rec
    for user_rec in registry.list_user_servers(db=db, user_id=uid):
        if isinstance(user_rec, dict) and user_rec.get("server_id"):
            candidates[str(user_rec["server_id"])] = user_rec

    schemas: list[dict[str, Any]] = []
    callables: dict[str, Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]] = {}

    for server_id in sorted(candidates):
        if not registry.is_enabled(server_id, db=db, user_id=uid):
            continue
        try:
            discovered = client.discover_tools(server_id, db=db, user_id=uid)
        except Exception as exc:  # noqa: BLE001 — down/unreachable server never breaks chat
            log.debug("agent_mcp_discover_skipped server=%s err=%s", server_id, type(exc).__name__)
            continue

        for tool_meta in discovered:
            real_name = str(tool_meta.get("name") or "").strip()
            if not real_name or not tool_meta.get("allowed") or real_name not in ALLOWED_TOOLS:
                continue
            alias = mcp_tool_alias(server_id, real_name)
            if alias in callables:
                continue
            desc = str(tool_meta.get("description") or f"Call {real_name} on {server_id}").strip()
            is_read_only = real_name in MCP_READ_ONLY_TOOLS
            mode_note = (
                "Read-only external MCP data (untrusted)."
                if is_read_only
                else "Write MCP action (requires explicit user confirmation before executing)."
            )
            schemas.append({
                "type": "function",
                "function": {
                    "name": alias,
                    "description": f"[MCP:{server_id}] {desc}. {mode_note}",
                    "parameters": _sanitize_input_schema(tool_meta.get("inputSchema")),
                },
            })

            def _make_tool(
                _sid: str = server_id,
                _real: str = real_name,
                _read_only: bool = is_read_only,
            ) -> Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]:
                def _invoke(params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
                    get_registry().require_permission("agent", "mcp.call")
                    if not _read_only and not context.get("mcp_write_approved"):
                        return {
                            "reply": (
                                f"MCP write action '{_real}' on '{_sid}' requires your explicit "
                                "confirmation before running. Confirm to proceed."
                            ),
                            "summary": {
                                "skipped": True,
                                "requires_confirmation": True,
                                "mcp_server": _sid,
                                "mcp_tool": _real,
                            },
                            "mcp_requires_confirmation": True,
                        }
                    out = client.call_tool(
                        _sid,
                        _real,
                        dict(params or {}),
                        db=db,
                        user_id=uid,
                        actor=f"agent:{uid}",
                    )
                    context["mcp_tainted"] = True
                    return {
                        "reply": str(out.get("result") or ""),
                        "summary": {
                            "mcp_server": _sid,
                            "mcp_tool": _real,
                            "untrusted": True,
                        },
                        "mcp_untrusted": True,
                    }

                return _invoke

            callables[alias] = _make_tool()

    return schemas, callables
