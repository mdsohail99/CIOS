"""Core LLM subsystem: routing, SSRF-safe live model probes, and PII scrubber."""
from __future__ import annotations

from .pii_scrubber import restore_pii, scrub_messages, scrub_pii
from .probe import (
    MAX_PROBE_RESPONSE_BYTES,
    fetch_provider_models,
    get_probe_spec,
    test_provider_connection,
    validate_url_safety,
)
from .router import (
    REASONING_EFFORT_VALUES,
    TASK_KEYS,
    LlmRouterError,
    PrivacyLockError,
    complete,
    get_routing_config,
    is_local_provider,
    resolve_task_route,
    save_routing_config,
    stream_completion,
)

__all__ = [
    "MAX_PROBE_RESPONSE_BYTES",
    "REASONING_EFFORT_VALUES",
    "TASK_KEYS",
    "LlmRouterError",
    "PrivacyLockError",
    "complete",
    "fetch_provider_models",
    "get_probe_spec",
    "get_routing_config",
    "is_local_provider",
    "resolve_task_route",
    "restore_pii",
    "save_routing_config",
    "scrub_messages",
    "scrub_pii",
    "stream_completion",
    "test_provider_connection",
    "validate_url_safety",
]
