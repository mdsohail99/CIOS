"""Core Event Bus (spec §17–18). Plugins never call each other directly;
they publish/subscribe through this bus and through Core APIs only."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Callable

log = logging.getLogger(__name__)

_subscribers: dict[str, list[Callable]] = defaultdict(list)

EVENTS = {
    "application.created", "application.prepared", "application.submitted", "application.status_changed",
    "resume.updated", "job.saved", "job.ingested", "interview.scheduled",
    "email.synced", "sync.conflict", "sync.resolved", "mode.changed",
    "follow_up.approved", "follow_up.sent",
    "channels.whatsapp_pair_requested",
    "agent.input_request_created",
}


def subscribe(event: str, handler: Callable) -> None:
    _subscribers[event].append(handler)


def publish(event: str, payload: dict | None = None) -> None:
    payload = payload or {}
    for handler in list(_subscribers.get(event, [])):
        try:
            result = handler(event, payload)
            if asyncio.iscoroutine(result):
                asyncio.create_task(result)
        except Exception as exc:
            # A subscriber failure must never break the publisher. Log it
            # so a lost audit row is visible in logs instead of silent.
            log.exception("event_bus_handler_failed", extra={
                "event": event, "exception_type": type(exc).__name__,
            })
            continue


def reset() -> None:
    """Test-only: clear all subscribers (no way to reset existed before;
    subscriber tests need a clean bus between tests)."""
    _subscribers.clear()
