"""Per-user currency / locale / hours-per-week settings.

Covers: locale -> currency derivation (never one country's values),
the Settings GET/PATCH round-trip (explicit choice, locale default,
clearing back to default), validation (unknown currency / malformed
locale / out-of-range hours are 422), and salary storage + display
in a non-AUD currency. In-memory SQLite only; no production DB.
"""
from __future__ import annotations

import pytest
from _helpers import HEADERS, make_job

from src.core.user_prefs import (
    DEFAULT_HOURS_PER_WEEK,
    currency_for_locale,
    effective_currency,
    normalize_currency,
    normalize_hours_per_week,
    normalize_locale,
)

# --- user_prefs: pure derivation ---------------------------------------

def test_currency_for_locale_prefers_region_over_language():
    assert currency_for_locale("en-US") == "USD"
    assert currency_for_locale("en-GB") == "GBP"
    assert currency_for_locale("en-AU") == "AUD"  # a locale value, not a default
    assert currency_for_locale("de-DE") == "EUR"
    assert currency_for_locale("pt-BR") == "BRL"  # region beats language (pt -> EUR)
    assert currency_for_locale("pt-PT") == "EUR"
    assert currency_for_locale("ja-JP") == "JPY"
    assert currency_for_locale("en") == "USD"  # language-only fallback
    assert currency_for_locale("de") == "EUR"
    assert currency_for_locale("zh-Hant-TW") == "TWD"
    assert currency_for_locale(None) is None
    assert currency_for_locale("") is None


def test_effective_currency_explicit_then_locale_then_fallback():
    assert effective_currency("EUR", "en-US") == "EUR"  # explicit wins
    assert effective_currency("usd", "de-DE") == "USD"  # normalised to upper
    assert effective_currency(None, "en-GB") == "GBP"  # locale-derived
    assert effective_currency(None, None) == "USD"  # last resort only
    assert effective_currency("", "fr-FR") == "EUR"


def test_normalize_currency_accepts_iso_codes_only():
    assert normalize_currency("usd") == "USD"
    assert normalize_currency(" EUR ") == "EUR"
    for bad in ("US", "USDD", "ZZZ", "XXX", "12A", "", None):
        with pytest.raises(ValueError):
            normalize_currency(bad)


def test_normalize_locale_accepts_bcp47():
    assert normalize_locale("en-US") == "en-US"
    assert normalize_locale("en_US") == "en-US"
    assert normalize_locale("de") == "de"
    for bad in ("english", "en-USA", "e-US", "en--US", "123", None):
        with pytest.raises(ValueError):
            normalize_locale(bad)


def test_normalize_hours_per_week_bounds():
    assert normalize_hours_per_week(40) == 40
    assert normalize_hours_per_week("38") == 38
    assert normalize_hours_per_week(1) == 1
    assert normalize_hours_per_week(168) == 168
    for bad in (0, 169, -5, 38.5, "forty", None, True):
        with pytest.raises(ValueError):
            normalize_hours_per_week(bad)


# --- Settings API round-trip -------------------------------------------

def test_settings_defaults_derive_from_nothing(client, db, user):
    r = client.get("/api/v1/settings", headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    # No currency or locale stored: the global fallback, and no
    # explicit override recorded.
    assert body["currency"] == "USD"
    assert body["currencyOverride"] is None
    assert body["locale"] is None
    assert body["hoursPerWeek"] == DEFAULT_HOURS_PER_WEEK == 40


def test_settings_currency_locale_hours_round_trip(client, db, user):
    r = client.patch("/api/v1/settings",
                     json={"currencyOverride": "eur", "locale": "de-DE", "hoursPerWeek": 38},
                     headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["currency"] == "EUR" and body["currencyOverride"] == "EUR"
    assert body["locale"] == "de-DE" and body["hoursPerWeek"] == 38
    r = client.get("/api/v1/settings", headers=HEADERS)
    assert r.json()["currency"] == "EUR" and r.json()["hoursPerWeek"] == 38


def test_settings_currency_clears_back_to_locale_default(client, db, user):
    client.patch("/api/v1/settings",
                 json={"currencyOverride": "JPY", "locale": "en-GB"}, headers=HEADERS)
    r = client.patch("/api/v1/settings", json={"currencyOverride": None}, headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["currencyOverride"] is None
    assert body["currency"] == "GBP"  # derived from the locale again
    # Clearing the locale too falls back to the global default.
    r = client.patch("/api/v1/settings", json={"locale": None}, headers=HEADERS)
    assert r.json()["locale"] is None and r.json()["currency"] == "USD"


def test_settings_locale_change_moves_derived_currency(client, db, user):
    client.patch("/api/v1/settings", json={"locale": "en-US"}, headers=HEADERS)
    assert client.get("/api/v1/settings", headers=HEADERS).json()["currency"] == "USD"
    client.patch("/api/v1/settings", json={"locale": "fr-FR"}, headers=HEADERS)
    assert client.get("/api/v1/settings", headers=HEADERS).json()["currency"] == "EUR"


def test_settings_rejects_invalid_currency_locale_hours(client, db, user):
    for payload in ({"currencyOverride": "ZZZ"}, {"currencyOverride": "US"},
                    {"currencyOverride": "XXX"}, {"locale": "english"},
                    {"locale": "en-USA"}, {"hoursPerWeek": 0},
                    {"hoursPerWeek": 200}):
        r = client.patch("/api/v1/settings", json=payload, headers=HEADERS)
        assert r.status_code == 422, (payload, r.text)
    # Nothing invalid was stored.
    body = client.get("/api/v1/settings", headers=HEADERS).json()
    assert body["currencyOverride"] is None and body["locale"] is None
    assert body["hoursPerWeek"] == 40


def test_settings_patch_without_prefs_leaves_them_alone(client, db, user):
    client.patch("/api/v1/settings",
                 json={"currencyOverride": "GBP", "locale": "en-GB", "hoursPerWeek": 35},
                 headers=HEADERS)
    r = client.patch("/api/v1/settings", json={"mode": "hybrid"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "hybrid"
    assert body["currency"] == "GBP" and body["currencyOverride"] == "GBP"
    assert body["locale"] == "en-GB" and body["hoursPerWeek"] == 35


# --- non-AUD salary storage + display ----------------------------------

def test_non_aud_job_stores_and_serves_its_currency(client, db, user):
    job = make_job(db, title="Software Engineer", company="EuroCo",
                   location="Berlin, DE", salary_currency="EUR",
                   salary_min=80_000, salary_max=110_000)
    r = client.get(f"/api/v1/jobs/{job.id}", headers=HEADERS)
    assert r.status_code == 200, r.text
    salary = r.json()["salary"]
    assert salary["currency"] == "EUR"
    assert salary["min"] == 80_000 and salary["max"] == 110_000
    r = client.get("/api/v1/jobs", headers=HEADERS)
    assert r.status_code == 200, r.text
    item = next(j for j in r.json()["items"] if j["id"] == job.id)
    assert item["salary"]["currency"] == "EUR"


def test_job_without_currency_serves_null_not_a_guess(client, db, user):
    job = make_job(db, title="Software Engineer", company="NoCurrCo",
                   location="Remote", salary_currency=None,
                   salary_min=90_000, salary_max=120_000)
    r = client.get(f"/api/v1/jobs/{job.id}", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["salary"]["currency"] is None
    assert r.json()["salary"]["min"] == 90_000
