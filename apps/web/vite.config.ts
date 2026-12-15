import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import { VitePWA } from 'vite-plugin-pwa';
import { fileURLToPath, URL } from 'node:url';

export default defineConfig({
  resolve: {
    alias: {
      '@cios/shared-types': fileURLToPath(new URL('../../packages/shared-types/src/index.ts', import.meta.url)),
      '@cios/design-system': fileURLToPath(new URL('../../packages/design-system/src/index.ts', import.meta.url)),
      // Moved design-system tests live outside the Vite root; bare test
      // deps cannot be resolved by walking up from the package dir, so
      // point this one at the app's installed copy (same file the
      // in-tree tests resolve to via node_modules).
      '@testing-library/react': fileURLToPath(new URL('./node_modules/@testing-library/react/dist/index.js', import.meta.url)),
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  plugins: [
    react(),
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['favicon.ico', 'icons/favicon-32.png', 'icons/icon-192.png', 'icons/icon-512.png'],
      manifest: {
        name: 'CIOS — Career Intelligence Operating System',
        short_name: 'CIOS',
        description: 'Job search, tailored applications, CRM tracking, interview prep and skills — for everyone, every industry.',
        start_url: '/',
        scope: '/',
        display: 'standalone',
        background_color: '#F5F8FC',
        theme_color: '#2563A8',
        icons: [
          { src: '/icons/icon-192.png', sizes: '192x192', type: 'image/png' },
          { src: '/icons/icon-512.png', sizes: '512x512', type: 'image/png' },
        ],
      },
      workbox: {
        // Offline read of saved jobs / applications (spec §11).
        runtimeCaching: [
          {
            urlPattern: ({ url }) => url.pathname.startsWith('/api/v1/jobs') || url.pathname.startsWith('/api/v1/applications'),
            handler: 'NetworkFirst',
            options: { cacheName: 'cios-api', networkTimeoutSeconds: 5, expiration: { maxEntries: 100, maxAgeSeconds: 86400 } },
          },
          { urlPattern: ({ request }) => request.destination === 'document', handler: 'NetworkFirst', options: { cacheName: 'cios-pages' } },
        ],
      },
    }),
  ],
  server: {
    port: 5173,
    // Design-system source lives outside the Vite root (../../packages);
    // allow serving it so its tests (and the app's imports of it) resolve.
    // The Vite root itself must ALSO be listed: an explicit fs.allow
    // replaces Vite's default (workspace root), and without it the dev
    // server 403s even index.html — which broke the Playwright e2e suite
    // (Vite dev serves the app in e2e). Wave-3 integration fix.
    fs: { allow: [fileURLToPath(new URL('.', import.meta.url)), fileURLToPath(new URL('../../packages', import.meta.url))] },
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      // Auth lives at /auth/* (not /api/*): without this, GET /auth/me
      // hits the Vite SPA fallback and returns index.html instead of JSON.
      '/auth': { target: 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
  build: {
    rollupOptions: {
      output: {
        // Isolate offline i18n runtime and per-language JSON bundles into dedicated
        // static chunks so adding 5 UI languages keeps the main app entry chunk
        // within docs/performance-budgets.md limits while preserving synchronous boot.
        manualChunks(id: string) {
          const normalized = id.replace(/\\/g, '/');
          if (normalized.includes('/node_modules/i18next/') || normalized.includes('/node_modules/react-i18next/')) {
            return 'i18n-vendor';
          }
          const locMatch = normalized.match(/\/src\/i18n\/locales\/([a-z]{2})\/translation\.json$/);
          if (locMatch) {
            return `locale-${locMatch[1]}`;
          }
          return undefined;
        },
      },
    },
  },
  test: {
    environment: 'jsdom', globals: true, setupFiles: ['./src/test-setup.ts'],
    // Design-system tests moved with the package (wave-1); they live
    // outside the Vite root, so the default `**/*.test.*` glob (rooted
    // at apps/web) would silently drop them. Include the package path.
    include: ['src/**/*.{test,spec}.?(c|m)[jt]s?(x)', '../../packages/design-system/src/**/*.{test,spec}.?(c|m)[jt]s?(x)'],
  },
});
