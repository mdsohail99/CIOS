"""Exchange rates (src/core/fx.py): real source parsing, conversion
math, and honest failure. No live network: every fetch is stubbed.

The stubbed tables are TEST data, not production rates — production
fetches Frankfurter (ECB) with open.er-api.com as fallback.
"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from src.core.fx import FxRates, FxUnavailable, clear_cache, convert, get_rates, rate_between


def _frankfurter_payload(base="USD", rates=None):
    return {"amount": 1.0, "base": base, "date": "2026-11-30",
            "rates": rates or {"AUD": 1.50, "EUR": 0.92, "GBP": 0.79}}


def _er_api_payload(base="USD", rates=None):
    return {"result": "success",
            "time_last_update_utc": "Tue, 01 Dec 2026 00:02:31 +0000",
            "base_code": base,
            "rates": rates or {"USD": 1.0, "AUD": 1.50, "EUR": 0.92, "GBP": 0.79}}


@pytest.fixture(autouse=True)
def _clean_cache():
    clear_cache()
    yield
    clear_cache()


def test_frankfurter_primary_parses_rates_and_as_of_date():
    table = get_rates("USD", fetcher=lambda url: _frankfurter_payload())
    assert table.base == "USD"
    assert table.rates["EUR"] == pytest.approx(0.92)
    assert table.rates["USD"] == pytest.approx(1.0)
    assert table.as_of == "2026-11-30"
    assert "frankfurter" in table.source


def test_fallback_used_when_primary_fails():
    def fetch(url):
        if "frankfurter" in url:
            raise FxUnavailable("primary down")
        return _er_api_payload()

    table = get_rates("USD", fetcher=fetch)
    assert table.rates["EUR"] == pytest.approx(0.92)
    assert table.as_of == "2026-12-01"
    assert "er-api" in table.source


def test_both_sources_failing_raises_not_a_guessed_rate():
    def fetch(url):
        raise FxUnavailable("all down")

    with pytest.raises(FxUnavailable):
        get_rates("USD", fetcher=fetch)


def test_convert_same_currency_is_exact():
    table = FxRates(base="USD", rates={"USD": 1.0, "EUR": 0.92},
                    as_of="2026-11-30", source="test",
                    fetched_at=datetime.now(UTC))
    assert convert(123.45, "EUR", "EUR", table) == pytest.approx(123.45)
    assert rate_between("EUR", "EUR", table) == pytest.approx(1.0)


def test_convert_cross_currency_uses_table_ratios():
    table = FxRates(base="USD", rates={"USD": 1.0, "EUR": 0.92, "AUD": 1.50},
                    as_of="2026-11-30", source="test",
                    fetched_at=datetime.now(UTC))
    # 60,000 EUR at 1 USD = 0.92 EUR is 60,000 / 0.92 USD.
    assert convert(60_000, "EUR", "USD", table) == pytest.approx(60_000 / 0.92)
    # 100 USD is 92 EUR.
    assert convert(100, "USD", "EUR", table) == pytest.approx(92.0)
    # EUR -> AUD goes through the table: 92 EUR = 100 USD = 150 AUD.
    assert convert(92, "EUR", "AUD", table) == pytest.approx(150.0)
    assert rate_between("USD", "EUR", table) == pytest.approx(0.92)


def test_convert_unpriceable_pair_returns_none_not_a_guess():
    table = FxRates(base="USD", rates={"USD": 1.0, "EUR": 0.92},
                    as_of="2026-11-30", source="test",
                    fetched_at=datetime.now(UTC))
    assert convert(100, "USD", "JPY", table) is None
    assert convert(100, "JPY", "USD", table) is None
    assert convert(100, "USD", None, table) is None  # type: ignore[arg-type]
    assert rate_between("USD", "JPY", table) is None


def test_live_fetch_is_cached_and_clear_cache_refetches(monkeypatch):
    from src.core import fx

    calls: list[str] = []

    def fetch(url):
        calls.append(url)
        return _frankfurter_payload()

    monkeypatch.setattr(fx, "_http_get_json", fetch)
    first = get_rates("USD")
    second = get_rates("USD")
    assert first is second  # same cached table
    assert len(calls) == 1
    clear_cache()
    get_rates("USD")
    assert len(calls) == 2


def test_unknown_currency_code_is_rejected():
    with pytest.raises(ValueError):
        get_rates("XXX")
    with pytest.raises(ValueError):
        get_rates("US")
