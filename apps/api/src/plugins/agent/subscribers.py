"""Agent plugin subscribers (design §6.2, §18).

Session close on submit: when an application is submitted, the
browser session for that user + job is done — close it now so an
uploaded temp resume file does not live until the 24h stale-file
sweep. This used to be an inline import + close in
``core/apply.py`` (``submit_application``), which inverted the
layering (core importing plugin code). It now lives here, behind
the Event Bus: ``core`` only publishes ``application.submitted``
and never knows the agent plugin exists.

Ordering note: the subscriber fires on ``publish()``, which is
BEFORE ``db.commit()`` in ``submit_application`` — the close used
to happen after the commit. That is safe here: the close concerns
only the in-memory browser session and its temp resume file, never
the DB row, so it does not need the transaction to have landed.
If the commit were to fail afterwards, the worst case is a session
closed a moment early; a retry of the submit needs no browser
session (submit is a server-side status change).

The close can never fail the submit, twice over: this handler
swallows every exception, and ``publish()`` itself catches handler
failures too (``core/event_bus.py``).
"""
from __future__ import annotations

import logging
import threading

from ...core.channel_bridge import (
    register_channel_chat_handler,
    register_channel_input_request_handler,
    register_channel_thread_handler,
    register_live_session_resolver,
    register_validated_submit_runner,
    register_whatsapp_browser_transport_factory,
)
from ...core.event_bus import subscribe
from . import browser_store
from .runner import continue_browser_fill, run_agent_chat
from .service_loader import load_service_module
from .services import input_requests as input_req_svc
from .services import threads as thread_svc
from .services.browser_worker import get_browser_worker
from .services.whatsapp_web_transport import (
    PlaywrightWhatsAppWebTransport,
    observe_pairing_until_connected,
)

log = logging.getLogger(__name__)


def on_application_submitted(event: str, payload: dict) -> None:
    """Close the submitted job's browser sessions (best-effort).

    Scoped to this user + job; no session is a no-op. Never raises.
    """
    user_id = payload.get("user_id")
    try:
        if isinstance(user_id, str):
            browser_store.close_sessions_for_job(user_id, payload.get("job_id"))
    except Exception as exc:  # noqa: BLE001 — isolation boundary
        log.warning("submitted_session_close_failed", extra={
            "exception_type": type(exc).__name__,
            "user_id": user_id if isinstance(user_id, str) else None,
        })


def on_whatsapp_pair_requested(event: str, payload: dict) -> None:
    """Open a Browser Viewport session for WhatsApp Web QR pairing (best-effort)."""
    user_id = payload.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        return
    run_id_raw = payload.get("run_id")
    run_id = str(run_id_raw) if run_id_raw else None
    url = str(payload.get("url") or "https://web.whatsapp.com")
    title = str(payload.get("title") or "WhatsApp Web QR Pairing")
    try:
        worker = get_browser_worker()
        session = worker.create_session(
            user_id=user_id,
            run_id=run_id,
            job_title=title,
        )
        browser_store.register(session)
        session.set_control_reader(browser_store.control_reader(session.run_id))
        session.current_url = url

        def _launch() -> None:
            try:
                if getattr(session, "closing", False):
                    return
                if browser_store.get(session.run_id) is None:
                    return
                session.start(url, job_title=title)
                if getattr(session, "live", False):
                    observe_pairing_until_connected(user_id, session.run_id)
            except Exception as exc:  # noqa: BLE001 — background launch must never crash thread
                log.warning(
                    "whatsapp_pair_browser_start_failed",
                    extra={
                        "exception_type": type(exc).__name__,
                        "user_id": user_id,
                        "run_id": session.run_id,
                    },
                )

        threading.Thread(
            target=_launch,
            name=f"cios-wa-pair-{session.run_id[:8]}",
            daemon=True,
        ).start()
    except Exception as exc:  # noqa: BLE001 — isolation boundary
        log.warning(
            "whatsapp_pair_session_create_failed",
            extra={
                "exception_type": type(exc).__name__,
                "user_id": user_id,
            },
        )


def _channel_agent_chat(
    db,
    user,
    message: str,
    *,
    channel: str,
    run_id: str | None = None,
    thread_id: str | None = None,
) -> dict:
    """Bridge remote Telegram/WhatsApp chat messages into the full CIOS agent."""
    return run_agent_chat(
        db, user, message, run_id=run_id, thread_id=thread_id, channel=channel
    )


def _channel_thread_action(
    db,
    user,
    action: str,
    *,
    channel: str = "telegram",
    thread_id: str | None = None,
) -> dict:
    """Expose thread inspection & lifecycle actions to remote channels via core bridge."""
    act = str(action or "").strip().lower()
    if act == "inspect":
        active = thread_svc.get_active_thread(db, user.id)
        if active is None:
            return {"hasActive": False, "thread": None, "isIdle": False, "switchedFromChannel": False}
        data = thread_svc.serialize_thread(db, active)
        has_msgs = int(data.get("messageCount") or 0) > 0
        idle = has_msgs and thread_svc.is_thread_idle(active)
        switched = has_msgs and (not idle) and (active.last_channel != channel)
        return {
            "hasActive": True,
            "thread": data,
            "isIdle": idle,
            "switchedFromChannel": switched,
        }
    if act == "new":
        created = thread_svc.create_thread(db, user.id, channel=channel, activate=True)
        db.commit()
        return {"ok": True, "thread": thread_svc.serialize_thread(db, created)}
    if act == "list":
        active = thread_svc.get_active_thread(db, user.id)
        rows = thread_svc.list_threads(db, user.id, limit=5)
        return {"ok": True, "activeThreadId": active.id if active else None, "threads": rows}
    if act == "switch" and thread_id:
        switched_th = thread_svc.activate_thread(db, user.id, thread_id)
        if switched_th is None:
            return {"ok": False, "reason": "not_found"}
        db.commit()
        return {"ok": True, "thread": thread_svc.serialize_thread(db, switched_th)}
    if act == "clear":
        active = thread_svc.get_or_create_active_thread(db, user.id, channel=channel)
        cleared = thread_svc.clear_thread(db, user.id, active.id)
        db.commit()
        return {"ok": True, "thread": thread_svc.serialize_thread(db, cleared or active)}
    if act == "compact":
        active = thread_svc.get_or_create_active_thread(db, user.id, channel=channel)
        ctx = thread_svc.compact_thread(db, user, active, force=True)
        db.commit()
        return {"ok": True, "context": ctx}
    return {"ok": False, "reason": "unknown_action"}


def _collect_pending_questions(db, user_id: str) -> tuple[list, list[dict]]:
    pending = input_req_svc.list_pending_input_requests(db, user_id)
    items: list[dict] = []
    num = 0
    for req in pending:
        answered_map = dict(req.answers or {})
        for q in req.questions or []:
            if not isinstance(q, dict):
                continue
            fkey = str(q.get("field_key") or q.get("label") or "").strip()
            if not fkey:
                continue
            if str(answered_map.get(fkey) or "").strip():
                continue
            num += 1
            items.append(
                {
                    "num": num,
                    "requestId": req.id,
                    "runId": req.run_id,
                    "jobTitle": req.job_title or "Application",
                    "atsFamily": req.ats_family or "generic",
                    "fieldKey": fkey,
                    "label": str(q.get("label") or fkey),
                    "options": list(q.get("options") or []),
                    "required": bool(q.get("required", True)),
                }
            )
    return pending, items


def _channel_input_request_action(
    db,
    user,
    action: str,
    *,
    question_index: int | None = None,
    answer_text: str | None = None,
    request_id: str | None = None,
    save_to_memory: bool = True,
) -> dict:
    """Expose pending screening Q&A listing & answering to remote channels via core bridge."""
    act = str(action or "").strip().lower()
    uid = str(user.id)
    if act == "list":
        pending, items = _collect_pending_questions(db, uid)
        return {
            "ok": True,
            "pendingRequestCount": len(pending),
            "pendingQuestionCount": len(items),
            "questions": items,
        }
    if act == "answer":
        _pending, items = _collect_pending_questions(db, uid)
        target: dict | None = None
        if question_index is not None:
            idx = int(question_index) - 1
            if 0 <= idx < len(items):
                target = items[idx]
        elif request_id:
            for item in items:
                if item["requestId"] == str(request_id):
                    target = item
                    break
        if target is None:
            return {
                "ok": False,
                "reason": "not_found",
                "message": "No pending screening question found for that number. Send /questions to view open items.",
            }
        ans = str(answer_text or "").strip()
        if not ans:
            return {
                "ok": False,
                "reason": "empty_answer",
                "message": "Please include your answer after the question number, e.g. /answer 1 4 weeks.",
            }
        try:
            outcome = input_req_svc.answer_single_question(
                db,
                uid,
                str(target["requestId"]),
                str(target["fieldKey"]),
                ans,
                save_to_memory=save_to_memory,
            )
        except ValueError as exc:
            return {"ok": False, "reason": "refused", "message": str(exc)}
        if outcome is None:
            return {
                "ok": False,
                "reason": "not_found",
                "message": "That screening question is no longer available.",
            }

        req = outcome["row"]
        resumed = False
        browser_status: str | None = None
        if outcome["completed"] and req.run_id:
            session = browser_store.get(str(req.run_id))
            if session is not None and str(getattr(session, "user_id", "")) == uid:
                input_req_svc.attach_answers_to_session(session, req, dict(req.answers or {}))
                if (
                    getattr(session, "live", False)
                    and getattr(session, "control", "agent") != "user"
                    and getattr(session, "status", None) in ("waiting-for-user", "paused", "running")
                ):
                    try:
                        if getattr(session, "paused", False) and hasattr(session, "resume"):
                            session.resume()
                            browser_store.set_control(session.run_id, "agent")
                        session._resumed = True
                        if getattr(session, "status", None) == "waiting-for-user":
                            session.status = "running"
                        continue_browser_fill(db, user, session)
                        resumed = True
                        browser_status = getattr(session, "status", None)
                    except Exception:  # noqa: BLE001 — best-effort resume
                        browser_status = getattr(session, "status", None)
        return {
            "ok": True,
            "requestId": req.id,
            "fieldKey": outcome["field_key"],
            "label": outcome["label"],
            "jobTitle": req.job_title or "Application",
            "savedToMemory": bool(outcome["saved_to_memory"]),
            "completed": bool(outcome["completed"]),
            "remainingRequired": int(outcome["remaining_required"]),
            "resumedBrowser": resumed,
            "browserStatus": browser_status,
        }
    return {"ok": False, "reason": "unknown_action"}


def _build_whatsapp_transport(
    *,
    user_id: str,
    owner_jid: str | None = None,
    store=None,
) -> PlaywrightWhatsAppWebTransport:
    return PlaywrightWhatsAppWebTransport(
        user_id=user_id,
        owner_jid=owner_jid,
        store=store,
    )


def _resolve_live_browser_session(application_id: str, user_id: str):
    """Locate a live browser session owned by ``user_id`` for ``application_id``."""
    try:
        sessions = browser_store.list_for_user(str(user_id))
    except Exception:  # noqa: BLE001 — isolation boundary
        return None
    for session in sessions:
        if (
            getattr(session, "live", False)
            and str(getattr(session, "application_id", "") or "") == str(application_id)
        ):
            return session
    return None


def _run_validated_submit(session) -> tuple[bool, dict | None, bytes | None]:
    """Invoke browser-worker ``validated_submit`` on a live session."""
    submission_verify = load_service_module(
        "cios_submission_verify", "services/browser-worker/src/submission_verify.py"
    )
    raw_receipt = submission_verify.validated_submit(session)
    if not isinstance(raw_receipt, dict):
        return False, None, None
    raw_copy = dict(raw_receipt)
    shot_bytes = raw_copy.pop("screenshot_bytes", None)
    if not isinstance(shot_bytes, (bytes, bytearray)):
        shot_bytes = None
    clean_receipt = {
        k: v
        for k, v in raw_copy.items()
        if isinstance(v, (str, int, float, bool)) or v is None
    }
    confirmed = bool(submission_verify.confirmed_receipt(clean_receipt))
    return confirmed, clean_receipt, (bytes(shot_bytes) if shot_bytes else None)


def register() -> None:
    """Subscribe the agent plugin's handlers. Importing this module
    must not subscribe anything; only calling ``register()`` does."""
    subscribe("application.submitted", on_application_submitted)
    subscribe("channels.whatsapp_pair_requested", on_whatsapp_pair_requested)
    register_channel_chat_handler(_channel_agent_chat)
    register_channel_thread_handler(_channel_thread_action)
    register_channel_input_request_handler(_channel_input_request_action)
    register_whatsapp_browser_transport_factory(_build_whatsapp_transport)
    register_live_session_resolver(_resolve_live_browser_session)
    register_validated_submit_runner(_run_validated_submit)
