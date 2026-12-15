"""MCP router (spec §19): admin-only, tool allowlist, sanitisation,
egress allowlist, per-call audit. MCP tool outputs are untrusted data.

Real client: ``POST /api/v1/mcp/call`` now runs a genuine MCP session
(Streamable HTTP or stdio) through ``mcp.McpClient`` — no stub result.
Server down / timeout / protocol errors surface as honest 502/504s,
never a fake result. Policy constants live in ``mcp.policy`` and are
re-exported here so existing imports keep working.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.database import get_db
from ..core.plugins import require_permission
from ..core.security import get_current_user
from ..core.vault import delete_secret, has_secret, mcp_secret_name, set_secret
from ..mcp.client import McpClient, McpRegistry
from ..mcp.policy import ALLOWED_TOOLS, EGRESS_ALLOWLIST, sanitise_output
from ..mcp.transport import McpConnectionError, McpProtocolError, McpTimeoutError, McpToolError

__all__ = ["ALLOWED_TOOLS", "EGRESS_ALLOWLIST", "router", "sanitise_output"]

router = APIRouter(tags=["Admin"])


class McpCallIn(BaseModel):
    serverId: str
    tool: str
    arguments: dict = {}


class McpRegisterIn(BaseModel):
    serverId: str
    transport: str = "http"  # "http" (Streamable HTTP) | "stdio"
    url: str | None = None
    command: list[str] | None = None
    args: list[str] | None = None
    enabled: bool = False  # secure default: admin enables in Settings after adding


def _client(db: Session) -> McpClient:
    return McpClient(McpRegistry(db))


@router.post("/api/v1/mcp/call")
def mcp_call(body: McpCallIn, db: Session = Depends(get_db),
             user=Depends(require_permission("settings", "mcp.call", "owner", "admin"))):
    if body.tool not in ALLOWED_TOOLS:
        raise HTTPException(status_code=403, detail=f"Tool not allowlisted: {body.tool}")
    client = _client(db)
    try:
        return {"serverId": body.serverId, "tool": body.tool,
                "result": client.call_tool(
                    body.serverId, body.tool, body.arguments,
                    db=db, user_id=str(user.id), actor=f"user:{user.id}")["result"]}
    except (PermissionError, ValueError, McpTimeoutError,
            McpConnectionError, McpProtocolError, McpToolError) as exc:
        # Failed attempts are audit-logged too — with the error type only,
        # never raw server output (untrusted data, may carry secrets).
        write_audit(db, actor=f"user:{user.id}", action="mcp.call_failed",
                    entity_type="mcp", entity_id=body.serverId, user_id=user.id,
                    details={"tool": body.tool, "server_id": body.serverId,
                             "error_type": type(exc).__name__})
        db.commit()
        if isinstance(exc, PermissionError):
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if isinstance(exc, ValueError):
            # Unknown server, or server does not offer the tool.
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if isinstance(exc, McpTimeoutError):
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/v1/mcp/servers", status_code=201)
def register_mcp_server(body: McpRegisterIn, db: Session = Depends(get_db),
                        user=Depends(require_permission("settings", "mcp.call", "owner", "admin"))):
    """Admin-only: add an MCP server to the persisted registry."""
    registry = McpRegistry(db)
    try:
        record = registry.add_server(
            body.serverId, url=body.url, transport=body.transport,
            command=body.command, args=body.args, enabled=body.enabled, db=db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    write_audit(db, actor=f"user:{user.id}", action="mcp.server_registered",
                entity_type="mcp", entity_id=body.serverId, user_id=user.id,
                details={"server_id": body.serverId, "transport": body.transport})
    db.commit()
    # Never return command args: they may carry credentials.
    return {"serverId": record["server_id"], "transport": record["transport"],
            "url": record.get("url"), "enabled": registry.is_enabled(body.serverId, db=db)}


@router.get("/api/v1/mcp/servers/{server_id}/tools")
def discover_mcp_tools(server_id: str, db: Session = Depends(get_db),
                       user=Depends(require_permission("settings", "mcp.call", "owner", "admin"))):
    """Admin-only: live tool discovery — what the server offers, flagged
    against the core allowlist. Read-only; calls no tool."""
    client = _client(db)
    try:
        tools = client.discover_tools(server_id, db=db, user_id=str(user.id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except McpTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except (McpConnectionError, McpProtocolError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"serverId": server_id, "tools": tools}


# --- Per-user MCP servers -------------------------------------------------
# The shared directory above stays admin-gated. These endpoints let any
# signed-in user add, list, call and remove THEIR OWN server (own URL +
# own credential, stored per-user in the vault) without an admin.


class MyMcpServerIn(BaseModel):
    serverId: str
    name: str | None = None
    transport: str = "http"  # "http" (Streamable HTTP) | "stdio"
    url: str | None = None
    command: list[str] | None = None
    args: list[str] | None = None
    apiKey: str | None = None  # this user's credential for their server; vault only
    enabled: bool = False  # secure default: enable in Settings after adding


class MyMcpKeyIn(BaseModel):
    apiKey: str


def _my_server_out(record: dict, db: Session, user_id: str) -> dict:
    registry = McpRegistry(db)
    return {"serverId": record["server_id"], "name": record.get("name") or record["server_id"],
            "transport": record["transport"], "url": record.get("url"),
            "enabled": registry.is_enabled(record["server_id"], db=db, user_id=user_id),
            "hasApiKey": has_secret(mcp_secret_name(user_id, record["server_id"])),
            "scope": "user"}


def _is_privileged_role(request: Request, user) -> bool:
    role = getattr(request.state, "role", None) or getattr(user, "role", "user")
    return role in ("owner", "admin")


@router.post("/api/v1/mcp/my-servers", status_code=201)
def add_my_mcp_server(body: MyMcpServerIn, request: Request, db: Session = Depends(get_db),
                      user=Depends(get_current_user),
                      _perm=Depends(require_permission("settings", "mcp.call"))):
    """Add the calling user's own MCP server. HTTP servers need no admin;
    stdio subprocess servers require owner/admin role. Never returns credentials."""
    if body.transport != "http" and (body.command or body.args) and not _is_privileged_role(request, user):
        raise HTTPException(status_code=403, detail="Local stdio MCP servers require owner or admin role")
    registry = McpRegistry(db)
    try:
        record = registry.add_server(
            body.serverId, url=body.url, transport=body.transport,
            command=body.command, args=body.args, enabled=body.enabled,
            db=db, user_id=str(user.id), name=body.name,
            allow_stdio=_is_privileged_role(request, user))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if body.apiKey:
        if len(body.apiKey) > 4096:
            raise HTTPException(status_code=422, detail="API key is too long")
        set_secret(mcp_secret_name(str(user.id), body.serverId), body.apiKey.strip())
    write_audit(db, actor=f"user:{user.id}", action="mcp.my_server_added",
                entity_type="mcp", entity_id=body.serverId, user_id=user.id,
                details={"server_id": body.serverId, "transport": body.transport,
                         "has_api_key": bool(body.apiKey)})
    db.commit()
    return _my_server_out(record, db, str(user.id))


@router.get("/api/v1/mcp/my-servers")
def list_my_mcp_servers(db: Session = Depends(get_db), user=Depends(get_current_user),
                        _perm=Depends(require_permission("settings", "mcp.call"))):
    """The calling user's own MCP servers, alongside the shared
    directory (which stays in Settings → Providers)."""
    registry = McpRegistry(db)
    return [_my_server_out(r, db, str(user.id))
            for r in registry.list_user_servers(db=db, user_id=str(user.id))]


@router.delete("/api/v1/mcp/my-servers/{server_id}")
def remove_my_mcp_server(server_id: str, db: Session = Depends(get_db),
                         user=Depends(get_current_user),
                         _perm=Depends(require_permission("settings", "mcp.call"))):
    """Remove the calling user's own server (and its vault credential).
    A shared directory entry with the same id is untouched."""
    registry = McpRegistry(db)
    owned = {r["server_id"] for r in registry.list_user_servers(db=db, user_id=str(user.id))}
    if server_id not in owned:
        raise HTTPException(status_code=404, detail="No such server of yours")
    registry.remove_server(server_id, db=db, user_id=str(user.id))
    delete_secret(mcp_secret_name(str(user.id), server_id))
    write_audit(db, actor=f"user:{user.id}", action="mcp.my_server_removed",
                entity_type="mcp", entity_id=server_id, user_id=user.id,
                details={"server_id": server_id})
    db.commit()
    return {"serverId": server_id, "removed": True}


@router.post("/api/v1/mcp/my-servers/{server_id}/key")
def store_my_mcp_server_key(server_id: str, body: MyMcpKeyIn, db: Session = Depends(get_db),
                            user=Depends(get_current_user),
                            _perm=Depends(require_permission("settings", "mcp.call"))):
    """Store (or replace) this user's credential for their own server.
    The key is never returned, logged, or written to the audit log."""
    registry = McpRegistry(db)
    owned = {r["server_id"] for r in registry.list_user_servers(db=db, user_id=str(user.id))}
    if server_id not in owned:
        raise HTTPException(status_code=404, detail="No such server of yours")
    key = (body.apiKey or "").strip()
    if not key:
        raise HTTPException(status_code=422, detail="API key is required")
    if len(key) > 4096:
        raise HTTPException(status_code=422, detail="API key is too long")
    set_secret(mcp_secret_name(str(user.id), server_id), key)
    write_audit(db, actor=f"user:{user.id}", action="mcp.my_server_key_stored",
                entity_type="mcp", entity_id=server_id, user_id=user.id,
                details={"has_api_key": True})
    db.commit()
    return {"serverId": server_id, "hasApiKey": True}


@router.delete("/api/v1/mcp/my-servers/{server_id}/key")
def revoke_my_mcp_server_key(server_id: str, db: Session = Depends(get_db),
                             user=Depends(get_current_user),
                             _perm=Depends(require_permission("settings", "mcp.call"))):
    """Remove only this user's stored credential for their own server.
    The server itself stays — use DELETE /api/v1/mcp/my-servers/{id}
    to remove the server too. Idempotent: revoking when no credential
    is stored still succeeds. The credential is never returned,
    logged, or written to the audit log."""
    registry = McpRegistry(db)
    owned = {r["server_id"] for r in registry.list_user_servers(db=db, user_id=str(user.id))}
    if server_id not in owned:
        raise HTTPException(status_code=404, detail="No such server of yours")
    delete_secret(mcp_secret_name(str(user.id), server_id))
    write_audit(db, actor=f"user:{user.id}", action="mcp.my_server_key_revoked",
                entity_type="mcp", entity_id=server_id, user_id=user.id,
                details={"has_api_key": False})
    db.commit()
    return {"serverId": server_id, "hasApiKey": False}


@router.get("/api/v1/mcp/my-servers/{server_id}/tools")
def discover_my_mcp_tools(server_id: str, request: Request, db: Session = Depends(get_db),
                          user=Depends(get_current_user),
                          _perm=Depends(require_permission("settings", "mcp.call"))):
    """Live tool discovery for the calling user's own server. Read-only."""
    registry = McpRegistry(db)
    owned = {r["server_id"]: r for r in registry.list_user_servers(db=db, user_id=str(user.id))}
    if server_id not in owned:
        raise HTTPException(status_code=404, detail="No such server of yours")
    if owned[server_id].get("transport") == "stdio" and not _is_privileged_role(request, user):
        raise HTTPException(status_code=403, detail="Local stdio MCP servers require owner or admin role")
    client = _client(db)
    try:
        tools = client.discover_tools(server_id, db=db, user_id=str(user.id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except McpTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except (McpConnectionError, McpProtocolError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"serverId": server_id, "tools": tools}


@router.post("/api/v1/mcp/my-servers/{server_id}/call")
def call_my_mcp_tool(server_id: str, body: McpCallIn, request: Request, db: Session = Depends(get_db),
                     user=Depends(get_current_user),
                     _perm=Depends(require_permission("settings", "mcp.call"))):
    """Call an allowlisted tool on the calling user's own server. The
    same allowlist, sanitisation and audit rules apply as the admin
    call path; the server must be enabled for this user."""
    if body.serverId != server_id:
        raise HTTPException(status_code=422, detail="serverId in the body must match the URL")
    registry = McpRegistry(db)
    owned = {r["server_id"]: r for r in registry.list_user_servers(db=db, user_id=str(user.id))}
    if server_id not in owned:
        raise HTTPException(status_code=404, detail="No such server of yours")
    if owned[server_id].get("transport") == "stdio" and not _is_privileged_role(request, user):
        raise HTTPException(status_code=403, detail="Local stdio MCP servers require owner or admin role")
    if body.tool not in ALLOWED_TOOLS:
        raise HTTPException(status_code=403, detail=f"Tool not allowlisted: {body.tool}")
    client = _client(db)
    try:
        return {"serverId": server_id, "tool": body.tool,
                "result": client.call_tool(
                    server_id, body.tool, body.arguments,
                    db=db, user_id=str(user.id), actor=f"user:{user.id}")["result"]}
    except (PermissionError, ValueError, McpTimeoutError,
            McpConnectionError, McpProtocolError, McpToolError) as exc:
        write_audit(db, actor=f"user:{user.id}", action="mcp.call_failed",
                    entity_type="mcp", entity_id=server_id, user_id=user.id,
                    details={"tool": body.tool, "server_id": server_id,
                             "error_type": type(exc).__name__})
        db.commit()
        if isinstance(exc, PermissionError):
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if isinstance(exc, McpTimeoutError):
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        raise HTTPException(status_code=502, detail=str(exc)) from exc
