"""Playwright WhatsApp Web DOM transport bound to the user's Browser Viewport session.

Replaces external Node/socket daemons with a pure-Python transport running on the
user's persistent Chromium session (``browser_store``):
- Detects QR-scan completion when WhatsApp Web mounts the chat list (``#pane-side``
  or ``[data-testid="chat-list"]``).
- Sends outbound text and file attachments into the owner/target chat on the
  session's dedicated Playwright thread via ``_run_on_browser_thread``.
- Polls inbound messages (including self-chat "Message Yourself" turns while
  filtering out the bot's own echoed replies via rolling fingerprints) so the
  Channels dispatcher can handle both ``AP``/``RJ`` approvals and full CIOS
  assistant chat remotely.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ....core.redaction import redact_text
from ....core.state_store import StateStore, get_state_store
from .. import browser_store

logger = logging.getLogger(__name__)

_PAIRING_PREFIX = "channels:wa:pairing:"
_SENT_FINGERPRINTS_MAX = 64
_SEEN_IDS_MAX = 200
_DIGITS_RE = re.compile(r"\D+")

# Resilient WhatsApp Web DOM selectors (fallbacks ordered newest -> legacy).
_CHECK_PAIRED_JS = """
() => {
  const url = String(window.location.href || '');
  if (!url.includes('web.whatsapp.com')) return { paired: false, reason: 'wrong_url' };
  const hasPane = Boolean(
    document.querySelector('#pane-side') ||
    document.querySelector('[data-testid="chat-list"]') ||
    document.querySelector('[aria-label="Chat list"]')
  );
  const hasQr = Boolean(
    document.querySelector('[data-testid="qrcode"]') ||
    document.querySelector('canvas[aria-label*="Scan"]') ||
    document.querySelector('canvas[aria-label*="QR"]')
  );
  return { paired: hasPane && !hasQr, hasPane, hasQr };
}
"""

_READ_MESSAGES_JS = """
() => {
  const main = document.querySelector('#main');
  if (!main) return [];
  const rows = Array.from(main.querySelectorAll('div[data-id], div.message-in, div.message-out'));
  const seen = new Set();
  const out = [];
  for (const row of rows) {
    const id = row.getAttribute('data-id') || '';
    const isIn = row.classList.contains('message-in') || Boolean(row.closest('.message-in')) || id.startsWith('false_');
    const isOut = row.classList.contains('message-out') || Boolean(row.closest('.message-out')) || id.startsWith('true_');
    if (!isIn && !isOut) continue;
    const textEl =
      row.querySelector('span.selectable-text') ||
      row.querySelector('[data-testid="msg-container"] span[dir="ltr"], [data-testid="msg-container"] span[dir="auto"]') ||
      row.querySelector('span[dir="ltr"], span[dir="auto"]');
    const text = (textEl ? (textEl.innerText || textEl.textContent || '') : '').trim();
    if (!text) continue;
    const key = id || `${isIn ? 'in' : 'out'}:${text.slice(0, 120)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ id: key, direction: isIn ? 'in' : 'out', text });
  }
  return out.slice(-25);
}
"""


def _pairing_key(user_id: str) -> str:
    return f"{_PAIRING_PREFIX}{user_id}"


def _phone_digits(jid: str | None) -> str:
    if not jid:
        return ""
    local = str(jid).strip().split("@", 1)[0]
    return _DIGITS_RE.sub("", local)


def _fingerprint(text: str) -> str:
    normalized = " ".join(str(text or "").strip().split()).lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


class PlaywrightWhatsAppWebTransport:
    """Live Playwright transport for ``PlaywrightWhatsAppAdapter``."""

    def __init__(
        self,
        *,
        user_id: str,
        owner_jid: str | None = None,
        store: StateStore | None = None,
    ) -> None:
        self._user_id = str(user_id).strip()
        self._owner_jid = str(owner_jid).strip() if owner_jid else None
        self._store = store
        self._sent_fingerprints: deque[str] = deque(maxlen=_SENT_FINGERPRINTS_MAX)

    def _get_store(self) -> StateStore:
        return self._store or get_state_store()

    def _find_session(self) -> Any | None:
        """Locate the user's active WhatsApp Web BrowserSession, if any."""
        pairing = self._get_store().get(_pairing_key(self._user_id))
        if isinstance(pairing, dict):
            run_id = pairing.get("browserRunId")
            if isinstance(run_id, str) and run_id:
                sess = browser_store.get(run_id)
                if sess is not None and not getattr(sess, "closing", False):
                    return sess
        # Fall back to scanning user's registered sessions for web.whatsapp.com.
        for sess in browser_store.list_for_user(self._user_id):
            if getattr(sess, "closing", False):
                continue
            url = str(getattr(sess, "current_url", "") or "").lower()
            title = str(getattr(sess, "job_title", "") or "").lower()
            if "whatsapp" in url or "whatsapp" in title:
                return sess
        return None

    def _is_session_live(self, session: Any | None) -> bool:
        if session is None:
            return False
        if getattr(session, "closing", False):
            return False
        return bool(getattr(session, "live", False) and getattr(session, "_page", None) is not None)

    def _mark_connected(self, run_id: str | None) -> None:
        key = _pairing_key(self._user_id)
        existing = self._get_store().get(key)
        payload: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
        payload.update(
            {
                "ok": True,
                "state": "connected",
                "adapter": "playwright",
                "detail": "Linked device connected.",
                "pairedAt": payload.get("pairedAt") or datetime.now(UTC).isoformat(),
            }
        )
        if run_id:
            payload["browserRunId"] = run_id
        payload.pop("expiresAt", None)
        self._get_store().set(key, payload)

    def check_paired_sync(self) -> bool:
        """Synchronously inspect the live BrowserSession DOM for QR completion."""
        session = self._find_session()
        if session is None or not self._is_session_live(session):
            return False

        def _probe() -> bool:
            page = getattr(session, "_page", None)
            if page is None:
                return False
            res = page.evaluate(_CHECK_PAIRED_JS)
            return bool(isinstance(res, dict) and res.get("paired"))

        try:
            paired = bool(session._run_on_browser_thread(_probe))
        except Exception as exc:  # noqa: BLE001
            logger.debug("wa_check_paired_failed err=%s", type(exc).__name__)
            return False
        if paired:
            self._mark_connected(getattr(session, "run_id", None))
        return paired

    def check_paired(self) -> bool:
        """Alias used by ``PlaywrightWhatsAppAdapter.get_pairing_state``."""
        return self.check_paired_sync()

    def _open_chat_on_page(self, page: Any, target: str) -> bool:
        """Ensure the target chat (phone digits or self-chat) is active in ``#main``."""
        digits = _phone_digits(target)
        # If #main already has a compose box open and matches target digits, stay on it.
        has_compose = page.evaluate(
            """() => Boolean(
                document.querySelector('footer div[contenteditable="true"]') ||
                document.querySelector('[data-testid="conversation-compose-box-input"]')
            )"""
        )
        if has_compose and not digits:
            return True
        if digits:
            current_url = str(getattr(page, "url", "") or "")
            if f"phone={digits}" not in current_url or not has_compose:
                page.goto(
                    f"https://web.whatsapp.com/send?phone={digits}",
                    wait_until="domcontentloaded",
                    timeout=20000,
                )
                try:
                    page.wait_for_selector(
                        'footer div[contenteditable="true"], [data-testid="conversation-compose-box-input"]',
                        timeout=12000,
                    )
                except Exception:  # noqa: BLE001
                    return False
            return True
        return bool(has_compose)

    def _record_sent(self, text: str) -> None:
        if text:
            self._sent_fingerprints.append(_fingerprint(text))
            store_key = f"channels:wa:sent:{self._user_id}"
            existing = self._get_store().get(store_key)
            fp_list = list(existing) if isinstance(existing, list) else []
            fp = _fingerprint(text)
            if fp not in fp_list:
                fp_list.append(fp)
            self._get_store().set(store_key, fp_list[-_SENT_FINGERPRINTS_MAX:], ttl_seconds=86400)

    def _known_sent_fingerprints(self) -> set[str]:
        fps = set(self._sent_fingerprints)
        existing = self._get_store().get(f"channels:wa:sent:{self._user_id}")
        if isinstance(existing, list):
            fps.update(str(item) for item in existing)
        return fps

    async def send_text(self, target: str, text: str) -> dict[str, Any]:
        session = self._find_session()
        if session is None or not self._is_session_live(session):
            return {
                "ok": False,
                "reason": "browser_session_not_connected",
                "detail": "Link WhatsApp Web in the Browser Viewport to send messages.",
            }
        body = str(text or "").strip()
        if not body:
            return {"ok": False, "reason": "empty_message"}

        def _do_send() -> dict[str, Any]:
            page = getattr(session, "_page", None)
            if page is None:
                return {"ok": False, "reason": "browser_session_not_connected"}
            paired_res = page.evaluate(_CHECK_PAIRED_JS)
            if not (isinstance(paired_res, dict) and paired_res.get("paired")):
                return {
                    "ok": False,
                    "reason": "browser_session_not_connected",
                    "detail": "WhatsApp Web QR pairing is not complete yet.",
                }
            self._mark_connected(getattr(session, "run_id", None))
            if not self._open_chat_on_page(page, target):
                return {"ok": False, "reason": "chat_open_failed", "detail": "Could not open WhatsApp chat composer."}
            composer = page.locator(
                'footer div[contenteditable="true"], [data-testid="conversation-compose-box-input"]'
            ).first
            composer.click()
            composer.fill(body)
            page.keyboard.press("Enter")
            self._record_sent(body)
            return {"ok": True, "adapter": "playwright"}

        try:
            return await asyncio.to_thread(session._run_on_browser_thread, _do_send)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": "transport_error", "detail": redact_text(type(exc).__name__)}

    async def send_media(
        self,
        target: str,
        file_path: Path,
        *,
        caption: str = "",
    ) -> dict[str, Any]:
        session = self._find_session()
        if session is None or not self._is_session_live(session):
            return {
                "ok": False,
                "reason": "browser_session_not_connected",
                "detail": "Link WhatsApp Web in the Browser Viewport to send media.",
            }

        def _do_send_media() -> dict[str, Any]:
            page = getattr(session, "_page", None)
            if page is None:
                return {"ok": False, "reason": "browser_session_not_connected"}
            paired_res = page.evaluate(_CHECK_PAIRED_JS)
            if not (isinstance(paired_res, dict) and paired_res.get("paired")):
                return {
                    "ok": False,
                    "reason": "browser_session_not_connected",
                    "detail": "WhatsApp Web QR pairing is not complete yet.",
                }
            self._mark_connected(getattr(session, "run_id", None))
            if not self._open_chat_on_page(page, target):
                return {"ok": False, "reason": "chat_open_failed"}
            attach = page.locator(
                'button[aria-label="Attach"], [data-testid="clip"], [data-icon="plus"]'
            ).first
            attach.click()
            file_input = page.locator('input[type="file"]').first
            file_input.set_input_files(str(file_path))
            if caption:
                cap_box = page.locator(
                    'div[contenteditable="true"][data-tab], [data-testid="media-caption-input-container"] div[contenteditable="true"]'
                ).last
                cap_box.click()
                cap_box.fill(caption)
                self._record_sent(caption)
            send_btn = page.locator('[data-testid="send"], span[data-icon="send"], button[aria-label="Send"]').first
            send_btn.click()
            return {"ok": True, "adapter": "playwright"}

        try:
            return await asyncio.to_thread(session._run_on_browser_thread, _do_send_media)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": "transport_error", "detail": redact_text(type(exc).__name__)}

    async def poll_updates(self, cursor: Any = None) -> dict[str, Any]:
        session = self._find_session()
        if session is None or not self._is_session_live(session):
            return {"ok": True, "updates": [], "next_cursor": cursor}

        seen_list: list[str] = list(cursor) if isinstance(cursor, list) else []
        seen_set = set(seen_list)
        sent_fps = self._known_sent_fingerprints()
        owner_jid = self._owner_jid or ""

        def _do_poll() -> dict[str, Any]:
            page = getattr(session, "_page", None)
            if page is None:
                return {"ok": True, "updates": [], "next_cursor": seen_list}
            paired_res = page.evaluate(_CHECK_PAIRED_JS)
            if not (isinstance(paired_res, dict) and paired_res.get("paired")):
                return {"ok": True, "updates": [], "next_cursor": seen_list}
            self._mark_connected(getattr(session, "run_id", None))
            if owner_jid:
                self._open_chat_on_page(page, owner_jid)
            raw_msgs = page.evaluate(_READ_MESSAGES_JS)
            if not isinstance(raw_msgs, list):
                return {"ok": True, "updates": [], "next_cursor": seen_list}

            updates: list[dict[str, Any]] = []
            next_seen = list(seen_list)
            # On the very first poll with no cursor, seed existing history as seen so
            # we never replay old pre-connection messages into the AI agent.
            is_bootstrap = cursor is None
            for item in raw_msgs:
                if not isinstance(item, dict):
                    continue
                msg_id = str(item.get("id") or "")
                text = str(item.get("text") or "").strip()
                if not msg_id or not text:
                    continue
                if msg_id in seen_set:
                    continue
                seen_set.add(msg_id)
                next_seen.append(msg_id)
                if is_bootstrap:
                    continue
                # Skip our own outgoing bot replies in self-chat.
                if _fingerprint(text) in sent_fps:
                    continue
                updates.append(
                    {
                        "id": msg_id,
                        "from": owner_jid,
                        "text": text,
                    }
                )
            return {
                "ok": True,
                "updates": updates,
                "next_cursor": next_seen[-_SEEN_IDS_MAX:],
            }

        try:
            return await asyncio.to_thread(session._run_on_browser_thread, _do_poll)
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "reason": "transport_error",
                "detail": redact_text(type(exc).__name__),
                "updates": [],
                "next_cursor": cursor,
            }

    def close(self) -> None:
        session = self._find_session()
        if session is not None:
            run_id = getattr(session, "run_id", None)
            if run_id:
                browser_store.close_session(run_id)


def observe_pairing_until_connected(
    user_id: str,
    run_id: str,
    *,
    timeout_seconds: float = 180.0,
    poll_interval: float = 2.0,
) -> bool:
    """Background helper: watch the pairing BrowserSession until QR scan completes."""
    transport = PlaywrightWhatsAppWebTransport(user_id=user_id)
    deadline = time.monotonic() + max(1.0, timeout_seconds)
    while time.monotonic() < deadline:
        sess = browser_store.get(run_id)
        if sess is None or getattr(sess, "closing", False):
            return False
        if transport.check_paired_sync():
            return True
        time.sleep(poll_interval)
    return False
