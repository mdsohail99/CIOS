"""Canonical models for the plugin system.

Plugins return plain dicts matching the existing parser shape (see
services/search/cios_search/parsers.py). These dataclasses are the typed
equivalent used by the SDK / aggregator; ``to_dict`` produces exactly
the dict the ingestion runner expects.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class JobListing:
    source: str
    external_id: str
    content_hash: str
    title: str
    company: str
    location: str = ""
    remote: bool = False
    job_type: str | None = None
    industry: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    pay_period: str | None = None  # hour | day | week | month | year
    salary_currency: str | None = None
    description: str = ""
    posted_at: str = ""  # ISO-8601 UTC, or "" when unknown/unparseable
    url: str = ""
    detail_fetched: bool = False  # True when description is already complete
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        data = {
            "source": self.source,
            "external_id": str(self.external_id),
            "content_hash": self.content_hash,
            "title": self.title,
            "company": self.company,
            "location": self.location,
            "remote": bool(self.remote),
            "job_type": self.job_type,
            "industry": self.industry,
            "salary_min": self.salary_min,
            "salary_max": self.salary_max,
            "pay_period": self.pay_period,
            "salary_currency": self.salary_currency,
            "description": self.description,
            "posted_at": self.posted_at,
            "url": self.url,
        }
        if self.detail_fetched:
            data["detail_fetched"] = True
        data.update(self.extra)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> JobListing:
        known = {f for f in cls.__dataclass_fields__ if f != "extra"}
        kwargs = {k: v for k, v in data.items() if k in known}
        extra = {k: v for k, v in data.items() if k not in known}
        obj = cls(**kwargs)  # type: ignore[arg-type]
        obj.extra = extra
        return obj


@dataclass
class JobDetail:
    description: str
    url: str = ""


@dataclass
class PluginMetadata:
    name: str
    version: str
    tier: str
    regions: list
    priority: int
    enabled: bool
    capabilities: list = field(default_factory=list)


@dataclass
class HealthStatus:
    ok: bool
    reason: str = ""
