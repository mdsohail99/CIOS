"""Gated-plugin tests — fixture-based, no network.

LinkedIn is ENABLED at the owner's explicit decision on 2026-11-30
(guest endpoints only, no login, no CAPTCHA bypass). The other five
formerly-gated plugins (Naukri, Bayt, TheMuse, BuiltIn, YCombinator)
plus Idealist were ENABLED by owner decision on 2026-11-30 ("Don't
disable, enable all — let's test them and see where they fail"):
every test below proves an instance with ``ENABLED = False`` makes
no HTTP request (a MockTransport that raises if called) and that an
enabled instance parses fixtures and reports blocks honestly.

Naukri and Bayt were DISABLED again 2026-12-01 on the old CIOS
agent's exact verdicts (Naukri never worked reliably; Bayt
headed-only, desktop-only once Tauri exists).

All HTTP is faked with httpx.MockTransport; no live request is made.
"""
from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from cios_search.plugins.bayt.plugin import PLUGIN as BAYT_PLUGIN
from cios_search.plugins.bayt.plugin import BaytPlugin
from cios_search.plugins.builtin.plugin import PLUGIN as BUILTIN_PLUGIN
from cios_search.plugins.builtin.plugin import BuiltInPlugin
from cios_search.plugins.idealist.plugin import PLUGIN as IDEALIST_PLUGIN
from cios_search.plugins.idealist.plugin import IdealistPlugin
from cios_search.plugins.linkedin.plugin import (
    PLUGIN as LINKEDIN_PLUGIN,
)
from cios_search.plugins.linkedin.plugin import (
    LinkedInPlugin,
    expand_titles,
)
from cios_search.plugins.themuse.plugin import (
    PLUGIN as THEMUSE_PLUGIN,
)
from cios_search.plugins.themuse.plugin import (
    TheMusePlugin,
    _parse_category_html,
    _parse_muse_posted_date,
    category_for_query,
)
from cios_search.plugins.ycombinator.plugin import (
    PLUGIN as YC_PLUGIN,
)
from cios_search.plugins.ycombinator.plugin import (
    YCombinatorPlugin,
)

JOB_KEYS = {"source", "external_id", "content_hash", "title", "company",
            "location", "remote", "job_type", "industry", "salary_min",
            "salary_max", "pay_period", "salary_currency", "description",
            "posted_at", "url"}


def _raising_transport() -> httpx.MockTransport:
    """Fails the test if any HTTP request is attempted."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"HTTP request attempted while disabled: {request.url}")

    return httpx.MockTransport(handler)


def _json_transport(payload, status: int = 200):
    return httpx.MockTransport(
        lambda request: httpx.Response(status, json=payload))


def _text_transport(text: str, status: int = 200):
    return httpx.MockTransport(
        lambda request: httpx.Response(status, text=text))


def _assert_job_shape(job: dict, source: str) -> None:
    assert JOB_KEYS <= set(job), f"missing keys: {JOB_KEYS - set(job)}"
    assert job["source"] == source
    assert isinstance(job["external_id"], str) and job["external_id"]
    assert isinstance(job["content_hash"], str) and len(job["content_hash"]) == 64
    assert isinstance(job["title"], str) and job["title"]
    assert isinstance(job["remote"], bool)
    assert isinstance(job["description"], str)
    assert isinstance(job["posted_at"], str)
    assert isinstance(job["url"], str) and job["url"]


# ---------------------------------------------------------------------------
# Shared enabled contract for HTTP job-board plugins.
# Bayt is handled separately via the headed local browser profile.
# ---------------------------------------------------------------------------

GATED = [
    (TheMusePlugin, THEMUSE_PLUGIN, "themuse", "E", ["US"], 20),
    (BuiltInPlugin, BUILTIN_PLUGIN, "builtin", "E", ["US"], 20),
    (YCombinatorPlugin, YC_PLUGIN, "ycombinator", "E", ["global"], 20),
    (IdealistPlugin, IDEALIST_PLUGIN, "idealist", "C", ["US"], 20),
]


@pytest.mark.parametrize("cls,plugin,name,tier,regions,priority", GATED)
def test_gated_plugin_metadata(cls, plugin, name, tier, regions, priority):
    assert plugin is cls
    assert cls.NAME == name
    assert cls.VERSION == "1.0.0"
    assert cls.TIER == tier
    assert cls.REGIONS == regions
    assert cls.PRIORITY == priority
    assert cls.ENABLED is True


@pytest.mark.parametrize("cls,plugin,name", [
    (BaytPlugin, BAYT_PLUGIN, "bayt"),
])
def test_disabled_plugins_old_agent_verdicts(cls, plugin, name):
    """Bayt is headed-only (headless Cloudflare-blocked; a visible headed
    Chrome window on a desktop returned 18-30 listings) and stays disabled
    by default for headless runs."""
    assert plugin is cls
    assert cls.NAME == name
    assert cls.ENABLED is False


@pytest.mark.parametrize("cls,plugin,name,tier,regions,priority", GATED)
def test_gated_plugin_instance_disabled_makes_no_http_request(
        cls, plugin, name, tier, regions, priority, monkeypatch):
    """Instance-level disable still works: an instance with
    ``ENABLED = False`` returns [] and the transport (which raises
    on any request) is never touched."""
    monkeypatch.delenv("IDEALIST_APP_ID", raising=False)
    monkeypatch.delenv("IDEALIST_SEARCH_KEY", raising=False)
    monkeypatch.delenv("THEMUSE_API_KEY", raising=False)
    instance = cls(transport=_raising_transport())
    instance.ENABLED = False
    assert instance.discover_jobs("software engineer", location="Perth") == []
    assert instance.fetch_detail({"url": "https://example.com/jobs/1"}) in (None, {})
    assert instance.health_check()["ok"] is False


# ---------------------------------------------------------------------------
# Bayt
# ---------------------------------------------------------------------------

_BAYT_PAYLOAD = {"jobs": [{
    "id": "bayt-1", "title": "Civil Engineer", "company": "BuildCo",
    "location": "Dubai, UAE",
    "url": "https://www.bayt.com/en/job/civil-engineer-123",
    "description": "Build things.", "postedDate": "2026-11-27T00:00:00Z",
}]}

_BAYT_HTML = """
<div class="job-card"><a href="/en/job/civil-engineer-999">Civil Engineer</a>
<h2>Civil Engineer</h2><span class="company">BuildCo</span>
<span class="location">Dubai, UAE</span>
<time datetime="2026-11-27T00:00:00Z"></time></div>
"""


def test_bayt_json_happy_path():
    plugin = BaytPlugin(transport=_json_transport(_BAYT_PAYLOAD))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("civil engineer", location="Dubai")
    assert len(jobs) == 1
    _assert_job_shape(jobs[0], "bayt")
    assert jobs[0]["external_id"] == "bayt-1"
    assert jobs[0]["company"] == "BuildCo"
    assert jobs[0]["posted_at"] == "2026-11-27T00:00:00+00:00"
    assert plugin.last_block_reason is None


def test_bayt_html_card_fallback():
    """Empty JSON API -> HTTP HTML card parse fallback."""
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "api/search" in str(request.url):
            return httpx.Response(200, json={"jobs": []})
        return httpx.Response(200, text=_BAYT_HTML)

    plugin = BaytPlugin(transport=httpx.MockTransport(handler))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("civil engineer", location="Dubai")
    assert len(jobs) == 1
    _assert_job_shape(jobs[0], "bayt")
    assert jobs[0]["title"] == "Civil Engineer"
    assert jobs[0]["company"] == "BuildCo"
    assert jobs[0]["url"] == "https://www.bayt.com/en/job/civil-engineer-999"
    assert len(seen_urls) == 2


def test_bayt_403_cloudflare_block():
    plugin = BaytPlugin(transport=_text_transport(
        "<html>Attention Required! | Cloudflare</html>", status=403))
    plugin.ENABLED = True
    assert plugin.discover_jobs("civil engineer") == []
    assert plugin.last_block_reason == "cloudflare_blocked"


# ---------------------------------------------------------------------------
# TheMuse
# ---------------------------------------------------------------------------

_THEMUSE_PAYLOAD = {"results": [{
    "id": "muse-1", "name": "Software Engineer",
    "company": {"name": "Acme"}, "locations": [{"name": "New York, NY"}],
    "refs": {"landing_page": "https://www.themuse.com/jobs/acme/software-engineer"},
    "contents": "<p>Build things.</p>",
    "publication_date": "2026-11-26T00:00:00Z",
    "type": "Full Time", "categories": [{"name": "Engineering"}],
}]}


def test_themuse_happy_path(monkeypatch):
    monkeypatch.delenv("THEMUSE_API_KEY", raising=False)
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = "authorization" in request.headers
        return httpx.Response(200, json=_THEMUSE_PAYLOAD)

    plugin = TheMusePlugin(transport=httpx.MockTransport(handler))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("software engineer", location="New York")
    assert len(jobs) == 1
    _assert_job_shape(jobs[0], "themuse")
    assert jobs[0]["external_id"] == "muse-1"
    assert jobs[0]["industry"] == "Engineering"
    assert jobs[0]["job_type"] == "full-time"
    assert jobs[0]["description"] == "Build things."
    assert seen["url"].startswith("https://www.themuse.com/api/public/jobs")
    assert seen["auth"] is False  # no key in env -> called without one
    assert plugin.last_block_reason is None


def test_themuse_api_key_header(monkeypatch):
    monkeypatch.setenv("THEMUSE_API_KEY", "test-key-123")
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["muse_key"] = request.headers.get("x-muse-api-key")
        seen["api_key_param"] = request.url.params.get("api_key")
        return httpx.Response(200, json=_THEMUSE_PAYLOAD)

    plugin = TheMusePlugin(transport=httpx.MockTransport(handler))
    plugin.ENABLED = True
    plugin.discover_jobs("software engineer")
    assert seen["auth"] is None
    assert seen["muse_key"] == "test-key-123"
    assert seen["api_key_param"] == "test-key-123"


def test_themuse_403_cloudflare_block(monkeypatch):
    plugin = TheMusePlugin(transport=_text_transport(
        "<html>Attention Required! | Cloudflare</html>", status=403))
    plugin.ENABLED = True
    # Stub the Playwright fallback (blocked, no jobs) so this test
    # stays offline and deterministic — the real browser launch is
    # covered by the live dry-run, not the unit suite.
    async def _blocked(*args, **kwargs):
        return [], True
    monkeypatch.setattr(plugin, "_fetch_html_fallback", _blocked)
    assert plugin.discover_jobs("software engineer") == []
    assert plugin.last_block_reason == "cloudflare_blocked"


def test_themuse_api_block_falls_back_to_category(monkeypatch):
    """The Playwright category fallback runs when the API is blocked
    and returns its jobs with the block cleared (old CIOS build:
    9 jobs recovered this way after a Cloudflare 403)."""
    plugin = TheMusePlugin(transport=_text_transport(
        "<html>Attention Required! | Cloudflare</html>", status=403))
    plugin.ENABLED = True
    fallback_jobs = [{
        "source": "themuse", "external_id": "acme/software-engineer",
        "content_hash": "x" * 64, "title": "Software Engineer",
        "company": "Acme", "location": "New York, NY", "remote": False,
        "job_type": None, "industry": None, "salary_min": None,
        "salary_max": None, "pay_period": None, "salary_currency": None,
        "description": "", "posted_at": "", "url": "https://www.themuse.com/jobs/acme/software-engineer",
    }]

    async def _recovered(*args, **kwargs):
        return fallback_jobs, False
    monkeypatch.setattr(plugin, "_fetch_html_fallback", _recovered)
    jobs = plugin.discover_jobs("software engineer")
    assert jobs == fallback_jobs
    assert plugin.last_block_reason is None


def test_themuse_category_for_query():
    assert category_for_query("software engineer") == "software-engineering"
    assert category_for_query("Data Scientist") == "data-science"
    assert category_for_query("ux designer") == "design"
    assert category_for_query("product manager") == "product"
    assert category_for_query("marketing lead") == "marketing"
    assert category_for_query("account executive") == "sales"
    assert category_for_query("devops engineer") == "it"
    assert category_for_query("") == "software-engineering"


def test_themuse_parse_category_html():
    html_text = """
    <h2><a href="/jobs/zillow/senior-manager-engineering">Senior Manager, Engineering</a></h2>
    <p>At <a href="/profiles/zillow">Zillow</a> - Seattle, WA</p>
    <p>Posted on Nov 24</p>
    <a href="/jobs/zillow/senior-manager-engineering">View job</a>
    <h2><a href="/jobs/acme/software-engineer">Software Engineer</a></h2>
    <p>At <a href="/profiles/acme">Acme</a> - Remote</p>
    <p>Posted on Dec 1</p>
    <a href="/jobs/acme/software-engineer">View job</a>
    """
    jobs = _parse_category_html(html_text, query="software engineer")
    assert [j["external_id"] for j in jobs] == [
        "zillow/senior-manager-engineering", "acme/software-engineer"]
    assert jobs[0]["company"] == "Zillow"
    assert jobs[0]["location"] == "Seattle, WA"
    assert jobs[0]["posted_at"].startswith("2026-11-24T00:00:00")
    assert jobs[0]["url"] == (
        "https://www.themuse.com/jobs/zillow/senior-manager-engineering")
    assert jobs[1]["remote"] is True
    assert jobs[1]["posted_at"].startswith("2026-12-01T00:00:00")


def test_themuse_parse_muse_posted_date():
    assert _parse_muse_posted_date("Nov 24", now=datetime(
        2026, 12, 1, tzinfo=UTC)) == "2026-11-24T00:00:00+00:00"
    # A future-dated month rolls back a year.
    assert _parse_muse_posted_date("Dec 15", now=datetime(
        2026, 12, 1, tzinfo=UTC)) == "2025-12-15T00:00:00+00:00"
    assert _parse_muse_posted_date("") == ""
    assert _parse_muse_posted_date("not a date") == ""


# ---------------------------------------------------------------------------
# BuiltIn
# ---------------------------------------------------------------------------

_BUILTIN_HTML = """
<div id="job-card-12345"><a href="/job/software-engineer-12345">Software Engineer</a>
<span class="company">Acme</span><span class="location">Austin, TX</span>
<time datetime="2026-11-25T00:00:00Z"></time></div>
<div id="job-card-12346"><a href="/job/data-analyst-12346">Data Analyst</a>
<span class="company">DataCo</span><span class="location">Remote</span>
<time datetime="2026-11-24T00:00:00Z"></time></div>
"""


def test_builtin_happy_path():
    plugin = BuiltInPlugin(transport=_text_transport(_BUILTIN_HTML))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("software engineer", location="Austin")
    assert len(jobs) == 2
    _assert_job_shape(jobs[0], "builtin")
    assert jobs[0]["external_id"] == "12345"
    assert jobs[0]["title"] == "Software Engineer"
    assert jobs[0]["company"] == "Acme"
    assert jobs[0]["url"] == "https://builtin.com/job/software-engineer-12345"
    assert jobs[0]["posted_at"] == "2026-11-25T00:00:00+00:00"
    assert jobs[1]["remote"] is True
    assert plugin.last_block_reason is None


def test_builtin_429_block():
    plugin = BuiltInPlugin(transport=_text_transport("slow down", status=429))
    plugin.ENABLED = True
    assert plugin.discover_jobs("software engineer") == []
    assert plugin.last_block_reason == "http_429"


def test_builtin_403_cloudflare_block():
    plugin = BuiltInPlugin(transport=_text_transport(
        "<html>Attention Required! | Cloudflare</html>", status=403))
    plugin.ENABLED = True
    assert plugin.discover_jobs("software engineer") == []
    assert plugin.last_block_reason == "cloudflare_blocked"


# Live card markup (verified 2026-11-30): the first <a> is the
# company-logo image link (empty text); the title anchor carries
# data-id="job-card-title", the company anchor
# data-id="company-title", the location follows the fa-location-dot
# icon, and the posted date is "Reposted 7 Hours Ago" text (no
# <time> element). The old parser took the first <a> as the title,
# stripped to empty, and skipped every card.
_BUILTIN_LIVE_HTML = """
<div id="job-card-11031612" data-id="job-card" class="job-bounded-responsive">
<div class="left-side-tile-item-1"><a href="/company/boeing" target="_blank"><picture><img data-id="company-img" src="https://cdn.builtin.com/logo.png" alt="Boeing Logo" /></picture></a></div>
<div class="left-side-tile-item-2"><a href="/company/boeing" target="_blank" data-id="company-title"><span>Boeing</span></a></div>
<div class="left-side-tile-item-3"><h2><a href="/job/associate-missions-systems-software-engineer-embedded/11031612" target="_blank" data-id="job-card-title">Associate Missions Systems Software Engineer - Embedded</a></h2></div>
<span>Reposted 7 Hours Ago</span><span>In-Office</span>
<div><i class="fa-regular fa-location-dot"></i><div><span class="font-barlow text-gray-04">Berkeley, MO, USA</span></div></div>
<span>99K-135K Annually</span><span>Junior</span>
</div>
"""


def test_builtin_live_card_shape():
    plugin = BuiltInPlugin(transport=_text_transport(_BUILTIN_LIVE_HTML))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("software engineer", location="Berkeley")
    assert len(jobs) == 1
    job = jobs[0]
    _assert_job_shape(job, "builtin")
    assert job["external_id"] == "11031612"
    assert job["title"] == ("Associate Missions Systems Software Engineer "
                            "- Embedded")
    assert job["company"] == "Boeing"
    assert job["location"] == "Berkeley, MO, USA"
    assert job["url"] == ("https://builtin.com/job/associate-missions-"
                          "systems-software-engineer-embedded/11031612")
    assert job["posted_at"] != ""  # "Reposted 7 Hours Ago" -> a date
    assert job["salary_min"] == 99000.0
    assert job["salary_max"] == 135000.0
    assert job["pay_period"] == "year"
    assert plugin.last_block_reason is None


# ---------------------------------------------------------------------------
# YCombinator
# ---------------------------------------------------------------------------

_YC_HTML = """
<a href="/companies/acme/jobs/software-engineer-abc123">Software Engineer</a>
<div>Acme • S24 • 2 days ago • $120,000 - $150,000 • San Francisco, CA</div>
<a href="/companies/beta/jobs/designer-def456">Product Designer</a>
<div>Beta • W25 • 5 days ago • Remote</div>
"""


def test_ycombinator_happy_path():
    plugin = YCombinatorPlugin(transport=_text_transport(_YC_HTML))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("software engineer")
    assert len(jobs) == 1
    _assert_job_shape(jobs[0], "ycombinator")
    assert jobs[0]["external_id"] == "companies/acme/jobs/software-engineer-abc123"
    assert jobs[0]["company"] == "Acme"
    assert jobs[0]["location"] == "San Francisco, CA"
    assert jobs[0]["salary_min"] == 120000.0
    assert jobs[0]["salary_max"] == 150000.0
    assert jobs[0]["salary_currency"] == "USD"
    assert jobs[0]["posted_at"] != ""
    assert plugin.last_block_reason is None


def test_ycombinator_403_block():
    plugin = YCombinatorPlugin(transport=_text_transport("forbidden", status=403))
    plugin.ENABLED = True
    assert plugin.discover_jobs("software engineer") == []
    assert plugin.last_block_reason == "http_403"


# Live page shape (verified 2026-11-30): each job is an embedded JSON
# object in the HTML (HTML-escaped). The old "•"-split parse read
# company as "Full-time" and location as "Engineering" from the
# current markup. Legacy link markup still falls back to the old
# parse (see test_ycombinator_happy_path).
_YC_JSON_HTML = """
<html><head><title>Find the best startup jobs | Y Combinator</title></head><body>
<script>window.__DATA__ = [{&quot;id&quot;:43788,&quot;title&quot;:&quot;Senior Software Engineer &quot;,&quot;url&quot;:&quot;/companies/beacons/jobs/BILGLqv-senior-software-engineer&quot;,&quot;location&quot;:&quot;San Francisco / New York, NY, US&quot;,&quot;type&quot;:&quot;Full-time&quot;,&quot;role&quot;:&quot;eng&quot;,&quot;prettyRole&quot;:&quot;Engineering&quot;,&quot;salaryRange&quot;:&quot;$180K - $235K&quot;,&quot;companyName&quot;:&quot;Beacons&quot;,&quot;companyBatchName&quot;:&quot;S19&quot;,&quot;createdAt&quot;:&quot;8 months&quot;,&quot;lastActive&quot;:&quot;2 days&quot;},{&quot;id&quot;:92364,&quot;title&quot;:&quot;Product Designer&quot;,&quot;url&quot;:&quot;/companies/metriport/jobs/XYZ-product-designer&quot;,&quot;location&quot;:&quot;Remote&quot;,&quot;type&quot;:&quot;Contract&quot;,&quot;salaryRange&quot;:&quot;&quot;,&quot;companyName&quot;:&quot;Metriport&quot;,&quot;createdAt&quot;:&quot;almost 3 years&quot;,&quot;lastActive&quot;:&quot;7 days&quot;}];</script>
</body></html>
"""


def test_ycombinator_embedded_json_shape():
    plugin = YCombinatorPlugin(transport=_text_transport(_YC_JSON_HTML))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("software engineer")
    assert len(jobs) == 1  # "Product Designer" does not match
    job = jobs[0]
    _assert_job_shape(job, "ycombinator")
    assert job["external_id"] == "companies/beacons/jobs/BILGLqv-senior-software-engineer"
    assert job["title"] == "Senior Software Engineer"
    assert job["company"] == "Beacons"
    assert job["location"] == "San Francisco / New York, NY, US"
    assert job["job_type"] == "full-time"
    assert job["salary_min"] == 180000.0
    assert job["salary_max"] == 235000.0
    assert job["salary_currency"] == "USD"
    assert job["posted_at"] != ""  # lastActive "2 days" -> a date
    assert job["url"] == ("https://www.ycombinator.com/companies/beacons/"
                          "jobs/BILGLqv-senior-software-engineer")
    assert plugin.last_block_reason is None


def test_ycombinator_embedded_json_any_word_filter():
    """Any-word query filter (aligned with the aggregator): a whole-
    query substring filter would drop "Software Engineer" for the
    query "software developer"."""
    plugin = YCombinatorPlugin(transport=_text_transport(_YC_JSON_HTML))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("software developer")
    assert len(jobs) == 1
    assert jobs[0]["title"] == "Senior Software Engineer"


# ---------------------------------------------------------------------------
# Idealist
# ---------------------------------------------------------------------------

_IDEALIST_PAYLOAD = {"hits": [{
    "objectID": "obj1", "title": "Program Manager",
    "company": "Nonprofit Org", "location": "New York, NY",
    "url": "https://www.idealist.org/jobs/obj1",
    "posted_date": "2026-11-26T00:00:00Z",
}]}


def test_idealist_happy_path(monkeypatch):
    monkeypatch.setenv("IDEALIST_APP_ID", "test-app")
    monkeypatch.setenv("IDEALIST_SEARCH_KEY", "test-key")
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content.decode()
        seen["app_id"] = request.headers.get("x-algolia-application-id")
        return httpx.Response(200, json=_IDEALIST_PAYLOAD)

    plugin = IdealistPlugin(transport=httpx.MockTransport(handler))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("program manager", location="New York")
    assert len(jobs) == 1
    _assert_job_shape(jobs[0], "idealist")
    assert jobs[0]["external_id"] == "obj1"
    assert jobs[0]["company"] == "Nonprofit Org"
    assert jobs[0]["posted_at"] == "2026-11-26T00:00:00+00:00"
    assert seen["url"] == ("https://test-app-dsn.algolia.net/"
                           "1/indexes/idealist7-production/query")
    assert "filters=type%3AJOB" in seen["body"]
    assert seen["app_id"] == "test-app"
    assert plugin.last_block_reason is None


def test_idealist_defaults_are_old_build_credentials(monkeypatch):
    """Old CIOS agent's exact answers 2026-12-01: the defaults are the
    public client-side Algolia credentials from Idealist's own page
    HTML — App ID NSV3AUESS7, the 32-char search-only key (NOT the
    22-char page key that 403s), index idealist7-production. Env vars
    IDEALIST_APP_ID / IDEALIST_SEARCH_KEY still override."""
    monkeypatch.delenv("IDEALIST_APP_ID", raising=False)
    monkeypatch.delenv("IDEALIST_SEARCH_KEY", raising=False)
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"hits": []})

    plugin = IdealistPlugin(transport=httpx.MockTransport(handler))
    plugin.ENABLED = True
    assert plugin.discover_jobs("program manager") == []
    assert plugin.last_block_reason is None
    assert len(seen) == 1
    # httpx lowercases the host in the URL.
    assert "nsv3auess7-dsn.algolia.net" in str(seen[0].url)
    assert "idealist7-production" in str(seen[0].url)
    assert seen[0].headers["x-algolia-api-key"] == (
        "c2730ea10ab82787f2f3cc961e8c1e06")


def test_idealist_no_credentials_is_impossible(monkeypatch):
    """With the env absent the defaults are used, so a request IS
    attempted (and a transport failure is a request error, never
    "missing_credentials")."""
    monkeypatch.delenv("IDEALIST_APP_ID", raising=False)
    monkeypatch.delenv("IDEALIST_SEARCH_KEY", raising=False)

    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    plugin = IdealistPlugin(transport=httpx.MockTransport(handler))
    plugin.ENABLED = True
    assert plugin.discover_jobs("program manager") == []
    assert plugin.last_block_reason == "request_error"


def test_idealist_403_block(monkeypatch):
    monkeypatch.setenv("IDEALIST_APP_ID", "test-app")
    monkeypatch.setenv("IDEALIST_SEARCH_KEY", "test-key")
    plugin = IdealistPlugin(transport=_text_transport("forbidden", status=403))
    plugin.ENABLED = True
    assert plugin.discover_jobs("program manager") == []
    assert plugin.last_block_reason == "http_403"


# Live Algolia hit shape (verified 2026-11-30): ``name`` (not
# ``title``), ``orgName`` (not ``company``), ``url`` as a locale dict,
# ``published`` as epoch seconds, location split into city/state/
# country, ``jobType`` as a list, salary as salaryMinimum/Maximum/
# Currency/Period. The old parser read title/company/string-url and
# dropped 100% of live hits.
_IDEALIST_LIVE_PAYLOAD = {"hits": [{
    "objectID": "63e12d0124e046ce8e09fbf190fe4f69",
    "type": "JOB",
    "name": "Legislative & Advocacy Strategist, Proportional Representation",
    "locale": "en",
    "orgName": "Protect Democracy",
    "orgUrl": {"en": "/en/nonprofit/12de6236909c4656a3d8f0eee30ddabc-protect-democracy-washington"},
    "url": {"en": "/en/nonprofit-job/ecec7eadf7374f948a2c26e87702a164-legislative-advocacy-strategist-proportional-representation-protect-democracy-washington",
            "es": "/es/ong-empleo/ecec7eadf7374f948a2c26e87702a164-legislative-advocacy-strategist-proportional-representation-protect-democracy-washington"},
    "city": "Washington", "state": "DC", "country": "US",
    "locationType": "HYBRID",
    "jobType": ["FULL_TIME"],
    "salaryMinimum": 141100.00, "salaryMaximum": 179000.00,
    "salaryCurrency": "USD", "salaryPeriod": "YEAR",
    "published": 1795572030,
    "description": "Build things for democracy.",
}]}


def test_idealist_live_hit_shape(monkeypatch):
    monkeypatch.setenv("IDEALIST_APP_ID", "test-app")
    monkeypatch.setenv("IDEALIST_SEARCH_KEY", "test-key")
    plugin = IdealistPlugin(transport=_json_transport(_IDEALIST_LIVE_PAYLOAD))
    plugin.ENABLED = True
    jobs = plugin.discover_jobs("advocacy strategist", location="Washington")
    assert len(jobs) == 1
    job = jobs[0]
    _assert_job_shape(job, "idealist")
    assert job["title"] == ("Legislative & Advocacy Strategist, "
                            "Proportional Representation")
    assert job["company"] == "Protect Democracy"
    assert job["url"] == ("https://www.idealist.org/en/nonprofit-job/"
                          "ecec7eadf7374f948a2c26e87702a164-legislative-advocacy-"
                          "strategist-proportional-representation-protect-"
                          "democracy-washington")
    assert job["location"] == "Washington, DC, US"
    assert job["job_type"] == "full-time"
    assert job["salary_min"] == 141100.0
    assert job["salary_max"] == 179000.0
    assert job["salary_currency"] == "USD"
    assert job["pay_period"] == "year"
    assert job["posted_at"] != ""  # epoch 1795572030 -> a real date
    assert job["description"] == "Build things for democracy."
    assert plugin.last_block_reason is None


def test_idealist_live_hit_shape_parse_direct():
    """parse_listing alone, on the live shape (no HTTP at all)."""
    plugin = IdealistPlugin()
    job = plugin.parse_listing(_IDEALIST_LIVE_PAYLOAD["hits"][0])
    assert job is not None
    assert job["title"].startswith("Legislative")
    assert job["company"] == "Protect Democracy"
    assert job["url"].startswith("https://www.idealist.org/en/nonprofit-job/")
    # Legacy shape (title/company/string url) still parses.
    legacy = plugin.parse_listing(_IDEALIST_PAYLOAD["hits"][0])
    assert legacy is not None
    assert legacy["title"] == "Program Manager"
    assert legacy["company"] == "Nonprofit Org"


# ---------------------------------------------------------------------------
# LinkedIn — enabled at the owner's explicit decision (2026-11-30)
# ---------------------------------------------------------------------------

_LINKEDIN_CARD = """
<li data-entity-urn="urn:li:jobPosting:{job_id}">
<h3 class="base-search-card__title">{title}</h3>
<h4 class="base-search-card__subtitle">{company}</h4>
<span class="job-search-card__location">{location}</span>
<a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/{slug}-{job_id}/">view</a>
<time datetime="2026-11-28T00:00:00Z">2 days ago</time>
</li>
"""

_LINKEDIN_PAGE = (
    _LINKEDIN_CARD.format(job_id="1111111111", title="Software Engineer",
                          company="Acme Corp", location="Perth, Western Australia",
                          slug="software-engineer-at-acme-corp")
    + _LINKEDIN_CARD.format(job_id="2222222222", title="Data Analyst",
                            company="DataCo", location="Sydney, New South Wales",
                            slug="data-analyst-at-dataco")
)

_LINKEDIN_DETAIL = """
<div class="show-more-less-html__markup"><p>Build things &amp; ship them.</p></div>
"""


def test_linkedin_is_enabled():
    assert LinkedInPlugin.ENABLED is True
    assert LINKEDIN_PLUGIN is LinkedInPlugin
    assert LinkedInPlugin.NAME == "linkedin"
    assert LinkedInPlugin.VERSION == "1.0.0"
    assert LinkedInPlugin.TIER == "D"
    assert LinkedInPlugin.REGIONS == ["global"]
    assert LinkedInPlugin.PRIORITY == 10


def test_linkedin_expand_titles():
    assert expand_titles("junior mechanical engineer") == [
        "junior mechanical engineer",
        "Mechanical Engineer",
        "Graduate Mechanical Engineer",
        "Mechanical Design Engineer",
    ]
    assert expand_titles("engineer") == ["engineer"]
    assert len(expand_titles("")) == 30


def test_linkedin_happy_path_card_parse():
    plugin = LinkedInPlugin(transport=_text_transport(_LINKEDIN_PAGE),
                            sleep=lambda s: None)
    jobs = plugin.discover_jobs("engineer", location="Perth")
    assert len(jobs) == 2
    _assert_job_shape(jobs[0], "linkedin")
    assert jobs[0]["external_id"] == "1111111111"
    assert jobs[0]["title"] == "Software Engineer"
    assert jobs[0]["company"] == "Acme Corp"
    assert jobs[0]["location"] == "Perth, Western Australia"
    assert jobs[0]["url"] == ("https://www.linkedin.com/jobs/view/"
                              "software-engineer-at-acme-corp-1111111111/")
    assert jobs[0]["posted_at"] == "2026-11-28T00:00:00+00:00"
    assert jobs[0]["description"] == ""
    assert jobs[0]["salary_min"] is None
    assert jobs[0]["salary_currency"] is None
    assert plugin.last_block_reason is None


def test_linkedin_pagination_step_10_and_early_stop_on_zero_new_ids():
    """Page step is 10 (not 25); a page yielding 0 new ids stops the
    run — start=20 is never requested."""
    starts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        starts.append(int(request.url.params["start"]))
        return httpx.Response(200, text=_LINKEDIN_PAGE)

    plugin = LinkedInPlugin(transport=httpx.MockTransport(handler),
                            sleep=lambda s: None)
    jobs = plugin.discover_jobs("engineer", location="Perth")
    assert len(jobs) == 2
    assert starts == [0, 10]


def test_linkedin_query_params():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.url.params)
        return httpx.Response(200, text=_LINKEDIN_PAGE)

    plugin = LinkedInPlugin(transport=httpx.MockTransport(handler),
                            sleep=lambda s: None)
    plugin.discover_jobs("engineer", location="Remote")
    assert seen["sortBy"] == "R"
    assert seen["f_TPR"] == "r2592000"
    assert seen["f_WT"] == "2"
    assert seen["keywords"] == "engineer"


def test_linkedin_global_geo_id_sweep():
    """Empty location sweeps all 6 curated markets, each returnable
    independently via stream_global_sweep."""
    geo_ids: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        geo_id = int(request.url.params["geoId"])
        geo_ids.append(geo_id)
        card = _LINKEDIN_CARD.format(
            job_id=f"{geo_id}00001", title="Engineer",
            company="SweepCo", location="Anywhere",
            slug="engineer-at-sweepco")
        return httpx.Response(200, text=card)

    plugin = LinkedInPlugin(transport=httpx.MockTransport(handler),
                            sleep=lambda s: None)
    jobs = plugin.discover_jobs("engineer", location="")
    assert len(jobs) == 6
    assert set(geo_ids) == {103644278, 101452733, 101165590,
                            101174742, 102713980, 102454443}

    plugin2 = LinkedInPlugin(transport=httpx.MockTransport(handler),
                             sleep=lambda s: None)
    chunks = list(plugin2.stream_global_sweep("engineer"))
    assert [market for market, _gid, _jobs in chunks] == [
        "US", "AU", "UK", "CA", "IN", "SG"]
    assert all(len(jobs) == 1 for _m, _g, jobs in chunks)


def test_linkedin_sweep_skips_failed_market():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["geoId"] == "101452733":  # AU fails
            return httpx.Response(500, text="boom")
        geo_id = int(request.url.params["geoId"])
        card = _LINKEDIN_CARD.format(
            job_id=f"{geo_id}00001", title="Engineer",
            company="SweepCo", location="Anywhere",
            slug="engineer-at-sweepco")
        return httpx.Response(200, text=card)

    plugin = LinkedInPlugin(transport=httpx.MockTransport(handler),
                            sleep=lambda s: None)
    chunks = list(plugin.stream_global_sweep("engineer"))
    assert [market for market, _gid, _jobs in chunks] == [
        "US", "UK", "CA", "IN", "SG"]  # AU skipped, sweep continues
    assert plugin.last_block_reason == "http_500"


def test_linkedin_fetch_detail_uses_url_id_not_internal_uuid():
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text=_LINKEDIN_DETAIL)

    plugin = LinkedInPlugin(transport=httpx.MockTransport(handler),
                            sleep=lambda s: None)
    listing = {
        "id": "9f3e2a1b-0000-4000-8000-000000000000",
        "external_id": "9f3e2a1b-0000-4000-8000-000000000000",
        "url": "https://www.linkedin.com/jobs/view/"
               "senior-software-engineer-at-acme-4242424242/",
        "title": "Senior Software Engineer", "source": "linkedin",
    }
    detail = plugin.fetch_detail(listing)
    assert detail is not None
    assert detail["description"] == "Build things & ship them."
    assert detail["external_id"] == "4242424242"
    assert len(requested) == 1
    assert "4242424242" in requested[0]
    assert "9f3e2a1b" not in requested[0]
    assert requested[0].endswith("/jobPosting/4242424242")


def test_linkedin_fetch_detail_falls_back_to_linkedin_prefixed_id():
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text=_LINKEDIN_DETAIL)

    plugin = LinkedInPlugin(transport=httpx.MockTransport(handler),
                            sleep=lambda s: None)
    detail = plugin.fetch_detail({"id": "linkedin-4242424242", "url": ""})
    assert detail is not None
    assert detail["external_id"] == "4242424242"
    assert requested[0].endswith("/jobPosting/4242424242")


def test_linkedin_403_block_returns_gathered_and_stops():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url.params.get("start")))
        if request.url.params.get("start") == "10":
            return httpx.Response(
                403, text="<html>Attention Required! | Cloudflare</html>")
        return httpx.Response(200, text=_LINKEDIN_PAGE)

    plugin = LinkedInPlugin(transport=httpx.MockTransport(handler),
                            sleep=lambda s: None)
    jobs = plugin.discover_jobs("engineer", location="Perth")
    assert len(jobs) == 2  # page 0 gathered, page 1 blocked
    assert plugin.last_block_reason == "cloudflare_blocked"
    assert calls == ["0", "10"]  # no retry loop around the block


def test_linkedin_429_retries_then_succeeds():
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] <= 2:
            return httpx.Response(429, text="slow down")
        return httpx.Response(200, text=_LINKEDIN_PAGE)

    plugin = LinkedInPlugin(transport=httpx.MockTransport(handler),
                            sleep=lambda s: None)
    jobs = plugin.discover_jobs("engineer", location="Perth")
    assert len(jobs) == 2
    assert plugin.last_block_reason is None
    assert attempts["n"] == 4  # 3 attempts for page 0 + 1 for page 1


def test_linkedin_disabled_makes_no_http_request():
    plugin = LinkedInPlugin(transport=_raising_transport(),
                            sleep=lambda s: None)
    plugin.ENABLED = False
    assert plugin.discover_jobs("engineer", location="Perth") == []
    assert plugin.fetch_detail({"url": "https://www.linkedin.com/jobs/view/x-4242424242/"}) is None
