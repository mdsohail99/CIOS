# CIOS Desktop (`@cios/desktop`)

Tauri v2 desktop wrapper around `@cios/web` and the bundled local `cios-api` FastAPI sidecar.

## Local Architecture

- **Single loopback port:** Spawns (or reuses) `cios-api` strictly on `127.0.0.1` — never exposed to the local network. Defaults to port `8000` and automatically falls back to a free OS loopback port (`127.0.0.1:0`) if `8000` is occupied by another application (unless `CIOS_DESKTOP_API_PORT` is explicitly pinned).
- **Minimal IPC surface:** `src-tauri/capabilities/default.json` grants no filesystem, shell, or arbitrary process execution permissions to the webview.
- **Auto-updater & signing:** Windows `.exe`/`.msi` installers are currently Authenticode-unsigned (SmartScreen prompts once on initial manual download), while Tauri's in-app auto-updater (`plugins.updater.active = true`) is configured for `mdsohail99/CIOS` GitHub Releases (`latest.json` + minisign signature).
- **Platform support:** Currently **Windows-only** (`.exe` NSIS per-user installer and `.msi`), built and verified in CI; macOS and Linux support are planned for future releases.

## Build & Test Commands

Run from `apps/desktop/` (after installing Python dependencies + `pyinstaller` inside `apps/api/.venv` and installing Chromium via `python -m playwright install chromium --no-shell`):

```bash
npm ci
npm run build:sidecar    # PyInstaller one-dir bundle -> src-tauri/sidecar/cios-api/
npm test                 # Rust unit & integration tests (cargo test)
npm run dev              # local Tauri dev shell (Vite on :5173, API on :8000)
npm run build            # unsigned desktop installer(s)
```
