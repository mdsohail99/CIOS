# MCP client — real transport

Replaces the v1 stub (`call_tool` returned a canned string; the registry
only held a URL in memory). The client now speaks real MCP.

## Transports supported

| Transport | How | Used by |
|---|---|---|
| `http` | Streamable HTTP (MCP 2025-03-26): POST JSON-RPC 2.0 to the server URL. Accepts `application/json` and `text/event-stream` (SSE) responses; honours `Mcp-Session-Id`. | Current FastMCP / hosted MCP servers |
| `stdio` | Newline-delimited JSON-RPC over a child process's stdin/stdout (`shell=False`, argv list only). | Local MCP servers |

**Not supported:** legacy SSE (`GET /sse` + POST to the `endpoint`
event). Servers must use Streamable HTTP or stdio; registering any
other transport fails fast with a clear error.

## Why no official MCP SDK

The official `mcp` Python SDK (1.13.1, tried 2026-11-30) is not
installable in this venv without breaking it: it upgrades `pydantic`
past 2.10.4 and `starlette` past 0.41.3, which FastAPI 0.115.6 pins,
and the upgraded install then fails to import. The venv was restored
to the pinned versions (`pip check` clean). `transport.py` therefore
implements the MCP wire protocol directly — `initialize`,
`tools/list`, `tools/call` as JSON-RPC 2.0 — using only `httpx`
(already pinned) and the standard library. **No new dependency.**

## Guarantees (unchanged from v1)

- **Allowlist only:** `ALLOWED_TOOLS` in `policy.py`. A non-allowlisted
  tool is refused before any network contact. Discovery
  (`discover_tools`) lists what a server offers and flags each tool
  `allowed: true/false`; calling a tool the server does not offer
  fails loudly, never silently.
- **Admin-only registration** in v1 (`require_role("owner", "admin")`).
- **No chaining:** `McpSession` allows exactly one `call_tool` per
  session; a second call raises `ChainBlockedError` unless an explicit
  `ChainGuard.approve()` happened. The client never approves a chain.
- **Untrusted output:** every tool result passes `sanitise_output`
  (instruction-like content is replaced, never executed).
- **Egress allowlist** enforced per server host at registration
  (`EGRESS_ALLOWLIST` in `policy.py`; loopback included for locally-run
  admin servers).
- **Audit:** every call — and every failed attempt — writes an audit
  row. Arguments and result text are never logged (secrets / untrusted
  data); only tool name, server id, and error type.
- **Timeouts:** 30 s default per request. Server down → honest
  `McpConnectionError` (HTTP 502), timeout → 504, never a fake result.

## Persistence

The registry is persisted in the existing `ConfigEntry` table — no new
table, no migration:

- `plugin_id="mcp:<server_id>"`, `key="connection"` — transport record
  (`transport`, `url` or `command`+`args`, `admin_only`), shared
  (global) rows for the directory plus per-user rows for servers a
  user added themselves.
- `plugin_id="mcp:<server_id>"`, `key="security"` —
  `{"enabled": bool}` — the same row the Settings toggle flips, so
  toggling a server in Settings flips the flag the client reads (the
  most recently written flag wins). Freshly added servers are disabled
  by default.

A new `McpRegistry` instance after a restart reads the same rows.

## Using it (owner/admin)

```http
POST /api/v1/mcp/servers
{"serverId": "gmail", "transport": "http",
 "url": "http://127.0.0.1:8080/mcp", "enabled": true}

GET  /api/v1/mcp/servers/gmail/tools     # discovery, allowlist-flagged
POST /api/v1/mcp/call
{"serverId": "gmail", "tool": "gmail.search", "arguments": {"query": "..."}}
```

To connect a real server, whoever adds it needs: the server's URL (or
local command for stdio) plus whatever credentials that server itself
requires. A shared directory server is added by an admin; a user adds
their own server themselves in Settings (`POST /api/v1/mcp/my-servers`)
with their own credential, stored per-user in the vault. Never put a
secret in `command`/`args` (they are stored in `ConfigEntry` and never
logged, but the vault is the right home for secrets).

## Tests

`tests/unit/test_mcp_client.py` — fake in-process MCP servers speaking
the same transports (HTTP incl. SSE responses, and stdio via a subprocess
script). No real external MCP server is needed.
