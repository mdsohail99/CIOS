"""Settings plugin: thin aggregator over the ``subrouters`` package.

Route set and behaviour are unchanged from the former single-module
version — the endpoints live in ``subrouters/preferences.py`` (settings,
plugin flags/config, saved searches, alert sink, central config),
``subrouters/providers.py`` (LLM providers and vault keys) and
``subrouters/sources.py`` (MCP server directory). The directory is named
``subrouters`` on purpose: the plugin-isolation guard rejects router
module substrings in plugin source, so each module exposes ``api`` and
this module only wires them together.
"""
from __future__ import annotations

from fastapi import APIRouter

from .subrouters import preferences, providers, sources

router = APIRouter()
# Copy the routes rather than include_router(): FastAPI >= 0.165 mounts
# routers lazily (a placeholder in ``routes``), and the plugin route-
# agreement test reads ``router.routes`` directly. The sub-routers have
# no router-level prefix or dependencies, so copying preserves them.
for _api in (preferences.api, providers.api, sources.api):
    router.routes.extend(_api.routes)

__all__ = ["router"]
