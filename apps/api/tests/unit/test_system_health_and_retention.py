"""Unit tests for Phase 11.1: leader-leased artifact retention sweep and
authenticated ``GET /api/v1/system/health`` diagnostics endpoint.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import UTC, datetime, timedelta

from _helpers import HEADERS, make_job

from src.core.retention import (
    RETENTION_LEASE_NAME,
    collect_known_artifact_keys,
    is_retention_scheduler_running,
    run_retention_sweep,
    start_retention_scheduler,
    stop_retention_scheduler,
)
from src.core.state_store import InMemoryStateStore
from src.core.storage import LocalDiskStorage, browser_upload_key, document_artifact_key
from src.models.models import Application, CoverLetter, Resume


def _make_app(
    db,
    user,
    *,
    status: str = "applied",
    screenshot_key: str | None = None,
    updated_at: datetime | None = None,
    applied_at: datetime | None = None,
    deleted_at: datetime | None = None,
) -> Application:
    job = make_job(db)
    now = datetime.now(UTC)
    row = Application(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        status=status,
        confirmation_screenshot_key=screenshot_key,
        applied_at=applied_at,
        deleted_at=deleted_at,
        created_at=updated_at or now,
        updated_at=updated_at or now,
    )
    db.add(row)
    db.commit()
    return row


def test_retention_sweep_removes_orphans_and_stale_screenshots_and_preserves_active(
    db, user, tmp_path
):
    storage = LocalDiskStorage(root=tmp_path / "artifacts")
    store = InMemoryStateStore()
    now = datetime.now(UTC)
    old_ts = now - timedelta(days=120)
    recent_ts = now - timedelta(days=15)

    # Active referenced documents (PDF, DOCX, cover letter, content artifactKey).
    res_pdf = document_artifact_key(user.id, "resume", "r1", "resume.pdf")
    res_docx = document_artifact_key(user.id, "resume", "r1", "resume.docx")
    cov_pdf = document_artifact_key(user.id, "cover_letter", "c1", "cover.pdf")
    custom_key = document_artifact_key(user.id, "resume", "r2", "custom.pdf")
    storage.put(res_pdf, b"%PDF-1.4 resume")
    storage.put(res_docx, b"PK-docx")
    storage.put(cov_pdf, b"%PDF-1.4 cover")
    storage.put(custom_key, b"%PDF-1.4 custom")

    db.add(
        Resume(
            id=str(uuid.uuid4()),
            user_id=user.id,
            kind="master",
            version=1,
            approved=True,
            content={"name": "User", "file_url": "https://example.com/not-a-key"},
            pdf_artifact_key=res_pdf,
            docx_artifact_key=res_docx,
        )
    )
    db.add(
        Resume(
            id=str(uuid.uuid4()),
            user_id=user.id,
            kind="tailored",
            version=2,
            approved=False,
            content={"name": "User", "artifactKey": custom_key},
        )
    )
    db.add(
        CoverLetter(
            id=str(uuid.uuid4()),
            user_id=user.id,
            kind="master",
            version=1,
            approved=True,
            content={"text": "Hello"},
            pdf_artifact_key=cov_pdf,
        )
    )
    db.commit()

    # 1. Terminal app > 90d -> screenshot MUST be purged.
    stale_terminal_key = document_artifact_key(user.id, "screenshots", "app-old-rej", "confirm.png")
    storage.put(stale_terminal_key, b"old-rejected-png")
    stale_terminal_app = _make_app(
        db, user, status="rejected", screenshot_key=stale_terminal_key, updated_at=old_ts
    )

    # 2. Soft-deleted app > 90d -> screenshot MUST be purged.
    stale_deleted_key = document_artifact_key(user.id, "screenshots", "app-old-del", "confirm.png")
    storage.put(stale_deleted_key, b"old-deleted-png")
    stale_deleted_app = _make_app(
        db,
        user,
        status="applied",
        screenshot_key=stale_deleted_key,
        updated_at=old_ts,
        deleted_at=old_ts,
    )

    # 3. Active in-progress app > 90d -> screenshot MUST be preserved.
    active_old_key = document_artifact_key(user.id, "screenshots", "app-active-old", "confirm.png")
    storage.put(active_old_key, b"active-old-png")
    active_old_app = _make_app(
        db, user, status="interview", screenshot_key=active_old_key, updated_at=old_ts
    )

    # 4. Recent terminal app < 90d -> screenshot MUST be preserved.
    recent_terminal_key = document_artifact_key(user.id, "screenshots", "app-rec-rej", "confirm.png")
    storage.put(recent_terminal_key, b"recent-rejected-png")
    recent_terminal_app = _make_app(
        db, user, status="rejected", screenshot_key=recent_terminal_key, updated_at=recent_ts
    )

    # 5. Aged unreferenced orphan artifacts (>15m grace window) -> MUST be purged via gc_orphans.
    orphan_a = document_artifact_key(user.id, "resume", "ghost", "orphan.pdf")
    orphan_b = f"users/{user.id}/documents/misc/unreferenced.bin"
    storage.put(orphan_a, b"orphan-a")
    storage.put(orphan_b, b"orphan-b")
    aged_orphan_epoch = time.time() - 3600
    os.utime(storage.local_path(orphan_a), (aged_orphan_epoch, aged_orphan_epoch))
    os.utime(storage.local_path(orphan_b), (aged_orphan_epoch, aged_orphan_epoch))

    # 6. Temp/browser uploads: one stale (>24h), one fresh (<24h).
    stale_temp_a = "browser-uploads/old-resume.pdf"
    stale_temp_b = browser_upload_key(user.id, "run-old", "resume.pdf")
    fresh_temp = browser_upload_key(user.id, "run-live", "resume.pdf")
    storage.put(stale_temp_a, b"stale-temp-a")
    storage.put(stale_temp_b, b"stale-temp-b")
    storage.put(fresh_temp, b"fresh-temp")
    old_epoch = time.time() - (48 * 3600)
    os.utime(storage.local_path(stale_temp_a), (old_epoch, old_epoch))
    os.utime(storage.local_path(stale_temp_b), (old_epoch, old_epoch))

    # Sanity-check collect_known_artifact_keys before sweep.
    pre_known = collect_known_artifact_keys(db)
    assert {res_pdf, res_docx, cov_pdf, custom_key, active_old_key, recent_terminal_key} <= pre_known

    result = run_retention_sweep(
        db,
        storage=storage,
        state_store=store,
        owner_id="worker-1",
        screenshot_max_age_days=90,
        temp_max_age_hours=24,
    )

    assert result["skipped"] is False
    assert result["expiredScreenshots"] == 2
    assert result["expiredTempUploads"] == 2
    assert result["orphanArtifacts"] == 2

    db.expire_all()
    assert db.get(Application, stale_terminal_app.id).confirmation_screenshot_key is None
    assert db.get(Application, stale_deleted_app.id).confirmation_screenshot_key is None
    assert db.get(Application, active_old_app.id).confirmation_screenshot_key == active_old_key
    assert (
        db.get(Application, recent_terminal_app.id).confirmation_screenshot_key
        == recent_terminal_key
    )

    # Deleted keys are gone from disk.
    for deleted_key in (stale_terminal_key, stale_deleted_key, orphan_a, orphan_b, stale_temp_a, stale_temp_b):
        assert not storage.exists(deleted_key), f"expected {deleted_key} to be deleted"

    # Active documents, preserved screenshots, and fresh in-flight temp upload survive.
    for kept_key in (res_pdf, res_docx, cov_pdf, custom_key, active_old_key, recent_terminal_key, fresh_temp):
        assert storage.exists(kept_key), f"expected {kept_key} to be preserved"

    # Lease was released in finally, so another owner can acquire immediately.
    assert store.acquire_lease(RETENTION_LEASE_NAME, "worker-2", 60.0) is True


def test_retention_sweep_respects_state_store_leader_lease(db, user, tmp_path):
    storage = LocalDiskStorage(root=tmp_path / "artifacts")
    store = InMemoryStateStore()
    orphan_key = f"users/{user.id}/documents/resume/orphan/file.pdf"
    storage.put(orphan_key, b"orphan-bytes")
    aged_epoch = time.time() - 3600
    os.utime(storage.local_path(orphan_key), (aged_epoch, aged_epoch))

    # Another replica holds the leader lease.
    assert store.acquire_lease(RETENTION_LEASE_NAME, "other-replica", 300.0) is True

    skipped = run_retention_sweep(
        db,
        storage=storage,
        state_store=store,
        owner_id="this-replica",
    )
    assert skipped == {
        "skipped": True,
        "reason": "lease_held",
        "expiredScreenshots": 0,
        "orphanArtifacts": 0,
        "expiredTempUploads": 0,
    }
    assert storage.exists(orphan_key)

    # Once released, this replica acquires the lease and purges the orphan.
    assert store.release_lease(RETENTION_LEASE_NAME, "other-replica") is True
    ran = run_retention_sweep(
        db,
        storage=storage,
        state_store=store,
        owner_id="this-replica",
    )
    assert ran["skipped"] is False
    assert ran["orphanArtifacts"] == 1
    assert not storage.exists(orphan_key)


def test_retention_sweep_protects_whatsapp_session_and_in_flight_grace_window(db, user, tmp_path):
    storage = LocalDiskStorage(root=tmp_path / "artifacts")
    store = InMemoryStateStore()

    wa_cookies = f"users/{user.id}/whatsapp-session/Default/Cookies"
    fresh_in_flight = document_artifact_key(user.id, "resume", "inflight-1", "export.pdf")
    aged_orphan = document_artifact_key(user.id, "resume", "aged-orphan-1", "stale.pdf")

    storage.put(wa_cookies, b"sqlite-cookies-bytes")
    storage.put(fresh_in_flight, b"%PDF-1.4 fresh-before-commit")
    storage.put(aged_orphan, b"%PDF-1.4 old-orphan")

    # Age both the WhatsApp session cookie (48h) and the aged orphan (30m); leave fresh_in_flight fresh (<15m).
    very_old = time.time() - (48 * 3600)
    older_than_grace = time.time() - 1800
    os.utime(storage.local_path(wa_cookies), (very_old, very_old))
    os.utime(storage.local_path(aged_orphan), (older_than_grace, older_than_grace))

    result = run_retention_sweep(
        db,
        storage=storage,
        state_store=store,
        owner_id="grace-worker",
        in_flight_grace_seconds=900.0,
    )
    assert result["skipped"] is False
    assert result["orphanArtifacts"] == 1
    assert storage.exists(wa_cookies) is True
    assert storage.exists(fresh_in_flight) is True
    assert storage.exists(aged_orphan) is False

    # Temp upload within in_flight_grace_seconds must remain protected even when temp_max_age_hours=0.
    fresh_temp = f"users/{user.id}/browser-uploads/temp-fresh.pdf"
    aged_temp = f"users/{user.id}/browser-uploads/temp-aged.pdf"
    storage.put(fresh_temp, b"%PDF-1.4 fresh-temp")
    storage.put(aged_temp, b"%PDF-1.4 aged-temp")
    os.utime(storage.local_path(aged_temp), (older_than_grace, older_than_grace))

    temp_res = run_retention_sweep(
        db,
        storage=storage,
        state_store=store,
        owner_id="grace-temp-worker",
        temp_max_age_hours=0,
        in_flight_grace_seconds=900.0,
    )
    assert temp_res["skipped"] is False
    assert temp_res["expiredTempUploads"] == 1
    assert storage.exists(fresh_temp) is True
    assert storage.exists(aged_temp) is False


def test_retention_scheduler_start_stop_and_disable(monkeypatch):
    stop_retention_scheduler()
    monkeypatch.setenv("CIOS_RETENTION_SCHEDULER_ENABLED", "0")
    assert start_retention_scheduler(interval_seconds=60.0) is None
    assert is_retention_scheduler_running() is False

    monkeypatch.setenv("CIOS_RETENTION_SCHEDULER_ENABLED", "1")
    thread = start_retention_scheduler(interval_seconds=3600.0)
    try:
        assert thread is not None
        assert thread.daemon is True
        assert is_retention_scheduler_running() is True
        # Idempotent call returns the same running thread.
        assert start_retention_scheduler(interval_seconds=3600.0) is thread
    finally:
        stop_retention_scheduler()
    assert is_retention_scheduler_running() is False


def test_system_health_requires_authentication(client):
    resp = client.get("/api/v1/system/health")
    assert resp.status_code == 401


def test_system_health_returns_schema_and_redacts_paths_and_secrets(
    client, tmp_path, monkeypatch
):
    from src.core import state_store as state_store_mod
    from src.core import storage as storage_mod
    from src.routers import search_status as search_status_mod

    storage_dir = tmp_path / "secret_host_dir" / "artifacts"
    local_storage = LocalDiskStorage(root=storage_dir)
    local_storage.put("users/u1/documents/resume/r1/file.pdf", b"1234567890")
    local_storage.put("users/u1/documents/resume/r2/file.docx", b"abcdef")
    monkeypatch.setattr(storage_mod, "_STORAGE", local_storage)

    isolated_store = InMemoryStateStore()
    monkeypatch.setattr(state_store_mod, "_STATE_STORE", isolated_store)
    monkeypatch.setattr(search_status_mod, "_STATUS_FILE", tmp_path / "missing-status.json")

    secret_probe = "sk-live-super-secret-value-99999"
    monkeypatch.setenv("CIOS_SECRET_PROBE_TEST", secret_probe)

    resp = client.get("/api/v1/system/health", headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()

    assert set(body.keys()) == {
        "status",
        "version",
        "timestamp",
        "database",
        "plugins",
        "search",
        "vault",
        "storage",
    }
    assert body["status"] == "healthy"
    assert body["version"] == "1.0.0"
    assert isinstance(body["timestamp"], str) and "T" in body["timestamp"]

    assert body["database"]["status"] == "ok"
    assert body["database"]["journalMode"] in {"wal", "memory", "delete", "other"}
    assert body["database"]["integrity"] == "ok"

    assert body["plugins"]["loaded"] >= 1
    assert 0 <= body["plugins"]["enabled"] <= body["plugins"]["loaded"]

    assert body["search"] == {
        "status": "idle",
        "healthySources": 0,
        "totalSources": 0,
    }

    assert body["vault"]["status"] == "ok"
    assert body["vault"]["backend"] == "env"

    assert body["storage"] == {
        "backend": "local",
        "artifactCount": 2,
        "totalBytes": 16,
    }

    # Strict redaction check: zero raw host paths, DB filenames, or secrets.
    serialized = json.dumps(body)
    for forbidden in (
        "C:\\",
        "c:\\",
        "C:/",
        "c:/",
        "/Users/",
        "/home/",
        "cios.db",
        "secret_host_dir",
        str(tmp_path),
        str(storage_dir),
        secret_probe,
        os.environ["CIOS_INSTALL_TOKEN"],
        os.environ["CIOS_JWT_SECRET"],
    ):
        assert forbidden not in serialized, f"Leaked forbidden fragment {forbidden!r} in {serialized}"


def test_system_health_reports_search_ok_and_degraded_states(client, tmp_path, monkeypatch):
    from src.core import state_store as state_store_mod
    from src.routers import search_status as search_status_mod

    isolated_store = InMemoryStateStore()
    monkeypatch.setattr(state_store_mod, "_STATE_STORE", isolated_store)
    monkeypatch.setattr(search_status_mod, "_STATUS_FILE", tmp_path / "missing-status.json")

    search_status_mod.record_search_status(
        {
            "greenhouse": {"status": "ok", "fetched": 12},
            "lever": {"status": "ok", "fetched": 5},
            "seek": {"status": "disabled"},
        }
    )
    ok_resp = client.get("/api/v1/system/health", headers=HEADERS)
    assert ok_resp.status_code == 200
    ok_body = ok_resp.json()
    assert ok_body["search"] == {"status": "ok", "healthySources": 2, "totalSources": 2}
    assert ok_body["status"] == "healthy"

    # Mark one source degraded with an error containing a fake path — path must not leak.
    search_status_mod.record_search_status(
        {
            "lever": {
                "status": "error",
                "error": "failed reading C:\\Users\\secret\\cios.db",
            }
        }
    )
    deg_resp = client.get("/api/v1/system/health", headers=HEADERS)
    assert deg_resp.status_code == 200
    deg_body = deg_resp.json()
    assert deg_body["search"] == {"status": "degraded", "healthySources": 1, "totalSources": 2}
    assert deg_body["status"] == "degraded"
    assert "C:\\" not in json.dumps(deg_body)
    assert "cios.db" not in json.dumps(deg_body)


def test_system_health_scopes_storage_to_non_admin_user(client, db, tmp_path, monkeypatch):
    from src.core import state_store as state_store_mod
    from src.core import storage as storage_mod
    from src.core.security import create_access_token
    from src.models.models import User

    other = User(id=str(uuid.uuid4()), email="member-health@example.com", name="Member", role="user")
    db.add(other)
    db.commit()
    member_headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(other.id), role='user')}"}

    local_storage = LocalDiskStorage(root=tmp_path / "scoped_artifacts")
    local_storage.put(f"users/{other.id}/documents/resume/r1/mine.pdf", b"12345")
    local_storage.put("users/other-tenant/documents/resume/r2/theirs.pdf", b"1234567890")
    monkeypatch.setattr(storage_mod, "_STORAGE", local_storage)
    monkeypatch.setattr(state_store_mod, "_STATE_STORE", InMemoryStateStore())

    # Non-admin sees only their own prefix.
    member_resp = client.get("/api/v1/system/health", headers=member_headers)
    assert member_resp.status_code == 200
    assert member_resp.json()["storage"] == {
        "backend": "local",
        "artifactCount": 1,
        "totalBytes": 5,
    }

    # Owner/admin sees global storage totals.
    owner_resp = client.get("/api/v1/system/health", headers=HEADERS)
    assert owner_resp.status_code == 200
    assert owner_resp.json()["storage"] == {
        "backend": "local",
        "artifactCount": 2,
        "totalBytes": 15,
    }


def test_purge_old_log_files_age_extensions_and_symlink_guard(tmp_path):
    import pytest

    from src.core.retention import purge_old_log_files

    log_dir = tmp_path / "logs"
    nested = log_dir / "nested"
    nested.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    old_epoch = time.time() - (20 * 86400)
    fresh_epoch = time.time() - (2 * 86400)

    old_log = log_dir / "api.log"
    old_jsonl = nested / "events.jsonl"
    fresh_log = log_dir / "today.log"
    protected_db = log_dir / "cios.db"
    other_txt = log_dir / "notes.txt"
    outside_old_log = outside_dir / "secret.log"

    for p, mtime in (
        (old_log, old_epoch),
        (old_jsonl, old_epoch),
        (fresh_log, fresh_epoch),
        (protected_db, old_epoch),
        (other_txt, old_epoch),
        (outside_old_log, old_epoch),
    ):
        p.write_text("entry\n", encoding="utf-8")
        os.utime(p, (mtime, mtime))

    symlink_created = False
    symlink_file = log_dir / "escape.log"
    symlink_dir = log_dir / "escape_dir"
    try:
        symlink_file.symlink_to(outside_old_log)
        symlink_dir.symlink_to(outside_dir, target_is_directory=True)
        symlink_created = True
    except (OSError, NotImplementedError):
        pass

    assert purge_old_log_files(tmp_path / "does-not-exist", max_age_days=14) == 0
    purged = purge_old_log_files(log_dir, max_age_days=14)
    assert purged == 2
    assert not old_log.exists()
    assert not old_jsonl.exists()
    assert fresh_log.exists()
    assert protected_db.exists()
    assert other_txt.exists()
    assert outside_old_log.exists()

    if symlink_created:
        assert symlink_file.is_symlink()
        assert symlink_dir.is_symlink()
    else:
        # Also verify symlink target dir itself is refused when symlink API unavailable.
        pytest.skip("OS denied symlink creation; core age/extension checks passed")


def test_retention_sweep_invokes_log_purge(db, tmp_path):
    storage = LocalDiskStorage(root=tmp_path / "artifacts")
    store = InMemoryStateStore()
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    old_log = log_dir / "old.log"
    old_log.write_text("stale\n", encoding="utf-8")
    old_epoch = time.time() - (30 * 86400)
    os.utime(old_log, (old_epoch, old_epoch))

    res = run_retention_sweep(
        db,
        storage=storage,
        state_store=store,
        owner_id="log-sweep-worker",
        log_dir=log_dir,
        log_max_age_days=14,
    )
    assert res["skipped"] is False
    assert res["expiredLogs"] == 1
    assert not old_log.exists()


def test_system_ops_endpoints_require_auth(client):
    assert client.get("/api/v1/system/plugins").status_code == 401
    assert client.get("/api/v1/system/cost-ledger").status_code == 401
    assert client.get("/api/v1/system/errors").status_code == 401


def test_system_plugins_endpoint_shape(client):
    resp = client.get("/api/v1/system/plugins", headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert "plugins" in body and isinstance(body["plugins"], list) and len(body["plugins"]) >= 1
    for item in body["plugins"]:
        assert set(item.keys()) == {"id", "enabled", "loaded", "routesCount"}
        assert isinstance(item["id"], str)
        assert isinstance(item["enabled"], bool)
        assert item["loaded"] is True
        assert isinstance(item["routesCount"], int) and item["routesCount"] >= 1


def test_system_cost_ledger_scoping_and_csv_formula_neutralization(client, db, user):
    from decimal import Decimal

    from src.core.security import create_access_token
    from src.models.models import AgentRun, User

    other = User(id=str(uuid.uuid4()), email="member-cost@example.com", name="Cost User", role="user")
    db.add(other)
    db.commit()
    member_headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(other.id), role='user')}"}

    db.add_all([
        AgentRun(
            id=str(uuid.uuid4()),
            user_id=other.id,
            trace_id=str(uuid.uuid4()),
            kind="chat",
            model="=CMD|' /C calc'!A0",
            status="succeeded",
            cost_usd=Decimal("1.2500"),
            cost_aud=Decimal("1.9000"),
            created_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
        ),
        AgentRun(
            id=str(uuid.uuid4()),
            user_id=user.id,
            trace_id=str(uuid.uuid4()),
            kind="chat",
            model="+evil-model",
            status="succeeded",
            cost_usd=Decimal("0.5000"),
            cost_aud=Decimal("0.7500"),
            created_at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
        ),
    ])
    db.commit()

    # Non-admin only sees their own run.
    member_json = client.get("/api/v1/system/cost-ledger", headers=member_headers)
    assert member_json.status_code == 200
    assert member_json.json()["totals"] == {"runs": 1, "totalCostUsd": 1.25, "totalCostAud": 1.9}

    # Owner sees all runs.
    owner_json = client.get("/api/v1/system/cost-ledger", headers=HEADERS)
    assert owner_json.status_code == 200
    assert owner_json.json()["totals"] == {"runs": 2, "totalCostUsd": 1.75, "totalCostAud": 2.65}

    # CSV neutralizes formula injection prefixes.
    csv_resp = client.get("/api/v1/system/cost-ledger?format=csv", headers=HEADERS)
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    csv_text = csv_resp.text
    assert "'=CMD|' /C calc'!A0" in csv_text
    assert "'+evil-model" in csv_text

    # Reject unsupported format.
    assert client.get("/api/v1/system/cost-ledger?format=xml", headers=HEADERS).status_code == 400


def test_system_errors_scoping_limit_and_redaction(client, db, user):
    from src.core.audit import write_audit
    from src.core.security import create_access_token
    from src.models.models import User

    other = User(id=str(uuid.uuid4()), email="member-err@example.com", name="Err User", role="user")
    db.add(other)
    db.commit()
    member_headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(other.id), role='user')}"}

    write_audit(
        db,
        actor=f"user:{other.id}",
        action="calendar.event_failed",
        entity_type="calendar-event",
        entity_id="ev-1",
        user_id=other.id,
        details={"reason": "boom at C:\\Users\\secret\\cios.db with sk-live-secret-token-123456"},
    )
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="email.sync_error",
        entity_type="email",
        entity_id="em-1",
        user_id=user.id,
        details={"reason": "failed reading /home/alice/secrets.txt"},
    )
    write_audit(
        db,
        actor=f"user:{other.id}",
        action="application.created",
        entity_type="application",
        entity_id="app-1",
        user_id=other.id,
        details={"note": "normal event"},
    )
    db.commit()

    # Non-admin sees only their own error/failure entries (not normal events, not owner errors).
    member_resp = client.get("/api/v1/system/errors?limit=10", headers=member_headers)
    assert member_resp.status_code == 200
    member_errors = member_resp.json()["errors"]
    assert len(member_errors) == 1
    assert member_errors[0]["action"] == "calendar.event_failed"
    serialized = json.dumps(member_errors)
    assert "C:\\Users\\secret" not in serialized
    assert "sk-live-secret-token-123456" not in serialized
    assert "[REDACTED:path]" in serialized

    # Admin sees both errors and respects limit.
    owner_all = client.get("/api/v1/system/errors?limit=50", headers=HEADERS).json()["errors"]
    assert {row["action"] for row in owner_all} == {"calendar.event_failed", "email.sync_error"}
    assert "/home/alice" not in json.dumps(owner_all)
    owner_limited = client.get("/api/v1/system/errors?limit=1", headers=HEADERS).json()["errors"]
    assert len(owner_limited) == 1


def test_search_scheduler_env_gate_and_leader_lease(monkeypatch):
    from src import main as main_mod

    main_mod.stop_search_scheduler()
    monkeypatch.delenv("CIOS_SEARCH_SCHEDULER_ENABLED", raising=False)
    assert main_mod.start_search_scheduler() is None
    assert main_mod.is_search_scheduler_running() is False

    monkeypatch.setenv("CIOS_SEARCH_SCHEDULER_ENABLED", "0")
    assert main_mod.start_search_scheduler() is None
    assert main_mod.is_search_scheduler_running() is False

    monkeypatch.setenv("CIOS_SEARCH_SCHEDULER_ENABLED", "1")
    thread = main_mod.start_search_scheduler(interval_hours=6)
    try:
        assert thread is not None and thread.daemon is True
        assert main_mod.is_search_scheduler_running() is True
        assert main_mod.start_search_scheduler(interval_hours=6) is thread
    finally:
        main_mod.stop_search_scheduler()
    assert main_mod.is_search_scheduler_running() is False

    store = InMemoryStateStore()
    assert store.acquire_lease(main_mod.SEARCH_DISCOVER_LEASE_NAME, "other-node", 300.0) is True
    calls = []
    skipped = main_mod.run_scheduled_search_discovery(
        state_store=store,
        owner_id="this-node",
        discover_fn=lambda: calls.append(1),
    )
    assert skipped == {"skipped": True, "reason": "lease_held"}
    assert calls == []

    assert store.release_lease(main_mod.SEARCH_DISCOVER_LEASE_NAME, "other-node") is True
    ran = main_mod.run_scheduled_search_discovery(
        state_store=store,
        owner_id="this-node",
        discover_fn=lambda: {"ok": True},
    )
    assert ran == {"skipped": False, "result": {"ok": True}}
