# Changelog

All notable changes to CIOS are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-16

Initial public release of CIOS (Career Intelligence Operating System) for local-first web and unsigned desktop deployment.

### Added
- **Local-First Backend (`apps/api`):** FastAPI server with SQLite + Alembic migrations, OS-backed secret vault, tamper-evident hash-chained audit log, sealed plugin architecture, FX-aware salary matching, and OpenAPI 3.1 contract (`docs/api/openapi.yaml`).
- **Multi-Source Job Search (`services/search`):** Standalone `cios_search` package with multi-board feeds, fuzzy description deduplication, location matching, scam/legitimacy signals, saved searches, and a persistent local browser profile for headed regional sources.
- **Evidence-Grounded Resume & Cover Letter Studio:** PDF/DOCX resume import with non-destructive Profile auto-fill review, master resume & master cover letter builders, anti-fabrication tailoring with adaptive token budgets, LLM judge & recruiter review, visual line diffs, inline editing, and PDF/DOCX export (including Arabic RTL support).
- **Interactive Browser Automation (`services/browser-worker`):** Live `<canvas>` WebSocket browser viewport with instant Take Over / Resume Agent, grounded LLM screening-question resolution, Q&A memory, ATS playbooks, and verified submission safeguards.
- **AI Career Assistant & Inbound MCP Server (`services/agent-worker`, `apps/api/src/mcp`):** Multi-thread SSE streaming assistant with 48 tools, context compaction, structured action cards, outbound MCP client support, and a 54-tool inbound MCP server (`POST /mcp` + `scripts/mcp_server.py`) for external harnesses.
- **CRM, Interview Prep, Skills, Email & Channels:** Application pipeline, contacts management, follow-up templates, rejection learning, Interview Prep + Voice practice, skills gap & career roadmap, Gmail/Outlook/IMAP + Google Calendar sync, and Telegram/WhatsApp notifications.
- **Modern Web, One-Click Launcher & Desktop Shell (`apps/web`, `apps/desktop`, `start.bat`):** React 18 + Vite + Tailwind UI with 5 locales (`en`, `de`, `fr`, `es`, `ar` RTL), Interactive Spotlight Product Tour, redesigned Onboarding, one-click `start.bat` + `scripts/start_servers.py` launcher, and a Windows Tauri v2 desktop shell with PyInstaller sidecar packaging, automatic free-port fallback, and GitHub Releases in-app auto-updates.
