# Third-Party Notices

CIOS (Career Intelligence Operating System) is licensed under the **PolyForm Noncommercial License 1.0.0** (see [LICENSE](LICENSE)).

The third-party packages, bundled fonts, and icon/brand assets below are distributed or referenced under their own respective licenses:

## Python Runtime Dependencies (`apps/api/requirements.txt`)
- **`fpdf2`** (`2.9.0`) — LGPL-3.0-only. Dynamically loaded/bundled unmodified library for PDF export.
- **`pdfminer.six`** (`20260107`) — MIT License. PDF text extraction and layout analysis.
- **`pypdf`** (`7.4.0`) — BSD-3-Clause License. PDF parsing and inspection.
- **`python-docx`** (`1.2.0`) — MIT License. DOCX generation and parsing.
- **`uharfbuzz`** (`0.45.0`) — Apache-2.0 License. OpenType text shaping.

## Web UI Dependencies (`apps/web/package.json`)
- **`@fontsource/sora`** (`^5.2.5`) — SIL Open Font License 1.1 (`OFL-1.1`).
- **`@solar-icons/react`** (`^2.8.0`) — MIT License.

## Bundled Fonts (`apps/api/src/plugins/resume/assets/fonts/`)
- **Arimo** (Digitized data copyright (c) 2010 Google Corporation) & **Liberation Serif / Mono / Sans** (Copyright (c) 2012 Red Hat, Inc.) — SIL Open Font License 1.1 (`OFL-1.1`). Full license text preserved at [apps/api/src/plugins/resume/assets/fonts/LICENSE.txt](apps/api/src/plugins/resume/assets/fonts/LICENSE.txt).

## Bundled Icons & Provider Marks (`apps/web/src/assets/logos/`)
- **Model provider icons (`apps/web/src/assets/logos/models/`)** — Sourced from OpenCode (`https://github.com/anomalyco/opencode`, MIT License, Copyright (c) 2025 opencode). Attribution and unmodified mapping preserved at [apps/web/src/assets/logos/models/NOTICE.txt](apps/web/src/assets/logos/models/NOTICE.txt).
- **Provider symbols (`apps/web/src/assets/logos/SOURCES.md`)** — Offline vector marks attributed in [apps/web/src/assets/logos/SOURCES.md](apps/web/src/assets/logos/SOURCES.md).

## Desktop Shell (`apps/desktop/src-tauri/Cargo.toml`)
- Tauri and Rust crate dependencies listed in `Cargo.toml` / `Cargo.lock` remain under their respective permissive open-source licenses (`MIT`, `Apache-2.0`, `BSD-3-Clause`).
