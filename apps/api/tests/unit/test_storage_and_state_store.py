"""Phase 0.5 tests: ArtifactStorage, StateStore, cascade document delete & jobs/discover."""
from __future__ import annotations

import os
import subprocess
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from _helpers import HEADERS, make_job
from sqlalchemy import text

from src.core.auth_providers import consume_oauth_state, new_oauth_state
from src.core.state_store import (
    InMemoryStateStore,
    RedisStateStore,
    get_state_store,
    reset_state_store,
)
from src.core.storage import (
    LocalDiskStorage,
    S3ArtifactStorage,
    browser_upload_key,
    document_artifact_key,
    get_artifact_storage,
    reset_artifact_storage,
    user_artifact_prefix,
)
from src.models.models import Application, AuditLog, CoverLetter, Profile, Resume
from src.plugins.agent import browser_store
from src.services.gmail_sync import _consume_oauth_state, _register_oauth_state


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# --- ArtifactStorage --------------------------------------------------------

def test_local_disk_storage_crud_prefix_and_gc(tmp_path):
    storage = LocalDiskStorage(tmp_path / "artifacts")
    key1 = document_artifact_key("u1", "resume", "doc-1", "cv.txt")
    key2 = document_artifact_key("u1", "resume", "doc-1", "extra.txt")
    key3 = browser_upload_key("u1", "run-1", "upload.txt")
    other_user = document_artifact_key("u2", "resume", "doc-2", "cv.txt")

    assert storage.put(key1, b"hello resume", content_type="text/plain") == key1
    storage.put(key2, b"extra")
    storage.put(key3, b"browser-bytes")
    storage.put(other_user, b"user-2")

    assert storage.exists(key1) is True
    assert storage.get(key1) == b"hello resume"
    assert storage.local_path(key1).is_file()
    assert storage.list_keys(user_artifact_prefix("u1")) == sorted([key1, key2, key3])

    # Owner-only permissions on the written file.
    file_path = storage.local_path(key1)
    if os.name == "posix":
        assert (file_path.stat().st_mode & 0o777) == 0o600
    elif os.name == "nt":
        acl = subprocess.run(["icacls", str(file_path)], capture_output=True, text=True, check=True).stdout
        assert "Everyone" not in acl and "BUILTIN\\Users" not in acl

    # gc_orphans removes everything under u1 except key1.
    removed = storage.gc_orphans({key1}, prefix=user_artifact_prefix("u1"))
    assert removed == 2
    assert storage.exists(key1) is True
    assert storage.exists(key2) is False
    assert storage.exists(key3) is False
    assert storage.exists(other_user) is True

    # delete_prefix cleans up u1 completely without touching u2.
    assert storage.delete_prefix(user_artifact_prefix("u1")) == 1
    assert storage.list_keys(user_artifact_prefix("u1")) == []
    assert storage.exists(other_user) is True
    assert storage.delete(other_user) is True
    assert storage.delete(other_user) is False
    assert storage.get(other_user) is None


@pytest.mark.parametrize("bad_key", [
    "",
    "../escape.txt",
    "users/u1/../../etc/passwd",
    "/leading/slash.txt",
    "back\\slash.txt",
    "C:drive.txt",
    "users/u1/bad\x00name.txt",
    "users//double.txt",
    "users/./dot.txt",
])
def test_local_disk_storage_rejects_path_traversal(tmp_path, bad_key):
    storage = LocalDiskStorage(tmp_path / "artifacts")
    with pytest.raises(ValueError):
        storage.put(bad_key, b"x")
    with pytest.raises(ValueError):
        storage.local_path(bad_key)


def test_s3_storage_seam_raises_not_implemented():
    s3 = S3ArtifactStorage(bucket="cios-test")
    with pytest.raises(NotImplementedError):
        s3.put("users/u1/a.txt", b"x")
    with pytest.raises(NotImplementedError):
        s3.get("users/u1/a.txt")


# --- StateStore -------------------------------------------------------------

def test_in_memory_state_store_ttl_consume_once_rate_limit_and_leases():
    clock = _FakeClock()
    store = InMemoryStateStore(clock=clock)

    # TTL expiry.
    store.set("k1", "val1", ttl_seconds=10.0)
    assert store.get("k1") == "val1"
    clock.advance(9.9)
    assert store.get("k1") == "val1"
    clock.advance(0.2)
    assert store.get("k1") is None

    # Atomic single-use consume_once (sequential + concurrent replay).
    store.set("nonce", {"user": "u1"}, ttl_seconds=30.0)
    assert store.consume_once("nonce") == {"user": "u1"}
    assert store.consume_once("nonce") is None

    store.set("race-nonce", "winner", ttl_seconds=30.0)
    winners: list[object] = []
    barrier = threading.Barrier(8)

    def _attempt():
        barrier.wait()
        val = store.consume_once("race-nonce")
        if val is not None:
            winners.append(val)

    threads = [threading.Thread(target=_attempt) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert winners == ["winner"]

    # Sliding-window rate limiting.
    assert store.check_rate_limit("rl:u1", limit=2, window_seconds=60.0) is True
    clock.advance(10.0)
    assert store.check_rate_limit("rl:u1", limit=2, window_seconds=60.0) is True
    assert store.check_rate_limit("rl:u1", limit=2, window_seconds=60.0) is False
    clock.advance(51.0)  # first entry aged out
    assert store.check_rate_limit("rl:u1", limit=2, window_seconds=60.0) is True
    store.clear_rate_limit("rl:u1")
    assert store.check_rate_limit("rl:u1", limit=1, window_seconds=60.0) is True

    # Leader lease exclusivity, renewal, release, and TTL takeover.
    assert store.acquire_lease("digest", "worker-a", ttl_seconds=30.0) is True
    assert store.acquire_lease("digest", "worker-b", ttl_seconds=30.0) is False
    assert store.renew_lease("digest", "worker-b", ttl_seconds=30.0) is False
    assert store.renew_lease("digest", "worker-a", ttl_seconds=30.0) is True
    assert store.release_lease("digest", "worker-b") is False
    assert store.release_lease("digest", "worker-a") is True
    assert store.acquire_lease("digest", "worker-b", ttl_seconds=5.0) is True
    clock.advance(6.0)
    assert store.acquire_lease("digest", "worker-a", ttl_seconds=10.0) is True


def test_redis_state_store_seam_raises_not_implemented():
    redis = RedisStateStore(url="redis://localhost:6379/0")
    with pytest.raises(NotImplementedError):
        redis.get("k")
    with pytest.raises(NotImplementedError):
        redis.check_rate_limit("rl:k", 5)


def test_oauth_and_browser_singletons_use_state_store_and_artifact_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    reset_artifact_storage()
    reset_state_store()
    try:
        # Auth provider OAuth state is single-use via StateStore.
        st1 = new_oauth_state("clerk")
        assert get_state_store().get(f"oauth:auth:{st1}") == "clerk"
        assert consume_oauth_state(st1) == "clerk"
        assert consume_oauth_state(st1) is None

        # Gmail/Calendar OAuth state is single-use via StateStore.
        st2 = _register_oauth_state("user-42")
        assert get_state_store().get(f"oauth:google:{st2}") == "user-42"
        assert _consume_oauth_state(st2) == "user-42"
        assert _consume_oauth_state(st2) is None

        # Browser store tracks metadata in StateStore and deletes ArtifactStorage files on close.
        run_id = str(uuid.uuid4())
        session = SimpleNamespace(run_id=run_id, user_id="user-42", job_id="job-1",
                                  paused=False, control="agent", close=lambda: None)
        browser_store.register(session)
        assert browser_store.latest_for_user("user-42") is session
        browser_store.sync_control_state(run_id, paused=True, takeover=True)
        meta = browser_store.get_control_state(run_id)
        assert meta is not None and meta["paused"] is True and meta["takeover"] is True

        storage = get_artifact_storage()
        key = browser_upload_key("user-42", run_id, "resume.txt")
        storage.put(key, b"resume-body", content_type="text/plain")
        local_file = str(storage.local_path(key))
        browser_store.register_resume_file(run_id, local_file, artifact_key=key)
        assert browser_store.resume_files(run_id) == [local_file]
        assert storage.exists(key) is True

        browser_store.close_session(run_id)
        assert storage.exists(key) is False
        assert not Path(local_file).exists()
        assert browser_store.latest_for_user("user-42") is None
    finally:
        reset_artifact_storage()
        reset_state_store()


# --- Cascade DELETE /api/v1/documents/{document_id} -------------------------

def test_delete_document_cascades_resume_and_cover_letter_under_fk_on(client, db, user, tmp_path, monkeypatch):
    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    reset_artifact_storage()
    prev_fk = db.execute(text("PRAGMA foreign_keys")).scalar()
    db.execute(text("PRAGMA foreign_keys=ON"))
    db.commit()
    try:
        # Verify SQLite FK enforcement is active on the shared test connection.
        assert db.execute(text("PRAGMA foreign_keys")).scalar() == 1

        job = make_job(db)
        resume_id = str(uuid.uuid4())
        cover_id = str(uuid.uuid4())
        resume = Resume(id=resume_id, user_id=user.id, kind="master", version=1,
                        approved=True, content={"name": "Test User"})
        cover = CoverLetter(id=cover_id, user_id=user.id, kind="tailored", version=1,
                            job_id=job.id, approved=True, content={"body": "Hello"})
        app_row = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id,
                              status="ready-to-submit", mode="review",
                              resume_id=resume_id, cover_letter_id=cover_id)
        db.add_all([resume, cover])
        db.flush()
        db.add(app_row)
        db.commit()

        storage = get_artifact_storage()
        r_key = document_artifact_key(user.id, "resume", resume_id, "cv.txt")
        c_key = document_artifact_key(user.id, "cover_letter", cover_id, "letter.txt")
        storage.put(r_key, b"resume-artifact")
        storage.put(c_key, b"cover-artifact")
        assert storage.exists(r_key) and storage.exists(c_key)

        # Delete attached Resume -> 204, Application survives with resume_id=None.
        resp1 = client.delete(f"/api/v1/documents/{resume_id}", headers=HEADERS)
        assert resp1.status_code == 204, resp1.text
        db.expire_all()
        surviving = db.query(Application).filter(Application.id == app_row.id).first()
        assert surviving is not None
        assert surviving.resume_id is None
        assert surviving.cover_letter_id == cover_id
        assert db.query(Resume).filter(Resume.id == resume_id).first() is None
        assert storage.exists(r_key) is False
        assert storage.exists(c_key) is True

        # Delete attached CoverLetter -> 204, Application survives with cover_letter_id=None.
        resp2 = client.delete(f"/api/v1/documents/{cover_id}", headers=HEADERS)
        assert resp2.status_code == 204, resp2.text
        db.expire_all()
        surviving = db.query(Application).filter(Application.id == app_row.id).first()
        assert surviving is not None
        assert surviving.resume_id is None
        assert surviving.cover_letter_id is None
        assert db.query(CoverLetter).filter(CoverLetter.id == cover_id).first() is None
        assert storage.exists(c_key) is False

        # Deleting again returns 404.
        assert client.delete(f"/api/v1/documents/{cover_id}", headers=HEADERS).status_code == 404

        audits = db.query(AuditLog).filter(AuditLog.action == "document.deleted").all()
        assert {a.entity_id for a in audits} == {resume_id, cover_id}
    finally:
        db.rollback()
        db.execute(text(f"PRAGMA foreign_keys={'ON' if prev_fk else 'OFF'}"))
        db.commit()
        reset_artifact_storage()


# --- POST /api/v1/jobs/discover + cios_search in-process import -------------

def test_jobs_discover_endpoint_returns_schema_and_audits(client, db, user, monkeypatch):
    import importlib

    jobs_router = importlib.import_module("src.plugins.jobs.router")

    profile = Profile(id=str(uuid.uuid4()), user_id=user.id, name="Backend",
                      is_active=True, roles=["Python Backend Engineer"], location=["Sydney, NSW"])
    db.add(profile)
    db.commit()

    captured: dict[str, object] = {}

    def _fake_discover(_db, *, query: str, location: str, source: str | None,
                       sources: list[str] | None = None, remote_only: bool = False):
        captured.update(
            query=query,
            location=location,
            source=source,
            sources=sources,
            remote_only=remote_only,
        )
        return {
            "ingestedNew": 3,
            "updated": 1,
            "skipped": 2,
            "mergedDuplicates": 0,
            "sourcesRun": ["remotive", "remoteok"],
            "sourceTelemetry": [
                {
                    "source": "remotive",
                    "status": "ok",
                    "fetched": 4,
                    "ingestedNew": 2,
                    "updated": 1,
                    "skipped": 1,
                    "blocked": None,
                    "breaker": "CLOSED",
                    "error": None,
                },
                {
                    "source": "remoteok",
                    "status": "ok",
                    "fetched": 2,
                    "ingestedNew": 1,
                    "updated": 0,
                    "skipped": 1,
                    "blocked": None,
                    "breaker": "CLOSED",
                    "error": None,
                },
            ],
            "errors": [],
            "message": "Found 3 new jobs and 1 updated across 2 sources.",
        }

    monkeypatch.setattr(jobs_router, "_run_search_discover", _fake_discover)

    # Empty body falls back to active profile role + location.
    r = client.post("/api/v1/jobs/discover", json={}, headers=HEADERS)
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["ingestedNew"] == 3
    assert payload["updated"] == 1
    assert payload["skipped"] == 2
    assert payload["mergedDuplicates"] == 0
    assert payload["sourcesRun"] == ["remotive", "remoteok"]
    assert payload["errors"] == []
    assert payload["message"] == "Found 3 new jobs and 1 updated across 2 sources."
    assert len(payload["sourceTelemetry"]) == 2
    assert payload["sourceTelemetry"][0]["source"] == "remotive"
    assert payload["sourceTelemetry"][0]["breaker"] == "CLOSED"
    assert captured["query"] == "Python Backend Engineer"
    assert captured["location"] == "Sydney, NSW"
    assert captured["source"] is None
    assert captured["sources"] is None
    assert captured["remote_only"] is False

    # Explicit overrides (including sources list + remoteOnly) win over defaults.
    r2 = client.post(
        "/api/v1/jobs/discover",
        json={
            "query": "Rust Engineer",
            "location": "Remote",
            "sources": ["Remotive", " remoteok ", "remotive"],
            "remoteOnly": True,
        },
        headers=HEADERS,
    )
    assert r2.status_code == 200, r2.text
    assert captured["query"] == "Rust Engineer"
    assert captured["location"] == "Remote"
    assert captured["sources"] == ["remotive", "remoteok"]
    assert captured["remote_only"] is True

    audits = db.query(AuditLog).filter(AuditLog.action == "jobs.discover_run").all()
    assert len(audits) == 2


def test_cios_search_imports_alongside_api_without_src_collision(tmp_path):
    """Importing ``src.main`` and ``cios_search.ingest`` in the same Python
    process must never clobber ``sys.modules['src']`` and must configure SQLite
    WAL + busy_timeout=5000 + foreign_keys=ON."""
    import importlib
    import sys

    src_before = sys.modules.get("src")
    jobs_router = importlib.import_module("src.plugins.jobs.router")
    search_ingest = jobs_router._load_search_ingest()
    if search_ingest is None:
        pytest.skip("cios_search package not installed yet")
    assert sys.modules.get("src") is src_before
    assert callable(getattr(search_ingest, "run_discover_for_api", None))

    db_file = tmp_path / "search_wal.db"
    SessionLocal, _Job, init_db = search_ingest._load_api_models(f"sqlite:///{db_file.as_posix()}")
    init_db()
    with SessionLocal() as session:
        assert str(session.execute(text("PRAGMA journal_mode")).scalar()).lower() == "wal"
        assert int(session.execute(text("PRAGMA busy_timeout")).scalar()) == 5000
        assert int(session.execute(text("PRAGMA foreign_keys")).scalar()) == 1


def test_discover_in_process_updates_state_store_status(db, monkeypatch):
    """Running ``_run_search_discover`` via ``cios_search.ingest.run_discover_for_api``
    records live per-source status into StateStore for GET /api/v1/search/status."""
    import importlib
    from types import SimpleNamespace as _NS

    jobs_router = importlib.import_module("src.plugins.jobs.router")
    reset_state_store()
    try:
        def _fake_run_discover(_db, _job_model, *, query, location="", source=None,
                               state_store=None, dry_run=False):
            sources = {
                "remotive": {
                    "status": "ok",
                    "fetched": 5,
                    "ingested_new": 2,
                    "updated": 0,
                    "skipped": 3,
                }
            }
            if state_store is not None:
                state_store.set("search:source_status", sources)
            return {
                "totals": {"ingested_new": 2, "updated": 0, "skipped": 3, "merged_duplicates": 0},
                "sources": sources,
            }

        monkeypatch.setattr(
            jobs_router,
            "_load_search_ingest",
            lambda: _NS(run_discover_for_api=_fake_run_discover),
        )
        res = jobs_router._run_search_discover(db, query="python", location="", source=None)
        assert res["ingestedNew"] == 2
        assert res["skipped"] == 3
        assert res["sourcesRun"] == ["remotive"]
        assert res["sourceTelemetry"] == [{
            "source": "remotive",
            "status": "ok",
            "fetched": 5,
            "ingestedNew": 2,
            "updated": 0,
            "skipped": 3,
            "blocked": None,
            "breaker": None,
            "error": None,
        }]
        assert get_state_store().get("search:source_status")["remotive"]["status"] == "ok"
    finally:
        reset_state_store()


def test_discover_forwards_sources_and_remote_only_and_populates_telemetry(db, monkeypatch):
    """Verify _run_search_discover forwards sources + remote_only to
    run_discover_for_api and surfaces per-source telemetry including
    blocked/breaker/error fields."""
    import importlib
    from types import SimpleNamespace as _NS

    jobs_router = importlib.import_module("src.plugins.jobs.router")
    seen: dict[str, object] = {}
    reset_state_store()
    try:
        def _fake_run(_db, _job_model, *, query, location="", source=None,
                      sources=None, remote_only=False, state_store=None, dry_run=False):
            seen.update(query=query, location=location, source=source,
                        sources=sources, remote_only=remote_only)
            return {
                "totals": {"ingested_new": 4, "updated": 1, "skipped": 0, "merged_duplicates": 1},
                "sources": {
                    "remotive": {
                        "status": "ok",
                        "fetched": 5,
                        "ingested_new": 4,
                        "updated": 1,
                        "skipped": 0,
                        "blocked": None,
                        "breaker": "CLOSED",
                        "error": None,
                    },
                    "linkedin": {
                        "status": "blocked",
                        "fetched": 0,
                        "ingested_new": 0,
                        "updated": 0,
                        "skipped": 0,
                        "blocked": "rate_limited",
                        "breaker": "OPEN",
                        "error": "429 Too Many Requests",
                    },
                },
            }

        monkeypatch.setattr(jobs_router, "_load_search_ingest", lambda: _NS(run_discover_for_api=_fake_run))
        res = jobs_router._run_search_discover(
            db,
            query="python",
            location="Remote",
            source=None,
            sources=["remotive", "linkedin"],
            remote_only=True,
        )
        assert seen["sources"] == ["remotive", "linkedin"]
        assert seen["remote_only"] is True
        assert res["ingestedNew"] == 4
        assert res["updated"] == 1
        assert res["mergedDuplicates"] == 1
        by_source = {t["source"]: t for t in res["sourceTelemetry"]}
        assert by_source["remotive"]["status"] == "ok"
        assert by_source["remotive"]["breaker"] == "CLOSED"
        assert by_source["linkedin"]["status"] == "blocked"
        assert by_source["linkedin"]["blocked"] == "rate_limited"
        assert by_source["linkedin"]["breaker"] == "OPEN"
        assert by_source["linkedin"]["error"] == "429 Too Many Requests"
    finally:
        reset_state_store()


def test_daily_digest_enforces_statestore_leader_lease():
    from _helpers import TestingSession

    from src.core.state_store import InMemoryStateStore
    from src.plugins.jobs.services.digest import run_daily_digest

    store = InMemoryStateStore()
    r1 = run_daily_digest(
        session_factory=TestingSession,
        state_store=store,
        owner_id="replica-1",
        release_lease_on_exit=False,
    )
    assert r1["leased"] is True

    # Second replica while lease is held must skip without running
    r2 = run_daily_digest(
        session_factory=TestingSession,
        state_store=store,
        owner_id="replica-2",
    )
    assert r2 == {"leased": False, "usersProcessed": 0, "results": []}

