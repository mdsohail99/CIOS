"""MCP client module: admin-only registry, allowlisted tools, sanitised
outputs (untrusted data), egress allowlist, per-call audit.

Real transport: minimal JSON-RPC 2.0 over Streamable HTTP and stdio
(see ``transport.py`` — the official MCP SDK is not installable in this
venv without breaking the pinned FastAPI/Pydantic versions).
"""
from .client import ChainBlockedError, ChainGuard, McpClient, McpRegistry, McpSession
from .policy import ALLOWED_TOOLS, EGRESS_ALLOWLIST, sanitise_output
from .transport import (
    McpConnectionError,
    McpError,
    McpProtocolError,
    McpTimeoutError,
    McpToolError,
    StdioTransport,
    StreamableHttpTransport,
)

__all__ = [
    "ALLOWED_TOOLS",
    "EGRESS_ALLOWLIST",
    "ChainBlockedError",
    "ChainGuard",
    "McpClient",
    "McpConnectionError",
    "McpError",
    "McpProtocolError",
    "McpRegistry",
    "McpSession",
    "McpTimeoutError",
    "McpToolError",
    "StdioTransport",
    "StreamableHttpTransport",
    "sanitise_output",
]
