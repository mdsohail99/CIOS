"""Plugin ingestion tests: run_plugin_ingest with fake plugins, no network."""
from __future__ import annotations

from pathlib import Path

from cios_search import ingest as ingest_mod
from cios_search.plugins.sdk.base import JobSourcePlugin


class FakePlugin(JobSourcePlugin):
    NAME = "fake"
    ENABLED = True

    def discover_jobs(self, query, location="", company="", **kwargs):
        return [{
            "source": "fake", "external_id": "1",
            "content_hash": "abc", "title": "Software Developer",
            "company": "Acme", "location": "Perth, WA", "remote": False,
            "job_type": "full-time", "industry": "software",
            "salary_min": None, "salary_max": None, "pay_period": None,
            "salary_currency": "AUD",
            "description": "A real description with enough characters.",
            "posted_at": "2026-11-29T10:00:00+00:00",
            "url": "https://example.com/jobs/1",
        }]


class FakeRegistry:
    def __init__(self, plugins):
        self._plugins = plugins

    def all(self):
        return dict(self._plugins)

    def discover(self):
        return dict(self._plugins)


class BlockedPlugin(JobSourcePlugin):
    NAME = "blocked-one"
    ENABLED = True

    def discover_jobs(self, query, location="", company="", **kwargs):
        self.last_block_reason = "http_403"
        return []


def test_plugin_ingest_dry_run(tmp_path: Path):
    registry = FakeRegistry({"fake": FakePlugin()})
    summary = ingest_mod.run_plugin_ingest(
        query="software developer", location="Perth, WA", dry_run=True,
        status_file=tmp_path / "status.json", registry=registry)
    assert summary["totals"]["ingested_new"] == 1
    assert summary["sources"]["fake"]["status"] == "ok"
    assert summary["sources"]["fake"]["fetched"] == 1


def test_plugin_ingest_writes_to_db(tmp_path: Path):
    registry = FakeRegistry({"fake": FakePlugin()})
    db_url = f"sqlite:///{tmp_path}/ingest.db"
    summary = ingest_mod.run_plugin_ingest(
        query="software developer", location="Perth, WA", dry_run=False,
        database_url=db_url, status_file=tmp_path / "status.json",
        registry=registry)
    assert summary["totals"]["ingested_new"] == 1
    # Second run: same content hash -> skipped, not duplicated.
    summary2 = ingest_mod.run_plugin_ingest(
        query="software developer", location="Perth, WA", dry_run=False,
        database_url=db_url, status_file=tmp_path / "status.json",
        registry=registry)
    assert summary2["totals"]["ingested_new"] == 0
    assert summary2["totals"]["skipped"] == 1


def test_plugin_ingest_blocked_reported_honestly(tmp_path: Path):
    registry = FakeRegistry({"blocked-one": BlockedPlugin()})
    summary = ingest_mod.run_plugin_ingest(
        query="software developer", location="Perth, WA", dry_run=True,
        status_file=tmp_path / "status.json", registry=registry)
    entry = summary["sources"]["blocked-one"]
    assert entry["status"] == "blocked"
    assert entry["blocked"] == "http_403"
    assert summary["totals"]["ingested_new"] == 0


class _FakeStateStore:
    def __init__(self) -> None:
        self._data: dict = {}

    def get(self, key: str):
        return self._data.get(key)

    def set(self, key: str, value, *, ttl_seconds: float | None = None) -> None:
        self._data[key] = value


class FailingPlugin(JobSourcePlugin):
    NAME = "failing-one"
    ENABLED = True

    def discover_jobs(self, query, location="", company="", **kwargs):
        raise RuntimeError("upstream unavailable")


def test_run_discover_for_api_upserts_and_persists_state_store(tmp_path: Path):
    SessionLocal, Job, init_db = ingest_mod._load_api_models(f"sqlite:///{tmp_path}/api.db")
    init_db()
    store = _FakeStateStore()
    registry = FakeRegistry({"fake": FakePlugin(), "failing-one": FailingPlugin()})

    db = SessionLocal()
    try:
        res = ingest_mod.run_discover_for_api(
            db,
            Job,
            query="software developer",
            location="Perth, WA",
            state_store=store,
            registry=registry,
        )
        assert res["totals"] == {
            "ingested_new": 1,
            "updated": 0,
            "skipped": 0,
            "merged_duplicates": 0,
        }
        assert db.query(Job).count() == 1
        assert res["sources"]["fake"]["status"] == "ok"
        assert res["sources"]["fake"]["ingested_new"] == 1
        assert res["sources"]["fake"]["last_run"]
        assert res["sources"]["fake"]["last_success"]
        assert res["sources"]["fake"]["next_run_due"]
        assert res["sources"]["failing-one"]["status"] == "error"
        assert any("failing-one:" in e for e in res["errors"])

        persisted = store.get("search:source_status")
        assert isinstance(persisted, dict)
        assert persisted["fake"]["status"] == "ok"
        assert persisted["failing-one"]["status"] == "error"

        # Running a single source preserves previously stored statuses in StateStore.
        res2 = ingest_mod.run_discover_for_api(
            db,
            Job,
            query="software developer",
            location="Perth, WA",
            source="fake",
            state_store=store,
            registry=registry,
        )
        assert res2["totals"]["skipped"] == 1
        assert list(res2["sources"].keys()) == ["fake"]
        merged = store.get("search:source_status")
        assert set(merged.keys()) == {"fake", "failing-one"}
        assert merged["fake"]["skipped"] == 1
    finally:
        db.close()
