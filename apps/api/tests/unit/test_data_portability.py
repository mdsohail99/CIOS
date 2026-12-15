"""Data export/delete, CSP/CSRF, upload scanning, backups.

Covers the audit-gap work: Settings promises export/delete, the API
now offers them; CSP/CSRF headers; resume upload scanning; on-demand
SQLite backups with a restore round-trip on throwaway databases.
"""
from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import subprocess
import uuid
import zipfile

import pytest
from _helpers import HEADERS, make_job, make_master_resume
from sqlalchemy import delete

from src.core.audit import verify_chain
from src.core.backup import create_backup, restore_backup, verify_backup
from src.core.upload_scan import validate_upload
from src.models.models import (
    AgentInputRequest,
    AgentMessage,
    AgentPlaybook,
    AgentThread,
    Application,
    AuditLog,
    AutomationRule,
    ConfigEntry,
    Email,
    FollowUpTemplate,
    Job,
    Profile,
    QaMemory,
    Resume,
    SavedSearch,
    User,
)


@pytest.fixture(autouse=True)
def _clean_memory_and_playbooks(db):
    """Ensure per-test isolation for QaMemory/AgentPlaybook and Phase 7-11 user tables."""
    for model in (AgentMessage, AgentThread, AgentInputRequest, AutomationRule, FollowUpTemplate, AgentPlaybook, QaMemory):
        db.execute(delete(model))
    db.commit()
    yield
    for model in (AgentMessage, AgentThread, AgentInputRequest, AutomationRule, FollowUpTemplate, AgentPlaybook, QaMemory):
        db.execute(delete(model))
    db.commit()


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    """Rate-limit buckets are process-global (backed by StateStore or legacy
    ``_buckets``); reset them per test so this file's many calls never 429."""
    from src import main as main_mod
    from src.core.state_store import reset_state_store

    def _clear() -> None:
        reset_state_store()
        buckets = getattr(main_mod, "_buckets", None)
        if isinstance(buckets, dict):
            buckets.clear()

    _clear()
    yield
    _clear()


def _other_user(db, email="other@example.com"):
    u = User(id=str(uuid.uuid4()), email=email, name="Other Person", auth_provider="local")
    db.add(u)
    db.commit()
    return u


def _seed_user_data(db, user, job):
    """A spread of the caller's own rows across the user-owned tables."""
    profile = Profile(id=str(uuid.uuid4()), user_id=user.id, location=["Perth, WA"],
                      job_types=["full-time"])
    db.add(profile)
    db.flush()
    db.add(SavedSearch(id=str(uuid.uuid4()), user_id=user.id, name="Perth SWE",
                       query={"q": "software"}))
    db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user.id, plugin_id="jobs",
                       key=f"saved:{job.id}", value={"saved": True}))
    db.add(Email(id=str(uuid.uuid4()), user_id=user.id, gmail_id="gmail-1",
                 subject="Interview invite", sender="hiring@example.com"))
    db.add(QaMemory(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=profile.id,
        question_hash="hash-work-auth",
        question_text="Are you authorized to work in Australia?",
        answer_text="Yes, permanent resident",
        field_category="work_auth",
        source="user",
    ))
    db.add(AgentPlaybook(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=profile.id,
        ats_family="greenhouse",
        domain_pattern="boards.greenhouse.io",
        rule_key="submit_button_selector",
        rule_payload={"selector": "button#submit_app", "strategy": "click"},
        wins=3,
    ))
    thread = AgentThread(
        id=str(uuid.uuid4()),
        user_id=user.id,
        title="Job search thread",
        is_active=True,
        last_channel="web",
    )
    db.add(thread)
    db.flush()
    db.add(AgentMessage(
        id=str(uuid.uuid4()),
        thread_id=thread.id,
        role="user",
        content="Find backend roles",
    ))
    db.add(AutomationRule(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=profile.id,
        name="Block Staffing",
        rule_type="block_company",
        value="StaffingCo",
        enabled=True,
    ))
    db.add(FollowUpTemplate(
        id=str(uuid.uuid4()),
        user_id=user.id,
        name="Week 1 check-in",
        subject="Following up on {{role}}",
        body="Hi {{contactName}}",
    ))
    db.commit()
    resume = make_master_resume(db, user)
    app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id,
                      status="applied", mode="review", resume_id=resume.id)
    db.add(app)
    db.flush()
    db.add(AgentInputRequest(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=profile.id,
        application_id=app.id,
        job_id=job.id,
        questions=[{"field_key": "q1", "label": "Notice period?"}],
        status="pending",
    ))
    db.commit()
    return resume, app


# --- Export ---

def test_export_requires_auth(client):
    r = client.get("/api/v1/data/export")
    assert r.status_code == 401


def test_export_json_complete_no_secrets_no_other_user(client, db, user):
    job = make_job(db)
    _seed_user_data(db, user, job)
    other = _other_user(db)
    db.add(Resume(id=str(uuid.uuid4()), user_id=other.id, kind="master", version=1,
                  approved=True, content={"name": "Other Person"}))
    db.add(Application(id=str(uuid.uuid4()), user_id=other.id, job_id=job.id,
                       status="applied", mode="review"))
    db.add(QaMemory(
        id=str(uuid.uuid4()),
        user_id=other.id,
        question_hash="other-q-hash",
        question_text="Other Person secret question?",
        answer_text="Other Person secret answer",
        field_category="general",
        source="user",
    ))
    db.add(AgentPlaybook(
        id=str(uuid.uuid4()),
        user_id=other.id,
        ats_family="lever",
        domain_pattern="jobs.lever.co",
        rule_key="other_person_rule",
        rule_payload={"selector": ".other-person"},
    ))
    db.query(User).filter(User.id == user.id).update({"password_hash": "hashed-secret-value"})
    db.commit()

    r = client.get("/api/v1/data/export", headers=HEADERS)
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.json"')
    payload = r.json()
    assert payload["user"]["email"] == user.email
    assert "password_hash" not in payload["user"]
    assert "hashed-secret-value" not in json.dumps(payload)
    assert len(payload["resumes"]) == 1
    assert payload["resumes"][0]["content"]["skills"] == ["python", "react", "sql"]
    assert len(payload["applications"]) == 1
    assert len(payload["savedSearches"]) == 1
    assert len(payload["savedJobs"]) == 1
    assert payload["savedJobs"][0]["jobId"] == job.id
    assert len(payload["emails"]) == 1
    assert len(payload["qaMemories"]) == 1
    assert payload["qaMemories"][0]["answer_text"] == "Yes, permanent resident"
    assert len(payload["agentPlaybooks"]) == 1
    assert payload["agentPlaybooks"][0]["rule_key"] == "submit_button_selector"
    assert len(payload["agentThreads"]) == 1
    assert payload["agentThreads"][0]["title"] == "Job search thread"
    assert len(payload["agentMessages"]) == 1
    assert payload["agentMessages"][0]["content"] == "Find backend roles"
    assert len(payload["agentInputRequests"]) == 1
    assert len(payload["automationRules"]) == 1
    assert payload["automationRules"][0]["name"] == "Block Staffing"
    assert len(payload["followUpTemplates"]) == 1
    assert payload["followUpTemplates"][0]["name"] == "Week 1 check-in"
    assert len(payload["jobs"]) == 1 and payload["jobs"][0]["id"] == job.id
    assert "Other Person" not in json.dumps(payload)
    assert "other_person_rule" not in json.dumps(payload)
    assert payload["counts"]["resumes"] == 1
    assert payload["counts"]["qaMemories"] == 1
    assert payload["counts"]["agentPlaybooks"] == 1
    assert payload["counts"]["agentThreads"] == 1
    assert payload["counts"]["agentMessages"] == 1
    assert payload["counts"]["agentInputRequests"] == 1
    assert payload["counts"]["automationRules"] == 1
    assert payload["counts"]["followUpTemplates"] == 1


def test_export_csv_zip_has_per_table_files(client, db, user):
    job = make_job(db)
    _seed_user_data(db, user, job)
    other = _other_user(db)
    db.add(QaMemory(
        id=str(uuid.uuid4()),
        user_id=other.id,
        question_hash="other-csv-hash",
        question_text="Other CSV question?",
        answer_text="Other Person CSV answer",
        field_category="general",
        source="user",
    ))
    db.add(AgentPlaybook(
        id=str(uuid.uuid4()),
        user_id=other.id,
        ats_family="workday",
        domain_pattern="myworkdayjobs.com",
        rule_key="other_csv_rule",
        rule_payload={"selector": ".other-csv"},
    ))
    db.commit()
    r = client.get("/api/v1/data/export?format=csv", headers=HEADERS)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert "resumes.csv" in names and "applications.csv" in names and "README.txt" in names
    assert "qaMemories.csv" in names and "agentPlaybooks.csv" in names
    assert {
        "agentThreads.csv",
        "agentMessages.csv",
        "agentInputRequests.csv",
        "automationRules.csv",
        "followUpTemplates.csv",
    } <= set(names)
    assert "password_hash" not in zf.read("README.txt").decode()
    resumes_csv = zf.read("resumes.csv").decode()
    assert "python" in resumes_csv
    qa_csv = zf.read("qaMemories.csv").decode()
    assert "Yes, permanent resident" in qa_csv
    assert "Other Person CSV answer" not in qa_csv
    playbook_csv = zf.read("agentPlaybooks.csv").decode()
    assert "submit_button_selector" in playbook_csv
    assert "other_csv_rule" not in playbook_csv


def test_export_bad_format_rejected(client, db, user):
    r = client.get("/api/v1/data/export?format=xml", headers=HEADERS)
    assert r.status_code == 400


# --- Delete ---

def test_delete_requires_explicit_confirm(client, db, user):
    assert client.post("/api/v1/data/delete", json={}, headers=HEADERS).status_code in (400, 422)
    r = client.post("/api/v1/data/delete", json={"confirm": False}, headers=HEADERS)
    assert r.status_code == 400
    r = client.post("/api/v1/data/delete", headers=HEADERS)
    assert r.status_code == 422  # no body at all


def test_delete_only_own_data_jobs_intact_and_idempotent(client, db, user):
    job = make_job(db)
    _seed_user_data(db, user, job)
    other = _other_user(db)
    other_resume = Resume(id=str(uuid.uuid4()), user_id=other.id, kind="master", version=1,
                          approved=True, content={"name": "Other Person"})
    other_qa = QaMemory(
        id=str(uuid.uuid4()),
        user_id=other.id,
        question_hash="other-del-hash",
        question_text="Other user question?",
        answer_text="Other user answer",
        field_category="general",
        source="user",
    )
    other_playbook = AgentPlaybook(
        id=str(uuid.uuid4()),
        user_id=other.id,
        ats_family="lever",
        domain_pattern="jobs.lever.co",
        rule_key="other_del_rule",
        rule_payload={"selector": ".other-del"},
    )
    db.add(other_resume)
    db.add(other_qa)
    db.add(other_playbook)
    db.add(Application(id=str(uuid.uuid4()), user_id=other.id, job_id=job.id,
                       status="applied", mode="review"))
    db.commit()
    job_count_before = db.query(Job).count()

    r = client.post("/api/v1/data/delete", json={"confirm": True}, headers=HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert body["alreadyDeleted"] is False
    assert body["deleted"]["resumes"] == 1
    assert body["deleted"]["applications"] == 1
    assert body["deleted"]["savedSearches"] == 1
    assert body["deleted"]["emails"] == 1
    assert body["deleted"]["qaMemories"] == 1
    assert body["deleted"]["agentPlaybooks"] == 1
    assert body["deleted"]["agentThreads"] == 1
    assert body["deleted"]["agentMessages"] == 1
    assert body["deleted"]["agentInputRequests"] == 1
    assert body["deleted"]["automationRules"] == 1
    assert body["deleted"]["followUpTemplates"] == 1
    assert body["jobsIntact"] == job_count_before
    assert "Shared job listings were not deleted" in body["message"]

    db.expire_all()
    assert db.query(Job).count() == job_count_before  # shared catalogue untouched
    assert db.query(Resume).filter(Resume.user_id == user.id).count() == 0
    assert db.query(Application).filter(Application.user_id == user.id).count() == 0
    assert db.query(Profile).filter(Profile.user_id == user.id).count() == 0
    assert db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id).count() == 0
    assert db.query(SavedSearch).filter(SavedSearch.user_id == user.id).count() == 0
    assert db.query(QaMemory).filter(QaMemory.user_id == user.id).count() == 0
    assert db.query(AgentPlaybook).filter(AgentPlaybook.user_id == user.id).count() == 0
    assert db.query(AgentThread).filter(AgentThread.user_id == user.id).count() == 0
    assert db.query(AgentMessage).count() == 0
    assert db.query(AgentInputRequest).filter(AgentInputRequest.user_id == user.id).count() == 0
    assert db.query(AutomationRule).filter(AutomationRule.user_id == user.id).count() == 0
    assert db.query(FollowUpTemplate).filter(FollowUpTemplate.user_id == user.id).count() == 0
    # The other user's rows survive, untouched.
    assert db.query(Resume).filter(Resume.id == other_resume.id).count() == 1
    assert db.query(QaMemory).filter(QaMemory.id == other_qa.id).count() == 1
    assert db.query(AgentPlaybook).filter(AgentPlaybook.id == other_playbook.id).count() == 1
    assert db.query(Application).filter(Application.user_id == other.id).count() == 1
    # The account itself is anonymised, not left with personal fields.
    me = db.query(User).filter(User.id == user.id).first()
    assert me.name is None and me.password_hash is None
    assert me.email.endswith("@deleted.local")
    # The deletion is audit-logged and the hash chain still verifies.
    assert db.query(AuditLog).filter(AuditLog.action == "data.deleted").count() == 1
    assert verify_chain(db)[0] is True

    # Idempotent: a second call (fresh local identity) deletes nothing.
    r2 = client.post("/api/v1/data/delete", json={"confirm": True}, headers=HEADERS)
    assert r2.status_code == 200
    assert r2.json()["alreadyDeleted"] is True
    assert all(v == 0 for v in r2.json()["deleted"].values())
    assert db.query(Job).count() == job_count_before


def test_delete_requires_auth(client):
    r = client.post("/api/v1/data/delete", json={"confirm": True})
    assert r.status_code == 401


# --- CSP / CSRF ---

def test_security_headers_present(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    r = client.get("/api/v1/settings", headers=HEADERS)
    assert "content-security-policy" in r.headers


def test_csrf_blocks_cross_origin_state_change_allows_local(client, db, user):
    evil = {"Origin": "https://evil.example.com", **HEADERS}
    r = client.post("/api/v1/data/delete", json={"confirm": True}, headers=evil)
    assert r.status_code == 403
    assert r.json()["code"] == "CSRF_ORIGIN_REJECTED"
    # A cross-origin GET is a safe method and is not blocked.
    r = client.get("/api/v1/settings", headers={"Origin": "https://evil.example.com", **HEADERS})
    assert r.status_code == 200
    # Local origins pass: Vite dev, 127.0.0.1, and Tauri.
    job = make_job(db)
    for origin in ("http://localhost:5173", "http://127.0.0.1:8000", "tauri://localhost"):
        r = client.post(f"/api/v1/jobs/{job.id}/save", headers={"Origin": origin, **HEADERS})
        assert r.status_code == 200, origin
    # No Origin at all (curl / tests / non-browser clients) still works.
    r = client.post("/api/v1/data/delete", json={"confirm": False}, headers=HEADERS)
    assert r.status_code == 400  # passed CSRF, failed the confirm check


# --- Upload scanning ---

def test_upload_scan_accepts_and_rejects():
    assert validate_upload("resume.txt", b"Jane Doe\nSoftware Engineer\n").ok
    assert validate_upload("resume.md", b"# Jane Doe\n").ok
    pdf = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
    assert validate_upload("resume.pdf", pdf).ok
    assert not validate_upload("resume.pdf", b"not a pdf at all").ok
    assert not validate_upload("resume.txt", b"MZ\x90\x00malware").ok
    assert not validate_upload("resume.exe", b"MZ\x90\x00").ok
    assert not validate_upload("resume.sh", b"#!/bin/sh\nrm -rf /\n").ok
    assert not validate_upload("resume.js", b"console.log('x')").ok
    assert not validate_upload("resume.txt", b"hello\x00binary").ok
    assert not validate_upload("resume.txt", b"<script>alert(1)</script>").ok
    assert not validate_upload("resume", b"no extension").ok
    big = b"x" * (5 * 1024 * 1024 + 1)
    result = validate_upload("resume.txt", big)
    assert not result.ok and "limit" in result.reason


def test_resume_upload_endpoint_scans_and_stores(client, db, user):
    files = {"file": ("resume.txt", b"Jane Doe\nSoftware Engineer\n", "text/plain")}
    r = client.post("/api/v1/resumes/upload", files=files, headers=HEADERS)
    assert r.status_code == 201, r.text
    assert r.json()["version"] == 1
    assert r.json()["content"]["raw_text"].startswith("Jane Doe")
    files = {"file": ("resume.txt", b"Jane Doe\nSenior Engineer\n", "text/plain")}
    r = client.post("/api/v1/resumes/upload", files=files, headers=HEADERS)
    assert r.json()["version"] == 2  # a new master version, not an overwrite


def test_resume_upload_endpoint_rejects_executables_and_parses_pdfs(client, db, user):
    from fpdf import FPDF

    files = {"file": ("evil.exe", b"MZ\x90\x00", "application/octet-stream")}
    r = client.post("/api/v1/resumes/upload", files=files, headers=HEADERS)
    assert r.status_code == 422
    assert "rejected" in r.json()["message"].lower()
    # Scanned-clean unparsable legacy .doc returns the explicit "not supported yet" 422 message.
    files = {"file": ("legacy.doc", b"\xd0\xcf\x11\xe0\x00\x00test", "application/msword")}
    r = client.post("/api/v1/resumes/upload", files=files, headers=HEADERS)
    assert r.status_code == 422
    assert "not supported yet" in r.json()["message"]
    assert "scanned clean" in r.json()["message"]
    assert db.query(Resume).filter(Resume.user_id == user.id).count() == 0

    # Valid PDF upload succeeds with 201 and extracts structured master resume fields.
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    pdf.multi_cell(
        0,
        6,
        "Alex Rivera\nalex.rivera@example.com\n\nSummary\nStaff backend engineer.\n\nSkills\nPython, FastAPI\n",
    )
    pdf_bytes = bytes(pdf.output())
    r_pdf = client.post(
        "/api/v1/resumes/upload",
        files={"file": ("alex_resume.pdf", pdf_bytes, "application/pdf")},
        headers=HEADERS,
    )
    assert r_pdf.status_code == 201, r_pdf.text
    body = r_pdf.json()
    assert body["kind"] == "master"
    assert body["content"]["parsed_format"] == "pdf"
    assert "Alex Rivera" in body["content"]["raw_text"]
    assert db.query(Resume).filter(Resume.user_id == user.id).count() == 1


# --- Backups ---

def test_backup_round_trip_on_throwaway_db(tmp_path):
    src = tmp_path / "source.db"
    conn = sqlite3.connect(src)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t VALUES (1, 'keep-me')")
    conn.commit()
    conn.close()

    info = create_backup(src, tmp_path / "backups")
    assert info.tables == 1
    backup_path = tmp_path / "backups" / info.filename
    if os.name == "posix":
        assert backup_path.stat().st_mode & 0o777 == 0o600
    elif os.name == "nt":
        identity = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            capture_output=True, text=True, check=True,
        ).stdout
        owner_sid = re.search(r"S-1-[\d-]+", identity)
        assert owner_sid is not None
        acl_file = tmp_path / "backup.acl"
        subprocess.run(
            ["icacls", str(backup_path), "/save", str(acl_file), "/c"],
            capture_output=True, check=True,
        )
        acl_text = acl_file.read_bytes().decode("utf-16le", errors="ignore")
        entries = re.findall(r"\(([^;]+);([^;]*);([^;]*);([^;]*);([^;]*);([^)]+)\)", acl_text)
        assert len(entries) == 1
        ace_type, flags, permissions, _, _, sid = entries[0]
        assert ace_type == "A" and "I" not in flags
        assert permissions == "FA" and sid == owner_sid.group()
    check = verify_backup(tmp_path / "backups" / info.filename)
    assert check["ok"] is True

    # Lose the data, then restore from the backup.
    conn = sqlite3.connect(src)
    conn.execute("DELETE FROM t")
    conn.commit()
    conn.close()
    result = restore_backup(tmp_path / "backups" / info.filename, src)
    assert result["restored"] is True
    conn = sqlite3.connect(src)
    assert conn.execute("SELECT v FROM t WHERE id=1").fetchone()[0] == "keep-me"
    conn.close()
    # The pre-restore copy of the (emptied) DB was preserved.
    assert result["preservedPreviousAs"] is not None


def test_backup_refuses_corrupt_file(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"this is not a sqlite database at all")
    with pytest.raises(RuntimeError):
        restore_backup(bad, tmp_path / "target.db")


def test_backup_endpoints_create_and_list(client, db, user, tmp_path, monkeypatch):
    import src.routers.data as data_router

    backup_dir = tmp_path / "backups"
    monkeypatch.setattr(data_router, "default_backup_dir", lambda: backup_dir)
    # Point the endpoint at a throwaway DB, never the real cios.db.
    throwaway = tmp_path / "throwaway.db"
    conn = sqlite3.connect(throwaway)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(data_router, "_backup_source_path", lambda: throwaway)

    r = client.get("/api/v1/admin/backups", headers=HEADERS)
    assert r.status_code == 200
    assert r.json() == {"backups": []}
    r = client.post("/api/v1/admin/backup", headers=HEADERS)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["filename"].startswith("cios-backup-")
    assert body["sizeBytes"] > 0 and len(body["sha256"]) == 64
    r = client.get("/api/v1/admin/backups", headers=HEADERS)
    assert len(r.json()["backups"]) == 1
    assert r.json()["backups"][0]["filename"] == body["filename"]


def test_backup_endpoints_require_auth(client):
    assert client.post("/api/v1/admin/backup").status_code == 401
    assert client.get("/api/v1/admin/backups").status_code == 401


# --- Secret Redaction (Phase 0.5) ---


def test_redaction_scrubs_secret_patterns_runtime_registry_and_nested_containers():
    from src.core.redaction import (
        redact_dict,
        redact_text,
        redact_value,
        register_secret_for_redaction,
        scrubbing_secret,
        unregister_secret_for_redaction,
    )

    samples = [
        "openrouter key sk-or-v1-abc123456789xyz leaked",
        "anthropic key sk-ant-api03-abcdef1234567890 leaked",
        "openai key sk-proj1234567890abcdef leaked",
        "google key AIzaSyD12345678901234567890abcd leaked",
        "github pat ghp_1234567890abcdefghij1234567890 leaked",
        "slack bot xoxb-1234567890-abcdef-secret leaked",
        "auth header Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig leaked",
        "query api_key=rawSecretValue1234&ok=1",
    ]
    canaries = [
        "sk-or-v1-abc123456789xyz",
        "sk-ant-api03-abcdef1234567890",
        "sk-proj1234567890abcdef",
        "AIzaSyD12345678901234567890abcd",
        "ghp_1234567890abcdefghij1234567890",
        "xoxb-1234567890-abcdef-secret",
        "eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "rawSecretValue1234",
    ]
    for sample, canary in zip(samples, canaries, strict=True):
        scrubbed = redact_text(sample)
        assert canary not in scrubbed, (sample, scrubbed)
        assert "[REDACTED:" in scrubbed

    # Runtime transient secret registry (non-prefixed custom secret + ref-counting)
    custom = "opaque-custom-tenant-credential-9999"
    assert custom in redact_text(f"error with {custom}")
    with scrubbing_secret(custom):
        # Nested ref-count increment/decrement must keep scrubbing active until outer exits
        register_secret_for_redaction(custom)
        unregister_secret_for_redaction(custom)
        assert custom not in redact_text(f"error with {custom}")
        assert "[REDACTED:secret]" in redact_text(f"error with {custom}")

        nested = {
            "ok": "hello",
            "password": "my-password",
            "details": {
                "msg": f"failed calling provider with {custom} and sk-or-v1-canary999999",
                "items": [
                    "Bearer tok-secret-123",
                    {"api_key": "should-hide", "note": f"inner {custom}"},
                    ("tuple-item", "ghp_1234567890abcdefghij1234567890"),
                ],
            },
        }
        cleaned = redact_dict(nested)
        dumped = json.dumps(cleaned)
        assert custom not in dumped
        assert "my-password" not in dumped
        assert "sk-or-v1-canary999999" not in dumped
        assert "tok-secret-123" not in dumped
        assert "should-hide" not in dumped
        assert "ghp_1234567890abcdefghij1234567890" not in dumped
        assert cleaned["ok"] == "hello"
        assert cleaned["password"] == "[REDACTED:password]"
        assert isinstance(cleaned["details"]["items"][2], tuple)
        assert redact_value("note", f"val {custom}") == "val [REDACTED:secret]"
        assert redact_value("token", "raw") == "[REDACTED:token]"

    # After context exits, secret is unregistered cleanly
    assert custom in redact_text(f"error with {custom}")


# --- Full Per-User Erasure Isolation (Phase 0.5) ---


def test_delete_purges_all_vault_namespaces_revoked_tokens_and_artifacts_isolated(
    client, db, tmp_path, monkeypatch
):
    from src.core.config import settings as app_settings
    from src.core.security import create_refresh_token, revoke_refresh_token
    from src.core.storage import (
        document_artifact_key,
        get_artifact_storage,
        reset_artifact_storage,
    )
    from src.core.vault import (
        auth_provider_token_name,
        calendar_secret_name,
        get_secret,
        gmail_secret_name,
        learning_secret_name,
        llm_secret_name,
        mcp_secret_name,
        set_secret,
    )
    from src.models.models import RevokedRefreshToken

    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CIOS_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(app_settings, "vault_backend", "dpapi")
    reset_artifact_storage()

    try:
        # Register User A (owner) and User B (regular user)
        r_a = client.post(
            "/auth/register",
            json={"email": "erase-a@example.com", "password": "Password12345", "name": "User A"},
        )
        assert r_a.status_code == 201, r_a.text
        token_a = r_a.json()["accessToken"]
        uid_a = r_a.json()["user"]["id"]
        client.cookies.clear()

        r_b = client.post(
            "/auth/register",
            json={"email": "erase-b@example.com", "password": "Password12345", "name": "User B"},
        )
        assert r_b.status_code == 201, r_b.text
        uid_b = r_b.json()["user"]["id"]
        client.cookies.clear()

        def _populate_user(uid: str, tag: str) -> tuple[dict[str, str], list[str]]:
            # ConfigEntry for a custom user-added MCP server (must be read before DB delete)
            db.add(ConfigEntry(
                id=str(uuid.uuid4()),
                user_id=uid,
                plugin_id="mcp:custom-local",
                key="connection",
                value={"transport": "http", "url": "http://127.0.0.1:9999/mcp"},
            ))
            # 2 RevokedRefreshToken rows
            revoke_refresh_token(db, create_refresh_token(uuid.UUID(uid)), user_id=uid)
            revoke_refresh_token(db, create_refresh_token(uuid.UUID(uid)), user_id=uid)
            db.commit()

            # Secrets across ALL per-user namespaces + extensible future namespaces
            secrets_map = {
                llm_secret_name(uid, "openai"): f"sk-openai-{tag}-1234567890",
                llm_secret_name(uid, "openrouter"): f"sk-or-v1-{tag}-1234567890",
                gmail_secret_name(uid): f"gmail-refresh-{tag}",
                calendar_secret_name(uid): f"calendar-refresh-{tag}",
                mcp_secret_name(uid, "custom-local"): f"mcp-key-{tag}",
                learning_secret_name(uid, "udemy"): f"udemy-secret-{tag}",
                auth_provider_token_name(uid, "clerk"): f"clerk-refresh-{tag}",
                f"stt_{uid}_openai-whisper": f"stt-key-{tag}",
                f"tts_{uid}_openai-tts": f"tts-key-{tag}",
                f"email_secondary_outlook_{uid}": f"outlook-refresh-{tag}",
                f"channels_telegram_{uid}": f"telegram-bot-{tag}",
            }
            for name, val in secrets_map.items():
                set_secret(name, val)

            # 2 ArtifactStorage files under users/{uid}/
            storage = get_artifact_storage()
            art_keys = [
                document_artifact_key(uid, "resume", str(uuid.uuid4()), "resume.txt"),
                document_artifact_key(uid, "cover_letter", str(uuid.uuid4()), "cover.txt"),
            ]
            for idx, key in enumerate(art_keys):
                storage.put(key, f"artifact-{tag}-{idx}".encode(), content_type="text/plain")
            return secrets_map, art_keys

        secrets_a, artifacts_a = _populate_user(uid_a, "userA")
        secrets_b, artifacts_b = _populate_user(uid_b, "userB")

        # Execute POST /api/v1/data/delete as User A
        resp = client.post(
            "/api/v1/data/delete",
            json={"confirm": True},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["alreadyDeleted"] is False
        assert body["deleted"]["revokedRefreshTokens"] == 2
        assert body["vaultKeysRemoved"] == len(secrets_a)
        assert body["artifactsRemoved"] == len(artifacts_a)

        # 100% of User A's vault secrets, revoked tokens, and artifacts are GONE
        storage = get_artifact_storage()
        for name in secrets_a:
            assert get_secret(name) is None, f"User A secret survived: {name}"
        assert db.query(RevokedRefreshToken).filter(RevokedRefreshToken.user_id == uid_a).count() == 0
        for key in artifacts_a:
            assert storage.exists(key) is False, f"User A artifact survived: {key}"

        # 100% of User B's vault secrets, revoked tokens, and artifacts are UNTOUCHED
        for name, expected in secrets_b.items():
            assert get_secret(name) == expected, f"User B secret damaged: {name}"
        assert db.query(RevokedRefreshToken).filter(RevokedRefreshToken.user_id == uid_b).count() == 2
        for key in artifacts_b:
            assert storage.exists(key) is True, f"User B artifact damaged: {key}"

        # Audit log must never contain any raw secret values
        audit_rows = db.query(AuditLog).filter(AuditLog.action == "data.deleted").all()
        assert audit_rows
        audit_dump = json.dumps([r.details for r in audit_rows])
        for secret_val in list(secrets_a.values()) + list(secrets_b.values()):
            assert secret_val not in audit_dump
    finally:
        reset_artifact_storage()


def test_delete_application_profile_admin_reset_and_browser_profile_erasure(client, db, user, tmp_path, monkeypatch):
    from sqlalchemy import text

    from src.core.storage import document_artifact_key, get_artifact_storage, reset_artifact_storage
    from src.models.models import Application, Email, FollowUp, NetworkingContact, Offer, Resume

    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "browser_profiles"))
    reset_artifact_storage()
    try:
        db.execute(text("PRAGMA foreign_keys=ON"))
        storage = get_artifact_storage()

        # 1. DELETE /api/v1/applications/{id} cleans children, detaches Email/Contact, and deletes screenshot
        job = make_job(db)
        app_res = client.post(
            f"/api/v1/jobs/{job.id}/apply",
            json={"mode": "review"},
            headers={**HEADERS, "Idempotency-Key": "a05-del-app-1"},
        )
        assert app_res.status_code == 201
        app_id = app_res.json()["id"]
        shot_key = f"users/{user.id}/applications/{app_id}/confirm.png"
        storage.put(shot_key, b"\x89PNG\r\n\x1a\n", content_type="image/png")
        app_row = db.query(Application).filter(Application.id == app_id).one()
        app_row.confirmation_screenshot_key = shot_key
        em = Email(id=str(uuid.uuid4()), user_id=user.id, application_id=app_id, gmail_id="gm-a05", subject="Re")
        ct = NetworkingContact(id=str(uuid.uuid4()), user_id=user.id, application_id=app_id, name="Recruiter")
        fu = FollowUp(id=str(uuid.uuid4()), user_id=user.id, application_id=app_id, subject="Hi", body="Body")
        of = Offer(id=str(uuid.uuid4()), user_id=user.id, application_id=app_id)
        db.add_all([em, ct, fu, of])
        db.commit()

        d_app = client.delete(f"/api/v1/applications/{app_id}?permanent=true", headers=HEADERS)
        assert d_app.status_code == 204
        assert storage.exists(shot_key) is False
        db.expire_all()
        assert db.query(Application).filter(Application.id == app_id).count() == 0
        assert db.query(Email).filter(Email.id == em.id).one().application_id is None
        assert db.query(NetworkingContact).filter(NetworkingContact.id == ct.id).one().application_id is None

        # 2. DELETE /api/v1/profiles/{id} removes profile resumes & PDF artifacts
        client.get("/api/v1/profiles", headers=HEADERS)
        p2 = client.post("/api/v1/profiles", json={"name": "Second Track", "activate": True}, headers=HEADERS).json()
        r_p2 = client.put("/api/v1/resumes/master", json={"content": {"name": "P2", "skills": ["go"]}}, headers=HEADERS).json()
        pdf_key = document_artifact_key(user.id, "resume", r_p2["id"], "export.pdf")
        storage.put(pdf_key, b"%PDF-1.4\np2", content_type="application/pdf")
        res_row = db.query(Resume).filter(Resume.id == r_p2["id"]).one()
        res_row.pdf_artifact_key = pdf_key
        db.commit()

        assert client.delete(f"/api/v1/profiles/{p2['id']}", headers=HEADERS).status_code == 200
        assert storage.exists(pdf_key) is False
        db.expire_all()
        assert db.query(Resume).filter(Resume.id == r_p2["id"]).count() == 0

        # 3. POST /api/v1/admin/reset succeeds with FKs ON
        app2 = client.post(
            f"/api/v1/jobs/{job.id}/apply",
            json={"mode": "review"},
            headers={**HEADERS, "Idempotency-Key": "a05-reset-1"},
        ).json()
        db.add(FollowUp(id=str(uuid.uuid4()), user_id=user.id, application_id=app2["id"], subject="S", body="B"))
        db.commit()
        assert client.post("/api/v1/admin/reset", headers=HEADERS).status_code == 200

        # 4. POST /api/v1/data/delete removes Chromium user profile directory
        prof_dir = tmp_path / "browser_profiles" / f"user_{user.id}"
        prof_dir.mkdir(parents=True, exist_ok=True)
        (prof_dir / "Cookies").write_bytes(b"cookie")
        assert client.post("/api/v1/data/delete", json={"confirm": True}, headers=HEADERS).status_code == 200
        assert not prof_dir.exists()
    finally:
        db.rollback()
        db.execute(text("PRAGMA foreign_keys=OFF"))
        db.commit()
        reset_artifact_storage()

