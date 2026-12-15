# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the ``cios-api`` sidecar shipped in the desktop installer.

Build (from ``apps/api``)::

    .venv/Scripts/python.exe -m PyInstaller --noconfirm --clean cios-api.spec

Output: ``apps/desktop/src-tauri/sidecar/cios-api/`` (``cios-api.exe`` +
``_internal/``), which ``tauri.windows.conf.json`` ships as a bundle resource
and ``backend.rs::find_sidecar`` launches instead of a Python checkout.

``--onedir`` (COLLECT), not ``--onefile``: a stable ``_internal`` directory
keeps ``__file__``-relative resource lookups stable across launches, and
startup does not pay a per-launch unpack.
"""

import json
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

API_DIR = Path(SPECPATH).resolve()  # apps/api
CIOS_DIR = API_DIR.parents[1]  # cios/
SIDECAR_DIR = API_DIR.parent / "desktop" / "src-tauri" / "sidecar"

_SKIP_DIRS = frozenset({"tests", "scripts", "__pycache__", ".pytest_cache", ".ruff_cache", ".git"})
_SKIP_FILES = frozenset({".gitkeep", "README.md", "pyproject.toml", "requirements.txt"})


def _filtered_tree(src_root: Path, dest_root: str) -> list[tuple[str, str]]:
    """Collect runtime files under ``src_root`` without tests, caches, or docs."""
    entries: list[tuple[str, str]] = []
    for path in sorted(src_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(src_root)
        if any(part in _SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts[:-1]):
            continue
        if path.name in _SKIP_FILES or path.suffix in {".pyc", ".pyo"}:
            continue
        dest_dir = (Path(dest_root) / rel.parent).as_posix()
        entries.append((str(path), dest_dir))
    return entries


def _collect_playwright_browser() -> list[tuple[str, str]]:
    """Bundle single-copy pinned Chromium (+ ffmpeg/winldd) matching playwright."""
    import playwright

    browsers_json = Path(playwright.__file__).resolve().parent / "driver" / "package" / "browsers.json"
    meta = json.loads(browsers_json.read_text(encoding="utf-8"))
    revs = {b["name"]: b["revision"] for b in meta.get("browsers", [])}
    wanted = [f"chromium-{revs['chromium']}"]
    if "ffmpeg" in revs:
        wanted.append(f"ffmpeg-{revs['ffmpeg']}")
    if sys.platform == "win32" and "winldd" in revs:
        wanted.append(f"winldd-{revs['winldd']}")

    env_pw = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env_pw and env_pw != "0":
        pw_cache = Path(env_pw)
    elif sys.platform == "win32":
        pw_cache = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    elif sys.platform == "darwin":
        pw_cache = Path.home() / "Library" / "Caches" / "ms-playwright"
    else:
        pw_cache = Path.home() / ".cache" / "ms-playwright"

    chrome_dir = pw_cache / wanted[0]
    if not chrome_dir.is_dir():
        raise SystemExit(
            f"Playwright Chromium binary not found at {chrome_dir}. Run first: "
            "python -m playwright install chromium --no-shell"
        )
    return [(str(pw_cache / name), f"ms-playwright/{name}") for name in wanted if (pw_cache / name).is_dir()]


# Files the API reads by path at runtime, shipped at the same relative depth a
# checkout has so the parents[N] lookups resolve identically when frozen.
datas = [
    *_filtered_tree(API_DIR / "src" / "plugins", "src/plugins"),  # manifests, prompts, fonts
    *_filtered_tree(API_DIR / "alembic", "alembic"),  # migration scripts
    (str(API_DIR / "alembic.ini"), "."),  # alembic config
    *_filtered_tree(CIOS_DIR / "services" / "search", "services/search"),
    *_filtered_tree(CIOS_DIR / "services" / "email-sync", "services/email-sync"),
    *_filtered_tree(CIOS_DIR / "services" / "agent-worker", "services/agent-worker"),
    *_filtered_tree(CIOS_DIR / "services" / "browser-worker", "services/browser-worker"),
    *_collect_playwright_browser(),
    *collect_data_files("pdfminer"),
]
# Bundle built web PWA so phones hitting the Tailnet HTTPS URL receive the full SPA.
_WEB_DIST_DIR = CIOS_DIR / "apps" / "web" / "dist"
if _WEB_DIST_DIR.is_dir():
    datas += _filtered_tree(_WEB_DIST_DIR, "apps/web/dist")
# Bundle optional embedded cios-tailnet Go sidecar binary when built.
_TAILNET_BIN_DIR = CIOS_DIR / "services" / "tailnet" / "bin"
if _TAILNET_BIN_DIR.is_dir():
    datas += _filtered_tree(_TAILNET_BIN_DIR, "services/tailnet/bin")

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.websockets_impl",
]
hiddenimports += collect_submodules("src")
# Loaded by file path at runtime (services/*/src), so static analysis misses them.
_search_modules = collect_submodules("cios_search")
if not _search_modules:
    # Not installed in this venv. Failing here beats shipping a sidecar whose
    # job-discovery path only works through the services/search data fallback.
    raise SystemExit(
        "collect_submodules('cios_search') found nothing. Install it first: "
        "pip install -e services/search"
    )
hiddenimports += _search_modules
# passlib resolves its handlers through a registry at import time
# (passlib.context.CryptContext), so none of them are statically imported.
hiddenimports += collect_submodules("passlib.handlers")
hiddenimports += ["bcrypt"]  # passlib's bcrypt backend, imported lazily by the handler
hiddenimports += ["langgraph", "langgraph.graph", "litellm", "playwright.sync_api"]

a = Analysis(
    # src/__main__.py runs uvicorn; src/main.py only defines ``app``.
    [str(API_DIR / "src" / "__main__.py")],
    pathex=[
        str(API_DIR),
        str(CIOS_DIR / "services" / "search"),
        str(CIOS_DIR / "services" / "agent-worker" / "src"),
        str(CIOS_DIR / "services" / "browser-worker" / "src"),
    ],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # ``pip``/``wheel`` must stay importable: setuptools' PyInstaller hook
    # aliases its vendored copies to them and errors if they are excluded.
    # AWS Bedrock/S3 SDKs and HF Xet are optional in litellm/huggingface_hub
    # and unused across all 14 CIOS providers.
    excludes=["mypy", "pytest", "_pytest", "tkinter", "botocore", "boto3", "hf_xet"],
    noarchive=False,
    optimize=0,
)
_KEEP_GOOGLE_DISCOVERY_DOCS = frozenset({"gmail.v1.json", "calendar.v3.json"})
a.datas = [
    entry for entry in a.datas
    if not (
        "googleapiclient/discovery_cache/documents/" in entry[0].replace("\\", "/")
        and Path(entry[0]).name not in _KEEP_GOOGLE_DISCOVERY_DOCS
    )
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="cios-api",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="cios-api",
)
