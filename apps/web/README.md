# CIOS Web (`@cios/web`)

React 18 + TypeScript + Vite + Tailwind frontend for CIOS, supporting 5 locales (`en`, `de`, `fr`, `es`, `ar` RTL) and multiple Light/Dark palettes.

## Commands

Run from `apps/web/`:

```bash
npm ci               # install dependencies
npm run dev          # Vite dev server on http://localhost:5173 (proxies /api & /auth to 127.0.0.1:8000)
npm run typecheck    # TypeScript check
npm run lint         # ESLint + jsx-a11y
npm test             # Vitest unit & component tests
npm run build        # production bundle -> dist/
npm run preview      # preview production bundle
```

## Notes

- Shared primitives live in `packages/design-system`; shared API types live in `packages/shared-types`.
- In desktop builds (`apps/desktop`), Tauri injects `window.__CIOS_RUNTIME__` at launch so API calls route automatically to the active local loopback port without baking a port into the bundle.
