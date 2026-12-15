## Summary

<!-- Describe what this PR changes and why. -->

## Checklist

- [ ] Backend lint & typecheck pass (`ruff check`, `mypy`)
- [ ] Backend & search tests pass (`pytest apps/api/tests/unit apps/api/tests/evals`, `pytest services/search/tests`)
- [ ] OpenAPI spec is in sync (`python scripts/export_openapi.py --check`)
- [ ] Frontend lint, typecheck, tests & build pass (`npm run lint`, `npm run typecheck`, `npm test`, `npm run build` in `apps/web`)
- [ ] If touching `apps/desktop/src-tauri`, `cargo test` passes
- [ ] Any new web UI strings are added across all 5 locales (`en`, `de`, `fr`, `es`, `ar`)
- [ ] No secrets, `.env` files, or local database files are included
