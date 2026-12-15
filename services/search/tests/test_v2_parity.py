"""Phase 1 Section 1.2 parity tests (V2 -> V3 cios_search).

Covers:
- Direct portal adapters, SSRF guard, embedded ATS detection, portal auto-discovery
- Offline GeoNames gazetteer (geo_data.json.gz) & zero hardcoded default city
- Industry title expansion (industry_titles.py / industry_titles.yaml)
- Dedup, freshness/closure checks, and job field enrichment
- Currency honesty, double-ingest idempotency, cross-source duplicate linking
- Bayt richer HTML/JSON + browser_fallback hook, Lever pagination/salary/backoff,
  Idealist env key override, LinkedIn guest-only + salary detail
- run_discover_for_api(sources=[...], remote_only=True) + StateStore telemetry
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from cios_search import ingest as ingest_mod
from cios_search.dedup import Deduplicator, normalize_job_url
from cios_search.freshness import assess_freshness, assess_open_detail
from cios_search.job_fields import (
    detect_employment_type,
    detect_salary,
    detect_work_mode,
    enrich_job_fields,
)
from cios_search.plugins.bayt.plugin import BaytPlugin, extract_json_jobs
from cios_search.plugins.direct.adapters import all_adapters, get_adapter, strategy_for
from cios_search.plugins.direct.plugin import DirectPlugin, parse_workday_url
from cios_search.plugins.direct.portal_discovery import (
    detect_embedded_ats,
    discover_company_portal,
    reject_private_or_invalid,
)
from cios_search.plugins.idealist.plugin import IdealistPlugin
from cios_search.plugins.lever.plugin import LeverPlugin, location_candidates
from cios_search.plugins.lever.plugin import parse_job as parse_lever_job
from cios_search.plugins.linkedin.plugin import LinkedInPlugin
from cios_search.plugins.sdk.base import JobSourcePlugin
from cios_search.plugins.sdk.company_registry import load_companies
from cios_search.plugins.sdk.geo import (
    canonical_city,
    gazetteer_stats,
    is_remote_location,
    location_matches,
    parse_location,
    resolve_region,
)
from cios_search.plugins.sdk.industry_titles import (
    expand_titles,
    load_industry_titles,
    related_titles,
)
from cios_search.plugins.sdk.intent import build_intent, extract_company_from_query
from cios_search.plugins.sdk.router import PluginRouter

# ---------------------------------------------------------------------------
# 1. Direct adapters & portal discovery
# ---------------------------------------------------------------------------

def test_direct_adapters_yaml_lookup_and_aliases():
    assert len(all_adapters()) >= 10
    amazon = get_adapter("Amazon Web Services")
    assert amazon is not None and amazon["canonical"] == "amazon"
    assert strategy_for("AWS") == "official_api"
    nvidia = get_adapter("Nvidia Inc.")
    assert nvidia is not None and nvidia["strategy"] == "official_api"
    assert "myworkdayjobs.com" in nvidia["portal"]
    assert get_adapter("TotallyUnknownCompanyXYZ") is None


def test_portal_discovery_ssrf_guard():
    for bad in (
        "http://localhost:8000/careers",
        "http://127.0.0.1/jobs",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "https://service.internal/jobs",
        "file:///etc/passwd",
        "ftp://example.com/jobs",
    ):
        assert reject_private_or_invalid(bad) is not None, bad
    assert reject_private_or_invalid("https://careers.example.com/jobs") is None


def test_detect_embedded_ats_patterns():
    gh = detect_embedded_ats(
        '<iframe src="https://boards.greenhouse.io/embed/job_board?for=acmehq"></iframe>',
        "https://careers.acmehq.com",
    )
    assert gh is not None and gh["strategy"] == "ats"
    assert gh["ats"] == "greenhouse" and gh["board"] == "acmehq"

    lv = detect_embedded_ats(
        '<a href="https://jobs.lever.co/exampleco">View roles</a>',
        "https://exampleco.com/careers",
    )
    assert lv is not None and lv["ats"] == "lever" and lv["board"] == "exampleco"

    wd = detect_embedded_ats(
        '<a href="https://stryker.wd1.myworkdayjobs.com/StrykerCareers">Careers</a>',
        "https://stryker.com/careers",
    )
    assert wd is not None and wd["strategy"] == "official_api" and wd["ats"] == "workday"
    assert parse_workday_url(wd["portal"]) == {
        "tenant": "stryker",
        "host": "wd1",
        "site": "StrykerCareers",
    }

    # Plain JSON blob must NOT be mistaken for an HTML careers page.
    assert detect_embedded_ats('{"jobs": []}', "https://careers.acme.com") is None


def test_discover_company_portal_caches_and_stops_on_challenge(tmp_path: Path):
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if "acmewidget" in str(req.url):
            return httpx.Response(
                200,
                text='<html><body><a href="https://jobs.ashbyhq.com/acmewidget">Jobs</a></body></html>',
            )
        return httpx.Response(403, text="<html>Just a moment... cf-challenge</html>")

    cache_file = tmp_path / "portals.json"
    transport = httpx.MockTransport(handler)
    hit = discover_company_portal("AcmeWidget", cache_path=cache_file, transport=transport)
    assert hit is not None and hit["ats"] == "ashby" and hit["board"] == "acmewidget"
    assert cache_file.exists()

    # Second lookup served from cache with 0 additional HTTP calls.
    before = len(calls)
    hit2 = discover_company_portal("AcmeWidget", cache_path=cache_file, transport=transport)
    assert hit2 == hit and len(calls) == before

    # Cloudflare challenge stops honestly.
    assert discover_company_portal("WalledCo", cache_path=cache_file, transport=transport) is None


def test_direct_plugin_uses_adapter_and_portal_discovery(tmp_path: Path):
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "nvidia.wd5.myworkdayjobs.com" in url:
            return httpx.Response(
                200,
                json={
                    "total": 1,
                    "jobPostings": [{
                        "title": "CUDA Engineer",
                        "externalPath": "/job/CUDA_1",
                        "locationsText": "Santa Clara, CA",
                        "postedOn": "Posted Today",
                        "jobReqId": "JR-1",
                    }],
                },
            )
        if "careers.widgets.com" in url or "widgets.com/careers" in url:
            return httpx.Response(
                200,
                text='<html><body><a href="https://boards.greenhouse.io/widgetshq">Roles</a></body></html>',
            )
        if "boards-api.greenhouse.io/v1/boards/widgetshq/jobs" in url:
            return httpx.Response(
                200,
                json={
                    "jobs": [{
                        "id": 77,
                        "title": "Backend Engineer",
                        "company_name": "Widgets",
                        "location": {"name": "Remote"},
                        "absolute_url": "https://boards.greenhouse.io/widgetshq/jobs/77",
                        "updated_at": "2026-11-29T10:00:00Z",
                    }]
                },
            )
        return httpx.Response(404)

    plugin = DirectPlugin(transport=httpx.MockTransport(handler))
    plugin.RATE_LIMIT_SECONDS = 0.0

    # Adapter-driven Workday discovery without passing explicit workday dict.
    nv_jobs = plugin.discover_jobs("cuda", company="nvidia", cache_path=tmp_path / "p.json")
    assert len(nv_jobs) == 1 and nv_jobs[0]["external_id"] == "JR-1"

    # Portal auto-discovery -> delegates to Greenhouse and tags source="direct".
    gh_jobs = plugin.discover_jobs("backend", company="widgets", cache_path=tmp_path / "p.json")
    assert len(gh_jobs) == 1
    assert gh_jobs[0]["source"] == "direct"
    assert gh_jobs[0]["title"] == "Backend Engineer"


def test_router_routes_direct_official_api_adapter():
    router = PluginRouter(registry=None, companies=load_companies())
    route = router.resolve("gpu engineer", company="nvidia", probe=False)
    assert route.portal_status == "company_scoped"
    assert route.company_boards.get("direct") == "nvidia"


# ---------------------------------------------------------------------------
# 2. Offline GeoNames gazetteer & zero hardcoded default city
# ---------------------------------------------------------------------------

def test_geo_gazetteer_worldwide_and_no_default_city():
    stats = gazetteer_stats()
    assert stats["cities"] >= 10_000
    assert stats["countries"] >= 200

    # Empty / unknown / remote NEVER default to any city.
    assert resolve_region("") == ("", "global")
    assert resolve_region("Remote") == ("", "global")
    assert resolve_region("Nowhereville") == ("", "global")
    assert is_remote_location("100% Remote") is True

    # Context-aware worldwide disambiguation.
    assert parse_location("London, Ontario").country == "ca"
    assert parse_location("London, UK").country == "gb"
    assert resolve_region("Zurich") == ("CH", "europe")
    assert resolve_region("Tokyo") == ("JP", "apac")
    assert resolve_region("Dubai") == ("AE", "me")
    assert canonical_city("SF") == "san francisco"
    assert location_matches("Sydney, AU; Melbourne, AU", "Melbourne", allow_remote=False)
    assert location_matches("Zürich, Switzerland", "Zurich", allow_remote=False)


# ---------------------------------------------------------------------------
# 3. Industry titles & intent wiring
# ---------------------------------------------------------------------------

def test_industry_titles_expansion_and_intent_guard():
    catalog = load_industry_titles()
    assert len(catalog) >= 15

    mech = expand_titles("junior mechanical engineer")
    assert mech[0] == "junior mechanical engineer"
    assert "Mechanical Engineer" in mech
    assert "Graduate Mechanical Engineer" in mech

    cyber = related_titles("cybersecurity")
    assert any("security" in t for t in cyber)

    intent = build_intent("senior backend developer", "")
    assert intent.location == "" and intent.region == "global"
    assert "backend developer" in intent.expanded_titles

    # Ambiguous word guard: technical phrase must not hijack company extraction.
    assert extract_company_from_query("linear programming engineer") == ""
    assert extract_company_from_query("engineer at Linear") == "linear"


# ---------------------------------------------------------------------------
# 4. Dedup, freshness, and job fields
# ---------------------------------------------------------------------------

def test_dedup_url_normalization_and_similarity():
    u1 = normalize_job_url("HTTPS://Example.COM/jobs/123/?utm_source=x&gh_src=y&b=2&a=1#apply")
    u2 = normalize_job_url("https://example.com/jobs/123?a=1&b=2")
    assert u1 == u2

    deduper = Deduplicator()
    jobs = [
        {
            "source": "a", "external_id": "1", "content_hash": "h1",
            "title": "Sr. SWE", "company": "Acme Corp", "location": "Austin, TX",
            "url": "https://example.com/jobs/1?utm_medium=email",
            "posted_at": "2026-11-29T10:00:00+00:00",
        },
        {
            "source": "b", "external_id": "2", "content_hash": "h2",
            "title": "Senior Software Engineer", "company": "Acme Corp", "location": "Austin, TX",
            "url": "https://other.example.com/jobs/2",
            "posted_at": "2026-11-28T10:00:00+00:00",
        },
        {
            "source": "b", "external_id": "3", "content_hash": "h3",
            "title": "Senior Software Engineer", "company": "Acme Corp", "location": "Berlin, DE",
            "url": "https://other.example.com/jobs/3",
            "posted_at": "2026-11-28T10:00:00+00:00",
        },
    ]
    kept = deduper.dedup(jobs)
    assert len(kept) == 2
    assert {j["location"] for j in kept} == {"Austin, TX", "Berlin, DE"}


def test_freshness_and_open_detail_checks():
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    ok, status, _, _ = assess_freshness({"posted_at": (now - timedelta(days=2)).isoformat()}, now=now)
    assert ok and status == "active_source_verified"

    ok_stale, status_stale, _, _ = assess_freshness(
        {"posted_at": (now - timedelta(days=45)).isoformat()}, now=now
    )
    assert not ok_stale and status_stale == "stale"

    ok_unknown, status_unknown, _, _ = assess_freshness({"posted_at": ""}, now=now)
    assert not ok_unknown and status_unknown == "unknown_date"

    ok_closed, status_closed, _ = assess_open_detail(
        {"title": "Engineer", "description": "Sorry, this position has been filled."}, now=now
    )
    assert not ok_closed and status_closed == "closed"

    ok_exp, status_exp, _ = assess_open_detail(
        {"title": "Engineer", "description": '{"validThrough": "2026-11-01T00:00:00Z"}'}, now=now
    )
    assert not ok_exp and status_exp == "closed"


def test_job_fields_enrichment_preserves_currency_honesty():
    assert detect_work_mode("Remote Python Engineer", "", "US") == "remote"
    assert detect_work_mode("Engineer", "Flexible hybrid schedule", "London") == "hybrid"
    assert detect_employment_type("Software Engineer Intern", "") == "internship"
    assert detect_salary("", "Compensation: $120k - $150k per year") == (120_000, 150_000)

    job = {
        "title": "Contract Cloud Engineer",
        "location": "Remote",
        "description": "100% remote role paying $140,000 - $170,000 annually.",
        "salary_currency": None,
    }
    enrich_job_fields(job)
    assert job["work_mode"] == "remote" and job["remote"] is True
    assert job["job_type"] == "contract"
    assert job["salary_min"] == 140_000 and job["salary_max"] == 170_000
    assert job["salary_currency"] is None


# ---------------------------------------------------------------------------
# 5. Currency honesty & DB idempotency + cross-source dedup
# ---------------------------------------------------------------------------

def test_upsert_currency_honesty_and_idempotent_cross_source(tmp_path: Path):
    SessionLocal, Job, init_db = ingest_mod._load_api_models(f"sqlite:///{tmp_path}/honesty.db")
    init_db()
    now = datetime.now(UTC)
    db = SessionLocal()
    try:
        job_a = {
            "source": "greenhouse",
            "external_id": "g-1",
            "content_hash": "hash-1",
            "title": "Platform Engineer",
            "company": "HonestCo",
            "location": "Sydney, NSW",
            "remote": False,
            "description": "Build distributed systems in Python and Go.",
            "salary_min": None,
            "salary_max": None,
            "salary_currency": None,
            "url": "https://boards.greenhouse.io/honestco/jobs/1",
        }
        first = ingest_mod.upsert_jobs(db, Job, [job_a], now)
        assert first["ingested_new"] == 1
        row = db.query(Job).filter(Job.external_id == "g-1").one()
        # Even for Sydney, an unstated currency stays None.
        assert row.salary_currency is None

        # Double-ingest idempotency.
        second = ingest_mod.upsert_jobs(db, Job, [job_a], now)
        assert second["skipped"] == 1 and db.query(Job).count() == 1

        # Cross-source duplicate links duplicate_of_job_id -> canonical.id.
        job_b = dict(
            job_a,
            source="lever",
            external_id="l-9",
            content_hash="hash-2",
            url="https://jobs.lever.co/honestco/9",
        )
        third = ingest_mod.upsert_jobs(db, Job, [job_b], now)
        assert third["merged_duplicates"] == 1
        dup = db.query(Job).filter(Job.source == "lever").one()
        assert dup.duplicate_of_job_id == row.id and dup.is_active is False
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 6. Plugin parity: Bayt, Lever, Idealist, LinkedIn, Naukri
# ---------------------------------------------------------------------------

def test_bayt_rich_html_json_and_browser_fallback_hook():
    assert BaytPlugin().ENABLED is False
    assert extract_json_jobs({"data": {"items": [{"title": "Dev"}]}}) == [{"title": "Dev"}]

    v2_html = """
    <li class="has-pointer-d">
      <a href="/en/uae/jobs/backend-engineer-5473451/">Backend Engineer</a>
      <img src="/logo.png">
      <div class="jbHeading">DesertTech</div>
      <div class="jbLoc">Dubai, UAE</div>
      <span class="jbDate">2026-11-28T00:00:00Z</span>
    </li>
    """
    plugin = BaytPlugin()
    parsed = plugin._parse_cards(v2_html)
    assert len(parsed) == 1
    assert parsed[0]["external_id"] == "5473451"
    assert parsed[0]["company"] == "DesertTech"
    assert parsed[0]["location"] == "Dubai, UAE"
    assert parsed[0]["salary_currency"] is None

    # Structured browser_fallback hook fires when HTTP hits Cloudflare 403.
    hook_calls: list[tuple[str, str]] = []

    def fake_browser(q: str, loc: str) -> list[dict]:
        hook_calls.append((q, loc))
        return [{
            "title": "Senior Backend Engineer",
            "url": "https://www.bayt.com/en/uae/jobs/senior-backend-5473999/",
            "card_text": "Oasis Corp logo Build scalable APIs… 2 Days Ago",
        }]

    cf_plugin = BaytPlugin(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(403, text="<html>Attention Required Cloudflare</html>")
        ),
        browser_fallback=fake_browser,
    )
    cf_plugin.ENABLED = True
    found = cf_plugin.discover_jobs("backend", location="Dubai")
    assert hook_calls == [("backend", "Dubai")]
    assert len(found) == 1
    assert found[0]["external_id"] == "5473999"
    assert found[0]["company"] == "Oasis Corp"
    assert cf_plugin.last_block_reason is None


def test_lever_pagination_salary_commitment_and_backoff():
    raw_with_salary = {
        "id": "lv-1",
        "text": "Staff Engineer",
        "workplaceType": "remote",
        "categories": {
            "location": "New York, NY",
            "allLocations": ["New York, NY", "Austin, TX"],
            "commitment": "Full-time",
        },
        "salaryRange": {"min": 180000, "max": 220000, "interval": "per-year-salary", "currency": "USD"},
        "descriptionPlain": "Design and scale platform systems across regions.",
        "hostedUrl": "https://jobs.lever.co/acme/lv-1",
        "createdAt": 1764300000000,
    }
    parsed = parse_lever_job(raw_with_salary, company_name="Acme")
    assert parsed["remote"] is True
    assert parsed["job_type"] == "full-time"
    assert parsed["salary_min"] == 180000.0 and parsed["salary_max"] == 220000.0
    assert parsed["pay_period"] == "year" and parsed["salary_currency"] == "USD"
    assert location_candidates(raw_with_salary) == ["New York, NY", "Austin, TX"]

    # Unstated currency in salaryRange stays None (currency honesty).
    raw_no_currency = dict(raw_with_salary, salaryRange={"min": 100000, "max": 120000})
    assert parse_lever_job(raw_no_currency, company_name="Acme")["salary_currency"] is None

    # 429 retry backoff succeeds on second attempt + pagination loop fetches page 2.
    attempts = {"count": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(429, text="rate limited")
        if "skip=100" in str(req.url):
            return httpx.Response(200, json=[dict(raw_with_salary, id="lv-last")])
        return httpx.Response(
            200,
            json=[dict(raw_with_salary, id=f"lv-{i}") for i in range(100)],
        )

    plugin = LeverPlugin(transport=httpx.MockTransport(handler))
    plugin.RATE_LIMIT_SECONDS = 0.0
    jobs = plugin.discover_jobs("engineer", company="acme")
    assert len(jobs) == 101 and attempts["count"] == 3


def test_idealist_env_override_linkedin_guest_and_naukri_disabled(monkeypatch):
    # Idealist ADR-011 env override.
    monkeypatch.setenv("IDEALIST_APP_ID", "CUSTOMAPP")
    monkeypatch.setenv("IDEALIST_SEARCH_KEY", "custom-search-key-32-chars-value")
    seen_headers: dict[str, str] = {}

    def idealist_handler(req: httpx.Request) -> httpx.Response:
        seen_headers.update({k.lower(): v for k, v in req.headers.items()})
        assert "customapp-dsn.algolia.net" in str(req.url)
        return httpx.Response(200, json={"hits": []})

    id_plugin = IdealistPlugin(transport=httpx.MockTransport(idealist_handler))
    assert id_plugin.discover_jobs("engineer") == []
    assert seen_headers["x-algolia-application-id"] == "CUSTOMAPP"
    assert seen_headers["x-algolia-api-key"] == "custom-search-key-32-chars-value"

    # LinkedIn guest-only detail salary extraction & toggleable ENABLED guard.
    li = LinkedInPlugin(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">Build APIs. Salary $130k - $160k</div>',
            )
        ),
        sleep=lambda _s: None,
    )
    detail = li.fetch_detail({
        "title": "Backend Engineer",
        "url": "https://www.linkedin.com/jobs/view/backend-1234567890/",
        "salary_currency": None,
    })
    assert detail is not None
    assert detail["salary_min"] == 130_000 and detail["salary_max"] == 160_000
    assert detail["salary_currency"] is None

    li.ENABLED = False
    assert li.discover_jobs("engineer", location="London") == []


# ---------------------------------------------------------------------------
# 7. run_discover_for_api(sources=[...], remote_only=True) + StateStore
# ---------------------------------------------------------------------------

class _StubPlugin(JobSourcePlugin):
    ENABLED = True

    def __init__(self, name: str, jobs: list[dict]) -> None:
        super().__init__()
        self.NAME = name
        self._jobs = jobs

    def discover_jobs(self, query: str, location: str = "", company: str = "", **kwargs):
        return [dict(j) for j in self._jobs]


class _StubRegistry:
    def __init__(self, plugins: dict[str, JobSourcePlugin]) -> None:
        self._plugins = plugins

    def all(self):
        return dict(self._plugins)

    def discover(self):
        return dict(self._plugins)


class _StubStateStore:
    def __init__(self) -> None:
        self.data: dict = {}

    def get(self, key: str):
        return self.data.get(key)

    def set(self, key: str, value, *, ttl_seconds: float | None = None) -> None:
        self.data[key] = value


def test_run_discover_for_api_sources_and_remote_only(tmp_path: Path):
    SessionLocal, Job, init_db = ingest_mod._load_api_models(f"sqlite:///{tmp_path}/discover.db")
    init_db()
    now_iso = datetime.now(UTC).isoformat()

    p1 = _StubPlugin("alpha", [
        {
            "source": "alpha", "external_id": "r-1", "content_hash": "h-r1",
            "title": "Python Engineer", "company": "RemoteCo", "location": "Remote",
            "remote": True, "description": "Fully remote Python backend engineering role.",
            "posted_at": now_iso, "url": "https://example.com/r1", "salary_currency": None,
        },
        {
            "source": "alpha", "external_id": "o-1", "content_hash": "h-o1",
            "title": "Python Engineer", "company": "OfficeCo", "location": "London, UK",
            "remote": False, "description": "In-office role based in central London.",
            "posted_at": now_iso, "url": "https://example.com/o1", "salary_currency": None,
        },
    ])
    p2 = _StubPlugin("beta", [
        {
            "source": "beta", "external_id": "b-1", "content_hash": "h-b1",
            "title": "Python Engineer", "company": "BetaCo", "location": "Remote",
            "remote": True, "description": "Remote platform role at BetaCo.",
            "posted_at": now_iso, "url": "https://example.com/b1", "salary_currency": None,
        },
    ])
    registry = _StubRegistry({"alpha": p1, "beta": p2})
    store = _StubStateStore()

    db = SessionLocal()
    try:
        res = ingest_mod.run_discover_for_api(
            db,
            Job,
            query="python engineer",
            sources=["alpha"],
            remote_only=True,
            state_store=store,
            registry=registry,
        )
        assert list(res["sources"].keys()) == ["alpha"]
        assert res["totals"]["ingested_new"] == 1
        rows = db.query(Job).all()
        assert len(rows) == 1 and rows[0].external_id == "r-1" and rows[0].remote is True
        assert rows[0].salary_currency is None

        status_entry = res["sources"]["alpha"]
        for key in (
            "status", "fetched", "ingested_new", "updated", "skipped",
            "merged_duplicates", "blocked", "breaker", "portal_status",
            "error", "last_success_at", "finished_at", "next_run_due",
        ):
            assert key in status_entry, key
        stored = store.get("search:source_status")
        assert isinstance(stored, dict) and "alpha" in stored and "beta" not in stored
        assert json.dumps(res)  # cleanly JSON-serializable
    finally:
        db.close()


def test_companies_yaml_superset_contains_v2_and_v3_boards():
    companies = load_companies()
    assert len(companies) >= 80
    assert all(c.get("verified") is True for c in companies)
    names = {c["name"].lower() for c in companies}
    for expected in ("datadog", "stripe", "ramp", "canva", "notion", "anthropic", "vercel", "supabase"):
        assert expected in names, expected


def test_aggregator_open_filter_drops_closed_and_expired_jobs():
    from cios_search.aggregator import JobAggregator

    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    fresh_iso = (now - timedelta(days=1)).isoformat()
    plugin = _StubPlugin("alpha", [
        {
            "source": "alpha", "external_id": "open-1", "content_hash": "h1",
            "title": "Python Engineer", "company": "OpenCo", "location": "Remote",
            "remote": True, "description": "Active Python backend role building APIs.",
            "posted_at": fresh_iso, "url": "https://example.com/open-1", "salary_currency": None,
        },
        {
            "source": "alpha", "external_id": "closed-1", "content_hash": "h2",
            "title": "Python Engineer", "company": "ClosedCo", "location": "Remote",
            "remote": True, "description": "This position has been filled. Thank you.",
            "posted_at": fresh_iso, "url": "https://example.com/closed-1", "salary_currency": None,
        },
    ])
    agg = JobAggregator(_StubRegistry({"alpha": plugin}), per_plugin_timeout=5.0)
    res = agg.run("python engineer", "", plugin_names=["alpha"], now=now)
    assert [j["external_id"] for j in res["jobs"]] == ["open-1"]


def test_direct_plugin_amazon_alias_aws(tmp_path: Path):
    seen_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        return httpx.Response(
            200,
            json={
                "jobs": [{
                    "id_icims": "amz-99",
                    "title": "Cloud Support Engineer",
                    "job_path": "/en/jobs/amz-99",
                    "normalized_location": "Seattle, WA",
                    "posted_date": "November 29, 2026",
                    "description_short": "Support cloud infrastructure at scale.",
                }]
            },
        )

    plugin = DirectPlugin(transport=httpx.MockTransport(handler))
    plugin.RATE_LIMIT_SECONDS = 0.0
    jobs = plugin.discover_jobs("cloud", company="AWS", cache_path=tmp_path / "p.json")
    assert len(jobs) == 1 and jobs[0]["external_id"] == "amz-99"
    assert any("amazon.jobs/en/search.json" in u for u in seen_urls)


def test_geo_metro_phrases_and_short_word_collision_guards():
    assert canonical_city("Bay Area") == "san francisco"
    assert canonical_city("Silicon Valley") == "san francisco"
    assert parse_location("of").city is None
    assert parse_location("bay").city is None
    assert canonical_city("NYC") == "new york"


def test_industry_titles_empty_query_broad_coverage():
    broad = expand_titles("")
    assert 15 <= len(broad) <= 30
    assert len(broad) == len(set(broad))


def test_hackernews_bare_p_separator_prevents_location_bleed():
    """Live HN Algolia HTML uses bare <p> separators without </p> closing tags;
    body prose and metadata segments must never bleed into location."""
    from cios_search.plugins.hackernews.plugin import HackerNewsPlugin

    plugin = HackerNewsPlugin()
    bare_p_comment = {
        "id": 99001,
        "text": (
            "BoutiqueTech | Senior Software Engineer | US - Remote | Full-time | "
            "$160k-$190k | https://boutiquetech.example/jobs"
            "<p>We are a people-first boutique tech agency building distributed systems "
            "for enterprise clients across North America and Europe. Our team values "
            "deep craft, async communication, and sustainable engineering culture."
            "<p>Apply at https://boutiquetech.example/apply"
        ),
    }
    job = plugin.parse_comment(bare_p_comment, thread_posted_at="2026-12-01T15:00:00+00:00")
    assert job is not None
    assert job["company"] == "BoutiqueTech"
    assert job["title"] == "Senior Software Engineer"
    assert job["location"] == "US - Remote"
    assert "people-first" not in job["location"]
    assert "https://" not in job["location"]
    assert len(job["location"]) <= 120

    br_comment = {
        "id": 99002,
        "text": (
            "SignalWorks | Backend Engineer | Berlin, Germany<br>"
            "Long prose paragraph describing our engineering stack and mission."
        ),
    }
    job_br = plugin.parse_comment(br_comment, thread_posted_at="2026-12-01T15:00:00+00:00")
    assert job_br is not None
    assert job_br["location"] == "Berlin, Germany"
    assert "Long prose" not in job_br["location"]


def test_job_fields_sets_annual_pay_period_without_inventing_currency():
    """Annual salary extraction sets pay_period='year' when unset while keeping
    salary_currency None whenever unstated."""
    for desc, expected_lo, expected_hi in (
        ("Compensation: 8 - 12 LPA for strong Python engineers.", 800_000, 1_200_000),
        ("Salary band: $130k - $165k plus equity.", 130_000, 165_000),
        ("Base pay 110,000 - 140,000 per year depending on level.", 110_000, 140_000),
    ):
        job = {"title": "Software Engineer", "description": desc, "salary_currency": None}
        enrich_job_fields(job)
        assert job["salary_min"] == expected_lo
        assert job["salary_max"] == expected_hi
        assert job["pay_period"] == "year"
        assert job["salary_currency"] is None

    # Existing explicit pay_period is preserved.
    preserved = {
        "title": "Engineer",
        "description": "Salary: $120k - $150k",
        "pay_period": "month",
        "salary_currency": None,
    }
    enrich_job_fields(preserved)
    assert preserved["pay_period"] == "month"
    assert preserved["salary_currency"] is None

    # Hourly range is NOT tagged as annual.
    hourly = {
        "title": "Contract Engineer",
        "description": "Rate: $65 - $85 /hr on W2.",
        "salary_currency": None,
    }
    enrich_job_fields(hourly)
    assert hourly.get("pay_period") is None
    assert hourly["salary_currency"] is None
