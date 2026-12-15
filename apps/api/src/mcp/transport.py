"""Minimal MCP wire transport: JSON-RPC 2.0 over Streamable HTTP and stdio.

Why minimal JSON-RPC instead of the official MCP Python SDK: the SDK
(``mcp`` 1.13.1, tried 2026-11-30) is not installable in this repo's venv
without breaking it — it upgrades ``pydantic`` past 2.10.4 and ``starlette``
past 0.41.3, which FastAPI 0.115.6 pins, and the upgraded install then
fails to import (``eval_type_backport``). The venv was restored to the
pinned versions (``pip check`` clean). This module therefore speaks the
MCP wire protocol directly — ``initialize`` / ``tools/list`` /
``tools/call`` as JSON-RPC 2.0 — using only ``httpx`` (already pinned in
requirements.txt) and the standard library. No new dependency was added.

Transports supported
--------------------
- ``http`` — Streamable HTTP (MCP 2025-03-26): POST JSON-RPC to the
  server URL. Accepts both a plain ``application/json`` response and a
  ``text/event-stream`` (SSE) response, and honours the ``Mcp-Session-Id``
  response header on later requests. This is the transport current
  FastMCP / MCP servers use.
- ``stdio`` — newline-delimited JSON-RPC over a child process's stdin /
  stdout (``shell=False``, argv list only — no shell injection surface).
  This is the transport local MCP servers use.

NOT supported: legacy SSE (GET ``/sse`` then POST to the ``endpoint``
event). Servers must use Streamable HTTP or stdio; a legacy-SSE-only
server fails fast with a clear error at registration time (unknown
transport), never silently.

Timeouts: every request has a deadline (default 30 s). A server that is
down, slow, or speaks garbage raises an honest error
(``McpConnectionError`` / ``McpTimeoutError`` / ``McpProtocolError``) —
never a fake result. Arguments and raw tool output are never logged here.
"""
from __future__ import annotations

import itertools
import json
import queue
import subprocess
import threading

import httpx

MCP_PROTOCOL_VERSION = "2025-03-26"
CLIENT_INFO = {"name": "cios", "version": "1.0.0"}


class McpError(Exception):
    """Base class for MCP transport/protocol errors."""


class McpConnectionError(McpError):
    """The server could not be reached, or answered with an HTTP error."""


class McpTimeoutError(McpError):
    """The server did not answer within the timeout."""


class McpProtocolError(McpError):
    """The server answered, but not with valid MCP JSON-RPC."""


class McpToolError(McpError):
    """The server ran the tool and reported an error (``isError: true``)."""


def _parse_sse_body(text: str) -> list[dict]:
    """Extract JSON payloads from ``text/event-stream`` data lines."""
    payloads: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if not data or data == "[DONE]":
            continue
        try:
            payloads.append(json.loads(data))
        except json.JSONDecodeError:
            continue
    return payloads


class JsonRpcTransport:
    """One JSON-RPC 2.0 session over a concrete transport."""

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout
        self._ids = itertools.count(1)

    def _next_id(self) -> int:
        return next(self._ids)

    def request(self, method: str, params: dict | None = None) -> dict:
        """Send a request and return its ``result`` (raises on error)."""
        raise NotImplementedError

    def notify(self, method: str, params: dict | None = None) -> None:
        """Fire-and-forget notification (no id, no response expected)."""
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    @staticmethod
    def _unwrap(message: dict, request_id: int) -> dict:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise McpProtocolError(f"Not a JSON-RPC 2.0 message: {message!r:.200}")
        if "error" in message:
            err = message["error"]
            raise McpProtocolError(
                f"MCP server error {err.get('code')}: {err.get('message')}")
        if "result" not in message:
            raise McpProtocolError(f"JSON-RPC message has neither result nor error: {message!r:.200}")
        return message["result"]


class StreamableHttpTransport(JsonRpcTransport):
    """Streamable HTTP transport (MCP 2025-03-26)."""

    def __init__(self, url: str, timeout: float = 30.0, headers: dict | None = None):
        super().__init__(timeout=timeout)
        self.url = url
        self._session_id: str | None = None
        # trust_env=False: MCP connections are direct by design — the egress
        # allowlist governs where they may go, and no proxy may intercept
        # them. (Also avoids httpx choking on this host's no_proxy list.)
        self._client = httpx.Client(timeout=timeout, headers=headers or {}, trust_env=False)

    def _post(self, payload: dict) -> dict | None:
        headers = {"Accept": "application/json, text/event-stream"}
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        try:
            resp = self._client.post(self.url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise McpTimeoutError(f"MCP server timed out after {self.timeout}s: {self.url}") from exc
        except httpx.HTTPError as exc:
            raise McpConnectionError(f"Cannot reach MCP server at {self.url}: {exc}") from exc
        if resp.headers.get("Mcp-Session-Id"):
            self._session_id = resp.headers["Mcp-Session-Id"]
        if resp.status_code in (202, 204) or not resp.content:
            return None  # notification accepted, or empty acknowledgement
        if resp.status_code >= 400:
            raise McpConnectionError(
                f"MCP server at {self.url} returned HTTP {resp.status_code}")
        content_type = resp.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            payloads = _parse_sse_body(resp.text)
            if not payloads:
                raise McpProtocolError(f"MCP server at {self.url} returned an empty SSE stream")
            return payloads[0]
        try:
            return resp.json()
        except ValueError as exc:
            raise McpProtocolError(
                f"MCP server at {self.url} returned non-JSON output") from exc

    def request(self, method: str, params: dict | None = None) -> dict:
        request_id = self._next_id()
        message = self._post({"jsonrpc": "2.0", "id": request_id, "method": method,
                              "params": params or {}})
        if message is None:
            raise McpProtocolError(f"MCP server at {self.url} gave no response to {method}")
        return self._unwrap(message, request_id)

    def notify(self, method: str, params: dict | None = None) -> None:
        # Notifications get no response; a transport failure here must not
        # break the session, so failures are swallowed deliberately.
        try:
            self._post({"jsonrpc": "2.0", "method": method, "params": params or {}})
        except McpError:
            pass

    def close(self) -> None:
        self._client.close()


class StdioTransport(JsonRpcTransport):
    """stdio transport: NDJSON JSON-RPC over a child process's stdio."""

    def __init__(self, command: list[str], timeout: float = 30.0, env: dict | None = None):
        super().__init__(timeout=timeout)
        if not command or not all(isinstance(c, str) and c for c in command):
            raise ValueError("stdio MCP server needs a non-empty argv list")
        self.command = list(command)
        try:
            self._proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, bufsize=1, shell=False, env=env)
        except (OSError, ValueError) as exc:
            raise McpConnectionError(
                f"Cannot start MCP server process {self.command[0]!r}: {exc}") from exc
        self._lines: queue.Queue[str] = queue.Queue()
        self._stderr_lines: queue.Queue[str] = queue.Queue()
        self._reader = threading.Thread(target=self._drain, args=(self._proc.stdout, self._lines),
                                        daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(
            target=self._drain, args=(self._proc.stderr, self._stderr_lines), daemon=True)
        self._stderr_reader.start()

    @staticmethod
    def _drain(stream, out: queue.Queue[str]) -> None:
        try:
            for line in stream:
                out.put(line)
        except (OSError, ValueError):  # drain thread ends when the stream closes
            pass

    def _read_message(self) -> dict:
        try:
            line = self._lines.get(timeout=self.timeout)
        except queue.Empty as exc:
            if self._proc.poll() is not None:
                raise McpConnectionError(
                    f"MCP server process exited (code {self._proc.returncode}) "
                    f"without answering") from exc
            raise McpTimeoutError(
                f"MCP server process did not answer within {self.timeout}s") from exc
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            raise McpProtocolError(f"MCP server sent non-JSON on stdout: {line[:200]!r}") from exc
        if not isinstance(message, dict):
            raise McpProtocolError(f"MCP server sent a non-object message: {line[:200]!r}")
        return message

    def request(self, method: str, params: dict | None = None) -> dict:
        if self._proc.poll() is not None:
            raise McpConnectionError(
                f"MCP server process exited (code {self._proc.returncode})")
        request_id = self._next_id()
        payload = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method,
                              "params": params or {}})
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write(payload + "\n")
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise McpConnectionError(f"Cannot write to MCP server process: {exc}") from exc
        # Skip notifications (messages with no id) until our response arrives.
        while True:
            message = self._read_message()
            if message.get("id") == request_id:
                return self._unwrap(message, request_id)
            # A notification or a response to another id: ignore and keep waiting.

    def notify(self, method: str, params: dict | None = None) -> None:
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write(json.dumps(
                {"jsonrpc": "2.0", "method": method, "params": params or {}}) + "\n")
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError, AssertionError):
            pass

    def close(self) -> None:
        try:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
        except (OSError, ValueError):  # teardown is best-effort
            pass


def build_transport(record: dict, timeout: float = 30.0, headers: dict | None = None) -> JsonRpcTransport:
    """Build the transport for a persisted registry record. ``headers``
    (e.g. a per-user ``Authorization`` credential) are passed through
    to the HTTP transport only; stdio ignores them."""
    transport = record.get("transport", "http")
    if transport == "http":
        url = record.get("url")
        if not url:
            raise ValueError("MCP server record has no URL")
        return StreamableHttpTransport(url, timeout=timeout, headers=headers)
    if transport == "stdio":
        command = record.get("command") or []
        args = record.get("args") or []
        return StdioTransport([*command, *args], timeout=timeout)
    raise ValueError(
        f"Unsupported MCP transport {transport!r} — supported: 'http' (Streamable HTTP), 'stdio'")
