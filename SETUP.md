# Local Setup Guide

CIOS runs locally on loopback (`127.0.0.1`). No cloud account or external database is required.

---

## 1. Prerequisites

| Tool | Version | Required For |
|---|---|---|
| **Python** | 3.12+ | FastAPI backend (`apps/api`) & search service (`services/search`) |
| **Node.js** | 20+ | Web frontend (`apps/web`) & Tauri CLI (`apps/desktop`) |
| **Rust (stable)** | 1.77+ | Optional — building the Tauri v2 desktop application (`apps/desktop`) |

---

## 2. Configure Backend Environment

The API loads `.env` from its own working directory (`apps/api/.env`), **not** from the repository root.

1. Copy `.env.example` to `apps/api/.env`.
2. Generate two unique secrets (>= 16 characters; the API refuses to start with placeholders):

   ```bash
   python -c "import secrets; print('CIOS_INSTALL_TOKEN=' + secrets.token_urlsafe(32)); print('CIOS_JWT_SECRET=' + secrets.token_urlsafe(32))"
   ```

3. Paste both values into `apps/api/.env`. By default, CIOS stores data in a local SQLite database (`sqlite:///./cios.db`).

---

## 3. Install & Start (One-Click on Windows, or Manual)

### Option A: One-Click Launcher (Windows)

From the repository root, run `start.bat` (or double-click it):

```bat
start.bat
```

It verifies Python 3.12+ and Node.js 20+, creates `apps/api/.venv` and installs dependencies if missing, generates `apps/api/.env` with random `CIOS_INSTALL_TOKEN` and `CIOS_JWT_SECRET`, runs `alembic upgrade head`, boots both FastAPI (`127.0.0.1:8000`) and Vite (`localhost:5173`), and opens CIOS in your default browser.

Once installed, you can also run both servers directly with:
```bat
apps\api\.venv\Scripts\python.exe scripts\start_servers.py
```

### Option B: Manual Backend API Setup

From `apps/api/`:

```bash
python -m venv .venv
```

Activate the virtual environment:
- **Windows (PowerShell):** `.\.venv\Scripts\Activate.ps1`
- **macOS / Linux:** `source .venv/bin/activate`

Install dependencies, the local search package, and Chromium for browser automation:

```bash
pip install -r requirements.txt
pip install -e ../../services/search
python -m playwright install chromium --no-shell
```

Run database migrations and start the local server:

```bash
alembic upgrade head
uvicorn src.main:app --host 127.0.0.1 --port 8000
```

Verify health: `http://127.0.0.1:8000/health` (OpenAPI docs at `http://127.0.0.1:8000/docs`).

---

## 4. Install & Start the Web Frontend

In a second terminal, from `apps/web/`:

```bash
npm ci
npm run dev
```

Open `http://localhost:5173`. In development, Vite proxies `/api` and `/auth` to `http://127.0.0.1:8000`.

---

## 5. Optional: Build the Local Desktop App (Windows)

CIOS Desktop wraps the web UI in a Tauri v2 shell and bundles `apps/api` into a standalone PyInstaller sidecar (`cios-api`). Currently Windows-only (`.exe` NSIS and `.msi`); macOS and Linux builds are planned for future releases. On launch, the shell starts the local API on `127.0.0.1:8000` (automatically falling back to a free loopback port if `8000` is busy, unless `CIOS_DESKTOP_API_PORT` is explicitly pinned).

1. Install PyInstaller inside `apps/api/.venv`:
   ```bash
   pip install pyinstaller
   ```
2. Install frontend & desktop Node dependencies (from repo root):
   ```bash
   npm ci --prefix apps/web
   npm ci --prefix apps/desktop
   ```
3. Build the backend sidecar and desktop installer:
   ```bash
   npm run build:sidecar --prefix apps/desktop
   npm run build --prefix apps/desktop
   ```

> **Note:** Windows installers are currently Authenticode-unsigned (click **More info → Run anyway** on the initial SmartScreen prompt), while Tauri's in-app auto-updater (`plugins.updater.active = true`) is configured against GitHub Releases (`mdsohail99/CIOS`) using a minisign public key (`TAURI_SIGNING_PRIVATE_KEY` signs releases in CI).

---

## 6. Optional: Persistent Local Browser Profile (Headed Sources)

For job boards requiring a visible browser session, CIOS stores a dedicated local Chromium profile directory. Open **Settings → Sources** and click the headed browser sign-in control once to sign in or complete manual verification in that persistent profile.

---

## 7. Running Tests & Linters

From the repository root:

```bash
# Backend & Search (using apps/api/.venv)
pip install -r apps/api/requirements-dev.txt
ruff check apps/api/src apps/api/tests services
mypy --config-file apps/api/pyproject.toml apps/api/src
pytest apps/api/tests/unit apps/api/tests/evals -q
pytest services/search/tests -q
python scripts/export_openapi.py --check
python -m openapi_spec_validator docs/api/openapi.yaml

# Frontend
npm run lint --prefix apps/web
npm run typecheck --prefix apps/web
npm test --prefix apps/web
npm run build --prefix apps/web

# Desktop (Rust)
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml
```

---

## 8. Optional: Connect External AI Harnesses via Local MCP Server

CIOS exposes an inbound Model Context Protocol (MCP) server covering 54 tools (job search/discovery, resume & cover-letter studio, CRM, email/calendar sync, Telegram/WhatsApp channels, Tailscale mobile access, and browser control) plus `cios://` resources and workflow prompts:

- **Streamable HTTP:** `POST http://127.0.0.1:8000/mcp` (authenticated with `X-CIOS-Install-Token` from `apps/api/.env` or `%APPDATA%\app.cios.desktop\install-token`)
- **`stdio` bridge:** `python scripts/mcp_server.py` (auto-discovers the local URL and install token for both source and packaged `.exe` installs)
