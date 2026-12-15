#!/usr/bin/env node
/**
 * Build the optional embedded `cios-tailnet` Go `tsnet` sidecar for CIOS Mobile Access.
 *
 * Output:
 *   services/tailnet/bin/cios-tailnet(.exe)
 *   (and copied to apps/desktop/src-tauri/sidecar/cios-tailnet(.exe) when sidecar dir exists)
 *
 * Usage:
 *   npm run build:tailnet --prefix apps/desktop
 *   node apps/desktop/scripts/build-tailnet.mjs --optional   # exit 0 if Go is unavailable
 */
import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const optional = process.argv.includes('--optional');
const DESKTOP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const REPO_ROOT = path.resolve(DESKTOP, '..', '..');
const TAILNET_DIR = path.join(REPO_ROOT, 'services', 'tailnet');
const BIN_DIR = path.join(TAILNET_DIR, 'bin');
const win = process.platform === 'win32';
const binName = win ? 'cios-tailnet.exe' : 'cios-tailnet';
const outPath = path.join(BIN_DIR, binName);

function resolveGoBinary() {
  const probe = spawnSync('go', ['version'], { encoding: 'utf8' });
  if (probe.status === 0) {
    return 'go';
  }
  if (win) {
    const winDefault = 'C:\\Program Files\\Go\\bin\\go.exe';
    if (existsSync(winDefault)) {
      return winDefault;
    }
  }
  return null;
}

const goBin = resolveGoBinary();
if (!goBin) {
  const msg =
    'Go 1.23+ toolchain not found on PATH. Install Go from https://go.dev/dl/ to build cios-tailnet.';
  if (optional) {
    console.warn(`[build-tailnet] Skipping optional build: ${msg}`);
    process.exit(0);
  }
  console.error(`[build-tailnet] ${msg}`);
  process.exit(1);
}

mkdirSync(BIN_DIR, { recursive: true });

if (!existsSync(path.join(TAILNET_DIR, 'go.sum'))) {
  const tidy = spawnSync(goBin, ['mod', 'tidy'], { cwd: TAILNET_DIR, stdio: 'inherit' });
  if ((tidy.status ?? 1) !== 0) {
    process.exit(tidy.status ?? 1);
  }
}

const build = spawnSync(
  goBin,
  ['build', '-trimpath', '-ldflags', '-s -w', '-o', outPath, '.'],
  { cwd: TAILNET_DIR, stdio: 'inherit' },
);
if ((build.status ?? 1) !== 0) {
  process.exit(build.status ?? 1);
}

const sidecarDir = path.join(DESKTOP, 'src-tauri', 'sidecar');
if (existsSync(sidecarDir)) {
  copyFileSync(outPath, path.join(sidecarDir, binName));
}

console.log(`[build-tailnet] Built ${outPath}`);
