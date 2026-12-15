"""Core-owned bridge between the Channels plugin and the Agent plugin.

Keeps plugin isolation strict (``plugins/channels`` never imports
``plugins/agent`` and vice versa). The Agent plugin registers:
1. A chat handler (backed by ``run_agent_chat``) so allowlisted Telegram and
   WhatsApp messages can drive the full CIOS assistant remotely.
2. A Playwright WhatsApp Web transport factory (backed by ``browser_store``)
   so ``PlaywrightWhatsAppAdapter`` can observe QR pairing, send text/media,
   and poll inbound messages on the user's persistent Browser Viewport session.
"""
from __future__ import annotations

import re
import threading
from collections.abc import Callable
from typing import Any

ChannelChatHandler = Callable[..., dict[str, Any]]
ChannelThreadHandler = Callable[..., dict[str, Any]]
ChannelInputRequestHandler = Callable[..., dict[str, Any]]
WhatsAppTransportFactory = Callable[..., Any]
LiveSessionResolver = Callable[[str, str], Any | None]
ValidatedSubmitRunner = Callable[[Any], tuple[bool, dict[str, Any] | None, bytes | None]]

_lock = threading.Lock()
_chat_handler: ChannelChatHandler | None = None
_thread_handler: ChannelThreadHandler | None = None
_input_request_handler: ChannelInputRequestHandler | None = None
_wa_transport_factory: WhatsAppTransportFactory | None = None
_live_session_resolver: LiveSessionResolver | None = None
_validated_submit_runner: ValidatedSubmitRunner | None = None


def register_channel_chat_handler(handler: ChannelChatHandler | None) -> None:
    """Register (or clear) the handler used for remote channel agent chat."""
    global _chat_handler
    with _lock:
        _chat_handler = handler


def get_channel_chat_handler() -> ChannelChatHandler | None:
    with _lock:
        return _chat_handler


def register_channel_thread_handler(handler: ChannelThreadHandler | None) -> None:
    """Register (or clear) the handler used for remote channel thread operations."""
    global _thread_handler
    with _lock:
        _thread_handler = handler


def invoke_channel_thread_action(
    db: Any,
    user: Any,
    action: str,
    *,
    channel: str = "telegram",
    thread_id: str | None = None,
) -> dict[str, Any] | None:
    """Invoke the registered agent thread handler, or return None if unavailable."""
    with _lock:
        handler = _thread_handler
    if handler is None:
        return None
    return handler(db, user, action, channel=channel, thread_id=thread_id)


def register_channel_input_request_handler(
    handler: ChannelInputRequestHandler | None,
) -> None:
    """Register (or clear) the handler used for remote screening Q&A operations."""
    global _input_request_handler
    with _lock:
        _input_request_handler = handler


def invoke_channel_input_request_action(
    db: Any,
    user: Any,
    action: str,
    *,
    question_index: int | None = None,
    answer_text: str | None = None,
    request_id: str | None = None,
    save_to_memory: bool = True,
) -> dict[str, Any] | None:
    """Invoke the registered screening Q&A handler, or return None if unavailable."""
    with _lock:
        handler = _input_request_handler
    if handler is None:
        return None
    return handler(
        db,
        user,
        action,
        question_index=question_index,
        answer_text=answer_text,
        request_id=request_id,
        save_to_memory=save_to_memory,
    )


def invoke_channel_chat(
    db: Any,
    user: Any,
    message: str,
    *,
    channel: str,
    run_id: str | None = None,
    thread_id: str | None = None,
) -> dict[str, Any] | None:
    """Invoke the registered agent chat handler, or return None if unavailable."""
    handler = get_channel_chat_handler()
    if handler is None:
        return None
    if thread_id is not None:
        return handler(db, user, message, channel=channel, run_id=run_id, thread_id=thread_id)
    return handler(db, user, message, channel=channel, run_id=run_id)


def register_whatsapp_browser_transport_factory(
    factory: WhatsAppTransportFactory | None,
) -> None:
    """Register (or clear) the factory that binds WhatsApp Web to a BrowserSession."""
    global _wa_transport_factory
    with _lock:
        _wa_transport_factory = factory


def build_whatsapp_browser_transport(
    user_id: str,
    *,
    owner_jid: str | None = None,
    store: Any | None = None,
) -> Any | None:
    """Build a WhatsApp Web browser transport for ``user_id`` if registered."""
    with _lock:
        factory = _wa_transport_factory
    if factory is None:
        return None
    return factory(user_id=user_id, owner_jid=owner_jid, store=store)


def register_live_session_resolver(resolver: LiveSessionResolver | None) -> None:
    """Register (or clear) the resolver for live browser apply sessions."""
    global _live_session_resolver
    with _lock:
        _live_session_resolver = resolver


def resolve_live_browser_session(application_id: str, user_id: str) -> Any | None:
    """Resolve a live browser session for ``(application_id, user_id)``, or None."""
    with _lock:
        resolver = _live_session_resolver
    if resolver is None:
        return None
    return resolver(application_id, user_id)


def register_validated_submit_runner(runner: ValidatedSubmitRunner | None) -> None:
    """Register (or clear) the runner that executes verified browser submit."""
    global _validated_submit_runner
    with _lock:
        _validated_submit_runner = runner


def run_validated_submit(session: Any) -> tuple[bool, dict[str, Any] | None, bytes | None]:
    """Execute verified browser submit on ``session``; fails closed if unregistered."""
    with _lock:
        runner = _validated_submit_runner
    if runner is None:
        return False, None, None
    return runner(session)


def _company_handle(label: str) -> str:
    head = str(label or "").split("—", 1)[0].strip()
    slug = re.sub(r"[^a-z0-9]+", "", head.lower())
    return slug or "job"


def format_input_request_prompt(
    questions: list[dict[str, Any]],
    app_label: str | None = None,
) -> str:
    """Format one numbered screening Q&A prompt (shared by agent and channels)."""
    pending = [q for q in questions if not q.get("answered")]
    if not pending:
        pending = list(questions)

    label = (app_label or "Application").strip()
    lines = [f"📝 {label}"]
    has_optional = False
    for pos, q in enumerate(pending, start=1):
        idx = q.get("idx", pos)
        is_req = bool(q.get("required", True))
        if not is_req:
            has_optional = True
        req_tag = "[Required]" if is_req else "[Optional]"
        text = str(q.get("label") or q.get("question") or q.get("text") or "").strip()
        line = f"{idx}. {req_tag} {text}"
        opts = q.get("options") or []
        if opts:
            shown = ", ".join(str(o) for o in opts[:10])
            suffix = ", ..." if len(opts) > 10 else ""
            line += f" (Options: {shown}{suffix})"
        elif q.get("type") == "checkbox":
            line += " (Yes/No)"
        lines.append(line)

    handle = _company_handle(label)
    opt_hint = " Or tap/reply 'skip optional' for optional items." if has_optional else ""
    if len(pending) == 1:
        first_idx = pending[0].get("idx", 1)
        lines.append(
            f"Swipe-reply to this message (or type @{handle} {first_idx}. <answer>) to answer.{opt_hint}"
        )
    elif pending:
        lines.append(
            f"Swipe-reply serial-wise (e.g. 1. Yes  2. No) or type @{handle} 1. <answer> ...{opt_hint}"
        )
    return "\n".join(lines)


def reset() -> None:
    """Clear registered hooks (for test isolation)."""
    global _chat_handler, _thread_handler, _input_request_handler, _wa_transport_factory
    global _live_session_resolver, _validated_submit_runner
    with _lock:
        _chat_handler = None
        _thread_handler = None
        _input_request_handler = None
        _wa_transport_factory = None
        _live_session_resolver = None
        _validated_submit_runner = None
