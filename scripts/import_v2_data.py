"""Read-only V2 -> V3 data importer CLI (dry-run by default).

Imports from a CIOS V2 directory (e.g. ``C:\\Dev\\CIOS-old``) into CIOS V3:
- V2 SQLite ``jobs`` and ``applications`` opened strictly read-only (``?mode=ro``).
- V2 ``profiles/<slug>/master_resume.md`` and ``master_cover.md`` into V3
  ``Profile``, ``Resume(kind='master')``, and ``CoverLetter(kind='master')``.

Safety guarantees:
- Never modifies or writes any file under ``--v2-root``.
- Never mutates V3 unless ``--apply`` is explicitly passed (``--dry-run`` default).
- Never prints secrets, tokens, or raw resume/cover/application text (counts only).
"""
from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parent.parent
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

_VALID_STATUSES = frozenset(
    {
        "applied",
        "acknowledged",
        "shortlisted",
        "interview",
        "offer",
        "rejected",
        "withdrawn",
        "no-response",
        "pending-approval",
        "draft",
        "ready-to-submit",
        "expired",
        "submission-unknown",
        "waiting-for-user",
    }
)

_STATUS_MAP = {
    "new": "draft",
    "discovered": "draft",
    "queued": "pending-approval",
    "prepared": "ready-to-submit",
    "ready": "ready-to-submit",
    "ready_to_submit": "ready-to-submit",
    "pending": "pending-approval",
    "pending_approval": "pending-approval",
    "waiting": "waiting-for-user",
    "waiting_for_user": "waiting-for-user",
    "needs_human": "waiting-for-user",
    "submitted": "applied",
    "sent": "applied",
    "no_response": "no-response",
    "submission_unknown": "submission-unknown",
    "unknown": "submission-unknown",
    "closed": "expired",
    "skipped": "withdrawn",
}

_VALID_JOB_TYPES = frozenset({"full-time", "part-time", "contract", "casual", "internship"})


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _parse_dt(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _parse_decimal(raw: Any) -> Decimal | None:
    if raw is None or raw == "":
        return None
    try:
        val = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    return val if val.is_finite() else None


def _map_status(raw: Any) -> str:
    key = str(raw or "").strip().lower()
    if key in _VALID_STATUSES:
        return key
    return _STATUS_MAP.get(key, "draft")


def _map_job_type(raw: Any) -> str | None:
    key = str(raw or "").strip().lower().replace("_", "-").replace(" ", "-")
    return key if key in _VALID_JOB_TYPES else None


def _open_v2_readonly(db_path: Path) -> sqlite3.Connection:
    resolved = db_path.resolve().as_posix()
    uri = f"file:{quote(resolved, safe='/:')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    if exists is None:
        return set()
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _discover_markdown_profiles(v2_root: Path) -> list[dict[str, Any]]:
    profiles_dir = v2_root / "profiles"
    if not profiles_dir.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for entry in sorted(profiles_dir.iterdir()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        resume_file = entry / "master_resume.md"
        cover_file = entry / "master_cover.md"
        if not resume_file.is_file() and not cover_file.is_file():
            continue
        found.append(
            {
                "slug": entry.name,
                "resume_md": resume_file.read_text(encoding="utf-8", errors="replace")
                if resume_file.is_file()
                else None,
                "cover_md": cover_file.read_text(encoding="utf-8", errors="replace")
                if cover_file.is_file()
                else None,
            }
        )
    return found


def import_v2_data(
    v2_root: Path,
    user_id: str,
    *,
    db_session: Any | None = None,
    v2_db_path: Path | None = None,
    apply: bool = False,
) -> dict[str, int]:
    """Scan V2 directory read-only and optionally import records into V3."""
    from src.models.models import Application, CoverLetter, Job, Profile, Resume, User

    counts: dict[str, int] = {
        "profiles_seen": 0,
        "profiles_imported": 0,
        "profiles_skipped": 0,
        "resumes_seen": 0,
        "resumes_imported": 0,
        "resumes_skipped": 0,
        "covers_seen": 0,
        "covers_imported": 0,
        "covers_skipped": 0,
        "jobs_seen": 0,
        "jobs_imported": 0,
        "jobs_skipped": 0,
        "applications_seen": 0,
        "applications_imported": 0,
        "applications_skipped": 0,
    }

    owns_session = db_session is None
    if owns_session:
        from src.core.database import SessionLocal

        db = SessionLocal()
    else:
        db = db_session

    conn: sqlite3.Connection | None = None
    try:
        user = db.query(User).filter(User.id == str(user_id)).first()
        if user is None:
            raise ValueError(f"Target V3 user not found: {user_id}")

        # 1. Markdown profiles (master_resume.md / master_cover.md)
        md_profiles = _discover_markdown_profiles(v2_root)
        existing_profiles = {
            p.name.lower(): p
            for p in db.query(Profile).filter(Profile.user_id == str(user_id)).all()
        }
        profile_by_slug: dict[str, Profile | None] = {}

        for item in md_profiles:
            slug = item["slug"]
            counts["profiles_seen"] += 1
            profile = existing_profiles.get(slug.lower())
            if profile is None:
                counts["profiles_imported"] += 1
                if apply:
                    profile = Profile(
                        id=str(uuid.uuid4()),
                        user_id=str(user_id),
                        name=slug[:120],
                        is_active=False,
                    )
                    db.add(profile)
                    db.flush()
                    existing_profiles[slug.lower()] = profile
            else:
                counts["profiles_skipped"] += 1
            profile_by_slug[slug] = profile

            resume_md = item.get("resume_md")
            if resume_md is not None:
                counts["resumes_seen"] += 1
                res_hash = _sha256(resume_md)
                dup_res = None
                if profile is not None:
                    for row in db.query(Resume).filter(
                        Resume.user_id == str(user_id),
                        Resume.profile_id == profile.id,
                        Resume.kind == "master",
                    ).all():
                        if isinstance(row.content, dict) and row.content.get("sourceHash") == res_hash:
                            dup_res = row
                            break
                if dup_res is not None:
                    counts["resumes_skipped"] += 1
                else:
                    counts["resumes_imported"] += 1
                    if apply and profile is not None:
                        db.add(
                            Resume(
                                id=str(uuid.uuid4()),
                                user_id=str(user_id),
                                profile_id=profile.id,
                                kind="master",
                                version=1,
                                approved=False,
                                content={
                                    "markdown": resume_md,
                                    "source": "v2-import",
                                    "sourceSlug": slug,
                                    "sourceHash": res_hash,
                                },
                            )
                        )

            cover_md = item.get("cover_md")
            if cover_md is not None:
                counts["covers_seen"] += 1
                cov_hash = _sha256(cover_md)
                dup_cov = None
                if profile is not None:
                    for row in db.query(CoverLetter).filter(
                        CoverLetter.user_id == str(user_id),
                        CoverLetter.profile_id == profile.id,
                        CoverLetter.kind == "master",
                    ).all():
                        if isinstance(row.content, dict) and row.content.get("sourceHash") == cov_hash:
                            dup_cov = row
                            break
                if dup_cov is not None:
                    counts["covers_skipped"] += 1
                else:
                    counts["covers_imported"] += 1
                    if apply and profile is not None:
                        db.add(
                            CoverLetter(
                                id=str(uuid.uuid4()),
                                user_id=str(user_id),
                                profile_id=profile.id,
                                kind="master",
                                version=1,
                                approved=False,
                                content={
                                    "text": cover_md,
                                    "source": "v2-import",
                                    "sourceSlug": slug,
                                    "sourceHash": cov_hash,
                                },
                            )
                        )

        # 2. V2 SQLite jobs & applications (read-only)
        sqlite_path = v2_db_path or (v2_root / "data" / "cios.db")
        if sqlite_path.is_file():
            conn = _open_v2_readonly(sqlite_path)
            job_cols = _table_columns(conn, "jobs")
            app_cols = _table_columns(conn, "applications")

            existing_jobs_by_ext: dict[str, str] = {
                str(j.external_id): str(j.id)
                for j in db.query(Job).filter(Job.source == "v2-import").all()
            }
            v2_job_to_v3: dict[str, str] = dict(existing_jobs_by_ext)

            if job_cols and "id" in job_cols:
                for row in conn.execute("SELECT * FROM jobs").fetchall():
                    counts["jobs_seen"] += 1
                    ext_id = str(row["id"])[:200]
                    if ext_id in existing_jobs_by_ext:
                        counts["jobs_skipped"] += 1
                        continue
                    title = str(row["title"] if "title" in job_cols and row["title"] else "Untitled role")[:500]
                    company = str(
                        row["company_name"]
                        if "company_name" in job_cols and row["company_name"]
                        else (row["company"] if "company" in job_cols and row["company"] else "Unknown")
                    )[:300]
                    location = str(row["location"] if "location" in job_cols and row["location"] else "")[:300]
                    desc = str(row["description"] if "description" in job_cols and row["description"] else "")
                    work_mode = str(row["work_mode"] if "work_mode" in job_cols and row["work_mode"] else "").lower()
                    remote = "remote" in work_mode
                    emp_type = _map_job_type(row["employment_type"]) if "employment_type" in job_cols else None
                    sal_min = _parse_decimal(row["salary_min"]) if "salary_min" in job_cols else None
                    sal_max = _parse_decimal(row["salary_max"]) if "salary_max" in job_cols else None
                    url_val = ""
                    if "source_urls" in job_cols and row["source_urls"]:
                        raw_urls = str(row["source_urls"])
                        if raw_urls.startswith(("http://", "https://")):
                            url_val = raw_urls
                    elif "url" in job_cols and row["url"]:
                        url_val = str(row["url"])
                    posted_at = _parse_dt(row["posted_at"]) if "posted_at" in job_cols else None
                    content_hash = _sha256(f"{title}|{company}|{desc}")

                    counts["jobs_imported"] += 1
                    new_job_id = str(uuid.uuid4())
                    v2_job_to_v3[ext_id] = new_job_id
                    if apply:
                        db.add(
                            Job(
                                id=new_job_id,
                                source="v2-import",
                                external_id=ext_id,
                                content_hash=content_hash,
                                title=title,
                                company=company,
                                location=location,
                                remote=remote,
                                job_type=emp_type,
                                salary_min=sal_min,
                                salary_max=sal_max,
                                salary_disclosed=(sal_min is not None or sal_max is not None),
                                description=desc,
                                posted_at=posted_at,
                                url=url_val,
                                is_active=True,
                            )
                        )
                if apply:
                    db.flush()

            existing_app_job_ids = {
                str(a.job_id)
                for a in db.query(Application.job_id).filter(Application.user_id == str(user_id)).all()
            }
            if app_cols and "job_id" in app_cols:
                for row in conn.execute("SELECT * FROM applications").fetchall():
                    counts["applications_seen"] += 1
                    v2_jid = str(row["job_id"] or "")[:200]
                    v3_jid = v2_job_to_v3.get(v2_jid)
                    if not v3_jid or v3_jid in existing_app_job_ids:
                        counts["applications_skipped"] += 1
                        continue
                    status = _map_status(row["status"]) if "status" in app_cols else "draft"
                    applied_at = _parse_dt(row["submitted_at"]) if "submitted_at" in app_cols else None
                    if status == "applied" and applied_at is None:
                        applied_at = _parse_dt(row["created_at"]) if "created_at" in app_cols else datetime.now(UTC)
                    counts["applications_imported"] += 1
                    existing_app_job_ids.add(v3_jid)
                    if apply:
                        db.add(
                            Application(
                                id=str(uuid.uuid4()),
                                user_id=str(user_id),
                                job_id=v3_jid,
                                status=status,
                                mode="review",
                                applied_at=applied_at if status == "applied" else None,
                            )
                        )

        if apply:
            db.commit()
    except Exception:
        if apply:
            db.rollback()
        raise
    finally:
        if conn is not None:
            conn.close()
        if owns_session:
            db.close()

    return counts


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only CIOS V2 -> V3 data importer")
    parser.add_argument("--v2-root", default=r"C:\Dev\CIOS-old", help="Path to V2 repository root")
    parser.add_argument("--v2-db", default=None, help="Optional override path to V2 cios.db")
    parser.add_argument("--user-id", required=True, help="Target V3 User UUID")
    parser.add_argument("--db-url", default=None, help="Optional V3 SQLAlchemy database URL override")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="Scan only (default)")
    mode.add_argument("--apply", action="store_true", default=False, help="Commit imported rows to V3")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    do_apply = bool(args.apply)
    db_session = None
    if args.db_url:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        engine = create_engine(args.db_url)
        db_session = sessionmaker(bind=engine)()

    try:
        counts = import_v2_data(
            Path(args.v2_root),
            args.user_id,
            db_session=db_session,
            v2_db_path=Path(args.v2_db) if args.v2_db else None,
            apply=do_apply,
        )
    finally:
        if db_session is not None:
            db_session.close()

    mode_label = "APPLY" if do_apply else "DRY-RUN"
    print(f"[{mode_label}] V2 -> V3 import summary:")
    for key, val in counts.items():
        print(f"  {key}: {val}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
