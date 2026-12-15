"""Channels plugin API endpoints (Phase 4.3).

Manages Telegram long-polling configuration and WhatsApp gateway pairing /
messaging, and routes approval proposals + single-use CAS taps through
:class:`ChannelDispatcher`.
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ...core.audit import write_audit
from ...core.database import get_db
from ...core.event_bus import publish
from ...core.plugins import (
    ManifestError,
    get_registry,
    require_permission,
    require_plugin_enabled,
)
from ...core.redaction import redact_text
from ...core.security import get_current_user
from ...core.vault import channel_secret_name, delete_secret, has_secret, set_secret
from ...schemas import (
    ChannelActionOut,
    ChannelMediaIn,
    ChannelProposeIn,
    ChannelStatusOut,
    ChannelTapIn,
    TelegramChannelStatusOut,
    TelegramConfigIn,
    WhatsAppChannelStatusOut,
    WhatsAppConfigIn,
    WhatsAppPairOut,
)
from .services.dispatcher import ChannelDispatcher, ChannelPoller, ensure_channels_poller_started
from .services.telegram import scrub_telegram_secrets

router = APIRouter(
    tags=["Channels"],
    dependencies=[Depends(require_plugin_enabled("channels"))],
)

_ALLOWED_DEFAULT_CHANNELS = ("auto", "telegram", "whatsapp")
_ALLOWED_WHATSAPP_ADAPTERS = ("playwright", "meta_cloud")
_ALLOWED_TAP_CHANNELS = ("telegram", "whatsapp")


def _validate_choice(value: str, allowed: tuple[str, ...], field_name: str) -> str:
    cleaned = value.strip().lower()
    if cleaned not in allowed:
        opts = ", ".join(allowed)
        raise HTTPException(
            status_code=422,
            detail=f"{field_name} must be one of: {opts}",
        )
    return cleaned


def _scrub_detail(value: Any) -> str | None:
    if value is None:
        return None
    text = scrub_telegram_secrets(str(value)).strip()
    return text or None


def _build_status(db: Session, user_id: str) -> ChannelStatusOut:
    uid = str(user_id)
    dispatcher = ChannelDispatcher()
    cfg = dispatcher.load_user_config(db, uid)
    tg = dispatcher.build_telegram_transport(db, uid)
    wa = dispatcher.build_whatsapp_gateway(db, uid)

    tg_status = tg.status()
    has_tg_token = has_secret(channel_secret_name(uid, "telegram"))
    tg_allowlist = tg.allowed_user_id is not None
    tg_warning: str | None = None
    if has_tg_token and not tg_allowlist:
        tg_warning = "Set allowedUserId to activate Telegram fail-closed allowlist."

    wa_status = wa.status()
    pairing_state = wa.get_pairing_state(uid)
    has_cloud_token = has_secret(channel_secret_name(uid, "meta_cloud")) or has_secret(
        channel_secret_name(uid, "whatsapp")
    )
    wa_allowlist = bool(wa_status.get("allowlist_configured"))
    allowed_jid = getattr(wa, "owner_jid", None)
    phone_number_id = str(cfg.get("whatsapp_phone_number_id") or "").strip() or None
    wa_warning: str | None = None
    if wa.adapter_name == "meta_cloud" and has_cloud_token and not wa_allowlist:
        wa_warning = "Set allowedJid to activate WhatsApp fail-closed allowlist."
    elif wa.adapter_name == "playwright" and not wa_allowlist:
        wa_warning = "Set allowedJid before linking WhatsApp Web."

    default_channel = str(cfg.get("default_channel") or "auto").strip().lower()
    if default_channel not in _ALLOWED_DEFAULT_CHANNELS:
        default_channel = "auto"

    return ChannelStatusOut(
        defaultChannel=default_channel,
        telegram=TelegramChannelStatusOut(
            configured=tg.configured,
            state=tg.state,
            hasToken=has_tg_token,
            allowedUserId=tg.allowed_user_id,
            chatId=tg.chat_id,
            allowlistConfigured=tg_allowlist,
            missing=list(tg_status.get("missing") or []),
            warning=tg_warning,
        ),
        whatsapp=WhatsAppChannelStatusOut(
            adapter=wa.adapter_name,
            configured=wa.configured,
            state=wa.state,
            allowedJid=allowed_jid,
            allowlistConfigured=wa_allowlist,
            hasCloudToken=has_cloud_token,
            phoneNumberId=phone_number_id,
            detail=pairing_state.get("detail") if isinstance(pairing_state, dict) else None,
            browserRunId=(
                pairing_state.get("browserRunId") if isinstance(pairing_state, dict) else None
            ),
            warning=wa_warning,
        ),
    )


def _save_plugin_config(db: Session, user_id: str, updates: dict[str, Any]) -> None:
    if not updates:
        return
    try:
        get_registry().set_plugin_config(
            db,
            user_id,
            "channels",
            updates,
            updated_by=f"user:{user_id}",
        )
    except ManifestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/v1/channels/status", response_model=ChannelStatusOut)
def channels_status(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.read")),
):
    return _build_status(db, str(user.id))


@router.post("/api/v1/channels/telegram/config", response_model=ChannelStatusOut)
def configure_telegram(
    body: TelegramConfigIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
):
    uid = str(user.id)
    updates: dict[str, Any] = {}
    if body.defaultChannel is not None:
        updates["default_channel"] = _validate_choice(
            body.defaultChannel, _ALLOWED_DEFAULT_CHANNELS, "defaultChannel"
        )
    if "allowedUserId" in body.model_fields_set:
        allowed_user = (body.allowedUserId or "").strip()
        if allowed_user and not re.fullmatch(r"[1-9]\d*", allowed_user):
            raise HTTPException(
                status_code=422,
                detail="allowedUserId must be a numeric Telegram user ID (for example 123456789).",
            )
        updates["allowed_telegram_user_id"] = allowed_user
    if "chatId" in body.model_fields_set:
        chat_id = (body.chatId or "").strip()
        if chat_id and not (
            re.fullmatch(r"-?\d+", chat_id)
            or re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{3,31}", chat_id)
        ):
            raise HTTPException(
                status_code=422,
                detail="chatId must be a numeric chat ID (for example -1001234567890) or a public @channelusername.",
            )
        updates["telegram_chat_id"] = chat_id

    token_updated = False
    if body.botToken is not None:
        cleaned_token = body.botToken.strip()
        if cleaned_token and not re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{10,}", cleaned_token):
            raise HTTPException(
                status_code=422,
                detail="botToken must be the token issued by BotFather (digits:letters/underscores/dashes).",
            )

    _save_plugin_config(db, uid, updates)

    if body.botToken is not None:
        cleaned_token = body.botToken.strip()
        if cleaned_token:
            set_secret(channel_secret_name(uid, "telegram"), cleaned_token)
            token_updated = True

    write_audit(
        db,
        actor=f"user:{uid}",
        action="channels.telegram_configured",
        entity_type="channel",
        entity_id=uid,
        user_id=uid,
        details={
            "allowed_user_id_set": (
                bool(updates["allowed_telegram_user_id"])
                if "allowed_telegram_user_id" in updates
                else None
            ),
            "chat_id_set": (
                bool(updates["telegram_chat_id"]) if "telegram_chat_id" in updates else None
            ),
            "token_updated": token_updated,
            "default_channel": updates.get("default_channel"),
        },
    )
    db.commit()
    ensure_channels_poller_started()
    return _build_status(db, uid)


@router.delete("/api/v1/channels/telegram/token", response_model=ChannelStatusOut)
def delete_telegram_token(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
):
    uid = str(user.id)
    delete_secret(channel_secret_name(uid, "telegram"))
    write_audit(
        db,
        actor=f"user:{uid}",
        action="channels.telegram_token_deleted",
        entity_type="channel",
        entity_id=uid,
        user_id=uid,
        details={},
    )
    db.commit()
    return _build_status(db, uid)


@router.post("/api/v1/channels/telegram/test", response_model=ChannelActionOut)
async def telegram_test(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
):
    uid = str(user.id)
    tg = ChannelDispatcher().build_telegram_transport(db, uid)
    target = tg.chat_id or tg.allowed_user_id
    if not tg.configured or target is None:
        return ChannelActionOut(
            ok=False,
            action="test",
            reason="not_configured",
            detail="Configure Telegram bot token and allowedUserId first.",
        )
    try:
        res = await tg.send(target, "<b>CIOS</b> — Telegram channel test successful.")
    finally:
        await tg.close()

    detail = _scrub_detail(res.get("detail"))
    if res.get("ok"):
        write_audit(
            db,
            actor=f"user:{uid}",
            action="channels.telegram_tested",
            entity_type="channel",
            entity_id=uid,
            user_id=uid,
            details={"ok": True},
        )
        db.commit()
        return ChannelActionOut(
            ok=True,
            action="test",
            detail=detail or "Test message sent.",
        )
    return ChannelActionOut(
        ok=False,
        action="test",
        reason=str(res.get("reason") or "send_failed"),
        detail=detail,
    )


@router.post("/api/v1/channels/telegram/poll", response_model=ChannelActionOut)
async def telegram_poll(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
):
    uid = str(user.id)
    poller = ChannelPoller(ChannelDispatcher())
    res = await poller.poll_once(db, user_id=uid)
    if res.get("reason") != "lease_held":
        poller.release(user_id=uid)
    return ChannelActionOut(
        ok=bool(res.get("ok")),
        action="poll",
        reason=res.get("reason"),
        detail=_scrub_detail(res.get("detail")),
        polled=res.get("polled"),
        processed=res.get("processed"),
    )


@router.post("/api/v1/channels/propose", response_model=ChannelActionOut)
async def propose_approval(
    body: ChannelProposeIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
    _submit_perm=Depends(require_permission("channels", "applications.read")),
):
    channel_arg: str | None = None
    if body.channel is not None:
        channel_arg = _validate_choice(body.channel, _ALLOWED_DEFAULT_CHANNELS, "channel")

    res = await ChannelDispatcher().propose(
        db,
        user,
        body.applicationId,
        reason=body.reason,
        channel=channel_arg,
    )
    card = res.get("card") if isinstance(res.get("card"), dict) else {}
    detail = res.get("detail")
    if not detail and isinstance(res.get("channels"), dict):
        for ch_res in res["channels"].values():
            if isinstance(ch_res, dict) and not ch_res.get("ok") and ch_res.get("detail"):
                detail = ch_res.get("detail")
                break
    return ChannelActionOut(
        ok=bool(res.get("ok")),
        action="propose",
        reason=res.get("reason"),
        detail=_scrub_detail(detail),
        applicationId=body.applicationId,
        status=res.get("status") or (card.get("status") if card else None),
        shortCode=card.get("short_code") if card else None,
    )


@router.post("/api/v1/channels/tap", response_model=ChannelActionOut)
async def tap_approval(
    body: ChannelTapIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
    _submit_perm=Depends(require_permission("channels", "applications.submit")),
):
    ch = _validate_choice(body.channel or "telegram", _ALLOWED_TAP_CHANNELS, "channel")
    disp = ChannelDispatcher()
    uid = str(user.id)
    if body.senderId is None:
        configured = (
            disp.build_telegram_transport(db, uid).configured
            if ch == "telegram"
            else disp.build_whatsapp_gateway(db, uid).configured
        )
        if not configured:
            return ChannelActionOut(ok=False, action="tap", reason="not_configured")
    res = await disp.handle_tap(
        db,
        user,
        body.data,
        sender_id=body.senderId,
        channel=ch,
    )
    return ChannelActionOut(
        ok=bool(res.get("ok")),
        action=res.get("action"),
        reason=res.get("reason"),
        detail=_scrub_detail(res.get("detail")),
        applicationId=res.get("application_id"),
        status=res.get("status"),
    )


@router.post("/api/v1/channels/whatsapp/config", response_model=ChannelStatusOut)
def configure_whatsapp(
    body: WhatsAppConfigIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
):
    uid = str(user.id)
    updates: dict[str, Any] = {}
    if body.adapter is not None:
        updates["whatsapp_adapter"] = _validate_choice(
            body.adapter, _ALLOWED_WHATSAPP_ADAPTERS, "adapter"
        )
    if body.defaultChannel is not None:
        updates["default_channel"] = _validate_choice(
            body.defaultChannel, _ALLOWED_DEFAULT_CHANNELS, "defaultChannel"
        )
    if "allowedJid" in body.model_fields_set:
        updates["allowed_whatsapp_jid"] = (body.allowedJid or "").strip()
    if "phoneNumberId" in body.model_fields_set:
        updates["whatsapp_phone_number_id"] = (body.phoneNumberId or "").strip()

    _save_plugin_config(db, uid, updates)

    token_updated = False
    if body.accessToken is not None:
        cleaned_token = body.accessToken.strip()
        if cleaned_token:
            set_secret(channel_secret_name(uid, "meta_cloud"), cleaned_token)
            token_updated = True

    write_audit(
        db,
        actor=f"user:{uid}",
        action="channels.whatsapp_configured",
        entity_type="channel",
        entity_id=uid,
        user_id=uid,
        details={
            "adapter": updates.get("whatsapp_adapter"),
            "allowed_jid_set": (
                bool(updates["allowed_whatsapp_jid"])
                if "allowed_whatsapp_jid" in updates
                else None
            ),
            "phone_number_id_set": (
                bool(updates["whatsapp_phone_number_id"])
                if "whatsapp_phone_number_id" in updates
                else None
            ),
            "token_updated": token_updated,
            "default_channel": updates.get("default_channel"),
        },
    )
    db.commit()
    ensure_channels_poller_started()
    return _build_status(db, uid)


@router.post("/api/v1/channels/whatsapp/pair", response_model=WhatsAppPairOut)
def pair_whatsapp(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
):
    uid = str(user.id)
    wa = ChannelDispatcher().build_whatsapp_gateway(db, uid)
    adapter_name = getattr(wa, "adapter_name", "playwright")
    run_id = str(uuid.uuid4()) if adapter_name == "playwright" else None
    res = wa.start_pairing(uid, run_id=run_id)
    if adapter_name == "playwright":
        publish(
            "channels.whatsapp_pair_requested",
            {
                "user_id": uid,
                "run_id": run_id,
                "url": "https://web.whatsapp.com",
                "title": "WhatsApp Web QR Pairing",
            },
        )
        write_audit(
            db,
            actor=f"user:{uid}",
            action="channels.whatsapp_pair_requested",
            entity_type="channel",
            entity_id=uid,
            user_id=uid,
            details={"adapter": adapter_name, "browser_run_id": run_id},
        )
        db.commit()
    return WhatsAppPairOut(
        ok=bool(res.get("ok", True)),
        state=str(res.get("state") or "pairing"),
        adapter=str(res.get("adapter") or adapter_name),
        browserRunId=res.get("browserRunId") or run_id,
        targetUrl=res.get("targetUrl"),
        detail=res.get("detail"),
        expiresAt=res.get("expiresAt"),
    )


@router.get("/api/v1/channels/whatsapp/pairing", response_model=WhatsAppPairOut)
def whatsapp_pairing_state(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.read")),
):
    uid = str(user.id)
    wa = ChannelDispatcher().build_whatsapp_gateway(db, uid)
    res = wa.get_pairing_state(uid)
    state = str(res.get("state") or wa.state)
    return WhatsAppPairOut(
        ok=bool(res.get("ok", state in ("pairing", "connected", "configured"))),
        state=state,
        adapter=str(res.get("adapter") or wa.adapter_name),
        browserRunId=res.get("browserRunId"),
        targetUrl=res.get("targetUrl"),
        detail=res.get("detail"),
        expiresAt=res.get("expiresAt"),
    )


@router.post("/api/v1/channels/whatsapp/disconnect", response_model=ChannelActionOut)
def disconnect_whatsapp(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
):
    uid = str(user.id)
    wa = ChannelDispatcher().build_whatsapp_gateway(db, uid)
    res = wa.disconnect(uid)
    write_audit(
        db,
        actor=f"user:{uid}",
        action="channels.whatsapp_disconnected",
        entity_type="channel",
        entity_id=uid,
        user_id=uid,
        details={"adapter": wa.adapter_name},
    )
    db.commit()
    return ChannelActionOut(
        ok=bool(res.get("ok", True)),
        action="disconnect",
        status=str(res.get("state") or "disconnected"),
    )


@router.post("/api/v1/channels/whatsapp/send-media", response_model=ChannelActionOut)
async def whatsapp_send_media(
    body: ChannelMediaIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("channels", "channels.write")),
):
    uid = str(user.id)
    wa = ChannelDispatcher().build_whatsapp_gateway(db, uid)
    try:
        res = await wa.send_media(body.recipient, body.filePath, caption=body.caption)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ChannelActionOut(
        ok=bool(res.get("ok")),
        action="send-media",
        reason=res.get("reason"),
        detail=redact_text(str(res["detail"])) if res.get("detail") else None,
    )
