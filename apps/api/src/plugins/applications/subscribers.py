"""Applications plugin subscribers (design §6.2).

Rejection learning: when an application becomes ``rejected``, record a
*pending* proposal from it. This lives here rather than inline in
``routers/email.py`` because core may never import plugin code
(design §2.2 — plugins talk to core, never the reverse). Core publishes
``application.status_changed``; this handler is the plugin's own
response to it.

Recording never touches the user's Profile: accepting a suggestion is
the single write path, and only the user can invoke it.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace

from ...core.event_bus import subscribe
from ...models.models import Application
from .services import rejection_learning

log = logging.getLogger(__name__)


def on_application_status_changed(event: str, payload: dict) -> None:
    """Record a rejection proposal when an application turns rejected.

    Only ``to == "rejected"`` matters; every other transition is a no-op.
    The payload carries the session that published it, so the row lands
    in the same transaction. Never raises — a failure here must not
    break the status change that already succeeded.
    """
    if payload.get("to") != "rejected":
        return
    db = payload.get("db")
    user_id = payload.get("user_id")
    app_id = payload.get("application_id")
    if db is None or not isinstance(user_id, str) or not app_id:
        return
    try:
        application = (
            db.query(Application)
            .filter(Application.id == str(app_id), Application.user_id == user_id)
            .first()
        )
        if application is None:
            return
        # A lightweight stand-in for the user object: record_rejection
        # only reads `.id`.
        rejection_learning.record_rejection(db, user=SimpleNamespace(id=user_id),
                                           application=application,
                                           reason=payload.get("note"))
    except Exception as exc:  # noqa: BLE001 — isolation boundary
        log.warning("rejection_learning_record_failed", extra={
            "exception_type": type(exc).__name__, "application_id": app_id})


def register() -> None:
    """Subscribe the applications plugin's handlers. Importing this
    module must not subscribe anything; only ``register()`` does."""
    subscribe("application.status_changed", on_application_status_changed)
