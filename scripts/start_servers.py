"""One-command launcher for CIOS v3 (FastAPI backend + Vite web UI).

Handles repeated launches gracefully:
- If both CIOS backend and frontend are already running, opens the browser
  and exits cleanly without spawning duplicates.
- If only one CIOS server is running, starts only the missing side (and never
  terminates pre-existing processes on exit).
- If an unrelated app occupies port 8000 or 5173, exits with a clear error.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8000
FRONTEND_PORT = 5173
WATCH_INTERVAL_SECONDS = 1.0
IGNORED_DIRECTORIES = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _api_dir(root: Path) -> Path:
    return root / "apps" / "api"


def _web_dir(root: Path) -> Path:
    return root / "apps" / "web"


def _backend_python(api_dir: Path) -> str:
    """Prefer the API virtualenv interpreter even when invoked with system Python."""
    win_py = api_dir / ".venv" / "Scripts" / "python.exe"
    if win_py.is_file():
        return str(win_py)
    unix_py = api_dir / ".venv" / "bin" / "python"
    if unix_py.is_file():
        return str(unix_py)
    return sys.executable


def _port_in_use(port: int) -> bool:
    """Return True if *port* is bound on either IPv4 (127.0.0.1) or IPv6 (::1)."""
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.5)
                if probe.connect_ex((host, port)) == 0:
                    return True
        except OSError:
            continue
    return False


def _probe_cios_api() -> bool:
    try:
        with urllib.request.urlopen(f"http://{BACKEND_HOST}:{BACKEND_PORT}/health", timeout=1.5) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return isinstance(data, dict) and data.get("service") == "cios-api"
    except (OSError, ValueError):
        return False


def _probe_cios_frontend() -> bool:
    try:
        with urllib.request.urlopen(f"http://localhost:{FRONTEND_PORT}", timeout=1.5) as resp:
            if not (200 <= resp.status < 400):
                return False
            body = resp.read(4096).decode("utf-8", errors="ignore")
            return "CIOS" in body or "vite" in body.lower()
    except (OSError, ValueError):
        return False


def _creation_flags() -> int:
    return subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0


def _stop_process_tree(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _source_snapshot(root: Path) -> dict[Path, int]:
    """Track mtimes for backend/service Python files to restart Uvicorn cleanly."""
    snapshot: dict[Path, int] = {}
    for base in (_api_dir(root) / "src", root / "services"):
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if any(part in IGNORED_DIRECTORIES for part in path.parts):
                continue
            try:
                snapshot[path] = path.stat().st_mtime_ns
            except FileNotFoundError:
                continue
    return snapshot


def _wait_http_ok(url: str, proc: subprocess.Popen[bytes], timeout_seconds: float = 60.0) -> bool:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if 200 <= resp.status < 400:
                    return True
        except OSError:
            time.sleep(0.5)
            continue
        time.sleep(0.5)
    return False


def _start_backend(api_dir: Path) -> subprocess.Popen[bytes]:
    cmd = [
        _backend_python(api_dir),
        "-m",
        "uvicorn",
        "src.main:app",
        "--host",
        BACKEND_HOST,
        "--port",
        str(BACKEND_PORT),
    ]
    return subprocess.Popen(cmd, cwd=str(api_dir), creationflags=_creation_flags())


def _start_frontend(web_dir: Path) -> subprocess.Popen[bytes]:
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    return subprocess.Popen([npm_cmd, "run", "dev"], cwd=str(web_dir), creationflags=_creation_flags())


def main() -> int:
    root = _repo_root()
    api_dir = _api_dir(root)
    web_dir = _web_dir(root)
    frontend_url = f"http://localhost:{FRONTEND_PORT}"

    api_busy = _port_in_use(BACKEND_PORT)
    api_is_cios = _probe_cios_api() if api_busy else False
    if api_busy and not api_is_cios:
        print(f"[CIOS] Port {BACKEND_PORT} is in use by another application (not CIOS). Close it and try again.")
        return 1

    web_busy = _port_in_use(FRONTEND_PORT)
    web_is_cios = _probe_cios_frontend() if web_busy else False
    if web_busy and not web_is_cios:
        print(f"[CIOS] Port {FRONTEND_PORT} is in use by another application (not CIOS). Close it and try again.")
        return 1

    if api_is_cios and web_is_cios:
        print(f"[CIOS] Already running at {frontend_url} — opening browser...")
        webbrowser.open(frontend_url)
        return 0

    backend_proc: subprocess.Popen[bytes] | None = None
    frontend_proc: subprocess.Popen[bytes] | None = None
    stop_event = threading.Event()

    try:
        if not api_is_cios:
            print("[CIOS] Starting backend API...")
            backend_proc = _start_backend(api_dir)
            if not _wait_http_ok(f"http://{BACKEND_HOST}:{BACKEND_PORT}/health", backend_proc, timeout_seconds=60.0):
                print("[CIOS] Backend API failed to become healthy within 60s.")
                return 1
        else:
            print("[CIOS] Backend API is already running.")

        if not web_is_cios:
            print("[CIOS] Starting web frontend...")
            frontend_proc = _start_frontend(web_dir)
            if not _wait_http_ok(frontend_url, frontend_proc, timeout_seconds=30.0):
                print("[CIOS] Web frontend failed to respond within 30s.")
                return 1
        else:
            print("[CIOS] Web frontend is already running.")

        print("\n========================================")
        print("  CIOS is running!")
        print(f"  Backend:  http://{BACKEND_HOST}:{BACKEND_PORT}")
        print(f"  Frontend: {frontend_url}")
        print("========================================\n")

        webbrowser.open(frontend_url)

        def wait_for_enter() -> None:
            try:
                input("Press Enter to stop servers started by this launcher...\n")
            except EOFError:
                return
            stop_event.set()

        threading.Thread(target=wait_for_enter, daemon=True).start()
        previous_snapshot = _source_snapshot(root) if backend_proc is not None else {}

        while not stop_event.wait(WATCH_INTERVAL_SECONDS):
            if frontend_proc is not None and frontend_proc.poll() is not None:
                print(f"[CIOS] Frontend exited unexpectedly (code {frontend_proc.returncode}).")
                return 1

            if backend_proc is not None:
                if backend_proc.poll() is not None:
                    print(f"[CIOS] Backend exited (code {backend_proc.returncode}); restarting...")
                    backend_proc = _start_backend(api_dir)
                    previous_snapshot = _source_snapshot(root)
                    continue

                current_snapshot = _source_snapshot(root)
                if current_snapshot != previous_snapshot:
                    print("[CIOS] Backend source changed; reloading API...")
                    _stop_process_tree(backend_proc)
                    backend_proc = _start_backend(api_dir)
                    previous_snapshot = current_snapshot
    except KeyboardInterrupt:
        print("\n[CIOS] Stopping servers...")
    finally:
        _stop_process_tree(frontend_proc)
        _stop_process_tree(backend_proc)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
