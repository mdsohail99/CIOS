"""Entry point for the frozen ``cios-api`` sidecar (and ``python -m src``).

``src/main.py`` only builds ``app`` for uvicorn's import-string mode, so a
PyInstaller bundle needs an explicit launcher. Host/port come from
``CIOS_HOST``/``CIOS_PORT``, which ``backend.rs::api_child_env`` sets.
"""

import os

import uvicorn

from src.core.paths import bundled_chromium_path, bundled_ms_playwright_dir

# Point Playwright at the bundled Chromium inside frozen sidecars before
# importing any worker or plugin so clean machines never depend on a
# pre-existing user cache.
if (_pw_dir := bundled_ms_playwright_dir()) is not None:
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_pw_dir))
    if (_bundled_chrome := bundled_chromium_path()) is not None:
        os.environ.setdefault("CIOS_BROWSER_CHROMIUM_PATH", _bundled_chrome)

from src.core.config import settings
from src.main import app

if __name__ == "__main__":
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
