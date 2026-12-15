"""Agent chat + live browser router (spec §19–20).

POST /api/v1/agent/chat runs the real agent (services/agent-worker):
deterministic intent routing → real core-API tools (live job search,
tailoring, CRM, browser worker). Every step is persisted as an
AgentLog on the AgentRun and the run is audit-logged. Tool outputs are
untrusted data, never instructions.

Browser sessions (spec §20): GET /api/v1/agent/browser polls the live
session (status, URL/job, latest screenshot, step log). Pause /
take-over / hand-back are real state transitions on the session,
audit-logged. The agent fills the form and stops before Submit; only
the user pressing Submit (POST /api/v1/applications/{id}/submit)
submits. The agent never calls the submit endpoint.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
import threading
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from ...core.apply import assert_agent_can_submit, record_browser_outcome, submit_application
from ...core.audit import write_audit
from ...core.config import settings
from ...core.database import SessionLocal, get_db
from ...core.observability import get_logger
from ...core.plugins import (
    ManifestError,
    PluginPermissionError,
    get_registry,
    require_permission,
    require_plugin_enabled,
)
from ...core.profiles import get_active_master_resume, get_active_profile
from ...core.security import (
    _LOOPBACK_HOSTS,
    ACCESS_COOKIE,
    _is_loopback_host_header,
    _is_tailnet_proxied,
    decode_token,
    get_current_user,
    get_local_install_user,
)
from ...core.security_headers import _origin_allowed
from ...core.storage import browser_upload_key, get_artifact_storage
from ...core.upload_scan import validate_upload
from ...models.models import (
    AgentLog,
    AgentPlaybook,
    AgentRun,
    Application,
    Profile,
    QaMemory,
    Resume,
    User,
)
from ...schemas import (
    AgentChatResponse,
    AgentContextOut,
    AgentInputRequestAnswerIn,
    AgentInputRequestAnswerOut,
    AgentInputRequestOut,
    AgentPlaybookOut,
    AgentRunOut,
    AgentRunStepOut,
    AgentThreadDetailOut,
    AgentThreadListOut,
    AgentThreadMessageOut,
    AgentThreadOut,
    BrowserSessionOut,
    BrowserStepOut,
    BrowserTabOut,
    BrowserTabsOut,
    QaMemoryIn,
    QaMemoryOut,
    QaMemoryUpdateIn,
)
from . import browser_store
from .runner import (
    _scrub_secret_text,
    _scrub_value,
    continue_browser_fill,
    run_agent_chat,
    sanitise_browser_error,
    sanitise_step_detail,
)
from .service_loader import load_browser_worker
from .services import input_requests as input_req_svc
from .services import threads as thread_svc
from .services.browser_worker import BrowserFrame, get_browser_worker

log = get_logger(__name__)
router = APIRouter(tags=["Agent"])
_AGENT_ENABLED = [Depends(require_plugin_enabled("agent"))]

# run_id -> {(loop, send)}: open viewport streams that want an immediate
# session push when control changes, so the user never has to wait for
# the next screencast frame (or a poll) to see Take Over land.
_streams: dict[str, set[tuple[Any, Any]]] = {}
_streams_lock = threading.Lock()


def _register_stream(run_id: str, loop, send) -> None:
    with _streams_lock:
        _streams.setdefault(run_id, set()).add((loop, send))


def _unregister_stream(run_id: str, loop, send) -> None:
    with _streams_lock:
        targets = _streams.get(run_id)
        if targets is None:
            return
        targets.discard((loop, send))
        if not targets:
            _streams.pop(run_id, None)


async def _deliver(send, payload: dict[str, Any]) -> None:
    # Best effort: a stream that died mid-broadcast must not break the
    # HTTP transition that triggered it.
    with contextlib.suppress(Exception):
        await send(payload)


def _push(send, payload: dict[str, Any]) -> None:
    with contextlib.suppress(RuntimeError):
        asyncio.ensure_future(_deliver(send, payload))


def broadcast_session(run_id: str, session_out: Any) -> None:
    """Push ``{"type": "session"}`` to every open stream for ``run_id``."""
    payload = {"type": "session", "session": session_out.model_dump(mode="json")}
    with _streams_lock:
        targets = list(_streams.get(run_id, ()))
    for loop, send in targets:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_push, send, payload)


_WS_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WS_MAX_FIELD_LEN = 200


class WorkspaceContextIn(BaseModel):
    """Bounded, untrusted UI workspace view attached to a chat turn (Phase 6.1)."""

    model_config = ConfigDict(extra="ignore")

    route: str | None = Field(default=None, max_length=_WS_MAX_FIELD_LEN)
    section: str | None = Field(default=None, max_length=_WS_MAX_FIELD_LEN)
    jobId: str | None = Field(default=None, max_length=_WS_MAX_FIELD_LEN)
    jobTitle: str | None = Field(default=None, max_length=_WS_MAX_FIELD_LEN)
    company: str | None = Field(default=None, max_length=_WS_MAX_FIELD_LEN)
    applicationId: str | None = Field(default=None, max_length=_WS_MAX_FIELD_LEN)
    resumeId: str | None = Field(default=None, max_length=_WS_MAX_FIELD_LEN)

    @field_validator(
        "route",
        "section",
        "jobId",
        "jobTitle",
        "company",
        "applicationId",
        "resumeId",
        mode="before",
    )
    @classmethod
    def _clamp_field(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        cleaned = re.sub(r"\s+", " ", _WS_CONTROL_RE.sub(" ", value)).strip()
        if not cleaned:
            return None
        return cleaned[:_WS_MAX_FIELD_LEN].strip() or None


class AgentChatIn(BaseModel):
    # min_length=1: an empty message must not reach the tool layer. The
    # recruiter_review guard authorises its write on the message text, so
    # an empty prompt would authorise nothing and let the model write.
    message: str = Field(min_length=1)
    runId: str | None = None
    traceId: str | None = None
    threadId: str | None = None
    workspaceContext: WorkspaceContextIn | None = None


class AgentThreadCreateIn(BaseModel):
    title: str | None = Field(default=None, max_length=200)


def _session_out(session) -> BrowserSessionOut:
    snap = session.to_dict()
    run_id = snap["runId"]
    return BrowserSessionOut(
        runId=run_id, userId=snap["userId"], jobId=snap["jobId"],
        jobTitle=snap["jobTitle"], applicationId=snap["applicationId"],
        status=snap["status"], control=snap["control"], paused=snap["paused"],
        currentUrl=snap["currentUrl"], live=snap["live"],
        # liveError is user-facing panel text: plain words only, never
        # the raw Playwright launch error (paths / box-drawing stack
        # text). The full error stays in the session's step log.
        liveError=(sanitise_browser_error(snap["liveError"]) if snap["liveError"] else None),
        dryRun=snap["dryRun"],
        steps=[BrowserStepOut(seq=s["seq"], at=s["at"], action=s["action"], url=s["url"],
                              # Serving boundary: step details are
                              # user-facing (panel + full-screen view
                              # render them verbatim), so redact here
                              # even though the worker wrote the raw
                              # error / run_id / screenshot_id into the
                              # in-memory session. The raw detail stays
                              # on the session object for debugging;
                              # only what leaves the API is clean.
                              detail=sanitise_step_detail(s["detail"]),
                              screenshotId=s["screenshotId"])
               for s in snap["steps"]],
        latestScreenshotId=snap["latestScreenshotId"],
        latestScreenshot=snap["latestScreenshot"],
        screenshotCount=snap["screenshotCount"],
        canGoBack=bool(snap.get("canGoBack", getattr(session, "can_go_back", False))),
        canGoForward=bool(snap.get("canGoForward", getattr(session, "can_go_forward", False))),
        viewportWidth=int(
            snap["viewportWidth"]
            if snap.get("viewportWidth") is not None
            else (getattr(session, "viewport_width", 1280) or 1280)
        ),
        viewportHeight=int(
            snap["viewportHeight"]
            if snap.get("viewportHeight") is not None
            else (getattr(session, "viewport_height", 800) or 800)
        ),
        wsPath=f"/api/v1/agent/browser/{run_id}/stream",
    )


def _sync_session_store(session) -> None:
    browser_store.sync_control_state(
        session.run_id,
        paused=bool(getattr(session, "paused", False)),
        takeover=(getattr(session, "control", "agent") == "user"),
        ws_path=f"/api/v1/agent/browser/{session.run_id}/stream",
        viewport_width=int(getattr(session, "viewport_width", 1280) or 1280),
        viewport_height=int(getattr(session, "viewport_height", 800) or 800),
        can_go_back=bool(getattr(session, "can_go_back", False)),
        can_go_forward=bool(getattr(session, "can_go_forward", False)),
    )


def _get_session(run_id: uuid.UUID, user):
    session = browser_store.get(str(run_id))
    if not session or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Browser session not found")
    return session


_CONTROL_AFTER = {"pause": "paused", "resume": "agent",
                  "take-over": "user", "hand-back": "agent"}


def _transition(run_id: uuid.UUID, action: str, db: Session, user):
    """Pause / resume / take-over / hand-back with audit logging.

    The StateStore control flag is written *before* the worker method so a
    browser thread already inside a fill aborts on its next step (mid-action
    freeze), then restored when the transition is rejected (409).
    """
    session = _get_session(run_id, user)
    method = {"pause": session.pause, "resume": session.resume,
              "take-over": session.take_over, "hand-back": session.hand_back}[action]
    previous = browser_store.control_of(session)
    browser_store.set_control(session.run_id, _CONTROL_AFTER[action])
    try:
        method()
    except RuntimeError as exc:
        # A live browser thread can see our flag first and land in the target
        # state before this call reaches it; that is success, not a 409.
        if (previous == _CONTROL_AFTER[action]
                or browser_store.control_of(session) != _CONTROL_AFTER[action]):
            browser_store.set_control(session.run_id, previous)
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    _sync_session_store(session)
    # Store flag mirrors the session after the transition (pause while the
    # user has control stays "user": user control wins).
    browser_store.set_control(session.run_id, browser_store.control_of(session))
    if (
        action in ("hand-back", "resume")
        and getattr(session, "live", False)
        and getattr(session, "control", "agent") == "agent"
        and not getattr(session, "paused", False)
        and getattr(session, "status", None)
        not in ("waiting-for-user", "ready-to-submit", "failed", "completed")
    ):
        broadcast_session(session.run_id, _session_out(session))
        session._resumed = True
        continue_browser_fill(db, user, session)
        _sync_session_store(session)
    write_audit(db, actor=f"user:{user.id}", action=f"browser.{action}",
                entity_type="browser_session", entity_id=session.run_id, user_id=user.id,
                details={"status": session.status, "control": session.control,
                         "job_id": session.job_id, "url": session.current_url})
    db.commit()
    out = _session_out(session)
    broadcast_session(session.run_id, out)
    return out


@router.post("/api/v1/agent/chat", response_model=AgentChatResponse, dependencies=_AGENT_ENABLED)
def agent_chat(body: AgentChatIn, db: Session = Depends(get_db), user=Depends(get_current_user),
               _perm=Depends(require_permission("agent", "agent.chat"))):
    ws_ctx = body.workspaceContext.model_dump(exclude_none=True) if body.workspaceContext else None
    try:
        result = run_agent_chat(
            db, user, body.message,
            run_id=body.runId, trace_id=body.traceId, thread_id=body.threadId,
            workspace_context=ws_ctx or None,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — never leak raw SQL/internal tracebacks to chat UI
        with contextlib.suppress(Exception):
            db.rollback()
        log.warning(
            "agent.chat.failed",
            error=type(exc).__name__,
            detail=_scrub_secret_text(str(exc))[:300],
        )
        raise HTTPException(
            status_code=503,
            detail=_scrub_secret_text(sanitise_step_detail(str(exc)))
            or "The assistant could not complete that request — please try again.",
        ) from None
    ctx_raw = result.get("context")
    ctx_out = AgentContextOut(**ctx_raw) if isinstance(ctx_raw, dict) else None
    # traceId is internal only (runner/DB/logs) — the UI gets runId.
    return AgentChatResponse(runId=result["run_id"],
                             threadId=result.get("thread_id"),
                             reply=result["reply"], cards=result.get("cards") or [],
                             actionsTaken=result.get("actions_taken") or [],
                             browserRunId=result.get("browser_run_id"),
                             context=ctx_out)


@router.get("/api/v1/agent/threads", response_model=AgentThreadListOut, dependencies=_AGENT_ENABLED)
def list_agent_threads(db: Session = Depends(get_db), user=Depends(get_current_user),
                       _perm=Depends(require_permission("agent", "agent.chat"))):
    active = thread_svc.get_or_create_active_thread(db, user.id, channel="web")
    db.commit()
    rows = thread_svc.list_threads(db, user.id)
    return AgentThreadListOut(
        activeThreadId=active.id,
        threads=[AgentThreadOut(**row) for row in rows],
    )


@router.post("/api/v1/agent/threads", response_model=AgentThreadDetailOut, dependencies=_AGENT_ENABLED)
def create_agent_thread(body: AgentThreadCreateIn | None = None, db: Session = Depends(get_db),
                        user=Depends(get_current_user),
                        _perm=Depends(require_permission("agent", "agent.chat"))):
    title = (body.title if body and body.title else thread_svc.DEFAULT_THREAD_TITLE)
    thread = thread_svc.create_thread(db, user.id, title=title, channel="web", activate=True)
    db.commit()
    return AgentThreadDetailOut(
        thread=AgentThreadOut(**thread_svc.serialize_thread(db, thread)),
        messages=[],
        context=AgentContextOut(**thread_svc.get_context_stats(db, thread)),
    )


@router.get("/api/v1/agent/threads/{thread_id}", response_model=AgentThreadDetailOut, dependencies=_AGENT_ENABLED)
def get_agent_thread_detail(thread_id: str, db: Session = Depends(get_db),
                            user=Depends(get_current_user),
                            _perm=Depends(require_permission("agent", "agent.chat"))):
    thread = thread_svc.get_thread(db, user.id, thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="Conversation thread not found")
    msgs = [AgentThreadMessageOut(**thread_svc.serialize_message(m)) for m in thread_svc.list_thread_messages(db, thread.id)]
    return AgentThreadDetailOut(
        thread=AgentThreadOut(**thread_svc.serialize_thread(db, thread)),
        messages=msgs,
        context=AgentContextOut(**thread_svc.get_context_stats(db, thread)),
    )


@router.post("/api/v1/agent/threads/{thread_id}/activate", response_model=AgentThreadDetailOut, dependencies=_AGENT_ENABLED)
def activate_agent_thread(thread_id: str, db: Session = Depends(get_db),
                          user=Depends(get_current_user),
                          _perm=Depends(require_permission("agent", "agent.chat"))):
    thread = thread_svc.activate_thread(db, user.id, thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="Conversation thread not found")
    db.commit()
    msgs = [AgentThreadMessageOut(**thread_svc.serialize_message(m)) for m in thread_svc.list_thread_messages(db, thread.id)]
    return AgentThreadDetailOut(
        thread=AgentThreadOut(**thread_svc.serialize_thread(db, thread)),
        messages=msgs,
        context=AgentContextOut(**thread_svc.get_context_stats(db, thread)),
    )


@router.post("/api/v1/agent/threads/{thread_id}/clear", response_model=AgentThreadDetailOut, dependencies=_AGENT_ENABLED)
def clear_agent_thread(thread_id: str, db: Session = Depends(get_db),
                       user=Depends(get_current_user),
                       _perm=Depends(require_permission("agent", "agent.chat"))):
    thread = thread_svc.clear_thread(db, user.id, thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="Conversation thread not found")
    db.commit()
    return AgentThreadDetailOut(
        thread=AgentThreadOut(**thread_svc.serialize_thread(db, thread)),
        messages=[],
        context=AgentContextOut(**thread_svc.get_context_stats(db, thread)),
    )


@router.post("/api/v1/agent/threads/{thread_id}/compact", response_model=AgentThreadDetailOut, dependencies=_AGENT_ENABLED)
def compact_agent_thread(thread_id: str, db: Session = Depends(get_db),
                         user=Depends(get_current_user),
                         _perm=Depends(require_permission("agent", "agent.chat"))):
    thread = thread_svc.get_thread(db, user.id, thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="Conversation thread not found")
    ctx = thread_svc.compact_thread(db, user, thread, force=True)
    db.commit()
    msgs = [AgentThreadMessageOut(**thread_svc.serialize_message(m)) for m in thread_svc.list_thread_messages(db, thread.id)]
    return AgentThreadDetailOut(
        thread=AgentThreadOut(**thread_svc.serialize_thread(db, thread)),
        messages=msgs,
        context=AgentContextOut(**ctx),
    )


@router.delete("/api/v1/agent/threads/{thread_id}", response_model=AgentThreadListOut, dependencies=_AGENT_ENABLED)
def delete_agent_thread(thread_id: str, db: Session = Depends(get_db),
                        user=Depends(get_current_user),
                        _perm=Depends(require_permission("agent", "agent.chat"))):
    deleted = thread_svc.delete_thread(db, user.id, thread_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation thread not found")
    active = thread_svc.get_or_create_active_thread(db, user.id, channel="web")
    db.commit()
    rows = thread_svc.list_threads(db, user.id)
    return AgentThreadListOut(
        activeThreadId=active.id,
        threads=[AgentThreadOut(**row) for row in rows],
    )


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    # Nginx and friends must not buffer a stream: buffering turns live
    # tokens into one lump at the end, which is what this endpoint exists
    # to avoid.
    "X-Accel-Buffering": "no",
}


def _sse_frame(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, default=str)}\n\n"


def _stream_db_session() -> Session:
    """Session seam for the streaming worker (tests swap in their engine)."""
    return SessionLocal()


@router.post("/api/v1/agent/chat/stream", dependencies=_AGENT_ENABLED)
def agent_chat_stream(body: AgentChatIn, user=Depends(get_current_user),
                      _perm=Depends(require_permission("agent", "agent.chat"))):
    """The same chat turn as POST /agent/chat, streamed as Server-Sent Events.

    Frames: ``started`` ({"runId"}), ``token`` ({"text"}), ``step``
    ({"step","tool","status"}), ``card`` ({"card"}), ``done``
    ({"runId","status","intent","browserRunId"}) and ``error``
    ({"code","message"}). ``traceId`` stays internal, as on the
    non-streaming route.

    ``started`` is emitted before the turn runs: the turn itself is
    buffered, so without it a client sees no bytes for its whole duration
    and may retry a turn that is already running.

    The turn runs in a worker thread with its OWN session: the request's
    ``db`` is closed as soon as the response starts, so using it inside
    the generator would be a use-after-close. Every frame is scrubbed
    before it leaves — the same ``_scrub_secret_text`` the non-streaming
    route uses, so a key can never appear in a chunk.
    """
    message = body.message
    # Allocated here, not in the worker, so the handshake frame can carry the
    # real id instead of advertising a null one.
    run_id = body.runId or str(uuid.uuid4())
    trace_id = body.traceId
    thread_id = body.threadId
    ws_ctx = (body.workspaceContext.model_dump(exclude_none=True) if body.workspaceContext else None) or None
    user_id = user.id

    def _frames():
        import queue

        out: queue.Queue = queue.Queue()
        done = object()
        cancel_event = threading.Event()
        streamed_steps = False
        streamed_cards = False
        streamed_tokens = False

        # Handshake frame, emitted BEFORE the turn runs. One frame here makes
        # client fallback safe: the client only retries when the stream never
        # opened. Live tool_start, tool_result, step, card, and token frames arrive
        # as each iteration runs rather than waiting for the entire turn.
        yield _sse_frame("started", {"runId": run_id})

        def _live_emit(event_name: str, payload: dict[str, Any]) -> None:
            nonlocal streamed_steps, streamed_cards, streamed_tokens
            if cancel_event.is_set():
                return
            if event_name == "step":
                streamed_steps = True
            elif event_name == "card":
                streamed_cards = True
            elif event_name in ("token", "delta"):
                streamed_tokens = True
            out.put((event_name, _scrub_value(payload)))

        def _worker() -> None:
            db = _stream_db_session()
            try:
                from ...models.models import User

                worker_user = db.query(User).filter(User.id == user_id).first()
                if worker_user is None:
                    out.put(("error", {"code": "user_not_found",
                                       "message": "Your session is no longer valid — sign in again."}))
                    return
                result = run_agent_chat(
                    db, worker_user, message,
                    run_id=run_id, trace_id=trace_id,
                    thread_id=thread_id,
                    workspace_context=ws_ctx,
                    on_event=_live_emit,
                    cancel_check=cancel_event.is_set,
                    stream_tokens=True,
                )
                if not streamed_steps:
                    for step in result.get("steps") or []:
                        out.put(("step", {"step": step.get("step"),
                                          "tool": step.get("tool_name"),
                                          "status": step.get("status")}))
                if not streamed_cards:
                    for card in result.get("cards") or []:
                        out.put(("card", _scrub_value({"card": card})))
                final_reply_streamed = (
                    bool(result["streamed_tokens"])
                    if "streamed_tokens" in result
                    else streamed_tokens
                )
                if not final_reply_streamed:
                    reply = _scrub_secret_text(str(result.get("reply") or ""))
                    if streamed_tokens and reply:
                        out.put(("token", {"text": "\n\n"}))
                    for chunk in re.findall(r"\S+\s*", reply):
                        if chunk:
                            out.put(("token", {"text": chunk}))
                tools_used = [
                    str(s.get("tool_name"))
                    for s in (result.get("steps") or [])
                    if s.get("tool_name") and s.get("status") == "succeeded"
                ]
                out.put(("done", {"runId": result.get("run_id"),
                                  "threadId": result.get("thread_id"),
                                  "status": result.get("status"),
                                  "intent": result.get("intent"),
                                  "llmStatus": result.get("llm_status"),
                                  "actionsTaken": result.get("actions_taken") or [],
                                  "toolsUsed": tools_used,
                                  "context": result.get("context"),
                                  "browserRunId": result.get("browser_run_id")}))
            except HTTPException as exc:
                out.put(("error", {"code": str(exc.status_code),
                                   "message": _scrub_secret_text(str(exc.detail))}))
            except Exception as exc:  # noqa: BLE001 — the stream must end with a frame
                with contextlib.suppress(Exception):
                    db.rollback()
                log.warning(
                    "agent.chat_stream.failed",
                    run_id=run_id,
                    error=type(exc).__name__,
                    detail=_scrub_secret_text(str(exc))[:300],
                )
                out.put(("error", {"code": "agent_failed",
                                   "message": _scrub_secret_text(
                                       sanitise_step_detail(str(exc)))}))
            finally:
                db.close()
                out.put((done, None))

        threading.Thread(target=_worker, daemon=True, name="cios-chat-stream").start()
        try:
            while True:
                try:
                    event, payload = out.get(timeout=10.0)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
                if event is done:
                    return
                yield _sse_frame(str(event), payload)
        finally:
            cancel_event.set()

    return StreamingResponse(_frames(), media_type="text/event-stream",
                             headers=_SSE_HEADERS)


@router.get("/api/v1/agent/browser", dependencies=_AGENT_ENABLED)
def get_latest_browser(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Latest browser session, or an empty state when there is none.

    No session is the normal idle state, not an error: answer 200 with
    ``{"session": null}`` so the panel can fetch once and stop polling
    instead of logging a 404 every 2s. A specific unknown run id
    (GET /api/v1/agent/browser/{run_id}) is still a genuine 404.
    """
    session = browser_store.latest_for_user(user.id)
    if not session:
        # Sessions are in-memory (docs/agent/tools.md): a server restart
        # drops them. There is no stale session to return — the panel
        # must show "No browser session is running".
        return {"session": None}
    return _session_out(session)


@router.get("/api/v1/agent/browser/{run_id}", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def get_browser(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    return _session_out(_get_session(run_id, user))


@router.post("/api/v1/agent/browser/{run_id}/pause", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def pause_browser(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                  _perm=Depends(require_permission("agent", "agent.browser"))):
    return _transition(run_id, "pause", db, user)


@router.post("/api/v1/agent/browser/{run_id}/resume", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def resume_browser(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                   _perm=Depends(require_permission("agent", "agent.browser"))):
    return _transition(run_id, "resume", db, user)


@router.post("/api/v1/agent/browser/{run_id}/take-over", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def take_over_browser(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                      _perm=Depends(require_permission("agent", "agent.browser"))):
    return _transition(run_id, "take-over", db, user)


@router.post("/api/v1/agent/browser/{run_id}/hand-back", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def hand_back_browser(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                      _perm=Depends(require_permission("agent", "agent.browser"))):
    return _transition(run_id, "hand-back", db, user)


class BrowserDriveIn(BaseModel):
    url: str | None = None
    selector: str | None = None
    value: str | None = None
    resumeId: str | None = None


def _render_resume_text(content: dict) -> str:
    """Render stored resume JSON (``Resume.content``) as plain text for
    upload. Resumes are stored as JSON, never as files — the upload
    step needs a file, so the API materialises this text into a temp
    file owned by the browser session until it ends (Chromium reads it
    at submit time). Only the caller's own resume is ever rendered;
    the text is never logged or stored anywhere else."""
    if not isinstance(content, dict):
        return ""
    lines: list[str] = []
    for key in ("name", "title", "headline", "summary"):
        value = content.get(key)
        if isinstance(value, str) and value.strip():
            lines.append(value.strip())
    skills = content.get("skills")
    if isinstance(skills, list) and skills:
        lines.append("Skills: " + ", ".join(str(s) for s in skills if str(s).strip()))
    for section in ("experience", "employment", "education"):
        items = content.get(section)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                parts = [str(item.get(k)).strip() for k in
                         ("role", "title", "company", "organisation", "organization",
                          "institution", "period", "dates") if item.get(k)]
                lines.append(" - ".join(parts))
            elif item is not None and str(item).strip():
                lines.append(str(item).strip())
    known = {"name", "title", "headline", "summary", "skills",
             "experience", "employment", "education"}
    for key, value in content.items():
        if key in known:
            continue
        if isinstance(value, str) and value.strip():
            lines.append(f"{key}: {value.strip()}")
        elif isinstance(value, list) and value:
            lines.append(f"{key}: " + ", ".join(str(v) for v in value if str(v).strip()))
    return "\n".join(lines) + "\n"


def _materialise_resume(db: Session, user, resume_id: str | None, *, run_id: str) -> tuple[str, str, str, int]:
    """Materialise the user's stored resume as an artifact ``.txt`` file via
    :mod:`core.storage` for browser upload. Returns ``(artifact_key, local_path,
    resume_id, size_bytes)``. The caller must register ownership with
    ``browser_store.register_resume_file`` on success (Chromium reads the file
    at submit time) or delete the artifact immediately on failure."""
    if resume_id:
        resume = db.query(Resume).filter(Resume.id == resume_id,
                                         Resume.user_id == user.id).first()
    else:
        resume = get_active_master_resume(db, user.id)
    if not resume:
        raise HTTPException(status_code=404, detail="No resume to upload")
    text = _render_resume_text(resume.content or {})
    data = text.encode("utf-8")
    # Upload scan (core/upload_scan.py): the rendered text is generated
    # server-side from stored JSON, but a stored value could still carry
    # script/binary markers — never write an artifact that fails the scan.
    scan = validate_upload("resume.txt", data)
    if not scan.ok:
        raise HTTPException(status_code=422, detail=f"Resume failed upload scan: {scan.reason}")
    storage = get_artifact_storage()
    key = browser_upload_key(str(user.id), run_id, f"cios-resume-{uuid.uuid4().hex[:8]}.txt")
    storage.put(key, data, content_type="text/plain")
    return key, str(storage.local_path(key)), resume.id, len(data)


def _delete_artifact_quietly(key: str) -> None:
    try:
        get_artifact_storage().delete(key)
    except (OSError, ValueError, NotImplementedError):
        pass


def _drive(run_id: uuid.UUID, kind: str, body: BrowserDriveIn, db: Session, user):
    """User driving their own browser while they have taken it over.
    Values are never logged or stored."""
    session = _get_session(run_id, user)
    browser = load_browser_worker()
    resume_key: str | None = None
    resume_id: str | None = None
    resume_size: int | None = None
    try:
        if kind == "upload-resume":
            # The stored resume is JSON; materialise it through ArtifactStorage
            # for the worker's set_input_files step. On success the artifact is
            # handed to the session (Chromium reads it at submit time) and
            # deleted when the session ends. On failure it is deleted right away.
            resume_key, resume_path, resume_id, resume_size = _materialise_resume(
                db, user, body.resumeId, run_id=session.run_id
            )
            try:
                session.upload_resume_by_user(resume_path, selector=body.selector or None)
            except Exception:
                _delete_artifact_quietly(resume_key)
                resume_key = None
                raise
            browser_store.register_resume_file(session.run_id, resume_path, artifact_key=resume_key)
            resume_key = None  # owned by the session now
        elif kind == "navigate":
            if not body.url:
                raise HTTPException(status_code=422, detail="url is required")
            get_browser_worker().navigate_by_user(session, body.url)
        elif kind == "click":
            if not body.selector:
                raise HTTPException(status_code=422, detail="selector is required")
            session.click_by_user(body.selector)
        elif kind == "fill":
            if not body.selector:
                raise HTTPException(status_code=422, detail="selector is required")
            session.fill_by_user(body.selector, body.value or "")
            frozen = getattr(session, "_frozen_fields", None)
            if not isinstance(frozen, set):
                frozen = set()
                session._frozen_fields = frozen
            frozen.add(body.selector)
    except browser.BrowserPaused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except browser.BrowserUserControl as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except browser.BrowserNotLive as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        # No file input on the page / upload control cannot be driven.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    finally:
        # Safety net only: a key still held here was never handed to the
        # session — delete it so it cannot leak.
        if resume_key:
            _delete_artifact_quietly(resume_key)
    details: dict = {"url": session.current_url,
                     "selector": body.selector if kind != "navigate" else None}
    if kind == "upload-resume":
        # Resume id + byte size only — never resume contents or filename.
        details["resume_id"] = resume_id
        details["file_size_bytes"] = resume_size
    _sync_session_store(session)
    write_audit(db, actor=f"user:{user.id}", action=f"browser.user_{kind}",
                entity_type="browser_session", entity_id=session.run_id, user_id=user.id,
                details=details)
    db.commit()
    return _session_out(session)


def _toolbar_action(run_id: uuid.UUID, action: str, db: Session, user):
    session = _get_session(run_id, user)
    browser = load_browser_worker()
    worker = get_browser_worker()
    op = {
        "back": worker.go_back,
        "forward": worker.go_forward,
        "reload": worker.reload,
    }[action]
    try:
        op(session)
    except (
        browser.BrowserPaused,
        browser.BrowserUserControl,
        browser.BrowserNotLive,
        RuntimeError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _sync_session_store(session)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action=f"browser.user_{action}",
        entity_type="browser_session",
        entity_id=session.run_id,
        user_id=user.id,
        details={"url": session.current_url},
    )
    db.commit()
    return _session_out(session)


@router.post("/api/v1/agent/browser/{run_id}/back", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def back_browser(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                 _perm=Depends(require_permission("agent", "agent.browser"))):
    return _toolbar_action(run_id, "back", db, user)


@router.post("/api/v1/agent/browser/{run_id}/forward", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def forward_browser(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                    _perm=Depends(require_permission("agent", "agent.browser"))):
    return _toolbar_action(run_id, "forward", db, user)


@router.post("/api/v1/agent/browser/{run_id}/reload", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def reload_browser(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                   _perm=Depends(require_permission("agent", "agent.browser"))):
    return _toolbar_action(run_id, "reload", db, user)


def _tabs_out(run_id: str, raw_tabs: list[dict[str, Any]]) -> BrowserTabsOut:
    return BrowserTabsOut(
        runId=run_id,
        tabs=[
            BrowserTabOut(
                index=int(tab.get("index", idx)),
                title=str(tab.get("title") or ""),
                url=str(tab.get("url") or ""),
                active=bool(tab.get("active", False)),
            )
            for idx, tab in enumerate(raw_tabs)
        ],
    )


def _session_tabs(session: Any) -> list[dict[str, Any]]:
    return get_browser_worker().list_tabs(session)


@router.get(
    "/api/v1/agent/browser/{run_id}/tabs",
    response_model=BrowserTabsOut,
    dependencies=_AGENT_ENABLED,
)
def list_browser_tabs(
    run_id: uuid.UUID,
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.browser")),
):
    session = _get_session(run_id, user)
    return _tabs_out(session.run_id, _session_tabs(session))


@router.post(
    "/api/v1/agent/browser/{run_id}/tabs/{index}/activate",
    response_model=BrowserTabsOut,
    dependencies=_AGENT_ENABLED,
)
def activate_browser_tab(
    run_id: uuid.UUID,
    index: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.browser")),
):
    session = _get_session(run_id, user)
    try:
        tabs = get_browser_worker().switch_tab(session, index)
    except (IndexError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _sync_session_store(session)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="browser.tab_switch",
        entity_type="browser_session",
        entity_id=session.run_id,
        user_id=user.id,
        details={"tab_index": index, "url": session.current_url, "tab_count": len(tabs)},
    )
    db.commit()
    broadcast_session(session.run_id, _session_out(session))
    return _tabs_out(session.run_id, tabs)


@router.delete(
    "/api/v1/agent/browser/{run_id}/tabs/{index}",
    response_model=BrowserTabsOut,
    dependencies=_AGENT_ENABLED,
)
def close_browser_tab(
    run_id: uuid.UUID,
    index: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.browser")),
):
    session = _get_session(run_id, user)
    try:
        tabs = get_browser_worker().close_tab(session, index)
    except IndexError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _sync_session_store(session)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="browser.tab_close",
        entity_type="browser_session",
        entity_id=session.run_id,
        user_id=user.id,
        details={"tab_index": index, "url": session.current_url, "tab_count": len(tabs)},
    )
    db.commit()
    broadcast_session(session.run_id, _session_out(session))
    return _tabs_out(session.run_id, tabs)


@router.post("/api/v1/agent/browser/{run_id}/navigate", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def navigate_browser(run_id: uuid.UUID, body: BrowserDriveIn, db: Session = Depends(get_db),
                     user=Depends(get_current_user),
                     _perm=Depends(require_permission("agent", "agent.browser"))):
    return _drive(run_id, "navigate", body, db, user)


@router.post("/api/v1/agent/browser/{run_id}/click", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def click_browser(run_id: uuid.UUID, body: BrowserDriveIn, db: Session = Depends(get_db),
                  user=Depends(get_current_user),
                  _perm=Depends(require_permission("agent", "agent.browser"))):
    return _drive(run_id, "click", body, db, user)


@router.post("/api/v1/agent/browser/{run_id}/fill", response_model=BrowserSessionOut, dependencies=_AGENT_ENABLED)
def fill_browser(run_id: uuid.UUID, body: BrowserDriveIn, db: Session = Depends(get_db),
                 user=Depends(get_current_user),
                 _perm=Depends(require_permission("agent", "agent.browser"))):
    return _drive(run_id, "fill", body, db, user)


@router.post(
    "/api/v1/agent/browser/{run_id}/upload-resume",
    response_model=BrowserSessionOut,
    dependencies=_AGENT_ENABLED,
)
def upload_resume_browser(run_id: uuid.UUID, body: BrowserDriveIn, db: Session = Depends(get_db),
                          user=Depends(get_current_user),
                          _perm=Depends(require_permission("agent", "agent.browser"))):
    """Attach the user's stored resume to a file input on the job page.

    The user must have taken over the browser (same as navigate / click
    / fill). Body: optional ``resumeId`` (a master or tailored resume
    of theirs; defaults to the latest master) and optional ``selector``
    for the file input. The resume is materialised to a temp file for
    the upload; the file stays alive for the session (Chromium reads
    it at submit time, not at upload time) and is deleted when the
    session ends (POST .../close) or by the stale-file sweep — never
    right after the upload. Its contents are never logged. 404 when
    there is no resume; 409 when there is no live browser or no file
    input on the page. Never submits."""
    return _drive(run_id, "upload-resume", body, db, user)


@router.post("/api/v1/agent/browser/{run_id}/submit", dependencies=_AGENT_ENABLED)
def submit_browser(
    run_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.browser")),
):
    """Run verified browser submission on the live session's linked application.

    Enforces server-side rule checks BEFORE clicking Submit, runs real
    ``submission_verify.validated_submit()`` (never a DB-only status flip),
    and only calls ``submit_application(submitted_by="agent", ...)`` when
    the employer receipt has ``confirmed is True`` and ``verified is not False``.
    """
    from .services.browser_agent import (
        _load_submission_verify,
        _sanitize_receipt_payload,
        _store_confirmation_screenshot,
    )

    session = _get_session(run_id, user)
    app_id = getattr(session, "application_id", None)
    if not app_id:
        raise HTTPException(status_code=404, detail="No application linked to this browser session")
    app = (
        db.query(Application)
        .filter(Application.id == str(app_id), Application.user_id == str(user.id))
        .first()
    )
    if app is None:
        raise HTTPException(status_code=404, detail="Linked application not found")

    if app.status == "applied":
        return {
            "ok": True,
            "status": app.status,
            "appliedAt": app.applied_at.isoformat() if app.applied_at else None,
            "verification": app.submission_receipt_json,
            "applicationId": app.id,
        }
    if app.deleted_at is not None:
        raise HTTPException(
            status_code=409,
            detail="Application is in Trash — restore it before submitting",
        )
    if app.status == "submission-unknown":
        raise HTTPException(
            status_code=409,
            detail="Submission outcome is unconfirmed — manual check required before retrying",
        )
    if app.status not in ("ready-to-submit", "waiting-for-user"):
        raise HTTPException(
            status_code=409,
            detail="Application is not in a submittable ready-to-submit state",
        )
    if app.mode in ("auto", "hybrid"):
        if app.status != "ready-to-submit":
            raise HTTPException(
                status_code=409,
                detail="Application is not in a submittable Auto/Hybrid ready-to-submit state",
            )
        try:
            assert_agent_can_submit(db, user, app)
        except HTTPException as exc:
            raise HTTPException(status_code=409, detail=str(exc.detail or "Submission blocked")) from exc

    submission_verify = _load_submission_verify()
    raw_receipt = submission_verify.validated_submit(session)
    screenshot_bytes = (
        raw_receipt.pop("screenshot_bytes", None) if isinstance(raw_receipt, dict) else None
    )
    shot_key = _store_confirmation_screenshot(str(user.id), str(app.id), screenshot_bytes)
    clean_receipt = _sanitize_receipt_payload(raw_receipt)
    if isinstance(raw_receipt, dict) and "verified" in raw_receipt and clean_receipt is not None:
        clean_receipt["verified"] = bool(raw_receipt["verified"])

    is_confirmed = bool(
        isinstance(clean_receipt, dict)
        and clean_receipt.get("confirmed") is True
        and clean_receipt.get("verified") is not False
    )
    if is_confirmed:
        # Capture session snapshot before submit_application's event subscriber closes it.
        session_run_id = session.run_id
        session_url = session.current_url
        submitted_by = "agent" if app.mode in ("auto", "hybrid") else "user"
        app = submit_application(
            db,
            user=user,
            application=app,
            submitted_by=submitted_by,
            submission_receipt=clean_receipt,
            confirmation_screenshot_key=shot_key,
        )
        write_audit(
            db,
            actor=f"user:{user.id}",
            action="browser.submit",
            entity_type="browser_session",
            entity_id=session_run_id,
            user_id=user.id,
            details={"application_id": app.id, "status": app.status, "url": session_url},
        )
        db.commit()
        return {
            "ok": True,
            "status": app.status,
            "appliedAt": app.applied_at.isoformat() if app.applied_at else None,
            "verification": clean_receipt,
            "applicationId": app.id,
        }

    outcome = (
        "waiting-for-user"
        if (clean_receipt or {}).get("outcome") == "waiting-for-user"
        else "submission-unknown"
    )
    reason = str((clean_receipt or {}).get("reason") or "Employer confirmation was not observed")
    app = record_browser_outcome(
        db,
        user=user,
        application=app,
        outcome=outcome,
        submission_receipt=clean_receipt,
        confirmation_screenshot_key=shot_key,
        reason=reason,
    )
    if hasattr(session, "mark_waiting_for_user"):
        session.mark_waiting_for_user(reason)
    _sync_session_store(session)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="browser.submit_unconfirmed",
        entity_type="browser_session",
        entity_id=session.run_id,
        user_id=user.id,
        details={"application_id": app.id, "status": app.status, "reason": reason},
    )
    db.commit()
    broadcast_session(session.run_id, _session_out(session))
    status_code = 409 if outcome == "waiting-for-user" else 422
    return JSONResponse(
        status_code=status_code,
        content={
            "ok": False,
            "status": app.status,
            "appliedAt": None,
            "verification": clean_receipt,
            "applicationId": app.id,
            "reason": reason,
        },
    )


@router.post("/api/v1/agent/browser/{run_id}/close", dependencies=_AGENT_ENABLED)
def close_browser(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                  _perm=Depends(require_permission("agent", "agent.browser"))):
    """End a browser session: close its browser/profile, delete any
    materialised resume temp file uploaded to it, and drop it from the
    registry. Audit-logged. 404 when there is no such session."""
    session = _get_session(run_id, user)
    browser_store.close_session(session.run_id)
    write_audit(db, actor=f"user:{user.id}", action="browser.close",
                entity_type="browser_session", entity_id=session.run_id, user_id=user.id,
                details={"status": session.status, "job_id": session.job_id,
                         "url": session.current_url})
    db.commit()
    return {"closed": True, "runId": session.run_id}


@router.get("/api/v1/agent/runs/{run_id}", response_model=AgentRunOut, dependencies=_AGENT_ENABLED)
def get_agent_run(run_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    run = db.query(AgentRun).filter(AgentRun.id == str(run_id), AgentRun.user_id == user.id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Agent run not found")
    logs = db.query(AgentLog).filter(AgentLog.run_id == run.id).order_by(AgentLog.step.asc()).all()
    steps = []
    for log in logs:
        # Defence in depth for older persisted steps: a free-text error
        # in the output summary is user-facing, so sanitise it on the
        # way out (structured ids stay intact).
        output_summary = log.output_summary
        if isinstance(output_summary, dict) and isinstance(output_summary.get("error"), str):
            output_summary = {**output_summary,
                              "error": sanitise_step_detail(output_summary["error"])}
        steps.append(AgentRunStepOut(step=log.step, toolName=log.tool_name,
                                     inputSummary=log.input_summary,
                                     outputSummary=output_summary))
    return AgentRunOut(runId=run.id, kind=run.kind, status=run.status,
                       steps=steps,
                       startedAt=run.started_at, endedAt=run.ended_at)


def _qa_memory_out(row: QaMemory) -> QaMemoryOut:
    return QaMemoryOut(
        id=row.id,
        profileId=row.profile_id,
        questionText=row.question_text,
        answerText=row.answer_text,
        fieldCategory=row.field_category,
        source=row.source,
        confidence=float(row.confidence),
        useCount=int(row.use_count),
        createdAt=row.created_at,
        updatedAt=row.updated_at,
    )


def _playbook_out(row: AgentPlaybook) -> AgentPlaybookOut:
    return AgentPlaybookOut(
        id=row.id,
        profileId=row.profile_id,
        atsFamily=row.ats_family,
        domainPattern=row.domain_pattern,
        ruleKey=row.rule_key,
        rulePayload=dict(row.rule_payload or {}),
        wins=int(row.wins),
        failures=int(row.failures),
        lastOutcome=row.last_outcome,
        createdAt=row.created_at,
        updatedAt=row.updated_at,
    )


def _ensure_owned_profile(db: Session, user_id: str, profile_id: str) -> str:
    prof = db.query(Profile).filter(Profile.id == profile_id, Profile.user_id == user_id).first()
    if not prof:
        raise HTTPException(status_code=404, detail="Profile not found")
    return prof.id


@router.get("/api/v1/agent/qa-memory", response_model=list[QaMemoryOut], dependencies=_AGENT_ENABLED)
def list_qa_memory(
    profileId: str | None = None,
    category: str | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.chat")),
):
    from .services import qa_memory

    if profileId is not None:
        _ensure_owned_profile(db, user.id, profileId)
    rows = qa_memory.list_memories(db, user.id, profile_id=profileId, category=category)
    return [_qa_memory_out(row) for row in rows]


@router.post("/api/v1/agent/qa-memory", response_model=QaMemoryOut, dependencies=_AGENT_ENABLED)
def save_qa_memory(
    body: QaMemoryIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.chat")),
):
    from .services import qa_memory

    if body.profileId is not None:
        pid: str | None = _ensure_owned_profile(db, user.id, body.profileId)
    else:
        active = get_active_profile(db, user.id)
        pid = active.id if active else None

    try:
        row = qa_memory.save_memory(
            db,
            user.id,
            body.questionText,
            body.answerText,
            profile_id=pid,
            category=body.fieldCategory,
            source="user",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    write_audit(
        db,
        actor=f"user:{user.id}",
        action="agent.qa_memory_saved",
        entity_type="qa_memory",
        entity_id=row.id,
        user_id=user.id,
        details={"category": row.field_category, "profile_id": row.profile_id},
    )
    db.commit()
    db.refresh(row)
    return _qa_memory_out(row)


@router.patch("/api/v1/agent/qa-memory/{memory_id}", response_model=QaMemoryOut, dependencies=_AGENT_ENABLED)
def update_qa_memory(
    memory_id: str,
    body: QaMemoryUpdateIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.chat")),
):
    from .services import qa_memory

    try:
        row = qa_memory.update_memory(
            db,
            user.id,
            memory_id,
            answer=body.answerText,
            category=body.fieldCategory,
            question=body.questionText,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="Q&A memory not found")

    write_audit(
        db,
        actor=f"user:{user.id}",
        action="agent.qa_memory_updated",
        entity_type="qa_memory",
        entity_id=row.id,
        user_id=user.id,
        details={"category": row.field_category, "profile_id": row.profile_id},
    )
    db.commit()
    db.refresh(row)
    return _qa_memory_out(row)


@router.delete("/api/v1/agent/qa-memory/{memory_id}", dependencies=_AGENT_ENABLED)
def delete_qa_memory(
    memory_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.chat")),
):
    from .services import qa_memory

    if not qa_memory.delete_memory(db, user.id, memory_id):
        raise HTTPException(status_code=404, detail="Q&A memory not found")

    write_audit(
        db,
        actor=f"user:{user.id}",
        action="agent.qa_memory_deleted",
        entity_type="qa_memory",
        entity_id=memory_id,
        user_id=user.id,
        details={},
    )
    db.commit()
    return {"deleted": True, "id": memory_id}


@router.get("/api/v1/agent/playbooks", response_model=list[AgentPlaybookOut], dependencies=_AGENT_ENABLED)
def list_agent_playbooks(
    profileId: str | None = None,
    atsFamily: str | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.chat")),
):
    from .services import playbook

    if profileId is not None:
        _ensure_owned_profile(db, user.id, profileId)
    rows = playbook.list_playbooks(db, user.id, profile_id=profileId, ats_family=atsFamily)
    return [_playbook_out(row) for row in rows]


@router.delete("/api/v1/agent/playbooks/{rule_id}", dependencies=_AGENT_ENABLED)
def delete_agent_playbook(
    rule_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.chat")),
):
    from .services import playbook

    if not playbook.delete_rule(db, user.id, rule_id):
        raise HTTPException(status_code=404, detail="Playbook rule not found")

    write_audit(
        db,
        actor=f"user:{user.id}",
        action="agent.playbook_deleted",
        entity_type="agent_playbook",
        entity_id=rule_id,
        user_id=user.id,
        details={},
    )
    db.commit()
    return {"deleted": True, "id": rule_id}


def _resume_session_for_input_request(
    db: Session,
    user: Any,
    req: Any,
    answers: dict[str, str],
) -> tuple[bool, str | None]:
    """Best-effort resume/fill if a live paused browser session exists for ``req.run_id``."""
    if not req.run_id:
        return False, None
    session = browser_store.get(str(req.run_id))
    if session is None or str(getattr(session, "user_id", "")) != str(user.id):
        return False, None
    input_req_svc.attach_answers_to_session(session, req, answers)
    if not getattr(session, "live", False):
        return False, getattr(session, "status", None)
    if getattr(session, "control", "agent") == "user":
        return False, getattr(session, "status", None)
    status_now = getattr(session, "status", None)
    if status_now not in ("waiting-for-user", "paused", "running"):
        return False, status_now
    try:
        if getattr(session, "paused", False) and hasattr(session, "resume"):
            session.resume()
            browser_store.set_control(session.run_id, "agent")
        session._resumed = True
        if getattr(session, "status", None) == "waiting-for-user":
            session.status = "running"
        continue_browser_fill(db, user, session)
        with contextlib.suppress(Exception):
            _sync_session_store(session)
        with contextlib.suppress(Exception):
            broadcast_session(session.run_id, _session_out(session))
        return True, getattr(session, "status", None)
    except Exception:  # noqa: BLE001 — best-effort resume must never break HTTP answer
        return False, getattr(session, "status", None)


@router.get(
    "/api/v1/agent/input-requests",
    response_model=list[AgentInputRequestOut],
    dependencies=_AGENT_ENABLED,
)
def list_agent_input_requests(
    runId: str | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.chat")),
):
    rows = input_req_svc.list_pending_input_requests(db, user.id, run_id=runId)
    return [AgentInputRequestOut(**input_req_svc.serialize_input_request(row)) for row in rows]


@router.post(
    "/api/v1/agent/input-requests/{request_id}/answer",
    response_model=AgentInputRequestAnswerOut,
    dependencies=_AGENT_ENABLED,
)
def answer_agent_input_request(
    request_id: str,
    body: AgentInputRequestAnswerIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.chat")),
):
    try:
        outcome = input_req_svc.answer_input_request(
            db,
            user.id,
            request_id,
            body.answers,
            save_to_memory=body.saveToMemory,
        )
    except input_req_svc.InputRequestStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if outcome is None:
        raise HTTPException(status_code=404, detail="Input request not found")

    row, saved_count, skipped_keys = outcome
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="agent.input_request_answered",
        entity_type="agent_input_request",
        entity_id=row.id,
        user_id=user.id,
        details={
            "run_id": row.run_id,
            "application_id": row.application_id,
            "saved_to_memory": saved_count,
            "save_requested": bool(body.saveToMemory),
        },
    )
    db.commit()

    resumed_browser, browser_status = (
        _resume_session_for_input_request(
            db,
            user,
            row,
            dict(row.answers or {}),
        )
        if row.status == "answered"
        else (False, None)
    )
    data = input_req_svc.serialize_input_request(row)
    return AgentInputRequestAnswerOut(
        **data,
        savedToMemory=saved_count,
        skippedMemoryKeys=skipped_keys,
        resumedBrowser=resumed_browser,
        browserStatus=browser_status,
    )


@router.post(
    "/api/v1/agent/input-requests/{request_id}/cancel",
    response_model=AgentInputRequestOut,
    dependencies=_AGENT_ENABLED,
)
def cancel_agent_input_request(
    request_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("agent", "agent.chat")),
):
    try:
        row = input_req_svc.cancel_input_request(db, user.id, request_id)
    except input_req_svc.InputRequestStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="Input request not found")

    write_audit(
        db,
        actor=f"user:{user.id}",
        action="agent.input_request_cancelled",
        entity_type="agent_input_request",
        entity_id=row.id,
        user_id=user.id,
        details={"run_id": row.run_id, "application_id": row.application_id},
    )
    db.commit()
    return AgentInputRequestOut(**input_req_svc.serialize_input_request(row))


def _user_from_ws_jwt(token: str, db: Session) -> User | None:
    try:
        payload = decode_token(token)
    except HTTPException:
        return None
    token_type = payload.get("type")
    if token_type is not None:
        return None
    try:
        uid = str(uuid.UUID(str(payload.get("sub"))))
    except (ValueError, TypeError):
        return None
    return db.query(User).filter(User.id == uid).first()


def _authenticate_websocket(websocket: WebSocket, db: Session) -> User | None:
    origin = (websocket.headers.get("origin") or "").strip()
    if origin and not _origin_allowed(origin):
        return None

    user: User | None = None
    install_token = websocket.headers.get("x-cios-install-token")
    client_host = websocket.client.host if websocket.client else ""
    if (
        install_token
        and settings.environment == "local"
        and client_host in _LOOPBACK_HOSTS
        and not _is_tailnet_proxied(websocket)
        and _is_loopback_host_header(websocket)
        and secrets.compare_digest(install_token, settings.install_token)
    ):
        user = get_local_install_user(db)
    else:
        auth_header = (websocket.headers.get("authorization") or "").strip()
        if auth_header.lower().startswith("bearer "):
            user = _user_from_ws_jwt(auth_header[7:].strip(), db)
        else:
            proto_header = websocket.headers.get("sec-websocket-protocol") or ""
            proto_parts = [p.strip() for p in proto_header.split(",") if p.strip()]
            if len(proto_parts) >= 2 and proto_parts[0] == "cios-bearer":
                user = _user_from_ws_jwt(proto_parts[1], db)
                if user is not None:
                    websocket.state.subprotocol = "cios-bearer"
            if user is None:
                cookie_token = websocket.cookies.get(ACCESS_COOKIE)
                if cookie_token:
                    if not origin:
                        sec_fetch_site = (websocket.headers.get("sec-fetch-site") or "").strip().lower()
                        if sec_fetch_site != "same-origin":
                            return None
                    user = _user_from_ws_jwt(cookie_token, db)

    if user is None:
        return None
    try:
        registry = get_registry()
        registry.require_enabled(db, user.id, "agent")
        registry.require_permission("agent", "agent.browser")
    except (PluginPermissionError, ManifestError):
        return None
    return user


def _frame_payload(frame: BrowserFrame, session: Any, seq: int) -> dict[str, Any]:
    return {
        "type": "frame",
        "data": frame.data,
        "mime": frame.mime_type,
        "width": frame.width,
        "height": frame.height,
        "devicePixelRatio": 1.0,
        "url": frame.url or getattr(session, "current_url", ""),
        "seq": seq,
    }


@router.websocket("/api/v1/agent/browser/{run_id}/stream")
async def stream_browser_viewport(websocket: WebSocket, run_id: str):
    db_provider = websocket.app.dependency_overrides.get(get_db, get_db)
    db_gen = db_provider()
    db = next(db_gen)
    try:
        user = _authenticate_websocket(websocket, db)
        authed_user_id = str(user.id) if user is not None else None
    finally:
        with contextlib.suppress(StopIteration):
            next(db_gen)
        db.close()

    if authed_user_id is None:
        await websocket.close(code=1008)
        return

    subprotocol = getattr(websocket.state, "subprotocol", None)
    session = browser_store.get(str(run_id))
    if session is None:
        await websocket.accept(subprotocol=subprotocol)
        await websocket.close(code=4404)
        return
    if str(session.user_id) != authed_user_id:
        await websocket.accept(subprotocol=subprotocol)
        await websocket.close(code=4403)
        return

    await websocket.accept(subprotocol=subprotocol)
    send_lock = asyncio.Lock()

    async def _send(payload: dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_json(payload)

    loop = asyncio.get_running_loop()
    await _send({"type": "session", "session": _session_out(session).model_dump(mode="json")})
    _register_stream(session.run_id, loop, _send)

    worker = get_browser_worker()
    frame_queue: asyncio.Queue[BrowserFrame] = asyncio.Queue(maxsize=4)
    closed = False
    seq = 0

    def _enqueue(frame: BrowserFrame) -> None:
        if closed:
            return
        if frame_queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                frame_queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            frame_queue.put_nowait(frame)

    def _on_frame(frame: BrowserFrame) -> None:
        if closed:
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_enqueue, frame)

    await asyncio.to_thread(worker.start_screencast, session, on_frame=_on_frame)
    initial_frame = await asyncio.to_thread(worker.capture_frame, session)
    if initial_frame is not None and initial_frame.data:
        seq += 1
        await _send(_frame_payload(initial_frame, session, seq))

    async def _frame_sender() -> None:
        nonlocal seq
        while True:
            frame = await frame_queue.get()
            if not frame.data:
                continue
            seq += 1
            await _send(_frame_payload(frame, session, seq))

    async def _client_receiver() -> None:
        nonlocal seq
        while True:
            raw_text = await websocket.receive_text()
            try:
                msg = json.loads(raw_text)
            except json.JSONDecodeError:
                await _send({"type": "error", "message": "Invalid JSON message"})
                continue
            if not isinstance(msg, dict):
                await _send({"type": "error", "message": "Message must be a JSON object"})
                continue
            msg_type = str(msg.get("type") or "").strip().lower()
            if msg_type == "ping":
                await _send({"type": "pong"})
                continue
            try:
                if msg_type == "mouse":
                    await asyncio.to_thread(
                        worker.dispatch_mouse,
                        session,
                        str(msg.get("action") or "move"),
                        float(msg.get("x") or 0.0),
                        float(msg.get("y") or 0.0),
                        button=str(msg.get("button") or "left"),
                        click_count=int(msg.get("clickCount") or 1),
                        delta_x=float(msg.get("deltaX") or 0.0),
                        delta_y=float(msg.get("deltaY") or 0.0),
                    )
                elif msg_type == "key":
                    await asyncio.to_thread(
                        worker.dispatch_key,
                        session,
                        str(msg.get("action") or "down"),
                        str(msg.get("key") or ""),
                        code=str(msg.get("code") or ""),
                        text=str(msg.get("text") or ""),
                        modifiers=int(msg.get("modifiers") or 0),
                    )
                elif msg_type == "paste":
                    await asyncio.to_thread(worker.insert_text, session, str(msg.get("text") or ""))
                elif msg_type == "toolbar":
                    action = str(msg.get("action") or "").strip().lower()
                    if action == "back":
                        await asyncio.to_thread(worker.go_back, session)
                    elif action == "forward":
                        await asyncio.to_thread(worker.go_forward, session)
                    elif action == "reload":
                        await asyncio.to_thread(worker.reload, session)
                    elif action == "navigate":
                        target_url = str(msg.get("url") or "").strip()
                        if not target_url:
                            raise ValueError("url is required")
                        await asyncio.to_thread(worker.navigate_by_user, session, target_url)
                    else:
                        raise ValueError(f"Unsupported toolbar action: {action}")
                    _sync_session_store(session)
                    await _send(
                        {
                            "type": "session",
                            "session": _session_out(session).model_dump(mode="json"),
                        }
                    )
                    updated_frame = await asyncio.to_thread(worker.capture_frame, session)
                    if updated_frame is not None and updated_frame.data:
                        seq += 1
                        await _send(_frame_payload(updated_frame, session, seq))
                else:
                    raise ValueError(f"Unsupported message type: {msg_type or 'unknown'}")
            except (RuntimeError, ValueError, PermissionError, TypeError) as exc:
                await _send(
                    {
                        "type": "error",
                        "message": sanitise_browser_error(str(exc)) or str(exc),
                    }
                )

    sender_task = asyncio.create_task(_frame_sender())
    receiver_task = asyncio.create_task(_client_receiver())
    try:
        done, pending = await asyncio.wait(
            {sender_task, receiver_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                raise exc
    except WebSocketDisconnect:
        pass
    finally:
        closed = True
        _unregister_stream(session.run_id, loop, _send)
        for task in (sender_task, receiver_task):
            if not task.done():
                task.cancel()
        with contextlib.suppress(BaseException):
            await asyncio.gather(sender_task, receiver_task, return_exceptions=True)
        if getattr(session, "_page", None) is None:
            worker.stop_screencast(session)
        else:
            try:
                await asyncio.to_thread(worker.stop_screencast, session)
            except BaseException:
                worker.stop_screencast(session)
                raise
