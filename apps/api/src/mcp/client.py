"""MCP client (spec §19): real JSON-RPC transport, tool discovery,
persisted registry, allowlist, no-chaining guardrail, sanitised outputs
(untrusted data), egress allowlist, per-call audit.

No chaining without a guardrail: a tool result can never trigger another
tool call unless the guardrail approves it. The client never approves a
chain itself — ``McpSession`` permits exactly one ``call_tool`` per
session, and a second call raises ``ChainBlockedError`` unless an
explicit ``ChainGuard.approve()`` happened in between. ``McpClient``
creates one fresh session per call, so the normal path is always a
single call whose result is returned, never acted on.
"""
from __future__ import annotations

import re
import uuid

from ..core.audit import write_audit
from ..models.models import ConfigEntry
from .policy import ALLOWED_TOOLS, EGRESS_ALLOWLIST, sanitise_output
from .transport import (
    CLIENT_INFO,
    MCP_PROTOCOL_VERSION,
    McpProtocolError,
    McpToolError,
    build_transport,
)

__all__ = [
    "ALLOWED_TOOLS",
    "EGRESS_ALLOWLIST",
    "ChainBlockedError",
    "ChainGuard",
    "McpClient",
    "McpRegistry",
    "McpSession",
    "sanitise_output",
]

_SERVER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TRANSPORTS = {"http", "stdio"}


class ChainBlockedError(PermissionError):
    """A second tool call on one session without explicit guardrail approval."""


class ChainGuard:
    """Explicit, human-approved permission to chain one more tool call.

    Only an explicit caller decision may call ``approve()``; the client
    and the agent runner never do. One approval covers exactly one extra
    call, then it is spent.
    """

    def __init__(self):
        self._approved = False

    def approve(self) -> None:
        self._approved = True

    def consume(self) -> bool:
        approved, self._approved = self._approved, False
        return approved


class McpRegistry:
    """Registry of MCP servers, persisted in ``ConfigEntry``.

    Two scopes share one table:
    - Shared directory (``user_id IS NULL``): servers an admin adds for
      the whole install. The directory listing stays admin-gated.
    - Per-user servers (``user_id`` = the user): a server a signed-in
      user adds for themselves in Settings, with their own URL and
      their own credential (stored in the vault, never in ConfigEntry).
      A user never depends on an admin to connect their own server.

    Storage (no new table — existing ``ConfigEntry`` table):
    - ``plugin_id=f"mcp:{server_id}"``, ``key="connection"`` — the
      transport record: ``{transport, url | command+args, admin_only,
      name}``. Global rows (``user_id IS NULL``) are the shared
      directory; per-user rows carry that user's id.
    - ``plugin_id=f"mcp:{server_id}"``, ``key="security"`` —
      ``{"enabled": bool}``. This is the SAME row the Settings toggle
      flips per user, so toggling a server in Settings flips the flag
      this registry reads. A server is usable only when enabled;
      freshly added servers default to disabled.

    With no ``db`` the registry is an in-memory mirror only (used by
    db-less callers and tests that inject a session per call). With a
    session, every write commits to the DB and every read re-reads it,
    so a new ``McpRegistry`` instance after a restart sees the same
    servers — persistence is verified by ``tests/unit/test_mcp_client.py``.
    """

    def __init__(self, db=None):
        self.db = db
        self.servers: dict[str, dict] = {}

    # -- internal DB helpers -------------------------------------------------
    @staticmethod
    def _conn_row(db, server_id: str, user_id: str | None = None):
        q = db.query(ConfigEntry).filter(
            ConfigEntry.plugin_id == f"mcp:{server_id}",
            ConfigEntry.key == "connection")
        if user_id is None:
            return q.filter(ConfigEntry.user_id.is_(None)).first()
        return q.filter(ConfigEntry.user_id == str(user_id)).first()

    @staticmethod
    def _conn_rows(db, server_id: str):
        """Connection rows for one server id: the shared row (if any)
        plus every per-user row. Per-user rows are distinct servers
        that happen to share an id namespace with the directory."""
        return db.query(ConfigEntry).filter(
            ConfigEntry.plugin_id == f"mcp:{server_id}",
            ConfigEntry.key == "connection").all()

    @staticmethod
    def _sec_row(db, server_id: str, user_id: str | None = None):
        q = db.query(ConfigEntry).filter(
            ConfigEntry.plugin_id == f"mcp:{server_id}", ConfigEntry.key == "security")
        if user_id is None:
            return q.filter(ConfigEntry.user_id.is_(None)).first()
        return q.filter(ConfigEntry.user_id == str(user_id)).first()

    @staticmethod
    def _host_of(url: str) -> str:
        hostport = url.split("://", 1)[-1].split("/", 1)[0].split("@", 1)[-1].lower()
        if hostport.startswith("["):  # IPv6 literal: [::1]:8080
            return hostport.split("]", 1)[0] + "]"
        return hostport.split(":", 1)[0]

    # -- writes ---------------------------------------------------------------
    def add_server(self, server_id: str, url: str | None = None, admin_only: bool = True,
                   *, transport: str = "http", command: list[str] | None = None,
                   args: list[str] | None = None, enabled: bool = False,
                   db=None, user_id: str | None = None, name: str | None = None,
                   allow_stdio: bool = False) -> dict:
        """Add a server. ``user_id=None`` adds to the shared directory
        (admin path); ``user_id`` set adds that user's own server — the
        user needs no admin to connect an HTTP server, while ``stdio``
        subprocess servers require ``allow_stdio=True`` (owner/admin)."""
        if not _SERVER_ID_RE.match(server_id or ""):
            raise ValueError(f"Invalid MCP server id {server_id!r}: use lowercase letters, digits, '-' or '_'")
        if transport not in _TRANSPORTS:
            raise ValueError(
                f"Unsupported MCP transport {transport!r} — supported: 'http' (Streamable HTTP), 'stdio'")
        if user_id is not None:
            if transport == "stdio" and not allow_stdio:
                raise PermissionError("Local stdio MCP servers require owner or admin role")
            admin_only = False
        record: dict = {"server_id": server_id, "transport": transport,
                      "admin_only": admin_only, "enabled": bool(enabled),
                      "scope": "user" if user_id is not None else "shared"}
        if name:
            record["name"] = name
        if transport == "http":
            if not url or "://" not in url:
                raise ValueError("HTTP MCP server needs a URL such as http://127.0.0.1:8080/mcp")
            host = self._host_of(url)
            if host not in EGRESS_ALLOWLIST:
                raise ValueError(f"Egress not allowlisted: {host}")
            record["url"] = url
        else:
            if not command or not all(isinstance(c, str) and c for c in command):
                raise ValueError("stdio MCP server needs a command argv list")
            record["command"] = list(command)
            record["args"] = list(args or [])
        db = db if db is not None else self.db
        if db is not None:
            row = self._conn_row(db, server_id, user_id)
            value = {"transport": transport, "admin_only": admin_only}
            if name:
                value["name"] = name
            if transport == "http":
                value["url"] = url
            else:
                value["command"] = list(command or [])
                value["args"] = list(args or [])
            if row:
                row.value = value
                row.version += 1
            else:
                db.add(ConfigEntry(id=str(uuid.uuid4()),
                                   user_id=str(user_id) if user_id else None,
                                   plugin_id=f"mcp:{server_id}", key="connection",
                                   value=value, updated_by=f"user:{user_id}" if user_id else "system:mcp"))
            self.set_enabled(server_id, enabled, db=db, user_id=user_id)
            db.commit()
        self.servers[server_id] = record
        return dict(record)

    def remove_server(self, server_id: str, db=None, user_id: str | None = None) -> None:
        """Remove a server. With ``user_id`` set, only that user's own
        server row is removed — the shared directory entry (if any) is
        untouched. With ``user_id=None`` (admin path), the shared rows
        are removed."""
        db = db if db is not None else self.db
        if db is not None:
            for key in ("connection", "security"):
                q = db.query(ConfigEntry).filter(
                    ConfigEntry.plugin_id == f"mcp:{server_id}", ConfigEntry.key == key)
                if user_id is None:
                    q = q.filter(ConfigEntry.user_id.is_(None))
                else:
                    q = q.filter(ConfigEntry.user_id == str(user_id))
                for row in q.all():
                    db.delete(row)
            db.commit()
        self.servers.pop(server_id, None)

    def set_enabled(self, server_id: str, enabled: bool, db=None, user_id: str | None = None) -> None:
        """Flip the persisted enabled flag (same row the Settings toggle uses)."""
        db = db if db is not None else self.db
        if db is not None:
            row = self._sec_row(db, server_id, user_id)
            if row:
                row.value = {"enabled": bool(enabled)}
                row.version += 1
            else:
                db.add(ConfigEntry(id=str(uuid.uuid4()),
                                   user_id=str(user_id) if user_id else None,
                                   plugin_id=f"mcp:{server_id}", key="security",
                                   value={"enabled": bool(enabled)}, updated_by="system:mcp"))
            db.commit()
        rec = self.servers.get(server_id)
        if rec is not None:
            rec["enabled"] = bool(enabled)

    # -- reads ----------------------------------------------------------------
    def get_server(self, server_id: str, db=None, user_id: str | None = None) -> dict | None:
        """A user's own server wins for that user; otherwise the shared
        directory entry. With no user in scope, only the shared entry."""
        db = db if db is not None else self.db
        if db is not None:
            row = None
            if user_id is not None:
                row = self._conn_row(db, server_id, user_id)
            if row is None:
                row = self._conn_row(db, server_id)
            if row is None:
                return self.servers.get(server_id)
            value = dict(row.value or {})
            record = {"server_id": server_id, "transport": value.get("transport", "http"),
                      "admin_only": value.get("admin_only", True),
                      "scope": "user" if row.user_id is not None else "shared"}
            if value.get("name"):
                record["name"] = value["name"]
            if record["transport"] == "http":
                record["url"] = value.get("url")
            else:
                record["command"] = value.get("command") or []
                record["args"] = value.get("args") or []
            record["enabled"] = self.is_enabled(server_id, db=db, user_id=user_id)
            self.servers[server_id] = record
            return dict(record)
        return self.servers.get(server_id)

    def list_servers(self, db=None, user_id: str | None = None) -> list[str]:
        db = db if db is not None else self.db
        if db is not None:
            q = db.query(ConfigEntry).filter(
                ConfigEntry.key == "connection", ConfigEntry.plugin_id.like("mcp:%"))
            if user_id is None:
                q = q.filter(ConfigEntry.user_id.is_(None))
            else:
                q = q.filter((ConfigEntry.user_id.is_(None))
                             | (ConfigEntry.user_id == str(user_id)))
            ids = {r.plugin_id[len("mcp:"):] for r in q.all()}
            return sorted(ids | set(self.servers))
        return sorted(self.servers)

    def list_server_records(self, db=None, user_id: str | None = None) -> list[dict]:
        out = []
        for server_id in self.list_servers(db=db, user_id=user_id):
            rec = self.get_server(server_id, db=db, user_id=user_id)
            if rec is not None:
                rec = dict(rec)
                rec["enabled"] = self.is_enabled(server_id, db=db, user_id=user_id)
                out.append(rec)
        return out

    def list_user_servers(self, db=None, user_id: str | None = None) -> list[dict]:
        """Only the servers this user added themselves (scope "user"),
        with their URL/name — never credentials (those live in the
        vault). Empty when the user added none."""
        if user_id is None:
            return []
        db = db if db is not None else self.db
        out = []
        if db is not None:
            rows = db.query(ConfigEntry).filter(
                ConfigEntry.user_id == str(user_id), ConfigEntry.key == "connection",
                ConfigEntry.plugin_id.like("mcp:%")).all()
            for row in rows:
                server_id = row.plugin_id[len("mcp:"):]
                value = dict(row.value or {})
                rec: dict = {"server_id": server_id,
                             "transport": value.get("transport", "http"),
                             "admin_only": False, "scope": "user",
                             "enabled": self.is_enabled(server_id, db=db, user_id=user_id)}
                if value.get("name"):
                    rec["name"] = value["name"]
                if rec["transport"] == "http":
                    rec["url"] = value.get("url")
                else:
                    rec["command"] = value.get("command") or []
                    rec["args"] = value.get("args") or []
                out.append(rec)
            return sorted(out, key=lambda r: r["server_id"])
        return [dict(r) for r in self.servers.values()
                if r.get("scope") == "user"]

    def is_enabled(self, server_id: str, db=None, user_id: str | None = None) -> bool:
        """Enabled when the most recently written flag says so.

        Two rows can carry the flag: the global row (written by
        ``add_server`` / admin ``set_enabled``) and the calling user's
        per-user row (written by the Settings toggle). The newest write
        wins, so toggling a server in Settings genuinely flips the flag
        the client reads. Default when neither exists: disabled."""
        db = db if db is not None else self.db
        if db is not None:
            rows = [r for r in (self._sec_row(db, server_id),
                                self._sec_row(db, server_id, user_id) if user_id else None)
                    if r is not None]
            if not rows:
                return False
            newest = max(rows, key=lambda r: r.updated_at or r.created_at)
            return bool((newest.value or {}).get("enabled", False))
        rec = self.servers.get(server_id)
        return bool(rec.get("enabled", False)) if rec else False


class McpSession:
    """One live MCP session: initialize → tools/list → at most one tools/call.

    The one-call-per-session rule IS the no-chaining guardrail: a tool
    result is returned as data and can never trigger a second call from
    inside this session. A second call needs an explicit
    ``ChainGuard.approve()`` from the caller — the client never approves.
    """

    def __init__(self, transport, guard: ChainGuard | None = None):
        self.transport = transport
        self.guard = guard or ChainGuard()
        self.server_info: dict | None = None
        self.protocol_version: str | None = None
        self._initialized = False
        self._calls = 0

    def __enter__(self):
        self.initialize()
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self) -> None:
        self.transport.close()

    def initialize(self) -> dict:
        result = self.transport.request("initialize", {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        })
        if not isinstance(result, dict) or "protocolVersion" not in result:
            raise McpProtocolError("MCP server initialize response has no protocolVersion")
        self.protocol_version = result["protocolVersion"]
        self.server_info = result.get("serverInfo") or {}
        self._initialized = True
        # Notification: no response expected; failures are swallowed by the transport.
        self.transport.notify("notifications/initialized")
        return result

    def _require_initialized(self) -> None:
        if not self._initialized:
            self.initialize()

    def list_tools(self) -> list[dict]:
        self._require_initialized()
        result = self.transport.request("tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(tools, list):
            raise McpProtocolError("MCP server tools/list response has no tools list")
        return [t for t in tools if isinstance(t, dict) and "name" in t]

    def call_tool(self, name: str, arguments: dict | None = None) -> str:
        self._require_initialized()
        if self._calls >= 1 and not self.guard.consume():
            raise ChainBlockedError(
                "No chaining: a tool result cannot trigger another tool call "
                "unless the guardrail explicitly approves it (ChainGuard.approve())")
        self._calls += 1
        result = self.transport.request("tools/call", {
            "name": name, "arguments": arguments or {}})
        if not isinstance(result, dict):
            raise McpProtocolError("MCP server tools/call response is not an object")
        if result.get("isError"):
            text = _content_text(result.get("content")) or "tool reported an error"
            raise McpToolError(f"MCP tool {name} failed on the server: {text[:500]}")
        content_text = _content_text(result.get("content"))
        if content_text is None and "structuredContent" in result:
            import json as _json
            content_text = _json.dumps(result["structuredContent"], default=str)
        if content_text is None:
            raise McpProtocolError(f"MCP tool {name} returned no usable content")
        return content_text


def _content_text(content) -> str | None:
    if not isinstance(content, list):
        return None
    parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif block.get("type") == "resource" and isinstance(block.get("resource"), dict):
            resource = block["resource"]
            if isinstance(resource.get("text"), str):
                parts.append(resource["text"])
    return "\n".join(parts) if parts else None


class McpClient:
    """Allowlisted, audited MCP tool calls over a real transport."""

    def __init__(self, registry: McpRegistry, timeout: float = 30.0):
        self.registry = registry
        self.timeout = timeout

    def _session_for(self, server_id: str, db=None, user_id: str | None = None) -> McpSession:
        record = self.registry.get_server(server_id, db=db, user_id=user_id)
        if record is None:
            raise ValueError(f"Unknown MCP server: {server_id}")
        headers = None
        if user_id is not None and record.get("scope") == "user":
            # A user's own server credential, from their vault entry —
            # never from the shared directory, never logged.
            from ..core.vault import get_secret, mcp_secret_name

            credential = get_secret(mcp_secret_name(str(user_id), server_id))
            if credential:
                headers = {"Authorization": f"Bearer {credential}"}
        transport = build_transport(record, timeout=self.timeout, headers=headers)
        return McpSession(transport)

    def discover_tools(self, server_id: str, db=None, user_id: str | None = None) -> list[dict]:
        """List the server's tools, flagged against the core allowlist.

        Discovery is read-only: it never calls a tool. Only allowlisted
        tools may ever be *called*, even if the server offers more.
        """
        record = self.registry.get_server(server_id, db=db, user_id=user_id)
        if record is None:
            raise ValueError(f"Unknown MCP server: {server_id}")
        with self._session_for(server_id, db=db, user_id=user_id) as session:
            tools = session.list_tools()
        return [
            {
                "name": t.get("name"),
                "description": t.get("description", ""),
                "inputSchema": t.get("inputSchema")
                if isinstance(t.get("inputSchema"), dict)
                else {"type": "object", "properties": {}},
                "allowed": t.get("name") in ALLOWED_TOOLS,
            }
            for t in tools
        ]

    def call_tool(self, server_id: str, tool: str, arguments: dict | None = None,
                  *, db=None, user_id: str | None = None, actor: str | None = None) -> dict:
        # 1. Allowlist first — refused before any network contact.
        if tool not in ALLOWED_TOOLS:
            raise PermissionError(f"Tool not allowlisted: {tool}")
        record = self.registry.get_server(server_id, db=db, user_id=user_id)
        if record is None:
            raise ValueError(f"Unknown MCP server: {server_id}")
        # 2. Disabled servers stay unusable until enabled in Settings
        # (shared servers by an admin, own servers by the user).
        if not self.registry.is_enabled(server_id, db=db, user_id=user_id):
            raise PermissionError(
                f"MCP server {server_id} is disabled — enable it in Settings first")
        # 3. Real session: initialize, discover, verify the server actually
        #    offers this tool (unknown/refused tools fail loudly, never silently).
        with self._session_for(server_id, db=db, user_id=user_id) as session:
            offered = {t.get("name") for t in session.list_tools()}
            if tool not in offered:
                raise ValueError(
                    f"MCP server {server_id} does not offer tool {tool} "
                    f"(offers: {sorted(offered) or 'none'})")
            raw = session.call_tool(tool, arguments or {})
        # 4. Tool output is untrusted data: sanitise before returning/storing.
        result = sanitise_output(raw)
        # 5. Audit every call. Arguments and result text are NOT logged:
        #    arguments may carry secrets and results are untrusted data.
        if db is not None:
            write_audit(db, actor=actor or (f"user:{user_id}" if user_id else "system:mcp"),
                        action="mcp.call", entity_type="mcp", entity_id=server_id,
                        user_id=user_id, details={"tool": tool, "server_id": server_id})
            db.commit()
        return {"server_id": server_id, "tool": tool, "result": result}
