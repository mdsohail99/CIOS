# Email sync service

Gmail connector only, `gmail.readonly`. See `docs/api/email-sync.md`.

**Status:** implemented against the Gmail API; requires real Google OAuth credentials in the vault (client ID/secret + refresh token) before any real sync runs. Connect via `GET /api/v1/email/oauth/connect` (redirects to Google consent, `gmail.readonly`); the callback stores the refresh token in the vault only. Without a connected account `POST /api/v1/email/sync` returns 409 (not a silent 0 processed), and the background scheduler (`apps/api/src/services/email_scheduler.py`, every `email_sync_interval_minutes` = 15 min) skips its run. No mock data path in production.

**Import note:** this directory is hyphenated (`services/email-sync`), so it is not an importable package. The API router loads `src/gmail_client.py` by file path and injects `process_email` — do not reintroduce a `services.email_sync` import or an import of the router from this module.
