"""Cloud-portable ephemeral state store seam (Phase 0.5).

Backs transient operational state that previously lived in scattered
process-global dicts: sliding-window rate-limit buckets, single-use OAuth
CSRF nonces, browser session routing/control metadata, and scheduler leader
leases. Defaults to a thread-safe :class:`InMemoryStateStore` for local
single-process installs with a :class:`RedisStateStore` seam for multi-worker
cloud deployments.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class StateStore(Protocol):
    def get(self, key: str) -> Any | None: ...
    def set(self, key: str, value: Any, *, ttl_seconds: float | None = None) -> None: ...
    def delete(self, key: str) -> bool: ...
    def consume_once(self, key: str) -> Any | None: ...
    def check_rate_limit(self, key: str, limit: int, window_seconds: float = 60.0) -> bool: ...
    def clear_rate_limit(self, key: str) -> None: ...
    def acquire_lease(self, name: str, owner_id: str, ttl_seconds: float) -> bool: ...
    def renew_lease(self, name: str, owner_id: str, ttl_seconds: float) -> bool: ...
    def release_lease(self, name: str, owner_id: str) -> bool: ...


class InMemoryStateStore:
    """Thread-safe in-memory :class:`StateStore` using monotonic TTLs."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._values: dict[str, tuple[float | None, Any]] = {}
        self._rate_limits: dict[str, deque[float]] = {}
        self._leases: dict[str, tuple[str, float]] = {}

    def _is_expired(self, expires_at: float | None, now: float) -> bool:
        return expires_at is not None and expires_at <= now

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._values.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if self._is_expired(expires_at, self._clock()):
                del self._values[key]
                return None
            return value

    def set(self, key: str, value: Any, *, ttl_seconds: float | None = None) -> None:
        with self._lock:
            if ttl_seconds is not None and ttl_seconds <= 0:
                self._values.pop(key, None)
                return
            expires_at = (self._clock() + ttl_seconds) if ttl_seconds is not None else None
            self._values[key] = (expires_at, value)

    def delete(self, key: str) -> bool:
        with self._lock:
            entry = self._values.pop(key, None)
            if entry is None:
                return False
            expires_at, _ = entry
            return not self._is_expired(expires_at, self._clock())

    def consume_once(self, key: str) -> Any | None:
        """Atomic CAS read-and-delete for single-use nonces/states."""
        with self._lock:
            entry = self._values.pop(key, None)
            if entry is None:
                return None
            expires_at, value = entry
            if self._is_expired(expires_at, self._clock()):
                return None
            return value

    def check_rate_limit(self, key: str, limit: int, window_seconds: float = 60.0) -> bool:
        """Sliding-window rate-limit check. Returns True if allowed, False if exceeded."""
        with self._lock:
            now = self._clock()
            bucket = self._rate_limits.get(key)
            if bucket is None:
                bucket = deque()
                self._rate_limits[key] = bucket
            cutoff = now - window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True

    def clear_rate_limit(self, key: str) -> None:
        with self._lock:
            self._rate_limits.pop(key, None)

    def clear_all_rate_limits(self) -> None:
        with self._lock:
            self._rate_limits.clear()

    def acquire_lease(self, name: str, owner_id: str, ttl_seconds: float) -> bool:
        if ttl_seconds <= 0:
            return False
        with self._lock:
            now = self._clock()
            current = self._leases.get(name)
            if current is not None:
                holder, expires_at = current
                if expires_at > now and holder != owner_id:
                    return False
            self._leases[name] = (owner_id, now + ttl_seconds)
            return True

    def renew_lease(self, name: str, owner_id: str, ttl_seconds: float) -> bool:
        if ttl_seconds <= 0:
            return False
        with self._lock:
            now = self._clock()
            current = self._leases.get(name)
            if current is None:
                return False
            holder, expires_at = current
            if expires_at <= now:
                del self._leases[name]
                return False
            if holder != owner_id:
                return False
            self._leases[name] = (owner_id, now + ttl_seconds)
            return True

    def release_lease(self, name: str, owner_id: str) -> bool:
        with self._lock:
            current = self._leases.get(name)
            if current is None:
                return False
            holder, expires_at = current
            if expires_at <= self._clock():
                del self._leases[name]
                return False
            if holder != owner_id:
                return False
            del self._leases[name]
            return True


class RedisStateStore:
    """Cloud-swap seam for Redis-backed ephemeral state (not enabled in local mode)."""

    def __init__(self, url: str = "") -> None:
        self.url = url

    def _unconfigured(self) -> None:
        raise NotImplementedError("RedisStateStore is not configured in local mode")

    def get(self, key: str) -> Any | None:
        self._unconfigured()
        return None

    def set(self, key: str, value: Any, *, ttl_seconds: float | None = None) -> None:
        self._unconfigured()

    def delete(self, key: str) -> bool:
        self._unconfigured()
        return False

    def consume_once(self, key: str) -> Any | None:
        self._unconfigured()
        return None

    def check_rate_limit(self, key: str, limit: int, window_seconds: float = 60.0) -> bool:
        self._unconfigured()
        return False

    def clear_rate_limit(self, key: str) -> None:
        self._unconfigured()

    def acquire_lease(self, name: str, owner_id: str, ttl_seconds: float) -> bool:
        self._unconfigured()
        return False

    def renew_lease(self, name: str, owner_id: str, ttl_seconds: float) -> bool:
        self._unconfigured()
        return False

    def release_lease(self, name: str, owner_id: str) -> bool:
        self._unconfigured()
        return False


_STATE_STORE: StateStore | None = None


def get_state_store() -> StateStore:
    """Process-wide :class:`StateStore` singleton."""
    global _STATE_STORE
    if _STATE_STORE is None:
        backend = os.environ.get("CIOS_STATE_BACKEND", "memory").strip().lower()
        if backend == "redis":
            _STATE_STORE = RedisStateStore(url=os.environ.get("CIOS_REDIS_URL", ""))
        else:
            _STATE_STORE = InMemoryStateStore()
    return _STATE_STORE


def reset_state_store() -> None:
    """Test-only reset of the cached state store."""
    global _STATE_STORE
    _STATE_STORE = None
