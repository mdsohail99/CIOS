"""The JobSourcePlugin SPI — the minimal contract every source implements.

A plugin is stateless, tiny, and single-purpose: talk to ONE source's
public API and return canonical job dicts. Routing, normalisation,
resilience, scoring and persistence live in the SDK / aggregator, never
in a plugin. Adding a source = 1 file + 0 orchestrator edits.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from .models import HealthStatus, PluginMetadata


class JobSourcePlugin(ABC):
    """Base class for every job-source plugin."""

    NAME: str = ""
    VERSION: str = "1.0.0"
    TIER: str = ""
    REGIONS: ClassVar[list[str]] = ["global"]
    PRIORITY: int = 20
    ENABLED: bool = False
    TIMEOUT_SECONDS: int = 30
    RATE_LIMIT_SECONDS: float = 1.0

    def __init__(self) -> None:
        self.last_block_reason: str | None = None

    @property
    def metadata(self) -> PluginMetadata:
        return PluginMetadata(
            name=self.NAME,
            version=self.VERSION,
            tier=self.TIER,
            regions=list(self.REGIONS),
            priority=self.PRIORITY,
            enabled=self.ENABLED,
        )

    @abstractmethod
    def discover_jobs(self, query: str, location: str = "",
                      company: str = "", **kwargs) -> list[dict]:
        """Return canonical job dicts for the query. Never raise for a
        block — set ``last_block_reason`` and return what was gathered
        (possibly []). Never bypass a CAPTCHA / Cloudflare challenge."""

    def fetch_detail(self, listing: dict) -> dict | None:
        """Fetch the full description for one listing. Return
        {"description": str, "url": str} or None. Default: no-op — the
        aggregator's shared fetch_job_detail handles the generic case."""
        return None

    def health_check(self) -> HealthStatus:
        """Lightweight liveness probe. Default: enabled + no recent block."""
        if not self.ENABLED:
            return HealthStatus(ok=False, reason="disabled")
        if self.last_block_reason:
            return HealthStatus(ok=False, reason=self.last_block_reason)
        return HealthStatus(ok=True, reason="ok")
