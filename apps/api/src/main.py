"""CIOS FastAPI app (Track B). Binds 127.0.0.1 locally, CORS allowlist,
rate limiting (60/min default), structured JSON logging, OpenTelemetry,
error taxonomy matching openapi.yaml."""
from __future__ import annotations

import importlib
import os
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from urllib.parse import urlparse

import structlog
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .core.config import settings
from .core.database import SessionLocal, init_db
from .core.observability import setup_observability
from .core.paths import repo_root
from .core.plugins import get_registry
from .core.redaction import redact_text
from .core.security_headers import security_headers_middleware
from .core.state_store import get_state_store
from .core.tailnet import get_tailnet_manager
from .routers import (
    admin,
    auth,
    calendar,
    data,
    email,
    mcp,
    mcp_server,
    metrics,
    mobile_access,
    profiles,
    search_status,
    system_health,
)

structlog.configure(processors=[structlog.processors.TimeStamper(fmt="iso", utc=True),
                                structlog.processors.JSONRenderer()])
log = structlog.get_logger("cios-api")

REFRESH_INTERVAL_HOURS = 6
SEARCH_DISCOVER_LEASE_NAME = "scheduler:search_discover:lease"
SEARCH_DISCOVER_LEASE_TTL_SECONDS = 300.0
_search_scheduler_thread: threading.Thread | None = None
_search_scheduler_stop = threading.Event()


def run_scheduled_search_discovery(
    *,
    state_store=None,
    owner_id: str | None = None,
    lease_ttl_seconds: float = SEARCH_DISCOVER_LEASE_TTL_SECONDS,
    discover_fn=None,
) -> dict:
    """Run one leader-leased job-search discovery pass."""
    store = state_store if state_store is not None else get_state_store()
    lease_owner = owner_id or (
        f"search-scheduler:{os.getpid()}:{threading.get_ident()}:{uuid.uuid4().hex[:8]}"
    )
    if not store.acquire_lease(SEARCH_DISCOVER_LEASE_NAME, lease_owner, lease_ttl_seconds):
        log.info("search_discovery_skipped", reason="lease_held")
        return {"skipped": True, "reason": "lease_held"}
    try:
        if discover_fn is not None:
            return {"skipped": False, "result": discover_fn()}
        try:
            ingest = importlib.import_module("cios_search.ingest")
        except ImportError:
            search_dir = repo_root() / "services" / "search"
            if (search_dir / "cios_search").is_dir() and str(search_dir) not in sys.path:
                sys.path.insert(0, str(search_dir))
            ingest = importlib.import_module("cios_search.ingest")
        from .models.models import Job

        with SessionLocal() as db:
            summary = ingest.run_discover_for_api(db, Job, state_store=store)
        return {"skipped": False, "result": summary}
    finally:
        release = getattr(store, "release_lease", None)
        if callable(release):
            release(SEARCH_DISCOVER_LEASE_NAME, lease_owner)


def _search_scheduler_loop(interval_seconds: float) -> None:
    while not _search_scheduler_stop.wait(timeout=interval_seconds):
        try:
            run_scheduled_search_discovery()
        except Exception as exc:  # noqa: BLE001 — keep scheduler thread alive across transient errors
            log.warning("search_scheduler_error", error=str(exc))


def start_search_scheduler(interval_hours: float = REFRESH_INTERVAL_HOURS) -> threading.Thread | None:
    """Start optional 6h leader-leased search discovery thread (default OFF).

    Set ``CIOS_SEARCH_SCHEDULER_ENABLED=1`` to enable background discovery.
    """
    global _search_scheduler_thread
    if os.environ.get("CIOS_SEARCH_SCHEDULER_ENABLED", "0").strip().lower() not in {"1", "true", "yes"}:
        return None
    if _search_scheduler_thread is not None and _search_scheduler_thread.is_alive():
        return _search_scheduler_thread
    interval_seconds = max(1.0, float(interval_hours) * 3600.0)
    _search_scheduler_stop.clear()
    _search_scheduler_thread = threading.Thread(
        target=_search_scheduler_loop,
        args=(interval_seconds,),
        name="cios-search-discover",
        daemon=True,
    )
    _search_scheduler_thread.start()
    log.info("search_scheduler_started", interval_hours=interval_hours)
    return _search_scheduler_thread


def stop_search_scheduler() -> None:
    global _search_scheduler_thread
    _search_scheduler_stop.set()
    thread, _search_scheduler_thread = _search_scheduler_thread, None
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=5)


def is_search_scheduler_running() -> bool:
    return _search_scheduler_thread is not None and _search_scheduler_thread.is_alive()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    startup()
    try:
        start_search_scheduler()
    except (ImportError, OSError, RuntimeError) as exc:
        log.warning("search_scheduler_start_failed", error=str(exc))
    try:
        yield
    finally:
        shutdown()


app = FastAPI(title="CIOS API", version="1.0.0",
              description="Career Intelligence Operating System — FastAPI backend (Track B)",
              lifespan=_lifespan)

# Observability (spec §10): structured JSON logging + OTel (honours
# otel_enabled, OFF by default) + request-metrics middleware. Single call.
setup_observability(app)

class _DynamicCORSMiddleware(CORSMiddleware):
    """CORS allowlist that dynamically permits ONLY the exact active Tailnet
    HTTPS origin while Mobile Access is connected (zero wildcards)."""

    def is_allowed_origin(self, origin: str) -> bool:
        if super().is_allowed_origin(origin):
            return True
        active = get_tailnet_manager().get_active_tailnet_origin()
        return bool(active and origin == active)


app.add_middleware(_DynamicCORSMiddleware, allow_origins=settings.cors_origins,
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

# --- Rate limiting (StateStore sliding window, per client + endpoint bucket) ---
_RATE_LIMITS = [("/api/v1/jobs", 120), ("/api/v1/jobs/", 30), ("/api/v1/email/sync", 10),
                ("/auth/login", 10), ("/auth/register", 10), ("/auth/external-login", 10),
                ("/auth/external-exchange", 10), ("/api/v1/mobile-access/pair-exchange", 10),
                ("/api/v1/mobile-access/pair-token", 10), ("/api/v1/admin/retention/purge", 5),
                ("/api/v1/data/export", 10), ("/api/v1/data/delete", 5),
                ("/api/v1/admin/backup", 5)]


class _RateLimitBucketsCompat:
    """Backward-compatible proxy for callers/tests that call ``_buckets.clear()``
    or ``_buckets.pop(key, None)``; delegates directly to ``StateStore``."""

    def pop(self, key: str, default=None):
        store = get_state_store()
        store.clear_rate_limit(key if key.startswith("rl:") else f"rl:{key}")
        return default

    def clear(self) -> None:
        store = get_state_store()
        clear_all = getattr(store, "clear_all_rate_limits", None)
        if callable(clear_all):
            clear_all()


_buckets = _RateLimitBucketsCompat()


def _limit_for(path: str) -> int:
    for prefix, limit in _RATE_LIMITS:
        if path.startswith(prefix):
            return limit
    return settings.rate_limit_per_minute


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    if settings.rate_limit_enabled:
        key = f"{request.client.host if request.client else 'unknown'}:{request.url.path}"
        limit = _limit_for(request.url.path)
        if not get_state_store().check_rate_limit(f"rl:{key}", limit, 60.0):
            return JSONResponse(status_code=429, headers={"Retry-After": "60"},
                                content={"code": "RATE_LIMITED", "message": "Rate limit exceeded"})
    trace_id = request.headers.get("X-Trace-Id") or str(uuid.uuid4())
    request.state.trace_id = trace_id
    start = time.time()
    response = await call_next(request)
    response.headers["X-Trace-Id"] = trace_id
    log.info("request", method=request.method, path=request.url.path,
             status=response.status_code, duration_ms=round((time.time() - start) * 1000, 1),
             trace_id=trace_id)
    return response


# --- Security headers (CSP etc.) + CSRF origin check ---
# Registered AFTER the rate-limit middleware so it wraps even 429s.
app.middleware("http")(security_headers_middleware)


def _allowed_hosts() -> list[str]:
    """Host allowlist for TrustedHostMiddleware: loopback + testserver +
    configured CORS/redirect hostnames + optional CIOS_ALLOWED_HOSTS."""
    hosts: list[str] = ["127.0.0.1", "localhost", "[::1]", "::1", "testserver"]

    def _add_host(value: str | None) -> None:
        host = (value or "").strip()
        if not host or host in {"*", "0.0.0.0", "::"}:
            return
        hosts.append(host)
        if ":" in host and not host.startswith("["):
            hosts.append(f"[{host}]")

    _add_host(settings.host)
    for origin in settings.cors_origins:
        if origin and origin != "*":
            _add_host(urlparse(origin).hostname)
    if settings.auth_provider_redirect_uri:
        _add_host(urlparse(settings.auth_provider_redirect_uri).hostname)
    for raw in os.environ.get("CIOS_ALLOWED_HOSTS", "").split(","):
        _add_host(raw)
    return list(dict.fromkeys(hosts))


def _normalize_host_header(raw_host: str) -> str:
    value = raw_host.strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        return value[: end + 1] if end != -1 else value
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


class _DynamicTrustedHostMiddleware:
    """Rejects untrusted Host headers with 400 while dynamically admitting ONLY
    the single currently connected Tailnet FQDN (revoked immediately on disable)."""

    def __init__(self, app: ASGIApp, allowed_hosts: list[str]) -> None:
        self.app = app
        self.allowed_hosts = frozenset(h.strip().lower() for h in allowed_hosts if h and h != "*")

    def _is_host_allowed(self, raw_host: str) -> bool:
        host = _normalize_host_header(raw_host)
        if not host:
            return False
        if host in self.allowed_hosts:
            return True
        active_host = get_tailnet_manager().get_active_tailnet_host()
        return bool(active_host and host == active_host)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        raw_host = Headers(scope=scope).get("host", "")
        if self._is_host_allowed(raw_host):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = PlainTextResponse("Invalid host header", status_code=400)
        await response(scope, receive, send)


# Registered outermost so untrusted Host headers are rejected with 400
# before reaching CSRF, rate limiting, CORS, or routing.
app.add_middleware(_DynamicTrustedHostMiddleware, allowed_hosts=_allowed_hosts())


# --- Error taxonomy (openapi.yaml Error schema) ---
@app.exception_handler(StarletteHTTPException)
async def http_handler(request: Request, exc: StarletteHTTPException):
    code = {400: "BAD_REQUEST", 401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND",
            409: "CONFLICT", 422: "VALIDATION_FAILED", 429: "RATE_LIMITED"}.get(exc.status_code, "ERROR")
    detail = str(exc.detail)
    if exc.status_code == 401 and "pair token" in detail.lower():
        code = "PAIR_TOKEN_INVALID_OR_EXPIRED"
    if exc.status_code == 403 and "cap" in detail.lower():
        code = "AUTO_CAP_EXCEEDED"
    if exc.status_code == 403 and "master resume has not been approved" in detail.lower():
        code = "RESUME_NOT_APPROVED"
    if exc.status_code == 403 and "stopped" in detail.lower():
        code = "AUTO_STOPPED"
    if exc.status_code == 403 and "blocked by automation rule" in detail.lower():
        code = "rule_blocked"
    if exc.status_code == 409 and "already exists" in detail.lower():
        code = "DUPLICATE_APPLICATION"
    return JSONResponse(status_code=exc.status_code,
                        content={"code": code, "message": redact_text(detail)})


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"code": "VALIDATION_FAILED",
                                                  "message": "Validation failed",
                                                  # jsonable_encoder: field_validator errors
                                                  # carry the raw exception in ctx, which
                                                  # plain json.dumps cannot serialise.
                                                  "details": {"errors": jsonable_encoder(exc.errors())}})


def startup():
    init_db()
    # Plugin manifests (spec §17): load + validate at boot. A bad
    # manifest raises ManifestError and fails startup loudly — the app
    # must never serve with a half-registered plugin system.
    from .core.plugins import get_registry
    registry = get_registry()
    log.info("plugins_loaded", count=len(registry.manifests),
             plugins=sorted(registry.manifests))
    # First Event Bus subscribers (design §6.3, handoff H3): register the
    # activity plugin's handlers. Imported lazily inside startup() so
    # module import does not fail if core/subscribers.py is absent.
    from .core.subscribers import register_all_subscribers

    register_all_subscribers(registry)
    # Background Gmail sync every email_sync_interval_minutes (spec §6):
    # daemon thread, first run after one full interval. Never blocks
    # startup and never syncs without a vault OAuth token.
    try:
        from .services.email_scheduler import start_email_sync_scheduler

        start_email_sync_scheduler()
    except (ImportError, OSError, RuntimeError) as exc:
        log.warning("gmail_sync_scheduler_start_failed", error=str(exc))
    # Daily digest (07:00 user-local, else 07:00 UTC): in-app delivery
    # always; email only when Gmail can actually send (see digest.py).
    try:
        from .plugins.jobs.services.digest import start_digest_scheduler

        start_digest_scheduler()
    except (ImportError, OSError, RuntimeError) as exc:
        log.warning("digest_scheduler_start_failed", error=str(exc))
    # Channels Telegram long-poller (Phase 4.3): leader-leased daemon
    # thread; dynamic import keeps main.py free of static plugin edges.
    try:
        importlib.import_module(".plugins.channels.services.dispatcher", __package__).start_channels_poller()
    except (ImportError, OSError, RuntimeError) as exc:
        log.warning("channels_poller_start_failed", error=str(exc))
    # Automated artifact retention sweep (Phase 11.1): leader-leased daemon
    # thread, waits one full interval before first run.
    try:
        from .core.retention import start_retention_scheduler

        start_retention_scheduler()
    except (ImportError, OSError, RuntimeError) as exc:
        log.warning("retention_scheduler_start_failed", error=str(exc))
    # OpenTelemetry is handled by setup_observability(app) above
    # (honours otel_enabled, OFF by default); the old bare inline
    # TracerProvider block was removed when the module landed.
    log.info("cios_api_started", environment=settings.environment, host=settings.host)


def shutdown():
    try:
        get_tailnet_manager().disable()
    except (OSError, RuntimeError) as exc:
        log.warning("tailnet_stop_failed", error=str(exc))
    try:
        stop_search_scheduler()
    except (OSError, RuntimeError) as exc:
        log.warning("search_scheduler_stop_failed", error=str(exc))
    try:
        from .core.retention import stop_retention_scheduler

        stop_retention_scheduler()
    except (ImportError, OSError, RuntimeError) as exc:
        log.warning("retention_scheduler_stop_failed", error=str(exc))
    try:
        importlib.import_module(".plugins.channels.services.dispatcher", __package__).stop_channels_poller()
    except (ImportError, OSError, RuntimeError) as exc:
        log.warning("channels_poller_stop_failed", error=str(exc))


@app.get("/health")
def health():
    return {"status": "ok", "service": "cios-api", "version": "1.0.0",
            "timestamp": datetime.now(UTC).isoformat()}


@app.get("/health/live")
def health_live():
    """Liveness: the process is up. Deliberately zero DB I/O, so a
    database outage never gets a healthy process restarted."""
    return {"status": "alive", "service": "cios-api", "version": "1.0.0"}


@app.get("/health/ready")
def health_ready():
    """Readiness: DB answers ``SELECT 1`` and the plugin registry is
    loaded. 503 when degraded so a load balancer stops routing here."""
    checks: dict[str, str] = {}
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except (SQLAlchemyError, RuntimeError) as exc:  # any DB failure = not ready
        log.warning("readiness_db_probe_failed", error=str(exc))
        checks["database"] = "error"
    try:
        checks["plugins"] = "ok" if get_registry().manifests else "empty"
    except (ImportError, KeyError, TypeError, ValueError) as exc:  # bad manifest = not ready
        log.warning("readiness_plugin_probe_failed", error=str(exc))
        checks["plugins"] = "error"
    ready = all(v == "ok" for v in checks.values())
    return JSONResponse(status_code=200 if ready else 503,
                        content={"status": "ready" if ready else "degraded",
                                 "service": "cios-api", "version": "1.0.0",
                                 "checks": checks})


@app.get("/api/v1/health")
def health_v1():
    return health()


# Core routers: explicit, always mounted (auth is core, ADR-006).
CORE_ROUTERS = (auth.router, admin.router, data.router, email.router,
                calendar.router, mcp.router, mcp_server.router, metrics.router, mobile_access.router,
                profiles.router, search_status.router, system_health.router)
for _router in CORE_ROUTERS:
    app.include_router(_router)

# Plugin routers: mounted from the registry (spec §17). One router per
# manifest, module path derived from the plugin id by convention:
# src.plugins.<id>.router:router. Mounting is process-wide; the per-user
# enabled flag is enforced per route by each plugin router's
# Depends(require_plugin_enabled("<id>")) dependency, which answers 403
# for a disabled plugin (see test_plugin_enforcement.py).
# get_registry() is called here at import time (it already loads +
# validates) so a bad manifest still fails boot loudly, before the app
# can serve; startup() calls it again for the log line.
_registry = get_registry()
for _manifest in _registry.all():
    _module = importlib.import_module(f".plugins.{_manifest.id}.router", __package__)
    app.include_router(_module.router)


# --- Serve the built frontend same-origin (Track B) ---
# API routers are registered ABOVE, so /api/*, /auth/*, /health, /docs
# and /openapi.json always win. Only paths no API route matched fall
# through to this SPA catch-all, which serves the built file when one
# exists (e.g. /assets/…, /icons/…) and index.html otherwise. The
# catch-all explicitly 404s API-looking paths so a mistyped API call
# never silently returns HTML. When no frontend has been built (plain
# `uvicorn` in dev, where Vite serves the frontend), nothing is mounted.
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

_FRONTEND_DIR = repo_root() / "apps" / "web" / "dist"
if _FRONTEND_DIR.is_dir():
    _assets_dir = _FRONTEND_DIR / "assets"
    if _assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=_assets_dir), name="frontend-assets")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        if full_path.startswith(("api/", "auth/", "health", "docs", "openapi.json", "redoc", "mcp")):
            raise StarletteHTTPException(status_code=404, detail="Not found")
        candidate = _FRONTEND_DIR / full_path
        if candidate.is_file() and _FRONTEND_DIR in candidate.resolve().parents:
            return FileResponse(candidate)
        return FileResponse(_FRONTEND_DIR / "index.html")
