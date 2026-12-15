"""Conservative pre-submit readiness and post-submit employer-receipt verification.

Ported from CIOS V2 (`core/submission_verification.py`) for CIOS V3 BrowserSubAgent
explicit auto-submit verification:
- Uncertain or silent redirects NEVER become ``outcome="applied"``; they fall
  back conservatively to ``outcome="submission-unknown"``.
- Missing required fields or cross-origin frames block submit BEFORE clicking.
- User takeover / paused sessions block submit BEFORE clicking.
- Confirmation receipts strictly require ``receipt.get("confirmed") is True``.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import logging
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from . import form_decoder as _fd_mod

log = logging.getLogger(__name__)


def _load_sibling_form_decoder() -> Any:
    path = Path(__file__).with_name("form_decoder.py")
    if "cios_form_decoder" in sys.modules:
        return sys.modules["cios_form_decoder"]
    spec = importlib.util.spec_from_file_location("cios_form_decoder", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load sibling form_decoder from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
    return mod


try:
    from . import form_decoder as _form_decoder
except ImportError:
    try:
        import form_decoder as _form_decoder  # type: ignore[import-not-found,no-redef]
    except ImportError:
        _form_decoder = _load_sibling_form_decoder()

if TYPE_CHECKING:
    form_decoder: Any = _fd_mod
else:
    form_decoder = _form_decoder

# Affirmative copy an employer only shows once an application is actually received.
# Refuses ambiguous phrases ("your application is complete", "thank you for your
# interest", "your application was sent") and guards bare "application received"
# against process text like "an application received after the deadline".
_ACCEPTANCE = re.compile(
    r"(?:"
    r"your application (?:has been |was )?(?:successfully )?(?:received|submitted)"
    r"|(?:we(?: have|[\u2019']ve)? )?received your application"
    r"|(?<![A-Za-z] )application (?:received|submitted)"
    r"|(?:thank you|thanks) for (?:applying|your application)"
    r"|application submitted successfully"
    r")",
    re.IGNORECASE,
)

_REJECTION = re.compile(
    r"(?:"
    r"please correct"
    r"|submission failed"
    r"|unable to submit"
    r"|there (?:was|is) an error"
    r"|please complete all required"
    r")",
    re.IGNORECASE,
)

_CONFIRMATION_URL_RE = re.compile(
    r"(?:/(?:confirmation|thank[-_]?you|submitted|success|complete)\b|[?&]submitted=true\b)",
    re.IGNORECASE,
)

_REFERENCE_RE = re.compile(
    r"\b(?:ref(?:erence)?|confirmation)\s*(?:no\.?|num(?:ber)?|id|code)?\s*"
    r"(?:#|:|\bis\b)\s*([A-Za-z0-9][A-Za-z0-9_-]{2,40})\b"
    r"|\b(?:ref|confirmation)\s*#\s*([A-Za-z0-9][A-Za-z0-9_-]{2,40})\b",
    re.IGNORECASE,
)

_CONTROL_TAKEOVER_EXCEPTIONS = frozenset(
    {"BrowserPaused", "BrowserUserControl", "NeedsUserTakeover"}
)


def _snapshot_visible_fields(snapshot: Any) -> list[dict[str, Any]]:
    vis = getattr(snapshot, "visible_fields", None)
    if isinstance(vis, list):
        return vis
    raw = getattr(snapshot, "fields", None) or []
    return [f for f in raw if isinstance(f, dict) and f.get("visible", True)]


def _field_label_for(snapshot: Any, field: dict[str, Any]) -> str:
    if hasattr(snapshot, "field_label") and callable(snapshot.field_label):
        label = str(snapshot.field_label(field) or "").strip()
        if label:
            return label
    for key in ("label", "placeholder", "group_label", "name", "id"):
        val = str(field.get(key) or "").strip()
        if val:
            return val
    return "Required field"


def incomplete_fields(snapshot: Any) -> list[dict[str, str]]:
    """Return missing required or invalid visible fields plus cross-origin frame blockers."""
    problems: list[dict[str, str]] = []
    visible_fields = _snapshot_visible_fields(snapshot)

    for f in visible_fields:
        ftype = str(f.get("type") or "").lower()
        if ftype in {"hidden", "submit", "button", "image"} or f.get("disabled"):
            continue
        missing = False
        if f.get("required"):
            if ftype == "file":
                missing = not f.get("files")
            elif ftype == "checkbox":
                missing = not f.get("checked")
            elif ftype == "radio":
                fname = f.get("name")
                missing = not any(
                    r.get("checked") for r in visible_fields if r.get("name") == fname
                )
            else:
                missing = not str(f.get("value") or "").strip()
        if missing or f.get("invalid"):
            problems.append(
                {
                    "label": _field_label_for(snapshot, f),
                    "reason": str(
                        f.get("validation_message") or "Required value missing or invalid"
                    ),
                }
            )

    if getattr(snapshot, "cross_origin_frames", 0):
        problems.append(
            {
                "label": "Embedded form",
                "reason": "Cross-origin fields require manual verification",
            }
        )
    return problems


def confirmed_receipt(receipt: dict[str, Any] | None) -> bool:
    """Strict canonical ``applied`` gate: requires ``receipt.get("confirmed") is True``."""
    return isinstance(receipt, dict) and receipt.get("confirmed") is True


def _extract_reference_number(text: str) -> str | None:
    match = _REFERENCE_RE.search(text or "")
    if not match:
        return None
    return match.group(1) or match.group(2)


def acceptance_receipt(
    before_snapshot: Any,
    after_snapshot: Any,
) -> dict[str, Any] | None:
    """Verify post-submit employer confirmation conservatively from DOM transition."""
    before_text = str(getattr(before_snapshot, "body_text", None) or "")
    before_url = str(getattr(before_snapshot, "url", None) or "")
    after_text = str(getattr(after_snapshot, "body_text", None) or "")
    after_url = str(getattr(after_snapshot, "url", None) or "")

    rejection = _REJECTION.search(after_text)
    if rejection:
        return {
            "confirmed": False,
            "rejected": True,
            "outcome": "submission-unknown",
            "reason": rejection.group(0),
            "url": after_url,
        }

    match = _ACCEPTANCE.search(after_text)
    if not match:
        return None

    text_changed = after_text != before_text
    url_transition = bool(
        after_url
        and after_url != before_url
        and _CONFIRMATION_URL_RE.search(after_url)
    )
    if not (text_changed or url_transition):
        return None

    if incomplete_fields(after_snapshot):
        return None

    snippet = after_text[max(0, match.start() - 40) : match.end() + 240].strip()
    return {
        "confirmed": True,
        "outcome": "applied",
        "url": after_url,
        "confirmation_text": snippet,
        "reference_number": _extract_reference_number(after_text),
        "confirmed_at": datetime.now(UTC).isoformat(),
    }


def _find_submit_control(snapshot: Any) -> dict[str, Any] | None:
    hit = form_decoder.find_submit_button(snapshot)
    if isinstance(hit, dict):
        return hit
    for btn in getattr(snapshot, "buttons", None) or []:
        if not isinstance(btn, dict) or not btn.get("visible"):
            continue
        if form_decoder.is_step_advance_button(btn):
            continue
        btype = str(btn.get("type") or "").strip().lower()
        text = str(btn.get("text") or "").strip()
        if btype == "submit" or re.search(
            r"\b(?:submit(?:\s+application)?|apply(?:\s+now)?)\b", text, re.IGNORECASE
        ):
            return btn
    return None


def _click_submit_on_page(page: Any, button: dict[str, Any]) -> bool:
    """Click the targeted Submit control natively via Playwright locator selectors."""
    text = " ".join(str(button.get("text") or "").split())
    btype = str(button.get("type") or "").strip().lower()
    selectors: list[str] = []

    if text:
        escaped = json.dumps(text)
        selectors.extend(
            [
                f"button:has-text({escaped})",
                f'input[type="submit"][value={escaped}]',
                f'[role="button"]:has-text({escaped})',
            ]
        )
    if btype == "submit" or not selectors:
        selectors.extend(['button[type="submit"]', 'input[type="submit"]'])

    for sel in selectors:
        try:
            loc = page.locator(sel)
            if loc.count() > 0:
                loc.first.click(timeout=5000)
                return True
        except Exception as exc:  # noqa: BLE001 — try next selector cleanly
            log.debug("submission_verify.locator_failed selector=%s error=%s", sel, type(exc).__name__)
    return False


def _decode_screenshot_b64(raw: str | None) -> bytes | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip()
    if "," in cleaned and cleaned.lower().startswith("data:image/"):
        cleaned = cleaned.split(",", 1)[1]
    try:
        return base64.b64decode(cleaned)
    except Exception:  # noqa: BLE001 — corrupted frame returns None cleanly
        return None


def _capture_screenshot_bytes(session: Any, screenshot_fn: Any | None = None) -> bytes | None:
    if callable(screenshot_fn):
        try:
            res = screenshot_fn()
            if isinstance(res, (bytes, bytearray)):
                return bytes(res)
            if isinstance(res, str):
                return _decode_screenshot_b64(res)
        except Exception as exc:  # noqa: BLE001
            log.debug("submission_verify.screenshot_fn_failed error=%s", type(exc).__name__)

    if hasattr(session, "_run_on_browser_thread") and getattr(session, "_page", None) is not None:
        try:
            shot = session._run_on_browser_thread(lambda page: page.screenshot())
            if isinstance(shot, (bytes, bytearray)):
                return bytes(shot)
        except Exception as exc:  # noqa: BLE001
            log.debug("submission_verify.page_screenshot_failed error=%s", type(exc).__name__)

    if hasattr(session, "screenshot") and callable(session.screenshot):
        try:
            shot = session.screenshot()
            if isinstance(shot, (bytes, bytearray)):
                return bytes(shot)
        except Exception as exc:  # noqa: BLE001
            log.debug("submission_verify.session_screenshot_failed error=%s", type(exc).__name__)

    if hasattr(session, "to_dict") and callable(session.to_dict):
        snap = session.to_dict()
        if isinstance(snap, dict):
            return _decode_screenshot_b64(snap.get("latestScreenshot"))
    return None


def _is_agent_blocked(session: Any) -> bool:
    if getattr(session, "paused", False):
        return True
    if getattr(session, "control", "agent") != "agent":
        return True
    req_fn = getattr(session, "_require_agent_driving", None)
    if callable(req_fn):
        try:
            req_fn()
        except Exception as exc:
            if type(exc).__name__ in _CONTROL_TAKEOVER_EXCEPTIONS:
                return True
            raise
    return False


def validated_submit(
    session: Any,
    *,
    before_snapshot: Any | None = None,
    wait_seconds: float = 4.0,
    poll_interval: float = 0.25,
    screenshot_fn: Any | None = None,
) -> dict[str, Any]:
    """Verify readiness, execute single final Submit click, and confirm employer receipt."""
    before = before_snapshot or form_decoder.extract_snapshot(session)
    before_url = str(getattr(before, "url", None) or getattr(session, "current_url", "") or "")

    missing = incomplete_fields(before)
    if missing:
        return {
            "confirmed": False,
            "outcome": "waiting-for-user",
            "reason": "incomplete_required_fields",
            "missing_fields": missing,
            "url": before_url,
            "screenshot_bytes": None,
        }

    if _is_agent_blocked(session):
        return {
            "confirmed": False,
            "outcome": "waiting-for-user",
            "reason": "browser_not_agent_driven",
            "url": before_url,
            "screenshot_bytes": None,
        }

    submit_btn = _find_submit_control(before)
    if submit_btn is None:
        return {
            "confirmed": False,
            "outcome": "waiting-for-user",
            "reason": "no_submit_button_found",
            "url": before_url,
            "screenshot_bytes": None,
        }

    if not hasattr(session, "_run_on_browser_thread"):
        return {
            "confirmed": False,
            "outcome": "submission-unknown",
            "reason": "browser_thread_unavailable",
            "url": before_url,
            "screenshot_bytes": _capture_screenshot_bytes(session, screenshot_fn),
        }

    clicked = False
    try:
        clicked = bool(
            session._run_on_browser_thread(lambda page: _click_submit_on_page(page, submit_btn))
        )
    except Exception as exc:  # noqa: BLE001 — treat submit click failure as submission-unknown
        log.warning("submission_verify.submit_click_error error=%s", type(exc).__name__)
        return {
            "confirmed": False,
            "outcome": "submission-unknown",
            "reason": "submit_click_error",
            "url": before_url,
            "screenshot_bytes": _capture_screenshot_bytes(session, screenshot_fn),
        }

    if not clicked:
        return {
            "confirmed": False,
            "outcome": "submission-unknown",
            "reason": "submit_click_rejected",
            "url": before_url,
            "screenshot_bytes": _capture_screenshot_bytes(session, screenshot_fn),
        }

    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    interval = max(0.01, float(poll_interval))
    after = before
    receipt: dict[str, Any] | None = None

    while True:
        after = form_decoder.extract_snapshot(session)
        receipt = acceptance_receipt(before, after)
        if receipt is not None:
            break
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(interval, max(0.0, deadline - now)))

    shot_bytes = _capture_screenshot_bytes(session, screenshot_fn)
    if confirmed_receipt(receipt) and receipt is not None:
        return {**receipt, "screenshot_bytes": shot_bytes}

    if isinstance(receipt, dict) and receipt.get("rejected"):
        return {**receipt, "outcome": "submission-unknown", "screenshot_bytes": shot_bytes}

    after_url = str(getattr(after, "url", None) or before_url)
    return {
        "confirmed": False,
        "outcome": "submission-unknown",
        "reason": "no_employer_confirmation_observed",
        "url": after_url,
        "screenshot_bytes": shot_bytes,
    }


_validated_submit = validated_submit
