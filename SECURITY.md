# Security Policy

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues or pull requests.

Instead, report vulnerabilities privately using **GitHub Private Vulnerability Reporting** (under the repository's **Security → Advisories → Report a vulnerability** tab). Include:

- Affected component or file path
- Step-by-step reproduction details or proof of concept
- Potential impact and any suggested remediation

We aim to acknowledge reports within 72 hours and coordinate disclosure once a fix is ready.

## Supported Versions

| Version | Supported |
|---|---|
| `1.0.x` | Yes |

## Local-First Security Architecture

- **Loopback-only binding:** The FastAPI backend binds strictly to `127.0.0.1` (never exposed to the local network by default), protected by `TrustedHostMiddleware`, CORS/CSRF origin validation, and required install-local secrets (`CIOS_INSTALL_TOKEN`, `CIOS_JWT_SECRET`).
- **OS secret vault:** Provider API keys and OAuth secrets are stored via OS-backed encryption/keychain (`DPAPI` on Windows, Keychain on macOS, Secret Service on Linux) rather than plain text config files.
- **Minimal Tauri IPC surface:** `apps/desktop/src-tauri/capabilities/default.json` grants no filesystem, shell, or arbitrary process execution permissions to the webview, and enforces a strict Content Security Policy (`script-src 'self'`).
- **Unsigned local builds:** Desktop releases are currently unsigned and ship with the auto-updater disabled (`plugins.updater.active = false`). Verify checksums when downloading release artifacts and never run untrusted builds.
