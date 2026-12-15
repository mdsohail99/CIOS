"""Client tests — vault-only Adzuna credentials, robots.txt gating,
rate-limit/backoff behaviour, dedupe. No real network access: httpx is
monkeypatched wherever a request would leave the process."""
from __future__ import annotations

import pytest

from cios_search import client
from cios_search.parsers import AdzunaParser
from cios_search.registry import SOURCES, SourceBlocked, SourceNotEnabled


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _adzuna_payload():
    return {"results": [{
        "id": 1, "title": "Software Engineer", "description": "Build things. " * 10,
        "company": {"display_name": "Acme"}, "location": {"display_name": "Perth, WA"},
        "redirect_url": "https://www.adzuna.com.au/details/1",
        "salary_min": 100000, "salary_max": 120000, "created": "2026-11-29T00:00:00Z",
        "contract_time": "full_time"}]}


def test_fetch_adzuna_without_credentials_raises(monkeypatch):
    monkeypatch.delenv("CIOS_SECRET_ADZUNA_APP_ID", raising=False)
    monkeypatch.delenv("CIOS_SECRET_ADZUNA_API_KEY", raising=False)
    with pytest.raises(SourceNotEnabled, match="not configured in the vault"):
        client.fetch_adzuna(app_id="", api_key="")


def test_fetch_adzuna_success_and_pagination(monkeypatch):
    calls = []

    def fake_get(url, params=None, **kwargs):
        calls.append((url, params))
        page = int(url.rsplit("/", 1)[-1])
        if page == 1:
            return _FakeResponse(200, _adzuna_payload())
        return _FakeResponse(200, {"results": []})

    monkeypatch.setitem(SOURCES["adzuna"], "enabled", True)
    monkeypatch.setattr(client.httpx, "get", fake_get)
    try:
        jobs = client.fetch_adzuna(app_id="id", api_key="key", results_per_page=50,
                                   max_pages=2, query="software developer", where="Perth")
    finally:
        monkeypatch.setitem(SOURCES["adzuna"], "enabled", False)
    assert len(jobs) == 1
    assert jobs[0]["source"] == "adzuna"
    assert calls[0][1]["results_per_page"] == 50
    assert calls[0][1]["what"] == "software developer"
    assert calls[0][1]["where"] == "Perth"
    assert calls[0][1]["sort_by"] == "date"


def test_fetch_adzuna_clamps_results_per_page(monkeypatch):
    seen = {}

    def fake_get(url, params=None, **kwargs):
        seen.update(params)
        return _FakeResponse(200, {"results": []})

    monkeypatch.setitem(SOURCES["adzuna"], "enabled", True)
    monkeypatch.setattr(client.httpx, "get", fake_get)
    try:
        client.fetch_adzuna(app_id="id", api_key="key", results_per_page=999, where="Perth")
    finally:
        monkeypatch.setitem(SOURCES["adzuna"], "enabled", False)
    assert seen["results_per_page"] == 50


def test_fetch_adzuna_401_is_credentials_error(monkeypatch):
    monkeypatch.setitem(SOURCES["adzuna"], "enabled", True)
    monkeypatch.setattr(client.httpx, "get", lambda *a, **k: _FakeResponse(401, {}))
    try:
        with pytest.raises(SourceNotEnabled, match="credentials rejected"):
            client.fetch_adzuna(app_id="bad", api_key="bad", where="Perth")
    finally:
        monkeypatch.setitem(SOURCES["adzuna"], "enabled", False)


def test_fetch_adzuna_country_comes_from_location(monkeypatch):
    """No country is ever assumed: the search location decides it —
    London searches hit the gb endpoint and return GBP salaries."""
    calls = []

    def fake_get(url, params=None, **kwargs):
        calls.append(url)
        return _FakeResponse(200, _adzuna_payload())

    monkeypatch.setitem(SOURCES["adzuna"], "enabled", True)
    monkeypatch.setattr(client.httpx, "get", fake_get)
    try:
        jobs = client.fetch_adzuna(app_id="id", api_key="key", where="London",
                                   query="software developer")
        assert calls[0].endswith("/gb/search/1")
        assert jobs[0]["salary_currency"] == "GBP"
        # An explicit country wins over the location.
        calls.clear()
        jobs = client.fetch_adzuna(app_id="id", api_key="key", country="us",
                                   where="London", query="software developer")
        assert calls[0].endswith("/us/search/1")
        assert jobs[0]["salary_currency"] == "USD"
    finally:
        monkeypatch.setitem(SOURCES["adzuna"], "enabled", False)


def test_fetch_adzuna_without_country_or_location_refuses(monkeypatch):
    monkeypatch.setitem(SOURCES["adzuna"], "enabled", True)
    try:
        with pytest.raises(ValueError, match="needs a country"):
            client.fetch_adzuna(app_id="id", api_key="key", where="")
        with pytest.raises(ValueError, match="needs a country"):
            client.fetch_adzuna(app_id="id", api_key="key", where="Remote")
        with pytest.raises(ValueError, match="does not serve"):
            client.fetch_adzuna(app_id="id", api_key="key", country="xx")
    finally:
        monkeypatch.setitem(SOURCES["adzuna"], "enabled", False)


def test_disabled_source_never_fetches(monkeypatch):
    """A disabled source raises SourceNotEnabled before any HTTP request is attempted."""
    called = []
    monkeypatch.setitem(SOURCES["adzuna"], "enabled", False)
    monkeypatch.setattr(client.httpx, "get", lambda *a, **k: called.append(a) or _FakeResponse(200, {}))
    with pytest.raises(SourceNotEnabled, match="not enabled"):
        client.fetch_adzuna(app_id="id", api_key="key", where="Perth")
    assert called == []


def test_robots_disallow_refuses_before_fetch(monkeypatch):
    monkeypatch.setitem(SOURCES, "example_html", {"enabled": True, "rate_limit_seconds": 0, "status": "active"})
    monkeypatch.setattr(client, "robots_allowed", lambda url, user_agent="x": False)
    called = []
    monkeypatch.setattr(client.httpx, "get", lambda *a, **k: called.append(a) or _FakeResponse(200, {}))
    with pytest.raises(SourceBlocked, match="robots.txt disallows"):
        client._http_get("https://example.invalid/jobs?q=x", "example_html")
    assert called == []


def test_http_429_backs_off_then_stops(monkeypatch):
    monkeypatch.setitem(SOURCES, "example_html", {"enabled": True, "rate_limit_seconds": 0, "status": "active"})
    monkeypatch.setattr(client, "robots_allowed", lambda url, user_agent="x": True)
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    monkeypatch.setattr(client.httpx, "get",
                        lambda *a, **k: _FakeResponse(429, {}, text="too many requests"))
    with pytest.raises(SourceBlocked, match="HTTP 429"):
        client._http_get("https://example.invalid/jobs?q=x", "example_html", max_retries=0)


def test_dedupe_jobs_canonical_identity():
    base = AdzunaParser().parse_listing(_adzuna_payload()["results"][0])
    twin = dict(base)
    changed = dict(base, content_hash="0" * 64)
    assert len(client.dedupe_jobs([base, twin])) == 1
    assert len(client.dedupe_jobs([base, changed])) == 2
