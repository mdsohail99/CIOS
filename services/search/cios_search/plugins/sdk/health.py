"""Per-plugin circuit breakers.

3 consecutive failures (including anti-bot challenges) open a plugin's
breaker for 300s; afterwards it goes HALF_OPEN and a single probe
decides whether it closes again. A block never escalates: the breaker
is the mechanism by which a blocked plugin disables itself and reports
``blocked`` honestly instead of retrying around the block.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

FAILURE_THRESHOLD = 3
OPEN_SECONDS = 300.0


@dataclass
class CircuitBreaker:
    name: str
    failure_threshold: int = FAILURE_THRESHOLD
    open_seconds: float = OPEN_SECONDS
    failures: int = 0
    opened_at: float | None = None
    last_reason: str | None = None
    state: str = "CLOSED"  # CLOSED | OPEN | HALF_OPEN

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None
        self.last_reason = None
        self.state = "CLOSED"

    def record_failure(self, reason: str) -> None:
        self.failures += 1
        self.last_reason = reason
        if self.failures >= self.failure_threshold and self.state != "OPEN":
            self.state = "OPEN"
            self.opened_at = time.monotonic()

    def allow(self, now: float | None = None) -> bool:
        """True when the plugin may be called right now."""
        now = now if now is not None else time.monotonic()
        if self.state == "CLOSED":
            return True
        if self.state == "OPEN":
            if self.opened_at is not None and now - self.opened_at >= self.open_seconds:
                self.state = "HALF_OPEN"
                return True
            return False
        return True  # HALF_OPEN: one probe allowed

    def probe_result(self, ok: bool, reason: str = "") -> None:
        if self.state == "HALF_OPEN":
            if ok:
                self.record_success()
            else:
                self.state = "OPEN"
                self.opened_at = time.monotonic()
                self.last_reason = reason or self.last_reason


class BreakerRegistry:
    """One breaker per plugin name."""

    def __init__(self) -> None:
        self._breakers: dict[str, CircuitBreaker] = {}

    def get(self, name: str) -> CircuitBreaker:
        return self._breakers.setdefault(name, CircuitBreaker(name=name))

    def status(self) -> dict:
        return {name: {"state": b.state, "failures": b.failures,
                       "last_reason": b.last_reason}
                for name, b in self._breakers.items()}
