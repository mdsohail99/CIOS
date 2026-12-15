"""Agent plugin services (BrowserWorker protocol & local Playwright adapter)."""
from __future__ import annotations

from .browser_worker import (
    BrowserFrame,
    BrowserSessionMeta,
    BrowserWorker,
    LocalPlaywrightBrowserWorker,
    get_browser_worker,
    resolve_user_profile_dir,
)

__all__ = [
    "BrowserFrame",
    "BrowserSessionMeta",
    "BrowserWorker",
    "LocalPlaywrightBrowserWorker",
    "get_browser_worker",
    "resolve_user_profile_dir",
]
