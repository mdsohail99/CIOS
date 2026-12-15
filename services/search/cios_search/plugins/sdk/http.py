"""Shared HTTP client factory for the job search service (``cios_search``).

Why this exists: in the sandbox, httpx's environment-proxy parsing
chokes on the NO_PROXY list (``[::1]`` entries raise InvalidURL), direct
connections are blocked at the egress (SSL wrong-version), and the
egress proxy presents a chain signed by the sandbox CA bundle. The
working combination is: explicit proxy + trust_env=False + verify set
to the sandbox CA bundle (SSL_CERT_FILE when present).

Outside the sandbox (plain host, no proxy env vars) this degrades to
a normal client: proxy=None, verify=True. Tests using MockTransport
are unaffected.
"""
from __future__ import annotations

import os

import httpx

USER_AGENT = "CIOSBot/1.0"


def make_client(headers: dict | None = None, timeout: float = 30,
                **kwargs) -> httpx.Client:
    """Build an httpx.Client that works both in the sandbox and on a
    plain host. Pass a ``transport=`` kwarg for tests.

    NOTE (httpx 0.28): passing ``proxy`` together with a custom
    ``transport`` silently IGNORES the transport and performs real HTTP
    — so when a transport is given, no proxy/verify/trust_env args are
    passed at all.
    """
    base_headers = {"User-Agent": USER_AGENT}
    if headers:
        base_headers.update(headers)
    if "transport" in kwargs and kwargs["transport"] is not None:
        return httpx.Client(headers=base_headers, timeout=timeout, **kwargs)
    proxy = (os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
             or os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY"))
    verify = os.environ.get("SSL_CERT_FILE") or True
    return httpx.Client(headers=base_headers, timeout=timeout,
                        proxy=proxy or None, trust_env=False,
                        verify=verify, **kwargs)
