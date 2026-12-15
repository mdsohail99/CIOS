"""MCP policy (spec §19): tool allowlist, egress allowlist, output sanitisation.

Kept in its own module so both ``mcp.client`` and ``routers.mcp`` can import
it without a circular import. The guarantees live here and never move:

- allowlisted tools only (``ALLOWED_TOOLS``);
- egress allowlist enforced per server host;
- tool outputs are untrusted data, never instructions (``sanitise_output``).
"""
from __future__ import annotations

import re

ALLOWED_TOOLS = {"calendar.list", "calendar.create", "gmail.search", "docs.read"}

# Remote MCP servers may only live on these hosts. Loopback is included
# because a locally-run MCP server (admin-added, admin-only) is reached
# over 127.0.0.1/localhost; it is not a remote egress. Anything else
# must be added here deliberately — never at runtime from user input.
EGRESS_ALLOWLIST = {
    "calendar.google.com",
    "www.googleapis.com",
    "docs.google.com",
    "127.0.0.1",
    "localhost",
    "[::1]",
}

_INSTRUCTION_RE = re.compile(
    r"(?i)\b(ignore (previous|all) instructions|change mode|raise (the )?cap|exfiltrate|send .*password)\b"
)


def sanitise_output(text: str) -> str:
    """Strip instruction-like content from MCP tool outputs; they are data."""
    if _INSTRUCTION_RE.search(text or ""):
        return "[SANITISED: instruction-like content removed from MCP output]"
    return text
