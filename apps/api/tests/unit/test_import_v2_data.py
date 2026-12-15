"""Unit tests for the read-only V2 -> V3 data importer CLI (scripts/import_v2_data.py)."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

from src.models.models import Application, CoverLetter, Job, Profile, Resume


def _load_importer():
    script_path = Path(__file__).resolve().parents[4] / "scripts" / "import_v2_data.py"
    spec = importlib.util.spec_from_file_location("import_v2_data", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_v2_fixture(tmp_path: Path) -> Path:
    v2_root = tmp_path / "v2"
    (v2_root / "data").mkdir(parents=True)
    prof_dir = v2_root / "profiles" / "alice-backend"
    prof_dir.mkdir(parents=True)
    (prof_dir / "master_resume.md").write_text("# Alice Resume\nPython, SQL\n", encoding="utf-8")
    (prof_dir / "master_cover.md").write_text("Dear Hiring Team, SECRET_MARKER_COVER\n", encoding="utf-8")

    # Minimal V2 SQLite omitting many optional columns to verify graceful handling.
    conn = sqlite3.connect(v2_root / "data" / "cios.db")
    conn.execute(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, title TEXT, company_name TEXT, work_mode TEXT)"
    )
    conn.execute(
        "INSERT INTO jobs (id, title, company_name, work_mode) VALUES (?, ?, ?, ?)",
        ("v2-job-1", "Senior Python Engineer", "Acme Corp", "remote"),
    )
    conn.execute(
        "CREATE TABLE applications (id TEXT PRIMARY KEY, job_id TEXT, status TEXT, submitted_at TEXT)"
    )
    conn.execute(
        "INSERT INTO applications (id, job_id, status, submitted_at) VALUES (?, ?, ?, ?)",
        ("v2-app-1", "v2-job-1", "submitted", "2026-11-01T10:00:00Z"),
    )
    conn.commit()
    conn.close()
    return v2_root


def test_import_v2_data_dry_run_default_and_apply_idempotent(db, user, tmp_path, capsys):
    mod = _load_importer()
    v2_root = _make_v2_fixture(tmp_path)

    # 1. Dry-run mutates nothing in V3.
    dry_counts = mod.import_v2_data(v2_root, user.id, db_session=db, apply=False)
    assert dry_counts["profiles_seen"] == 1
    assert dry_counts["profiles_imported"] == 1
    assert dry_counts["resumes_imported"] == 1
    assert dry_counts["covers_imported"] == 1
    assert dry_counts["jobs_imported"] == 1
    assert dry_counts["applications_imported"] == 1

    assert db.query(Profile).filter(Profile.user_id == user.id).count() == 0
    assert db.query(Resume).filter(Resume.user_id == user.id).count() == 0
    assert db.query(CoverLetter).filter(CoverLetter.user_id == user.id).count() == 0
    assert db.query(Job).filter(Job.source == "v2-import").count() == 0
    assert db.query(Application).filter(Application.user_id == user.id).count() == 0

    # 2. Explicit --apply imports cleanly and maps 'submitted' -> 'applied'.
    apply_counts = mod.import_v2_data(v2_root, user.id, db_session=db, apply=True)
    assert apply_counts["profiles_imported"] == 1
    assert apply_counts["resumes_imported"] == 1
    assert apply_counts["covers_imported"] == 1
    assert apply_counts["jobs_imported"] == 1
    assert apply_counts["applications_imported"] == 1

    prof = db.query(Profile).filter(Profile.user_id == user.id, Profile.name == "alice-backend").first()
    assert prof is not None
    res = db.query(Resume).filter(Resume.user_id == user.id, Resume.profile_id == prof.id).first()
    cov = db.query(CoverLetter).filter(CoverLetter.user_id == user.id, CoverLetter.profile_id == prof.id).first()
    assert res is not None and res.kind == "master" and "Alice Resume" in res.content["markdown"]
    assert cov is not None and cov.kind == "master"

    job = db.query(Job).filter(Job.source == "v2-import", Job.external_id == "v2-job-1").first()
    assert job is not None and job.remote is True and job.company == "Acme Corp"
    app = db.query(Application).filter(Application.user_id == user.id, Application.job_id == job.id).first()
    assert app is not None and app.status == "applied" and app.applied_at is not None

    # 3. Re-running apply skips duplicates cleanly.
    rerun = mod.import_v2_data(v2_root, user.id, db_session=db, apply=True)
    assert rerun["profiles_skipped"] == 1
    assert rerun["resumes_skipped"] == 1
    assert rerun["covers_skipped"] == 1
    assert rerun["jobs_skipped"] == 1
    assert rerun["applications_skipped"] == 1
    assert rerun["applications_imported"] == 0

    # 4. CLI output never leaks document text.
    out = capsys.readouterr().out
    assert "SECRET_MARKER_COVER" not in out
