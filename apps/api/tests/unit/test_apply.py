"""Apply guardrails — verified browser submission (ADR-028, amending ADR-026).

applyToJob prepares applications:
- Auto/Hybrid rule-matching prepares land in ``ready-to-submit`` (``applied_at=None``)
  and consume the daily cap at prepare time without prematurely marking ``applied``.
- Review mode and rule mismatches land in ``pending-approval``.

Only ``submit_application`` transitions ``status="applied"`` and sets ``applied_at``:
- ``submitted_by="agent"`` requires a verified employer acceptance receipt
  (``confirmed=True`` and ``verified is not False``).
- ``submitted_by="user"`` allows explicit user submission via POST /applications/{id}/submit.
"""
from __future__ import annotations

import uuid

import pytest
from _helpers import HEADERS, TestingSession, make_job, make_master_resume, set_auto_mode
from fastapi import HTTPException

from src.core.apply import (
    apply_to_job,
    cap_today_for_user,
    record_browser_outcome,
    submit_application,
)
from src.core.security import create_access_token
from src.core.storage import get_artifact_storage, reset_artifact_storage, user_artifact_prefix
from src.models.models import Application, AuditLog, CoverLetter, Job, Settings, User


def _apply(client, job_id, mode="auto", key="key-1"):
    return client.post(f"/api/v1/jobs/{job_id}/apply", json={"mode": mode},
                       headers={**HEADERS, "Idempotency-Key": key})


def _submit(client, application_id):
    return client.post(f"/api/v1/applications/{application_id}/submit", headers=HEADERS)


def test_review_prepare_never_submits(client, db, user):
    """Review mode only ever prepares: pending-approval, applied_at None."""
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="review", key="review-nosubmit-1")
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending-approval"
    assert r.json()["appliedAt"] is None
    app = db.query(Application).filter(Application.id == r.json()["id"]).first()
    assert app.status != "applied" and app.applied_at is None


def test_prepare_defaults_to_latest_cover_letter(client, db, user):
    """No cover_letter_id supplied -> attach job-tailored cover, else master cover."""
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    master_cover = CoverLetter(
        id=str(uuid.uuid4()), user_id=user.id, kind="master", version=1, approved=True,
        content={"body": "Dear Hiring Manager,\nMaster cover."},
    )
    job_cover = CoverLetter(
        id=str(uuid.uuid4()), user_id=user.id, kind="tailored", version=1, job_id=job.id,
        content={"body": "Dear Hiring Manager,\nTailored cover."},
    )
    db.add_all([master_cover, job_cover])
    db.commit()

    r = _apply(client, job.id, mode="review", key="cover-default-1")
    assert r.status_code == 201, r.text
    assert r.json()["coverLetterId"] == job_cover.id
    app = db.query(Application).filter(Application.id == r.json()["id"]).first()
    assert app.cover_letter_id == job_cover.id

    other_job = make_job(db)
    r2 = _apply(client, other_job.id, mode="review", key="cover-default-2")
    assert r2.status_code == 201, r2.text
    assert r2.json()["coverLetterId"] == master_cover.id


def test_auto_and_hybrid_prepare_ready_to_submit_and_agent_submits_with_receipt(client, db, user):
    """Auto/Hybrid: a rule-matching prepare lands ready-to-submit (appliedAt None),
    and transitions to applied only after submit_application verifies a receipt."""
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    for i, mode in enumerate(("hybrid", "auto")):
        job = make_job(db)
        r = _apply(client, job.id, mode=mode, key=f"agentsubmit-{i}")
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "ready-to-submit", r.text
        assert r.json()["appliedAt"] is None
        app = db.query(Application).filter(Application.id == r.json()["id"]).first()
        assert app.status == "ready-to-submit" and app.applied_at is None

        receipt = {"confirmed": True, "verified": True, "evidence": "Your application has been received"}
        submitted = submit_application(
            db,
            user=user,
            application=app,
            submitted_by="agent",
            submission_receipt=receipt,
        )
        assert submitted.status == "applied" and submitted.applied_at is not None
        assert submitted.submission_receipt_json == receipt
        # Idempotent replay on already-applied row
        again = submit_application(
            db, user=user, application=submitted, submitted_by="agent", submission_receipt=receipt
        )
        assert again.status == "applied"
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 2


def test_auto_prepare_consumes_prepared_cap_without_premature_applied(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="auto", key="ready-1")
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "ready-to-submit"
    assert r.json()["appliedAt"] is None
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 1


def test_review_prepare_does_not_consume_cap(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="review", key="review-1")
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending-approval"
    assert r.json()["appliedAt"] is None
    s = db.query(Settings).filter(Settings.user_id == user.id).first()
    assert s.auto_applied_today == 0


def test_prepared_cap_enforced_in_same_transaction(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=1)
    j1, j2 = make_job(db), make_job(db)
    assert _apply(client, j1.id, key="cap-1").status_code == 201
    r = _apply(client, j2.id, key="cap-2")
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "AUTO_CAP_EXCEEDED"
    assert db.query(Application).filter(Application.user_id == user.id).count() == 1


def test_cap_increment_ignores_a_stale_in_memory_counter(db, user):
    """The cap guard and increment are one conditional UPDATE.

    This session holds ``auto_applied_today == 0`` in memory while another
    session has already consumed the only slot. The old read-then-increment
    trusted the stale value and prepared anyway; the conditional UPDATE
    re-checks the stored row and refuses.
    """
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=1)
    job = make_job(db)
    db.expire_on_commit = False  # keep the stale read stale across commits
    stale = db.query(Settings).filter(Settings.user_id == user.id).first()
    assert stale.auto_applied_today == 0

    other = TestingSession()
    try:
        other.query(Settings).filter(Settings.user_id == user.id).update(
            {"auto_applied_today": 1, "auto_applied_date": cap_today_for_user(db, user.id)},
            synchronize_session=False,
        )
        other.commit()
    finally:
        other.close()
    assert stale.auto_applied_today == 0  # still stale: no expire reached it

    with pytest.raises(HTTPException) as exc:
        apply_to_job(db, user=user, job=job, mode="auto", resume_id=None,
                     cover_letter_id=None, idempotency_key="stale-cap-1")
    assert exc.value.status_code == 403
    assert db.query(Application).filter(Application.user_id == user.id).count() == 0


def test_cap_refund_ignores_a_stale_in_memory_counter(db, user):
    """The ``expired`` refund is one conditional UPDATE, like the increment.

    A read-modify-write refund overwrites a concurrent prepare's committed
    increment with the stale value it read, drifting the counter LOW — which
    then authorises prepares past ``auto_cap_per_day``.
    """
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    j1, j2 = make_job(db), make_job(db)
    db.expire_on_commit = False  # keep this session's Settings read stale

    app1 = apply_to_job(db, user=user, job=j1, mode="auto", resume_id=None,
                        cover_letter_id=None, idempotency_key="refund-stale-1")
    stale = db.query(Settings).filter(Settings.user_id == user.id).first()
    assert stale.auto_applied_today == 1

    # A concurrent runner prepares through its own session, so this session's
    # Settings object is never refreshed and stays one increment behind.
    other = TestingSession()
    try:
        other_user = other.query(User).filter(User.id == user.id).first()
        other_job = other.query(Job).filter(Job.id == j2.id).first()
        apply_to_job(other, user=other_user, job=other_job, mode="auto", resume_id=None,
                     cover_letter_id=None, idempotency_key="refund-stale-2")
    finally:
        other.close()
    assert stale.auto_applied_today == 1  # still stale: the DB now holds 2

    record_browser_outcome(db, user=user, application=app1, outcome="expired")

    fresh = TestingSession()
    try:
        counter = fresh.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today
        real_slots = fresh.query(Application).filter(
            Application.user_id == user.id,
            Application.auto_applied_date == cap_today_for_user(db, user.id),
        ).count()
    finally:
        fresh.close()
    assert counter == real_slots == 1, f"counter={counter} real_slots={real_slots}"


def test_idempotency_replay_returns_original(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r1 = _apply(client, job.id, key="idem-1")
    r2 = _apply(client, job.id, key="idem-1")
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]
    assert db.query(Application).filter(Application.user_id == user.id).count() == 1


def test_duplicate_block_without_idempotency(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    assert _apply(client, job.id, key="dup-1").status_code == 201
    r = _apply(client, job.id, key="dup-2")
    assert r.status_code == 409
    assert r.json()["code"] == "DUPLICATE_APPLICATION"


def test_profile_enforcement_salary_disclosed(client, db, user):
    make_master_resume(db, user, approved=True)
    s = set_auto_mode(db, user, cap=10)
    s.salary_must_be_disclosed = True
    db.commit()
    job = make_job(db, salary_disclosed=False, salary_min=None, salary_max=None)
    r = _apply(client, job.id, mode="auto", key="prof-1")
    assert r.status_code == 201
    # Rule mismatch in Auto -> pending-approval, never submitted, no cap consumed.
    assert r.json()["status"] == "pending-approval"
    assert r.json()["appliedAt"] is None
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 0


def test_unapproved_master_blocks_auto_prepare_but_not_review(client, db, user):
    """Auto only uses a master resume version approved at least once
    (spec §4): a rule-matching Auto prepare with an unapproved master is
    rejected (403 RESUME_NOT_APPROVED), consumes no cap, creates nothing.
    Review still prepares — the user reviews everything before pressing
    Submit himself."""
    make_master_resume(db, user, approved=False)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="auto", key="test-resume-1")
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "RESUME_NOT_APPROVED"
    assert db.query(Application).filter(Application.user_id == user.id).count() == 0
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 0
    r = _apply(client, job.id, mode="review", key="test-resume-2")
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending-approval"
    assert r.json()["appliedAt"] is None


def test_auto_submit_has_no_source_restriction(client, db, user):
    """Owner decision 2026-12-01: Hybrid/Auto may prepare a job from ANY
    source — LinkedIn, Greenhouse, or any other source — with no 403.
    The former source allowlist (seek/indeed/jora/adzuna only) is gone.
    A rule-matching prepare is submitted by the agent (applied_at set)."""
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    for i, source in enumerate(("linkedin", "greenhouse", "dodgy-jobs.example")):
        job = make_job(db, source=source)
        r = _apply(client, job.id, mode="auto", key=f"no-restriction-{i}")
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "ready-to-submit"
        assert r.json()["appliedAt"] is None


def test_user_submit_still_works_and_is_idempotent(client, db, user):
    """Review prepare, then the user presses Submit: applied; a second
    press returns the same application unchanged."""
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="review", key="user-submit-1")
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]
    s1 = _submit(client, app_id)
    assert s1.status_code == 200, s1.text
    assert s1.json()["status"] == "applied"
    assert s1.json()["appliedAt"] is not None
    s2 = _submit(client, app_id)
    assert s2.status_code == 200, s2.text
    assert s2.json()["id"] == app_id and s2.json()["status"] == "applied"


def test_invalid_uuid_rejected(client, db, user):
    r = client.post("/api/v1/jobs/not-a-uuid/apply", json={"mode": "review"},
                    headers={**HEADERS, "Idempotency-Key": "b1-1"})
    assert r.status_code == 422
    assert r.json()["code"] == "VALIDATION_FAILED"


def test_auto_mode_blocks_expired_and_pay_to_apply_without_override(client, db, user):
    from datetime import UTC, datetime, timedelta

    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    now = datetime.now(UTC)

    j_sig_exp = make_job(db)
    j_sig_exp.scam_signals = ["expired-posting"]
    j_sig_pay = make_job(db)
    j_sig_pay.scam_signals = ["pay-to-apply"]
    db.commit()

    flagged_jobs = [
        j_sig_exp,
        make_job(db, quality_status="expired"),
        make_job(db, expires_at=now - timedelta(days=1)),
        make_job(db, posted_at=now - timedelta(days=31)),
        make_job(db, description="Great role, but this position has been filled."),
        j_sig_pay,
        make_job(db, description="Please pay a fee upfront before interview."),
    ]
    for idx, job in enumerate(flagged_jobs):
        r = _apply(client, job.id, mode="auto", key=f"quality-block-{idx}")
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "pending-approval"
        assert r.json()["appliedAt"] is None
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 0


def test_scam_override_unblocks_auto_mode_and_review_still_prepares(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)

    overridden = make_job(db, scam_override=True)
    overridden.scam_signals = ["expired-posting", "pay-to-apply"]
    review_job = make_job(db, quality_status="expired")
    review_job.scam_signals = ["expired-posting"]
    db.commit()

    r_auto = _apply(client, overridden.id, mode="auto", key="quality-override-1")
    assert r_auto.status_code == 201, r_auto.text
    assert r_auto.json()["status"] == "ready-to-submit"
    assert r_auto.json()["appliedAt"] is None

    r_rev = _apply(client, review_job.id, mode="review", key="quality-review-1")
    assert r_rev.status_code == 201, r_rev.text
    assert r_rev.json()["status"] == "pending-approval"
    assert r_rev.json()["appliedAt"] is None


def test_auto_and_hybrid_block_job_is_closed_and_job_has_expired_and_unblock_on_override(
    client, db, user
):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)

    for mode in ("auto", "hybrid"):
        for idx, desc in enumerate(
            (
                "Thank you for your interest, however this job is closed.",
                "Notice: this job has expired and applications are not reviewed.",
            )
        ):
            blocked = make_job(db, description=desc)
            r_blocked = _apply(client, blocked.id, mode=mode, key=f"closed-blk-{mode}-{idx}")
            assert r_blocked.status_code == 201, r_blocked.text
            assert r_blocked.json()["status"] == "pending-approval"
            assert r_blocked.json()["appliedAt"] is None

            overridden = make_job(db, description=desc, scam_override=True)
            r_ok = _apply(client, overridden.id, mode=mode, key=f"closed-ovr-{mode}-{idx}")
            assert r_ok.status_code == 201, r_ok.text
            assert r_ok.json()["status"] == "ready-to-submit"
            assert r_ok.json()["appliedAt"] is None


def test_agent_submit_rejects_missing_or_unconfirmed_receipt(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="auto", key="no-receipt-1")
    assert r.status_code == 201
    app = db.query(Application).filter(Application.id == r.json()["id"]).first()

    for bad_receipt in (None, {"confirmed": False}, {"confirmed": True, "verified": False}):
        with pytest.raises(HTTPException) as exc_info:
            submit_application(
                db, user=user, application=app, submitted_by="agent", submission_receipt=bad_receipt
            )
        assert exc_info.value.status_code == 422
        db.refresh(app)
        assert app.status == "ready-to-submit"
        assert app.applied_at is None


def test_record_browser_outcome_unknown_blocks_auto_retry_and_expired_refunds_cap(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)

    # submission-unknown keeps applied_at=None and blocks subsequent auto-retry & duplicate apply with 409.
    j1 = make_job(db)
    r1 = _apply(client, j1.id, mode="auto", key="unk-1")
    app1 = db.query(Application).filter(Application.id == r1.json()["id"]).first()
    record_browser_outcome(
        db,
        user=user,
        application=app1,
        outcome="submission-unknown",
        submission_receipt={"confirmed": False, "outcome": "submission-unknown"},
        reason="No confirmation banner",
    )
    assert app1.status == "submission-unknown"
    assert app1.applied_at is None

    with pytest.raises(HTTPException) as exc_retry:
        submit_application(
            db,
            user=user,
            application=app1,
            submitted_by="agent",
            submission_receipt={"confirmed": True, "verified": True},
        )
    assert exc_retry.value.status_code == 409

    with pytest.raises(HTTPException) as exc_dup:
        apply_to_job(
            db, user=user, job=j1, mode="auto", resume_id=None, cover_letter_id=None, idempotency_key="unk-retry"
        )
    assert exc_dup.value.status_code == 409

    # expired refunds daily cap and clears auto_applied_date.
    j2 = make_job(db)
    r2 = _apply(client, j2.id, mode="auto", key="exp-1")
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 2
    app2 = db.query(Application).filter(Application.id == r2.json()["id"]).first()
    record_browser_outcome(db, user=user, application=app2, outcome="expired", reason="Job expired on portal")
    assert app2.status == "expired"
    assert app2.auto_applied_date is None
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == 1

    # waiting-for-user parks cleanly for takeover and writes audit log.
    j3 = make_job(db)
    r3 = _apply(client, j3.id, mode="auto", key="wait-1")
    app3 = db.query(Application).filter(Application.id == r3.json()["id"]).first()
    record_browser_outcome(db, user=user, application=app3, outcome="waiting-for-user", reason="CAPTCHA gate")
    assert app3.status == "waiting-for-user"
    assert app3.applied_at is None

    actions = {row.action for row in db.query(AuditLog).filter(AuditLog.user_id == user.id)}
    assert {"application.submission_unknown", "application.expired", "application.waiting_for_user"} <= actions


def test_confirmation_screenshot_endpoint_and_application_out_fields(
    client, db, user, tmp_path, monkeypatch
):
    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    reset_artifact_storage()
    try:
        make_master_resume(db, user, approved=True)
        set_auto_mode(db, user, cap=10)
        job = make_job(db)
        r = _apply(client, job.id, mode="auto", key="shot-1")
        app_id = r.json()["id"]
        app = db.query(Application).filter(Application.id == app_id).first()

        key = f"{user_artifact_prefix(user.id)}applications/{app_id}/confirmation.png"
        png_bytes = b"\x89PNG\r\n\x1a\nfake-confirmation-png"
        get_artifact_storage().put(key, png_bytes, content_type="image/png")

        receipt = {"confirmed": True, "verified": True, "evidence": "Application submitted"}
        submit_application(
            db,
            user=user,
            application=app,
            submitted_by="agent",
            submission_receipt=receipt,
            confirmation_screenshot_key=key,
        )

        r_get = client.get(f"/api/v1/applications/{app_id}", headers=HEADERS)
        assert r_get.status_code == 200
        payload = r_get.json()
        assert payload["submissionReceipt"] == receipt
        assert payload["confirmationScreenshotKey"] == key
        assert payload["confirmationScreenshotUrl"] == f"/api/v1/applications/{app_id}/confirmation-screenshot"

        r_png = client.get(payload["confirmationScreenshotUrl"], headers=HEADERS)
        assert r_png.status_code == 200
        assert r_png.headers["content-type"].startswith("image/png")
        assert r_png.headers["x-content-type-options"] == "nosniff"
        assert r_png.content == png_bytes

        # Cross-user access is 404.
        other = User(id=str(uuid.uuid4()), email="other-app@example.com", name="Other")
        db.add(other)
        db.commit()
        other_headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(other.id))}"}
        assert client.get(payload["confirmationScreenshotUrl"], headers=other_headers).status_code == 404
    finally:
        reset_artifact_storage()


def test_record_browser_outcome_never_overwrites_applied(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    r = _apply(client, job.id, mode="auto", key="term-1")
    app = db.query(Application).filter(Application.id == r.json()["id"]).first()
    submit_application(
        db,
        user=user,
        application=app,
        submitted_by="agent",
        submission_receipt={"confirmed": True, "verified": True},
    )
    applied_at = app.applied_at
    cap_before = db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today

    for outcome in ("expired", "submission-unknown", "waiting-for-user", "ready-to-submit"):
        res = record_browser_outcome(db, user=user, application=app, outcome=outcome, reason="late event")
        assert res.status == "applied"
        assert res.applied_at == applied_at
    assert db.query(Settings).filter(Settings.user_id == user.id).first().auto_applied_today == cap_before


def test_visa_mismatch_hard_reject_auto_hybrid_respects_override(db, user):
    from src.core.apply import check_profile_rules
    from src.models.models import Profile

    s = set_auto_mode(db, user, cap=10)
    profile = Profile(id=str(uuid.uuid4()), user_id=user.id, name="Visa", is_active=True, requires_sponsorship=True)
    job = make_job(db)
    job.scam_signals = ["visa-mismatch"]
    job.scam_override = False
    db.commit()

    assert "visa-mismatch" in check_profile_rules(job, s, profile, mode="auto")
    assert "visa-mismatch" in check_profile_rules(job, s, profile, mode="hybrid")
    assert "visa-mismatch" not in check_profile_rules(job, s, profile, mode="review")

    job.scam_override = True
    assert "visa-mismatch" not in check_profile_rules(job, s, profile, mode="auto")

    job.scam_override = False
    profile.requires_sponsorship = False
    assert "visa-mismatch" not in check_profile_rules(job, s, profile, mode="auto")


def test_get_application_hides_trashed_and_read_routes_require_permission(client, db, user):
    from datetime import UTC, datetime

    from src.plugins.applications.router import (
        compare_offers,
        get_application,
        get_application_offer,
        list_applications,
    )

    job = make_job(db)
    app = Application(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        status="pending-approval",
        mode="review",
        deleted_at=datetime.now(UTC),
    )
    db.add(app)
    db.commit()

    assert client.get(f"/api/v1/applications/{app.id}", headers=HEADERS).status_code == 404
    assert client.get(f"/api/v1/applications/{app.id}?include_deleted=true", headers=HEADERS).status_code == 200

    # All 4 read routes declare applications.read permission dependency.
    import inspect

    for fn in (list_applications, get_application, get_application_offer, compare_offers):
        assert "_perm" in inspect.signature(fn).parameters, f"{fn.__name__} missing _perm"


def test_status_patch_enforces_strict_fsm_and_cadence_routes(client, db, user):
    job = make_job(db)
    app = Application(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        status="rejected",
        mode="review",
    )
    db.add(app)
    db.commit()

    # Terminal status 'rejected' cannot transition to 'interview' (409).
    bad = client.patch(
        f"/api/v1/applications/{app.id}/status",
        headers=HEADERS,
        json={"status": "interview"},
    )
    assert bad.status_code == 409

    # Valid transition applied -> interview succeeds.
    app.status = "applied"
    db.commit()
    ok = client.patch(
        f"/api/v1/applications/{app.id}/status",
        headers=HEADERS,
        json={"status": "interview"},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "interview"

    # Follow-up [7, 14, 21] cadence: schedule step 1 -> snooze -> done advances 1 -> 2 -> 3.
    s1_resp = client.post(
        f"/api/v1/applications/{app.id}/follow-up-schedule",
        headers=HEADERS,
    )
    assert s1_resp.status_code == 201, s1_resp.text
    s1 = s1_resp.json()
    assert s1["step"] == 1 and s1["status"] == "pending"

    snoozed = client.post(
        f"/api/v1/follow-up-schedule/{s1['id']}/snooze",
        headers=HEADERS,
        json={"days": 5},
    )
    assert snoozed.status_code == 200
    assert snoozed.json()["status"] == "snoozed"

    d1 = client.post(f"/api/v1/follow-up-schedule/{s1['id']}/done", headers=HEADERS)
    assert d1.status_code == 200
    assert d1.json()["completed"]["status"] == "done"
    s2 = d1.json()["next"]
    assert s2 is not None and s2["step"] == 2 and s2["status"] == "pending"

    d2 = client.post(f"/api/v1/follow-up-schedule/{s2['id']}/done", headers=HEADERS)
    assert d2.status_code == 200
    s3 = d2.json()["next"]
    assert s3 is not None and s3["step"] == 3 and s3["status"] == "pending"

    d3 = client.post(f"/api/v1/follow-up-schedule/{s3['id']}/done", headers=HEADERS)
    assert d3.status_code == 200
    assert d3.json()["next"] is None

    listing = client.get(
        f"/api/v1/applications/{app.id}/follow-up-schedule",
        headers=HEADERS,
    )
    assert listing.status_code == 200
    assert [row["step"] for row in listing.json()] == [1, 2, 3]
