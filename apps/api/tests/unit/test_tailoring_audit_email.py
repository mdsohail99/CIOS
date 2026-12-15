"""Tailoring no-fabrication (B4), audit hash chain, Gmail dismiss (B2),
scam signals, ATS formula, email classification thresholds."""
from __future__ import annotations

from _helpers import HEADERS, make_job, make_master_resume

from src.core.audit import verify_chain, write_audit
from src.models.models import SCAM_SIGNALS, Application
from src.plugins.jobs.services.job_quality import scam_signals_for
from src.plugins.resume.services.tailoring import tailor_resume
from src.routers.email import classify_email, process_email
from src.services.matching import ats_score


def test_tailoring_no_fabrication(client, db, user):
    master = {"name": "Test", "skills": ["python", "sql"],
              "experience": [{"role": "Software Engineer", "company": "Acme"}]}
    result = tailor_resume(master, {"title": "Python Engineer", "description": "Needs python, kubernetes, go",
                                    "required_skills": ["python", "kubernetes", "go"]})
    assert "python" in result["matched"]
    assert "kubernetes" in result["missing"] and "go" in result["missing"]
    assert "kubernetes" not in str(result["content"].get("experience"))
    assert result["ats_score"] == ats_score(1, 3) == 55 + round(1 / 3 * 42)


def test_ats_formula():
    assert ats_score(0, 10) == 55
    assert ats_score(10, 10) == 97
    assert ats_score(0, 0) == 55


def test_audit_hash_chain(db, user):
    write_audit(db, actor=f"user:{user.id}", action="test.one", entity_type="test", entity_id="1", user_id=user.id)
    write_audit(db, actor=f"user:{user.id}", action="test.two", entity_type="test", entity_id="2", user_id=user.id)
    db.commit()
    ok, msg = verify_chain(db)
    assert ok, msg


def test_gmail_dismiss_records_no_transition(client, db, user):
    make_master_resume(db, user)
    job = make_job(db)
    # Create an application then a rejection email proposal, then dismiss it.
    from src.core.apply import apply_to_job
    app = apply_to_job(db, user=user, job=job, mode="review", resume_id=None,
                       cover_letter_id=None, idempotency_key="dismiss-1")
    email = process_email(db, user, gmail_id="gmail-123", subject="We regret to inform you",
                          sender="hiring@acme.example", application_id=app.id)
    assert email.kind == "rejection"
    assert email.status_proposed == "rejected"
    r = client.post(f"/api/v1/email/updates/{email.id}/confirm",
                    json={"confirm": False}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] is False
    assert db.query(Application).filter(Application.id == app.id).first().status == "pending-approval"


def test_gmail_dismiss_removes_update_from_queue(client, db, user):
    # Regression (QA round 5): dismissing an email update only set
    # confirmed=False — the value the row already had — so the queue
    # (which lists confirmed=False rows) re-listed it forever. Dismiss
    # is terminal: the queue empties, the status is untouched, and the
    # update can neither be dismissed nor confirmed again.
    make_master_resume(db, user)
    job = make_job(db)
    from src.core.apply import apply_to_job
    app = apply_to_job(db, user=user, job=job, mode="review", resume_id=None,
                       cover_letter_id=None, idempotency_key="dismiss-queue-1")
    email = process_email(db, user, gmail_id="gmail-789", subject="Interview invitation — Software Engineer",
                          sender="hiring@acme.example", application_id=app.id)
    assert email.status_proposed == "interview"
    assert len(client.get("/api/v1/email/updates", headers=HEADERS).json()) == 1
    r = client.post(f"/api/v1/email/updates/{email.id}/confirm",
                    json={"confirm": False}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["dismissed"] is True
    assert client.get("/api/v1/email/updates", headers=HEADERS).json() == []
    assert db.query(Application).filter(Application.id == app.id).first().status == "pending-approval"
    rows = client.get("/api/v1/audit-log", headers=HEADERS).json()["items"]
    dismissed = [row for row in rows if row["action"] == "email.update_dismissed"]
    assert dismissed, rows
    assert dismissed[0]["details"].get("subject") == "Interview invitation — Software Engineer"
    # Terminal: dismiss again and confirm-after-dismiss both fail.
    assert client.post(f"/api/v1/email/updates/{email.id}/confirm",
                       json={"confirm": False}, headers=HEADERS).status_code == 409
    assert client.post(f"/api/v1/email/updates/{email.id}/confirm",
                       json={"confirm": True, "applicationId": app.id, "status": "interview"},
                       headers=HEADERS).status_code == 409


def test_email_confirm_audit_row_names_the_job(client, db, user):
    # Regression (QA round 3, M4): email-sourced Activity rows read a
    # bare "Changed to Interview" — the audit feed must name the subject.
    make_master_resume(db, user)
    job = make_job(db)
    from src.core.apply import apply_to_job
    app = apply_to_job(db, user=user, job=job, mode="review", resume_id=None,
                       cover_letter_id=None, idempotency_key="confirm-subject-1")
    email = process_email(db, user, gmail_id="gmail-456", subject="Interview invitation — Software Engineer",
                          sender="hiring@acme.example", application_id=app.id)
    assert email.status_proposed == "interview"
    # The updates queue lists it before confirmation, with the job named.
    updates = client.get("/api/v1/email/updates", headers=HEADERS).json()
    assert len(updates) == 1, updates
    assert updates[0]["subject"] == "Interview invitation — Software Engineer"
    assert updates[0]["jobTitle"] == "Software Engineer"
    assert updates[0]["statusProposed"] == "interview"
    r = client.post(f"/api/v1/email/updates/{email.id}/confirm",
                    json={"confirm": True, "applicationId": app.id, "status": "interview"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert client.get("/api/v1/email/updates", headers=HEADERS).json() == []
    rows = client.get("/api/v1/audit-log", headers=HEADERS).json()["items"]
    confirmed = [row for row in rows if row["action"] == "email.update_confirmed"]
    assert confirmed, rows
    assert confirmed[0]["details"].get("subject") == "Software Engineer — Acme Pty Ltd"


def test_orphaned_audit_row_names_its_absence(client, db, user):
    # Regression (QA round 4, §3): orphaned pre-fix rows (application
    # wiped by a re-seed) rendered a bare "Changed to Interview". The
    # feed must say plainly the application is no longer available.
    write_audit(db, actor="email-sync", action="email.transition_applied", entity_type="application",
                entity_id="00000000-0000-0000-0000-000000000000", user_id=user.id,
                details={"kind": "interview", "to": "interview"})
    db.commit()
    rows = client.get("/api/v1/audit-log", headers=HEADERS).json()["items"]
    orphan = [row for row in rows if row["entityId"] == "00000000-0000-0000-0000-000000000000"]
    assert orphan, rows
    assert orphan[0]["details"].get("subject") == "Application no longer available"


def test_snapshot_only_row_composes_subject_without_application(client, db, user):
    # MED-5 router branch: a row carrying only the structured snapshot
    # fields (no stored "subject") still renders the job name after the
    # application is gone — it must not fall through to the orphan text.
    write_audit(db, actor=f"user:{user.id}", action="application.prepared", entity_type="application",
                entity_id="00000000-0000-0000-0000-000000000001", user_id=user.id,
                details={"job_title": "Software Engineer", "job_company": "Acme Pty Ltd",
                         "job_id": "gone", "mode": "review", "status": "pending-approval"})
    db.commit()
    rows = client.get("/api/v1/audit-log", headers=HEADERS).json()["items"]
    snap = [row for row in rows if row["entityId"] == "00000000-0000-0000-0000-000000000001"]
    assert snap, rows
    assert snap[0]["details"].get("subject") == "Software Engineer — Acme Pty Ltd"


def test_email_classification_thresholds():
    kind, conf = classify_email("Job offer — Software Engineer", "hiring@acme.example")
    assert kind == "offer" and conf >= 0.90
    kind, conf = classify_email("Interview invitation", "hiring@acme.example")
    assert kind == "interview" and conf >= 0.85
    kind, conf = classify_email("Thank you for applying", "hiring@acme.example")
    assert kind == "acknowledgement" and conf >= 0.80


def test_scam_signals_canonical_kebab():
    signals, score = scam_signals_for("Work from home", "", "Pay to apply now, earn $5000 a day from home", "")
    assert "pay-to-apply" in signals
    assert "no-company-info" in signals
    assert "missing-location" in signals
    expected_canonical = {
        "no-company-info",
        "pay-to-apply",
        "vague-description",
        "duplicate-posting",
        "suspicious-contact",
        "unrealistic-salary",
        "missing-location",
        "expired-posting",
        "repost-spam",
        "ghost-job",
        "boilerplate-description",
        "visa-mismatch",
    }
    assert SCAM_SIGNALS == expected_canonical
    assert all(s in expected_canonical for s in signals)
    assert score > 0


def test_audit_log_page_reports_tampered_chain_valid_false(client, db, user):
    from src.models.models import AuditLog

    row = write_audit(db, actor=f"user:{user.id}", action="settings.updated", entity_type="settings",
                      entity_id=str(user.id), user_id=user.id, details={"field": "mode"})
    db.commit()
    assert client.get("/api/v1/audit-log", headers=HEADERS).json()["chainValid"] is True

    db.query(AuditLog).filter(AuditLog.id == row.id).update({"action": "tampered"}, synchronize_session=False)
    db.commit()
    assert client.get("/api/v1/audit-log", headers=HEADERS).json()["chainValid"] is False
