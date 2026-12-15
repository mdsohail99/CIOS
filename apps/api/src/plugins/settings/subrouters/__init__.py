"""Settings plugin sub-route modules.

Each module exposes ``api``, an APIRouter; the package module wires
them together, so the final route set and behaviour are unchanged from
the former single-file module. Shared request schemas live here.
"""
from __future__ import annotations

from pydantic import BaseModel


class PluginToggleIn(BaseModel):
    enabled: bool


class PluginConfigIn(BaseModel):
    config: dict
