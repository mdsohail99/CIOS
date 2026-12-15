"""Multi-profile management, per-profile master resumes, and migration 0010."""
from __future__ import annotations

import os
import sqlite3
import uuid

from _helpers import make_job

from src.models.models import Profile


def _register_and_headers(client, email="multi@example.com", password="simplepass", name="Ada", profile_name="Backend"):
    r = client.post("/auth/register", json={
        "email": email, "password": password, "name": name, "profileName": profile_name,
    })
    assert r.status_code == 201, r.text
    body = r.json()
    client.cookies.clear()
    return {"Authorization": f"Bearer {body['accessToken']}"}, body


def test_list_create_switch_update_delete_profiles(client, db):
    auth, reg = _register_and_headers(client, profile_name="Backend")
    uid = reg["user"]["id"]

    # Initial profile exists and is active.
    listed = client.get("/api/v1/profiles", headers=auth)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1
    p1 = listed.json()[0]
    assert p1["name"] == "Backend" and p1["isActive"] is True

    # Cannot delete the only profile.
    assert client.delete(f"/api/v1/profiles/{p1['id']}", headers=auth).status_code == 409

    # Create a second profile with distinct targeting and activate it.
    c2 = client.post("/api/v1/profiles", headers=auth, json={
        "name": "AI Consultant",
        "locations": ["Remote"],
        "remotePreference": "remote",
        "jobTypes": ["contract"],
        "roles": ["AI Engineer"],
        "industries": ["AI"],
        "salaryMin": 140000,
        "minMatch": 50,
        "blocklistedCompanies": ["BadCorp"],
        "activate": True,
    })
    assert c2.status_code == 201, c2.text
    p2 = c2.json()
    assert p2["isActive"] is True
    assert p2["locations"] == ["Remote"]
    assert p2["remotePreference"] == "remote"

    # Settings reflects the newly active profile's targeting rules.
    s = client.get("/api/v1/settings", headers=auth).json()
    assert s["activeProfileId"] == p2["id"]
    assert s["activeProfileName"] == "AI Consultant"
    assert s["locations"] == ["Remote"]
    assert s["jobTypes"] == ["contract"]
    assert s["salaryMin"] == 140000.0
    assert s["minMatch"] == 50
    assert s["blocklistedCompanies"] == ["BadCorp"]

    # Account-wide timezone persists when switching between profiles.
    assert client.patch("/api/v1/settings", headers=auth, json={"timezone": "Australia/Sydney"}).status_code == 200
    act1 = client.post(f"/api/v1/profiles/{p1['id']}/activate", headers=auth)
    assert act1.status_code == 200 and act1.json()["isActive"] is True
    s_back = client.get("/api/v1/settings", headers=auth).json()
    assert s_back["activeProfileId"] == p1["id"]
    assert s_back["locations"] == []
    assert s_back["salaryMin"] is None
    assert s_back["timezone"] == "Australia/Sydney"

    # Update profile 1 name and delete profile 2 cleanly.
    upd = client.patch(f"/api/v1/profiles/{p1['id']}", headers=auth, json={"name": "Platform Lead"})
    assert upd.status_code == 200 and upd.json()["name"] == "Platform Lead"
    d = client.delete(f"/api/v1/profiles/{p2['id']}", headers=auth)
    assert d.status_code == 200 and d.json()["deleted"] is True
    assert db.query(Profile).filter(Profile.user_id == uid).count() == 1


def test_per_profile_master_resumes_tailoring_and_apply_isolation(client, db):
    auth, _reg = _register_and_headers(client, email="resumes@example.com", profile_name="Python Track")
    p1 = client.get("/api/v1/profiles", headers=auth).json()[0]

    # Save & approve a master resume on Profile 1.
    r1 = client.put("/api/v1/resumes/master", headers=auth, json={
        "content": {"headline": "Python Engineer", "skills": ["python", "fastapi"]},
    })
    assert r1.status_code == 200, r1.text
    assert r1.json()["profileId"] == p1["id"] and r1.json()["version"] == 1
    app_r1 = client.post(f"/api/v1/resumes/{r1.json()['id']}/approve", headers=auth)
    assert app_r1.status_code == 200 and app_r1.json()["approved"] is True

    # Create Profile 2 and activate it: its master resume must start empty (404).
    p2 = client.post("/api/v1/profiles", headers=auth, json={
        "name": "Frontend Track",
        "activate": True,
    }).json()
    assert client.get("/api/v1/resumes/master", headers=auth).status_code == 404

    # Save a separate master resume on Profile 2 (starts at v1 for Profile 2).
    r2 = client.put("/api/v1/resumes/master", headers=auth, json={
        "content": {"headline": "React Engineer", "skills": ["react", "typescript"]},
    })
    assert r2.status_code == 200
    assert r2.json()["profileId"] == p2["id"] and r2.json()["version"] == 1

    # Profile 1's master resume is untouched and retrievable via ?profileId= or activation.
    p1_master = client.get(f"/api/v1/resumes/master?profileId={p1['id']}", headers=auth)
    assert p1_master.status_code == 200
    assert p1_master.json()["content"]["headline"] == "Python Engineer"

    # Skills gap and tailoring follow the active profile's master resume.
    from src.models.models import JobSkill, Skill

    job = make_job(db, title="Frontend Role", description="Need react and python")
    s_react = Skill(id=str(uuid.uuid4()), name="react")
    s_py = Skill(id=str(uuid.uuid4()), name="python")
    db.add_all([s_react, s_py])
    db.flush()
    db.add_all([
        JobSkill(id=str(uuid.uuid4()), job_id=job.id, skill_id=s_react.id, required=True),
        JobSkill(id=str(uuid.uuid4()), job_id=job.id, skill_id=s_py.id, required=True),
    ])
    db.commit()

    gap2 = client.get(f"/api/v1/skills/gap?jobId={job.id}", headers=auth).json()
    assert gap2["matched"] == ["react"] and gap2["missing"] == ["python"]

    tailored2 = client.post(f"/api/v1/jobs/{job.id}/tailor-resume", headers=auth).json()
    assert tailored2["profileId"] == p2["id"]
    assert tailored2["content"]["headline"] == "React Engineer"

    # Applying records the active profile_id on the Application.
    applied = client.post(
        f"/api/v1/jobs/{job.id}/apply",
        json={"mode": "review"},
        headers={**auth, "Idempotency-Key": "mp-apply-1"},
    )
    assert applied.status_code == 201, applied.text
    assert applied.json()["profileId"] == p2["id"]
    assert applied.json()["resumeId"] == r2.json()["id"]


def test_migration_0010_drops_unique_user_id_and_backfills_resumes(tmp_path, monkeypatch):
    """Simulate a pre-0010 SQLite database (with unique ix_profiles_user_id
    and no profile_id on resumes), stamp at 0009, upgrade to head (0010),
    and verify multi-profile inserts + resume backfill work."""
    from alembic.config import Config

    from alembic import command

    db_path = tmp_path / "upgrade-0010.db"
    conn = sqlite3.connect(db_path)
    uid = str(uuid.uuid4())
    pid = str(uuid.uuid4())
    rid = str(uuid.uuid4())
    now = "2026-12-01T00:00:00+00:00"
    conn.executescript(f"""
        CREATE TABLE users (
            id VARCHAR(36) PRIMARY KEY, email VARCHAR(320) NOT NULL UNIQUE,
            name VARCHAR(200), password_hash TEXT, auth_provider VARCHAR(50),
            auth_subject VARCHAR(200), role VARCHAR(20) NOT NULL DEFAULT 'user',
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        CREATE TABLE profiles (
            id VARCHAR(36) PRIMARY KEY, user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            location JSON NOT NULL DEFAULT '[]', remote_preference VARCHAR(20),
            job_types JSON NOT NULL DEFAULT '[]', industries JSON NOT NULL DEFAULT '[]',
            roles JSON NOT NULL DEFAULT '[]', salary_min NUMERIC(12,2),
            salary_must_be_disclosed BOOLEAN NOT NULL DEFAULT 0, experience_years INTEGER,
            blocklisted_companies JSON NOT NULL DEFAULT '[]', blocklisted_keywords JSON NOT NULL DEFAULT '[]',
            notification_preferences JSON NOT NULL DEFAULT '{{}}', timezone VARCHAR(100),
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        CREATE UNIQUE INDEX ix_profiles_user_id ON profiles (user_id);
        CREATE TABLE resumes (
            id VARCHAR(36) PRIMARY KEY, user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind VARCHAR(20) NOT NULL, version INTEGER NOT NULL DEFAULT 1,
            job_id VARCHAR(36), approved BOOLEAN NOT NULL DEFAULT 0,
            content JSON NOT NULL DEFAULT '{{}}', ats_score INTEGER, diff_vs_master JSON,
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        CREATE TABLE applications (
            id VARCHAR(36) PRIMARY KEY, user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            job_id VARCHAR(36) NOT NULL, status VARCHAR(30) NOT NULL, mode VARCHAR(20) NOT NULL,
            resume_id VARCHAR(36), cover_letter_id VARCHAR(36), idempotency_key VARCHAR(128),
            auto_applied_date DATE, applied_at DATETIME,
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        INSERT INTO users (id, email, name, role, created_at, updated_at) VALUES ('{uid}', 'u@example.com', 'Ada', 'owner', '{now}', '{now}');
        INSERT INTO profiles (id, user_id, created_at, updated_at) VALUES ('{pid}', '{uid}', '{now}', '{now}');
        INSERT INTO resumes (id, user_id, kind, version, approved, content, created_at, updated_at)
            VALUES ('{rid}', '{uid}', 'master', 1, 1, '{{"skills":["python"]}}', '{now}', '{now}');
    """)
    conn.commit()
    conn.close()

    monkeypatch.setenv("CIOS_DATABASE_URL", f"sqlite:///{db_path}")
    ini = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini"))
    cfg = Config(ini)
    cfg.set_main_option("script_location", os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "alembic")))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

    command.stamp(cfg, "0009_rename_cost_cap_key")
    command.upgrade(cfg, "head")
    # Re-running upgrade is an idempotent no-op.
    command.upgrade(cfg, "head")

    conn = sqlite3.connect(db_path)
    # Existing resume was backfilled to the user's active profile.
    row = conn.execute("SELECT profile_id FROM resumes WHERE id = ?", (rid,)).fetchone()
    assert row == (pid,)
    # Second profile for the same user now succeeds (unique index on user_id was dropped).
    pid2 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO profiles (id, user_id, name, is_active, created_at, updated_at) VALUES (?, ?, 'Secondary', 0, ?, ?)",
        (pid2, uid, now, now),
    )
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM profiles WHERE user_id = ?", (uid,)).fetchone()[0] == 2
    conn.close()


def test_create_profile_enforces_max_profiles_per_user(client, db, user):
    from _helpers import HEADERS

    from src.core.profiles import MAX_PROFILES_PER_USER
    from src.models.models import Profile

    # POST /api/v1/profiles auto-creates the default active profile when none exists.
    current = max(db.query(Profile).filter(Profile.user_id == user.id).count(), 1)
    for idx in range(MAX_PROFILES_PER_USER - current):
        r = client.post("/api/v1/profiles", json={"name": f"Track {idx}"}, headers=HEADERS)
        assert r.status_code == 201, r.text
    blocked = client.post("/api/v1/profiles", json={"name": "Overflow"}, headers=HEADERS)
    assert blocked.status_code == 409
    assert "Profile limit reached" in blocked.text
