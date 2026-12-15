"""Security & functional tests for Core LLM Router, SSRF-safe Probe, and Cloud PII Scrubber."""
from __future__ import annotations

import ast
import logging
import socket
import sys
import types
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from _helpers import HEADERS

from src.core.llm import (
    PrivacyLockError,
    complete,
    fetch_provider_models,
    resolve_task_route,
    restore_pii,
    save_routing_config,
    scrub_messages,
    scrub_pii,
    stream_completion,
    validate_url_safety,
)
from src.core.llm import test_provider_connection as probe_connection
from src.core.llm.router import LlmRouterError, is_local_provider
from src.core.state_store import InMemoryStateStore, reset_state_store
from src.core.vault import llm_secret_name, set_secret

_USD_RATES = {"USD": 1.0, "AUD": 1.50, "EUR": 0.92, "GBP": 0.79}


def _stub_fx(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core import fx

    def _fake_fetch(url: str) -> dict[str, Any]:
        query = parse_qs(urlparse(url).query)
        base = (query.get("from") or ["USD"])[0]
        if "open.er-api.com" in url:
            base = url.rstrip("/").rsplit("/", 1)[-1]
        per_base = _USD_RATES[base]
        rates = {code: round(value / per_base, 6) for code, value in _USD_RATES.items()}
        rates[base] = 1.0
        return {"amount": 1.0, "base": base, "date": "2026-11-30", "rates": rates}

    fx.clear_cache()
    monkeypatch.setattr(fx, "_http_get_json", _fake_fetch)


@pytest.fixture(autouse=True)
def _reset_caches():
    from src.core import fx

    fx.clear_cache()
    reset_state_store()
    yield
    fx.clear_cache()
    reset_state_store()


def _enable_provider(client: Any, provider: str, **security: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"enabled": True}
    body.update(security)
    resp = client.put(f"/api/v1/providers/{provider}/security", json=body, headers=HEADERS)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _fake_litellm(
    monkeypatch: pytest.MonkeyPatch,
    *,
    reply: str = "Fake LLM reply.",
    chunks: list[str] | None = None,
    cost_usd: float = 0.01,
    fail: Exception | None = None,
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    fake = types.ModuleType("litellm")

    def completion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        if fail is not None:
            raise fail
        if kwargs.get("stream"):
            pieces = chunks if chunks is not None else [reply]

            def _gen():
                for part in pieces:
                    yield types.SimpleNamespace(
                        choices=[types.SimpleNamespace(delta=types.SimpleNamespace(content=part))]
                    )

            return _gen()
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=reply))],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )

    fake.completion = completion  # type: ignore[attr-defined]
    fake.completion_cost = lambda **kwargs: cost_usd  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litellm", fake)
    return calls


def _mock_httpx_client(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
    *,
    recorded_init_kwargs: list[dict[str, Any]] | None = None,
) -> None:
    """Patch ``httpx.Client`` inside ``core.llm.probe`` with a MockTransport."""
    from src.core.llm import probe as probe_mod

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def _factory(*args: Any, **kwargs: Any) -> httpx.Client:
        if recorded_init_kwargs is not None:
            recorded_init_kwargs.append(dict(kwargs))
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(probe_mod.httpx, "Client", _factory)


def _allow_public_dns(monkeypatch: pytest.MonkeyPatch, ip: str = "93.184.216.34") -> None:
    """Stub DNS resolution for public provider hostnames so tests never touch the network."""
    from src.core.llm import probe as probe_mod

    real_getaddrinfo = socket.getaddrinfo

    def _fake_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            # Let IP literals resolve natively (including 127.0.0.1, 10.0.0.1, 169.254.169.254, ::1, fc00::1).
            return real_getaddrinfo(host, port, *args, **kwargs)
        except socket.gaierror:
            if host in {
                "api.openai.com",
                "api.anthropic.com",
                "generativelanguage.googleapis.com",
                "openrouter.ai",
                "example.com",
                "remote-llm.example.com",
            }:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, int(port or 443)))]
            raise

    monkeypatch.setattr(probe_mod.socket, "getaddrinfo", _fake_getaddrinfo)


# ---------------------------------------------------------------------------
# 1. Per-task model resolution, fallback, cost-cap via core.fx & isolation
# ---------------------------------------------------------------------------


def test_per_task_model_resolution_fallback_and_currency_cost_cap(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.models.models import AgentRun

    _stub_fx(monkeypatch)
    _enable_provider(client, "openai", defaultModel="gpt-4o-mini", costCapPerMonth=5.0)
    _enable_provider(client, "anthropic", defaultModel="claude-3-5-sonnet-latest")
    _enable_provider(client, "ollama", defaultModel="llama3.1")
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-1234567890")
    set_secret(llm_secret_name(user.id, "anthropic"), "sk-ant-test-1234567890")

    routing_payload = {
        "taskModels": {
            "assistant": {"providerId": "openai", "model": "gpt-4o"},
            "tailoring": {"providerId": "anthropic", "model": "claude-3-5-sonnet-latest"},
            "judge": {"providerId": "openai", "model": "gpt-4o-mini"},
            "browserAgent": {"providerId": "ollama", "model": "llama3.1"},
        },
        "localOnlyPrivacyLock": False,
        "scrubPiiForCloud": True,
    }
    put_resp = client.put("/api/v1/providers/routing", json=routing_payload, headers=HEADERS)
    assert put_resp.status_code == 200, put_resp.text
    assert put_resp.json()["taskModels"]["browserAgent"] == {
        "providerId": "ollama",
        "model": "llama3.1",
    }

    get_resp = client.get("/api/v1/providers/routing", headers=HEADERS)
    assert get_resp.status_code == 200
    assert get_resp.json()["taskModels"] == routing_payload["taskModels"]

    r_assistant = resolve_task_route(db, user, task="assistant")
    r_tailor = resolve_task_route(db, user, task="tailoring")
    r_judge = resolve_task_route(db, user, task="judge")
    r_browser = resolve_task_route(db, user, task="browserAgent")

    assert (r_assistant["provider"], r_assistant["model"]) == ("openai", "gpt-4o")
    assert (r_tailor["provider"], r_tailor["model"]) == ("anthropic", "claude-3-5-sonnet-latest")
    assert (r_judge["provider"], r_judge["model"]) == ("openai", "gpt-4o-mini")
    assert (r_browser["provider"], r_browser["model"], r_browser["is_local"]) == (
        "ollama",
        "llama3.1",
        True,
    )

    # Disabling anthropic causes tailoring to fall back to the first enabled catalog provider (openai).
    _enable_provider(client, "anthropic", enabled=False)
    r_tailor_fallback = resolve_task_route(db, user, task="tailoring")
    assert (r_tailor_fallback["provider"], r_tailor_fallback["model"]) == ("openai", "gpt-4o-mini")

    # Switch user currency to EUR: $6.00 USD spend = 5.52 EUR > 5.00 EUR cap -> blocked before litellm.
    r_cur = client.patch("/api/v1/settings", json={"currencyOverride": "EUR"}, headers=HEADERS)
    assert r_cur.status_code == 200
    db.add(
        AgentRun(
            id=str(uuid.uuid4()),
            user_id=user.id,
            trace_id=str(uuid.uuid4()),
            kind="chat",
            status="succeeded",
            provider="openai",
            cost_usd=6.0,
            started_at=datetime.now(UTC),
        )
    )
    db.commit()

    calls = _fake_litellm(monkeypatch)
    blocked = resolve_task_route(db, user, task="assistant")
    assert blocked["status"] == "blocked"
    assert blocked["cost_currency"] == "EUR"
    assert blocked["cost_spent"] == pytest.approx(5.52)
    assert "5.00 EUR" in (blocked["blocked_reason"] or "")

    with pytest.raises(LlmRouterError, match="cost cap"):
        complete(db, user, task="assistant", prompt="Hello", litellm_fn=None)
    assert calls == []


def test_provider_reasoning_effort_persists_validates_and_passes_to_litellm(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_provider(client, "openai", defaultModel="gpt-4o-mini")
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-reasoning-123456")
    resp = client.put(
        "/api/v1/providers/openai/security",
        json={"reasoningEffort": "none"},
        headers=HEADERS,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["reasoningEffort"] == "none"

    listed = client.get("/api/v1/providers", headers=HEADERS)
    assert next(p for p in listed.json() if p["id"] == "openai")["reasoningEffort"] == "none"

    bad = client.put(
        "/api/v1/providers/openai/security",
        json={"reasoningEffort": "turbo"},
        headers=HEADERS,
    )
    assert bad.status_code == 422

    route = resolve_task_route(db, user, task="assistant")
    assert route["reasoning_effort"] == "none"
    calls = _fake_litellm(monkeypatch, reply="ok")
    assert complete(db, user, task="assistant", prompt="hi")["content"] == "ok"
    assert calls[-1]["reasoning_effort"] == "none"
    list(stream_completion(db, user, task="assistant", prompt="hi"))
    assert calls[-1]["reasoning_effort"] == "none"

    cleared = client.put(
        "/api/v1/providers/openai/security",
        json={"reasoningEffort": None},
        headers=HEADERS,
    )
    assert cleared.status_code == 200
    assert cleared.json()["reasoningEffort"] is None

    calls_after = _fake_litellm(monkeypatch, reply="ok")
    complete(db, user, task="assistant", prompt="hi")
    assert "reasoning_effort" not in calls_after[-1]


def test_cost_cap_honors_stored_cost_amount_and_currency(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.core import fx as fx_mod
    from src.core.llm import router as llm_router_mod
    from src.models.models import AgentRun

    _enable_provider(client, "openai", defaultModel="gpt-4o-mini", costCapPerMonth=5.0)
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-1234567890")
    r_cur = client.patch("/api/v1/settings", json={"currencyOverride": "EUR"}, headers=HEADERS)
    assert r_cur.status_code == 200

    db.add(
        AgentRun(
            id=str(uuid.uuid4()),
            user_id=user.id,
            trace_id=str(uuid.uuid4()),
            kind="chat",
            status="succeeded",
            provider="openai",
            cost_usd=None,
            cost_aud=None,
            cost_amount=10.0,
            cost_currency="EUR",
            started_at=datetime.now(UTC),
        )
    )
    db.commit()

    # Same-currency cost_amount should not require an FX lookup and must block > 5.00 EUR.
    def _unexpected_fx(_base: str) -> Any:
        raise AssertionError("get_rates should not be called for same-currency EUR runs")

    monkeypatch.setattr(llm_router_mod, "get_rates", _unexpected_fx)
    calls = _fake_litellm(monkeypatch)
    blocked = resolve_task_route(db, user, task="assistant")
    assert blocked["status"] == "blocked"
    assert blocked["cost_currency"] == "EUR"
    assert blocked["cost_spent"] == pytest.approx(10.0)
    assert "5.00 EUR" in (blocked["blocked_reason"] or "")

    with pytest.raises(LlmRouterError, match="cost cap"):
        complete(db, user, task="assistant", prompt="Hello", litellm_fn=None)
    assert calls == []

    # Cross-currency cost_amount (e.g. USD stored alongside EUR) converts via FX and blocks if FX fails.
    db.add(
        AgentRun(
            id=str(uuid.uuid4()),
            user_id=user.id,
            trace_id=str(uuid.uuid4()),
            kind="chat",
            status="succeeded",
            provider="openai",
            cost_usd=None,
            cost_aud=None,
            cost_amount=5.0,
            cost_currency="USD",
            started_at=datetime.now(UTC),
        )
    )
    db.commit()

    def _fx_down(_base: str) -> Any:
        raise fx_mod.FxUnavailable("fx offline")

    monkeypatch.setattr(llm_router_mod, "get_rates", _fx_down)
    fx_blocked = resolve_task_route(db, user, task="assistant")
    assert fx_blocked["status"] == "blocked"
    assert fx_blocked["cost_spent"] is None
    assert "exchange rates were unavailable" in (fx_blocked["blocked_reason"] or "")

    _stub_fx(monkeypatch)
    monkeypatch.setattr(llm_router_mod, "get_rates", fx_mod.get_rates)
    mixed_blocked = resolve_task_route(db, user, task="assistant")
    assert mixed_blocked["status"] == "blocked"
    # 10.0 EUR + (5.0 USD * 0.92 EUR/USD) = 14.60 EUR
    assert mixed_blocked["cost_spent"] == pytest.approx(14.6)


def test_core_llm_never_imports_plugins() -> None:
    llm_dir = Path(__file__).resolve().parents[2] / "src" / "core" / "llm"
    for py_file in sorted(llm_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert "plugins" not in node.module, f"{py_file.name} imports {node.module}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert "plugins" not in alias.name, f"{py_file.name} imports {alias.name}"


# ---------------------------------------------------------------------------
# 2. probe.py dynamic model discovery, StateStore 300s cache & ?refresh=true
# ---------------------------------------------------------------------------


def test_probe_discovery_caching_ttl_and_refresh_bypass(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_public_dns(monkeypatch)
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-cache-key")

    fetch_count = 0
    current_models = ["gpt-4o", "gpt-4o-mini"]

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": m} for m in current_models]},
            )
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(200, json={"id": "ok"})
        return httpx.Response(404, json={"error": "not found"})

    _mock_httpx_client(monkeypatch, _handler)

    # First HTTP call -> live discovery
    r1 = client.get("/api/v1/providers/openai/models", headers=HEADERS)
    assert r1.status_code == 200, r1.text
    assert r1.json() == {
        "providerId": "openai",
        "models": ["gpt-4o", "gpt-4o-mini"],
        "cached": False,
        "source": "live",
        "error": None,
    }
    assert fetch_count == 1

    # Second HTTP call -> served from StateStore cache (no outbound HTTP)
    r2 = client.get("/api/v1/providers/openai/models", headers=HEADERS)
    assert r2.status_code == 200
    assert r2.json()["cached"] is True
    assert r2.json()["source"] == "cache"
    assert r2.json()["models"] == ["gpt-4o", "gpt-4o-mini"]
    assert fetch_count == 1

    # ?refresh=true -> bypasses cache and updates stored models
    current_models = ["gpt-4.1", "gpt-4o-mini"]
    r3 = client.get("/api/v1/providers/openai/models?refresh=true", headers=HEADERS)
    assert r3.status_code == 200
    assert r3.json()["cached"] is False
    assert r3.json()["source"] == "live"
    assert r3.json()["models"] == ["gpt-4.1", "gpt-4o-mini"]
    assert fetch_count == 2

    # Subsequent non-refresh call sees updated cache
    r4 = client.get("/api/v1/providers/openai/models", headers=HEADERS)
    assert r4.status_code == 200
    assert r4.json()["cached"] is True
    assert r4.json()["models"] == ["gpt-4.1", "gpt-4o-mini"]
    assert fetch_count == 2

    # Direct TTL verification: 300s expires cleanly
    now = [1000.0]
    timed_store = InMemoryStateStore(clock=lambda: now[0])
    d1 = fetch_provider_models(
        "openai", api_key="sk-test-openai-cache-key", state_store=timed_store, user_id=user.id
    )
    assert d1["source"] == "live" and fetch_count == 3
    now[0] += 299.0
    d2 = fetch_provider_models(
        "openai", api_key="sk-test-openai-cache-key", state_store=timed_store, user_id=user.id
    )
    assert d2["source"] == "cache" and fetch_count == 3
    now[0] += 2.0  # past 300s TTL
    d3 = fetch_provider_models(
        "openai", api_key="sk-test-openai-cache-key", state_store=timed_store, user_id=user.id
    )
    assert d3["source"] == "live" and fetch_count == 4

    # POST /test connectivity probe
    t_resp = client.post(
        "/api/v1/providers/openai/test",
        json={"model": "gpt-4o-mini"},
        headers=HEADERS,
    )
    assert t_resp.status_code == 200, t_resp.text
    assert t_resp.json()["connected"] is True
    assert t_resp.json()["providerId"] == "openai"
    assert t_resp.json()["model"] == "gpt-4o-mini"


# ---------------------------------------------------------------------------
# 3. Local-Only Privacy Lock enforcement (router, /test, /models, chat)
# ---------------------------------------------------------------------------


def test_local_only_privacy_lock_blocks_remote_and_allows_loopback(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_public_dns(monkeypatch)
    calls = _fake_litellm(monkeypatch, reply="Local model response")

    http_requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        http_requests.append(request)
        if str(request.url).endswith("/api/tags"):
            return httpx.Response(200, json={"models": [{"name": "llama3.1"}]})
        if str(request.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "local-qwen"}]})
        return httpx.Response(200, json={"ok": True})

    _mock_httpx_client(monkeypatch, _handler)

    # Configure providers & activate Local-Only Privacy Lock
    _enable_provider(client, "openai", defaultModel="gpt-4o-mini")
    _enable_provider(client, "openrouter", defaultModel="openai/gpt-4o")
    _enable_provider(client, "ollama", defaultModel="llama3.1")
    _enable_provider(
        client,
        "openai-compatible",
        defaultModel="local-qwen",
        baseUrl="http://127.0.0.1:8080/v1",
    )
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-privacy")
    set_secret(llm_secret_name(user.id, "openrouter"), "sk-or-v1-PRIVACYTEST")
    set_secret(llm_secret_name(user.id, "openai-compatible"), "local-dev-token")

    save_routing_config(
        db,
        user.id,
        {
            "taskModels": {"assistant": {"providerId": "openai", "model": "gpt-4o-mini"}},
            "localOnlyPrivacyLock": True,
            "scrubPiiForCloud": True,
        },
    )

    # 3a. Remote providers hard-refused on POST /test & GET /models with 0 outbound HTTP calls
    for remote_pid in ("openai", "openrouter", "anthropic", "google-gemini"):
        r_test = client.post(f"/api/v1/providers/{remote_pid}/test", headers=HEADERS)
        assert r_test.status_code == 403, f"{remote_pid} /test should be 403, got {r_test.status_code}"
        assert "LOCAL_ONLY_PRIVACY_LOCK" in r_test.text

        r_models = client.get(f"/api/v1/providers/{remote_pid}/models?refresh=true", headers=HEADERS)
        assert r_models.status_code == 403, f"{remote_pid} /models should be 403, got {r_models.status_code}"
        assert "LOCAL_ONLY_PRIVACY_LOCK" in r_models.text

    # Remote openai-compatible baseUrl override also refused with 403
    r_compat_remote = client.post(
        "/api/v1/providers/openai-compatible/test",
        json={"baseUrl": "https://remote-llm.example.com/v1", "model": "llama"},
        headers=HEADERS,
    )
    assert r_compat_remote.status_code == 403
    assert "LOCAL_ONLY_PRIVACY_LOCK" in r_compat_remote.text

    assert http_requests == []  # zero outbound network egress to remote providers

    # 3b. Router complete() and stream_completion() raise PrivacyLockError with 0 litellm calls
    with pytest.raises(PrivacyLockError):
        complete(db, user, task="assistant", prompt="hello")
    with pytest.raises(PrivacyLockError):
        list(stream_completion(db, user, override_provider="openrouter", prompt="hello"))
    assert len(calls) == 0

    # Chat endpoint also blocks remote provider cleanly without calling litellm
    chat_resp = client.post("/api/v1/agent/chat", json={"message": "Hello there"}, headers=HEADERS)
    assert chat_resp.status_code == 200
    assert "Local-Only Privacy Lock" in chat_resp.json()["reply"]
    assert len(calls) == 0

    # 3c. Loopback providers (ollama & loopback openai-compatible) remain allowed
    assert is_local_provider("ollama") is True
    assert is_local_provider("ollama", "https://remote-llm.example.com") is False
    assert is_local_provider("ollama", "file://localhost/etc/passwd") is False
    assert is_local_provider("openai-compatible", "http://127.0.0.1:8080/v1") is True
    assert is_local_provider("openai-compatible", "http://[::1]:8080/v1") is True
    assert is_local_provider("openai-compatible", "https://remote-llm.example.com/v1") is False

    r_ollama_models = client.get("/api/v1/providers/ollama/models?refresh=true", headers=HEADERS)
    assert r_ollama_models.status_code == 200, r_ollama_models.text
    assert r_ollama_models.json()["models"] == ["llama3.1"]

    r_ollama_test = client.post("/api/v1/providers/ollama/test", headers=HEADERS)
    assert r_ollama_test.status_code == 200, r_ollama_test.text
    assert r_ollama_test.json()["connected"] is True

    r_compat_models = client.get("/api/v1/providers/openai-compatible/models?refresh=true", headers=HEADERS)
    assert r_compat_models.status_code == 200, r_compat_models.text
    assert r_compat_models.json()["models"] == ["local-qwen"]

    r_compat_test = client.post("/api/v1/providers/openai-compatible/test", headers=HEADERS)
    assert r_compat_test.status_code == 200, r_compat_test.text
    assert r_compat_test.json()["connected"] is True

    local_out = complete(db, user, override_provider="ollama", prompt="Ping local")
    assert local_out["content"] == "Local model response"
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# 4. Cloud PII scrubber: masks cloud PII, restores non-secret PII, keeps keys redacted
# ---------------------------------------------------------------------------


def test_pii_scrubber_masks_restores_and_never_restores_keys(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = (
        "Hi Jane Doe, email jane.doe@example.com, phone +1 555-234-5678, SSN 123-45-6789, "
        "lives at 742 Evergreen Terrace, Apt 4B, key sk-or-v1-LEAKTEST."
    )
    scrubbed, restore_map = scrub_pii(raw, extra_values={"fullName": "Jane Doe"})
    assert "jane.doe@example.com" not in scrubbed
    assert "555-234-5678" not in scrubbed
    assert "123-45-6789" not in scrubbed
    assert "742 Evergreen Terrace" not in scrubbed
    assert "Jane Doe" not in scrubbed
    assert "LEAKTEST" not in scrubbed
    assert "<REDACTED_KEY>" in scrubbed
    assert all("LEAKTEST" not in v for v in restore_map.values())

    # Round-trip restoration restores PII but NEVER restores the secret key
    msgs_scrubbed, msg_map = scrub_messages(
        [{"role": "user", "content": raw}],
        extra_values={"fullName": "Jane Doe"},
    )
    assert "jane.doe@example.com" not in msgs_scrubbed[0]["content"]
    assert "LEAKTEST" not in msgs_scrubbed[0]["content"]

    restored = restore_pii(
        msgs_scrubbed[0]["content"],
        msg_map,
    )
    assert "jane.doe@example.com" in restored
    assert "555-234-5678" in restored
    assert "123-45-6789" in restored
    assert "742 Evergreen Terrace" in restored
    assert "Jane Doe" in restored
    assert "<REDACTED_KEY>" in restored
    assert "LEAKTEST" not in restored

    # Verify router.complete() scrubs outbound cloud prompts and preserves local prompts untouched
    _enable_provider(client, "openai", defaultModel="gpt-4o-mini")
    _enable_provider(client, "ollama", defaultModel="llama3.1")
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-pii-0001")
    save_routing_config(
        db,
        user.id,
        {
            "taskModels": {"assistant": {"providerId": "openai", "model": "gpt-4o-mini"}},
            "localOnlyPrivacyLock": False,
            "scrubPiiForCloud": True,
        },
    )

    seen_prompts: list[str] = []

    def _echo_llm(**kwargs: Any) -> Any:
        seen_prompts.append(kwargs["messages"][-1]["content"])
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=kwargs["messages"][-1]["content"]))]
        )

    monkeypatch.setitem(sys.modules, "litellm", types.SimpleNamespace(completion=_echo_llm, suppress_debug_info=True))

    cloud_res = complete(
        db,
        user,
        task="assistant",
        prompt="Reach me at alice@example.com or 555-867-5309 at 123 Main Street. Key sk-or-v1-LEAKTEST",
    )
    assert cloud_res["scrubbed"] is True
    assert "alice@example.com" not in seen_prompts[0]
    assert "555-867-5309" not in seen_prompts[0]
    assert "123 Main Street" not in seen_prompts[0]
    assert "LEAKTEST" not in seen_prompts[0]
    # Non-secret PII restored in final reply; API key stays permanently redacted
    assert "alice@example.com" in cloud_res["content"]
    assert "555-867-5309" in cloud_res["content"]
    assert "123 Main Street" in cloud_res["content"]
    assert "LEAKTEST" not in cloud_res["content"]
    assert "<REDACTED_KEY>" in cloud_res["content"]

    # Local provider prompt is NOT scrubbed
    local_res = complete(
        db,
        user,
        override_provider="ollama",
        prompt="Reach me at alice@example.com or 555-867-5309 at 123 Main Street.",
    )
    assert local_res["scrubbed"] is False
    assert "alice@example.com" in seen_prompts[1]
    assert "555-867-5309" in seen_prompts[1]
    assert "123 Main Street" in seen_prompts[1]


# ---------------------------------------------------------------------------
# 5. SSRF protection across validate_url_safety and HTTP routes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/v1",
        "http://172.16.0.5/v1",
        "http://192.168.1.10/v1",
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "http://[fe80::1]/v1",
        "http://[fc00::1]/v1",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://[64:ff9b::1]/v1",
        "http://example.com:99999/v1",
        "http://example.com:0/v1",
    ],
)
def test_ssrf_blocks_dangerous_urls_with_422_before_probing(
    client: Any, monkeypatch: pytest.MonkeyPatch, bad_url: str
) -> None:
    _allow_public_dns(monkeypatch)
    probe_called = False

    def _must_not_call(request: httpx.Request) -> httpx.Response:
        nonlocal probe_called
        probe_called = True
        return httpx.Response(200, json={})

    _mock_httpx_client(monkeypatch, _must_not_call)

    safe, _err = validate_url_safety(bad_url, allow_local=True)
    assert safe is False

    # Rejected on PUT /security with 422
    r_sec = client.put(
        "/api/v1/providers/openai-compatible/security",
        json={"baseUrl": bad_url},
        headers=HEADERS,
    )
    assert r_sec.status_code == 422, f"{bad_url}: {r_sec.status_code} {r_sec.text}"

    # Rejected on POST /test with 422 before probing
    r_test = client.post(
        "/api/v1/providers/openai-compatible/test",
        json={"baseUrl": bad_url},
        headers=HEADERS,
    )
    assert r_test.status_code == 422, f"{bad_url}: {r_test.status_code} {r_test.text}"
    assert probe_called is False


def test_ssrf_rejects_loopback_for_remote_providers_and_disables_redirects(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_public_dns(monkeypatch)

    # Loopback rejected for remote providers (allow_local=False)
    safe_remote, _ = validate_url_safety("http://127.0.0.1:8080/v1", allow_local=False)
    assert safe_remote is False
    safe_local, _ = validate_url_safety("http://127.0.0.1:8080/v1", allow_local=True)
    assert safe_local is True

    r_sec = client.put(
        "/api/v1/providers/openai/security",
        json={"baseUrl": "http://127.0.0.1:8080/v1"},
        headers=HEADERS,
    )
    assert r_sec.status_code == 422

    r_test = client.post(
        "/api/v1/providers/openai/test",
        json={"baseUrl": "http://127.0.0.1:8080/v1"},
        headers=HEADERS,
    )
    assert r_test.status_code == 422

    # Injecting a stored bad baseUrl in DB still triggers 422 on GET /models before probing
    from src.models.models import ConfigEntry

    db.add(
        ConfigEntry(
            id=str(uuid.uuid4()),
            user_id=user.id,
            plugin_id="provider:openai",
            key="security",
            value={"enabled": True, "baseUrl": "http://169.254.169.254/latest/meta-data/"},
            updated_by="test",
        )
    )
    db.commit()
    r_models = client.get("/api/v1/providers/openai/models", headers=HEADERS)
    assert r_models.status_code == 422

    # Redirects disabled (follow_redirects=False) on both probe paths
    init_kwargs: list[dict[str, Any]] = []

    def _redirect_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
            text="Redirecting",
        )

    _mock_httpx_client(monkeypatch, _redirect_handler, recorded_init_kwargs=init_kwargs)
    m_res = fetch_provider_models("openrouter")
    t_res = probe_connection("openrouter", api_key="sk-or-v1-redirecttest")
    assert m_res["source"] == "error"
    assert "302" in (m_res["error"] or "")
    assert t_res["connected"] is False
    assert "302" in (t_res["error"] or "")
    assert len(init_kwargs) == 2
    assert all(kw.get("follow_redirects") is False for kw in init_kwargs)


# ---------------------------------------------------------------------------
# 6. Zero API key leakage in probe, router, HTTP responses, audit & logs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("secret_key", ["sk-or-v1-LEAKTEST", "custom-opaque-secret-LEAKTEST"])
def test_zero_api_key_leak_across_probe_router_and_http(
    client: Any,
    db: Any,
    user: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    secret_key: str,
) -> None:
    _allow_public_dns(monkeypatch)
    caplog.set_level(logging.DEBUG)

    _enable_provider(client, "openrouter", defaultModel="openai/gpt-4o")
    set_secret(llm_secret_name(user.id, "openrouter"), secret_key)

    # Upstream HTTP error echoing the secret key
    def _leaking_http_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            text=f"Invalid Authorization Bearer {secret_key} in request",
        )

    _mock_httpx_client(monkeypatch, _leaking_http_handler)

    r_models = client.get("/api/v1/providers/openrouter/models?refresh=true", headers=HEADERS)
    assert r_models.status_code == 200
    assert r_models.json()["source"] == "error"
    assert "LEAKTEST" not in r_models.text
    assert secret_key not in str(r_models.headers)

    r_test = client.post("/api/v1/providers/openrouter/test", headers=HEADERS)
    assert r_test.status_code == 200
    assert r_test.json()["connected"] is False
    assert "LEAKTEST" not in r_test.text
    assert secret_key not in str(r_test.headers)

    # Upstream httpx transport exception echoing the secret key
    def _raising_http_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Failed connecting with key {secret_key}")

    _mock_httpx_client(monkeypatch, _raising_http_handler)
    probe_err = probe_connection("openrouter", api_key=secret_key)
    assert probe_err["connected"] is False
    assert "LEAKTEST" not in (probe_err["error"] or "")

    # Router complete() & stream_completion() exception echoing the secret key
    _fake_litellm(monkeypatch, fail=RuntimeError(f"Upstream rejected {secret_key}"))
    with pytest.raises(LlmRouterError) as exc_info:
        complete(db, user, override_provider="openrouter", prompt="hi")
    assert "LEAKTEST" not in str(exc_info.value)

    with pytest.raises(LlmRouterError) as stream_exc:
        list(stream_completion(db, user, override_provider="openrouter", prompt="hi"))
    assert "LEAKTEST" not in str(stream_exc.value)

    # Router complete() & stream_completion() output echoing the secret key
    _fake_litellm(
        monkeypatch,
        reply=f"Echoed secret {secret_key}!",
        chunks=[f"Echoed secret {secret_key}!"],
    )
    c_out = complete(db, user, override_provider="openrouter", prompt="hi")
    assert "LEAKTEST" not in c_out["content"]
    s_events = list(stream_completion(db, user, override_provider="openrouter", prompt="hi"))
    assert all("LEAKTEST" not in str(ev) for ev in s_events)

    # Audit logs and captured logger records must contain zero occurrences
    from src.models.models import AuditLog

    db.expire_all()
    for row in db.query(AuditLog).all():
        assert "LEAKTEST" not in str(row.details)
    assert "LEAKTEST" not in caplog.text


def test_all_14_catalog_providers_resolve_in_litellm_with_default_urls() -> None:
    """Every catalog provider's bare default_model resolves cleanly through
    real litellm.get_llm_provider without BadRequestError or missing api_base."""
    from litellm.litellm_core_utils.get_llm_provider_logic import get_llm_provider

    from src.core.llm.router import build_litellm_routing_kwargs
    from src.core.provider_catalog import PROVIDER_SPECS

    assert len(PROVIDER_SPECS) == 14
    for pid, spec in PROVIDER_SPECS.items():
        sample_model = spec.default_model or "local-test-model"
        sample_base = "http://127.0.0.1:8080/v1" if pid == "openai-compatible" else None
        kw = build_litellm_routing_kwargs(pid, sample_model, sample_base)
        resolved_model, resolved_prov, _, resolved_base = get_llm_provider(
            model=kw["model"],
            custom_llm_provider=kw.get("custom_llm_provider"),
            api_base=kw.get("api_base"),
        )
        assert resolved_model
        assert resolved_prov
        if spec.transport in ("openai_compatible", "ollama") and spec.default_base_url:
            assert resolved_base == spec.default_base_url


def test_stream_completion_restores_split_pii_placeholders(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_provider(client, "openai", defaultModel="gpt-4o-mini")
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-key")
    client.put(
        "/api/v1/providers/routing",
        json={"scrubPiiForCloud": True},
        headers=HEADERS,
    )
    _fake_litellm(
        monkeypatch,
        chunks=["Contact ", "<REDACTED_", "EMAIL_1>", " today."],
    )
    events = list(
        stream_completion(db, user, prompt="My email is alice.wonder@example.com")
    )
    deltas = "".join(ev["content"] for ev in events if ev["type"] == "delta")
    assert "alice.wonder@example.com" in deltas
    assert "<REDACTED_" not in deltas


def test_google_vertex_express_api_key_probe_models_and_completion(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google Vertex AI Express Mode keys (AQ.* or Vertex-restricted 403) route to aiplatform.googleapis.com."""
    from src.core.llm.probe import (
        VERTEX_EXPRESS_BASE_URL,
        fetch_provider_models,
        test_provider_connection,
    )

    seen_urls: list[str] = []

    class _FakeResp:
        def __init__(self, status_code: int, text: str = "{}") -> None:
            self.status_code = status_code
            self.text = text
            self.content = text.encode("utf-8")
            self.headers: dict[str, str] = {}

        def json(self) -> dict[str, Any]:
            return {}

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def post(self, url: str, **kwargs: Any) -> _FakeResp:
            seen_urls.append(url)
            if "generativelanguage.googleapis.com" in url:
                return _FakeResp(
                    403,
                    '{"error":{"code":403,"message":"Requests to this API generativelanguage.googleapis.com are blocked"}}',
                )
            if "aiplatform.googleapis.com" in url:
                contents = (kwargs.get("json") or {}).get("contents") or []
                if not contents or any(c.get("role") not in ("user", "model") for c in contents):
                    return _FakeResp(
                        400,
                        '{"error":{"code":400,"message":"Please use a valid role: user, model.","status":"INVALID_ARGUMENT"}}',
                    )
            if url.endswith(":countTokens"):
                if "gemini-3-flash-preview" in url or "gemini-2.5-flash" in url:
                    return _FakeResp(200, '{"totalTokens": 1}')
                return _FakeResp(404, '{"error":{"code":404,"message":"not found"}}')
            if "locations/global" not in url and url.startswith(VERTEX_EXPRESS_BASE_URL):
                return _FakeResp(
                    404,
                    '{"error":{"code":404,"message":"Publisher model \'projects/927152899151/locations/asia-southeast1/publishers/google/models/gemini-2.5-flash\' was not found"}}',
                )
            return _FakeResp(200, '{"candidates":[]}')

        def get(self, url: str, **kwargs: Any) -> _FakeResp:
            seen_urls.append(url)
            return _FakeResp(
                403,
                '{"error":{"code":403,"message":"Requests to this API generativelanguage.googleapis.com are blocked"}}',
            )

    monkeypatch.setattr("src.core.llm.probe.httpx.Client", _FakeClient)

    # 1) AQ.* Vertex Express key routes to aiplatform.googleapis.com and falls back to locations/global on regional 404
    res_aq = test_provider_connection("google-gemini", model_id="gemini-2.5-flash", api_key="AQ.test-vertex-key")
    assert res_aq["connected"] is True
    assert "projects/927152899151/locations/global/publishers/google" in seen_urls[-1]

    models_aq = fetch_provider_models("google-gemini", api_key="AQ.test-vertex-key")
    assert models_aq["error"] is None
    assert "gemini-2.5-flash" in models_aq["models"]

    # 2) Vertex-restricted AIza key falls back cleanly on HTTP 403 -> Vertex Express -> locations/global
    res_403 = test_provider_connection("google-gemini", model_id="gemini-2.5-flash", api_key="AIza-vertex-only")
    assert res_403["connected"] is True
    assert "projects/927152899151/locations/global/publishers/google" in seen_urls[-1]

    models_403 = fetch_provider_models("google-gemini", api_key="AIza-vertex-only")
    assert models_403["error"] is None
    assert "gemini-2.5-flash" in models_403["models"]

    # 3) Router passes VERTEX_EXPRESS_BASE_URL to LiteLLM for AQ.* keys
    _enable_provider(client, "google-gemini", defaultModel="gemini-2.5-flash")
    set_secret(llm_secret_name(user.id, "google-gemini"), "AQ.test-vertex-key")
    captured: list[dict[str, Any]] = []

    def _fake_complete(**kw: Any) -> Any:
        captured.append(kw)
        return type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": "vertex ok"})()})()]})()

    out = complete(db, user, prompt="hello", litellm_fn=_fake_complete)
    assert out["content"] == "vertex ok"
    assert captured[-1]["api_base"] == VERTEX_EXPRESS_BASE_URL
    assert captured[-1]["custom_llm_provider"] == "gemini"


def test_env_local_only_override_blocks_remote_and_allows_local(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_provider(client, "openai", defaultModel="gpt-4o-mini")
    _enable_provider(client, "ollama", defaultModel="llama3.1")
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-envlock")
    save_routing_config(
        db,
        user.id,
        {
            "taskModels": {"assistant": {"providerId": "openai", "model": "gpt-4o-mini"}},
            "localOnlyPrivacyLock": False,
            "scrubPiiForCloud": True,
        },
    )
    monkeypatch.setenv("CIOS_LOCAL_ONLY_LLM", "1")
    calls = _fake_litellm(monkeypatch, reply="ok")
    with pytest.raises(PrivacyLockError):
        complete(db, user, task="assistant", prompt="hi")
    assert calls == []
    res = complete(db, user, override_provider="ollama", prompt="hi")
    assert res["content"] == "ok"
    assert len(calls) == 1
    assert calls[0]["timeout"] == 60.0


def test_resume_consent_explicit_false_blocks_cloud_resume_calls(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _enable_provider(client, "openai", defaultModel="gpt-4o-mini", resumeConsent=False)
    _enable_provider(client, "ollama", defaultModel="llama3.1", resumeConsent=False)
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-consent")
    calls = _fake_litellm(monkeypatch, reply="ok")

    with pytest.raises(PrivacyLockError, match="RESUME_CONSENT_REQUIRED"):
        complete(db, user, override_provider="openai", prompt="resume", contains_resume=True)
    assert calls == []

    # Non-resume calls and local providers remain allowed.
    assert complete(db, user, override_provider="openai", prompt="chat", contains_resume=False)["content"] == "ok"
    assert complete(db, user, override_provider="ollama", prompt="resume", contains_resume=True)["content"] == "ok"
    assert len(calls) == 2

    # Absent legacy resumeConsent key warns and stays compatible.
    from src.models.models import ConfigEntry

    row = (
        db.query(ConfigEntry)
        .filter(ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == "provider:openai", ConfigEntry.key == "security")
        .first()
    )
    val = dict(row.value)
    val.pop("resumeConsent", None)
    row.value = val
    db.commit()
    caplog.set_level(logging.WARNING)
    assert complete(db, user, override_provider="openai", prompt="legacy", contains_resume=True)["content"] == "ok"
    assert "resume_consent_unset" in caplog.text


def test_cost_cap_projection_request_ceiling_and_fallback_estimate(
    client: Any, db: Any, user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.models.models import AgentRun

    client.patch("/api/v1/settings", json={"currencyOverride": "USD"}, headers=HEADERS)
    _enable_provider(client, "openai", defaultModel="custom-unpriced", costCapPerMonth=1.0)
    set_secret(llm_secret_name(user.id, "openai"), "sk-test-openai-cost")
    db.add(
        AgentRun(
            id=str(uuid.uuid4()),
            user_id=user.id,
            trace_id=str(uuid.uuid4()),
            kind="chat",
            status="succeeded",
            provider="openai",
            cost_usd=0.80,
            started_at=datetime.now(UTC),
        )
    )
    db.commit()

    calls = _fake_litellm(monkeypatch, reply="priced", cost_usd=0.0)
    with pytest.raises(LlmRouterError, match="would be exceeded"):
        complete(db, user, override_provider="openai", prompt="hi", estimated_cost=0.30)
    with pytest.raises(LlmRouterError, match="per-request ceiling"):
        complete(
            db, user, override_provider="openai", prompt="hi", estimated_cost=0.10, max_request_cost=0.05
        )
    assert calls == []

    # When litellm.completion_cost returns 0.0 on a cloud model, conservative token estimate applies.
    out = complete(db, user, override_provider="openai", prompt="hi", timeout=12.5)
    assert out["costUsd"] > 0.0
    assert calls[-1]["timeout"] == 12.5


def test_pii_scrubber_uses_word_boundaries_for_short_names() -> None:
    raw = "Ali lives in California and Ben runs Benchmark tests."
    scrubbed, mapping = scrub_pii(raw, extra_values={"first_name": "Ali", "peer_name": "Ben"})
    assert "California" in scrubbed
    assert "Benchmark" in scrubbed
    assert scrubbed.count("<REDACTED_NAME_") == 2
    assert restore_pii(scrubbed, mapping) == raw




