"""Channel orchestration & poller lifecycle (Phase 4.3 / B3, B7).

Routes outbound approval cards and inbound tap / short-code decisions through
single-use StateStore CAS cards (:mod:`.cards`) and CIOS's single verified
submit path :func:`src.core.apply.submit_application`.

Security invariants:
- Per-user config comes from ``get_registry().get_plugin_config(db, user_id, "channels")``.
- Per-user bot/API secrets come from ``vault.get_secret(vault.channel_secret_name(...))``.
- Fail-closed inbound identity checks: unconfigured allowlists drop silently with
  ``not_configured``; mismatched senders emit an audit log
  (``channels.unauthorized_sender``) and drop cleanly.
- Zero cross-plugin imports.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ....core.apply import assert_agent_can_submit, record_browser_outcome, submit_application
from ....core.audit import write_audit
from ....core.channel_bridge import (
    build_whatsapp_browser_transport,
    format_input_request_prompt,
    invoke_channel_chat,
    invoke_channel_input_request_action,
    invoke_channel_thread_action,
    resolve_live_browser_session,
    run_validated_submit,
)
from ....core.database import SessionLocal
from ....core.event_bus import subscribe
from ....core.plugins import UnknownPluginError, get_registry
from ....core.redaction import redact_text
from ....core.state_store import StateStore, get_state_store
from ....core.storage import document_artifact_key, get_artifact_storage
from ....core.vault import channel_secret_name, get_secret
from ....models.models import (
    AgentInputRequest,
    Application,
    ChannelCursor,
    ConfigEntry,
    Job,
    Resume,
    User,
)
from . import cards as card_store
from .telegram import (
    TelegramTransport,
    acquire_poller_lease,
    release_poller_lease,
    renew_poller_lease,
    scrub_telegram_secrets,
)
from .whatsapp_gateway import (
    WhatsAppGateway,
    get_whatsapp_gateway,
    normalise_jid,
    parse_whatsapp_command,
)

logger = logging.getLogger(__name__)

APPROVE_ACTION = card_store.APPROVE_ACTION
REJECT_ACTION = card_store.REJECT_ACTION

UNKNOWN_APPLICATION = "unknown_application"
NOT_PENDING_SUBMIT = "not_pending_submit"
BAD_PAYLOAD = "bad_payload"

_SUBMITTABLE_STATUSES = (
    "ready-to-submit",
    "pending-approval",
    "waiting-for-user",
)


def _prepare_channel_screenshots(
    shots: list[Path],
    *,
    company: str,
    role: str,
    short_code: str = "",
) -> tuple[list[Path], list[str]]:
    """Slice ultra-tall full-page captures into sharp <=1280px tiles for Telegram."""
    prepared: list[Path] = []
    if not shots:
        return [], []
    try:
        from PIL import Image
    except ImportError:
        prepared = list(shots)
    else:
        max_album = 8
        for shot in shots:
            try:
                with Image.open(shot) as im:
                    w, h = im.size
                    if w <= 0 or (h <= 1350 and h <= int(w * 1.3)):
                        prepared.append(shot)
                        continue
                    rgb = im.convert("RGB") if im.mode not in ("RGB", "RGBA") else im
                    tile_dir = shot.parent / "_tiles"
                    tile_dir.mkdir(parents=True, exist_ok=True)
                    overlap = 90
                    max_tile_h = max(700, min(1240, w))
                    step = max(300, max_tile_h - overlap)
                    starts = list(range(0, max(1, h - overlap), step))
                    if len(starts) > 6:
                        step = max(300, (h - overlap + 5) // 6)
                        starts = list(range(0, max(1, h - overlap), step))[:6]
                    for idx, top in enumerate(starts):
                        bottom = h if idx == len(starts) - 1 else min(h, top + step + overlap)
                        if bottom - top < 120 and idx > 0:
                            continue
                        tile = rgb.crop((0, top, w, bottom))
                        out_path = tile_dir / f"{shot.stem}_p{idx + 1}.png"
                        tile.save(out_path, format="PNG", optimize=True)
                        prepared.append(out_path)
                        if len(prepared) >= max_album:
                            break
            except Exception:  # noqa: BLE001 — fall back to original screenshot
                prepared.append(shot)
            if len(prepared) >= max_album:
                break
    code_suffix = f" [Code: {short_code}]" if short_code else ""
    if len(prepared) == 1:
        return prepared, [f"{role} at {company}{code_suffix}"]
    return prepared, [
        (
            f"Final review · {company} — {role}{code_suffix}"
            if idx == len(prepared) - 1
            else f"Page {idx + 1}/{len(prepared)} · {company}{code_suffix}"
        )
        for idx in range(len(prepared))
    ]


class _Locks:
    """Per-application asyncio locks shared across dispatcher instances."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def get(self, app_id: str) -> asyncio.Lock:
        lock = self._locks.get(app_id)
        if lock is None:
            lock = self._locks[app_id] = asyncio.Lock()
        return lock


_LOCKS = _Locks()


def _cfg_get(cfg: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in cfg and cfg[key] is not None:
            return cfg[key]
    return default


def _format_salary(job: Job | None) -> str | None:
    if job is None or not job.salary_disclosed:
        return None
    if job.salary_min is None and job.salary_max is None:
        return None
    currency = f"{job.salary_currency} " if job.salary_currency else ""
    if job.salary_min is not None and job.salary_max is not None:
        return f"{currency}{job.salary_min} - {job.salary_max}"
    bound = job.salary_min if job.salary_min is not None else job.salary_max
    return f"{currency}{bound}"


def _extract_telegram_sender(update: dict[str, Any]) -> tuple[str | None, str | None, str | None, str | None, str | None]:
    """Return ``(sender_id, chat_id, callback_data, callback_query_id, text)``."""
    query = update.get("callback_query")
    if isinstance(query, dict):
        from_obj = query.get("from")
        sender = str(from_obj["id"]) if isinstance(from_obj, dict) and from_obj.get("id") is not None else None
        msg = query.get("message")
        chat = msg.get("chat") if isinstance(msg, dict) else None
        chat_id = str(chat["id"]) if isinstance(chat, dict) and chat.get("id") is not None else None
        data = query.get("data") if isinstance(query.get("data"), str) else None
        qid = str(query["id"]) if query.get("id") is not None else None
        return sender, chat_id, data, qid, None

    msg = update.get("message")
    if isinstance(msg, dict):
        from_obj = msg.get("from")
        sender = str(from_obj["id"]) if isinstance(from_obj, dict) and from_obj.get("id") is not None else None
        chat = msg.get("chat")
        chat_id = str(chat["id"]) if isinstance(chat, dict) and chat.get("id") is not None else None
        text = msg.get("text") if isinstance(msg.get("text"), str) else None
        return sender, chat_id, None, None, text

    return None, None, None, None, None


def _extract_whatsapp_sender(msg: dict[str, Any]) -> tuple[str | None, str | None]:
    sender = (
        msg.get("from")
        or msg.get("sender")
        or msg.get("sender_jid")
        or msg.get("remote_jid")
        or msg.get("chat_id")
    )
    text = msg.get("text") or msg.get("body")
    return normalise_jid(sender), (str(text) if isinstance(text, str) else None)


def _outcome_text(result: dict[str, Any]) -> str:
    if result.get("ok"):
        action = result.get("action")
        if action == "rejected":
            return "Rejected — no submission made."
        return "Approved and submitted."
    reason = result.get("reason") or "failed"
    if reason == "no_live_session":
        return str(
            result.get("detail")
            or "No live browser session is open — open the app to review and submit in browser."
        )
    return f"Action declined ({reason})."


def _load_channel_cursor(db: Session, user_id: str, channel: str) -> str | None:
    row = (
        db.query(ChannelCursor)
        .filter(ChannelCursor.user_id == str(user_id), ChannelCursor.channel == str(channel))
        .first()
    )
    if row is not None and row.cursor_value != "":
        return str(row.cursor_value)
    return None


def _save_channel_cursor(db: Session, user_id: str, channel: str, value: str) -> None:
    uid = str(user_id)
    ch = str(channel)[:32]
    val = str(value)
    row = (
        db.query(ChannelCursor)
        .filter(ChannelCursor.user_id == uid, ChannelCursor.channel == ch)
        .first()
    )
    if row is None:
        db.add(ChannelCursor(user_id=uid, channel=ch, cursor_value=val))
    else:
        row.cursor_value = val
    db.commit()


def _store_confirmation_screenshot(
    user_id: str,
    application_id: str,
    screenshot_bytes: bytes | None,
) -> str | None:
    if not screenshot_bytes or not application_id:
        return None
    try:
        key = document_artifact_key(
            str(user_id),
            "confirmations",
            str(application_id),
            f"confirm-{uuid.uuid4().hex[:8]}.png",
        )
        get_artifact_storage().put(key, bytes(screenshot_bytes), content_type="image/png")
        return key
    except (OSError, ValueError, NotImplementedError) as exc:
        logger.warning("channels_confirmation_screenshot_failed err=%s", type(exc).__name__)
        return None


def _split_channel_message(text: str, max_chars: int = 3800) -> list[str]:
    """Split a long assistant reply into Telegram/WhatsApp-safe chunks."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]
    chunks: list[str] = []
    remaining = cleaned
    while len(remaining) > max_chars:
        cut = remaining.rfind("\n", 0, max_chars)
        if cut < max_chars // 2:
            cut = remaining.rfind(" ", 0, max_chars)
        if cut <= 0:
            cut = max_chars
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _format_agent_reply(result: dict[str, Any]) -> str:
    """Render an ``AgentRunner`` result cleanly for Telegram/WhatsApp chat."""
    reply = str(result.get("reply") or "").strip()
    cards = result.get("cards")
    if isinstance(cards, list) and cards:
        lines: list[str] = []
        for card in cards[:5]:
            if not isinstance(card, dict):
                continue
            title = str(card.get("title") or card.get("label") or "").strip()
            subtitle = str(card.get("subtitle") or card.get("company") or "").strip()
            if title and subtitle:
                lines.append(f"- {title} ({subtitle})")
            elif title:
                lines.append(f"- {title}")
        if lines and not any(line[2:] in reply for line in lines):
            reply = f"{reply}\n\n" + "\n".join(lines) if reply else "\n".join(lines)
    return scrub_telegram_secrets(reply) if reply else "Done."


class ChannelDispatcher:
    """Routes outbound approval cards, inbound decisions, and remote CIOS agent chat."""

    def __init__(
        self,
        *,
        store: StateStore | None = None,
        ttl_s: int = card_store.DEFAULT_TTL_S,
        telegram_transport: TelegramTransport | None = None,
        whatsapp_gateway: WhatsAppGateway | None = None,
        chat_handler: Any | None = None,
    ) -> None:
        self.store = store
        self.ttl_s = ttl_s
        self._telegram_override = telegram_transport
        self._whatsapp_override = whatsapp_gateway
        self._chat_handler = chat_handler

    def _get_store(self) -> StateStore:
        return self.store or get_state_store()

    def load_user_config(self, db: Session, user_id: str) -> dict[str, Any]:
        uid = str(user_id)
        try:
            return dict(get_registry().get_plugin_config(db, uid, "channels"))
        except UnknownPluginError:
            row = (
                db.query(ConfigEntry)
                .filter(
                    ConfigEntry.user_id == uid,
                    ConfigEntry.plugin_id == "channels",
                    ConfigEntry.key == "config",
                )
                .first()
            )
            return dict(row.value) if row and isinstance(row.value, dict) else {}

    def build_telegram_transport(self, db: Session, user_id: str) -> TelegramTransport:
        if self._telegram_override is not None:
            return self._telegram_override
        uid = str(user_id)
        cfg = self.load_user_config(db, uid)
        token = get_secret(channel_secret_name(uid, "telegram"))
        allowed_uid = _cfg_get(
            cfg,
            "allowed_telegram_user_id",
            "allowedTelegramUserId",
            "telegramAllowedUserId",
        )
        chat_id = _cfg_get(cfg, "telegram_chat_id", "telegramChatId", "chat_id")
        return TelegramTransport(
            token=token,
            allowed_user_id=allowed_uid,
            chat_id=chat_id,
            user_id=uid,
        )

    def build_whatsapp_gateway(self, db: Session, user_id: str) -> WhatsAppGateway:
        if self._whatsapp_override is not None:
            return self._whatsapp_override
        uid = str(user_id)
        cfg = self.load_user_config(db, uid)
        adapter_name = str(
            _cfg_get(cfg, "whatsapp_adapter", "whatsappAdapter", default="playwright")
        ).strip().lower()
        owner_jid = _cfg_get(
            cfg,
            "allowed_whatsapp_jid",
            "allowedWhatsAppJid",
            "whatsappOwnerJid",
            "owner_jid",
        )
        if adapter_name == "meta_cloud":
            token = (
                get_secret(channel_secret_name(uid, "meta_cloud"))
                or get_secret(channel_secret_name(uid, "whatsapp"))
            )
            phone_number_id = _cfg_get(
                cfg,
                "whatsapp_phone_number_id",
                "whatsappPhoneNumberId",
                "phone_number_id",
            )
            return get_whatsapp_gateway(
                "meta_cloud",
                access_token=token,
                phone_number_id=phone_number_id,
                allowed_whatsapp_jid=owner_jid,
                user_id=uid,
            )
        transport = build_whatsapp_browser_transport(
            user_id=uid,
            owner_jid=owner_jid,
            store=self._get_store(),
        )
        return get_whatsapp_gateway(
            "playwright",
            allowed_whatsapp_jid=owner_jid,
            user_id=uid,
            store=self._get_store(),
            transport=transport,
        )

    def _audit_unauthorized(
        self,
        db: Session,
        user_id: str,
        *,
        channel: str,
        sender_id: str | None,
    ) -> dict[str, Any]:
        logger.warning(
            "channels_unauthorized_sender user_id=%s channel=%s sender=%s",
            user_id,
            channel,
            sender_id or "missing",
        )
        write_audit(
            db,
            actor=f"channel:{channel}",
            action="channels.unauthorized_sender",
            entity_type="channel",
            entity_id=str(user_id),
            user_id=str(user_id),
            details={
                "channel": channel,
                "sender_id": str(sender_id) if sender_id is not None else None,
            },
        )
        db.commit()
        return {"ok": False, "reason": "unauthorized_sender", "dropped": True}

    def _check_inbound_sender(
        self,
        db: Session,
        user_id: str,
        *,
        channel: str,
        sender_id: str | None,
    ) -> dict[str, Any] | None:
        if channel == "telegram":
            tg = self.build_telegram_transport(db, user_id)
            if not tg.configured:
                return {"ok": False, "reason": "not_configured", "dropped": True}
            if not tg.is_allowed(sender_id):
                return self._audit_unauthorized(db, user_id, channel="telegram", sender_id=sender_id)
            return None
        if channel == "whatsapp":
            wa = self.build_whatsapp_gateway(db, user_id)
            if not wa.configured:
                return {"ok": False, "reason": "not_configured", "dropped": True}
            if not wa.is_allowed(sender_id):
                return self._audit_unauthorized(db, user_id, channel="whatsapp", sender_id=sender_id)
            return None
        return None

    async def propose(
        self,
        db: Session,
        user: Any,
        application_id: str,
        *,
        reason: str | None = None,
        channel: str | None = None,
    ) -> dict[str, Any]:
        """Mint a single-use approval card for ``application_id`` and send via configured channels."""
        uid = str(user.id)
        app = (
            db.query(Application)
            .filter(
                Application.id == str(application_id),
                Application.user_id == uid,
                Application.deleted_at.is_(None),
            )
            .first()
        )
        if app is None:
            return {"ok": False, "reason": UNKNOWN_APPLICATION}
        if app.status not in _SUBMITTABLE_STATUSES:
            return {"ok": False, "reason": NOT_PENDING_SUBMIT, "status": app.status}

        job = app.job or db.query(Job).filter(Job.id == app.job_id).first()
        company = job.company if job else "Unknown company"
        role = job.title if job else "Unknown role"
        location = job.location if job else None
        work_mode = "Remote" if (job and job.remote) else (job.job_type if job else None)
        posted = job.posted_at.date().isoformat() if (job and job.posted_at) else None
        salary = _format_salary(job)
        description = job.description if job else None
        job_url = job.url if job else None

        card = card_store.create_card(
            app.id,
            user_id=uid,
            company=company,
            role=role,
            status=app.status,
            reason=reason,
            location=location,
            salary=salary,
            work_mode=work_mode,
            posted=posted,
            description=description,
            job_url=job_url,
            ttl_s=self.ttl_s,
            store=self._get_store(),
            db=db,
            channel=str(channel or "auto"),
        )

        cfg = self.load_user_config(db, uid)
        pref = str(channel or _cfg_get(cfg, "default_channel", "defaultChannel", default="auto")).strip().lower()
        tg = self.build_telegram_transport(db, uid)
        wa = self.build_whatsapp_gateway(db, uid)

        tg_target = tg.chat_id or tg.allowed_user_id
        tg_ready = tg.configured and tg_target is not None
        wa_target = getattr(wa, "chat_id", None) or getattr(wa, "owner_jid", None)
        wa_ready = wa.configured and bool(wa_target)

        send_tg = tg_ready and pref in ("auto", "telegram")
        send_wa = wa_ready and pref in ("auto", "whatsapp")
        if pref == "auto" and tg_ready and wa_ready:
            default_pref = str(_cfg_get(cfg, "default_channel", "defaultChannel", default="auto")).strip().lower()
            if default_pref == "telegram":
                send_wa = False
            elif default_pref == "whatsapp":
                send_tg = False

        if not send_tg and not send_wa:
            return {"ok": False, "reason": "not_configured", "card": card, "channels": {}}

        channel_results: dict[str, Any] = {}
        if send_tg and tg_target is not None:
            storage = get_artifact_storage()
            if app.confirmation_screenshot_key:
                try:
                    shot_path = storage.local_path(app.confirmation_screenshot_key)
                    if shot_path.is_file():
                        tiles, captions = _prepare_channel_screenshots(
                            [shot_path],
                            company=company,
                            role=role,
                            short_code=str(card.get("short_code") or ""),
                        )
                        if len(tiles) > 1 and hasattr(tg, "send_media_group"):
                            media_paths: list[str | Path] = list(tiles)
                            await tg.send_media_group(tg_target, media_paths, captions=captions)
                        elif tiles:
                            await tg.send_photo(tg_target, tiles[0], caption=captions[0])
                except Exception as exc:  # noqa: BLE001
                    logger.debug("channels_propose_photo_skipped err=%s", type(exc).__name__)
            if app.resume_id:
                try:
                    resume_row = (
                        db.query(Resume)
                        .filter(Resume.id == app.resume_id, Resume.user_id == uid)
                        .first()
                    )
                    pdf_key = getattr(resume_row, "pdf_artifact_key", None) if resume_row else None
                    if pdf_key:
                        pdf_path = storage.local_path(pdf_key)
                        if pdf_path.is_file():
                            await tg.send_document(
                                tg_target,
                                pdf_path,
                                caption=f"Tailored resume — {role} at {company}",
                            )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("channels_propose_doc_skipped err=%s", type(exc).__name__)
            tg_res = await tg.send(
                tg_target,
                card_store.render_card(card),
                reply_markup=card_store.render_keyboard(card),
            )
            channel_results["telegram"] = tg_res
            if tg_res.get("ok") and isinstance(tg_res.get("result"), dict):
                msg_id = tg_res["result"].get("message_id")
                if msg_id is not None:
                    card_store.set_message_id(
                        card["nonce"], str(msg_id), store=self._get_store(), db=db
                    )
                    card["provider_message_id"] = str(msg_id)

        if send_wa and wa_target is not None:
            wa_res = await wa.send_text(str(wa_target), card_store.render_whatsapp_card(card))
            channel_results["whatsapp"] = wa_res

        any_ok = any(bool(res.get("ok")) for res in channel_results.values())
        write_audit(
            db,
            actor=f"user:{uid}",
            action="channels.card_proposed",
            entity_type="application",
            entity_id=app.id,
            user_id=uid,
            details={
                "short_code": card.get("short_code"),
                "channels": list(channel_results.keys()),
                "ok": any_ok,
            },
        )
        db.commit()

        out: dict[str, Any] = {
            "ok": any_ok,
            "card": card,
            "channels": channel_results,
        }
        if not any_ok:
            first: dict[str, Any] = next(iter(channel_results.values()), {})
            out["reason"] = first.get("reason") or "send_failed"
        return out

    async def broadcast_notice(
        self,
        db: Session,
        user: Any,
        notice_type: str,
        card: dict[str, Any],
        *,
        detail: str | None = None,
    ) -> dict[str, Any]:
        """Broadcast a non-sensitive lifecycle status notice across configured channels."""
        uid = str(user.id)
        results: dict[str, Any] = {}
        notice_text = card_store.render_whatsapp_notice(notice_type, card, detail=detail)
        tg = self.build_telegram_transport(db, uid)
        if tg.configured and tg.chat_id is not None:
            try:
                results["telegram"] = await tg.send(tg.chat_id, notice_text, parse_mode=None)
            except Exception as exc:  # noqa: BLE001
                results["telegram"] = {"ok": False, "reason": type(exc).__name__}
        wa = self.build_whatsapp_gateway(db, uid)
        wa_target = self.load_user_config(db, uid).get("whatsapp_owner_jid") or getattr(wa, "owner_jid", None)
        if wa.configured and wa_target:
            try:
                results["whatsapp"] = await wa.send_text(str(wa_target), notice_text)
            except Exception as exc:  # noqa: BLE001
                results["whatsapp"] = {"ok": False, "reason": type(exc).__name__}
        return results

    async def notify_input_request(
        self,
        db: Session,
        user: Any,
        *,
        request_id: str,
        questions: list[dict[str, Any]],
        app_label: str | None = None,
        channel: str | None = None,
    ) -> dict[str, Any]:
        """Deliver a pending screening Q&A prompt to configured channels and mark ``channel_notified``."""
        uid = str(user.id)
        cfg = self.load_user_config(db, uid)
        pref = str(
            channel or _cfg_get(cfg, "default_channel", "defaultChannel", default="auto")
        ).strip().lower()
        tg = self.build_telegram_transport(db, uid)
        wa = self.build_whatsapp_gateway(db, uid)

        tg_target = tg.chat_id or tg.allowed_user_id
        tg_ready = tg.configured and tg_target is not None
        wa_target = getattr(wa, "chat_id", None) or getattr(wa, "owner_jid", None)
        wa_ready = wa.configured and bool(wa_target)

        send_tg = tg_ready and pref in ("auto", "telegram")
        send_wa = wa_ready and pref in ("auto", "whatsapp")
        if pref == "auto" and tg_ready and wa_ready:
            default_pref = str(
                _cfg_get(cfg, "default_channel", "defaultChannel", default="auto")
            ).strip().lower()
            if default_pref == "telegram":
                send_wa = False
            elif default_pref == "whatsapp":
                send_tg = False

        if not send_tg and not send_wa:
            return {"ok": False, "reason": "not_configured", "notified": False, "channels": {}}

        prompt = scrub_telegram_secrets(
            format_input_request_prompt(questions, app_label=app_label)
        )
        channel_results: dict[str, Any] = {}
        if send_tg and tg_target is not None:
            channel_results["telegram"] = await tg.send(tg_target, prompt, parse_mode=None)
        if send_wa and wa_target is not None:
            channel_results["whatsapp"] = await wa.send_text(str(wa_target), prompt)

        any_ok = any(bool(res.get("ok")) for res in channel_results.values())
        if any_ok and request_id:
            row = (
                db.query(AgentInputRequest)
                .filter(
                    AgentInputRequest.id == str(request_id),
                    AgentInputRequest.user_id == uid,
                )
                .first()
            )
            if row is not None and not bool(row.channel_notified):
                row.channel_notified = True
                db.commit()
        return {"ok": any_ok, "notified": any_ok, "channels": channel_results}

    async def flush_unnotified_input_requests(self, db: Session, user: Any) -> int:
        """Push any pending ``AgentInputRequest`` rows with ``channel_notified=False``."""
        uid = str(user.id)
        rows = (
            db.query(AgentInputRequest)
            .filter(
                AgentInputRequest.user_id == uid,
                AgentInputRequest.status == "pending",
                AgentInputRequest.channel_notified.is_(False),
            )
            .order_by(AgentInputRequest.created_at.asc())
            .all()
        )
        sent_count = 0
        for req in rows:
            company = ""
            if req.job_id:
                job = db.query(Job).filter(Job.id == req.job_id).first()
                company = (job.company if job else "") or ""
            app_label = " — ".join(
                p for p in (company, req.job_title or "") if p
            ) or "Application"
            res = await self.notify_input_request(
                db,
                user,
                request_id=req.id,
                questions=list(req.questions or []),
                app_label=app_label,
            )
            if res.get("notified"):
                sent_count += 1
        return sent_count

    async def handle_tap(
        self,
        db: Session,
        user: Any,
        callback_data: str,
        *,
        sender_id: str | None = None,
        channel: str = "telegram",
    ) -> dict[str, Any]:
        """Process ``ap:<nonce>`` or ``rj:<nonce>`` with CAS protection & verified submit."""
        uid = str(user.id)
        if sender_id is not None:
            denied = self._check_inbound_sender(db, uid, channel=channel, sender_id=sender_id)
            if denied is not None:
                return denied

        action, _, nonce = (callback_data or "").partition(":")
        if not nonce or action not in (APPROVE_ACTION, REJECT_ACTION):
            return {"ok": False, "reason": BAD_PAYLOAD}

        st = self._get_store()
        preview = card_store.get_card(nonce, store=st, db=db)
        if preview is None or preview.get("user_id") != uid:
            return {"ok": False, "reason": card_store.UNKNOWN_NONCE}

        if action == REJECT_ACTION:
            consumed, err = card_store.consume_card(nonce, user_id=uid, store=st, db=db)
            if err is not None or consumed is None:
                return {"ok": False, "reason": err or card_store.UNKNOWN_NONCE}
            card_store.set_card_outcome(nonce, "rejected", store=st, db=db)
            app_id = str(consumed.get("application_id") or "")
            write_audit(
                db,
                actor=f"user:{uid}",
                action="channels.card_rejected",
                entity_type="application",
                entity_id=app_id,
                user_id=uid,
                details={
                    "channel": channel,
                    "short_code": consumed.get("short_code"),
                },
            )
            db.commit()
            return {"ok": True, "action": "rejected", "application_id": app_id}

        app_id = str(preview.get("application_id") or "")
        if not app_id:
            return {"ok": False, "reason": card_store.UNKNOWN_NONCE}

        async with _LOCKS.get(app_id):
            # Re-check card state BEFORE app.status inside the lock: if a
            # concurrent tap just consumed this nonce and submitted the app,
            # the losing tap must report already_consumed (not not_pending_submit).
            current_card = card_store.get_card(nonce, store=st, db=db)
            if current_card is None or current_card.get("user_id") != uid:
                return {"ok": False, "reason": card_store.UNKNOWN_NONCE}
            if current_card.get("consumed_at"):
                return {"ok": False, "reason": card_store.ALREADY_CONSUMED}

            app = (
                db.query(Application)
                .filter(
                    Application.id == app_id,
                    Application.user_id == uid,
                    Application.deleted_at.is_(None),
                )
                .first()
            )
            if app is None:
                return {"ok": False, "reason": UNKNOWN_APPLICATION}
            if app.status not in _SUBMITTABLE_STATUSES:
                return {"ok": False, "reason": NOT_PENDING_SUBMIT, "status": app.status}

            # Re-check blocking rules BEFORE consuming the card or submitting.
            try:
                assert_agent_can_submit(db, user, app)
            except HTTPException as exc:
                return {
                    "ok": False,
                    "application_id": app.id,
                    "reason": f"http_{exc.status_code}",
                    "detail": redact_text(str(exc.detail)),
                }

            # Require a live browser session for real verified submission.
            session = resolve_live_browser_session(app.id, uid)
            if session is None:
                return {
                    "ok": False,
                    "application_id": app.id,
                    "reason": "no_live_session",
                    "detail": (
                        "No live browser session is open for this application — "
                        "open the app to review and submit in browser."
                    ),
                }

            consumed, err = card_store.consume_card(nonce, user_id=uid, store=st, db=db)
            if err is not None or consumed is None:
                return {"ok": False, "reason": err or card_store.UNKNOWN_NONCE}

            try:
                confirmed, clean_receipt, shot_bytes = run_validated_submit(session)
                shot_key = _store_confirmation_screenshot(uid, app.id, shot_bytes)
                if not confirmed:
                    outcome = (
                        "waiting-for-user"
                        if (clean_receipt or {}).get("outcome") == "waiting-for-user"
                        else "submission-unknown"
                    )
                    reason = str(
                        (clean_receipt or {}).get("reason")
                        or "Submission outcome could not be verified — check the portal."
                    )
                    record_browser_outcome(
                        db,
                        user=user,
                        application=app,
                        outcome=outcome,
                        submission_receipt=clean_receipt,
                        confirmation_screenshot_key=shot_key,
                        reason=reason,
                    )
                    card_store.set_card_outcome(nonce, outcome, store=st, db=db)
                    return {
                        "ok": False,
                        "application_id": app.id,
                        "reason": outcome,
                        "status": app.status,
                        "detail": redact_text(reason),
                    }
                submitted = submit_application(
                    db,
                    user=user,
                    application=app,
                    submitted_by="agent",
                    submission_receipt=clean_receipt,
                    confirmation_screenshot_key=shot_key,
                )
            except HTTPException as exc:
                card_store.set_card_outcome(nonce, "failed", store=st, db=db)
                return {
                    "ok": False,
                    "application_id": app.id,
                    "reason": f"http_{exc.status_code}",
                    "detail": redact_text(str(exc.detail)),
                }
            except Exception as exc:  # noqa: BLE001
                card_store.set_card_outcome(nonce, "failed", store=st, db=db)
                return {
                    "ok": False,
                    "application_id": app.id,
                    "reason": "submit_failed",
                    "detail": redact_text(type(exc).__name__),
                }

            card_store.set_card_outcome(nonce, "approved", store=st, db=db)
            write_audit(
                db,
                actor=f"user:{uid}",
                action="channels.card_approved",
                entity_type="application",
                entity_id=submitted.id,
                user_id=uid,
                details={
                    "channel": channel,
                    "short_code": consumed.get("short_code"),
                    "status": submitted.status,
                },
            )
            db.commit()
            return {
                "ok": True,
                "action": "approved",
                "application_id": submitted.id,
                "status": submitted.status,
            }

    def _render_status_menu(
        self,
        db: Session,
        user: Any,
        *,
        channel: str,
    ) -> tuple[str, dict[str, Any] | None]:
        uid = str(user.id)
        inspect = invoke_channel_thread_action(db, user, "inspect", channel=channel) or {}
        th = inspect.get("thread") if isinstance(inspect.get("thread"), dict) else None
        if th:
            chat_line = (
                f"Active chat: \"{th.get('title') or 'New chat'}\" "
                f"({int(th.get('messageCount') or 0)} msgs · "
                f"{int(th.get('fillPct') or 0)}% context)"
            )
            if inspect.get("isIdle"):
                chat_line += " [idle >12h]"
        else:
            chat_line = "Active chat: none yet (your next message starts a fresh chat)."

        apps = (
            db.query(Application, Job)
            .outerjoin(Job, Job.id == Application.job_id)
            .filter(Application.user_id == uid, Application.deleted_at.is_(None))
            .order_by(Application.updated_at.desc())
            .limit(5)
            .all()
        )
        lines = [chat_line, ""]
        if apps:
            lines.append(f"Recent applications ({len(apps)}):")
            for app_row, job_row in apps:
                title = (job_row.title if job_row else None) or "Untitled role"
                company = (job_row.company if job_row else None) or ""
                label = f"{title} at {company}".strip() if company else title
                lines.append(f"• {label} — {app_row.status}")
        else:
            lines.append("Applications: none tracked yet.")
        q_info = invoke_channel_input_request_action(db, user, "list") or {}
        pending_q_count = int(q_info.get("pendingQuestionCount") or 0)
        if pending_q_count > 0:
            lines.append("")
            lines.append(
                f"Pending screening questions ({pending_q_count} waiting): "
                "send /questions to view and /answer <num> <text> to reply."
            )
        lines.append("")
        lines.append("Commands: /new · /chats · /questions · /clear · /compact · /apps")

        markup = None
        if channel == "telegram":
            keyboard = [
                [
                    {"text": "Show Applications", "callback_data": "th:apps"},
                    {"text": "New Chat", "callback_data": "th:new_now"},
                ],
                [
                    {"text": "Recent Chats", "callback_data": "th:list"},
                    {"text": "Clear Chat", "callback_data": "th:clear"},
                ],
            ]
            if pending_q_count > 0:
                keyboard.insert(
                    0,
                    [
                        {
                            "text": f"Screening Questions ({pending_q_count})",
                            "callback_data": "th:questions",
                        }
                    ],
                )
            markup = {"inline_keyboard": keyboard}
        return "\n".join(lines), markup

    def _render_pending_questions(
        self,
        db: Session,
        user: Any,
        *,
        channel: str,
    ) -> tuple[str, dict[str, Any] | None]:
        res = invoke_channel_input_request_action(db, user, "list") or {}
        raw_qs = res.get("questions")
        questions: list[dict[str, Any]] = raw_qs if isinstance(raw_qs, list) else []
        if not questions:
            return "No pending screening questions right now.", None
        lines = [f"Pending screening questions ({len(questions)}):"]
        for item in questions:
            num = int(item.get("num") or 0)
            title = str(item.get("jobTitle") or "Application")
            label = str(item.get("label") or "")
            tag = "[Required]" if item.get("required", True) else "[Optional]"
            entry = f"{num}. {tag} [{title}] {label}"
            opts = item.get("options") or []
            if isinstance(opts, list) and opts:
                shown = ", ".join(str(o) for o in opts[:6])
                entry += f" (Options: {shown})"
            lines.append(entry)
        lines.append("")
        lines.append("Reply /answer <number> <your answer> to answer a question.")
        _ = channel
        return "\n".join(lines), None

    def _render_thread_list(
        self,
        db: Session,
        user: Any,
        *,
        channel: str,
    ) -> tuple[str, dict[str, Any] | None]:
        res = invoke_channel_thread_action(db, user, "list", channel=channel) or {}
        threads = res.get("threads") if isinstance(res.get("threads"), list) else []
        if not threads:
            return "No saved conversations yet. Send a message or /new to start one.", None
        lines = ["Recent conversations:"]
        buttons: list[list[dict[str, str]]] = []
        for idx, item in enumerate(threads, start=1):
            marker = " (active)" if item.get("isActive") else ""
            title = str(item.get("title") or "New chat")
            count = int(item.get("messageCount") or 0)
            lines.append(f"{idx}. {title}{marker} — {count} msgs")
            if channel == "telegram" and item.get("id"):
                buttons.append([{"text": f"{idx}. {title[:36]}", "callback_data": f"th:sw:{item['id']}"}])
        lines.append("\nReply /switch <number> or /new to start a fresh chat.")
        if channel == "telegram":
            buttons.append([{"text": "+ Start New Chat", "callback_data": "th:new_now"}])
            return "\n".join(lines), {"inline_keyboard": buttons}
        return "\n".join(lines), None

    def _handle_thread_callback(
        self,
        db: Session,
        user: Any,
        callback_data: str,
        *,
        channel: str,
        sender_id: str | None,
    ) -> dict[str, Any]:
        uid = str(user.id)
        store = self._get_store()
        pending_key = f"channels:pending_msg:{channel}:{uid}"
        run_key = f"channels:chat_run:{channel}:{uid}"
        parts = callback_data.split(":", 2)
        op = parts[1] if len(parts) > 1 else ""
        arg = parts[2] if len(parts) > 2 else ""

        if op == "cont":
            pending = store.get(pending_key)
            store.delete(pending_key)
            if isinstance(pending, str) and pending.strip():
                return self._run_agent_chat_turn(
                    db, user, pending, channel=channel, sender_id=sender_id, skip_idle_check=True
                )
            return {"ok": True, "action": "thread_continue", "reply": "Continuing your active conversation."}
        if op == "new_run":
            pending = store.get(pending_key)
            store.delete(pending_key)
            store.delete(run_key)
            invoke_channel_thread_action(db, user, "new", channel=channel)
            if isinstance(pending, str) and pending.strip():
                return self._run_agent_chat_turn(
                    db, user, pending, channel=channel, sender_id=sender_id, skip_idle_check=True
                )
            return {"ok": True, "action": "agent_chat_reset", "reply": "Started a new CIOS assistant conversation."}
        if op == "new_now":
            store.delete(pending_key)
            store.delete(run_key)
            invoke_channel_thread_action(db, user, "new", channel=channel)
            return {"ok": True, "action": "agent_chat_reset", "reply": "Started a new CIOS assistant conversation."}
        if op == "apps":
            return self._run_agent_chat_turn(
                db, user, "Show my applications", channel=channel, sender_id=sender_id, skip_idle_check=True
            )
        if op == "list":
            reply, markup = self._render_thread_list(db, user, channel=channel)
            return {"ok": True, "action": "thread_list", "reply": reply, "reply_markup": markup}
        if op == "questions":
            reply, markup = self._render_pending_questions(db, user, channel=channel)
            return {
                "ok": True,
                "action": "screening_questions",
                "reply": reply,
                "reply_markup": markup,
            }
        if op == "clear":
            store.delete(run_key)
            invoke_channel_thread_action(db, user, "clear", channel=channel)
            return {"ok": True, "action": "thread_clear", "reply": "Cleared the current conversation context."}
        if op == "sw" and arg:
            res = invoke_channel_thread_action(db, user, "switch", channel=channel, thread_id=arg) or {}
            if res.get("ok") and isinstance(res.get("thread"), dict):
                store.delete(run_key)
                title = res["thread"].get("title") or "New chat"
                return {"ok": True, "action": "thread_switch", "reply": f'Switched active chat to "{title}".'}
            return {"ok": False, "action": "thread_switch", "reply": "Could not find that conversation."}
        return {"ok": False, "reason": BAD_PAYLOAD, "reply": "Unknown chat action."}

    def _run_agent_chat_turn(
        self,
        db: Session,
        user: Any,
        text: str,
        *,
        channel: str,
        sender_id: str | None,
        skip_idle_check: bool = False,
    ) -> dict[str, Any]:
        """Forward an allowlisted remote chat message into the full CIOS assistant."""
        cleaned = str(text or "").strip()
        if not cleaned:
            return {"ok": True, "ignored": True}
        uid = str(user.id)
        store = self._get_store()
        run_key = f"channels:chat_run:{channel}:{uid}"
        pending_key = f"channels:pending_msg:{channel}:{uid}"

        tokens = cleaned.split()
        cmd = tokens[0].lower()

        if cmd in {"/start", "/status"}:
            reply, markup = self._render_status_menu(db, user, channel=channel)
            return {
                "ok": True,
                "action": "channel_status",
                "channel": channel,
                "reply": reply,
                "reply_markup": markup,
            }
        if cmd in {"/new", "/reset"}:
            pending = store.get(pending_key)
            store.delete(pending_key)
            store.delete(run_key)
            if self._chat_handler is None:
                invoke_channel_thread_action(db, user, "new", channel=channel)
            if isinstance(pending, str) and pending.strip():
                res = self._run_agent_chat_turn(
                    db, user, pending, channel=channel, sender_id=sender_id, skip_idle_check=True
                )
                if res.get("reply"):
                    res["reply"] = f"Started a new chat.\n\n{res['reply']}"
                return res
            return {
                "ok": True,
                "action": "agent_chat_reset",
                "channel": channel,
                "reply": "Started a new CIOS assistant conversation.",
            }
        if cmd in {"continue", "/continue"}:
            pending = store.get(pending_key)
            if isinstance(pending, str) and pending.strip():
                store.delete(pending_key)
                return self._run_agent_chat_turn(
                    db, user, pending, channel=channel, sender_id=sender_id, skip_idle_check=True
                )
        if cmd == "/chats":
            reply, markup = self._render_thread_list(db, user, channel=channel)
            return {
                "ok": True,
                "action": "thread_list",
                "channel": channel,
                "reply": reply,
                "reply_markup": markup,
            }
        if cmd == "/switch" and len(tokens) >= 2:
            listing = invoke_channel_thread_action(db, user, "list", channel=channel) or {}
            raw_threads = listing.get("threads")
            threads: list[dict[str, Any]] = raw_threads if isinstance(raw_threads, list) else []
            try:
                pick = int(tokens[1]) - 1
            except ValueError:
                pick = -1
            if 0 <= pick < len(threads) and threads[pick].get("id"):
                res = invoke_channel_thread_action(
                    db, user, "switch", channel=channel, thread_id=str(threads[pick]["id"])
                ) or {}
                if res.get("ok"):
                    store.delete(run_key)
                    title = str(threads[pick].get("title") or "New chat")
                    return {
                        "ok": True,
                        "action": "thread_switch",
                        "channel": channel,
                        "reply": f'Switched active chat to "{title}".',
                    }
            return {
                "ok": False,
                "action": "thread_switch",
                "channel": channel,
                "reply": "Invalid chat number. Send /chats to see available conversations.",
            }
        if cmd == "/clear":
            store.delete(run_key)
            if self._chat_handler is None:
                invoke_channel_thread_action(db, user, "clear", channel=channel)
            return {
                "ok": True,
                "action": "thread_clear",
                "channel": channel,
                "reply": "Cleared the current conversation context.",
            }
        if cmd == "/compact":
            comp = invoke_channel_thread_action(db, user, "compact", channel=channel) or {}
            raw_ctx = comp.get("context")
            ctx: dict[str, Any] = raw_ctx if isinstance(raw_ctx, dict) else {}
            pct = int(ctx.get("fillPct") or 0)
            return {
                "ok": True,
                "action": "thread_compact",
                "channel": channel,
                "reply": f"Compacted conversation context ({pct}% of budget used).",
            }
        if cmd == "/questions":
            reply, markup = self._render_pending_questions(db, user, channel=channel)
            return {
                "ok": True,
                "action": "screening_questions",
                "channel": channel,
                "reply": reply,
                "reply_markup": markup,
            }
        if cmd == "/answer":
            parts = cleaned.split(None, 2)
            if len(parts) < 3:
                return {
                    "ok": False,
                    "action": "screening_answer",
                    "channel": channel,
                    "reason": "bad_usage",
                    "reply": "Usage: /answer <number> <your answer>. Send /questions to see pending items.",
                }
            try:
                pick_num = int(parts[1])
            except ValueError:
                pick_num = 0
            if pick_num < 1:
                return {
                    "ok": False,
                    "action": "screening_answer",
                    "channel": channel,
                    "reason": "bad_usage",
                    "reply": "Usage: /answer <number> <your answer>. Send /questions to see pending items.",
                }
            ans_res = invoke_channel_input_request_action(
                db,
                user,
                "answer",
                question_index=pick_num,
                answer_text=parts[2].strip(),
                save_to_memory=True,
            )
            if ans_res is None:
                return {
                    "ok": False,
                    "action": "screening_answer",
                    "channel": channel,
                    "reason": "agent_unavailable",
                    "reply": "CIOS assistant is currently unavailable.",
                }
            if not ans_res.get("ok"):
                return {
                    "ok": False,
                    "action": "screening_answer",
                    "channel": channel,
                    "reason": str(ans_res.get("reason") or "failed"),
                    "reply": str(ans_res.get("message") or "Could not record that screening answer."),
                }
            write_audit(
                db,
                actor=f"channel:{channel}",
                action="channels.screening_answer",
                entity_type="agent_input_request",
                entity_id=str(ans_res.get("requestId") or uid),
                user_id=uid,
                details={
                    "channel": channel,
                    "saved_to_memory": bool(ans_res.get("savedToMemory")),
                    "completed": bool(ans_res.get("completed")),
                },
            )
            db.commit()
            label = str(ans_res.get("label") or f"question #{pick_num}")
            suffix_parts: list[str] = []
            if ans_res.get("savedToMemory"):
                suffix_parts.append("saved to Q&A memory")
            if ans_res.get("resumedBrowser"):
                suffix_parts.append("resumed application form")
            elif int(ans_res.get("remainingRequired") or 0) > 0:
                rem = int(ans_res["remainingRequired"])
                suffix_parts.append(f"{rem} required question(s) remaining")
            extra = f" ({', '.join(suffix_parts)})" if suffix_parts else ""
            return {
                "ok": True,
                "action": "screening_answer",
                "channel": channel,
                "request_id": ans_res.get("requestId"),
                "reply": f'Recorded answer for "{label}"{extra}.',
            }
        if cmd == "/apps":
            cleaned = "Show my applications"

        handoff_prefix = ""
        if self._chat_handler is None and not skip_idle_check:
            inspect = invoke_channel_thread_action(db, user, "inspect", channel=channel) or {}
            th = inspect.get("thread") if isinstance(inspect.get("thread"), dict) else None
            if th and inspect.get("isIdle"):
                store.set(pending_key, cleaned, ttl_seconds=600)
                title = str(th.get("title") or "previous chat")
                count = int(th.get("messageCount") or 0)
                markup = None
                if channel == "telegram":
                    markup = {
                        "inline_keyboard": [
                            [
                                {"text": f'Continue "{title[:28]}"', "callback_data": "th:cont"},
                                {"text": "Start New Chat", "callback_data": "th:new_run"},
                            ]
                        ]
                    }
                    prompt = (
                        f'Your last chat "{title}" ({count} msgs) has been idle for over 12 hours. '
                        "Would you like to continue it or start a new chat?"
                    )
                else:
                    prompt = (
                        f'Your last chat "{title}" ({count} msgs) has been idle for over 12 hours. '
                        'Reply "continue" to resume it or "/new" to start a fresh chat.'
                    )
                return {
                    "ok": True,
                    "action": "thread_idle_prompt",
                    "channel": channel,
                    "reply": prompt,
                    "reply_markup": markup,
                }
            if th and inspect.get("switchedFromChannel"):
                title = str(th.get("title") or "active chat")
                count = int(th.get("messageCount") or 0)
                handoff_prefix = (
                    f'Continuing active chat: "{title}" ({count} msgs) — send /new for a fresh chat.\n\n'
                )

        stored_run_id = store.get(run_key)
        run_id = str(stored_run_id) if isinstance(stored_run_id, str) and stored_run_id else None
        handler = self._chat_handler or invoke_channel_chat
        try:
            raw_result = handler(db, user, cleaned, channel=channel, run_id=run_id)
        except Exception as exc:  # noqa: BLE001 - isolate agent turn failures
            logger.warning(
                "channels_agent_chat_failed user_id=%s channel=%s err=%s",
                uid,
                channel,
                scrub_telegram_secrets(type(exc).__name__),
            )
            return {
                "ok": False,
                "action": "agent_chat",
                "channel": channel,
                "reason": "agent_error",
                "reply": "CIOS assistant encountered an error while processing your request.",
            }

        if raw_result is None:
            return {
                "ok": False,
                "action": "agent_chat",
                "channel": channel,
                "reason": "agent_unavailable",
                "reply": "CIOS assistant is currently unavailable.",
            }

        active_run_id = str(raw_result.get("runId") or raw_result.get("run_id") or run_id or "")
        if active_run_id:
            store.set(run_key, active_run_id, ttl_seconds=86400)

        reply_text = f"{handoff_prefix}{_format_agent_reply(raw_result)}"
        actions_taken = raw_result.get("actions_taken") or raw_result.get("actionsTaken") or []
        reply_markup = None
        if channel == "telegram" and "apply_to_job" in actions_taken:
            reply_markup = {
                "inline_keyboard": [[{"text": "Start New Chat", "callback_data": "th:new_now"}]]
            }
        write_audit(
            db,
            actor=f"channel:{channel}",
            action="channels.agent_chat",
            entity_type="agent_run",
            entity_id=active_run_id or uid,
            user_id=uid,
            details={
                "channel": channel,
                "sender_id": str(sender_id or ""),
                "status": str(raw_result.get("status") or "succeeded"),
            },
        )
        db.commit()
        return {
            "ok": True,
            "action": "agent_chat",
            "channel": channel,
            "run_id": active_run_id or None,
            "status": str(raw_result.get("status") or "succeeded"),
            "reply": reply_text,
            "reply_markup": reply_markup,
        }

    async def process_telegram_update(
        self,
        db: Session,
        user: Any,
        update: dict[str, Any],
    ) -> dict[str, Any]:
        """Fail-closed Telegram update processor (allowlist enforced BEFORE parsing)."""
        uid = str(user.id)
        sender_id, chat_id, callback_data, query_id, text = _extract_telegram_sender(update)
        denied = self._check_inbound_sender(db, uid, channel="telegram", sender_id=sender_id)
        if denied is not None:
            return denied

        tg = self.build_telegram_transport(db, uid)
        reply_chat = chat_id or tg.chat_id or tg.allowed_user_id
        if callback_data is not None:
            if query_id:
                await tg.answer_callback(query_id, "Processing...")
            if callback_data.startswith("th:"):
                th_res = self._handle_thread_callback(
                    db, user, callback_data, channel="telegram", sender_id=sender_id
                )
                if reply_chat is not None and th_res.get("reply"):
                    chunks = _split_channel_message(str(th_res["reply"]))
                    for idx, chunk in enumerate(chunks):
                        markup = th_res.get("reply_markup") if idx == len(chunks) - 1 else None
                        await tg.send(reply_chat, chunk, reply_markup=markup, parse_mode=None)
                return th_res
            result = await self.handle_tap(
                db, user, callback_data, sender_id=sender_id, channel="telegram"
            )
            if reply_chat is not None:
                await tg.send(reply_chat, _outcome_text(result), parse_mode=None)
            return result

        if text:
            parsed = parse_whatsapp_command(text)
            if parsed is not None:
                action, short_code = parsed
                nonce = card_store.resolve_short_code(uid, short_code, store=self._get_store())
                if nonce is None:
                    if reply_chat is not None:
                        await tg.send(
                            reply_chat,
                            f"[{short_code}] Unknown or expired approval code.",
                            parse_mode=None,
                        )
                    return {"ok": False, "reason": card_store.UNKNOWN_NONCE}
                result = await self.handle_tap(
                    db,
                    user,
                    f"{action}:{nonce}",
                    sender_id=sender_id,
                    channel="telegram",
                )
                if reply_chat is not None:
                    await tg.send(reply_chat, _outcome_text(result), parse_mode=None)
                return result

            if reply_chat is not None and hasattr(tg, "send_chat_action"):
                try:
                    await tg.send_chat_action(reply_chat, "typing")
                except Exception:  # noqa: BLE001 — typing indicator is best-effort
                    logger.debug("channels_typing_action_skipped")
            chat_res = self._run_agent_chat_turn(
                db, user, text, channel="telegram", sender_id=sender_id
            )
            if reply_chat is not None and chat_res.get("reply"):
                chunks = _split_channel_message(str(chat_res["reply"]))
                for idx, chunk in enumerate(chunks):
                    markup = chat_res.get("reply_markup") if idx == len(chunks) - 1 else None
                    await tg.send(reply_chat, chunk, reply_markup=markup, parse_mode=None)
            return chat_res

        return {"ok": True, "ignored": True}

    async def process_whatsapp_message(
        self,
        db: Session,
        user: Any,
        msg: dict[str, Any],
    ) -> dict[str, Any]:
        """Fail-closed WhatsApp inbound message processor (allowlist enforced BEFORE parsing)."""
        uid = str(user.id)
        sender_id, text = _extract_whatsapp_sender(msg)
        denied = self._check_inbound_sender(db, uid, channel="whatsapp", sender_id=sender_id)
        if denied is not None:
            return denied

        wa = self.build_whatsapp_gateway(db, uid)
        reply_to = sender_id or getattr(wa, "chat_id", None) or getattr(wa, "owner_jid", None)
        parsed = parse_whatsapp_command(text)
        if parsed is None:
            if not text or not text.strip():
                return {"ok": True, "ignored": True}
            chat_res = self._run_agent_chat_turn(
                db, user, text, channel="whatsapp", sender_id=sender_id
            )
            if reply_to and chat_res.get("reply"):
                for chunk in _split_channel_message(str(chat_res["reply"])):
                    await wa.send_text(str(reply_to), chunk)
            return chat_res

        action, short_code = parsed
        nonce = card_store.resolve_short_code(uid, short_code, store=self._get_store())
        if nonce is None:
            if reply_to:
                await wa.send_text(str(reply_to), f"[{short_code}] Unknown or expired approval code.")
            return {"ok": False, "reason": card_store.UNKNOWN_NONCE}

        card = card_store.get_card(nonce, store=self._get_store()) or {"short_code": short_code}
        result = await self.handle_tap(
            db, user, f"{action}:{nonce}", sender_id=sender_id, channel="whatsapp"
        )
        if reply_to:
            if result.get("ok"):
                notice_type = "rejected" if result.get("action") == "rejected" else "submitted"
                notice = card_store.render_whatsapp_notice(notice_type, card)
            else:
                notice = card_store.render_whatsapp_notice(
                    "failed", card, detail=str(result.get("reason") or "failed")
                )
            await wa.send_text(str(reply_to), notice)
        return result


class ChannelPoller:
    """Single-leader background Telegram long-poller guarded by StateStore lease."""

    def __init__(
        self,
        dispatcher: ChannelDispatcher | None = None,
        *,
        owner_id: str | None = None,
        lease_ttl_seconds: float = 35.0,
        store: StateStore | None = None,
        session_factory: Any = None,
    ) -> None:
        self.dispatcher = dispatcher or ChannelDispatcher(store=store)
        self.owner_id = owner_id or f"poller-{uuid.uuid4().hex[:12]}"
        self.lease_ttl_seconds = lease_ttl_seconds
        self.store = store
        self.session_factory = session_factory or SessionLocal
        self._offsets: dict[str, int] = {}
        self._commands_registered: set[str] = set()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _get_store(self) -> StateStore:
        return self.store or get_state_store()

    def acquire(self, *, user_id: str | None = None) -> bool:
        return acquire_poller_lease(
            self.owner_id,
            user_id=user_id,
            ttl_seconds=self.lease_ttl_seconds,
            store=self._get_store(),
        )

    def renew(self, *, user_id: str | None = None) -> bool:
        return renew_poller_lease(
            self.owner_id,
            user_id=user_id,
            ttl_seconds=self.lease_ttl_seconds,
            store=self._get_store(),
        )

    def release(self, *, user_id: str | None = None) -> bool:
        return release_poller_lease(
            self.owner_id,
            user_id=user_id,
            store=self._get_store(),
        )

    def _has_configured_telegram_users(self, db: Session) -> bool:
        for user in db.query(User).all():
            uid = str(user.id)
            tg = self.dispatcher.build_telegram_transport(db, uid)
            if tg.configured:
                return True
            wa = self.dispatcher.build_whatsapp_gateway(db, uid)
            if (
                getattr(wa, "adapter_name", None) == "playwright"
                and wa.configured
                and getattr(wa, "state", "") in {"pairing", "connected"}
            ):
                return True
        return False

    async def poll_once(
        self,
        db: Session,
        *,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """Run one lease-guarded polling sweep across configured Telegram and WhatsApp users."""
        if not self.acquire(user_id=user_id):
            return {"ok": False, "reason": "lease_held", "polled": 0}
        self.renew(user_id=user_id)

        users = (
            db.query(User).filter(User.id == str(user_id)).all()
            if user_id is not None
            else db.query(User).all()
        )
        polled = 0
        processed = 0
        st = self._get_store()
        for user in users:
            uid = str(user.id)
            tg = self.dispatcher.build_telegram_transport(db, uid)
            if tg.configured:
                polled += 1
                if uid not in self._commands_registered and hasattr(tg, "set_my_commands"):
                    try:
                        cmd_res = await tg.set_my_commands()
                        if cmd_res.get("ok"):
                            self._commands_registered.add(uid)
                    except Exception:  # noqa: BLE001 — command hints are best-effort
                        logger.debug("channels_set_my_commands_skipped user_id=%s", uid)
                offset_key = f"channels:telegram:offset:{uid}"
                stored_off = st.get(offset_key)
                cur_offset = self._offsets.get(uid)
                if cur_offset is None and isinstance(stored_off, int):
                    cur_offset = stored_off
                if cur_offset is None:
                    db_cursor = _load_channel_cursor(db, uid, "telegram")
                    if db_cursor is not None and db_cursor.lstrip("-").isdigit():
                        cur_offset = int(db_cursor)
                res = await tg.poll(offset=cur_offset)
                if res.get("ok"):
                    for update in res.get("updates") or []:
                        if not isinstance(update, dict):
                            continue
                        update_id = update.get("update_id")
                        if isinstance(update_id, int):
                            next_off = update_id + 1
                            self._offsets[uid] = next_off
                            st.set(offset_key, next_off)
                            _save_channel_cursor(db, uid, "telegram", str(next_off))
                        try:
                            await self.dispatcher.process_telegram_update(db, user, update)
                            processed += 1
                        except Exception as exc:  # noqa: BLE001 - isolate one bad update
                            logger.warning(
                                "channels_update_failed user_id=%s err=%s",
                                uid,
                                scrub_telegram_secrets(type(exc).__name__),
                            )

            wa = self.dispatcher.build_whatsapp_gateway(db, uid)
            wa_active = (
                getattr(wa, "adapter_name", None) == "playwright"
                and wa.configured
                and getattr(wa, "state", "") in {"pairing", "connected"}
            )
            if wa_active:
                polled += 1
                wa_cursor_key = f"channels:whatsapp:cursor:{uid}"
                stored_cursor = st.get(wa_cursor_key)
                if stored_cursor is None:
                    stored_cursor = _load_channel_cursor(db, uid, "whatsapp")
                wa_res = await wa.poll_updates(cursor=stored_cursor)
                if wa_res.get("ok"):
                    if "next_cursor" in wa_res and wa_res["next_cursor"] is not None:
                        st.set(wa_cursor_key, wa_res["next_cursor"])
                        _save_channel_cursor(db, uid, "whatsapp", str(wa_res["next_cursor"]))
                    for wa_msg in wa_res.get("updates") or []:
                        if not isinstance(wa_msg, dict):
                            continue
                        try:
                            await self.dispatcher.process_whatsapp_message(db, user, wa_msg)
                            processed += 1
                        except Exception as exc:  # noqa: BLE001 - isolate one bad update
                            logger.warning(
                                "channels_whatsapp_update_failed user_id=%s err=%s",
                                uid,
                                redact_text(type(exc).__name__),
                            )
            if tg.configured or wa_active:
                try:
                    await self.dispatcher.flush_unnotified_input_requests(db, user)
                except Exception as exc:  # noqa: BLE001 - best-effort outbound push
                    logger.warning(
                        "channels_input_request_flush_failed user_id=%s err=%s",
                        uid,
                        scrub_telegram_secrets(type(exc).__name__),
                    )
        return {"ok": True, "polled": polled, "processed": processed}

    async def _run_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                db = self.session_factory()
                try:
                    res = await self.poll_once(db)
                    if res.get("reason") == "lease_held":
                        return
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "channels_poller_cycle_failed err=%s",
                        scrub_telegram_secrets(type(exc).__name__),
                    )
                finally:
                    db.close()
                if self._stop_event.wait(timeout=1.0):
                    break
        finally:
            self.release()

    def start(self) -> bool:
        """Start background poller thread if enabled and at least one user is configured."""
        if os.environ.get("CIOS_CHANNELS_POLLER_ENABLED", "1").lower() in {"0", "false", "no"}:
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        db = self.session_factory()
        try:
            if not self._has_configured_telegram_users(db):
                return False
        except Exception as exc:  # noqa: BLE001
            logger.debug("channels_poller_probe_skipped err=%s", type(exc).__name__)
            return False
        finally:
            db.close()

        if not self.acquire():
            return False
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self._run_loop()),
            name="cios-channels-poller",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self.release()


_POLLER: ChannelPoller | None = None


def start_channels_poller() -> bool:
    """Start the process-wide Telegram poller if any user has Telegram configured."""
    global _POLLER
    if _POLLER is None:
        _POLLER = ChannelPoller()
    return _POLLER.start()


def ensure_channels_poller_started() -> bool:
    """Best-effort helper called after channel config updates so polling starts immediately."""
    try:
        return start_channels_poller()
    except Exception as exc:  # noqa: BLE001
        logger.debug("channels_poller_autostart_skipped err=%s", type(exc).__name__)
        return False


def stop_channels_poller() -> None:
    """Stop the process-wide Telegram poller cleanly."""
    if _POLLER is not None:
        _POLLER.stop()


def on_input_request_created(event: str, payload: dict[str, Any]) -> None:
    """Deliver outbound screening Q&A prompts when ``agent.input_request_created`` fires."""
    _ = event
    request_id = payload.get("request_id")
    user_id = payload.get("user_id")
    questions = payload.get("questions")
    if not isinstance(request_id, str) or not isinstance(user_id, str) or not isinstance(questions, list):
        return
    app_label = payload.get("app_label")

    async def _deliver() -> None:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.id == user_id).first()
            if user is None:
                return
            await ChannelDispatcher().notify_input_request(
                db,
                user,
                request_id=request_id,
                questions=questions,
                app_label=str(app_label) if app_label else None,
            )
        except Exception as exc:  # noqa: BLE001 — isolation boundary
            logger.warning(
                "channels_input_request_push_failed user_id=%s err=%s",
                user_id,
                scrub_telegram_secrets(type(exc).__name__),
            )
        finally:
            db.close()

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(_deliver())
    else:
        loop.create_task(_deliver())


def on_application_prepared(event: str, payload: dict[str, Any]) -> None:
    """Auto-push an approval card when an application reaches ``ready-to-submit``."""
    _ = event
    app_id = payload.get("application_id")
    user_id = payload.get("user_id")
    status = payload.get("status")
    if (
        not isinstance(app_id, str)
        or not isinstance(user_id, str)
        or (status is not None and status != "ready-to-submit")
    ):
        return

    async def _push() -> None:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.id == user_id).first()
            if user is None:
                return
            dispatcher = ChannelDispatcher()
            tg = dispatcher.build_telegram_transport(db, user_id)
            wa = dispatcher.build_whatsapp_gateway(db, user_id)
            if not (tg.configured or wa.configured):
                return
            await dispatcher.propose(db, user, application_id=app_id)
        except Exception as exc:  # noqa: BLE001 — isolation boundary
            logger.warning(
                "channels_auto_propose_failed user_id=%s err=%s",
                user_id,
                scrub_telegram_secrets(type(exc).__name__),
            )
        finally:
            db.close()

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(_push())
    else:
        loop.create_task(_push())


def register_channel_subscribers() -> None:
    """Subscribe channel outbound handlers on the Event Bus."""
    subscribe("agent.input_request_created", on_input_request_created)
    subscribe("application.prepared", on_application_prepared)
