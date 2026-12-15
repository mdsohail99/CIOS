"""Fixture-based tests for the Tier A (ATS) + direct plugins.

No network access in any test: HTTP is served by httpx.MockTransport
or tests call the modules' parse helpers directly on fixture dicts.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from cios_search.parsers import content_hash
from cios_search.plugins._common import make_job
from cios_search.plugins.ashby.plugin import AshbyPlugin
from cios_search.plugins.ashby.plugin import parse_job as parse_ashby_job
from cios_search.plugins.direct.plugin import (
    DirectPlugin,
    parse_amazon_job,
    parse_workday_posting,
)
from cios_search.plugins.greenhouse.plugin import (
    GreenhousePlugin,
)
from cios_search.plugins.greenhouse.plugin import (
    parse_job as parse_greenhouse_job,
)
from cios_search.plugins.lever.plugin import LeverPlugin
from cios_search.plugins.lever.plugin import parse_job as parse_lever_job
from cios_search.plugins.smartrecruiters.plugin import (
    SmartRecruitersPlugin,
)
from cios_search.plugins.smartrecruiters.plugin import (
    parse_job as parse_smart_job,
)

SEARCH_ROOT = Path(__file__).resolve().parents[1]
PROBE_PATH = SEARCH_ROOT / "scripts" / "probe_companies.py"


def _load_probe():
    spec = importlib.util.spec_from_file_location("probe_companies", PROBE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

GREENHOUSE_JOB = {
    "id": 1234567,
    "title": "Software Engineer",
    "company_name": "Canva",
    "location": {"name": "Sydney, Australia"},
    "absolute_url": "https://boards.greenhouse.io/canva/jobs/1234567",
    "content": "<p>Build things with Python and React.</p>",
    "updated_at": "2026-11-28T10:00:00Z",
}
GREENHOUSE_PAYLOAD = {"jobs": [GREENHOUSE_JOB, {
    "id": 7654321,
    "title": "Product Manager",
    "company_name": "Canva",
    "location": {"name": "Sydney, Australia"},
    "absolute_url": "https://boards.greenhouse.io/canva/jobs/7654321",
    "content": "<p>Own the roadmap.</p>",
    "updated_at": "2026-11-27T09:00:00Z",
}]}

ASHBY_JOB = {
    "id": "ashby-1",
    "title": "Software Engineer",
    "department": "Engineering",
    "location": "Perth, Australia",
    "jobUrl": "https://jobs.ashbyhq.com/canva/ashby-1",
    "descriptionHtml": "<p>Build software in Perth.</p>",
    "publishedAt": "2026-11-28T08:30:00Z",
    "employmentType": "FullTime",
    "isRemote": False,
    "workplaceType": "Hybrid",
}
ASHBY_PAYLOAD = {"jobs": [ASHBY_JOB, dict(ASHBY_JOB, id="ashby-1"),
                          dict(ASHBY_JOB, id="ashby-2", title="Software Engineer",
                               location="Remote")]}

LEVER_JOB = {
    "id": "lever-9",
    "text": "Senior Software Engineer",
    "categories": {"location": "Sydney", "team": "Engineering",
                   "commitment": "Full-time", "department": "Engineering"},
    "descriptionPlain": "Design and build distributed systems. " * 3,
    "hostedUrl": "https://jobs.lever.co/canva/lever-9",
    "workplaceType": "Hybrid",
    "createdAt": 1795848000000,  # 2026-11-28T06:40:00Z, epoch ms
}
LEVER_PAYLOAD = [LEVER_JOB]

SMART_JOB = {
    "id": "744000164224389",
    "name": "Software Engineer",
    "company": {"identifier": "SEEK", "name": "SEEK"},
    "location": {"city": "Cremorne", "region": "Victoria",
                 "country": "Australia", "remote": False},
    "ref": "https://api.smartrecruiters.com/v1/companies/SEEK/postings/744000164224389",
    "refNumber": "REF7643A",
    "releasedDate": "2026-11-28T11:00:00Z",
    "typeOfEmployment": {"id": "permanent", "label": "Full-time"},
}
SMART_PAYLOAD = {"content": [SMART_JOB], "totalFound": 1}
SMART_DETAIL_PAYLOAD = {
    "id": "744000164224389",
    "applyUrl": "https://jobs.smartrecruiters.com/SEEK/744000164224389-software-engineer?oga=true",
    "jobAd": {"sections": [
        {"title": "About the role",
         "text": "<p>Build software at SEEK in Cremorne.</p>"},
        {"title": "Requirements", "text": "<p>Python and React.</p>"},
    ]},
}

AMAZON_JOB = {
    "job_title": "Software Development Engineer",
    "job_path": "/en/jobs/12345/software-development-engineer",
    "location": "Sydney, Australia",
    "id_icims": "12345",
    "posted_date": "2026-11-28T09:00:00Z",
    "description_short": "Build at scale.",
}
AMAZON_PAYLOAD = {"jobs": [AMAZON_JOB], "hits": 1}

WORKDAY_POSTING = {
    "title": "Software Engineer",
    "externalPath": "/job/Software-Engineer_R-12345-1",
    "locationsText": "Sydney, Australia",
    "postedOn": "Posted 3 Days Ago",
    "bulletFields": ["Full time", "R-12345"],
    "jobReqId": "R-12345",
}
WORKDAY_PAYLOAD = {"total": 1, "jobPostings": [WORKDAY_POSTING]}

COMPANIES = [
    {"name": "Canva", "greenhouse": "canva", "lever": "canva"},
    {"name": "SEEK", "smartrecruiters": "SEEK"},
    {"name": "Acme", "ashby": "acme"},
]


def _transport(handler):
    return httpx.MockTransport(handler)


def _plugin(cls, handler):
    plugin = cls(transport=_transport(handler))
    plugin.RATE_LIMIT_SECONDS = 0.0  # no sleeps in tests
    return plugin


def _json_response(payload, status=200):
    return httpx.Response(status, json=payload)


# ---------------------------------------------------------------------------
# Greenhouse
# ---------------------------------------------------------------------------

def test_greenhouse_parse_happy_path():
    job = parse_greenhouse_job(GREENHOUSE_JOB)
    assert job["source"] == "greenhouse"
    assert job["external_id"] == "1234567"
    assert job["title"] == "Software Engineer"
    assert job["company"] == "Canva"  # company_name field in the payload
    assert job["location"] == "Sydney, Australia"
    assert job["description"] == "Build things with Python and React."
    assert job["url"] == "https://boards.greenhouse.io/canva/jobs/1234567"
    assert job["posted_at"].startswith("2026-11-28T10:00:00")
    assert job["salary_currency"] == "AUD"
    assert job["salary_min"] is None and job["salary_max"] is None
    assert job["pay_period"] is None
    assert job["industry"] == "software"
    assert job["remote"] is False
    assert job["content_hash"] == content_hash(
        "Software Engineer", "Canva", "Sydney, Australia",
        "Build things with Python and React.", "")


def test_make_job_currency_follows_location_never_a_default():
    base = {"source": "greenhouse", "external_id": "1", "title": "Engineer",
            "company": "Acme", "description": "Build things.", "url": "https://example.com/1"}
    assert make_job(**base, location="Sydney, Australia")["salary_currency"] == "AUD"
    assert make_job(**base, location="New York, NY")["salary_currency"] == "USD"
    assert make_job(**base, location="Berlin, DE")["salary_currency"] == "EUR"
    # Remote / unknown locations: no currency is invented.
    assert make_job(**base, location="Remote")["salary_currency"] is None
    assert make_job(**base, location="")["salary_currency"] is None
    # An explicit currency always wins over the location.
    assert make_job(**base, location="Sydney, Australia",
                    salary_currency="USD")["salary_currency"] == "USD"


def test_greenhouse_parse_missing_fields():
    job = parse_greenhouse_job({})
    assert job["title"] == ""
    assert job["company"] == ""
    assert job["location"] == ""
    assert job["description"] == ""  # never a placeholder
    assert job["posted_at"] == ""  # never a guessed date
    assert job["url"] == ""
    assert job["external_id"] == ""
    assert job["content_hash"]


def test_greenhouse_discover_filters_by_title_and_company_scope():
    plugin = _plugin(GreenhousePlugin, lambda req: _json_response(GREENHOUSE_PAYLOAD))
    jobs = plugin.discover_jobs("software engineer", company="canva")
    assert [j["title"] for j in jobs] == ["Software Engineer"]
    assert jobs[0]["company"] == "Canva"  # company_name in the payload


def test_greenhouse_discover_uses_registry_names():
    plugin = _plugin(GreenhousePlugin, lambda req: _json_response(GREENHOUSE_PAYLOAD))
    jobs = plugin.discover_jobs("software engineer", companies=COMPANIES)
    assert jobs and jobs[0]["company"] == "Canva"


def test_greenhouse_discover_empty_without_company_or_registry():
    plugin = _plugin(GreenhousePlugin, lambda req: _json_response(GREENHOUSE_PAYLOAD))
    assert plugin.discover_jobs("software engineer") == []
    assert plugin.discover_jobs("software engineer", companies=[]) == []
    assert plugin.last_block_reason is None


def test_greenhouse_discover_block_403():
    plugin = _plugin(GreenhousePlugin,
                     lambda req: httpx.Response(403, text="Forbidden"))
    assert plugin.discover_jobs("software engineer", company="canva") == []
    assert plugin.last_block_reason == "http_403"


def test_greenhouse_discover_block_429():
    plugin = _plugin(GreenhousePlugin,
                     lambda req: httpx.Response(429, text="slow down"))
    assert plugin.discover_jobs("software engineer", company="canva") == []
    assert plugin.last_block_reason == "http_429"


def test_greenhouse_discover_caps_at_60_per_board():
    many = {"jobs": [dict(GREENHOUSE_JOB, id=i) for i in range(65)]}
    plugin = _plugin(GreenhousePlugin, lambda req: _json_response(many))
    jobs = plugin.discover_jobs("software engineer", company="canva")
    assert len(jobs) == 60


def test_greenhouse_fetch_detail_reuses_existing_description():
    seen_requests = []

    def handler(req):
        seen_requests.append(req)
        return _json_response({})

    plugin = _plugin(GreenhousePlugin, handler)
    # Description >= 40 chars, so no HTTP request is made.
    assert plugin.fetch_detail(
        {"description": "x" * 50,
         "url": "https://boards.greenhouse.io/canva/jobs/1"}) == {
        "description": "x" * 50,
        "url": "https://boards.greenhouse.io/canva/jobs/1"}
    assert seen_requests == []  # no HTTP for a complete description


# ---------------------------------------------------------------------------
# Ashby
# ---------------------------------------------------------------------------

def test_ashby_parse_happy_path():
    job = parse_ashby_job(ASHBY_JOB, company_name="Canva")
    assert job["source"] == "ashby"
    assert job["external_id"] == "ashby-1"
    assert job["title"] == "Software Engineer"
    assert job["company"] == "Canva"
    assert job["location"] == "Perth, Australia"
    assert job["description"] == "Build software in Perth."
    assert job["job_type"] == "full-time"
    assert job["posted_at"].startswith("2026-11-28T08:30:00")
    assert job["industry"] == "software"


def test_ashby_parse_missing_fields():
    job = parse_ashby_job({})
    assert job["title"] == "" and job["description"] == ""
    assert job["posted_at"] == "" and job["job_type"] is None
    assert job["content_hash"]


def test_ashby_discover_dedupes_and_filters_location():
    plugin = _plugin(AshbyPlugin, lambda req: _json_response(ASHBY_PAYLOAD))
    # Duplicate id "ashby-1" collapses; "Remote" posting fails the
    # Perth location filter (allow_remote=False).
    jobs = plugin.discover_jobs("software engineer", location="Perth",
                                company="acme")
    assert [j["external_id"] for j in jobs] == ["ashby-1"]


def test_ashby_discover_empty_without_company():
    plugin = _plugin(AshbyPlugin, lambda req: _json_response(ASHBY_PAYLOAD))
    assert plugin.discover_jobs("software engineer") == []


def test_ashby_discover_block_403():
    plugin = _plugin(AshbyPlugin,
                     lambda req: httpx.Response(403, text="Forbidden"))
    assert plugin.discover_jobs("software engineer", company="acme") == []
    assert plugin.last_block_reason == "http_403"


# ---------------------------------------------------------------------------
# Lever
# ---------------------------------------------------------------------------

def test_lever_parse_happy_path_sets_detail_fetched():
    job = parse_lever_job(LEVER_JOB, company_name="Canva")
    assert job["source"] == "lever"
    assert job["external_id"] == "lever-9"
    assert job["title"] == "Senior Software Engineer"
    assert job["location"] == "Sydney"
    assert job["description"].startswith("Design and build")
    assert job["job_type"] == "full-time"
    assert job["posted_at"].startswith("2026-11-")  # epoch ms -> ISO
    assert job["detail_fetched"] is True
    assert job["industry"] == "software"


def test_lever_parse_missing_fields():
    job = parse_lever_job({})
    assert job["title"] == "" and job["description"] == ""
    assert job["posted_at"] == ""
    assert "detail_fetched" not in job  # short description: not fetched
    assert job["content_hash"]


def test_lever_discover_happy_path():
    plugin = _plugin(LeverPlugin, lambda req: _json_response(LEVER_PAYLOAD))
    jobs = plugin.discover_jobs("software engineer", company="canva")
    assert len(jobs) == 1
    assert jobs[0]["url"] == "https://jobs.lever.co/canva/lever-9"


def test_lever_discover_empty_without_company():
    plugin = _plugin(LeverPlugin, lambda req: _json_response(LEVER_PAYLOAD))
    assert plugin.discover_jobs("software engineer") == []


def test_lever_discover_block_403():
    plugin = _plugin(LeverPlugin,
                     lambda req: httpx.Response(403, text="Forbidden"))
    assert plugin.discover_jobs("software engineer", company="canva") == []
    assert plugin.last_block_reason == "http_403"


# ---------------------------------------------------------------------------
# SmartRecruiters
# ---------------------------------------------------------------------------

def test_smartrecruiters_parse_happy_path():
    job = parse_smart_job(SMART_JOB)
    assert job["source"] == "smartrecruiters"
    assert job["external_id"] == "744000164224389"
    assert job["title"] == "Software Engineer"
    assert job["company"] == "SEEK"  # company.name in the payload
    assert job["location"] == "Cremorne, Victoria, Australia"
    # List payload has no human apply URL: url is the API detail URL.
    assert job["url"] == ("https://api.smartrecruiters.com/v1/companies/SEEK"
                          "/postings/744000164224389")
    assert job["posted_at"].startswith("2026-11-28T11:00:00")  # releasedDate
    assert job["job_type"] == "full-time"
    assert job["description"] == ""
    assert job["remote"] is False
    assert job["industry"] == "software"


def test_smartrecruiters_parse_missing_fields():
    job = parse_smart_job({})
    assert job["title"] == "" and job["location"] == ""
    assert job["posted_at"] == "" and job["url"] == ""
    assert job["content_hash"]


def test_smartrecruiters_preserves_mixed_case_slug():
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return _json_response(SMART_PAYLOAD)

    plugin = _plugin(SmartRecruitersPlugin, handler)
    jobs = plugin.discover_jobs("software engineer", companies=COMPANIES)
    assert len(jobs) == 1
    assert seen and "SEEK" in seen[0]  # NOT lowercased to "seek"
    assert "q=software" in seen[0] or "q=software+engineer" in seen[0]
    assert "limit=50" in seen[0]


def test_smartrecruiters_discover_empty_without_company():
    plugin = _plugin(SmartRecruitersPlugin, lambda req: _json_response(SMART_PAYLOAD))
    assert plugin.discover_jobs("software engineer") == []


def test_smartrecruiters_discover_block_403():
    plugin = _plugin(SmartRecruitersPlugin,
                     lambda req: httpx.Response(403, text="Forbidden"))
    assert plugin.discover_jobs("software engineer", company="SEEK") == []
    assert plugin.last_block_reason == "http_403"


def test_smartrecruiters_fetch_detail_resolves_apply_url():
    def handler(req):
        assert "postings/744000164224389" in str(req.url)
        return _json_response(SMART_DETAIL_PAYLOAD)

    plugin = _plugin(SmartRecruitersPlugin, handler)
    listing = parse_smart_job(SMART_JOB)
    detail = plugin.fetch_detail(listing)
    assert detail == {
        "description": ("About the role Build software at SEEK in Cremorne. "
                        "Requirements Python and React."),
        "url": ("https://jobs.smartrecruiters.com/SEEK/744000164224389-"
                "software-engineer?oga=true"),
    }


# ---------------------------------------------------------------------------
# Direct — Amazon + Workday
# ---------------------------------------------------------------------------

def test_direct_amazon_parse_happy_path():
    job = parse_amazon_job(AMAZON_JOB, query="software engineer")
    assert job["source"] == "direct"
    assert job["external_id"] == "12345"
    assert job["title"] == "Software Development Engineer"
    assert job["company"] == "Amazon"
    assert job["location"] == "Sydney, Australia"
    assert job["url"] == ("https://www.amazon.jobs/en/jobs/12345/"
                          "software-development-engineer")
    assert job["posted_at"].startswith("2026-11-28T09:00:00")
    assert job["industry"] == "software"


def test_direct_amazon_parse_missing_fields():
    job = parse_amazon_job({})
    assert job["title"] == "" and job["description"] == ""
    assert job["posted_at"] == "" and job["url"] == ""
    assert job["content_hash"]


def test_direct_amazon_discover_happy_path():
    seen = []

    def handler(req):
        seen.append(req)
        return _json_response(AMAZON_PAYLOAD)

    plugin = _plugin(DirectPlugin, handler)
    jobs = plugin.discover_jobs("software engineer", company="amazon")
    assert len(jobs) == 1
    assert jobs[0]["company"] == "Amazon"
    assert "amazon.jobs" in str(seen[0].url)
    assert seen[0].headers["User-Agent"] == "CIOSBot/1.0"


def test_direct_amazon_request_uses_gzip_not_zstd():
    """Regression (2026-11-30): amazon.jobs answers with zstd
    content-encoding unless told otherwise, and httpx 0.27's zstd
    decoder fails on those responses ("cannot use a decompressobj
    multiple times") at every page size — the live plugin failed
    with DecodingError at size 100 (and unreliably at 10). The
    request must explicitly ask for gzip/deflate only."""
    seen = []

    def handler(req):
        seen.append(req)
        return _json_response(AMAZON_PAYLOAD)

    plugin = _plugin(DirectPlugin, handler)
    assert plugin.discover_jobs("software engineer", company="amazon")
    encoding = seen[0].headers.get("accept-encoding", "")
    assert "gzip" in encoding
    assert "zstd" not in encoding and "br" not in encoding
    assert seen[0].url.params["result_limit"] == "100"


def test_direct_amazon_decoding_error_retries_with_identity():
    """Old CIOS agent's exact fix (2026-12-01): a DecodingError on a
    large gzipped body is retried once with ``Accept-Encoding:
    identity`` (no compression at all) instead of failing the page."""
    seen = []
    calls = {"n": 0}

    def handler(request):
        seen.append(request)
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.DecodingError("boom", request=request)
        return _json_response(AMAZON_PAYLOAD)

    plugin = _plugin(DirectPlugin, handler)
    jobs = plugin.discover_jobs("software engineer", company="amazon")
    assert len(jobs) == 1
    assert jobs[0]["external_id"] == "12345"
    assert len(seen) == 2
    assert seen[0].headers["accept-encoding"] == "gzip, deflate"
    assert seen[1].headers["accept-encoding"] == "identity"
    assert plugin.last_block_reason is None


def test_direct_amazon_parse_live_posted_date_format():
    """Regression (2026-11-30): live amazon.jobs records carry
    posted_date as "November 26, 2026" (full month name, sometimes
    with a double space: "March  5, 2026"), which the date
    normaliser did not parse — every Amazon job had posted_at ""
    and would have been dropped by the 30-day freshness gate."""
    job = parse_amazon_job(dict(AMAZON_JOB, posted_date="November 26, 2026"))
    assert job["posted_at"] == "2026-11-26T00:00:00+00:00"
    job2 = parse_amazon_job(dict(AMAZON_JOB, posted_date="March  5, 2026"))
    assert job2["posted_at"] == "2026-03-05T00:00:00+00:00"


def test_direct_workday_parse_happy_path():
    job = parse_workday_posting(WORKDAY_POSTING, company="nvidia",
                                tenant="nvidia", site="NVIDIA", host="wd5")
    assert job["source"] == "direct"
    assert job["external_id"] == "R-12345"
    assert job["title"] == "Software Engineer"
    assert job["company"] == "nvidia"
    assert job["location"] == "Sydney, Australia"
    assert job["url"] == ("https://nvidia.wd5.myworkdayjobs.com"
                          "/NVIDIA/job/Software-Engineer_R-12345-1")
    assert job["job_type"] == "full-time"
    assert job["posted_at"] != ""  # "Posted 3 Days Ago" -> relative date
    assert job["industry"] == "software"


def test_direct_workday_discover_posts_cxs_body():
    seen = []

    def handler(req):
        seen.append(req)
        assert req.method == "POST"
        assert req.headers["Origin"] == "https://nvidia.wd5.myworkdayjobs.com"
        assert "Referer" in req.headers
        body = json.loads(req.content)
        assert body == {"appliedFacets": {}, "limit": 20, "offset": 0,
                        "searchText": "software engineer"}
        return _json_response(WORKDAY_PAYLOAD)

    plugin = _plugin(DirectPlugin, handler)
    jobs = plugin.discover_jobs(
        "software engineer", company="nvidia",
        workday={"tenant": "nvidia", "site": "NVIDIA", "host": "wd5"})
    assert len(jobs) == 1
    assert jobs[0]["external_id"] == "R-12345"
    assert "wd5.myworkdayjobs.com" in str(seen[0].url)


def test_direct_empty_without_company_and_unknown_company():
    plugin = _plugin(DirectPlugin, lambda req: _json_response(AMAZON_PAYLOAD))
    assert plugin.discover_jobs("software engineer") == []
    # Neither Amazon nor a Workday tenant: portal discovery is out of
    # scope this round, so no request is made and [] is returned.
    assert plugin.discover_jobs("software engineer", company="acme") == []


def test_direct_amazon_discover_block_403():
    plugin = _plugin(DirectPlugin,
                     lambda req: httpx.Response(403, text="Forbidden"))
    assert plugin.discover_jobs("software engineer", company="amazon") == []
    assert plugin.last_block_reason == "http_403"


def test_direct_fetch_detail_reuses_description():
    plugin = DirectPlugin()
    listing = parse_amazon_job(AMAZON_JOB)
    assert plugin.fetch_detail(
        {"description": "y" * 50, "url": listing["url"]}) == {
        "description": "y" * 50, "url": listing["url"]}
    assert plugin.fetch_detail({"description": "", "url": listing["url"]}) is None


# ---------------------------------------------------------------------------
# Contract shape (all plugins)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cls,name,priority,tier", [
    (GreenhousePlugin, "greenhouse", 10, "A"),
    (AshbyPlugin, "ashby", 20, "A"),
    (LeverPlugin, "lever", 20, "A"),
    (SmartRecruitersPlugin, "smartrecruiters", 20, "A"),
    (DirectPlugin, "direct", 5, "B"),
])
def test_plugin_contract_attributes(cls, name, priority, tier):
    plugin = cls()
    assert plugin.NAME == name
    assert plugin.VERSION == "1.0.0"
    assert plugin.TIER == tier
    assert plugin.REGIONS == ["global"]
    assert plugin.PRIORITY == priority
    assert plugin.ENABLED is True
    assert isinstance(plugin.TIMEOUT_SECONDS, int)
    assert isinstance(plugin.RATE_LIMIT_SECONDS, float)
    assert plugin.last_block_reason is None
    assert plugin.health_check() == {"ok": True, "reason": "ok"}


def test_plugin_health_check_reports_block():
    plugin = _plugin(GreenhousePlugin,
                     lambda req: httpx.Response(403, text="Forbidden"))
    plugin.discover_jobs("software engineer", company="canva")
    assert plugin.health_check() == {"ok": False, "reason": "http_403"}


def test_plugin_modules_expose_plugin_class():
    for mod_name, cls_name in [
            ("greenhouse", "GreenhousePlugin"), ("ashby", "AshbyPlugin"),
            ("lever", "LeverPlugin"),
            ("smartrecruiters", "SmartRecruitersPlugin"),
            ("direct", "DirectPlugin")]:
        import importlib
        module = importlib.import_module(f"cios_search.plugins.{mod_name}.plugin")
        assert module.PLUGIN.__name__ == cls_name


# ---------------------------------------------------------------------------
# Probe script (no network: MockTransport client)
# ---------------------------------------------------------------------------

def test_probe_board_live_and_dead():
    probe = _load_probe()
    live_client = httpx.Client(
        transport=_transport(lambda req: _json_response(GREENHOUSE_PAYLOAD)))
    assert probe.probe_board(live_client, "greenhouse", "Canva", "canva") == (
        True, "2 postings")
    empty_client = httpx.Client(
        transport=_transport(lambda req: _json_response({"jobs": []})))
    assert probe.probe_board(empty_client, "greenhouse", "Canva", "canva") == (
        True, "0 postings (board reachable, no current postings)")
    dead_client = httpx.Client(
        transport=_transport(lambda req: httpx.Response(404, text="nope")))
    live, detail = probe.probe_board(dead_client, "greenhouse", "Canva", "canva")
    assert live is False and detail == "HTTP 404"
    lever_client = httpx.Client(
        transport=_transport(lambda req: _json_response(LEVER_PAYLOAD)))
    assert probe.probe_board(lever_client, "lever", "Canva", "canva") == (
        True, "1 postings")


def test_probe_board_urls_preserve_case_and_do_not_modify_yaml(tmp_path, monkeypatch):
    probe = _load_probe()
    entry = {"name": "SEEK", "smartrecruiters": "SEEK"}
    assert probe.board_urls(entry) == [(
        "smartrecruiters", "SEEK", "SEEK",
        "https://api.smartrecruiters.com/v1/companies/SEEK/postings?limit=1")]
    yaml_path = tmp_path / "companies.yaml"
    yaml_path.write_text(
        "companies:\n  - name: Canva\n    greenhouse: canva\n")
    before = yaml_path.read_text()
    # No network: swap the client factory for a MockTransport one.
    def fake_factory(*args, **kwargs):
        kwargs["transport"] = _transport(
            lambda req: _json_response(GREENHOUSE_PAYLOAD))
        return httpx.Client(*args, **kwargs)

    monkeypatch.setattr(probe, "make_client", fake_factory)
    monkeypatch.setattr(probe.time, "sleep", lambda s: None)
    assert probe.probe_file(yaml_path) == 0
    assert yaml_path.read_text() == before  # probe never modifies the file
