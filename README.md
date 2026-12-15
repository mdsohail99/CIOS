<p align="center">
  <img src="assets/logo.png" width="96" height="96" alt="CIOS Logo" />
</p>

<h1 align="center">CIOS</h1>

<p align="center">
  <strong>Local-First Career Intelligence Operating System</strong>
</p>

<p align="center">
  <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/release-v1.0.0-blue.svg?style=flat-square" alt="Release v1.0.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-PolyForm_Noncommercial_1.0.0-purple.svg?style=flat-square" alt="PolyForm Noncommercial 1.0.0" /></a>
  <img src="https://img.shields.io/badge/privacy-100%25_Local--First-22c55e.svg?style=flat-square" alt="100% Local-First" />
  <img src="https://img.shields.io/badge/backend-Python_3.12+_·_FastAPI-3776ab.svg?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/frontend-React_18_·_Tauri_v2-61dafb.svg?style=flat-square&logo=react&logoColor=black" alt="React 18 & Tauri v2" />
</p>

---

<p align="center">
  <img src="assets/screenshots/dashboard.png" alt="CIOS v1.0.0 Classic Dark Dashboard with Funnel and Pipeline Analytics" width="100%" />
</p>

<p align="center">
  <em>CIOS v1.0.0 — Modern Classic Dark Dashboard featuring real-time conversion funnel analytics, source effectiveness, next actions, and pipeline tracking.</em>
</p>

---

## Overview

**CIOS** is an autonomous, privacy-first career intelligence platform designed to replace fragmented spreadsheets, black-box recruiters, and bloated SaaS trackers with a single local-first operating system.

Running strictly on loopback (`127.0.0.1`), CIOS combines multi-source job discovery across 13+ job boards, an evidence-grounded resume and cover letter studio, interactive browser-assisted job application automation with human-in-the-loop takeover, a 32-tool conversational AI assistant, and private mobile access through an embedded Tailscale WireGuard mesh.

Your career data, resumes, notes, and API keys remain strictly under your ownership in an encrypted local SQLite database and your operating system's hardware vault.

---

## Visual Tour

<table width="100%">
  <tr>
    <td width="50%" align="center" valign="top">
      <a href="assets/screenshots/jobs.png">
        <img src="assets/screenshots/jobs.png" alt="Multi-Source Job Search" width="100%" />
      </a>
      <br />
      <strong>Multi-Source Job Search</strong>
      <p><em>Aggregated job feed with fuzzy deduplication, scam detection, match scores (74–95%), and Apply Now / Hold strategy badges.</em></p>
    </td>
    <td width="50%" align="center" valign="top">
      <a href="assets/screenshots/resume-studio.png">
        <img src="assets/screenshots/resume-studio.png" alt="Resume and Cover Letter Studio" width="100%" />
      </a>
      <br />
      <strong>Evidence-Grounded Resume Studio</strong>
      <p><em>Structured Master Resume & Cover Letter editor with ATS scoring (94/100), recruiter review, PDF/DOCX exports, and RTL Arabic support.</em></p>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center" valign="top">
      <a href="assets/screenshots/assistant.png">
        <img src="assets/screenshots/assistant.png" alt="Docked Full-App AI Assistant" width="100%" />
      </a>
      <br />
      <strong>Docked 32-Tool AI Assistant</strong>
      <p><em>Full-app conversational assistant with SSE streaming, structured action cards, context compaction, and live workspace integration.</em></p>
    </td>
    <td width="50%" align="center" valign="top">
      <a href="assets/screenshots/mobile-access.png">
        <img src="assets/screenshots/mobile-access.png" alt="Private Tailscale Mobile Access" width="100%" />
      </a>
      <br />
      <strong>Private Tailscale Mobile Access</strong>
      <p><em>Zero-cloud mobile companion via embedded Go tsnet tunnel with 60-second one-tap QR Quick-Pair for phones and tablets.</em></p>
    </td>
  </tr>
</table>

---

## Key Features

### 🛡️ 100% Local-First Privacy & Security
- **Loopback Execution:** Runs locally on `127.0.0.1` with zero outbound telemetry, trackers, or cloud subscriptions.
- **Local SQLite & OS Secret Vaults:** Database resides on disk with WAL journaling. Sensitive credentials (LLM API keys, IMAP passwords) are sealed in OS-level hardware vaults: Windows DPAPI, macOS Keychain, or Linux Secret Service.
- **Tamper-Evident Audit Logging:** Cryptographic hash-chained audit ledger tracks every automated action, status update, and credential access.

### 🤖 32-Tool Conversational AI Assistant
- **Context-Aware In-App AI:** Docked desktop split-workspace powered by LangGraph & LiteLLM with streaming tool calling and dynamic context budgeting.
- **Structured Action Cards:** Real-time job match cards, candidate review summaries, and one-click navigation links rendered directly inside chat streams.
- **Profile Auto-Fill:** Upload any existing PDF or DOCX resume to interactively extract, review, and auto-fill your core career profile attributes.

### 📄 Evidence-Grounded Resume & Cover Letter Studio
- **Anti-Hallucination Grounding:** Strict provenance checking guarantees tailored resumes and cover letters never invent facts, employers, or metrics absent from your Master Resume.
- **ATS & Recruiter Simulation:** Evaluates keyword alignment, readability, and structural compliance with ATS scores and recruiter verdicts (`YES`, `MAYBE`, `NO`).
- **Visual Diffs & Dual Export:** Review line-by-line `+ / -` diffs against your Master Baseline. Export pixel-perfect PDF and DOCX files with comprehensive right-to-left (RTL) Arabic typography.

### 🌐 Interactive Browser Apply Automation
- **Live `<canvas>` Viewport:** Embedded Playwright session streamed over WebSocket with low-latency visual feedback.
- **Take Over & Hand Back:** Fluid human-in-the-loop intervention. Solve CAPTCHAs or 2FA challenges manually, then hand control back to the agent with a single click.
- **Verified Submission Safeguards:** Submissions require verified multi-signal confirmation (URL transitions, confirmation banners, DOM receipts) before updating pipeline status.

### 🔍 Multi-Source Job Discovery & Anti-Scam Intelligence
- **13+ Native Search Feeds:** Aggregates public job boards, ATS feeds, and regional platforms with fuzzy deduplication.
- **Headed Persistent Browser Profile:** Dedicated isolated persistent browser profile allows automated discovery on complex authentication-gated regional boards.
- **Scam & Legitimacy Signals:** Multi-factor analysis flags phantom postings, pay-to-apply schemes, suspicious off-platform WhatsApp/Telegram contacts, and missing locations.

### 📱 Private Mobile Access & Quick-Pair PWA
- **Embedded Tailscale Tunnel:** Built-in Go `tsnet` daemon connects to your private Tailscale WireGuard mesh with zero port forwarding or public IP exposure.
- **60-Second Quick-Pair:** Scan a dynamic QR code on your desktop screen to instantly pair your phone or tablet without re-entering passwords or tokens.
- **Auto-Stop Lifecycle:** The mobile tunnel closes automatically whenever CIOS Desktop shuts down.

### 🎨 Craft-Driven Modern UX
- **5 Global Locales:** Full internationalization for English, German, French, Spanish, and Arabic (with complete RTL mirroring).
- **System-Adaptable Palettes:** 4 high-contrast themes (Classic, Nordic Slate, Blue Slate, Cobalt Orange) supporting dynamic Light and Dark modes.
- **Windows Desktop Installers:** Native Tauri v2 desktop packages for Windows (`.exe`, `.msi`), with macOS and Linux support planned for future releases.

---

## Architecture

```text
cios/
├── apps/
│   ├── api/              # FastAPI local server (SQLite/Alembic, sealed routers, vault, LLM router)
│   ├── web/              # React 18 + Vite + Tailwind SPA (i18next, React Query, Zustand, design system)
│   └── desktop/          # Tauri v2 native desktop shell hosting the bundled FastAPI sidecar
├── packages/
│   ├── design-system/    # Accessible theme tokens, brand marks, and shared UI primitives
│   └── shared-types/     # Shared TypeScript domain models and API contracts
├── services/
│   ├── search/           # Standalone cios_search engine (multi-source plugins, dedup, scoring)
│   ├── tailnet/          # Embedded Go tsnet binary for WireGuard mobile access
│   ├── agent-worker/     # LangGraph + LiteLLM assistant execution and tool runtime
│   ├── browser-worker/   # Playwright headless/headed form decoding and verified submission
│   └── email-sync/       # IMAP/OAuth connectors for employer communication tracking
├── assets/               # Brand assets, logos, and high-resolution product screenshots
├── scripts/              # One-command server launcher, OpenAPI export, and hygiene checks
├── start.bat             # One-click Windows setup & launcher (API + UI + browser)
└── docs/api/             # Canonical OpenAPI 3.1 specification (openapi.yaml)
```

---

## Quick Start

### Option A: Desktop Installer (Recommended — Windows)

1. Download the latest Windows installer from the repository's **Releases** tab:
   - **`CIOS_1.0.0_x64-setup.exe`** (per-user install, no admin required — recommended)
   - **`CIOS_1.0.0_x64_en-US.msi`** (machine-wide installer)
2. Launch the installer and follow the on-screen setup prompts.

> **Note:** Currently Windows only (macOS and Linux support is planned for later releases). Desktop installers are currently unsigned — on Windows, click **More info** → **Run anyway** on the SmartScreen prompt.

---

### Option B: Run from Source (One-Click Launcher)

#### Prerequisites
- **Python:** 3.12 or newer
- **Node.js:** 20 or newer (`npm 10+`)
- **Go:** 1.23+ *(optional — only needed to build the embedded Tailscale mobile helper)*
- **Git:** Standard git client

#### One-Click Start (Windows)
```bash
git clone https://github.com/mdsohail99/CIOS.git cios
cd cios
start.bat
```

Double-clicking `start.bat` (or running it from a terminal) handles first-time setup automatically — creates `apps/api/.venv`, installs backend/frontend dependencies if missing, generates local `.env` secrets, runs `alembic upgrade head`, boots both the FastAPI API (`127.0.0.1:8000`) and Vite UI (`http://localhost:5173`), and opens CIOS in your default browser.

Once dependencies are already installed, you can also start both servers directly with:
```bash
apps\api\.venv\Scripts\python.exe scripts\start_servers.py
```

For manual step-by-step commands, testing, and packaging recipes, consult [`SETUP.md`](SETUP.md).

---

### Option C: Connect External AI Agents (Local MCP Server)

CIOS exposes an inbound **Model Context Protocol (MCP)** server so external AI harnesses (Claude Desktop, Cursor, Antigravity, Codex) can operate CIOS locally — works with both the **web app (`start.bat`)** and the **packaged Windows `.exe`**:

- **Streamable HTTP:** `POST http://127.0.0.1:8000/mcp` (authenticated with `X-CIOS-Install-Token` from `apps/api/.env` or `%APPDATA%\app.cios.desktop\install-token`)
- **`stdio` bridge:** Run `python scripts/mcp_server.py` (automatically discovers the local URL and install token for both dev and desktop installs)

```json
{
  "mcpServers": {
    "cios": {
      "command": "python",
      "args": ["C:/path/to/cios/scripts/mcp_server.py"]
    }
  }
}
```

> **Safety:** High-impact actions (`submit_application`, follow-up email sending) remain protected by server-side confirmation and audit rules even when driven by external agents.

---

## Security & Privacy Model

| Dimension | CIOS Architecture Guarantee |
|:---|:---|
| **Data Residency** | All databases, resumes, logs, and cache files reside strictly on your local disk. |
| **API Key Storage** | Stored in hardware-backed OS keyrings (Windows DPAPI, macOS Keychain, Linux Secret Service). |
| **Telemetry & Tracking** | Zero third-party analytics, error trackers, tracking pixels, or phone-home pings. |
| **Mobile Mesh** | End-to-end encrypted WireGuard tunnel via Tailscale. No public ports or relay servers. |
| **AI LLM Control** | Bring your own keys (OpenAI, Anthropic, Gemini, DeepSeek, Grok, Ollama, or local LM Studio). |

To report security vulnerabilities or review disclosure guidelines, read [`SECURITY.md`](SECURITY.md).

---

## Documentation & Project Links

- **Installation & Developer Setup:** [`SETUP.md`](SETUP.md)
- **Contribution Guidelines:** [`CONTRIBUTING.md`](CONTRIBUTING.md)
- **Security Policy:** [`SECURITY.md`](SECURITY.md)
- **Release Changelog:** [`CHANGELOG.md`](CHANGELOG.md)
- **Code of Conduct:** [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)
- **Third-Party Notices:** [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)

---

## License

CIOS is source-available software licensed under the **PolyForm Noncommercial License 1.0.0**. Commercial use requires a separate commercial license.

For commercial licensing arrangements or enterprise deployments, contact the project maintainers. See [`LICENSE`](LICENSE) for complete legal terms.
