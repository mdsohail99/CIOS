"""Inbound Streamable HTTP MCP endpoint (``POST/DELETE /mcp``).

Mounted directly on the CIOS FastAPI app so external harnesses can control
both dev/web instances (``127.0.0.1:8000``) and packaged desktop `.exe`
instances using ``X-CIOS-Install-Token`` or a Bearer JWT.
"""
from __future__ import annotations

import json
import threading
import uuid
from collections import OrderedDict
from typing import Any

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..core.database import get_db
from ..core.security import get_current_user
from ..mcp.server import handle_jsonrpc_message

router = APIRouter(tags=["MCP"])

_MAX_SESSIONS = 256
_MAX_SESSIONS_PER_USER = 16
_MAX_MCP_BODY_BYTES = 1_048_576
_MAX_MCP_BATCH_SIZE = 20
_SESSIONS_LOCK = threading.Lock()
_ACTIVE_SESSIONS: OrderedDict[str, str] = OrderedDict()


def _register_session(user_id: str) -> str:
    session_id = uuid.uuid4().hex
    with _SESSIONS_LOCK:
        user_sids = [sid for sid, owner in _ACTIVE_SESSIONS.items() if owner == user_id]
        while len(user_sids) >= _MAX_SESSIONS_PER_USER:
            oldest_uid_sid = user_sids.pop(0)
            _ACTIVE_SESSIONS.pop(oldest_uid_sid, None)
        _ACTIVE_SESSIONS[session_id] = user_id
        while len(_ACTIVE_SESSIONS) > _MAX_SESSIONS:
            _ACTIVE_SESSIONS.popitem(last=False)
    return session_id


def _session_owned_by(session_id: str, user_id: str) -> bool:
    with _SESSIONS_LOCK:
        return _ACTIVE_SESSIONS.get(session_id) == user_id


def _delete_session_if_owned(session_id: str, user_id: str) -> bool:
    with _SESSIONS_LOCK:
        if _ACTIVE_SESSIONS.get(session_id) != user_id:
            return False
        _ACTIVE_SESSIONS.pop(session_id, None)
        return True


def _is_json_content_type(request: Request) -> bool:
    ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    return ctype in ("application/json", "application/json-rpc")


@router.post("/mcp")
async def mcp_endpoint(
    request: Request,
    response: Response,
    mcp_session_id: str | None = Header(default=None, alias="Mcp-Session-Id"),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Handle MCP JSON-RPC 2.0 requests and notifications over Streamable HTTP."""
    if not _is_json_content_type(request):
        return JSONResponse(status_code=415, content={"detail": "Content-Type must be application/json"})

    if mcp_session_id and not _session_owned_by(mcp_session_id, str(user.id)):
        return JSONResponse(
            status_code=404,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "Unknown or unauthorized MCP session"}},
        )

    raw_body = await request.body()
    if len(raw_body) > _MAX_MCP_BODY_BYTES:
        return JSONResponse(
            status_code=413,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Request body too large"}},
        )

    try:
        payload: Any = json.loads(raw_body)
    except Exception:  # noqa: BLE001 — malformed JSON returns JSON-RPC parse error
        return JSONResponse(
            status_code=400,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
        )

    caller_role = str(getattr(request.state, "role", getattr(user, "role", "user")) or "user")

    if isinstance(payload, list):
        if not payload or len(payload) > _MAX_MCP_BATCH_SIZE:
            return JSONResponse(
                status_code=400,
                content={"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request batch size"}},
            )
        replies: list[dict[str, Any]] = []
        created_session: str | None = None
        for item in payload:
            reply, is_init = await run_in_threadpool(
                handle_jsonrpc_message, item, db=db, user=user, role=caller_role
            )
            if is_init and created_session is None:
                created_session = _register_session(str(user.id))
            if reply is not None:
                replies.append(reply)
        headers: dict[str, str] = {}
        active_sid = created_session or mcp_session_id
        if active_sid:
            headers["Mcp-Session-Id"] = active_sid
        if not replies:
            return Response(status_code=202, headers=headers)
        return JSONResponse(status_code=200, content=replies, headers=headers)

    reply, is_init = await run_in_threadpool(
        handle_jsonrpc_message, payload, db=db, user=user, role=caller_role
    )
    headers = {}
    if is_init:
        headers["Mcp-Session-Id"] = _register_session(str(user.id))
    elif mcp_session_id:
        headers["Mcp-Session-Id"] = mcp_session_id

    if reply is None:
        return Response(status_code=202, headers=headers)
    return JSONResponse(status_code=200, content=reply, headers=headers)


@router.get("/mcp")
def mcp_get_not_supported(_user=Depends(get_current_user)):
    """Per MCP Streamable HTTP spec, return 405 when no GET SSE stream is offered."""
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@router.delete("/mcp")
def mcp_close_session(
    mcp_session_id: str | None = Header(default=None, alias="Mcp-Session-Id"),
    _user=Depends(get_current_user),
):
    """Terminate an active MCP HTTP session owned by the authenticated user."""
    if mcp_session_id and not _delete_session_if_owned(mcp_session_id, str(_user.id)):
        return JSONResponse(status_code=404, content={"detail": "Session not found"})
    return Response(status_code=204)
