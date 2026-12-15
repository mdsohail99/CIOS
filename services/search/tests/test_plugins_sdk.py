"""SDK tests: dates, geo, intent, circuit breakers, registry, router,
company registry, aggregator pipeline. No network."""
from __future__ import annotations

from datetime import UTC, datetime

from cios_search.plugins.sdk.company_registry import (
    load_companies,
    match_company_entries,
    slug_variants,
)
from cios_search.plugins.sdk.dates import normalize_posted_at
from cios_search.plugins.sdk.geo import is_remote_location, resolve_region
from cios_search.plugins.sdk.health import BreakerRegistry, CircuitBreaker
from cios_search.plugins.sdk.intent import build_intent, extract_company_from_query
from cios_search.plugins.sdk.registry import PluginRegistry
from cios_search.plugins.sdk.router import ats_response_has_jobs


def test_dates_strict():
    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    assert normalize_posted_at("30+ Days Ago", now) == ""
    assert normalize_posted_at("not a date", now) == ""
    assert normalize_posted_at("", now) == ""
    assert normalize_posted_at(None, now) == ""
    assert normalize_posted_at("Posted Today", now) == now.isoformat()
    assert normalize_posted_at("Reposted 6 Days Ago", now) == "2026-11-24T12:00:00+00:00"
    assert normalize_posted_at("2026-11-01T09:00:00Z", now) == "2026-11-01T09:00:00+00:00"
    assert normalize_posted_at(1793000000, now) != ""
    assert normalize_posted_at(1793000000000, now) != ""  # epoch ms


def test_geo_perth_first():
    assert resolve_region("perth") == ("AU", "australia")
    assert resolve_region("Perth, WA") == ("AU", "australia")
    assert resolve_region("Zurich") == ("CH", "europe")
    assert resolve_region("Berlin") == ("DE", "europe")
    assert resolve_region("") == ("", "global")
    assert resolve_region("nowhereville") == ("", "global")
    assert is_remote_location("remote") is True
    assert is_remote_location("Perth") is False


def test_intent():
    intent = build_intent("software developer", "Perth, WA")
    assert intent.query_words == ["software", "developer"]
    assert intent.region == "australia" and intent.country == "AU"
    assert intent.title_matches("Senior Software Developer")
    # Any-word matching: "Software Engineer" matches "software developer".
    assert intent.title_matches("Software Engineer")
    assert not intent.title_matches("Mechanical Engineer")
    assert extract_company_from_query("engineer at Canva") == "canva"
    assert extract_company_from_query("software developer") == ""
    # Old CIOS build company extraction (2026-12-01): known-companies
    # table + aliases, company in any position, longest match wins.
    assert extract_company_from_query("amazon software engineer") == "amazon"
    assert extract_company_from_query("software engineer at Amazon") == "amazon"
    assert extract_company_from_query("engineer at amazon web services") == "amazon"
    assert extract_company_from_query("software engineer at Canva") == "canva"
    assert extract_company_from_query("data analyst at AWS") == "amazon"
    # build_intent strips the company tokens from the query so the
    # title match is not stricter than the search.
    amazon_intent = build_intent("amazon software engineer", "Perth, WA")
    assert amazon_intent.company == "amazon"
    assert amazon_intent.query == "software engineer"
    assert amazon_intent.query_words == ["software", "engineer"]
    assert amazon_intent.title_matches("Software Development Engineer")
    assert build_intent("software engineer", "Perth, WA").company == ""


def test_circuit_breaker():
    breaker = CircuitBreaker(name="x")
    assert breaker.allow()
    for _ in range(3):
        breaker.record_failure("429")
    assert breaker.state == "OPEN" and not breaker.allow()
    # After the open window, one HALF_OPEN probe is allowed.
    assert breaker.allow(now=breaker.opened_at + 301)  # type: ignore[operator]
    assert breaker.state == "HALF_OPEN"
    breaker.probe_result(True)
    assert breaker.state == "CLOSED" and breaker.failures == 0


def test_breaker_registry_status():
    registry = BreakerRegistry()
    registry.get("a").record_failure("403")
    status = registry.status()
    assert status["a"]["failures"] == 1 and status["a"]["state"] == "CLOSED"


def test_slug_variants():
    assert slug_variants("Canva Pty Ltd")[0] == "canva-pty-ltd"
    assert "canva" in slug_variants("Canva Pty Ltd")
    assert slug_variants("") == []


def test_companies_load():
    companies = load_companies()
    assert len(companies) >= 5
    # Every listed board was probe-verified live (2026-11-30).
    assert all(c.get("verified") for c in companies)
    assert any(c["name"] == "Datadog" for c in companies)
    hits = match_company_entries("datadog", companies)
    assert hits and hits[0]["name"] == "Datadog"


def test_companies_include_old_agent_boards():
    """Old CIOS agent's exact answers 2026-12-01: Lever seeds
    (palantir, pigment, diabolocom, spotify, zoox) and the three
    revived dead boards (Canva via smartrecruiters, Notion via
    ashby, Asana via greenhouse). The other 12 removed boards are
    NOT in the old build either and stay out."""
    companies = load_companies()
    by_name = {c["name"]: c for c in companies}
    for name, key, slug in (
            ("Palantir", "lever", "palantir"),
            ("Pigment", "lever", "pigment"),
            ("Diabolocom", "lever", "diabolocom"),
            ("Spotify", "lever", "spotify"),
            ("Zoox", "lever", "zoox"),
            ("Canva", "smartrecruiters", "canva"),
            ("Notion", "ashby", "notion"),
            ("Asana", "greenhouse", "asana")):
        assert by_name[name][key] == slug, name
        assert by_name[name]["verified"] is True
    for name in ("Atlassian", "Xero", "Afterpay", "WiseTech", "REA",
                 "Carsales", "Woodside", "Rio Tinto", "Shopify",
                 "HashiCorp", "Deel", "Verkada"):
        assert name not in by_name, name


def test_ats_response_has_jobs():
    assert ats_response_has_jobs("greenhouse", {"jobs": [{"id": 1}]})
    assert not ats_response_has_jobs("greenhouse", {"jobs": []})
    assert not ats_response_has_jobs("greenhouse", {})
    assert ats_response_has_jobs("lever", [{"id": 1}])
    assert not ats_response_has_jobs("lever", [])
    assert ats_response_has_jobs("smartrecruiters", {"content": [{"id": 1}]})
    assert not ats_response_has_jobs("smartrecruiters", {"content": []})


def test_registry_discovers_only_enabled():
    registry = PluginRegistry()
    plugins = registry.discover()
    # 16 of 17 plugins are enabled (Adzuna + 15 others). Bayt stays DISABLED
    # for headless runs, so the registry does not discover it.
    assert "remotive" in plugins
    for name in ("adzuna", "themuse", "builtin", "ycombinator",
                 "idealist", "greenhouse", "ashby", "lever",
                 "smartrecruiters", "direct", "himalayas", "remoteok",
                 "arbeitnow", "hackernews", "linkedin"):
        assert name in plugins, name
    assert "naukri" not in plugins
    assert "bayt" not in plugins
    assert len(plugins) == 16
    assert not registry.errors


def test_registry_for_region():
    registry = PluginRegistry()
    registry.discover()
    au_plugins = registry.for_region("australia")
    assert "remotive" in au_plugins  # global
    assert "adzuna" in au_plugins  # global
    assert "bayt" not in au_plugins  # ME-only & disabled
