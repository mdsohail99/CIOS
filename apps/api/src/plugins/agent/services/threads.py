"""Persistent multi-conversation thread memory, compaction, and context stats.

Desktop/Web users explicitly choose or switch threads (never auto-rolled over).
Remote channels (Telegram/WhatsApp) inspect idle age (>12h) and channel handoff
so the bot can tell the user which thread is active and offer Continue vs New.
"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from ....core.llm import LlmRouterError, PrivacyLockError, complete
from ....models.models import AgentMessage, AgentThread

log = logging.getLogger(__name__)

CONTEXT_BUDGET_TOKENS = 32_000
COMPACT_THRESHOLD_RATIO = 0.75
KEEP_RECENT_MESSAGES = 8
REMOTE_IDLE_HOURS = 12
DEFAULT_THREAD_TITLE = "New chat"
_VALID_CHANNELS = {"web", "telegram", "whatsapp"}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def estimate_tokens(text: str | None) -> int:
    """Fast heuristic token estimator (~4 chars per token)."""
    cleaned = (text or "").strip()
    if not cleaned:
        return 0
    return max(1, (len(cleaned) + 3) // 4)


def _derive_title(message: str) -> str:
    cleaned = " ".join((message or "").strip().split())
    if not cleaned:
        return DEFAULT_THREAD_TITLE
    if len(cleaned) <= 56:
        return cleaned
    return cleaned[:53].rstrip() + "..."


def _norm_channel(channel: str | None) -> str:
    c = str(channel or "web").strip().lower()
    return c if c in _VALID_CHANNELS else "web"


def get_thread(db: Session, user_id: str, thread_id: str) -> AgentThread | None:
    return (
        db.query(AgentThread)
        .filter(AgentThread.id == str(thread_id), AgentThread.user_id == str(user_id))
        .first()
    )


def get_active_thread(db: Session, user_id: str) -> AgentThread | None:
    uid = str(user_id)
    active = (
        db.query(AgentThread)
        .filter(AgentThread.user_id == uid, AgentThread.is_active.is_(True))
        .order_by(AgentThread.updated_at.desc())
        .first()
    )
    if active is not None:
        return active
    return (
        db.query(AgentThread)
        .filter(AgentThread.user_id == uid)
        .order_by(AgentThread.updated_at.desc())
        .first()
    )


def create_thread(
    db: Session,
    user_id: str,
    *,
    title: str = DEFAULT_THREAD_TITLE,
    channel: str = "web",
    activate: bool = True,
) -> AgentThread:
    uid = str(user_id)
    now = _utcnow()
    if activate:
        (
            db.query(AgentThread)
            .filter(AgentThread.user_id == uid, AgentThread.is_active.is_(True))
            .update({"is_active": False}, synchronize_session=False)
        )
    thread = AgentThread(
        id=str(uuid.uuid4()),
        user_id=uid,
        title=(title or DEFAULT_THREAD_TITLE).strip()[:200] or DEFAULT_THREAD_TITLE,
        is_active=bool(activate),
        last_channel=_norm_channel(channel),
        summary=None,
        summary_tokens=0,
        last_message_at=None,
        created_at=now,
        updated_at=now,
    )
    db.add(thread)
    db.flush()
    return thread


def get_or_create_active_thread(
    db: Session, user_id: str, *, channel: str = "web"
) -> AgentThread:
    existing = get_active_thread(db, user_id)
    if existing is not None:
        if not existing.is_active:
            existing.is_active = True
            db.flush()
        return existing
    return create_thread(db, user_id, channel=channel, activate=True)


def activate_thread(db: Session, user_id: str, thread_id: str) -> AgentThread | None:
    uid = str(user_id)
    target = get_thread(db, uid, thread_id)
    if target is None:
        return None
    (
        db.query(AgentThread)
        .filter(AgentThread.user_id == uid, AgentThread.is_active.is_(True))
        .update({"is_active": False}, synchronize_session=False)
    )
    target.is_active = True
    target.updated_at = _utcnow()
    db.flush()
    return target


def clear_thread(db: Session, user_id: str, thread_id: str) -> AgentThread | None:
    target = get_thread(db, user_id, thread_id)
    if target is None:
        return None
    db.query(AgentMessage).filter(AgentMessage.thread_id == target.id).delete(
        synchronize_session=False
    )
    target.summary = None
    target.summary_tokens = 0
    target.title = DEFAULT_THREAD_TITLE
    target.last_message_at = None
    target.updated_at = _utcnow()
    db.flush()
    return target


def delete_thread(db: Session, user_id: str, thread_id: str) -> bool:
    uid = str(user_id)
    target = get_thread(db, uid, thread_id)
    if target is None:
        return False
    was_active = bool(target.is_active)
    db.query(AgentMessage).filter(AgentMessage.thread_id == target.id).delete(
        synchronize_session=False
    )
    db.delete(target)
    db.flush()
    if was_active:
        next_thread = (
            db.query(AgentThread)
            .filter(AgentThread.user_id == uid)
            .order_by(AgentThread.updated_at.desc())
            .first()
        )
        if next_thread is not None:
            next_thread.is_active = True
            db.flush()
    return True


def append_message(
    db: Session,
    thread: AgentThread,
    *,
    role: str,
    content: str,
    run_id: str | None = None,
    cards: list[dict[str, Any]] | None = None,
    tool_summary: str | None = None,
    channel: str | None = None,
) -> AgentMessage:
    now = _utcnow()
    text = str(content or "")
    summary_text = str(tool_summary or "").strip() or None
    tok = estimate_tokens(text) + estimate_tokens(summary_text)
    msg = AgentMessage(
        id=str(uuid.uuid4()),
        thread_id=thread.id,
        run_id=run_id,
        role="assistant" if role == "assistant" else "user",
        content=text,
        cards=cards if cards else None,
        tool_summary=summary_text,
        token_estimate=tok,
        created_at=now,
    )
    db.add(msg)
    if role == "user" and (not thread.title or thread.title == DEFAULT_THREAD_TITLE):
        thread.title = _derive_title(text)
    if channel:
        thread.last_channel = _norm_channel(channel)
    thread.last_message_at = now
    thread.updated_at = now
    db.flush()
    return msg


def list_thread_messages(db: Session, thread_id: str) -> list[AgentMessage]:
    return (
        db.query(AgentMessage)
        .filter(AgentMessage.thread_id == str(thread_id))
        .order_by(AgentMessage.created_at.asc(), AgentMessage.id.asc())
        .all()
    )


def get_context_stats(
    db: Session,
    thread: AgentThread,
    *,
    budget_tokens: int = CONTEXT_BUDGET_TOKENS,
    compacted: bool = False,
) -> dict[str, Any]:
    msgs = list_thread_messages(db, thread.id)
    msg_tokens = sum(int(m.token_estimate or 0) for m in msgs)
    used = int(thread.summary_tokens or 0) + msg_tokens
    pct = min(100, round((used / max(1, budget_tokens)) * 100))
    return {
        "threadId": thread.id,
        "usedTokens": used,
        "budgetTokens": budget_tokens,
        "fillPct": pct,
        "messageCount": len(msgs),
        "compacted": compacted,
        "hasSummary": bool(thread.summary),
    }


def serialize_thread(db: Session, thread: AgentThread) -> dict[str, Any]:
    stats = get_context_stats(db, thread)
    return {
        "id": thread.id,
        "title": thread.title,
        "isActive": bool(thread.is_active),
        "lastChannel": thread.last_channel,
        "messageCount": stats["messageCount"],
        "usedTokens": stats["usedTokens"],
        "budgetTokens": stats["budgetTokens"],
        "fillPct": stats["fillPct"],
        "hasSummary": stats["hasSummary"],
        "lastMessageAt": thread.last_message_at.isoformat() if thread.last_message_at else None,
        "createdAt": thread.created_at.isoformat() if thread.created_at else None,
        "updatedAt": thread.updated_at.isoformat() if thread.updated_at else None,
    }


def serialize_message(msg: AgentMessage) -> dict[str, Any]:
    return {
        "id": msg.id,
        "role": "agent" if msg.role == "assistant" else "user",
        "text": msg.content,
        "cards": list(msg.cards) if isinstance(msg.cards, list) else [],
        "toolSummary": msg.tool_summary,
        "tokenEstimate": int(msg.token_estimate or 0),
        "createdAt": msg.created_at.isoformat() if msg.created_at else None,
    }


def list_threads(db: Session, user_id: str, *, limit: int = 30) -> list[dict[str, Any]]:
    rows = (
        db.query(AgentThread)
        .filter(AgentThread.user_id == str(user_id))
        .order_by(AgentThread.is_active.desc(), AgentThread.updated_at.desc())
        .limit(max(1, min(limit, 100)))
        .all()
    )
    return [serialize_thread(db, row) for row in rows]


def _deterministic_compact_summary(existing_summary: str | None, messages: list[AgentMessage]) -> str:
    parts: list[str] = []
    if existing_summary and existing_summary.strip():
        parts.append(existing_summary.strip()[:1200])
    for m in messages:
        who = "User" if m.role == "user" else "Assistant"
        snippet = " ".join((m.content or "").split())[:220]
        if m.tool_summary:
            snippet = f"{snippet} [tools: {m.tool_summary[:100]}]"
        parts.append(f"- {who}: {snippet}")
    joined = "\n".join(parts)
    if len(joined) > 3600:
        joined = joined[-3600:]
    return joined


def compact_thread(
    db: Session,
    user: Any,
    thread: AgentThread,
    *,
    force: bool = False,
    budget_tokens: int = CONTEXT_BUDGET_TOKENS,
) -> dict[str, Any]:
    """Compact older messages into ``thread.summary`` while keeping recent turns verbatim."""
    msgs = list_thread_messages(db, thread.id)
    stats = get_context_stats(db, thread, budget_tokens=budget_tokens)
    threshold = int(budget_tokens * COMPACT_THRESHOLD_RATIO)
    if not force and stats["usedTokens"] < threshold:
        return stats

    keep_count = KEEP_RECENT_MESSAGES if not force else min(4, max(0, len(msgs) - 1))
    if len(msgs) <= keep_count:
        return stats

    to_compact = msgs[:-keep_count] if keep_count > 0 else msgs
    if not to_compact:
        return stats

    transcript_lines: list[str] = []
    if thread.summary:
        transcript_lines.append(f"Previous summary:\n{thread.summary}")
    for m in to_compact:
        who = "User" if m.role == "user" else "Assistant"
        line = f"{who}: {m.content}"
        if m.tool_summary:
            line += f" (tools used: {m.tool_summary})"
        transcript_lines.append(line)
    transcript = "\n".join(transcript_lines)[:16_000]

    new_summary: str | None = None
    try:
        llm_res = complete(
            db,
            user,
            task="assistant",
            system_prompt=(
                "Summarize this career assistant conversation into compact factual bullet points. "
                "Preserve job titles, company names, job IDs, resume tailoring decisions, "
                "user preferences, and pending next steps. Keep under 350 words."
            ),
            prompt=transcript,
            temperature=0.1,
            max_tokens=700,
        )
        candidate = str(llm_res.get("content") or "").strip()
        if candidate:
            new_summary = candidate
    except (LlmRouterError, PrivacyLockError, Exception) as exc:  # noqa: BLE001 — fallback cleanly offline
        log.debug("thread_compact_llm_fallback err=%s", type(exc).__name__)

    if not new_summary:
        new_summary = _deterministic_compact_summary(thread.summary, to_compact)

    compact_ids = [m.id for m in to_compact]
    db.query(AgentMessage).filter(AgentMessage.id.in_(compact_ids)).delete(
        synchronize_session=False
    )
    thread.summary = new_summary
    thread.summary_tokens = estimate_tokens(new_summary)
    thread.updated_at = _utcnow()
    db.flush()
    return get_context_stats(db, thread, budget_tokens=budget_tokens, compacted=True)


def build_llm_history(
    db: Session,
    thread: AgentThread,
    *,
    budget_tokens: int = CONTEXT_BUDGET_TOKENS,
) -> list[dict[str, str]]:
    """Build chronological ``[{role, content}]`` history within ``budget_tokens``."""
    history: list[dict[str, str]] = []
    used = 0
    if thread.summary and thread.summary.strip():
        summary_msg = f"[Earlier conversation summary]\n{thread.summary.strip()}"
        history.append({"role": "assistant", "content": summary_msg})
        used += estimate_tokens(summary_msg)

    msgs = list_thread_messages(db, thread.id)
    # Walk from newest to oldest so recent turns always fit inside budget.
    kept_reversed: list[dict[str, str]] = []
    for m in reversed(msgs):
        body = m.content or ""
        if m.tool_summary and m.role == "assistant":
            body = f"{body}\n[Context: tools executed: {m.tool_summary}]".strip()
        tok = estimate_tokens(body)
        if used + tok > budget_tokens and kept_reversed:
            break
        kept_reversed.append({"role": m.role, "content": body})
        used += tok
    history.extend(reversed(kept_reversed))
    return history


def is_thread_idle(thread: AgentThread, *, idle_hours: int = REMOTE_IDLE_HOURS) -> bool:
    """True when ``thread`` has prior messages and has been idle longer than ``idle_hours``."""
    last = _as_utc(thread.last_message_at)
    if last is None:
        return False
    return (_utcnow() - last) >= timedelta(hours=idle_hours)
