#!/usr/bin/env node
/**
 * Build the frozen `cios-api` sidecar that `tauri.conf.json` bundles.
 *
 * Output: apps/desktop/src-tauri/sidecar/cios-api/{cios-api.exe,_internal/}
 * which `backend.rs::find_sidecar` launches from the installed resource dir.
 *
 * Run before `tauri build`: `npm run build:sidecar` (apps/desktop).
 */
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const DESKTOP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const API = path.resolve(DESKTOP, '..', 'api');
const win = process.platform === 'win32';
const venvPython = path.join(API, '.venv', win ? 'Scripts' : 'bin', win ? 'python.exe' : 'python');

if (!existsSync(venvPython)) {
  console.error(`No venv interpreter at ${venvPython}. Create it first:\n` +
    `  cd apps/api && python -m venv .venv && .venv/${win ? 'Scripts' : 'bin'}/pip install -r requirements.txt pyinstaller` +
    `\n  then, from the repo root: .venv/${win ? 'Scripts' : 'bin'}/pip install -e services/search` +
    ` (cios-api.spec fails loudly without it)`);
  process.exit(1);
}

const r = spawnSync(venvPython, [
  '-m', 'PyInstaller', '--noconfirm', '--clean',
  '--distpath', path.join(DESKTOP, 'src-tauri', 'sidecar'),
  '--workpath', path.join(DESKTOP, 'src-tauri', '.pyi-work'),
  'cios-api.spec',
], { cwd: API, stdio: 'inherit' });

process.exit(r.status ?? 1);
