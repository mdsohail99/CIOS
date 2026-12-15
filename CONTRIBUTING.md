# Contributing to CIOS

Thank you for your interest in contributing to CIOS! By participating in this project, you agree to abide by the [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md).

## Development Setup

1. Follow [`SETUP.md`](SETUP.md) to configure `apps/api/.env` (note: `.env` must live inside `apps/api/`, not at the repository root), install Python and Node dependencies, and run Alembic migrations.
2. Create a feature branch for your changes.
3. Keep pull requests focused, well-tested, and grounded in CIOS's plugin architecture:
   - Backend routes inside `apps/api/src/plugins/<plugin>/router.py` must be declared in that plugin's `manifest.json`.
   - Any API schema or route change must update `docs/api/openapi.yaml` via `python scripts/export_openapi.py`.
   - Any new user-facing web UI text must be added across all 5 locales (`en`, `de`, `fr`, `es`, `ar`) in `apps/web/src/i18n/locales/`.

## Quality Checks Before Opening a PR

Run the full verification suite locally before submitting:

```bash
# Python lint, typecheck, OpenAPI contract, and unit tests
ruff check apps/api/src apps/api/tests services
mypy --config-file apps/api/pyproject.toml apps/api/src
python scripts/export_openapi.py --check
python -m openapi_spec_validator docs/api/openapi.yaml
pytest apps/api/tests/unit apps/api/tests/evals -q
pytest services/search/tests -q

# Web lint, typecheck, unit tests, and production build
npm run lint --prefix apps/web
npm run typecheck --prefix apps/web
npm test --prefix apps/web
npm run build --prefix apps/web

# Desktop Rust tests (if modifying apps/desktop/)
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml
```

## Security & Privacy Rules

- Never commit `.env` files, API keys, OAuth client secrets, or local `.db` files.
- Never add anti-bot/CAPTCHA evasion or automated challenge solving to search or browser modules.
- Preserve local-only loopback defaults (`127.0.0.1`) and strict input validation across API and Tauri IPC boundaries.
