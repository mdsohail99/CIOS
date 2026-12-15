"""Repo-relative resource roots that also resolve in a frozen (PyInstaller) build.

In a checkout the root is derived from this file's location. A frozen sidecar
has no checkout: PyInstaller unpacks the bundled data files under
``sys._MEIPASS`` (``cios-api/_internal`` for ``--onedir``), so the root is that
directory instead. ``cios-api.spec`` ships ``services/`` and ``src/plugins/``
at the same relative depth, so both modes resolve identically.
"""
from __future__ import annotations

import sys
from pathlib import Path


def repo_root() -> Path:
    """``cios/`` in a checkout; the bundle directory when frozen."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parents[4]  # src/core/paths.py -> cios/


def bundled_ms_playwright_dir() -> Path | None:
    """Bundled ``ms-playwright`` root inside a frozen sidecar, if shipped."""
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return None
    pw_dir = Path(meipass) / "ms-playwright"
    return pw_dir if pw_dir.is_dir() else None


def bundled_chromium_path() -> str | None:
    """Path to the bundled Chromium binary when frozen, else ``None``."""
    pw_dir = bundled_ms_playwright_dir()
    if pw_dir is None:
        return None
    for pattern in (
        "chromium-*/chrome-win*/chrome.exe",
        "chromium-*/chrome-linux*/chrome",
        "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
    ):
        match = next(iter(sorted(pw_dir.glob(pattern))), None)
        if match is not None and match.is_file():
            return str(match)
    return None
