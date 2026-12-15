"""SSRF-safe live AI provider model discovery & connectivity probe.

Synchronous ``httpx.Client`` port of V2 ``core/llm/probe.py`` with 2 MiB
response cap, IPv4/IPv6 SSRF network guards, StateStore 300s model cache,
and strict secret redaction via ``core.redaction.scrubbing_secret``.
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

from .. import provider_catalog as _provider_catalog
from ..redaction import redact_text, scrubbing_secret

logger = logging.getLogger(__name__)

MAX_PROBE_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB
MODEL_CACHE_TTL_SECONDS = 300.0

VERTEX_EXPRESS_BASE_URL = "https://aiplatform.googleapis.com/v1/publishers/google"
_VERTEX_NON_CHAT_TOKENS = (
    "embedding", "vision", "audio", "tts", "image", "imagen",
    "veo", "robotics", "computer-use", "live", "native", "transcribe", "aqa",
)
_VERTEX_BASELINE_CANDIDATES: tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3-pro-preview",
    "gemini-3.1-pro-preview",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
)
_VERTEX_PROJECT_LOC_RE = re.compile(
    r"projects/([A-Za-z0-9_.-]+)/locations/([A-Za-z0-9_-]+)/publishers/google/models"
)


def is_vertex_api_key(api_key: str | None) -> bool:
    """Return True for Google Vertex AI Express Mode API keys (``AQ.*``)."""
    return bool(api_key and api_key.strip().startswith("AQ."))


def is_gemini_api_blocked_error(status_code: int | None, text: str | None) -> bool:
    """Return True when Google blocks AI Studio (``generativelanguage.googleapis.com``) for a Vertex-restricted key."""
    body = str(text or "")
    if status_code is not None and status_code != 403:
        return False
    return "generativelanguage.googleapis.com" in body and ("403" in body or status_code == 403)


def extract_vertex_global_base(text: str | None) -> str | None:
    """If Vertex returned a regional 404 (e.g. ``locations/asia-southeast1``), return the ``locations/global`` base URL."""
    match = _VERTEX_PROJECT_LOC_RE.search(str(text or ""))
    if not match:
        return None
    project_id, location = match.group(1), match.group(2)
    if location.lower() == "global":
        return None
    return f"https://aiplatform.googleapis.com/v1/projects/{project_id}/locations/global/publishers/google"


def _candidate_vertex_gemini_models() -> list[str]:
    """Collect candidate chat Gemini model IDs from LiteLLM's registry + baseline aliases."""
    candidates: set[str] = set(_VERTEX_BASELINE_CANDIDATES)
    try:
        import litellm  # type: ignore[import-untyped]

        for raw_key in getattr(litellm, "model_cost", {}) or {}:
            model_id = str(raw_key).rsplit("/", 1)[-1].strip()
            if not model_id.startswith("gemini-"):
                continue
            low = model_id.lower()
            if any(tok in low for tok in _VERTEX_NON_CHAT_TOKENS):
                continue
            candidates.add(model_id)
    except Exception as exc:  # noqa: BLE001 — fall back to baseline candidates
        logger.debug("vertex_candidate_registry_unavailable err=%s", type(exc).__name__)
    return sorted(candidates)


def _discover_eligible_vertex_models(api_key: str | None, headers: dict[str, str]) -> list[str]:
    """Probe Vertex AI Express Mode with free ``:countTokens`` to return ONLY models eligible for ``api_key``."""
    if not api_key:
        return []
    candidates = _candidate_vertex_gemini_models()
    req_headers = {**headers, "x-goog-api-key": api_key, "Content-Type": "application/json"}
    payload = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}

    def _probe_base(base_url: str, client: httpx.Client) -> tuple[list[str], str | None]:
        found_global: list[str] = []

        def _check(model_id: str) -> str | None:
            try:
                resp = client.post(
                    f"{base_url}/models/{model_id}:countTokens",
                    headers=req_headers,
                    json=payload,
                )
                if resp.status_code == 200:
                    return model_id
                if resp.status_code == 404 and not found_global:
                    g = extract_vertex_global_base(resp.text)
                    if g:
                        found_global.append(g)
            except Exception:  # noqa: BLE001
                return None
            return None

        with ThreadPoolExecutor(max_workers=12) as pool:
            eligible = [m for m in pool.map(_check, candidates) if m]
        return sorted(set(eligible)), (found_global[0] if found_global else None)

    try:
        with httpx.Client(timeout=5.0, follow_redirects=False) as client:
            eligible, global_base = _probe_base(VERTEX_EXPRESS_BASE_URL, client)
            if not eligible and global_base:
                eligible, _ = _probe_base(global_base, client)
            return eligible
    except Exception:  # noqa: BLE001
        return []

_BLOCKED_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::ffff:0:0/96"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)

_LOOPBACK_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)


@dataclass(frozen=True)
class ProbeProviderSpec:
    id: str
    name: str
    transport: str  # "openai_compatible" | "anthropic" | "gemini" | "ollama"
    default_base_url: str
    default_model: str = ""
    is_local: bool = False
    allow_local: bool = False
    models_path: str = "/models"
    headers: dict[str, str] = field(default_factory=dict)


_DEFAULT_SPECS: dict[str, ProbeProviderSpec] = {
    "openai": ProbeProviderSpec(
        id="openai",
        name="OpenAI",
        transport="openai_compatible",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
    ),
    "anthropic": ProbeProviderSpec(
        id="anthropic",
        name="Anthropic",
        transport="anthropic",
        default_base_url="https://api.anthropic.com/v1",
        default_model="claude-3-5-sonnet-latest",
    ),
    "google-gemini": ProbeProviderSpec(
        id="google-gemini",
        name="Google Gemini",
        transport="gemini",
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
        default_model="gemini-2.0-flash",
    ),
    "meta": ProbeProviderSpec(
        id="meta",
        name="Meta",
        transport="openai_compatible",
        default_base_url="https://api.llama.com/compat/v1",
        default_model="Llama-3.3-70B-Instruct",
    ),
    "mistral": ProbeProviderSpec(
        id="mistral",
        name="Mistral",
        transport="openai_compatible",
        default_base_url="https://api.mistral.ai/v1",
        default_model="mistral-small-latest",
    ),
    "cohere": ProbeProviderSpec(
        id="cohere",
        name="Cohere",
        transport="openai_compatible",
        default_base_url="https://api.cohere.ai/compatibility/v1",
        default_model="command-r-plus",
    ),
    "xai": ProbeProviderSpec(
        id="xai",
        name="xAI",
        transport="openai_compatible",
        default_base_url="https://api.x.ai/v1",
        default_model="grok-2-latest",
    ),
    "deepseek": ProbeProviderSpec(
        id="deepseek",
        name="DeepSeek",
        transport="openai_compatible",
        default_base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
    ),
    "openai-compatible": ProbeProviderSpec(
        id="openai-compatible",
        name="OpenAI-compatible (custom)",
        transport="openai_compatible",
        default_base_url="",
        default_model="",
        allow_local=True,
    ),
    "ollama": ProbeProviderSpec(
        id="ollama",
        name="Ollama",
        transport="ollama",
        default_base_url="http://localhost:11434",
        default_model="llama3.1",
        is_local=True,
        allow_local=True,
        models_path="/api/tags",
    ),
    "lm-studio": ProbeProviderSpec(
        id="lm-studio",
        name="LM Studio",
        transport="openai_compatible",
        default_base_url="http://localhost:1234/v1",
        default_model="local-model",
        is_local=True,
        allow_local=True,
    ),
    "together": ProbeProviderSpec(
        id="together",
        name="Together",
        transport="openai_compatible",
        default_base_url="https://api.together.xyz/v1",
        default_model="meta-llama/Llama-3.3-70B-Instruct-Turbo",
    ),
    "groq": ProbeProviderSpec(
        id="groq",
        name="Groq",
        transport="openai_compatible",
        default_base_url="https://api.groq.com/openai/v1",
        default_model="llama-3.3-70b-versatile",
    ),
    "openrouter": ProbeProviderSpec(
        id="openrouter",
        name="OpenRouter",
        transport="openai_compatible",
        default_base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-4o-mini",
        headers={"HTTP-Referer": "http://localhost:8000", "X-Title": "Career Intelligence OS"},
    ),
}


def get_probe_spec(provider_id: str) -> ProbeProviderSpec | None:
    """Resolve provider spec safely from ``core.provider_catalog`` or ``_DEFAULT_SPECS``."""
    pid = (provider_id or "").strip().lower()
    if not pid:
        return None
    fallback = _DEFAULT_SPECS.get(pid)
    catalog_getter = getattr(_provider_catalog, "get_provider_spec", None)
    if callable(catalog_getter):
        ext = catalog_getter(pid)
        if ext is not None:
            return ProbeProviderSpec(
                id=str(getattr(ext, "id", pid)),
                name=str(getattr(ext, "name", fallback.name if fallback else pid)),
                transport=str(
                    getattr(ext, "transport", fallback.transport if fallback else "openai_compatible")
                ),
                default_base_url=str(
                    getattr(ext, "default_base_url", fallback.default_base_url if fallback else "")
                ),
                default_model=str(
                    getattr(ext, "default_model", fallback.default_model if fallback else "")
                ),
                is_local=bool(getattr(ext, "is_local", fallback.is_local if fallback else False)),
                allow_local=bool(
                    getattr(ext, "allow_local", fallback.allow_local if fallback else False)
                ),
                models_path=str(
                    getattr(ext, "models_path", fallback.models_path if fallback else "/models")
                ),
                headers=dict(
                    getattr(ext, "headers", fallback.headers if fallback else {}) or {}
                ),
            )
    return fallback


_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localdomain", ".localhost")


def _ip_safety_error(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, ip_str: str, *, allow_local: bool) -> str | None:
    if any(ip_obj in net for net in _LOOPBACK_NETWORKS):
        if not allow_local:
            return f"Targeting loopback addresses ({ip_str}) is prohibited unless allow_local is set."
        return None
    for net in _BLOCKED_NETWORKS:
        if ip_obj in net:
            return f"Targeting private/link-local network ({ip_str} in {net}) is prohibited (SSRF guard)."
    if (
        ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return f"Targeting non-public IP address ({ip_str}) is prohibited (SSRF guard)."
    return None


def validate_url_safety(
    url: str,
    *,
    allow_local: bool = False,
    require_dns: bool = True,
) -> tuple[bool, str]:
    """Validate that ``url`` does not target private, link-local, or blocked networks."""
    if not isinstance(url, str) or not url.strip():
        return False, "URL is empty."
    cleaned = url.strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        return False, "URL contains invalid control characters."
    try:
        parsed = urlparse(cleaned)
        raw_port = parsed.port
    except Exception as exc:  # noqa: BLE001 — malformed URL or invalid port rejected cleanly
        return False, f"Invalid URL structure: {exc}"

    if parsed.scheme not in ("http", "https"):
        return False, f"Unsupported scheme '{parsed.scheme}'. Only http and https are permitted."

    if raw_port is not None and not (1 <= raw_port <= 65535):
        return False, f"Invalid port {raw_port}: must be between 1 and 65535."
    port = raw_port if raw_port is not None else (443 if parsed.scheme == "https" else 80)

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False, "URL missing host component."

    if not allow_local and (host == "localhost" or host == "metadata.google.internal" or host.endswith(_BLOCKED_HOST_SUFFIXES)):
        return False, f"Targeting internal hostname '{host}' is prohibited (SSRF guard)."

    try:
        literal_ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        err = _ip_safety_error(literal_ip, str(literal_ip), allow_local=allow_local)
        return (False, err) if err else (True, "")

    try:
        addr_info = socket.getaddrinfo(host, port)
    except socket.gaierror as exc:
        if not require_dns:
            return True, ""
        return False, f"Could not resolve host '{host}': {exc}"

    if not addr_info:
        if not require_dns:
            return True, ""
        return False, f"No IP addresses resolved for host '{host}'"

    for entry in addr_info:
        ip_str = str(entry[4][0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            return False, f"Invalid IP address format: {ip_str}"

        err = _ip_safety_error(ip_obj, ip_str, allow_local=allow_local)
        if err:
            return False, err

    return True, ""


def _sanitize_error(err: str, api_key: str | None) -> str:
    clean = redact_text(err or "")
    if api_key:
        clean = clean.replace(api_key, "[REDACTED:secret]")
    return clean[:200]


def _check_response_size(resp: httpx.Response) -> str | None:
    cl = resp.headers.get("content-length")
    if cl:
        try:
            if int(cl) > MAX_PROBE_RESPONSE_BYTES:
                return f"Response exceeded {MAX_PROBE_RESPONSE_BYTES} byte cap"
        except ValueError:
            pass
    if len(resp.content) > MAX_PROBE_RESPONSE_BYTES:
        return f"Response exceeded {MAX_PROBE_RESPONSE_BYTES} byte cap"
    return None


def _parse_models_payload(spec: ProbeProviderSpec, payload: Any) -> list[str]:
    models: list[str] = []
    if not isinstance(payload, dict):
        return models
    if spec.transport == "gemini":
        for item in payload.get("models") or []:
            if not isinstance(item, dict):
                continue
            methods = item.get("supportedGenerationMethods")
            if isinstance(methods, list) and "generateContent" not in methods:
                continue
            name = str(item.get("name") or "").removeprefix("models/")
            if name and not any(tok in name.lower() for tok in _VERTEX_NON_CHAT_TOKENS):
                models.append(name)
    elif spec.transport == "ollama":
        for item in payload.get("models") or []:
            if isinstance(item, dict) and item.get("name"):
                models.append(str(item["name"]))
    else:
        for item in payload.get("data") or []:
            if isinstance(item, dict) and item.get("id"):
                models.append(str(item["id"]))
    return sorted(set(models))


def _cache_key(user_id: str | None, provider_id: str, target_url: str) -> str:
    url_hash = hashlib.sha256(target_url.encode("utf-8")).hexdigest()[:16]
    return f"llm:models:{user_id or 'anon'}:{provider_id}:{url_hash}"


def fetch_provider_models(
    provider_id: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    allow_local: bool = False,
    refresh: bool = False,
    state_store: Any = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Discover live models for ``provider_id`` using an SSRF-safe sync HTTP client."""
    spec = get_probe_spec(provider_id)
    if spec is None:
        raise ValueError(f"Unknown provider '{provider_id}'")

    target_url = (base_url or spec.default_base_url).strip().rstrip("/")
    if not target_url:
        return {
            "providerId": spec.id,
            "models": [spec.default_model] if spec.default_model else [],
            "cached": False,
            "source": "catalog",
            "error": None,
        }

    effective_allow_local = allow_local or spec.allow_local
    safe, err = validate_url_safety(target_url, allow_local=effective_allow_local)
    if not safe:
        logger.warning(
            "SSRF check blocked probe for %s (%s): %s",
            spec.id,
            redact_text(target_url),
            redact_text(err),
        )
        raise ValueError(f"SSRF violation: {err}")

    c_key = _cache_key(user_id, spec.id, target_url)
    if not refresh and state_store is not None:
        cached = state_store.get(c_key)
        if isinstance(cached, list):
            return {
                "providerId": spec.id,
                "models": list(cached),
                "cached": True,
                "source": "cache",
                "error": None,
            }

    if not api_key and not spec.is_local and spec.id != "openrouter":
        return {
            "providerId": spec.id,
            "models": [spec.default_model] if spec.default_model else [],
            "cached": False,
            "source": "catalog",
            "error": None,
        }

    if spec.transport == "gemini" and (
        is_vertex_api_key(api_key) or "aiplatform.googleapis.com" in target_url
    ):
        with scrubbing_secret(api_key):
            live_vertex = _discover_eligible_vertex_models(api_key, dict(spec.headers))
        if live_vertex:
            if state_store is not None:
                state_store.set(c_key, live_vertex, ttl_seconds=MODEL_CACHE_TTL_SECONDS)
            return {
                "providerId": spec.id,
                "models": live_vertex,
                "cached": False,
                "source": "live",
                "error": None,
            }
        return {
            "providerId": spec.id,
            "models": [],
            "cached": False,
            "source": "error",
            "error": "No eligible Vertex AI models were found for this API key.",
        }

    headers = dict(spec.headers)
    if spec.transport == "anthropic":
        if api_key:
            headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    elif spec.transport == "gemini":
        if api_key:
            headers["x-goog-api-key"] = api_key
    elif spec.transport != "ollama" and api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    endpoint = f"{target_url}{spec.models_path}"
    with scrubbing_secret(api_key):
        try:
            with httpx.Client(timeout=10.0, follow_redirects=False) as client:
                resp = client.get(endpoint, headers=headers)
            size_err = _check_response_size(resp)
            if size_err:
                return {
                    "providerId": spec.id,
                    "models": [],
                    "cached": False,
                    "source": "error",
                    "error": size_err,
                }
            if (
                spec.transport == "gemini"
                and not base_url
                and is_gemini_api_blocked_error(resp.status_code, resp.text)
            ):
                live_vertex = _discover_eligible_vertex_models(api_key, dict(spec.headers))
                if live_vertex:
                    if state_store is not None:
                        state_store.set(c_key, live_vertex, ttl_seconds=MODEL_CACHE_TTL_SECONDS)
                    return {
                        "providerId": spec.id,
                        "models": live_vertex,
                        "cached": False,
                        "source": "live",
                        "error": None,
                    }
                return {
                    "providerId": spec.id,
                    "models": [],
                    "cached": False,
                    "source": "error",
                    "error": "No eligible Vertex AI models were found for this API key.",
                }
            if resp.status_code != 200:
                return {
                    "providerId": spec.id,
                    "models": [],
                    "cached": False,
                    "source": "error",
                    "error": _sanitize_error(f"HTTP {resp.status_code}: {resp.text[:150]}", api_key),
                }
            models = _parse_models_payload(spec, resp.json())
            if state_store is not None:
                state_store.set(c_key, models, ttl_seconds=MODEL_CACHE_TTL_SECONDS)
            return {
                "providerId": spec.id,
                "models": models,
                "cached": False,
                "source": "live",
                "error": None,
            }
        except Exception as exc:  # noqa: BLE001 — upstream errors returned sanitized
            return {
                "providerId": spec.id,
                "models": [],
                "cached": False,
                "source": "error",
                "error": _sanitize_error(f"{type(exc).__name__}: {exc}", api_key),
            }


def test_provider_connection(
    provider_id: str,
    *,
    model_id: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    allow_local: bool = False,
) -> dict[str, Any]:
    """Send a minimal 1-token SSRF-safe connectivity probe to ``provider_id``."""
    spec = get_probe_spec(provider_id)
    if spec is None:
        raise ValueError(f"Unknown provider '{provider_id}'")

    target_url = (base_url or spec.default_base_url).strip().rstrip("/")
    used_model = (model_id or spec.default_model or "").strip() or None
    if not target_url:
        return {
            "providerId": spec.id,
            "connected": False,
            "model": used_model,
            "latencyMs": 0,
            "error": "No base URL configured for provider",
        }

    effective_allow_local = allow_local or spec.allow_local
    safe, err = validate_url_safety(target_url, allow_local=effective_allow_local)
    if not safe:
        raise ValueError(f"SSRF violation: {err}")

    if not api_key and not spec.is_local:
        return {
            "providerId": spec.id,
            "connected": False,
            "model": used_model,
            "latencyMs": 0,
            "error": "API key required",
        }

    headers = dict(spec.headers)
    start = time.monotonic()

    with scrubbing_secret(api_key):
        try:
            with httpx.Client(timeout=12.0, follow_redirects=False) as client:
                if spec.transport == "anthropic":
                    headers.update({
                        "x-api-key": api_key or "",
                        "anthropic-version": "2023-06-01",
                        "Content-Type": "application/json",
                    })
                    resp = client.post(
                        f"{target_url}/messages",
                        headers=headers,
                        json={
                            "model": used_model or spec.default_model,
                            "messages": [{"role": "user", "content": "hi"}],
                            "max_tokens": 1,
                        },
                    )
                elif spec.transport == "gemini":
                    headers.update({
                        "x-goog-api-key": api_key or "",
                        "Content-Type": "application/json",
                    })
                    target_model = used_model or spec.default_model
                    gemini_base = (
                        VERTEX_EXPRESS_BASE_URL
                        if not base_url and is_vertex_api_key(api_key)
                        else target_url
                    )
                    gemini_payload = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}
                    resp = client.post(
                        f"{gemini_base}/models/{target_model}:generateContent",
                        headers=headers,
                        json=gemini_payload,
                    )
                    if (
                        not base_url
                        and gemini_base != VERTEX_EXPRESS_BASE_URL
                        and is_gemini_api_blocked_error(resp.status_code, resp.text)
                    ):
                        gemini_base = VERTEX_EXPRESS_BASE_URL
                        resp = client.post(
                            f"{gemini_base}/models/{target_model}:generateContent",
                            headers=headers,
                            json=gemini_payload,
                        )
                    if not base_url and resp.status_code == 404:
                        global_base = extract_vertex_global_base(resp.text)
                        if global_base:
                            resp = client.post(
                                f"{global_base}/models/{target_model}:generateContent",
                                headers=headers,
                                json=gemini_payload,
                            )
                elif spec.transport == "ollama":
                    if used_model:
                        resp = client.post(
                            f"{target_url}/api/chat",
                            json={
                                "model": used_model,
                                "messages": [{"role": "user", "content": "hi"}],
                                "stream": False,
                            },
                        )
                    else:
                        resp = client.get(f"{target_url}/api/tags")
                else:
                    if api_key:
                        headers["Authorization"] = f"Bearer {api_key}"
                    headers["Content-Type"] = "application/json"
                    resp = client.post(
                        f"{target_url}/chat/completions",
                        headers=headers,
                        json={
                            "model": used_model or spec.default_model,
                            "messages": [{"role": "user", "content": "hi"}],
                            "max_tokens": 1,
                        },
                    )
            latency_ms = round((time.monotonic() - start) * 1000)
            size_err = _check_response_size(resp)
            if size_err:
                return {
                    "providerId": spec.id,
                    "connected": False,
                    "model": used_model,
                    "latencyMs": latency_ms,
                    "error": size_err,
                }
            if resp.status_code in (200, 201):
                return {
                    "providerId": spec.id,
                    "connected": True,
                    "model": used_model,
                    "latencyMs": latency_ms,
                    "error": None,
                }
            return {
                "providerId": spec.id,
                "connected": False,
                "model": used_model,
                "latencyMs": latency_ms,
                "error": _sanitize_error(f"HTTP {resp.status_code}: {resp.text[:150]}", api_key),
            }
        except Exception as exc:  # noqa: BLE001 — upstream failure returned sanitized
            latency_ms = round((time.monotonic() - start) * 1000)
            return {
                "providerId": spec.id,
                "connected": False,
                "model": used_model,
                "latencyMs": latency_ms,
                "error": _sanitize_error(f"{type(exc).__name__}: {exc}", api_key),
            }
