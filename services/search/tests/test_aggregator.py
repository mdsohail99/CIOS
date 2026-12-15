"""Aggregator + pipeline tests. Fake plugins, no network."""
from __future__ import annotations

from datetime import UTC, datetime

from cios_search.aggregator import JobAggregator
from cios_search.plugins.sdk.base import JobSourcePlugin


def _job(source, title, company, posted_at="2026-11-29T10:00:00+00:00",
         description="A real description with enough characters to pass.",
         location="Perth, WA", external_id="1"):
    return {"source": source, "external_id": external_id,
            "content_hash": f"{source}-{external_id}", "title": title,
            "company": company, "location": location, "remote": False,
            "job_type": "full-time", "industry": "software",
            "salary_min": None, "salary_max": None, "pay_period": None,
            "salary_currency": "AUD", "description": description,
            "posted_at": posted_at, "url": "https://example.com/jobs/1"}


class FakePlugin(JobSourcePlugin):
    NAME = "fake"
    ENABLED = True

    def __init__(self, jobs=None, fail=False):
        super().__init__()
        self._jobs = jobs or []
        self._fail = fail

    def discover_jobs(self, query, location="", company="", **kwargs):
        if self._fail:
            raise RuntimeError("boom")
        return list(self._jobs)


class FakeRegistry:
    def __init__(self, plugins):
        self._plugins = plugins

    def all(self):
        return dict(self._plugins)


def _aggregator(plugin):
    registry = FakeRegistry({"fake": plugin})
    return JobAggregator(registry, per_plugin_timeout=5.0)


def test_pipeline_stages():
    agg = _aggregator(FakePlugin())
    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    jobs = [
        _job("fake", "Software Developer", "Acme", external_id="1"),
        _job("fake", "Software Developer", "Acme", external_id="1"),  # dup
        _job("fake", "Mechanical Engineer", "Acme", external_id="2"),  # filtered
        _job("fake", "Software Developer", "Beta", external_id="3",
             posted_at="2026-09-01T10:00:00+00:00"),  # stale
        _job("fake", "Software Developer", "Gamma", external_id="4",
             posted_at=""),  # no date -> never passes freshness
    ]
    from cios_search.plugins.sdk.intent import build_intent
    intent = build_intent("software developer", "Perth, WA")
    jobs = agg.strict_filter(jobs, intent)
    assert len(jobs) == 4
    jobs = agg.field_enrich(jobs)
    jobs, stale = agg.freshness(jobs, now=now)
    assert stale == 2 and len(jobs) == 2  # dup pair still present here
    jobs = agg.dedup(jobs)
    assert len(jobs) == 1
    jobs = agg.score(jobs)
    assert jobs[0]["scam_score"] >= 0


def test_strict_filter_remote_jobs_pass_perth_search():
    """A city search admits jobs in that city AND
    genuinely remote jobs ("add remote jobs too"). Remote listings
    pass; the honesty rule is labelling, not exclusion — the remote
    flag and the real location are stored and shown, never presented
    as a Perth job."""
    from cios_search.plugins.sdk.intent import build_intent
    agg = _aggregator(FakePlugin())
    intent = build_intent("software developer", "Perth, WA")
    jobs = [
        _job("fake", "Software Developer", "Acme", external_id="1",
             location="Perth, Western Australia, Australia"),
        _job("fake", "Software Developer", "Beta", external_id="2",
             location="Remote, United States"),
        _job("fake", "Software Developer", "Gamma", external_id="3",
             location="California, USA, Remote; New York, USA, Remote"),
        _job("fake", "Software Developer", "Delta", external_id="4",
             location="Remote - Australia"),
        _job("fake", "Software Developer", "Epsilon", external_id="5",
             location="Remote"),
        _job("fake", "Software Developer", "Zeta", external_id="6",
             location="Sydney, Australia"),
    ]
    kept = agg.strict_filter(jobs, intent)
    assert [j["external_id"] for j in kept] == ["1", "2", "3", "4", "5"]


def test_run_happy_path_and_stats():
    plugin = FakePlugin([_job("fake", "Software Developer", "Acme")])
    agg = _aggregator(plugin)
    result = agg.run("software developer", "Perth, WA")
    assert len(result["jobs"]) == 1
    assert result["per_plugin"]["fake"]["fetched"] == 1
    assert result["stats"]["scored"] == 1


def test_run_plugin_failure_is_recorded_not_fatal():
    plugin = FakePlugin(fail=True)
    agg = _aggregator(plugin)
    result = agg.run("software developer", "Perth, WA")
    assert result["jobs"] == []
    assert result["per_plugin"]["fake"]["error"]
    assert agg.breakers.get("fake").failures == 1


def test_circuit_opens_after_three_failures():
    plugin = FakePlugin(fail=True)
    agg = _aggregator(plugin)
    for _ in range(3):
        agg.run("software developer", "Perth, WA")
    assert agg.breakers.get("fake").state == "OPEN"
    result = agg.run("software developer", "Perth, WA")
    assert result["per_plugin"]["fake"]["error"] == "circuit_open"
    assert result["jobs"] == []


def test_desc_dedup():
    agg = _aggregator(FakePlugin())
    desc = "Identical description text repeated across two listings here."
    jobs = [_job("a", "Software Developer", "Acme", description=desc, external_id="1"),
            _job("b", "Software Developer", "Acme", description=desc, external_id="2")]
    assert len(agg.desc_dedup(jobs)) == 1


class FakeLinkedInPlugin(JobSourcePlugin):
    """LinkedIn-shaped stub: streaming sweep yields (market, geo, jobs)
    tuples; the flat-list form returns a plain list of job dicts."""
    NAME = "linkedin"
    ENABLED = True

    def __init__(self, jobs=None):
        super().__init__()
        self._jobs = jobs or []

    def discover_jobs(self, query, location="", company="", **kwargs):
        return list(self._jobs)

    def stream_global_sweep(self, query, company=""):
        yield "US", 1, list(self._jobs)

    def discover_jobs_global_sweep(self, query, company=""):
        return list(self._jobs)


class FlatOnlyLinkedInPlugin(JobSourcePlugin):
    """LinkedIn-shaped stub with ONLY the flat-list sweep form."""
    NAME = "linkedin"
    ENABLED = True

    def __init__(self, jobs=None):
        super().__init__()
        self._jobs = jobs or []

    def discover_jobs(self, query, location="", company="", **kwargs):
        return list(self._jobs)

    def discover_jobs_global_sweep(self, query, company=""):
        return list(self._jobs)


def test_locationless_run_for_one_plugin_does_not_drag_in_linkedin():
    """Regression (2026-12-01): a location-less run for a single
    plugin (e.g. the Direct/Amazon company run) used to run
    LinkedIn's detached global sweep anyway and merge its jobs into
    the results — and, before the flat-list fix below, crash the
    whole run. The sweep runs only when LinkedIn is wanted."""
    from cios_search.plugins.sdk.intent import build_intent  # noqa: F401  (intent unused here)
    fake_job = _job("fake", "Software Developer", "Acme", external_id="1")
    li_job = _job("linkedin", "Software Engineer", "LinkedIn Corp",
                  external_id="9")
    registry = FakeRegistry({
        "fake": FakePlugin([fake_job]),
        "linkedin": FakeLinkedInPlugin([li_job]),
    })
    agg = JobAggregator(registry, per_plugin_timeout=5.0)
    result = agg.run("software developer", "", plugin_names=["fake"])
    assert [j["source"] for j in result["jobs"]] == ["fake"]
    assert "linkedin" not in result["per_plugin"]


def test_stream_linkedin_flat_list_is_not_treated_as_chunks():
    """Regression (2026-12-01): ``discover_jobs_global_sweep`` returns
    a FLAT list of job dicts. The aggregator iterated it as
    per-market chunks, so ``extend`` on each job dict added its KEYS
    (strings) to the collected list and ``strict_filter`` crashed
    with ``AttributeError: 'str' object has no attribute 'get'`` —
    killing every location-less run. The flat list must be extended
    directly; the per-market form is ``stream_global_sweep``."""
    from cios_search.plugins.sdk.intent import build_intent
    agg = _aggregator(FakePlugin())
    intent = build_intent("software developer", "")
    jobs = [_job("linkedin", "Software Engineer", "Acme", external_id="1"),
            _job("linkedin", "Software Developer", "Beta", external_id="2")]
    per_plugin: dict = {}
    stats: dict = {"discovered": 0}
    collected = agg._stream_linkedin(FlatOnlyLinkedInPlugin(jobs), intent,
                                     per_plugin, stats)
    assert collected == jobs
    assert all(isinstance(j, dict) for j in collected)
    assert per_plugin["linkedin"]["fetched"] == 2
    assert stats["discovered"] == 2


def test_stream_linkedin_streaming_form_yields_per_market_chunks():
    """The streaming form (``stream_global_sweep``) still yields
    (market, geo_id, jobs) tuples and is collected per market."""
    from cios_search.plugins.sdk.intent import build_intent
    agg = _aggregator(FakePlugin())
    intent = build_intent("software developer", "")
    jobs = [_job("linkedin", "Software Engineer", "Acme", external_id="1")]
    per_plugin: dict = {}
    stats: dict = {"discovered": 0}
    collected = agg._stream_linkedin(FakeLinkedInPlugin(jobs), intent,
                                     per_plugin, stats)
    assert collected == jobs
    assert per_plugin["linkedin"]["fetched"] == 1
    assert per_plugin["linkedin"]["markets"] == [1]


def test_description_deduper_preserves_distinct_seniority_and_drops_syndicated_reposts():
    agg = _aggregator(FakePlugin())
    long_body = (
        "Build scalable distributed payment APIs in Python and FastAPI backed by PostgreSQL "
        "and Kafka queues across multi-region AWS clusters with strict SLO monitoring, "
        "automated integration tests, canary rollouts, incident reviews, and mentoring peers."
    )
    jobs = [
        _job("greenhouse", "Senior Python Engineer", "Acme Corp", external_id="1", description=long_body),
        # Same company, DIFFERENT seniority -> must be preserved
        _job("greenhouse", "Junior Python Engineer", "Acme Corp", external_id="2", description=long_body + " Mentorship provided."),
        # Syndicated agency repost with identical body & compatible title -> dropped
        _job("linkedin", "Senior Python Engineer", "Talent Agency Ltd", external_id="3", description=long_body),
        # Placeholder descriptions never collapse each other
        _job("bayt", "Backend Engineer", "Alpha", external_id="4", description="See the Bayt job posting for details."),
        _job("bayt", "Data Engineer", "Beta", external_id="5", description="See the Bayt job posting for details."),
    ]
    kept = agg.desc_dedup(jobs)
    kept_ids = [j["external_id"] for j in kept]
    assert kept_ids == ["1", "2", "4", "5"]


def test_strict_filter_uses_geo_location_matches():
    from cios_search.plugins.sdk.intent import build_intent

    agg = _aggregator(FakePlugin())
    intent = build_intent("python engineer", "Bangalore")
    jobs = [
        _job("greenhouse", "Python Engineer", "Acme", external_id="1", location="Bengaluru, Karnataka, India"),
        _job("greenhouse", "Python Engineer", "Beta", external_id="2", location="Berlin, Germany"),
    ]
    kept = agg.strict_filter(jobs, intent)
    assert [j["external_id"] for j in kept] == ["1"]
