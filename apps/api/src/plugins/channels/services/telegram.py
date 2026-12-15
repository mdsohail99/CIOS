"""Telegram Bot API transport — long polling only, no webhooks (Phase 4.3 / B1, B7, B8).

Design constraints:
- Long polling (``getUpdates``) only — never webhooks.
- Per-user bot token is supplied from Vault by the caller; absent token or
  empty allowlist is a fail-closed ``not_configured`` state with zero network calls.
- Pinned egress ``API_BASE = "https://api.telegram.org"``.
- All error strings and logs pass through :func:`scrub_telegram_secrets` so bot
  tokens in Bot API URLs are never exposed.
- Poller leader lease helpers coordinate single active poller ownership via
  ``StateStore.acquire_lease``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

from ....core.redaction import redact_text, scrubbing_secret
from ....core.state_store import StateStore, get_state_store
from ....core.storage import get_artifact_dir, get_artifact_storage, user_artifact_prefix

logger = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"
POLL_TIMEOUT_S = 25
MAX_MEDIA_BYTES = 16 * 1024 * 1024
_CAPTION_MAX_CHARS = 1024
_MEDIA_GROUP_MAX_ITEMS = 10

ALLOWED_PHOTO_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
ALLOWED_DOC_EXTS = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".webp", ".txt"})

NOT_CONFIGURED = "not_configured"
DISCONNECTED = "disconnected"
TRANSPORT_ERROR = "transport_error"

_BOT_TOKEN_PATH_RE = re.compile(r"/bot[^/\s\"']+")
_SECRET_QUERY_RE = re.compile(r"([?&](?:key|token)=)[^&\s\"']+")


def scrub_telegram_secrets(text: str) -> str:
    """Scrub Bot API URL tokens and general secrets from text."""
    raw = str(text or "")
    if not raw:
        return raw
    scrubbed = _BOT_TOKEN_PATH_RE.sub("/bot[REDACTED:token]", raw)
    scrubbed = _SECRET_QUERY_RE.sub(r"\1[REDACTED:token]", scrubbed)
    return redact_text(scrubbed)


def _scrub_arg(value: Any) -> Any:
    if isinstance(value, (int, float, bool, type(None))):
        return value
    if isinstance(value, str):
        return scrub_telegram_secrets(value)
    text = str(value)
    cleaned = scrub_telegram_secrets(text)
    return cleaned if cleaned != text else value


class _SecretUrlLogFilter(logging.Filter):
    """Scrub Telegram bot tokens from httpx/httpcore/uvicorn log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = scrub_telegram_secrets(record.msg)
        else:
            record.msg = _scrub_arg(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_scrub_arg(arg) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _scrub_arg(v) for k, v in record.args.items()}
        elif record.args is not None:
            record.args = _scrub_arg(record.args)
        return True


def _install_httpx_log_filter() -> None:
    for name in (
        "httpx",
        "httpcore",
        "httpcore.http11",
        "httpcore.connection",
        "uvicorn.access",
        "uvicorn.error",
    ):
        target = logging.getLogger(name)
        if not any(isinstance(flt, _SecretUrlLogFilter) for flt in target.filters):
            target.addFilter(_SecretUrlLogFilter())


_install_httpx_log_filter()


def normalise_id(value: Any) -> str | None:
    """Normalise a user/chat identifier to a non-empty string, else ``None``."""
    text = str(value).strip() if value is not None else ""
    return text or None


def _default_media_roots(user_id: str | None = None) -> list[Path]:
    storage = get_artifact_storage()
    root = getattr(storage, "root", None)
    base = Path(root) if root is not None else get_artifact_dir()
    uid = normalise_id(user_id)
    if uid:
        return [base / user_artifact_prefix(uid).rstrip("/")]
    return [base]


def validate_media_path(
    file_path: str | Path,
    *,
    allowed_roots: Sequence[Path] | None = None,
    user_id: str | None = None,
    max_bytes: int = MAX_MEDIA_BYTES,
    allowed_exts: frozenset[str] = ALLOWED_DOC_EXTS,
) -> Path:
    """Resolve ``file_path`` via realpath and enforce root containment, ext, and size."""
    raw = str(file_path or "").strip() if file_path is not None else ""
    if not raw or "\x00" in raw:
        raise ValueError("file_missing")
    resolved = Path(os.path.realpath(raw))
    roots_in = allowed_roots if allowed_roots is not None else _default_media_roots(user_id)
    resolved_roots = [Path(os.path.realpath(r)) for r in roots_in if r is not None]
    if not resolved_roots or not any(
        resolved != root and resolved.is_relative_to(root) for root in resolved_roots
    ):
        raise ValueError("path_outside_allowed_roots")
    if allowed_exts is not None and resolved.suffix.lower() not in allowed_exts:
        raise ValueError("unsupported_media_type")
    if not resolved.is_file():
        raise ValueError("file_missing")
    size = resolved.stat().st_size
    if size <= 0:
        raise ValueError("file_empty")
    if size > max_bytes:
        raise ValueError("file_too_large")
    return resolved


def _safe_upload_filename(filename: str | None, *, fallback: str) -> str:
    candidate = str(filename or "").replace("\\", "/").split("/")[-1]
    candidate = re.sub(r"[\x00-\x1f\x7f]+", "", candidate).strip().lstrip(".")
    if candidate:
        return candidate[:180]
    fb = str(fallback or "document").replace("\\", "/").split("/")[-1]
    fb = re.sub(r"[\x00-\x1f\x7f]+", "", fb).strip().lstrip(".")
    return (fb or "document")[:180]


def _poller_lease_key(user_id: str | None = None) -> str:
    uid = normalise_id(user_id)
    return f"channels:telegram:poller:{uid}" if uid else "channels:telegram:poller"


def acquire_poller_lease(
    owner_id: str,
    *,
    user_id: str | None = None,
    ttl_seconds: float = 35.0,
    store: StateStore | None = None,
) -> bool:
    """Acquire exclusive Telegram poller leadership lease in StateStore."""
    st = store or get_state_store()
    return st.acquire_lease(_poller_lease_key(user_id), owner_id, ttl_seconds)


def renew_poller_lease(
    owner_id: str,
    *,
    user_id: str | None = None,
    ttl_seconds: float = 35.0,
    store: StateStore | None = None,
) -> bool:
    """Renew an active Telegram poller leadership lease in StateStore."""
    st = store or get_state_store()
    return st.renew_lease(_poller_lease_key(user_id), owner_id, ttl_seconds)


def release_poller_lease(
    owner_id: str,
    *,
    user_id: str | None = None,
    store: StateStore | None = None,
) -> bool:
    """Release an active Telegram poller leadership lease in StateStore."""
    st = store or get_state_store()
    return st.release_lease(_poller_lease_key(user_id), owner_id)


def _result(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {"ok": False, "reason": TRANSPORT_ERROR, "detail": f"http_{response.status_code}"}
    if not isinstance(body, dict):
        return {"ok": False, "reason": TRANSPORT_ERROR, "detail": "malformed_body"}
    if body.get("ok") is True:
        return {"ok": True, "result": body.get("result")}
    detail = scrub_telegram_secrets(str(body.get("description") or f"http_{response.status_code}"))
    return {"ok": False, "reason": TRANSPORT_ERROR, "detail": detail}


BOT_COMMANDS: list[dict[str, str]] = [
    {"command": "status", "description": "Show pending applications and active queue"},
    {"command": "questions", "description": "List pending screening questions"},
    {"command": "answer", "description": "Answer a screening question (/answer <num> <text>)"},
    {"command": "threads", "description": "List or switch assistant conversations"},
    {"command": "new", "description": "Start a new assistant conversation"},
    {"command": "help", "description": "Show available CIOS commands"},
]


class TelegramTransport:
    """Minimal fail-closed Telegram Bot API client (long polling only)."""

    def __init__(
        self,
        token: str | None = None,
        *,
        allowed_user_id: str | int | None = None,
        chat_id: str | int | None = None,
        user_id: str | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = (token or "").strip()
        self._allowed_user_id = normalise_id(allowed_user_id)
        self._chat_id = normalise_id(chat_id)
        self._user_id = normalise_id(user_id)
        self._http_transport = http_transport
        self._client: httpx.AsyncClient | None = None
        self._disconnected = False

    @property
    def configured(self) -> bool:
        return (
            bool(self._token)
            and self._allowed_user_id is not None
            and not self._disconnected
        )

    @property
    def state(self) -> str:
        if self._disconnected:
            return DISCONNECTED
        return "configured" if self.configured else NOT_CONFIGURED

    @property
    def allowed_user_id(self) -> str | None:
        return self._allowed_user_id

    @property
    def chat_id(self) -> str | None:
        return self._chat_id

    def is_allowed(self, sender_id: str | int | None) -> bool:
        """Fail-closed sender allowlist: unset allowlist allows nobody."""
        if self._allowed_user_id is None or sender_id is None:
            return False
        sender_norm = normalise_id(sender_id)
        return sender_norm is not None and sender_norm == self._allowed_user_id

    def status(self) -> dict[str, Any]:
        """Non-sensitive status snapshot; never includes the bot token."""
        missing: list[str] = []
        if not self._token:
            missing.append("bot_token")
        if self._allowed_user_id is None:
            missing.append("allowed_telegram_user_id")
        return {
            "channel": "telegram",
            "state": self.state,
            "configured": self.configured,
            "allowlist_configured": self._allowed_user_id is not None,
            "chat_pinned": self._chat_id is not None,
            "polling": True,
            "transport": "getUpdates",
            "missing": missing,
        }

    def disconnect(self) -> None:
        """Wipe runtime token state and refuse subsequent operations."""
        self._token = ""
        self._disconnected = True
        client, self._client = self._client, None
        if client is not None:
            try:
                asyncio.get_running_loop().create_task(client.aclose())
            except RuntimeError:
                pass

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=API_BASE,
                timeout=httpx.Timeout(POLL_TIMEOUT_S + 10, connect=10.0),
                transport=self._http_transport,
            )
        return self._client

    def _url(self, method: str) -> str:
        return f"/bot{self._token}/{method}"

    def _httpx_error(self, op: str, exc: httpx.HTTPError) -> dict[str, Any]:
        safe_detail = scrub_telegram_secrets(f"{type(exc).__name__}: {exc}")
        logger.warning("telegram %s failed: %s", op, safe_detail)
        return {"ok": False, "reason": TRANSPORT_ERROR, "detail": safe_detail}

    async def poll(
        self,
        offset: int | None = None,
        *,
        timeout: int = POLL_TIMEOUT_S,
    ) -> dict[str, Any]:
        """Fetch pending updates via ``getUpdates`` (never webhooks)."""
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED, "updates": []}
        if not self.configured:
            return {"ok": False, "reason": NOT_CONFIGURED, "updates": []}
        params: dict[str, Any] = {"timeout": int(timeout)}
        if offset is not None:
            params["offset"] = offset
        with scrubbing_secret(self._token):
            try:
                response = await self._http().get(self._url("getUpdates"), params=params)
            except httpx.HTTPError as exc:
                err = self._httpx_error("poll", exc)
                err["updates"] = []
                return err
            result = _result(response)
        if not result.get("ok"):
            result.setdefault("updates", [])
            return result
        payload = result.get("result")
        result["updates"] = (
            [u for u in payload if isinstance(u, dict)] if isinstance(payload, list) else []
        )
        return result

    async def send(
        self,
        chat_id: str | int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = "HTML",
    ) -> dict[str, Any]:
        """Send a text message via Bot API ``sendMessage``."""
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        if not self._token:
            return {"ok": False, "reason": NOT_CONFIGURED}
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = reply_markup
        with scrubbing_secret(self._token):
            try:
                response = await self._http().post(self._url("sendMessage"), json=payload)
            except httpx.HTTPError as exc:
                return self._httpx_error("send", exc)
            return _result(response)

    async def send_photo(
        self,
        chat_id: int | str,
        file_path: str | Path,
        *,
        caption: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = "HTML",
        allowed_roots: Sequence[Path] | None = None,
    ) -> dict[str, Any]:
        """Validate ``file_path`` via :func:`validate_media_path` and upload via ``sendPhoto``."""
        path = validate_media_path(
            file_path,
            allowed_roots=allowed_roots,
            user_id=self._user_id,
            max_bytes=MAX_MEDIA_BYTES,
            allowed_exts=ALLOWED_PHOTO_EXTS,
        )
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        if not self._token:
            return {"ok": False, "reason": NOT_CONFIGURED}
        try:
            raw = path.read_bytes()
        except OSError:
            return {"ok": False, "reason": "file_missing"}

        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        data: dict[str, str] = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = str(caption)[:_CAPTION_MAX_CHARS]
            if parse_mode:
                data["parse_mode"] = parse_mode
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)
        files = {"photo": (path.name, raw, mime)}
        with scrubbing_secret(self._token):
            try:
                response = await self._http().post(
                    self._url("sendPhoto"), data=data, files=files
                )
            except httpx.HTTPError as exc:
                return self._httpx_error("sendPhoto", exc)
            return _result(response)

    async def send_document(
        self,
        chat_id: int | str,
        file_path: str | Path,
        *,
        caption: str | None = None,
        filename: str | None = None,
        parse_mode: str | None = "HTML",
        allowed_roots: Sequence[Path] | None = None,
    ) -> dict[str, Any]:
        """Validate ``file_path`` via :func:`validate_media_path` and upload via ``sendDocument``."""
        path = validate_media_path(
            file_path,
            allowed_roots=allowed_roots,
            user_id=self._user_id,
            max_bytes=MAX_MEDIA_BYTES,
            allowed_exts=ALLOWED_DOC_EXTS,
        )
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        if not self._token:
            return {"ok": False, "reason": NOT_CONFIGURED}
        try:
            raw = path.read_bytes()
        except OSError:
            return {"ok": False, "reason": "file_missing"}

        safe_name = _safe_upload_filename(filename, fallback=path.name)
        mime = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        data: dict[str, str] = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = str(caption)[:_CAPTION_MAX_CHARS]
            if parse_mode:
                data["parse_mode"] = parse_mode
        files = {"document": (safe_name, raw, mime)}
        with scrubbing_secret(self._token):
            try:
                response = await self._http().post(
                    self._url("sendDocument"), data=data, files=files
                )
            except httpx.HTTPError as exc:
                return self._httpx_error("sendDocument", exc)
            return _result(response)

    async def send_media_group(
        self,
        chat_id: int | str,
        photo_paths: list[str | Path],
        *,
        captions: list[str] | None = None,
        parse_mode: str | None = "HTML",
        allowed_roots: Sequence[Path] | None = None,
    ) -> dict[str, Any]:
        """Validate and upload 1+ photos in batches of up to 10 via ``sendMediaGroup``."""
        valid_items: list[tuple[Path, str | None]] = []
        for idx, candidate in enumerate(photo_paths or []):
            cap = captions[idx] if captions and idx < len(captions) else None
            path = validate_media_path(
                candidate,
                allowed_roots=allowed_roots,
                user_id=self._user_id,
                max_bytes=MAX_MEDIA_BYTES,
                allowed_exts=ALLOWED_PHOTO_EXTS,
            )
            valid_items.append((path, cap))

        if not valid_items:
            return {"ok": False, "reason": "file_missing"}
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        if not self._token:
            return {"ok": False, "reason": NOT_CONFIGURED}
        if len(valid_items) == 1:
            only_path, only_cap = valid_items[0]
            return await self.send_photo(
                chat_id,
                only_path,
                caption=only_cap,
                parse_mode=parse_mode,
                allowed_roots=allowed_roots,
            )

        sent_results: list[Any] = []
        for start in range(0, len(valid_items), _MEDIA_GROUP_MAX_ITEMS):
            chunk = valid_items[start : start + _MEDIA_GROUP_MAX_ITEMS]
            if len(chunk) == 1:
                tail = await self.send_photo(
                    chat_id,
                    chunk[0][0],
                    caption=chunk[0][1],
                    parse_mode=parse_mode,
                    allowed_roots=allowed_roots,
                )
                if not tail.get("ok"):
                    return tail
                sent_results.append(tail.get("result"))
                continue

            media_payload: list[dict[str, Any]] = []
            files: dict[str, tuple[str, bytes, str]] = {}
            try:
                for idx, (path, cap) in enumerate(chunk):
                    attach_key = f"photo{idx}"
                    entry: dict[str, Any] = {
                        "type": "photo",
                        "media": f"attach://{attach_key}",
                    }
                    if cap:
                        entry["caption"] = str(cap)[:_CAPTION_MAX_CHARS]
                        if parse_mode:
                            entry["parse_mode"] = parse_mode
                    media_payload.append(entry)
                    mime = mimetypes.guess_type(path.name)[0] or "image/png"
                    files[attach_key] = (path.name, path.read_bytes(), mime)
            except OSError:
                return {"ok": False, "reason": "file_missing"}

            data = {"chat_id": str(chat_id), "media": json.dumps(media_payload)}
            with scrubbing_secret(self._token):
                try:
                    response = await self._http().post(
                        self._url("sendMediaGroup"), data=data, files=files
                    )
                except httpx.HTTPError as exc:
                    return self._httpx_error("sendMediaGroup", exc)
                res = _result(response)
            if not res.get("ok"):
                return res
            chunk_result = res.get("result")
            if isinstance(chunk_result, list):
                sent_results.extend(chunk_result)
            elif chunk_result is not None:
                sent_results.append(chunk_result)

        return {"ok": True, "result": sent_results}

    async def answer_callback(
        self, callback_query_id: str, text: str | None = None
    ) -> dict[str, Any]:
        """Acknowledge a Telegram callback query (best-effort)."""
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        if not self._token or not callback_query_id:
            return {"ok": False, "reason": NOT_CONFIGURED}
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = str(text)[:180]
        with scrubbing_secret(self._token):
            try:
                response = await self._http().post(
                    self._url("answerCallbackQuery"), json=payload
                )
            except httpx.HTTPError as exc:
                return self._httpx_error("answerCallbackQuery", exc)
            return _result(response)

    async def send_chat_action(
        self, chat_id: int | str, action: str = "typing"
    ) -> dict[str, Any]:
        """Send transient chat indicator (e.g. 'typing') while the assistant runs."""
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        if not self._token:
            return {"ok": False, "reason": NOT_CONFIGURED}
        with scrubbing_secret(self._token):
            try:
                response = await self._http().post(
                    self._url("sendChatAction"),
                    json={"chat_id": chat_id, "action": action or "typing"},
                )
            except httpx.HTTPError as exc:
                return self._httpx_error("sendChatAction", exc)
            return _result(response)

    async def set_my_commands(
        self, commands: list[dict[str, str]] | None = None
    ) -> dict[str, Any]:
        """Register native slash-command menu hints with Telegram Bot API."""
        if self._disconnected:
            return {"ok": False, "reason": DISCONNECTED}
        if not self._token:
            return {"ok": False, "reason": NOT_CONFIGURED}
        payload = {"commands": commands if commands is not None else BOT_COMMANDS}
        with scrubbing_secret(self._token):
            try:
                response = await self._http().post(
                    self._url("setMyCommands"), json=payload
                )
            except httpx.HTTPError as exc:
                return self._httpx_error("setMyCommands", exc)
            return _result(response)

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()
