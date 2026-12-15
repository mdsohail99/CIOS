"""Salary-filter cross-currency comparison (F3): the minimum-salary
filter converts each listing into the user's currency with a real
rate table, instead of comparing raw numbers across currencies.

Rates are stubbed (a TEST table, not production rates — production
fetches Frankfurter/ECB, see src/core/fx.py): 1 USD = 0.92 EUR,
1 USD = 1.50 AUD. The default test user has no currency set, so the
effective currency is USD.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from _helpers import HEADERS, make_job, set_auto_mode

from src.core.fx import FxRates, FxUnavailable
from src.models.models import SavedSearch, Settings

_RATES = FxRates(base="USD", rates={"USD": 1.0, "EUR": 0.92, "AUD": 1.50, "GBP": 0.79},
                 as_of="2026-11-30", source="test-stub",
                 fetched_at=datetime.now(UTC))


def _stub_rates(monkeypatch, *, fail=False):
    """Stub the rate fetch used by the salary filter."""
    import src.plugins.jobs.services.job_search as js

    if fail:
        monkeypatch.setattr(js, "get_rates",
                            lambda base: (_ for _ in ()).throw(FxUnavailable("no network")))
    else:
        monkeypatch.setattr(js, "get_rates", lambda base: _RATES)


def _search(client, **params):
    return client.get("/api/v1/jobs", params=params, headers=HEADERS)


def _add_saved_search(db, user, query):
    row = SavedSearch(id=str(uuid.uuid4()), user_id=user.id, name="FX search",
                      query=query, digest_enabled=True)
    db.add(row)
    db.commit()
    return row


# --- live search ----------------------------------------------------------

def test_search_floor_converts_each_listing_to_user_currency(client, db, user, monkeypatch):
    _stub_rates(monkeypatch)
    # 60,000 EUR = ~65,217 USD: above a 50,000 USD floor.
    eur_high = make_job(db, title="Engineer EU high", salary_currency="EUR",
                        salary_min=50_000, salary_max=60_000)
    # 40,000 EUR = ~43,478 USD: below the floor, despite the raw
    # number (40,000) being below it too — the conversion decides.
    eur_low = make_job(db, title="Engineer EU low", salary_currency="EUR",
                       salary_min=30_000, salary_max=40_000)
    # 120,000 AUD = 80,000 USD: above the floor (raw 120,000 would
    # also pass, but for the wrong reason — conversion is what counts).
    aud = make_job(db, title="Engineer AU", salary_currency="AUD",
                   salary_min=90_000, salary_max=120_000)
    # 40,000 USD: below the floor in the user's own currency.
    usd_low = make_job(db, title="Engineer US low", salary_currency="USD",
                       salary_min=30_000, salary_max=40_000)
    r = _search(client, salaryMin=50_000)
    assert r.status_code == 200, r.text
    body = r.json()
    ids = {i["id"] for i in body["items"]}
    assert ids == {eur_high.id, aud.id}
    assert eur_low.id not in ids and usd_low.id not in ids
    assert body["salaryNote"] is None


def test_search_cap_converts_each_listing_to_user_currency(client, db, user, monkeypatch):
    _stub_rates(monkeypatch)
    eur_under = make_job(db, title="Engineer EU under", salary_currency="EUR",
                         salary_min=30_000, salary_max=40_000)  # ~43,478 USD
    eur_over = make_job(db, title="Engineer EU over", salary_currency="EUR",
                        salary_min=50_000, salary_max=60_000)  # ~65,217 USD
    r = _search(client, salaryMax=50_000)
    assert r.status_code == 200, r.text
    ids = {i["id"] for i in r.json()["items"]}
    assert ids == {eur_under.id}
    assert eur_over.id not in ids


def test_search_floor_converts_stored_floor_too(client, db, user, monkeypatch):
    _stub_rates(monkeypatch)
    s = set_auto_mode(db, user, cap=10)
    s.salary_min = 50_000  # stored floor, in the user's (USD) currency
    db.commit()
    eur_high = make_job(db, title="Engineer EU high", salary_currency="EUR",
                        salary_min=50_000, salary_max=60_000)
    eur_low = make_job(db, title="Engineer EU low", salary_currency="EUR",
                       salary_min=30_000, salary_max=40_000)
    ids = {i["id"] for i in _search(client).json()["items"]}
    assert ids == {eur_high.id}
    assert eur_low.id not in ids


def test_search_rates_unavailable_keeps_same_currency_only_with_note(client, db, user, monkeypatch):
    _stub_rates(monkeypatch, fail=True)
    usd = make_job(db, title="Engineer US", salary_currency="USD",
                   salary_min=60_000, salary_max=70_000)
    eur = make_job(db, title="Engineer EU", salary_currency="EUR",
                   salary_min=50_000, salary_max=60_000)
    r = _search(client, salaryMin=50_000)
    assert r.status_code == 200, r.text
    body = r.json()
    assert {i["id"] for i in body["items"]} == {usd.id}
    assert eur.id not in {i["id"] for i in body["items"]}
    assert body["salaryNote"] is not None
    assert "live exchange rates were unavailable" in body["salaryNote"]


def test_search_listing_without_currency_is_left_out_with_note(client, db, user, monkeypatch):
    _stub_rates(monkeypatch)
    known = make_job(db, title="Engineer known", salary_currency="USD",
                     salary_min=60_000, salary_max=70_000)
    unknown = make_job(db, title="Engineer unknown", salary_currency=None,
                       salary_min=90_000, salary_max=120_000)
    r = _search(client, salaryMin=50_000)
    assert r.status_code == 200, r.text
    body = r.json()
    assert {i["id"] for i in body["items"]} == {known.id}
    assert unknown.id not in {i["id"] for i in body["items"]}
    assert body["salaryNote"] is not None
    assert "no published exchange rate" in body["salaryNote"]


def test_search_without_salary_filter_never_fetches_rates(client, db, user, monkeypatch):
    """Same-currency / no-filter searches stay offline: no fetch at all."""
    import src.plugins.jobs.services.job_search as js

    def _boom(base):
        raise AssertionError("rates must not be fetched without a salary filter")

    monkeypatch.setattr(js, "get_rates", _boom)
    make_job(db, title="Engineer", salary_currency="EUR",
             salary_min=50_000, salary_max=60_000)
    r = _search(client)
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 1
    assert r.json()["salaryNote"] is None


# --- digest ---------------------------------------------------------------

def test_digest_salary_filter_converts_and_notes_unpriceable(db, user, monkeypatch):
    from src.plugins.jobs.services.digest import match_saved_search

    _stub_rates(monkeypatch)
    eur_high = make_job(db, title="Software Engineer", location="Berlin, DE",
                        salary_currency="EUR", salary_min=50_000, salary_max=60_000)
    eur_low = make_job(db, title="Software Engineer", location="Berlin, DE",
                       salary_currency="EUR", salary_min=30_000, salary_max=40_000)
    search = _add_saved_search(db, user, {"query": "Software Engineer",
                                          "salaryMin": 50_000})
    since = datetime.now(UTC) - timedelta(hours=24)
    notes: list[str] = []
    matches = match_saved_search(db, search, since, note_out=notes)
    assert {m.id for m in matches} == {eur_high.id}
    assert eur_low.id not in {m.id for m in matches}
    assert notes == []  # every listing could be priced: no note


def test_digest_salary_filter_notes_unavailable_rates(db, user, monkeypatch):
    from src.plugins.jobs.services.digest import match_saved_search

    _stub_rates(monkeypatch, fail=True)
    make_job(db, title="Software Engineer", location="Berlin, DE",
             salary_currency="EUR", salary_min=50_000, salary_max=60_000)
    search = _add_saved_search(db, user, {"query": "Software Engineer",
                                          "salaryMin": 50_000})
    since = datetime.now(UTC) - timedelta(hours=24)
    notes: list[str] = []
    matches = match_saved_search(db, search, since, note_out=notes)
    assert matches == []
    assert len(notes) == 1 and "live exchange rates were unavailable" in notes[0]


# --- prepare-time floor (core/apply.py) ------------------------------------

def test_apply_floor_converts_listing_to_user_currency(db, user):
    from src.core.apply import check_profile_rules

    settings = Settings(id=str(uuid.uuid4()), user_id=user.id, salary_min=50_000)
    eur_high = make_job(db, title="Engineer EU high", salary_currency="EUR",
                        salary_min=50_000, salary_max=60_000)
    eur_low = make_job(db, title="Engineer EU low", salary_currency="EUR",
                       salary_min=30_000, salary_max=40_000)
    # 60,000 EUR converts above the 50,000 USD floor: rule-match.
    assert check_profile_rules(eur_high, settings, None, user_currency="USD",
                               fx_rates=_RATES) == []
    # 40,000 EUR converts below it: below-floor.
    assert check_profile_rules(eur_low, settings, None, user_currency="USD",
                               fx_rates=_RATES) == ["salary-below-floor"]


def test_apply_floor_unverifiable_when_no_rate_or_no_currency(db, user):
    from src.core.apply import check_profile_rules

    settings = Settings(id=str(uuid.uuid4()), user_id=user.id, salary_min=50_000)
    eur = make_job(db, title="Engineer EU", salary_currency="EUR",
                   salary_min=50_000, salary_max=60_000)
    # Cross-currency but no rate table: unverified, never a rule-match.
    assert check_profile_rules(eur, settings, None, user_currency="USD",
                               fx_rates=None) == ["salary-floor-unverified"]
    # No stated currency: unverified too — there is nothing to convert from.
    unknown = make_job(db, title="Engineer unknown", salary_currency=None,
                       salary_min=90_000, salary_max=120_000)
    assert check_profile_rules(unknown, settings, None, user_currency="USD",
                               fx_rates=_RATES) == ["salary-floor-unverified"]
    # Same currency needs no rates and keeps the raw comparison.
    usd_low = make_job(db, title="Engineer US low", salary_currency="USD",
                       salary_min=30_000, salary_max=40_000)
    assert check_profile_rules(usd_low, settings, None, user_currency="USD",
                               fx_rates=None) == ["salary-below-floor"]
