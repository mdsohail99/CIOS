"""Tier C plugin tests — Remotive, Himalayas, RemoteOK, Arbeitnow,
HackerNews. No network access in any test: every HTTP call goes
through httpx.MockTransport, or parse helpers are called directly
with plain dict fixtures."""
from __future__ import annotations

from datetime import UTC

import httpx
import pytest

from cios_search.parsers import content_hash
from cios_search.plugins.arbeitnow.plugin import PLUGIN as ARBEITNOW_PLUGIN
from cios_search.plugins.arbeitnow.plugin import ArbeitnowPlugin
from cios_search.plugins.hackernews.plugin import PLUGIN as HN_PLUGIN
from cios_search.plugins.hackernews.plugin import HackerNewsPlugin
from cios_search.plugins.himalayas.plugin import PLUGIN as HIMALAYAS_PLUGIN
from cios_search.plugins.himalayas.plugin import HimalayasPlugin
from cios_search.plugins.remoteok.plugin import PLUGIN as REMOTEOK_PLUGIN
from cios_search.plugins.remoteok.plugin import RemoteOKPlugin
from cios_search.plugins.remotive.plugin import PLUGIN as REMOTIVE_PLUGIN
from cios_search.plugins.remotive.plugin import RemotivePlugin

EXPECTED_KEYS = {
    "source", "external_id", "content_hash", "title", "company",
    "location", "remote", "job_type", "industry", "salary_min",
    "salary_max", "pay_period", "salary_currency", "description",
    "posted_at", "url",
}


def _fast(plugin):
    """Disable the inter-request sleep so fixture tests stay fast."""
    plugin.RATE_LIMIT_SECONDS = 0.0
    return plugin


def _transport(handler):
    return httpx.MockTransport(handler)


def _json_response(payload, status=200):
    return httpx.Response(status, json=payload)


def _assert_job_shape(job):
    assert EXPECTED_KEYS <= set(job), f"missing keys: {EXPECTED_KEYS - set(job)}"
    assert set(job) <= EXPECTED_KEYS | {"detail_fetched"}
    assert isinstance(job["external_id"], str) and job["external_id"]
    assert isinstance(job["description"], str)
    assert isinstance(job["posted_at"], str)
    assert isinstance(job["remote"], bool)


# ---------------------------------------------------------------------------
# Contract: every Tier C plugin exposes the exact interface.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cls, name, priority, regions", [
    (RemotivePlugin, "remotive", 20, ["global"]),
    (HimalayasPlugin, "himalayas", 25, ["global"]),
    (RemoteOKPlugin, "remoteok", 25, ["global"]),
    (ArbeitnowPlugin, "arbeitnow", 20, ["DE", "AT", "CH", "EU"]),
    (HackerNewsPlugin, "hackernews", 30, ["global"]),
])
def test_plugin_contract(cls, name, priority, regions):
    assert cls.NAME == name
    assert cls.VERSION == "1.0.0"
    assert cls.TIER == "C"
    assert cls.REGIONS == regions
    assert cls.PRIORITY == priority
    assert cls.ENABLED is True
    assert isinstance(cls.TIMEOUT_SECONDS, int) and cls.TIMEOUT_SECONDS > 0
    assert isinstance(cls.RATE_LIMIT_SECONDS, float)
    plugin = cls()
    assert plugin.last_block_reason is None
    assert hasattr(plugin, "discover_jobs")
    assert hasattr(plugin, "fetch_detail")
    assert hasattr(plugin, "health_check")


def test_plugin_module_aliases():
    assert REMOTIVE_PLUGIN is RemotivePlugin
    assert HIMALAYAS_PLUGIN is HimalayasPlugin
    assert REMOTEOK_PLUGIN is RemoteOKPlugin
    assert ARBEITNOW_PLUGIN is ArbeitnowPlugin
    assert HN_PLUGIN is HackerNewsPlugin


# ---------------------------------------------------------------------------
# Remotive
# ---------------------------------------------------------------------------

REMOTIVE_PAYLOAD = {"jobs": [
    {
        "id": 12345, "title": "Senior Software Engineer",
        "company_name": "Acme Remote",
        "candidate_required_location": "Worldwide",
        "job_type": "full_time", "category": "Software Development",
        "salary": "$120,000 - $150,000",
        "description": "<p>Build distributed systems with Python and Go. "
                       "Remote-first team, async culture, great benefits.</p>",
        "publication_date": "2026-11-28T10:00:00Z",
        "url": "https://remotive.com/remote-jobs/software-dev/senior-software-engineer-12345",
    },
    {
        "id": 12346, "title": "Product Designer",
        "company_name": "DesignCo",
        "candidate_required_location": "Europe only",
        "job_type": "full_time", "category": "Design",
        "salary": None, "description": "Design our product.",
        "publication_date": "not-a-date",
        "url": "https://remotive.com/remote-jobs/design/product-designer-12346",
    },
]}


def test_remotive_happy_path():
    plugin = _fast(RemotivePlugin(transport=_transport(
        lambda req: _json_response(REMOTIVE_PAYLOAD))))
    jobs = plugin.discover_jobs("software engineer")
    assert len(jobs) == 2
    job = jobs[0]
    _assert_job_shape(job)
    assert job["source"] == "remotive"
    assert job["external_id"] == "12345"
    assert job["title"] == "Senior Software Engineer"
    assert job["company"] == "Acme Remote"
    assert job["location"] == "Worldwide"
    assert job["remote"] is True
    assert job["job_type"] == "full-time"
    assert job["industry"] == "Software Development"
    assert job["salary_min"] == 120000.0
    assert job["salary_max"] == 150000.0
    assert job["pay_period"] == "annual"
    assert job["salary_currency"] == "USD"
    assert "<p>" not in job["description"]  # HTML stripped
    assert job["detail_fetched"] is True
    assert job["posted_at"] == "2026-11-28T10:00:00+00:00"
    assert job["content_hash"] == content_hash(
        job["title"], job["company"], job["location"], job["description"],
        "120000.0 150000.0")
    # Second job: no salary, unparseable date -> "" (never guessed).
    assert jobs[1]["salary_min"] is None and jobs[1]["salary_max"] is None
    assert jobs[1]["salary_currency"] is None
    assert jobs[1]["posted_at"] == ""
    assert "detail_fetched" not in jobs[1]


def test_remotive_empty_and_missing_fields():
    plugin = _fast(RemotivePlugin(transport=_transport(
        lambda req: _json_response({"jobs": []}))))
    assert plugin.discover_jobs("engineer") == []
    # Missing title/company/url -> skipped, never a placeholder job.
    plugin2 = _fast(RemotivePlugin(transport=_transport(
        lambda req: _json_response({"jobs": [
            {"id": 1, "title": "", "company_name": "Acme",
             "url": "https://example.com/1"},
            {"id": 2, "title": "Dev", "company_name": "Acme", "url": ""},
        ]}))))
    assert plugin2.discover_jobs("dev") == []


def test_remotive_block_403():
    plugin = _fast(RemotivePlugin(transport=_transport(
        lambda req: httpx.Response(403, json={"detail": "forbidden"}))))
    assert plugin.discover_jobs("engineer") == []
    assert plugin.last_block_reason == "http_403"


def test_remotive_health_check():
    plugin = _fast(RemotivePlugin(transport=_transport(
        lambda req: _json_response({"jobs": []}))))
    assert plugin.health_check() == {"ok": True, "reason": "ok"}


# ---------------------------------------------------------------------------
# Himalayas
# ---------------------------------------------------------------------------

HIMALAYAS_PAYLOAD = {"jobs": [
    {
        "guid": "abc-1", "title": "Software Engineer",
        "companyName": "Himalaya Labs",
        "locationRestrictions": ["Worldwide"],
        "minSalary": 90000, "maxSalary": 130000,
        "description": "Join our remote team building developer tools "
                       "used by thousands of engineers every day.",
        "applicationLink": "https://himalayas.app/jobs/abc-1",
        "pubDate": "2026-11-27T08:30:00Z",
    },
    {
        "guid": "abc-2", "title": "Graphic Designer",
        "companyName": "DesignCo",
        "locationRestrictions": ["United States"],
        "minSalary": None, "maxSalary": None,
        "description": "Design marketing assets for our brand team.",
        "applicationLink": "https://himalayas.app/jobs/abc-2",
        "pubDate": "2026-11-26T08:30:00Z",
    },
]}


def test_himalayas_happy_path_and_local_filter():
    plugin = _fast(HimalayasPlugin(transport=_transport(
        lambda req: _json_response(HIMALAYAS_PAYLOAD))))
    jobs = plugin.discover_jobs("software engineer")
    assert len(jobs) == 1  # API ignores search; filtered locally.
    job = jobs[0]
    _assert_job_shape(job)
    assert job["source"] == "himalayas"
    assert job["external_id"] == "abc-1"
    assert job["location"] == "Worldwide"
    assert job["remote"] is True
    assert job["salary_min"] == 90000.0
    assert job["salary_max"] == 130000.0
    assert job["pay_period"] == "annual"
    assert job["salary_currency"] is None
    assert job["detail_fetched"] is True
    assert job["posted_at"] == "2026-11-27T08:30:00+00:00"
    assert job["url"] == "https://himalayas.app/jobs/abc-1"


def test_himalayas_empty_and_missing_fields():
    plugin = _fast(HimalayasPlugin(transport=_transport(
        lambda req: _json_response({"jobs": []}))))
    assert plugin.discover_jobs("engineer") == []
    plugin2 = _fast(HimalayasPlugin(transport=_transport(
        lambda req: _json_response({}))))  # no "jobs" key at all
    assert plugin2.discover_jobs("engineer") == []


def test_himalayas_any_word_filter():
    """Regression (2026-11-30): the old all-words filter returned 0
    results for "software developer" on the live feed (only 1 for
    "software engineer"). Any-word, like the aggregator's
    strict_filter, matches the "Software Engineer" posting."""
    plugin = _fast(HimalayasPlugin(transport=_transport(
        lambda req: _json_response(HIMALAYAS_PAYLOAD))))
    jobs = plugin.discover_jobs("software developer")
    assert len(jobs) == 1
    assert jobs[0]["external_id"] == "abc-1"
    assert jobs[0]["title"] == "Software Engineer"


def test_himalayas_epoch_pubdate():
    """Regression (2026-11-30): live pubDate is epoch seconds (e.g.
    1796050970), which parse_posted_at cannot read — the posting
    had posted_at "" and would have been dropped by the freshness
    gate. Epoch (int or digit string) must convert to UTC ISO."""
    raw = dict(HIMALAYAS_PAYLOAD["jobs"][0], pubDate=1796050970)
    job = HimalayasPlugin().parse_listing(raw)
    assert job is not None
    assert job["posted_at"] == "2026-11-30T15:02:50+00:00"
    raw2 = dict(HIMALAYAS_PAYLOAD["jobs"][0], pubDate="1796050970")
    assert HimalayasPlugin().parse_listing(raw2)["posted_at"] == \
        "2026-11-30T15:02:50+00:00"


def test_himalayas_block_403():
    plugin = _fast(HimalayasPlugin(transport=_transport(
        lambda req: httpx.Response(403, text="Forbidden"))))
    assert plugin.discover_jobs("engineer") == []
    assert plugin.last_block_reason == "http_403"


# ---------------------------------------------------------------------------
# RemoteOK
# ---------------------------------------------------------------------------

REMOTEOK_PAYLOAD = [
    # data[0] is ALWAYS the legal-notice metadata dict — never a job.
    {"legal": "This API is provided for personal use only. "
              "Please do not abuse it."},
    {
        "id": 777, "position": "Backend Engineer", "company": "RemoteCo",
        "location": "Remote", "tags": ["python", "full-time"],
        "salary_min": 100000, "salary_max": 140000,
        "description": "<p>Build APIs in Python for a fully remote team. "
                       "Great async culture and flexible hours.</p>",
        "date": "2026-11-25T12:00:00+00:00",
        "url": "https://remoteok.com/remote-jobs/777",
    },
    {
        "id": 778, "position": "", "company": "NoTitle Inc",
        "location": "Remote", "description": "No title here.",
        "date": "2026-11-25T12:00:00+00:00",
        "url": "https://remoteok.com/remote-jobs/778",
    },
    {
        "id": 779, "position": "Frontend Engineer", "company": "",
        "location": "Remote", "description": "No company here.",
        "date": "2026-11-25T12:00:00+00:00",
        "url": "https://remoteok.com/remote-jobs/779",
    },
]


def test_remoteok_skips_legal_notice_and_incomplete_entries():
    plugin = _fast(RemoteOKPlugin(transport=_transport(
        lambda req: _json_response(REMOTEOK_PAYLOAD))))
    jobs = plugin.discover_jobs("backend engineer")
    assert len(jobs) == 1  # legal notice + 2 incomplete entries skipped
    job = jobs[0]
    _assert_job_shape(job)
    assert job["source"] == "remoteok"
    assert job["external_id"] == "777"
    assert job["title"] == "Backend Engineer"
    assert job["company"] == "RemoteCo"
    assert job["job_type"] == "full-time"
    assert job["salary_min"] == 100000.0
    assert job["salary_max"] == 140000.0
    assert job["pay_period"] == "annual"
    assert job["salary_currency"] is None
    assert job["detail_fetched"] is True
    assert "<p>" not in job["description"]


def test_remoteok_legal_notice_only_is_empty():
    plugin = _fast(RemoteOKPlugin(transport=_transport(
        lambda req: _json_response([{"legal": "notice only"}]))))
    assert plugin.discover_jobs("engineer") == []


def test_remoteok_block_429():
    plugin = _fast(RemoteOKPlugin(transport=_transport(
        lambda req: httpx.Response(429, text="slow down"))))
    assert plugin.discover_jobs("engineer") == []
    assert plugin.last_block_reason == "http_429"


# ---------------------------------------------------------------------------
# Arbeitnow
# ---------------------------------------------------------------------------

def _arbeitnow_handler(request):
    page = int(request.url.params.get("page", "1"))
    if page == 1:
        return _json_response({"data": [
            {"slug": "dev-berlin", "title": "Software Engineer",
             "company_name": "BerlinTech", "location": "Berlin, Germany",
             "job_types": ["full_time"], "remote": False,
             "created_at": "2026-11-24T09:00:00Z",
             "description": "Develop backend services in Go for our Berlin "
                            "team, with hybrid working and modern tooling.",
             "url": "https://www.arbeitnow.com/jobs/dev-berlin"},
            {"slug": "chef-munich", "title": "Chef",
             "company_name": "Munich Eats", "location": "Munich, Germany",
             "job_types": ["full_time"], "remote": False,
             "created_at": "2026-11-24T09:00:00Z",
             "description": "Cook in our Munich restaurant kitchen.",
             "url": "https://www.arbeitnow.com/jobs/chef-munich"},
        ]})
    if page == 2:
        return _json_response({"data": [
            {"slug": "dev-vienna", "title": "Software Engineer",
             "company_name": "ViennaSoft", "location": "Vienna, Austria",
             "job_types": ["part_time"], "remote": True,
             "created_at": "2026-11-23T09:00:00Z",
             "description": "Part-time remote software engineering role "
                            "building web apps with Python and React.",
             "url": "https://www.arbeitnow.com/jobs/dev-vienna"},
        ]})
    return _json_response({"data": []})


def test_arbeitnow_pages_and_local_filter():
    plugin = _fast(ArbeitnowPlugin(transport=_transport(_arbeitnow_handler)))
    jobs = plugin.discover_jobs("software engineer")
    assert [j["external_id"] for j in jobs] == ["dev-berlin", "dev-vienna"]
    _assert_job_shape(jobs[0])
    assert jobs[0]["source"] == "arbeitnow"
    assert jobs[0]["location"] == "Berlin, Germany"
    assert jobs[0]["remote"] is False
    assert jobs[0]["job_type"] == "full-time"
    assert jobs[0]["posted_at"] == "2026-11-24T09:00:00+00:00"
    assert jobs[0]["detail_fetched"] is True
    # No salary field is documented for this API: never guessed.
    assert jobs[0]["salary_min"] is None
    assert jobs[0]["salary_currency"] is None
    assert jobs[1]["remote"] is True
    assert jobs[1]["job_type"] == "part-time"


def test_arbeitnow_empty_and_missing_fields():
    plugin = _fast(ArbeitnowPlugin(transport=_transport(
        lambda req: _json_response({"data": []}))))
    assert plugin.discover_jobs("engineer") == []
    # parse_listing called directly with a plain dict fixture.
    assert ArbeitnowPlugin().parse_listing(
        {"title": "Dev", "company_name": "", "url": "https://x.example/1"}) is None


def test_arbeitnow_block_403():
    plugin = _fast(ArbeitnowPlugin(transport=_transport(
        lambda req: httpx.Response(403, text="Forbidden"))))
    assert plugin.discover_jobs("engineer") == []
    assert plugin.last_block_reason == "http_403"


def test_arbeitnow_epoch_created_at():
    """Regression (2026-11-30): live ``created_at`` is epoch seconds
    (e.g. 1796047272), which parse_posted_at cannot read — every
    Arbeitnow job had posted_at "" and would have been dropped by
    the 30-day freshness gate even when fresh."""
    raw = {"slug": "dev-berlin", "title": "Software Engineer",
           "company_name": "BerlinTech", "location": "Berlin, Germany",
           "job_types": ["full_time"], "remote": False,
           "created_at": 1796047272,
           "description": "Develop backend services in Go.",
           "url": "https://www.arbeitnow.com/jobs/dev-berlin"}
    job = ArbeitnowPlugin().parse_listing(raw)
    assert job is not None
    assert job["posted_at"] == "2026-11-30T14:01:12+00:00"


# ---------------------------------------------------------------------------
# HackerNews
# ---------------------------------------------------------------------------

HN_ITEMS = {"id": 222, "children": [
    {"id": 1001,
     "text": "<p>Acme Corp | Senior Software Engineer | Remote</p>"
             "<p>We build developer tools. Apply here: "
             "<a href=\"https://acme.example/careers\">acme.example/careers</a> "
             "— great team, async-first, Python and Go.</p>"},
    {"id": 1002,
     "text": "<p>Beta Ltd @ Product Designer | Berlin, Germany</p>"
             "<p>Design our mobile app. Portfolio required, apply at "
             "https://beta.example/jobs for more details.</p>"},
    {"id": 1003,
     "text": "<p>Gamma GmbH - Data Engineer - Munich, Germany</p>"
             "<p>Build data pipelines in Python and SQL for our analytics "
             "platform, fully remote-friendly team of ten.</p>"},
    {"id": 1004, "text": "<p>Great thread, thanks everyone for posting!</p>"},
    {"id": 1005, "text": ""},
]}


def _hn_handler_for(threads_by_month: dict):
    """Month-keyed search handler: the exact-title query for a month
    returns that month's thread (or empty hits), items/222 returns
    HN_ITEMS. ``threads_by_month`` maps e.g. "November 2026" to the
    thread hit dict."""
    def handler(request):
        if "search" in request.url.path:
            query = request.url.params.get("query", "")
            for month, thread in threads_by_month.items():
                if month in query:
                    return _json_response({"hits": [thread]})
            return _json_response({"hits": []})
        if "/items/222" in request.url.path:
            return _json_response(HN_ITEMS)
        return httpx.Response(404, json={})
    return handler


def _hn_months(monkeypatch):
    """Pin the month walk to Dec 2026 -> Nov 2026 -> Oct 2026 so the
    tests are independent of the run date."""
    monkeypatch.setattr(
        "cios_search.plugins.hackernews.plugin._month_labels",
        lambda now=None: ["Who is hiring? (December 2026)",
                          "Who is hiring? (November 2026)",
                          "Who is hiring? (October 2026)"])


_NOV_THREAD = {"objectID": "222", "title": "Who is hiring? (November 2026)",
               "created_at": "2026-11-01T15:00:00Z", "created_at_i": 1793545200}
_OCT_THREAD = {"objectID": "111", "title": "Who is hiring? (October 2026)",
               "created_at": "2026-10-01T15:00:00Z", "created_at_i": 1790866800}


def test_hackernews_happy_path_picks_latest_thread(monkeypatch):
    _hn_months(monkeypatch)
    handler = _hn_handler_for({"November 2026": _NOV_THREAD})
    plugin = _fast(HackerNewsPlugin(transport=_transport(handler)))
    jobs = plugin.discover_jobs("software engineer")
    # Any-word local filter (aligned with the aggregator): "software
    # engineer" matches both the Acme "Senior Software Engineer" and
    # the Gamma "Data Engineer" comments.
    assert len(jobs) == 2
    job = jobs[0]
    _assert_job_shape(job)
    assert job["source"] == "hackernews"
    assert job["external_id"] == "hn-1001"
    assert job["company"] == "Acme Corp"
    assert job["title"] == "Senior Software Engineer"
    assert job["location"] == "Remote"
    assert job["url"] == "https://acme.example/careers"
    assert job["posted_at"] == "2026-11-01T15:00:00+00:00"  # thread date
    assert job["salary_min"] is None and job["salary_currency"] is None
    assert job["detail_fetched"] is True
    assert jobs[1]["external_id"] == "hn-1003"
    assert jobs[1]["title"] == "Data Engineer"


def test_hackernews_all_formats_and_unparsable_skipped(monkeypatch):
    _hn_months(monkeypatch)
    handler = _hn_handler_for({"November 2026": _NOV_THREAD})
    plugin = _fast(HackerNewsPlugin(transport=_transport(handler)))
    jobs = plugin.discover_jobs("")  # empty query: no local filtering
    assert [j["external_id"] for j in jobs] == ["hn-1001", "hn-1002", "hn-1003"]
    assert jobs[1]["company"] == "Beta Ltd"  # "@" format
    assert jobs[1]["title"] == "Product Designer"
    assert jobs[1]["location"] == "Berlin, Germany"
    assert jobs[1]["url"] == "https://beta.example/jobs"
    assert jobs[2]["company"] == "Gamma GmbH"  # dash format
    assert jobs[2]["title"] == "Data Engineer"
    # No link in the comment -> falls back to the HN item URL.
    assert jobs[2]["url"] == "https://news.ycombinator.com/item?id=1003"


def test_hackernews_no_matching_thread(monkeypatch):
    _hn_months(monkeypatch)
    plugin = _fast(HackerNewsPlugin(transport=_transport(
        _hn_handler_for({}))))
    assert plugin.discover_jobs("engineer") == []


def test_hackernews_exact_title_month_search(monkeypatch):
    """Old CIOS build exact (2026-12-01): the relevance-sorted
    /search endpoint returns only old threads (2015–2020 in the top
    20), so the plugin queries /search_by_date with the EXACT title
    "Who is hiring? (Month Year)", tags=story, walking backwards
    month by month (up to 5). It must never fall back to /search.
    hitsPerPage is 5, not the old build's 1: live on 2026-11-30
    hits[0] for November is the spin-off while the canonical thread
    is hits[2], so the top 5 are scanned for the canonical title."""
    _hn_months(monkeypatch)
    seen_urls: list[str] = []

    def handler(request):
        seen_urls.append(str(request.url))
        return _hn_handler_for(
            {"November 2026": _NOV_THREAD})(request)

    plugin = _fast(HackerNewsPlugin(transport=_transport(handler)))
    jobs = plugin.discover_jobs("software engineer")
    assert len(jobs) == 2
    assert any("search_by_date" in url for url in seen_urls)
    assert not any("/api/v1/search?" in url or url.endswith("/api/v1/search")
                   for url in seen_urls)
    # December has no thread yet, so the walk continues to November.
    queries = [httpx.URL(url).params.get("query", "") for url in seen_urls
               if "search_by_date" in url]
    assert queries[0] == "Who is hiring? (December 2026)"
    assert queries[1] == "Who is hiring? (November 2026)"
    assert all(httpx.URL(url).params.get("hitsPerPage") == "5"
               for url in seen_urls if "search_by_date" in url)
    assert all(httpx.URL(url).params.get("tags") == "story"
               for url in seen_urls if "search_by_date" in url)


def test_hackernews_canonical_thread_below_spinoff_is_found(monkeypatch):
    """Live 2026-11-30: the November exact-title search returns the
    spin-off as hits[0] and the canonical thread ("Ask HN: Who is
    hiring? (November 2026)", id 50338728) as hits[2]. The scan
    must find it below the spin-off instead of taking hits[0]."""
    _hn_months(monkeypatch)
    spinoff = {"objectID": "999", "title": "Ask HN: Who Is Hiring? "
               "(November 2026 – We Give a Shit Edition)",
               "created_at": "2026-11-19T19:26:56Z", "created_at_i": 1795123616}
    unrelated = {"objectID": "888", "title": "\"Who is Hiring?\" postings "
                 "stuck near 12-year lows",
                 "created_at": "2026-11-16T01:31:30Z", "created_at_i": 1794865890}

    def handler(request):
        if "search" in request.url.path:
            query = request.url.params.get("query", "")
            if "November 2026" in query:
                return _json_response(
                    {"hits": [spinoff, unrelated, _NOV_THREAD]})
            return _json_response({"hits": []})
        if "/items/222" in request.url.path:
            return _json_response(HN_ITEMS)
        return httpx.Response(404, json={})

    plugin = _fast(HackerNewsPlugin(transport=_transport(handler)))
    jobs = plugin.discover_jobs("")
    assert [j["external_id"] for j in jobs] == ["hn-1001", "hn-1002", "hn-1003"]
    assert jobs[0]["posted_at"] == "2026-11-01T15:00:00+00:00"


def test_hackernews_prefers_canonical_thread_over_newer_spinoff(monkeypatch):
    """Regression (2026-11-30): a newer spin-off thread ("Who Is
    Hiring? (November 2026 – We Give a Shit Edition)") must not win
    over the canonical monthly thread. With the exact-title month
    search the spin-off is hits[0] for its own month only when the
    query matches it — here the December query returns the spin-off
    as hits[0], so the walk skips it and takes the canonical
    November thread."""
    _hn_months(monkeypatch)
    spinoff = {"objectID": "999", "title": "Ask HN: Who Is Hiring? "
               "(November 2026 – We Give a Shit Edition)",
               "created_at": "2026-11-19T19:26:56Z", "created_at_i": 1795123616}

    def handler(request):
        if "search" in request.url.path:
            query = request.url.params.get("query", "")
            if "December 2026" in query:
                return _json_response({"hits": [spinoff]})
            if "November 2026" in query:
                return _json_response({"hits": [_NOV_THREAD]})
            return _json_response({"hits": []})
        if "/items/222" in request.url.path:
            return _json_response(HN_ITEMS)
        if "/items/999" in request.url.path:
            return _json_response({"id": 999, "children": []})
        return httpx.Response(404, json={})

    plugin = _fast(HackerNewsPlugin(transport=_transport(handler)))
    jobs = plugin.discover_jobs("")
    assert [j["external_id"] for j in jobs] == ["hn-1001", "hn-1002", "hn-1003"]


def test_hackernews_skips_older_month_when_current_not_posted(monkeypatch):
    """Regression (2026-12-01): at the start of a month the new
    thread is not posted yet (it goes up on the 1st in US time), so
    the exact-title query for the current month returns an OLDER
    month's canonical thread as hits[0]. Taking it returns
    months-old comments that the 30-day freshness gate drops
    entirely (fetched 50, scored 0). The hit must be the canonical
    thread FOR THE QUERIED MONTH, else the walk continues."""
    _hn_months(monkeypatch)
    sep_thread = {"objectID": "100", "title": "Who is hiring? (September 2026)",
                  "created_at": "2026-09-01T15:00:00Z", "created_at_i": 1787650800}

    def handler(request):
        if "search" in request.url.path:
            query = request.url.params.get("query", "")
            if "December 2026" in query:
                return _json_response({"hits": [sep_thread]})
            if "November 2026" in query:
                return _json_response({"hits": [_NOV_THREAD]})
            return _json_response({"hits": []})
        if "/items/222" in request.url.path:
            return _json_response(HN_ITEMS)
        return httpx.Response(404, json={})

    plugin = _fast(HackerNewsPlugin(transport=_transport(handler)))
    jobs = plugin.discover_jobs("")
    assert [j["external_id"] for j in jobs] == ["hn-1001", "hn-1002", "hn-1003"]
    # The November thread's date, not September's.
    assert jobs[0]["posted_at"] == "2026-11-01T15:00:00+00:00"


def test_hackernews_month_labels():
    from datetime import datetime

    from cios_search.plugins.hackernews.plugin import _month_labels
    assert _month_labels(datetime(2026, 12, 1, tzinfo=UTC)) == [
        "Who is hiring? (December 2026)", "Who is hiring? (November 2026)",
        "Who is hiring? (October 2026)", "Who is hiring? (September 2026)",
        "Who is hiring? (August 2026)"]
    # Year rollover: January walks back into the previous December.
    assert _month_labels(datetime(2027, 1, 15, tzinfo=UTC))[:2] == [
        "Who is hiring? (January 2027)", "Who is hiring? (December 2026)"]


def test_hackernews_comment_id_fallback_to_objectid():
    """Old agent's exact flag (2026-12-01): /api/v1/items/{id}
    returns "id" on child comments, NOT "objectID" — read
    c.get("id") or c.get("objectID") or the comment URL is empty."""
    plugin = HackerNewsPlugin()
    # Only objectID present (no "id") — still yields a job.
    job = plugin.parse_comment(
        {"objectID": "4242",
         "text": "<p>Acme | Software Engineer | Remote</p><p>Apply now.</p>"},
        "2026-11-01T15:00:00+00:00")
    assert job is not None
    assert job["external_id"] == "hn-4242"
    assert job["url"] == "https://news.ycombinator.com/item?id=4242"
    # "id" wins when both are present.
    job2 = plugin.parse_comment(
        {"id": 1001, "objectID": "4242",
         "text": "<p>Acme | Software Engineer | Remote</p><p>Apply now.</p>"},
        "2026-11-01T15:00:00+00:00")
    assert job2 is not None and job2["external_id"] == "hn-1001"


def test_hackernews_block_403():
    plugin = _fast(HackerNewsPlugin(transport=_transport(
        lambda req: httpx.Response(403, text="Forbidden"))))
    assert plugin.discover_jobs("engineer") == []
    assert plugin.last_block_reason == "http_403"


# ---------------------------------------------------------------------------
# fetch_detail: description already present -> listing; else None.
# ---------------------------------------------------------------------------

def test_fetch_detail_returns_listing_when_description_present():
    plugin = RemotivePlugin()
    listing = RemotivePlugin().parse_listing(REMOTIVE_PAYLOAD["jobs"][0])
    assert listing is not None
    assert plugin.fetch_detail(listing) is listing


def test_fetch_detail_returns_none_when_no_description():
    plugin = RemotivePlugin()
    listing = {"source": "remotive", "external_id": "1", "title": "Dev",
               "company": "Acme", "description": "Short.",
               "url": "https://example.com/1"}
    assert plugin.fetch_detail(listing) is None
