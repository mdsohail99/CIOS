"""Pluggable WhatsApp Gateway adapters for CIOS V3 (Phase 4.3).

Two first-class implementations satisfy the :class:`WhatsAppGateway` Protocol:
1. :class:`PlaywrightWhatsAppAdapter` — local-first QR pairing in the Browser
   Viewport with per-user session state persisted under ``ArtifactStorage().root``
   and pairing workflow state stored in ``StateStore``.
2. :class:`MetaCloudWhatsAppAdapter` — optional Meta Cloud Graph API adapter
   using permanent per-user credentials from Vault and pinned egress to
   ``https://graph.facebook.com``.

Both enforce fail-closed sender allowlists and canonical media path validation
(``realpath`` within ``ArtifactStorage().root``, regular file, ``<= 16 MB``).
"""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import httpx

from ....core.redaction import redact_text, scrubbing_secret
from ....core.state_store import StateStore, get_state_store
from ....core.storage import get_artifact_dir, get_artifact_storage
from .telegram import (
    ALLOWED_DOC_EXTS,
    ALLOWED_PHOTO_EXTS,
    MAX_MEDIA_BYTES,
)
from .telegram import (
    validate_media_path as _validate_media_path,
)

logger = logging.getLogger(__name__)

NOT_CONFIGURED = "not_configured"
DISCONNECTED = "disconnected"
TRANSPORT_ERROR = "transport_error"

ALLOWED_MEDIA_EXTS = ALLOWED_PHOTO_EXTS | ALLOWED_DOC_EXTS

META_GRAPH_BASE = "https://graph.facebook.com"
META_GRAPH_VERSION = "v21.0"

_PAIRING_TTL_S = 120.0
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")
_WHATSAPP_CMD_RE = re.compile(
    r"^\s*(AP|APPROVE|RJ|REJECT)\s+([A-Za-z0-9]{4})\b",
    re.IGNORECASE,
)


def validate_media_path(
    file_path: str | Path,
    *,
    allowed_roots: Sequence[Path] | None = None,
    user_id: str | None = None,
    max_bytes: int = MAX_MEDIA_BYTES,
    allowed_exts: frozenset[str] = ALLOWED_MEDIA_EXTS,
) -> Path:
    """Validate local media path containment (per-user ``ArtifactStorage`` dir), ext, and <= 16 MB."""
    return _validate_media_path(
        file_path,
        allowed_roots=allowed_roots,
        user_id=user_id,
        max_bytes=max_bytes,
        allowed_exts=allowed_exts,
    )


def parse_whatsapp_command(text: Any) -> tuple[str, str] | None:
    """Parse strict WhatsApp reply commands -> ``('ap'|'rj', SHORT_CODE)``, else ``None``."""
    if not isinstance(text, str):
        return None
    m = _WHATSAPP_CMD_RE.match(text)
    if not m:
        return None
    verb = m.group(1).upper()
    code = m.group(2).upper()
    action = "ap" if verb in ("AP", "APPROVE") else "rj"
    return action, code


def normalise_jid(value: Any) -> str | None:
    """Normalise a WhatsApp JID or phone string to a non-empty string, else ``None``."""
    text = str(value).strip() if value is not None else ""
    return text or None


def _jid_identity(jid: str) -> str:
    base = jid.strip().lower()
    if "@" in base:
        base = base.split("@", 1)[0]
    base = base.removeprefix("+")
    return base


def resolve_session_dir(user_id: str) -> Path:
    """Return per-user WhatsApp session directory under ``ArtifactStorage().root``."""
    cleaned = _SAFE_SEGMENT_RE.sub("_", str(user_id or "").strip()).strip(".")
    if not cleaned:
        raise ValueError("user_id cannot be empty")
    storage = get_artifact_storage()
    root = getattr(storage, "root", None)
    base = Path(root) if root is not None else get_artifact_dir()
    return base / "users" / cleaned / "whatsapp-session"


def _pairing_key(user_id: str) -> str:
    return f"channels:wa:pair:{user_id}"


@runtime_checkable
class WhatsAppGateway(Protocol):
    adapter_name: str

    @property
    def state(self) -> str: ...

    @property
    def configured(self) -> bool: ...

    def status(self) -> dict[str, Any]: ...

    def is_allowed(self, sender: str | None) -> bool: ...

    def start_pairing(self, user_id: str, *, run_id: str | None = None) -> dict[str, Any]: ...

    def get_pairing_state(self, user_id: str) -> dict[str, Any]: ...

    def disconnect(self, user_id: str | None = None) -> dict[str, Any]: ...

    async def poll_updates(self, cursor: Any = None) -> dict[str, Any]: ...

    async def send_text(self, recipient: str | None, text: str) -> dict[str, Any]: ...

    async def send_media(
        self,
        recipient: str | None,
        file_path: str | Path,
        *,
        caption: str = "",
        allowed_roots: Sequence[Path] | None = None,
    ) -> dict[str, Any]: ...


class PlaywrightWhatsAppAdapter:
    """Browser-Viewport QR-paired WhatsApp Web adapter (no external runner daemon)."""

    adapter_name = "playwright"

    def __init__(
        self,
        *,
        allowed_whatsapp_jid: str | None = None,
        owner_jid: str | None = None,
        user_id: str | None = None,
        store: StateStore | None = None,
        transport: Any | None = None,
    ) -> None:
        raw_jid = allowed_whatsapp_jid if allowed_whatsapp_jid is not None else owner_jid
        self._owner_jid = normalise_jid(raw_jid)
        self._user_id = normalise_jid(user_id)
        self._store = store
        self._transport = transport
        self._disconnected = False

    def _get_store(self) -> StateStore:
        return self._store or get_state_store()

    @property
    def owner_jid(self) -> str | None:
        return self._owner_jid

    @property
    def chat_id(self) -> str | None:
        return self._owner_jid

    @property
    def configured(self) -> bool:
        return self._owner_jid is not None and not self._disconnected

    @property
    def state(self) -> str:
        if self._disconnected:
            return DISCONNECTED
        if self._owner_jid is None:
            return NOT_CONFIGURED
        if self._user_id:
            pairing = self._get_store().get(_pairing_key(self._user_id))
            if isinstance(pairing, dict) and pairing.get("state") in ("pairing", "connected"):
                return str(pairing["state"])
        return "configured"

    def resolve_session_dir(self, user_id: str) -> Path:
        return resolve_session_dir(user_id)

    def is_allowed(self, sender: str | None) -> bool:
        """Fail-closed allowlist: unset owner JID denies all senders."""
        if self._owner_jid is None or not sender:
            return False
        sender_norm = str(sender).strip()
        if not sender_norm:
            return False
        if sender_norm.lower() == self._owner_jid.lower():
            return True
        return _jid_identity(sender_norm) == _jid_identity(self._owner_jid)

    def status(self) -> dict[str, Any]:
        return {
            "channel": "whatsapp",
            "adapter": self.adapter_name,
            "state": self.state,
            "configured": self.configured,
            "allowlist_configured": self._owner_jid is not None,
            "chat_pinned": self._owner_jid is not None,
            "pairing_supported": True,
        }

    def start_pairing(self, user_id: str, *, run_id: str | None = None) -> dict[str, Any]:
        uid = normalise_jid(user_id)
        if not uid:
            raise ValueError("user_id is required")
        expires_at = (datetime.now(UTC) + timedelta(seconds=_PAIRING_TTL_S)).isoformat()
        payload: dict[str, Any] = {
            "ok": True,
            "state": "pairing",
            "adapter": self.adapter_name,
            "browserRunId": run_id,
            "targetUrl": "https://web.whatsapp.com",
            "detail": "Scan the WhatsApp Web QR code in the Browser Viewport to link your phone.",
            "expiresAt": expires_at,
        }
        self._get_store().set(_pairing_key(uid), payload, ttl_seconds=_PAIRING_TTL_S)
        return dict(payload)

    def mark_paired(
        self,
        user_id: str,
        *,
        detail: str = "Linked device connected.",
        run_id: str | None = None,
    ) -> dict[str, Any]:
        uid = normalise_jid(user_id)
        if not uid:
            raise ValueError("user_id is required")
        existing = self._get_store().get(_pairing_key(uid))
        browser_run_id = run_id or (
            existing.get("browserRunId") if isinstance(existing, dict) else None
        )
        payload: dict[str, Any] = {
            "ok": True,
            "state": "connected",
            "adapter": self.adapter_name,
            "detail": detail,
            "pairedAt": datetime.now(UTC).isoformat(),
        }
        if browser_run_id:
            payload["browserRunId"] = browser_run_id
        self._get_store().set(_pairing_key(uid), payload)
        return dict(payload)

    def get_pairing_state(self, user_id: str) -> dict[str, Any]:
        uid = normalise_jid(user_id)
        if uid:
            stored = self._get_store().get(_pairing_key(uid))
            if (
                isinstance(stored, dict)
                and stored.get("state") == "pairing"
                and self._transport is not None
                and hasattr(self._transport, "check_paired")
            ):
                try:
                    if self._transport.check_paired():
                        stored = self._get_store().get(_pairing_key(uid))
                        if not isinstance(stored, dict) or stored.get("state") != "connected":
                            return self.mark_paired(uid, run_id=stored.get("browserRunId") if isinstance(stored, dict) else None)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("wa_pairing_probe_failed err=%s", type(exc).__name__)
            if isinstance(stored, dict):
                return dict(stored)
        return {
            "state": self.state,
            "adapter": self.adapter_name,
            "detail": None,
        }

    def disconnect(self, user_id: str | None = None) -> dict[str, Any]:
        self._disconnected = True
        if self._transport is not None and hasattr(self._transport, "close"):
            try:
                self._transport.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("wa_transport_close_failed err=%s", type(exc).__name__)
        uid = normalise_jid(user_id) or self._user_id
        if uid:
            self._get_store().delete(_pairing_key(uid))
        return {"ok": True, "state": DISCONNECTED, "adapter": self.adapter_name}

    async def poll_updates(self, cursor: Any = None) -> dict[str, Any]:
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED, "updates": []}
        if self._owner_jid is None:
            return {"ok": False, "reason": NOT_CONFIGURED, "updates": []}
        if self._transport is not None and hasattr(self._transport, "poll_updates"):
            res = await self._transport.poll_updates(cursor)
            return res if isinstance(res, dict) else {"ok": False, "reason": TRANSPORT_ERROR, "updates": []}
        return {"ok": True, "updates": [], "next_cursor": cursor}

    async def send_text(self, recipient: str | None, text: str) -> dict[str, Any]:
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        target = normalise_jid(recipient) or self._owner_jid
        if self._owner_jid is None or not target:
            return {"ok": False, "reason": NOT_CONFIGURED}
        if self._transport is not None and hasattr(self._transport, "send_text"):
            try:
                res = await self._transport.send_text(target, text)
                return res if isinstance(res, dict) else {"ok": bool(res)}
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "reason": TRANSPORT_ERROR, "detail": redact_text(type(exc).__name__)}
        return {
            "ok": False,
            "reason": "browser_session_not_connected",
            "detail": "Link WhatsApp Web in the Browser Viewport to send messages.",
        }

    async def send_media(
        self,
        recipient: str | None,
        file_path: str | Path,
        *,
        caption: str = "",
        allowed_roots: Sequence[Path] | None = None,
    ) -> dict[str, Any]:
        """Validate ``file_path`` FIRST (raising ``ValueError``), then send if configured."""
        resolved = validate_media_path(
            file_path,
            allowed_roots=allowed_roots,
            user_id=self._user_id,
            max_bytes=MAX_MEDIA_BYTES,
            allowed_exts=ALLOWED_MEDIA_EXTS,
        )
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        target = normalise_jid(recipient) or self._owner_jid
        if self._owner_jid is None or not target:
            return {"ok": False, "reason": NOT_CONFIGURED}
        if self._transport is not None and hasattr(self._transport, "send_media"):
            try:
                res = await self._transport.send_media(target, resolved, caption=caption)
                return res if isinstance(res, dict) else {"ok": bool(res)}
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "reason": TRANSPORT_ERROR, "detail": redact_text(type(exc).__name__)}
        return {
            "ok": False,
            "reason": "browser_session_not_connected",
            "detail": "Link WhatsApp Web in the Browser Viewport to send media.",
        }


class MetaCloudWhatsAppAdapter:
    """WhatsApp Cloud API adapter with pinned Graph API egress and Vault credentials."""

    adapter_name = "meta_cloud"

    def __init__(
        self,
        *,
        access_token: str | None = None,
        phone_number_id: str | None = None,
        allowed_whatsapp_jid: str | None = None,
        owner_jid: str | None = None,
        user_id: str | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._access_token = (access_token or "").strip()
        self._phone_number_id = normalise_jid(phone_number_id)
        raw_jid = allowed_whatsapp_jid if allowed_whatsapp_jid is not None else owner_jid
        self._owner_jid = normalise_jid(raw_jid)
        self._user_id = normalise_jid(user_id)
        self._http_transport = http_transport
        self._client: httpx.AsyncClient | None = None
        self._disconnected = False

    @property
    def owner_jid(self) -> str | None:
        return self._owner_jid

    @property
    def chat_id(self) -> str | None:
        return self._owner_jid

    @property
    def configured(self) -> bool:
        return (
            bool(self._access_token)
            and self._phone_number_id is not None
            and self._owner_jid is not None
            and not self._disconnected
        )

    @property
    def state(self) -> str:
        if self._disconnected:
            return DISCONNECTED
        return "configured" if self.configured else NOT_CONFIGURED

    def is_allowed(self, sender: str | None) -> bool:
        if self._owner_jid is None or not sender:
            return False
        sender_norm = str(sender).strip()
        if not sender_norm:
            return False
        if sender_norm.lower() == self._owner_jid.lower():
            return True
        return _jid_identity(sender_norm) == _jid_identity(self._owner_jid)

    def status(self) -> dict[str, Any]:
        missing: list[str] = []
        if not self._access_token:
            missing.append("meta_cloud_token")
        if not self._phone_number_id:
            missing.append("phone_number_id")
        if not self._owner_jid:
            missing.append("allowed_whatsapp_jid")
        return {
            "channel": "whatsapp",
            "adapter": self.adapter_name,
            "state": self.state,
            "configured": self.configured,
            "allowlist_configured": self._owner_jid is not None,
            "chat_pinned": self._owner_jid is not None,
            "pairing_supported": False,
            "missing": missing,
        }

    def start_pairing(self, user_id: str, *, run_id: str | None = None) -> dict[str, Any]:
        _ = (user_id, run_id)
        return {
            "ok": False,
            "state": self.state,
            "adapter": self.adapter_name,
            "detail": "Meta Cloud adapter uses permanent Cloud API credentials instead of QR pairing.",
        }

    def get_pairing_state(self, user_id: str) -> dict[str, Any]:
        _ = user_id
        return {
            "state": self.state,
            "adapter": self.adapter_name,
            "detail": "Meta Cloud adapter uses permanent Cloud API credentials.",
        }

    def disconnect(self, user_id: str | None = None) -> dict[str, Any]:
        _ = user_id
        self._access_token = ""
        self._disconnected = True
        client, self._client = self._client, None
        if client is not None:
            try:
                asyncio.get_running_loop().create_task(client.aclose())
            except RuntimeError:
                pass
        return {"ok": True, "state": DISCONNECTED, "adapter": self.adapter_name}

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=META_GRAPH_BASE,
                timeout=httpx.Timeout(15.0, connect=5.0),
                transport=self._http_transport,
            )
        return self._client

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._access_token}"}

    async def poll_updates(self, cursor: Any = None) -> dict[str, Any]:
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED, "updates": []}
        if not self.configured:
            return {"ok": False, "reason": NOT_CONFIGURED, "updates": []}
        return {"ok": True, "updates": [], "next_cursor": cursor}

    async def send_text(self, recipient: str | None, text: str) -> dict[str, Any]:
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        target = normalise_jid(recipient) or self._owner_jid
        if not self.configured or not target:
            return {"ok": False, "reason": NOT_CONFIGURED}
        to_digits = _jid_identity(target)
        payload = {
            "messaging_product": "whatsapp",
            "to": to_digits,
            "type": "text",
            "text": {"body": str(text)[:4096]},
        }
        with scrubbing_secret(self._access_token):
            try:
                resp = await self._http().post(
                    f"/{META_GRAPH_VERSION}/{self._phone_number_id}/messages",
                    json=payload,
                    headers=self._headers(),
                )
            except httpx.HTTPError as exc:
                safe = redact_text(f"{type(exc).__name__}: {exc}")
                logger.warning("meta_cloud send_text failed: %s", safe)
                return {"ok": False, "reason": TRANSPORT_ERROR, "detail": safe}
            try:
                body = resp.json()
            except ValueError:
                body = {}
        if resp.status_code >= 400:
            err_msg = ""
            if isinstance(body, dict) and isinstance(body.get("error"), dict):
                err_msg = str(body["error"].get("message") or "")
            return {
                "ok": False,
                "reason": TRANSPORT_ERROR,
                "detail": redact_text(err_msg or f"http_{resp.status_code}"),
            }
        return {"ok": True, "result": body if isinstance(body, dict) else {}}

    async def send_media(
        self,
        recipient: str | None,
        file_path: str | Path,
        *,
        caption: str = "",
        allowed_roots: Sequence[Path] | None = None,
    ) -> dict[str, Any]:
        """Validate ``file_path`` FIRST (raising ``ValueError``), then upload & send."""
        resolved = validate_media_path(
            file_path,
            allowed_roots=allowed_roots,
            user_id=self._user_id,
            max_bytes=MAX_MEDIA_BYTES,
            allowed_exts=ALLOWED_MEDIA_EXTS,
        )
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        target = normalise_jid(recipient) or self._owner_jid
        if not self.configured or not target:
            return {"ok": False, "reason": NOT_CONFIGURED}
        try:
            raw = resolved.read_bytes()
        except OSError:
            return {"ok": False, "reason": "file_missing"}

        mime = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
        is_image = resolved.suffix.lower() in ALLOWED_PHOTO_EXTS
        media_kind = "image" if is_image else "document"
        with scrubbing_secret(self._access_token):
            try:
                upload_resp = await self._http().post(
                    f"/{META_GRAPH_VERSION}/{self._phone_number_id}/media",
                    data={"messaging_product": "whatsapp", "type": mime},
                    files={"file": (resolved.name, raw, mime)},
                    headers=self._headers(),
                )
                upload_body = upload_resp.json()
            except httpx.HTTPError as exc:
                safe = redact_text(f"{type(exc).__name__}: {exc}")
                return {"ok": False, "reason": TRANSPORT_ERROR, "detail": safe}
            except ValueError:
                return {"ok": False, "reason": TRANSPORT_ERROR, "detail": "malformed_json"}

            if upload_resp.status_code >= 400 or not isinstance(upload_body, dict) or not upload_body.get("id"):
                return {
                    "ok": False,
                    "reason": TRANSPORT_ERROR,
                    "detail": redact_text(str(upload_body.get("error") if isinstance(upload_body, dict) else f"http_{upload_resp.status_code}")),
                }

            media_obj: dict[str, Any] = {"id": upload_body["id"]}
            if caption:
                media_obj["caption"] = str(caption)[:1024]
            if not is_image:
                media_obj["filename"] = resolved.name

            msg_payload = {
                "messaging_product": "whatsapp",
                "to": _jid_identity(target),
                "type": media_kind,
                media_kind: media_obj,
            }
            try:
                msg_resp = await self._http().post(
                    f"/{META_GRAPH_VERSION}/{self._phone_number_id}/messages",
                    json=msg_payload,
                    headers=self._headers(),
                )
                msg_body = msg_resp.json()
            except httpx.HTTPError as exc:
                safe = redact_text(f"{type(exc).__name__}: {exc}")
                return {"ok": False, "reason": TRANSPORT_ERROR, "detail": safe}
            except ValueError:
                msg_body = {}
        if msg_resp.status_code >= 400:
            return {
                "ok": False,
                "reason": TRANSPORT_ERROR,
                "detail": redact_text(f"http_{msg_resp.status_code}"),
            }
        return {"ok": True, "result": msg_body if isinstance(msg_body, dict) else {}}


def get_whatsapp_gateway(adapter_name: str = "playwright", **kwargs: Any) -> WhatsAppGateway:
    """Factory returning the requested :class:`WhatsAppGateway` implementation."""
    name = (adapter_name or "playwright").strip().lower()
    if name == "playwright":
        return PlaywrightWhatsAppAdapter(**kwargs)
    if name == "meta_cloud":
        return MetaCloudWhatsAppAdapter(**kwargs)
    raise ValueError(f"Unknown WhatsApp adapter: {adapter_name!r}")
