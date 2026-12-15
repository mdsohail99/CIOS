"""Hybrid Tailscale Mobile Access controller & dynamic allowlist state.

Supports Hybrid Auto-Mode for CIOS Mobile Access:
- Priority 1 (``embedded``): bundled ``cios-tailnet`` / ``cios-tailnet.exe`` Go
  sidecar reverse proxy strictly targeting ``http://127.0.0.1:<active_port>``.
- Priority 2 (``system``): installed system ``tailscale`` CLI using
  ``tailscale status --json`` and ``tailscale serve --bg http://127.0.0.1:<active_port>``.
- Priority 3 (``none``): neither transport is available (``state = "unavailable"``,
  clean status with no developer-only error messages).

Exposes thread-safe status + active Tailnet host/origin queries and cleanly
terminates sidecars, tears down system Serve rules, and revokes pending QR pair
tokens on ``disable()`` and FastAPI lifespan shutdown.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import structlog

from .config import settings
from .database import restrict_owner_only
from .encryption import get_vault_dir
from .paths import repo_root
from .state_store import get_state_store

log = structlog.get_logger("cios-tailnet")

TailnetState = Literal["disabled", "starting", "needs_auth", "connected", "error", "unavailable"]
TailnetTransport = Literal["embedded", "system", "none"]

DEFAULT_TAILNET_HOSTNAME = "cios"
_SYSTEM_CLI_TIMEOUT_SECONDS = 10.0
_WINDOWS_TAILSCALE_EXE = Path(r"C:\Program Files\Tailscale\tailscale.exe")
_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_FQDN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def validate_tailnet_hostname(raw: str | None) -> str:
    """Validate and normalize a Tailnet MagicDNS hostname label."""
    if raw is None or not raw.strip():
        return DEFAULT_TAILNET_HOSTNAME
    cleaned = raw.strip().lower()
    if not _HOSTNAME_RE.fullmatch(cleaned):
        raise ValueError(
            "hostname must be 1-63 lowercase letters, digits, or hyphens (no leading/trailing hyphen)"
        )
    return cleaned


def _parse_tailnet_url(raw: str) -> tuple[str, str] | None:
    """Validate a Tailnet HTTPS URL and return ``(canonical_origin, fqdn)``."""
    text = (raw or "").strip().rstrip("/")
    if not text:
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return None
    if parsed.port is not None or parsed.path or parsed.params or parsed.query or parsed.fragment:
        return None
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or not host.endswith(".ts.net") or not _FQDN_RE.fullmatch(host):
        return None
    return f"https://{host}", host


def _parse_auth_url(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    return text


def get_tailnet_state_dir() -> Path:
    """Persistent tsnet node-state directory under the user's local app-data folder."""
    override = os.environ.get("CIOS_TAILNET_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return get_vault_dir().parent / "tailnet-state"


def _active_api_port() -> int:
    raw = os.environ.get("CIOS_PORT", "").strip()
    if raw:
        try:
            port = int(raw)
            if 1 <= port <= 65535:
                return port
        except ValueError:
            pass
    return int(settings.port)


def find_tailnet_binary() -> Path | None:
    """Locate the ``cios-tailnet`` binary, or ``None`` if not installed."""
    env_override = os.environ.get("CIOS_TAILNET_BIN")
    if env_override is not None:
        trimmed = env_override.strip()
        if not trimmed:
            return None
        candidate = Path(trimmed).expanduser()
        return candidate if candidate.is_file() else None

    bin_name = "cios-tailnet.exe" if sys.platform == "win32" else "cios-tailnet"
    exe_dir = Path(sys.executable).resolve().parent
    root = repo_root()
    candidates = [
        exe_dir / bin_name,
        exe_dir.parent / "cios-tailnet" / bin_name,
        root / "services" / "tailnet" / "bin" / bin_name,
        root / bin_name,
        root / "apps" / "desktop" / "src-tauri" / "sidecar" / bin_name,
        root / "apps" / "desktop" / "src-tauri" / "sidecar" / "cios-tailnet" / bin_name,
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def find_system_tailscale() -> Path | None:
    """Locate the system ``tailscale`` CLI binary, or ``None`` if not installed."""
    found = shutil.which("tailscale")
    if found:
        return Path(found)
    if sys.platform == "win32" and _WINDOWS_TAILSCALE_EXE.is_file():
        return _WINDOWS_TAILSCALE_EXE
    return None


def _run_system_tailscale(
    args: list[str],
    *,
    timeout: float = _SYSTEM_CLI_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(args, check=False, **kwargs)


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
    except OSError as exc:
        log.warning("tailnet_process_terminate_failed", error=str(exc))
    finally:
        for stream in (proc.stdout, proc.stderr, proc.stdin):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


class TailnetManager:
    """Thread-safe Hybrid Auto-Mode controller for Mobile Access."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._enabled = False
        self._state: TailnetState = "disabled"
        self._active_transport: TailnetTransport = "none"
        self._system_bin: Path | None = None
        self._tailnet_url: str | None = None
        self._tailnet_host: str | None = None
        self._auth_url: str | None = None
        self._hostname: str = DEFAULT_TAILNET_HOSTNAME
        self._error: str | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._generation = 0
        self._pending_pair_keys: set[str] = set()

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def hostname(self) -> str:
        with self._lock:
            return self._hostname

    def find_binary(self) -> Path | None:
        return find_tailnet_binary()

    def find_system_tailscale(self) -> Path | None:
        return find_system_tailscale()

    @staticmethod
    def _resolve_transport(*, binary_available: bool, system_available: bool) -> TailnetTransport:
        if binary_available:
            return "embedded"
        if system_available:
            return "system"
        return "none"

    def status(self) -> dict[str, Any]:
        binary_available = self.find_binary() is not None
        system_available = self.find_system_tailscale() is not None
        available_transport = self._resolve_transport(
            binary_available=binary_available,
            system_available=system_available,
        )
        with self._lock:
            transport: TailnetTransport = (
                self._active_transport
                if self._enabled and self._active_transport != "none"
                else available_transport
            )
            state: TailnetState = self._state
            if not self._enabled:
                if transport == "none":
                    state = "unavailable"
                elif state != "error":
                    state = "disabled"
            return {
                "enabled": self._enabled,
                "state": state,
                "transport": transport,
                "binaryAvailable": binary_available,
                "systemTailscaleAvailable": system_available,
                "tailnetUrl": self._tailnet_url if self._enabled and state == "connected" else None,
                "authUrl": self._auth_url if self._enabled and state == "needs_auth" else None,
                "hostname": self._hostname,
                "error": None if state == "unavailable" else self._error,
            }

    def get_active_tailnet_host(self) -> str | None:
        """Exact active ``*.ts.net`` FQDN when Mobile Access is connected, else ``None``."""
        with self._lock:
            if self._enabled and self._state == "connected" and self._tailnet_host:
                return self._tailnet_host
            return None

    def get_active_tailnet_origin(self) -> str | None:
        """Exact active ``https://<fqdn>`` origin when connected, else ``None``."""
        host = self.get_active_tailnet_host()
        return f"https://{host}" if host else None

    def is_connected(self) -> bool:
        return self.get_active_tailnet_host() is not None

    def track_pair_token_key(self, key: str) -> None:
        with self._lock:
            self._pending_pair_keys.add(key)

    def untrack_pair_token_key(self, key: str) -> None:
        with self._lock:
            self._pending_pair_keys.discard(key)

    def revoke_all_pair_tokens(self) -> int:
        with self._lock:
            keys = list(self._pending_pair_keys)
            self._pending_pair_keys.clear()
        store = get_state_store()
        revoked = 0
        for key in keys:
            if store.delete(key):
                revoked += 1
        return revoked

    def _spawn_process(
        self,
        binary: Path,
        target: str,
        hostname: str,
        state_dir: Path,
    ) -> subprocess.Popen[str]:
        kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "stdin": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        return subprocess.Popen(
            [
                str(binary),
                "--target",
                target,
                "--hostname",
                hostname,
                "--state-dir",
                str(state_dir),
            ],
            **kwargs,
        )

    def enable(self, hostname: str | None = None) -> dict[str, Any]:
        clean_hostname = validate_tailnet_hostname(hostname)
        binary = self.find_binary()
        if binary is not None:
            return self._enable_embedded(binary, clean_hostname)

        tailscale_bin = self.find_system_tailscale()
        if tailscale_bin is not None:
            return self._enable_system(tailscale_bin, clean_hostname)

        old_proc: subprocess.Popen[str] | None = None
        old_system_bin: Path | None = None
        with self._lock:
            old_proc = self._proc
            if self._active_transport == "system":
                old_system_bin = self._system_bin
            self._proc = None
            self._active_transport = "none"
            self._system_bin = None
            self._enabled = False
            self._hostname = clean_hostname
            self._state = "unavailable"
            self._tailnet_url = None
            self._tailnet_host = None
            self._auth_url = None
            self._error = None
            self._generation += 1
        if old_proc is not None:
            _terminate_process(old_proc)
        if old_system_bin is not None:
            self._teardown_system_serve(old_system_bin)
        self.revoke_all_pair_tokens()
        return self.status()

    def _enable_embedded(self, binary: Path, clean_hostname: str) -> dict[str, Any]:
        old_proc: subprocess.Popen[str] | None = None
        old_system_bin: Path | None = None
        with self._lock:
            if (
                self._enabled
                and self._active_transport == "embedded"
                and self._hostname == clean_hostname
                and self._proc is not None
                and self._proc.poll() is None
            ):
                return self.status()
            old_proc = self._proc
            if self._active_transport == "system":
                old_system_bin = self._system_bin
            self._proc = None
            self._system_bin = None
            self._generation += 1
            generation = self._generation
            self._enabled = True
            self._active_transport = "embedded"
            self._hostname = clean_hostname
            self._state = "starting"
            self._tailnet_url = None
            self._tailnet_host = None
            self._auth_url = None
            self._error = None

        if old_proc is not None:
            _terminate_process(old_proc)
        if old_system_bin is not None:
            self._teardown_system_serve(old_system_bin)
        self.revoke_all_pair_tokens()

        state_dir = get_tailnet_state_dir()
        created = not state_dir.exists()
        state_dir.mkdir(parents=True, exist_ok=True)
        if created:
            restrict_owner_only(state_dir)

        target = f"http://127.0.0.1:{_active_api_port()}"
        try:
            proc = self._spawn_process(binary, target, clean_hostname, state_dir)
        except OSError as exc:
            with self._lock:
                if self._generation == generation:
                    self._enabled = False
                    self._active_transport = "none"
                    self._state = "error"
                    self._error = f"Failed to start Mobile Access: {exc}"
            return self.status()

        with self._lock:
            if self._generation != generation or not self._enabled:
                _terminate_process(proc)
                return self.status()
            self._proc = proc

        reader = threading.Thread(
            target=self._read_events,
            args=(proc, generation),
            name=f"cios-tailnet-reader-{generation}",
            daemon=True,
        )
        reader.start()
        return self.status()

    def _set_system_error(self, generation: int, message: str) -> None:
        with self._lock:
            if self._generation == generation:
                self._enabled = False
                self._active_transport = "none"
                self._system_bin = None
                self._state = "error"
                self._tailnet_url = None
                self._tailnet_host = None
                self._auth_url = None
                self._error = message

    def _teardown_system_serve(self, tailscale_bin: Path) -> None:
        try:
            res = _run_system_tailscale([str(tailscale_bin), "serve", "--https=443", "off"])
            if res.returncode != 0:
                _run_system_tailscale([str(tailscale_bin), "serve", "reset"])
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("tailnet_system_serve_teardown_failed", error=str(exc))

    def _enable_system(self, tailscale_bin: Path, clean_hostname: str) -> dict[str, Any]:
        old_proc: subprocess.Popen[str] | None = None
        with self._lock:
            if (
                self._enabled
                and self._active_transport == "system"
                and self._state == "connected"
                and self._tailnet_host
            ):
                return self.status()
            old_proc = self._proc
            self._proc = None
            self._generation += 1
            generation = self._generation
            self._enabled = True
            self._active_transport = "system"
            self._system_bin = tailscale_bin
            self._hostname = clean_hostname
            self._state = "starting"
            self._tailnet_url = None
            self._tailnet_host = None
            self._auth_url = None
            self._error = None

        if old_proc is not None:
            _terminate_process(old_proc)
        self.revoke_all_pair_tokens()

        try:
            status_res = _run_system_tailscale([str(tailscale_bin), "status", "--json"])
        except subprocess.TimeoutExpired:
            self._set_system_error(
                generation,
                "Tailscale did not respond in time. Make sure Tailscale is running and try again.",
            )
            return self.status()
        except OSError as exc:
            self._set_system_error(generation, f"Could not run Tailscale on this device: {exc}")
            return self.status()

        data: dict[str, Any] | None = None
        raw_out = (status_res.stdout or "").strip()
        if raw_out:
            try:
                parsed_json = json.loads(raw_out)
                if isinstance(parsed_json, dict):
                    data = parsed_json
            except json.JSONDecodeError:
                data = None

        if data is None:
            detail = (status_res.stderr or status_res.stdout or "").strip()
            msg = (
                detail[:240]
                if detail
                else "Tailscale is not running on this device. Start Tailscale and try again."
            )
            self._set_system_error(generation, msg)
            return self.status()

        backend_state = str(data.get("BackendState") or "").strip()
        raw_auth_url = str(data.get("AuthURL") or "").strip()
        auth_url = _parse_auth_url(raw_auth_url)

        if backend_state == "NeedsLogin" or auth_url is not None:
            with self._lock:
                if self._generation == generation and self._enabled:
                    self._state = "needs_auth"
                    self._auth_url = auth_url
                    self._tailnet_url = None
                    self._tailnet_host = None
                    self._error = None
            return self.status()

        if backend_state != "Running":
            self._set_system_error(
                generation,
                f"Tailscale is not connected (status: {backend_state or 'stopped'}). "
                "Open Tailscale and connect to your tailnet.",
            )
            return self.status()

        self_info = data.get("Self")
        raw_dns = str(self_info.get("DNSName") or "").strip() if isinstance(self_info, dict) else ""
        dns_name = raw_dns.rstrip(".")
        if not dns_name:
            self._set_system_error(
                generation,
                "Enable MagicDNS and HTTPS in your Tailscale admin console to use Mobile Access.",
            )
            return self.status()

        parsed_url = _parse_tailnet_url(f"https://{dns_name}")
        if parsed_url is None:
            self._set_system_error(
                generation,
                "Tailscale returned an unsupported device hostname. Enable MagicDNS (*.ts.net) in Tailscale.",
            )
            return self.status()
        origin, fqdn = parsed_url

        # Strictly proxy loopback only — never expose non-loopback targets.
        target = f"http://127.0.0.1:{_active_api_port()}"
        try:
            serve_res = _run_system_tailscale([str(tailscale_bin), "serve", "--bg", target])
        except subprocess.TimeoutExpired:
            self._set_system_error(
                generation,
                "Timed out configuring Tailscale Serve. Make sure HTTPS is enabled in your Tailscale tailnet.",
            )
            return self.status()
        except OSError as exc:
            self._set_system_error(generation, f"Could not configure Tailscale Serve: {exc}")
            return self.status()

        if serve_res.returncode != 0:
            detail = (serve_res.stderr or serve_res.stdout or "").strip()
            msg = detail[:240] if detail else f"Tailscale Serve failed (exit code {serve_res.returncode})."
            self._set_system_error(generation, msg)
            return self.status()

        should_teardown = False
        with self._lock:
            if self._generation != generation or not self._enabled:
                should_teardown = True
            else:
                self._state = "connected"
                self._tailnet_url = origin
                self._tailnet_host = fqdn
                self._auth_url = None
                self._error = None

        if should_teardown:
            self._teardown_system_serve(tailscale_bin)
        return self.status()

    def disable(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            was_system = self._active_transport == "system"
            system_bin = self._system_bin
            self._proc = None
            self._active_transport = "none"
            self._system_bin = None
            self._enabled = False
            self._state = "disabled"
            self._tailnet_url = None
            self._tailnet_host = None
            self._auth_url = None
            self._error = None
            self._generation += 1
            pending = list(self._pending_pair_keys)
            self._pending_pair_keys.clear()

        store = get_state_store()
        for key in pending:
            store.delete(key)
        if proc is not None:
            _terminate_process(proc)
        if was_system:
            ts_bin = system_bin or self.find_system_tailscale()
            if ts_bin is not None:
                self._teardown_system_serve(ts_bin)
        return self.status()

    def _read_events(self, proc: subprocess.Popen[str], generation: int) -> None:
        stdout = proc.stdout
        if stdout is not None:
            try:
                for line in stdout:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        payload = json.loads(raw)
                    except json.JSONDecodeError:
                        log.debug("tailnet_non_json_output", line=raw[:200])
                        continue
                    if isinstance(payload, dict):
                        self._handle_event(payload, generation)
            except (OSError, ValueError):
                pass

        rc = proc.wait()
        stderr_msg = ""
        if proc.stderr is not None:
            try:
                stderr_msg = (proc.stderr.read() or "").strip()
            except (OSError, ValueError):
                stderr_msg = ""

        with self._lock:
            if self._generation != generation or not self._enabled:
                return
            self._proc = None
            self._tailnet_url = None
            self._tailnet_host = None
            self._auth_url = None
            if self._state != "error":
                self._state = "error"
                self._error = stderr_msg[:240] if stderr_msg else f"cios-tailnet exited with code {rc}"

    def _handle_event(self, payload: dict[str, Any], generation: int) -> None:
        event = str(payload.get("event") or "").strip().lower()
        with self._lock:
            if self._generation != generation or not self._enabled:
                return
            if event == "needs_auth":
                auth_url = _parse_auth_url(str(payload.get("authUrl") or ""))
                if auth_url:
                    self._state = "needs_auth"
                    self._auth_url = auth_url
                    self._tailnet_url = None
                    self._tailnet_host = None
                    self._error = None
            elif event == "connected":
                parsed = _parse_tailnet_url(str(payload.get("tailnetUrl") or ""))
                if parsed is not None:
                    origin, fqdn = parsed
                    self._state = "connected"
                    self._tailnet_url = origin
                    self._tailnet_host = fqdn
                    self._auth_url = None
                    self._error = None
                else:
                    self._state = "error"
                    self._tailnet_url = None
                    self._tailnet_host = None
                    self._error = "cios-tailnet reported an invalid tailnetUrl"
            elif event == "error":
                message = str(payload.get("message") or "Tailnet error").strip()
                self._state = "error"
                self._tailnet_url = None
                self._tailnet_host = None
                self._auth_url = None
                self._error = message[:240]


_TAILNET_MANAGER: TailnetManager | None = None
_MANAGER_LOCK = threading.Lock()


def get_tailnet_manager() -> TailnetManager:
    """Process-wide :class:`TailnetManager` singleton."""
    global _TAILNET_MANAGER
    if _TAILNET_MANAGER is None:
        with _MANAGER_LOCK:
            if _TAILNET_MANAGER is None:
                _TAILNET_MANAGER = TailnetManager()
    return _TAILNET_MANAGER


def reset_tailnet_manager() -> None:
    """Test-only reset: stops any active child process and resets state."""
    global _TAILNET_MANAGER
    with _MANAGER_LOCK:
        mgr = _TAILNET_MANAGER
        _TAILNET_MANAGER = None
    if mgr is not None:
        mgr.disable()
