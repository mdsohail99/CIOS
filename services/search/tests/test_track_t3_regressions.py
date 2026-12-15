"""Regression tests for Track T3 (breakers, Workday, Bayt, plugins, currency, scoring)."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx

from cios_search import ingest
from cios_search.aggregator import JobAggregator
from cios_search.parsers import has_explicit_usd
from cios_search.plugins.arbeitnow.plugin import _matches_query as arbeitnow_matches
from cios_search.plugins.bayt.plugin import _CLOUDFLARE_CHALLENGE_MARKERS, BaytPlugin
from cios_search.plugins.builtin.plugin import BuiltInPlugin
from cios_search.plugins.direct.plugin import DirectPlugin, parse_workday_posting
from cios_search.plugins.greenhouse.plugin import parse_job as parse_greenhouse_job
from cios_search.plugins.himalayas.plugin import HimalayasPlugin
from cios_search.plugins.idealist.plugin import _location as idealist_location
from cios_search.plugins.linkedin.plugin import LinkedInPlugin
from cios_search.plugins.remoteok.plugin import RemoteOKPlugin
from cios_search.plugins.remoteok.plugin import _matches_query as remoteok_matches
from cios_search.plugins.remotive.plugin import RemotivePlugin
from cios_search.plugins.sdk.base import JobSourcePlugin
from cios_search.plugins.sdk.health import BreakerRegistry
from cios_search.plugins.sdk.intent import build_intent
from cios_search.plugins.sdk.router import ats_response_has_jobs
from cios_search.plugins.themuse.plugin import TheMusePlugin
from cios_search.plugins.ycombinator.plugin import YCombinatorPlugin
from cios_search.scoring import _parse_salary_amount, _role_fuzzy_match, assess_job_quality


class _BlockingSilentPlugin(JobSourcePlugin):
    NAME = "blocked_src"
    ENABLED = True

    def discover_jobs(self, query: str, location: str = "", company: str = "", **kwargs):
        self.last_block_reason = "http_403"
        return []


class _FakeRegistry:
    def __init__(self, plugins: dict[str, JobSourcePlugin]) -> None:
        self._plugins = plugins

    def all(self) -> dict[str, JobSourcePlugin]:
        return dict(self._plugins)

    def discover(self) -> None:
        pass


def test_breaker_records_failure_on_last_block_reason_without_raise():
    breakers = BreakerRegistry()
    reg = _FakeRegistry({"blocked_src": _BlockingSilentPlugin()})
    agg = JobAggregator(reg, breakers=breakers, per_plugin_timeout=5.0)
    agg.run("software engineer", "Sydney", plugin_names=["blocked_src"])
    b = breakers.get("blocked_src")
    assert b.failures == 1
    assert b.last_reason == "http_403"


def test_run_discover_for_api_persists_shared_breakers():
    breakers = BreakerRegistry()
    reg = _FakeRegistry({"blocked_src": _BlockingSilentPlugin()})
    for _ in range(3):
        ingest.run_discover_for_api(
            None,
            None,
            query="software engineer",
            location="Sydney",
            plugin_names=["blocked_src"],
            dry_run=True,
            registry=reg,
            breakers=breakers,
        )
    assert breakers.get("blocked_src").state == "OPEN"
    out = ingest.run_discover_for_api(
        None,
        None,
        query="software engineer",
        location="Sydney",
        plugin_names=["blocked_src"],
        dry_run=True,
        registry=reg,
        breakers=breakers,
    )
    assert out["sources"]["blocked_src"]["error"] == "circuit_open"


def test_default_shared_breakers_object_is_reused(monkeypatch):
    monkeypatch.setattr(ingest, "_SHARED_BREAKERS", BreakerRegistry())
    reg = _FakeRegistry({"blocked_src": _BlockingSilentPlugin()})
    for _ in range(3):
        ingest.run_discover_for_api(
            None, None, query="engineer", plugin_names=["blocked_src"], dry_run=True, registry=reg
        )
    assert ingest._SHARED_BREAKERS.get("blocked_src").state == "OPEN"


def test_aggregator_forwards_company_to_linkedin_sweep():
    seen: list[str] = []

    class _SweepLI(JobSourcePlugin):
        NAME = "linkedin"
        ENABLED = True

        def discover_jobs(self, query, location="", company="", **kwargs):
            return []

        def stream_global_sweep(self, query, company=""):
            seen.append(company)
            yield "US", 1, []

    agg = JobAggregator(_FakeRegistry({"linkedin": _SweepLI()}))
    agg._stream_linkedin(_SweepLI(), build_intent("engineer", "", "Stripe"), {}, {"discovered": 0})
    assert seen == ["stripe"]


def test_workday_site_prefix_regex_and_retry(monkeypatch):
    job = parse_workday_posting(
        {"title": "Engineer", "externalPath": "/job/Eng_1", "jobReqId": "1"},
        company="Acme",
        tenant="acme",
        site="Careers",
        host="wd99",
    )
    assert job["url"] == "https://acme.wd99.myworkdayjobs.com/Careers/job/Eng_1"

    already_prefixed = parse_workday_posting(
        {"title": "Engineer", "externalPath": "/Careers/job/Eng_2", "jobReqId": "2"},
        company="Acme",
        tenant="acme",
        site="Careers",
        host="wd99",
    )
    assert already_prefixed["url"] == "https://acme.wd99.myworkdayjobs.com/Careers/job/Eng_2"

    attempts = {"n": 0}
    monkeypatch.setattr("cios_search.plugins.direct.plugin.time.sleep", lambda _s: None)

    def handler(req: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(429)
        if attempts["n"] == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"total": 1, "jobPostings": [{"title": "Engineer", "externalPath": "/job/Eng_3", "jobReqId": "3"}]})

    plugin = DirectPlugin(transport=httpx.MockTransport(handler))
    plugin.RATE_LIMIT_SECONDS = 0.0
    jobs = plugin.discover_jobs(
        "engineer", company="Acme", workday={"tenant": "acme", "site": "Careers", "host": "wd99"}
    )
    assert attempts["n"] == 3
    assert len(jobs) == 1
    assert jobs[0]["url"] == "https://acme.wd99.myworkdayjobs.com/Careers/job/Eng_3"


def test_amazon_sends_sort_recent():
    seen_params: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen_params.update(dict(req.url.params))
        return httpx.Response(200, json={"jobs": [], "hits": 0})

    plugin = DirectPlugin(transport=httpx.MockTransport(handler))
    plugin.RATE_LIMIT_SECONDS = 0.0
    plugin.discover_jobs("software engineer", company="Amazon")
    assert seen_params.get("sort") == "recent"


def test_bayt_keywords_param_and_403_html_fallback():
    calls: list[tuple[str, str | None]] = []
    html = (
        '<li class="has-pointer-d"><a href="/en/uae/jobs/python-dev-123456/">Python Dev</a>'
        '<span class="t-org">Acme</span><span class="jbLoc">Dubai</span></li>'
    )

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.url.path, req.url.params.get("keywords")))
        if "api/search" in req.url.path:
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(200, text=html)

    plugin = BaytPlugin(transport=httpx.MockTransport(handler))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("python dev", location="Dubai")
    assert len(calls) == 2
    assert all(kw == "python dev" for _p, kw in calls)
    assert len(jobs) == 1
    assert jobs[0]["external_id"] == "123456"


def test_bayt_cloudflare_markers_narrowed():
    assert "cloudflare" not in _CLOUDFLARE_CHALLENGE_MARKERS
    assert "cf-ray" not in _CLOUDFLARE_CHALLENGE_MARKERS
    assert "cf-challenge" in _CLOUDFLARE_CHALLENGE_MARKERS
    assert "just a moment" in _CLOUDFLARE_CHALLENGE_MARKERS


def test_lever_ats_response_has_jobs_rejects_error_dict():
    assert ats_response_has_jobs("lever", {"ok": False, "error": "Not found"}) is False
    assert ats_response_has_jobs("lever", {}) is False
    assert ats_response_has_jobs("lever", []) is False
    assert ats_response_has_jobs("lever", [{"id": "1", "text": "Engineer"}]) is True


def test_any_word_matching_and_field_fallbacks():
    assert arbeitnow_matches("Software Engineer", ["software", "developer"]) is True
    assert remoteok_matches("Software Engineer", ["software", "developer"]) is True

    rok = RemoteOKPlugin().parse_listing({
        "id": "99",
        "position": "Python Engineer",
        "company": "Acme",
        "url": "/remote-jobs/python-99",
        "epoch": 1764000000,
    })
    assert rok is not None
    assert rok["url"] == "https://remoteok.com/remote-jobs/python-99"
    assert rok["posted_at"].startswith("2025-")

    him = HimalayasPlugin().parse_listing({
        "guid": "g1",
        "title": "Backend Engineer",
        "companyName": "Acme",
        "applicationLink": "https://himalayas.app/jobs/g1",
        "excerpt": "Short excerpt description for fallback.",
    })
    assert him is not None
    assert him["description"] == "Short excerpt description for fallback."

    assert idealist_location({"city": "Austin", "stateStr": "TX", "country": "US"}) == "Austin, TX, US"

    gh = parse_greenhouse_job({
        "id": 1,
        "title": "Engineer",
        "company_name": "Acme",
        "location": {"name": "Remote"},
        "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
        "first_published": "2026-01-02T00:00:00Z",
        "updated_at": "2026-06-02T00:00:00Z",
    })
    assert gh["posted_at"].startswith("2026-01-02")


def test_themuse_fallback_safe_inside_running_event_loop():
    plugin = TheMusePlugin()

    async def _fake_fallback(query, location, company=""):
        return [{"title": "Engineer", "source": "themuse"}], False

    plugin._fetch_html_fallback = _fake_fallback  # type: ignore[method-assign]

    async def _run():
        return plugin._fallback("engineer", "", "", "http_403")

    res = asyncio.run(_run())
    assert len(res) == 1
    assert plugin.last_block_reason is None


def test_linkedin_remote_tagged_and_no_html_salary_leak():
    page_html = (
        '<div data-entity-urn="urn:li:jobPosting:1234567890">'
        '<h3 class="base-search-card__title">Backend Engineer</h3>'
        '<h4 class="base-search-card__subtitle">Acme</h4>'
        '<span class="job-search-card__location">Berlin, Germany</span>'
        '<a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/1234567890/"></a>'
        '</div>'
    )
    plugin = LinkedInPlugin(sleep=lambda _s: None)
    jobs = plugin._parse_search_page(page_html, remote_tagged=True)
    assert jobs[0]["remote"] is True

    # Empty description with salary text buried in non-description HTML must NOT leak.
    detail_html = '<html><body><script>var x = "$180,000 - $220,000";</script></body></html>'
    plugin._transport = httpx.MockTransport(lambda req: httpx.Response(200, text=detail_html))
    detail = plugin.fetch_detail({"external_id": "1234567890", "title": "Backend Engineer", "url": "https://www.linkedin.com/jobs/view/1234567890/"})
    assert detail is not None
    assert detail.get("salary_min") is None
    assert detail.get("salary_max") is None


def test_currency_honesty_across_plugins():
    assert has_explicit_usd("$120,000 - $150,000") is True
    assert has_explicit_usd("US$120,000") is True
    assert has_explicit_usd("120,000 USD") is True
    assert has_explicit_usd("CA$120,000 - CA$150,000") is False
    assert has_explicit_usd("A$120,000 - A$150,000") is False
    assert has_explicit_usd("NZ$120,000") is False
    assert has_explicit_usd("CAD $120,000") is False

    rem = RemotivePlugin().parse_listing({
        "id": 1, "title": "Eng", "company_name": "Acme",
        "salary": "CA$120,000 - CA$140,000", "url": "https://remotive.com/1",
    })
    assert rem is not None and rem["salary_currency"] is None

    bi = BuiltInPlugin()._parse_cards(
        '<div data-id="job-card-1"><a data-id="job-card-title" href="/job/1">Engineer</a>'
        '<span data-id="company">Acme</span><span data-id="salary">CA$120,000 - CA$140,000</span></div>'
    )
    assert bi and bi[0]["salary_currency"] is None

    yc = YCombinatorPlugin()._job_from_record({
        "title": "Engineer", "companyName": "Acme", "url": "/companies/acme/jobs/1",
        "salaryRange": "CA$120K - CA$150K",
    })
    assert yc is not None and yc["salary_currency"] is None


def test_scoring_parity_with_job_quality():
    # 1. Proper-subset guard
    assert _role_fuzzy_match("Backend Engineer", "Backend Engineer Payments Fraud") is False
    # 2. k/m/b suffix parsing
    assert _parse_salary_amount("120k") == 120_000.0
    assert _parse_salary_amount("1.5m") == 1_500_000.0
    assert _parse_salary_amount("2b") == 2_000_000_000.0
    # 3. Repost check: status != added ignored, and 90-day sliding window triggers
    now = datetime(2026, 6, 1, tzinfo=UTC)
    ignored = assess_job_quality(
        {"title": "Backend Engineer", "company": "Acme", "location": "Austin", "description": "x" * 200, "posted_at": "2026-05-25"},
        history=[
            {"title": "Backend Engineer", "company": "Acme", "url": "https://a/1", "first_seen_at": "2026-05-01", "status": "added"},
            {"title": "Backend Engineer", "company": "Acme", "url": "https://a/2", "first_seen_at": "2026-05-10", "status": "skipped"},
        ],
        now=now,
    )
    assert "repost-spam" not in ignored["signals"]
    sliding = assess_job_quality(
        {"title": "Backend Engineer", "company": "Acme", "location": "Austin", "description": "x" * 200, "posted_at": "2026-05-25"},
        history=[
            {"title": "Backend Engineer", "company": "Acme", "url": "https://a/1", "first_seen_at": "2025-11-01", "status": "added"},
            {"title": "Backend Engineer", "company": "Acme", "url": "https://a/2", "first_seen_at": "2026-05-01", "status": "added"},
            {"title": "Backend Engineer", "company": "Acme", "url": "https://a/3", "first_seen_at": "2026-05-20", "status": "added"},
        ],
        now=now,
    )
    assert "repost-spam" in sliding["signals"]
    # 4. City stopword parity (Berlin/London stripped; specialty token "payments" kept)
    assert _role_fuzzy_match("Backend Payments Engineer Berlin", "Backend Payments Engineer London") is True
    # 5. Trusted-source exemption
    trusted = assess_job_quality(
        {"source": "greenhouse", "title": "Backend Engineer", "company": "", "location": "Austin", "description": "x" * 200, "posted_at": "2026-05-25"},
        now=now,
    )
    assert "no-company-info" not in trusted["signals"]
