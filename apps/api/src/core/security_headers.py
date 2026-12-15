"""Content-Security-Policy + security headers + strict cookie-CSRF origin check.

Why this shape: CIOS supports both header-based auth (``Authorization: Bearer``
/ loopback ``X-CIOS-Install-Token`` for Tauri/CLI) and ``HttpOnly`` /
``SameSite=Lax`` cookies (``cios_access`` / ``cios_refresh``) for browser
sessions.

- Safe methods (GET/HEAD/OPTIONS) are never blocked.
- Any state-changing ``/api/`` or ``/auth/`` request carrying an ``Origin`` or
  ``Referer`` is allowed ONLY when it matches ``127.0.0.1`` / ``localhost`` /
  ``[::1]`` over ``http``/``https``, ``tauri://localhost``, or
  ``settings.cors_origins``. Anything else gets 403 ``CSRF_ORIGIN_REJECTED``.
- Any cookie-carrying state-changing request (carries ``cios_access`` or
  ``cios_refresh``, outside public credential-submission endpoints) with empty
  ``Origin`` and empty ``Referer`` MUST carry ``Sec-Fetch-Site: same-origin``
  or gets 403 ``CSRF_ORIGIN_REJECTED`` — forged or unvalidated header auth
  never exempts a cookie-carrying mutation.
- Pure non-cookie Bearer / install-token CLI/Tauri/pytest requests without
  ``Origin``/``Referer`` remain unaffected.
- The Gmail OAuth ``state`` parameter is a separate, pre-existing CSRF
  mechanism (see routers/email.py) and is untouched by this module.
"""
from __future__ import annotations

from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse

from .config import settings
from .security import ACCESS_COOKIE, REFRESH_COOKIE
from .tailnet import get_tailnet_manager

CSP = (
    "default-src 'self'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "frame-src 'self' blob:; "
    "form-action 'self'; "
    "object-src 'self' blob:; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; "
    "connect-src 'self' http://127.0.0.1:* http://localhost:* "
    "ws://127.0.0.1:* ws://localhost:*"
)

SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(self), geolocation=()",
}

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1", "tauri.localhost"}
_COOKIE_AUTH_NAMES = (ACCESS_COOKIE, REFRESH_COOKIE)
# Credential-submission endpoints that do not authenticate via cookies;
# explicit disallowed Origins are still rejected above.
_PUBLIC_AUTH_MUTATION_PATHS = frozenset({
    "/auth/register",
    "/auth/login",
    "/auth/external-login",
    "/auth/external-exchange",
    "/api/v1/mobile-access/pair-exchange",
})


def _origin_allowed(origin: str) -> bool:
    """True when a non-empty Origin/Referer value belongs to the local app or
    the single currently connected Tailnet HTTPS origin (never wildcards)."""
    if not origin:
        return False
    if origin in settings.cors_origins:
        return True
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    if parsed.scheme == "tauri" and parsed.hostname in ("localhost", None):
        return True
    if parsed.scheme in ("http", "https") and parsed.hostname in _LOCAL_HOSTS:
        return True
    active_host = get_tailnet_manager().get_active_tailnet_host()
    return bool(
        active_host
        and parsed.scheme == "https"
        and parsed.port is None
        and (parsed.hostname or "").lower() == active_host
    )


def _has_auth_cookie(request: Request) -> bool:
    return any(bool(request.cookies.get(name)) for name in _COOKIE_AUTH_NAMES)


def csrf_origin_ok(request: Request) -> bool:
    """CSRF gate for state-changing API calls. Safe methods always pass."""
    if request.method in _SAFE_METHODS:
        return True
    path = request.url.path
    if not path.startswith(("/api/", "/auth/", "/mcp")):
        return True
    origin = (request.headers.get("origin") or request.headers.get("referer") or "").strip()
    if origin:
        return _origin_allowed(origin)
    if path not in _PUBLIC_AUTH_MUTATION_PATHS and _has_auth_cookie(request):
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        return sec_fetch_site == "same-origin"
    return True


async def security_headers_middleware(request: Request, call_next):
    """Adds security headers to every response and enforces the CSRF
    origin check on state-changing API calls. Registered in main.py
    AFTER the rate-limit middleware so it wraps even 429 responses."""
    if not csrf_origin_ok(request):
        return JSONResponse(
            status_code=403,
            content={"code": "CSRF_ORIGIN_REJECTED",
                     "message": "Cross-origin state-changing request rejected"},
            headers=dict(SECURITY_HEADERS),
        )
    response = await call_next(request)
    for key, value in SECURITY_HEADERS.items():
        response.headers[key] = value
    return response
