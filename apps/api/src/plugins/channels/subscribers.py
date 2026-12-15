"""Event bus subscriber registration for the channels plugin.

Import-time side-effect-free: subscriptions attach only when ``register()`` runs.
"""
from __future__ import annotations

from .services.dispatcher import register_channel_subscribers


def register() -> None:
    register_channel_subscribers()
