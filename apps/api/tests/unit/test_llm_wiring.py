"""LLM wiring: vault key store/revoke/status + chat runner provider plumbing.

- Keys are stored per user in the vault, never returned, never logged.
- Chat uses the provider/model selected in Settings (via a fake LiteLLM
  module — no real provider is ever called, no money is spent).
- No provider / no key / no model / cost cap / disabled provider all
  fall back to the deterministic reply AND say so honestly.
"""
from __future__ import annotations

import logging
import os
import sys
import types
import uuid
from datetime import UTC, datetime

import pytest
from _helpers import HEADERS

KEY = "sk-test-fake-key-1234567890"


class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeResp:
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


class _AuthError(Exception):
    """Stands in for a provider auth failure (e.g. bad/revoked key)."""


def _fake_litellm(monkeypatch, *, reply="Hello from the fake provider.", cost_usd=0.01, fail=None):
    """Install a fake ``litellm`` module; return the list of completion calls."""
    calls = []
    fake = types.ModuleType("litellm")

    def completion(**kwargs):
        calls.append(kwargs)
        if fail is not None:
            raise fail
        return _FakeResp(reply)

    fake.completion = completion
    fake.completion_cost = lambda **kwargs: cost_usd
    monkeypatch.setitem(sys.modules, "litellm", fake)
    return calls


# Stubbed FX table for the cost tests (a TEST rate, not a production
# rate — production fetches live rates, see src/core/fx.py). Units per
# 1 USD: 1 USD = 1.50 AUD, 1 USD = 0.92 EUR. The stub re-bases the
# table to whatever ``from`` currency the caller asked for, the way
# Frankfurter does, and dates it 2026-11-30.
_USD_RATES = {"USD": 1.0, "AUD": 1.50, "EUR": 0.92, "GBP": 0.79}


def _stub_fx(monkeypatch):
    """Point the FX fetcher at the canned table above and clear the cache."""
    from urllib.parse import parse_qs, urlparse

    from src.core import fx

    def _fake_fetch(url):
        query = parse_qs(urlparse(url).query)
        base = (query.get("from") or ["USD"])[0]
        if "open.er-api.com" in url:
            base = url.rstrip("/").rsplit("/", 1)[-1]
        per_base = _USD_RATES[base]
        rates = {code: round(value / per_base, 6)
                 for code, value in _USD_RATES.items()}
        rates[base] = 1.0
        return {"amount": 1.0, "base": base, "date": "2026-11-30", "rates": rates}

    fx.clear_cache()
    monkeypatch.setattr(fx, "_http_get_json", _fake_fetch)
    return fx


@pytest.fixture(autouse=True)
def _clear_fx_cache():
    """FX rates are cached in-process: never leak a stubbed (or live)
    table from one test into the next."""
    from src.core import fx

    fx.clear_cache()
    yield
    fx.clear_cache()


def _raising_litellm(monkeypatch):
    """Fake litellm that fails the test if it is ever called."""
    return _fake_litellm(monkeypatch, fail=AssertionError("litellm must not be called"))


def _enable_provider(client, provider="openai", **security):
    body = {"enabled": True, "defaultModel": "gpt-4o-mini"}
    body.update(security)
    r = client.put(f"/api/v1/providers/{provider}/security", json=body, headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def _store_key(client, provider="openai", key=KEY):
    r = client.post(f"/api/v1/providers/{provider}/key", json={"apiKey": key}, headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def _chat(client, message="Hello there"):
    r = client.post("/api/v1/agent/chat", json={"message": message}, headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def _latest_run(db, user):
    from src.models.models import AgentRun

    db.expire_all()
    return (db.query(AgentRun).filter(AgentRun.user_id == user.id)
            .order_by(AgentRun.started_at.desc()).first())


# -- key store / revoke / status ------------------------------------------

def test_store_key_returns_presence_not_key(client, db, user):
    r = client.post("/api/v1/providers/openai/key", json={"apiKey": KEY}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert KEY not in r.text  # key is never returned
    assert r.json()["hasApiKey"] is True
    assert r.json()["id"] == "openai"

    status = client.get("/api/v1/providers/openai/key", headers=HEADERS)
    assert status.status_code == 200
    assert status.json() == {"providerId": "openai", "hasApiKey": True}
    assert KEY not in status.text

    rows = client.get("/api/v1/providers", headers=HEADERS).json()
    assert next(p for p in rows if p["id"] == "openai")["hasApiKey"] is True

    # The audit entry records only that a key was stored — never the key.
    from src.models.models import AuditLog

    db.expire_all()
    entry = db.query(AuditLog).filter(AuditLog.action == "provider.api_key_stored").first()
    assert entry is not None
    assert KEY not in str(entry.details)
    assert entry.details == {"has_api_key": True}


def test_store_key_requires_auth_and_valid_input(client, db, user):
    assert client.post("/api/v1/providers/openai/key", json={"apiKey": KEY}).status_code == 401
    assert client.get("/api/v1/providers/openai/key").status_code == 401
    assert client.delete("/api/v1/providers/openai/key").status_code == 401
    assert client.post("/api/v1/providers/nope/key", json={"apiKey": KEY},
                       headers=HEADERS).status_code == 404
    assert client.get("/api/v1/providers/nope/key", headers=HEADERS).status_code == 404
    assert client.delete("/api/v1/providers/nope/key", headers=HEADERS).status_code == 404
    assert client.post("/api/v1/providers/openai/key", json={"apiKey": ""},
                       headers=HEADERS).status_code == 422
    assert client.post("/api/v1/providers/openai/key", json={"apiKey": "   "},
                       headers=HEADERS).status_code == 422


def test_revoke_key_is_idempotent(client, db, user):
    _store_key(client)
    r = client.delete("/api/v1/providers/openai/key", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["hasApiKey"] is False
    assert client.get("/api/v1/providers/openai/key", headers=HEADERS).json()["hasApiKey"] is False
    # Revoking again (no key stored) still succeeds.
    r2 = client.delete("/api/v1/providers/openai/key", headers=HEADERS)
    assert r2.status_code == 200 and r2.json()["hasApiKey"] is False


def test_vault_key_scoped_per_user(client, db, user):
    from src.core.vault import delete_secret, get_secret, has_secret, llm_secret_name, set_secret

    name = llm_secret_name(user.id, "openai")
    assert user.id in name and "openai" in name
    assert llm_secret_name(user.id, "openai") != llm_secret_name(str(uuid.uuid4()), "openai")
    _store_key(client)
    assert get_secret(name) == KEY
    assert has_secret(name) is True
    # The key is NOT under the old unscoped name.
    assert get_secret("llm_openai") is None
    # delete_secret (vault unit behaviour) removes it.
    delete_secret(name)
    assert has_secret(name) is False
    delete_secret(name)  # idempotent
    assert has_secret(name) is False
    # set/delete round-trip through the vault directly.
    set_secret(name, KEY)
    assert get_secret(name) == KEY
    delete_secret(name)
    assert get_secret(name) is None


# -- chat runner plumbing ---------------------------------------------------

def test_chat_uses_configured_provider_via_fake_litellm(client, db, user, monkeypatch):
    calls = _fake_litellm(monkeypatch)
    _stub_fx(monkeypatch)
    _enable_provider(client)
    _store_key(client)
    res = _chat(client)
    assert res["reply"] == "Hello from the fake provider."
    assert "No provider is connected" not in res["reply"]
    assert len(calls) == 1
    assert calls[0]["model"] == "gpt-4o-mini"
    run = _latest_run(db, user)
    assert run.provider == "openai"
    assert run.model == "gpt-4o-mini"
    # 0.01 USD exactly as LiteLLM priced it; converted into the user's
    # currency (USD by default: no currency/locale set) at the stubbed
    # rate, with the rate's as-of date and source stored alongside.
    assert run.cost_usd is not None and float(run.cost_usd) == pytest.approx(0.01)
    assert run.cost_currency == "USD"
    assert run.cost_amount is not None and float(run.cost_amount) == pytest.approx(0.01)
    assert run.cost_fx_rate is not None and float(run.cost_fx_rate) == pytest.approx(1.0)
    assert run.cost_fx_as_of == "2026-11-30"
    assert run.cost_fx_source is not None and "frankfurter" in run.cost_fx_source
    # Legacy AUD column keeps the AUD equivalent (0.01 USD at the
    # stubbed 1.50 AUD per USD) — it is still AUD, not relabelled.
    assert run.cost_aud is not None and float(run.cost_aud) == pytest.approx(0.015)


def test_chat_without_provider_falls_back_honestly(client, db, user, monkeypatch):
    _raising_litellm(monkeypatch)  # proves the LLM is never called
    res = _chat(client)
    assert res["reply"].startswith("I'm the CIOS agent.")
    assert "No provider is connected yet" in res["reply"]
    assert "built-in rules" in res["reply"]
    run = _latest_run(db, user)
    assert run.provider is None
    assert run.cost_usd is None
    assert run.cost_amount is None
    assert run.cost_aud is None


def test_chat_provider_without_key_falls_back_honestly(client, db, user, monkeypatch):
    _raising_litellm(monkeypatch)
    _enable_provider(client)  # enabled + model, but no key stored
    res = _chat(client)
    assert res["reply"].startswith("I'm the CIOS agent.")
    assert "No API key is stored for OpenAI" in res["reply"]
    assert "Settings > Providers" in res["reply"]


def test_chat_provider_without_model_falls_back_honestly(client, db, user, monkeypatch):
    _raising_litellm(monkeypatch)
    _store_key(client)
    r = client.put("/api/v1/providers/openai/security",
                   json={"enabled": True}, headers=HEADERS)
    assert r.status_code == 200, r.text
    res = _chat(client)
    assert res["reply"].startswith("I'm the CIOS agent.")
    assert "no model is set" in res["reply"]


def test_chat_provider_failure_is_honest_not_silent(client, db, user, monkeypatch):
    _fake_litellm(monkeypatch, fail=_AuthError("bad key"))
    _enable_provider(client)
    _store_key(client)
    res = _chat(client)
    assert "LLM provider openai failed" in res["reply"]
    assert "No application was sent." in res["reply"]
    # Not a silent fallback: the reply must not claim the fallback is all there is.
    assert "No provider is connected yet" not in res["reply"]


def test_chat_cost_cap_blocks_llm_and_under_cap_uses_it(client, db, user, monkeypatch):
    from src.models.models import AgentRun

    calls = _fake_litellm(monkeypatch)
    _stub_fx(monkeypatch)
    _enable_provider(client, costCapPerMonth=50)
    _store_key(client)
    # Recorded spend of $6 USD this month: under the $50 cap (the cap
    # is denominated in the user's currency — USD by default), the LLM
    # is used.
    db.add(AgentRun(id=str(uuid.uuid4()), user_id=user.id, trace_id=str(uuid.uuid4()),
                    kind="chat", status="succeeded", provider="openai",
                    cost_usd=6.0, started_at=datetime.now(UTC)))
    db.commit()
    res = _chat(client)
    assert res["reply"] == "Hello from the fake provider."
    assert len(calls) == 1

    # Now raise recorded spend past a $5 cap: the LLM must not be called.
    _raising_litellm(monkeypatch)
    _enable_provider(client, costCapPerMonth=5)
    res = _chat(client)
    assert res["reply"].startswith("I'm the CIOS agent.")
    assert "cost cap of 5.00 USD" in res["reply"]
    assert "6.01 USD spent" in res["reply"]  # $6.00 seeded + $0.01 from the first call
    assert "provider was not called" in res["reply"]


def test_chat_cost_cap_is_denominated_in_user_currency(client, db, user, monkeypatch):
    """A EUR user: the cap and the spend are both in EUR, converted
    from the exact USD costs at the stubbed rate (1 USD = 0.92 EUR)."""
    from src.models.models import AgentRun

    _fake_litellm(monkeypatch)
    _stub_fx(monkeypatch)
    r = client.patch("/api/v1/settings", json={"currencyOverride": "EUR"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["currency"] == "EUR"
    _enable_provider(client, costCapPerMonth=5)
    _store_key(client)
    # $6 USD seeded = 5.52 EUR at the stubbed rate: over the 5 EUR cap.
    db.add(AgentRun(id=str(uuid.uuid4()), user_id=user.id, trace_id=str(uuid.uuid4()),
                    kind="chat", status="succeeded", provider="openai",
                    cost_usd=6.0, started_at=datetime.now(UTC)))
    db.commit()
    res = _chat(client)
    assert res["reply"].startswith("I'm the CIOS agent.")
    assert "cost cap of 5.00 EUR" in res["reply"]
    assert "5.52 EUR spent" in res["reply"]
    assert "provider was not called" in res["reply"]

    # A 6 EUR cap covers the same 5.52 EUR spend: the LLM is used, and
    # the run records the spend in EUR with its rate attached.
    _fake_litellm(monkeypatch)
    _enable_provider(client, costCapPerMonth=6)
    res = _chat(client)
    assert res["reply"] == "Hello from the fake provider."
    run = _latest_run(db, user)
    assert run.cost_currency == "EUR"
    assert run.cost_usd is not None and float(run.cost_usd) == pytest.approx(0.01)
    assert run.cost_amount is not None and float(run.cost_amount) == pytest.approx(0.0092)
    assert run.cost_fx_rate is not None and float(run.cost_fx_rate) == pytest.approx(0.92)
    assert run.cost_fx_as_of == "2026-11-30"


def test_chat_cost_cap_blocks_when_rates_unavailable(client, db, user, monkeypatch):
    """No live rate, a non-USD cap, and recorded spend that needs
    converting: the cap cannot be checked honestly, so the provider
    is blocked rather than called against a guessed number. (With
    zero recorded spend there is nothing to convert, so no fetch —
    and no block — happens.)"""
    from src.core import fx
    from src.core.fx import FxUnavailable
    from src.models.models import AgentRun

    _fake_litellm(monkeypatch)
    fx.clear_cache()
    monkeypatch.setattr(fx, "_http_get_json",
                        lambda url: (_ for _ in ()).throw(FxUnavailable("no network")))
    r = client.patch("/api/v1/settings", json={"currencyOverride": "EUR"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    _enable_provider(client, costCapPerMonth=5)
    _store_key(client)
    # Recorded spend exists, so the cap check needs a USD->EUR rate.
    db.add(AgentRun(id=str(uuid.uuid4()), user_id=user.id, trace_id=str(uuid.uuid4()),
                    kind="chat", status="succeeded", provider="openai",
                    cost_usd=6.0, started_at=datetime.now(UTC)))
    db.commit()
    res = _chat(client)
    assert res["reply"].startswith("I'm the CIOS agent.")
    assert "Couldn't check the OpenAI cost cap of 5.00 EUR" in res["reply"]
    assert "live exchange rates were unavailable" in res["reply"]
    assert "provider was not called" in res["reply"]


def test_chat_disabled_provider_kill_switch(client, db, user, monkeypatch):
    _raising_litellm(monkeypatch)
    _enable_provider(client)
    _store_key(client)
    # Kill-switch: disable the provider; the stored key stays, but chat
    # must not call the provider.
    r = client.post("/api/v1/providers/openai/toggle", json={"enabled": False}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert r.json()["hasApiKey"] is True  # key kept; provider just off
    res = _chat(client)
    assert res["reply"].startswith("I'm the CIOS agent.")
    assert "No provider is connected yet" in res["reply"]


def test_chat_local_provider_needs_no_key(client, db, user, monkeypatch):
    calls = _fake_litellm(monkeypatch)
    _enable_provider(client, provider="ollama", defaultModel="llama3.1")
    res = _chat(client)
    assert res["reply"] == "Hello from the fake provider."
    assert calls[0]["model"] == "llama3.1"
    assert "api_key" not in calls[0]


def test_transient_vault_key_injection_openrouter_without_env_mutation(
    client, db, user, monkeypatch, tmp_path
):
    """Vault key is injected transiently into litellm.completion with
    openrouter/ prefix normalization and suppress_debug_info=True,
    without ever writing the key into os.environ."""
    from src.core import vault as vault_mod
    from src.core.vault import llm_secret_name, set_secret

    canary = "sk-or-v1-CANARY-999999"
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("CIOS_VAULT_DIR", str(tmp_path))
    monkeypatch.setattr(vault_mod.settings, "vault_backend", "dpapi")

    calls = _fake_litellm(monkeypatch)
    _stub_fx(monkeypatch)
    _enable_provider(client, provider="openrouter", defaultModel="openai/gpt-4o")
    set_secret(llm_secret_name(user.id, "openrouter"), canary)

    env_before = dict(os.environ)
    res = _chat(client)

    assert res["reply"] == "Hello from the fake provider."
    assert len(calls) == 1
    assert calls[0]["api_key"] == canary
    assert calls[0]["model"] == "openrouter/openai/gpt-4o"
    assert getattr(sys.modules["litellm"], "suppress_debug_info", None) is True
    assert dict(os.environ) == env_before
    assert "OPENROUTER_API_KEY" not in os.environ
    assert not any(canary in val for val in os.environ.values())
    assert canary not in str(res)

    # Already-prefixed OpenRouter model must not be double-prefixed.
    _enable_provider(client, provider="openrouter", defaultModel="openrouter/openai/gpt-4o")
    _chat(client)
    assert len(calls) == 2
    assert calls[1]["model"] == "openrouter/openai/gpt-4o"
    assert calls[1]["api_key"] == canary


def test_zero_leak_exception_forensics_on_llm_failure(
    client, db, user, monkeypatch, caplog, tmp_path
):
    """When litellm raises an exception containing the API key, the key
    appears 0 times in HTTP/runner replies, AgentRun, AgentLog, AuditLog,
    os.environ, and captured log records."""
    from src.core import vault as vault_mod
    from src.core.vault import llm_secret_name, set_secret
    from src.models.models import AgentLog, AgentRun, AuditLog
    from src.plugins.agent import runner as runner_mod
    from src.plugins.agent.runner import run_agent_chat

    canary = "sk-or-v1-CANARY-999999"
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("CIOS_VAULT_DIR", str(tmp_path))
    monkeypatch.setattr(vault_mod.settings, "vault_backend", "dpapi")
    caplog.set_level(logging.DEBUG)

    _fake_litellm(monkeypatch, fail=RuntimeError(f"Auth failed for key {canary}"))
    _enable_provider(client, provider="openrouter", defaultModel="openai/gpt-4o")
    set_secret(llm_secret_name(user.id, "openrouter"), canary)

    http_resp = client.post("/api/v1/agent/chat", json={"message": "Hello there"}, headers=HEADERS)
    assert http_resp.status_code == 200, http_resp.text
    assert "LLM provider openrouter failed" in http_resp.json()["reply"]
    assert canary not in http_resp.text

    runner_result = run_agent_chat(db, user, "Hello there")
    assert "LLM provider openrouter failed" in runner_result["reply"]
    assert canary not in str(runner_result)

    # Also verify a failing tool step carrying the canary is scrubbed before AgentLog persistence.
    def _failing_search(self, params, context):
        raise RuntimeError(f"Upstream auth error with {canary}")

    monkeypatch.setattr(runner_mod.AgentToolContext, "search_jobs_tool", _failing_search)
    tool_result = run_agent_chat(db, user, "Find Python jobs")
    assert canary not in str(tool_result)

    db.expire_all()
    for model_cls in (AgentRun, AgentLog, AuditLog):
        rows = db.query(model_cls).all()
        assert rows, f"expected persisted {model_cls.__name__} rows"
        for row in rows:
            serialized = str(
                {col.name: getattr(row, col.name) for col in model_cls.__table__.columns}
            )
            assert canary not in serialized, f"canary leaked in {model_cls.__name__}"

    assert canary not in caplog.text
    for record in caplog.records:
        assert canary not in record.getMessage()
        assert canary not in str(record.args)
        assert canary not in str(record.exc_text)
    assert any(
        "agent_worker.llm_call_failed" in r.getMessage()
        and "RuntimeError" in r.getMessage()
        and "[REDACTED]" in r.getMessage()
        for r in caplog.records
    )
    assert not any(canary in val for val in os.environ.values())
