"""Settings provider spend is denominated in the user's effective currency (F10).

Covers: USD / stored-converted / legacy-AUD rows re-denominated to EUR
with a real (stubbed) fetched rate; same-currency spend needs no rate
fetch; rates-unavailable surfaces as unavailable (never a partial or
guessed number); the legacy ``cost_aud`` column is only read, never
rewritten. In-memory SQLite only; no production DB.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest
from _helpers import HEADERS

# Stubbed FX table (a TEST rate, not a production rate — production
# fetches live rates, see src/core/fx.py). Units per 1 USD: 1 USD =
# 1.50 AUD, 1 USD = 0.92 EUR. Same shape as test_llm_wiring.py.
_USD_RATES = {"USD": 1.0, "AUD": 1.50, "EUR": 0.92, "GBP": 0.79}


def _stub_fx(monkeypatch):
    """Point the FX fetcher at the canned table above and clear the cache."""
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
    from src.core import fx

    fx.clear_cache()
    yield
    fx.clear_cache()


def _set_currency(client, code):
    r = client.patch("/api/v1/settings", json={"currencyOverride": code}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["currency"] == code


def _add_run(db, user, provider="openai", **costs):
    from src.models.models import AgentRun

    db.add(AgentRun(id=str(uuid.uuid4()), user_id=user.id, trace_id=str(uuid.uuid4()),
                    kind="chat", status="succeeded", provider=provider,
                    started_at=datetime.now(UTC), **costs))
    db.commit()


def _providers(client):
    r = client.get("/api/v1/providers", headers=HEADERS)
    assert r.status_code == 200, r.text
    return {p["id"]: p for p in r.json()}


def test_usd_spend_converted_to_eur(client, db, user, monkeypatch):
    _stub_fx(monkeypatch)
    _set_currency(client, "EUR")
    _add_run(db, user, cost_usd=10.0, cost_aud=15.0)
    p = _providers(client)["openai"]
    assert p["costThisMonth"] == pytest.approx(9.20)
    assert p["costCurrency"] == "EUR"
    assert p["costThisMonthAud"] == pytest.approx(15.0)
    assert p["costThisMonthUnavailable"] is False


def test_usd_spend_for_usd_user_needs_no_rate_fetch(client, db, user, monkeypatch):
    # Default user falls back to USD; a USD run is already in the
    # effective currency, so no fetch may happen at all.
    from src.core import fx

    def _must_not_fetch(url):
        raise AssertionError("no FX fetch should happen for same-currency spend")

    fx.clear_cache()
    monkeypatch.setattr(fx, "_http_get_json", _must_not_fetch)
    _add_run(db, user, cost_usd=10.0)
    p = _providers(client)["openai"]
    assert p["costThisMonth"] == pytest.approx(10.0)
    assert p["costCurrency"] == "USD"
    assert p["costThisMonthUnavailable"] is False
    # No rate was fetched, so no AUD equivalent can be priced.
    assert p["costThisMonthAud"] is None


def test_stored_converted_amount_used_as_is(client, db, user, monkeypatch):
    # The run already carries its converted EUR amount; it must be
    # used directly (no fetch), even though the exact USD cost differs.
    from src.core import fx

    def _must_not_fetch(url):
        raise AssertionError("no FX fetch should happen for already-converted spend")

    fx.clear_cache()
    monkeypatch.setattr(fx, "_http_get_json", _must_not_fetch)
    _set_currency(client, "EUR")
    _add_run(db, user, cost_usd=8.70, cost_amount=8.0, cost_currency="EUR",
             cost_fx_rate=0.92, cost_fx_as_of="2026-11-30", cost_fx_source="test")
    p = _providers(client)["openai"]
    assert p["costThisMonth"] == pytest.approx(8.0)
    assert p["costCurrency"] == "EUR"
    assert p["costThisMonthUnavailable"] is False


def test_legacy_aud_only_row_converted(client, db, user, monkeypatch):
    _stub_fx(monkeypatch)
    _set_currency(client, "EUR")
    _add_run(db, user, cost_aud=15.0)
    p = _providers(client)["openai"]
    assert p["costThisMonth"] == pytest.approx(9.20)
    assert p["costCurrency"] == "EUR"
    assert p["costThisMonthAud"] == pytest.approx(15.0)
    assert p["costThisMonthUnavailable"] is False


def test_mixed_usd_and_legacy_aud_rows_add_up(client, db, user, monkeypatch):
    _stub_fx(monkeypatch)
    _set_currency(client, "EUR")
    _add_run(db, user, cost_usd=10.0, cost_aud=15.0)
    _add_run(db, user, cost_aud=15.0)
    p = _providers(client)["openai"]
    assert p["costThisMonth"] == pytest.approx(18.40)
    assert p["costThisMonthAud"] == pytest.approx(30.0)
    assert p["costThisMonthUnavailable"] is False


def test_rates_unavailable_surfaces_as_unavailable_not_a_guess(client, db, user, monkeypatch):
    import urllib.error

    from src.core import fx

    def _failing_fetch(url):
        raise urllib.error.URLError("network down in test")

    fx.clear_cache()
    monkeypatch.setattr(fx, "_http_get_json", _failing_fetch)
    _set_currency(client, "EUR")
    _add_run(db, user, cost_usd=10.0)
    # Settings must still load (200) — the spend is honestly unknown,
    # not a 500 and not a silently wrong number.
    p = _providers(client)["openai"]
    assert p["costThisMonth"] is None
    assert p["costThisMonthAud"] is None
    assert p["costThisMonthUnavailable"] is True
    assert p["costCurrency"] == "EUR"


def test_no_spend_is_none_not_unavailable(client, db, user, monkeypatch):
    _stub_fx(monkeypatch)
    _set_currency(client, "EUR")
    p = _providers(client)["openai"]
    assert p["costThisMonth"] is None
    assert p["costThisMonthAud"] is None
    assert p["costThisMonthUnavailable"] is False
    assert p["costCurrency"] == "EUR"


def test_stored_amount_re_denominated_when_user_changes_currency(client, db, user, monkeypatch):
    _stub_fx(monkeypatch)
    _set_currency(client, "EUR")
    _add_run(db, user, cost_usd=10.0, cost_amount=9.20, cost_currency="EUR")
    assert _providers(client)["openai"]["costThisMonth"] == pytest.approx(9.20)
    _set_currency(client, "USD")
    p = _providers(client)["openai"]
    assert p["costThisMonth"] == pytest.approx(10.0)
    assert p["costCurrency"] == "USD"


def test_provider_security_response_carries_denominated_spend(client, db, user, monkeypatch):
    _stub_fx(monkeypatch)
    _set_currency(client, "EUR")
    _add_run(db, user, cost_usd=10.0, cost_aud=15.0)
    r = client.put("/api/v1/providers/openai/security",
                   json={"enabled": True, "defaultModel": "gpt-4o-mini",
                         "costCapPerMonth": 50},
                   headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["costThisMonth"] == pytest.approx(9.20)
    assert body["costCurrency"] == "EUR"
    assert body["costThisMonthUnavailable"] is False
    # The cap field was renamed from costCapAudPerMonth to
    # costCapPerMonth in F13 (migration 0009 renames the stored key).
    assert body["costCapPerMonth"] == 50


def test_reading_spend_does_not_rewrite_legacy_cost_aud(client, db, user, monkeypatch):
    from src.models.models import AgentRun

    _stub_fx(monkeypatch)
    _set_currency(client, "EUR")
    _add_run(db, user, cost_aud=15.0)
    _providers(client)
    row = db.query(AgentRun).filter(AgentRun.user_id == user.id).first()
    assert float(row.cost_aud) == pytest.approx(15.0)


# --- Migration 0009: rename the stored cost-cap key -------------------------


def _migration_db_with_legacy_cap(tmp_path, monkeypatch):
    """Throwaway SQLite file with the real Alembic history applied and
    one provider security row stored under the legacy
    ``costCapAudPerMonth`` key. Returns (db_path, user_id)."""
    import os

    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from alembic import command
    from src.models.models import ConfigEntry, User

    db_path = tmp_path / "mig-0009.db"
    monkeypatch.setenv("CIOS_DATABASE_URL", f"sqlite:///{db_path}")
    ini = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini"))
    cfg = Config(ini)
    # script_location in alembic.ini is relative: resolve it against
    # the ini file, not the process working directory.
    cfg.set_main_option("script_location",
                        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "alembic")))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    # Fresh DB: head applies 0009 as a no-op (no legacy key exists yet).
    command.upgrade(cfg, "head")
    engine = create_engine(f"sqlite:///{db_path}")
    session = sessionmaker(bind=engine)()
    user = User(id=str(uuid.uuid4()), email="mig0009@cios.local", role="user")
    session.add(user)
    session.flush()
    session.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user.id,
                            plugin_id="provider:openai", key="security",
                            value={"enabled": True, "defaultModel": "gpt-4o-mini",
                                   "costCapAudPerMonth": 50},
                            updated_by=f"user:{user.id}"))
    session.commit()
    user_id = user.id
    session.close()
    # Head is already recorded, so step back to 0008 and upgrade to
    # head again: that runs 0009's real upgrade path (the same code
    # path init_db runs on a real install upgrade), with the legacy
    # row now in place.
    command.downgrade(cfg, "0008_fx_cost_currency")
    command.upgrade(cfg, "head")
    return str(db_path), user_id, cfg


def test_migration_0009_renames_legacy_cost_cap_key(tmp_path, monkeypatch):
    """An old DB's stored ``costCapAudPerMonth`` key is renamed to
    ``costCapPerMonth`` in place; the value is unchanged."""
    import json
    import sqlite3

    db_path, user_id, _ = _migration_db_with_legacy_cap(tmp_path, monkeypatch)
    conn = sqlite3.connect(db_path)
    (raw,) = conn.execute(
        "SELECT value FROM config WHERE user_id = ? AND plugin_id = 'provider:openai'"
        " AND key = 'security'", (user_id,)).fetchone()
    conn.close()
    value = json.loads(raw)
    assert value == {"enabled": True, "defaultModel": "gpt-4o-mini",
                     "costCapPerMonth": 50}
    assert "costCapAudPerMonth" not in value


def test_migration_0009_downgrade_restores_legacy_key(tmp_path, monkeypatch):
    """Downgrading 0009 puts the legacy key back, so a rollback does
    not lose the cap."""
    import json
    import sqlite3

    from alembic import command

    db_path, user_id, cfg = _migration_db_with_legacy_cap(tmp_path, monkeypatch)
    command.downgrade(cfg, "0008_fx_cost_currency")
    conn = sqlite3.connect(db_path)
    (raw,) = conn.execute(
        "SELECT value FROM config WHERE user_id = ? AND plugin_id = 'provider:openai'"
        " AND key = 'security'", (user_id,)).fetchone()
    conn.close()
    value = json.loads(raw)
    assert value == {"enabled": True, "defaultModel": "gpt-4o-mini",
                     "costCapAudPerMonth": 50}
    assert "costCapPerMonth" not in value


# --- Dead field: McpServerOut.costThisMonthAud (Wave 5 fix R2) ------------


def test_mcp_server_out_has_no_cost_field_but_provider_out_keeps_it():
    """``McpServerOut.costThisMonthAud`` was declared but never populated
    anywhere (no construction passes it, nothing reads it) and is
    removed; ``ProviderOut.costThisMonthAud`` IS populated
    (settings/router.py ``_provider_out``) and must stay."""
    from src.schemas import McpServerOut, ProviderOut

    assert "costThisMonthAud" not in McpServerOut.model_fields
    assert "costThisMonthAud" in ProviderOut.model_fields
    # A server row still serialises without the dead field.
    assert McpServerOut(id="filesystem", name="Filesystem").model_dump() == {
        "id": "filesystem", "name": "Filesystem", "description": "",
        "connected": False, "custom": False, "url": None,
        "hasApiKey": False, "resumeConsent": False}
