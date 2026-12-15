"""Connected-sources directory: MCP servers (shared catalog plus the
user's own servers)."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ....core.audit import write_audit
from ....core.database import get_db
from ....core.plugins import require_permission
from ....core.security import get_current_user
from ....core.vault import has_secret, mcp_secret_name
from ....models.models import ConfigEntry
from ....schemas import McpServerOut
from . import PluginToggleIn

api = APIRouter(tags=["Settings"])

# MCP server directory (spec §19): 6 entries, same durable-seed pattern
# as the LLM catalog — a code constant plus per-user ConfigEntry rows
# created idempotently on list, so a reset still returns all 6 rows.
# Directory entries are not live connections: a shared server is usable
# only once an admin adds it; tools stay allowlisted and every call is
# audit-logged (routers/mcp.py). Alongside the directory, each user can
# add their OWN server in Settings (routers/mcp.py my-servers
# endpoints) — own URL, own vault credential, no admin needed — and
# those servers are listed with the directory by list_mcp_servers.
# google-calendar / gmail are the servers behind the allowlisted MCP
# tools; web-search and job-boards are the search/listing servers;
# files is the local-documents server; github is a directory entry for
# code, with no live connector until an admin adds one. This list
# matches the prototype's Connected services directory (Gmail,
# Calendar, Web Search, GitHub, Job Boards, Files).
MCP_CATALOG: list[tuple[str, str, str]] = [
    ("google-calendar", "Google Calendar", "Interview invites → calendar, with reminders."),
    ("gmail", "Gmail", "Search mail for employer replies and interview invites."),
    ("web-search", "Web Search", "Search the web for jobs and companies."),
    ("github", "GitHub", "Code, portfolio repositories and pull requests."),
    ("job-boards", "Job Boards", "Job board listings and applications."),
    ("files", "Files", "Local documents and resume files."),
]
MCP_SERVERS = [mid for mid, _, _ in MCP_CATALOG]
MCP_SERVER_INFO = {mid: (name, desc) for mid, name, desc in MCP_CATALOG}


def ensure_mcp_catalog(db, user_id: str) -> None:
    """Durable seed for the MCP directory: one ConfigEntry per server
    for this user, created only when missing. Never overwrites."""
    for mid, _, _ in MCP_CATALOG:
        existing = db.query(ConfigEntry).filter(
            ConfigEntry.user_id == user_id, ConfigEntry.plugin_id == f"mcp:{mid}",
            ConfigEntry.key == "security").first()
        if not existing:
            db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user_id, plugin_id=f"mcp:{mid}",
                               key="security", value={"enabled": False}, updated_by="system:seed"))
    db.commit()


def _mcp_server_out(server_id: str, db, user) -> McpServerOut:
    row = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == f"mcp:{server_id}",
                                       ConfigEntry.key == "security").first()
    value = row.value if row else {}
    name, desc = MCP_SERVER_INFO.get(server_id, (server_id, ""))
    return McpServerOut(id=server_id, name=name, description=desc,
                        connected=bool(value.get("enabled", False)))


@api.get("/api/v1/mcp/servers", response_model=list[McpServerOut])
def list_mcp_servers(db: Session = Depends(get_db), user=Depends(get_current_user),
                     _perm=Depends(require_permission("settings", "config.read"))):
    ensure_mcp_catalog(db, user.id)
    out = [_mcp_server_out(mid, db, user) for mid in MCP_SERVERS]
    # The user's own servers, listed alongside the shared directory so
    # Settings shows every server the user can use in one place.
    from ....mcp.client import McpRegistry

    registry = McpRegistry(db)
    for record in registry.list_user_servers(db=db, user_id=user.id):
        out.append(McpServerOut(
            id=record["server_id"], name=record.get("name") or record["server_id"],
            description="Your own MCP server — added by you in Settings.",
            connected=bool(record.get("enabled", False)), custom=True,
            url=record.get("url"),
            hasApiKey=has_secret(mcp_secret_name(user.id, record["server_id"]))))
    return out


@api.post("/api/v1/mcp/servers/{server_id}/toggle", response_model=McpServerOut)
def toggle_mcp_server(server_id: str, body: PluginToggleIn, db: Session = Depends(get_db),
                      user=Depends(get_current_user),
                      _perm=Depends(require_permission("settings", "mcp.call"))):
    enabled = body.enabled
    if server_id not in MCP_SERVERS:
        # A server the user added themselves: toggle that user's own
        # enabled flag for it (the shared directory is untouched).
        from ....mcp.client import McpRegistry

        registry = McpRegistry(db)
        owned = {r["server_id"] for r in registry.list_user_servers(db=db, user_id=user.id)}
        if server_id not in owned:
            raise HTTPException(status_code=404, detail="Unknown MCP server")
        registry.set_enabled(server_id, enabled, db=db, user_id=user.id)
        write_audit(db, actor=f"user:{user.id}", action="mcp.server_toggled", entity_type="mcp",
                    entity_id=server_id, user_id=user.id, details={"enabled": enabled})
        db.commit()
        record = registry.get_server(server_id, db=db, user_id=user.id) or {}
        return McpServerOut(id=server_id, name=record.get("name") or server_id,
                            description="Your own MCP server — added by you in Settings.",
                            connected=enabled, custom=True, url=record.get("url"))
    row = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == f"mcp:{server_id}",
                                       ConfigEntry.key == "security").first()
    value = dict(row.value) if row else {}
    value["enabled"] = enabled
    if row:
        row.value = value
        row.version += 1
    else:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user.id, plugin_id=f"mcp:{server_id}",
                           key="security", value=value, updated_by=f"user:{user.id}"))
    write_audit(db, actor=f"user:{user.id}", action="mcp.server_toggled", entity_type="mcp",
                entity_id=server_id, user_id=user.id, details={"enabled": enabled})
    db.commit()
    return _mcp_server_out(server_id, db, user)
