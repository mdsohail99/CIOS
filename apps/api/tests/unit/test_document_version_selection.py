"""Per-job tailored document version selection and pruning."""
from __future__ import annotations

import uuid
from typing import Any

from _helpers import HEADERS, make_job, make_master_resume

from src.core.apply import apply_to_job
from src.models.models import Application, AuditLog, CoverLetter, Resume, User


def _make_resume(db: Any, user: Any, *, kind: str, version: int, job_id: str | None = None,
                 selected: bool = False) -> Resume:
    row = Resume(
        id=str(uuid.uuid4()), user_id=user.id, kind=kind, version=version,
        job_id=job_id, approved=False, selected=selected,
        content={"name": "Test User", "summary": f"Resume v{version}"},
    )
    db.add(row)
    db.commit()
    return row


def _make_cover(db: Any, user: Any, *, kind: str, version: int, job_id: str | None = None,
                selected: bool = False) -> CoverLetter:
    row = CoverLetter(
        id=str(uuid.uuid4()), user_id=user.id, kind=kind, version=version,
        job_id=job_id, approved=False, selected=selected,
        content={"body": f"Cover v{version}"},
    )
    db.add(row)
    db.commit()
    return row


def test_list_resumes_filters_by_job_and_reports_selected(client: Any, db: Any, user: Any) -> None:
    master = make_master_resume(db, user)
    job_a = make_job(db, title="Role A")
    job_b = make_job(db, title="Role B")
    ra1 = _make_resume(db, user, kind="tailored", version=2, job_id=job_a.id)
    ra2 = _make_resume(db, user, kind="tailored", version=3, job_id=job_a.id)
    rb = _make_resume(db, user, kind="tailored", version=4, job_id=job_b.id)

    resp_a = client.get(f"/api/v1/resumes?kind=tailored&jobId={job_a.id}", headers=HEADERS)
    assert resp_a.status_code == 200, resp_a.text
    ids_a = {row["id"] for row in resp_a.json()}
    assert ids_a == {ra1.id, ra2.id}
    assert all(row["selected"] is False for row in resp_a.json())

    resp_b = client.get(f"/api/v1/resumes?kind=tailored&jobId={job_b.id}", headers=HEADERS)
    assert {row["id"] for row in resp_b.json()} == {rb.id}
    assert master.id not in ids_a | {row["id"] for row in resp_b.json()}


def test_select_resume_switches_selection_and_prunes_only_same_job(client: Any, db: Any, user: Any) -> None:
    master = make_master_resume(db, user)
    job_a = make_job(db, title="Role A")
    job_b = make_job(db, title="Role B")
    r1 = _make_resume(db, user, kind="tailored", version=2, job_id=job_a.id)
    r2 = _make_resume(db, user, kind="tailored", version=3, job_id=job_a.id)
    rb = _make_resume(db, user, kind="tailored", version=4, job_id=job_b.id)
    r1_id, r2_id, rb_id, master_id = r1.id, r2.id, rb.id, master.id
    app_existing = Application(
        id=str(uuid.uuid4()), user_id=user.id, job_id=job_a.id,
        status="pending-approval", mode="review", resume_id=r1_id,
    )
    app_id = app_existing.id
    db.add(app_existing)
    db.commit()

    # Select without pruning: only selection flags change.
    sel1 = client.post(f"/api/v1/documents/{r1_id}/select", json={}, headers=HEADERS)
    assert sel1.status_code == 200, sel1.text
    assert sel1.json() == {
        "id": r1_id, "kind": "resume", "jobId": job_a.id, "selected": True, "prunedIds": [],
    }
    db.expire_all()
    assert db.get(Resume, r1_id).selected is True
    assert db.get(Resume, r2_id).selected is False
    assert db.get(Resume, rb_id).selected is False

    # Select the better version and prune siblings of job A.
    sel2 = client.post(f"/api/v1/documents/{r2_id}/select", json={"pruneOthers": True}, headers=HEADERS)
    assert sel2.status_code == 200, sel2.text
    body = sel2.json()
    assert body["id"] == r2_id and body["selected"] is True
    assert body["prunedIds"] == [r1_id]

    db.expire_all()
    assert db.get(Resume, r2_id) is not None and db.get(Resume, r2_id).selected is True
    assert db.get(Resume, r1_id) is None
    assert db.get(Resume, rb_id) is not None  # other job untouched
    assert db.get(Resume, master_id) is not None  # master untouched

    app_after = db.get(Application, app_id)
    assert app_after.resume_id == r2_id  # repointed to the kept version

    actions = {
        row.action
        for row in db.query(AuditLog).filter(AuditLog.user_id == user.id).all()
    }
    assert "document.selected" in actions
    assert "document.pruned" in actions

    list_resp = client.get(f"/api/v1/resumes?kind=tailored&jobId={job_a.id}", headers=HEADERS)
    assert [row["id"] for row in list_resp.json()] == [r2_id]


def test_select_cover_letter_and_prune(client: Any, db: Any, user: Any) -> None:
    job_a = make_job(db, title="Role A")
    job_b = make_job(db, title="Role B")
    c1 = _make_cover(db, user, kind="tailored", version=2, job_id=job_a.id)
    c2 = _make_cover(db, user, kind="tailored", version=3, job_id=job_a.id)
    cb = _make_cover(db, user, kind="tailored", version=4, job_id=job_b.id)
    c1_id, c2_id, cb_id = c1.id, c2.id, cb.id
    app_existing = Application(
        id=str(uuid.uuid4()), user_id=user.id, job_id=job_a.id,
        status="pending-approval", mode="review", cover_letter_id=c1_id,
    )
    app_id = app_existing.id
    db.add(app_existing)
    db.commit()

    resp = client.post(f"/api/v1/documents/{c2_id}/select", json={"pruneOthers": True}, headers=HEADERS)
    assert resp.status_code == 200, resp.text
    assert resp.json()["kind"] == "cover_letter"
    assert resp.json()["prunedIds"] == [c1_id]

    db.expire_all()
    assert db.get(CoverLetter, c2_id).selected is True
    assert db.get(CoverLetter, c1_id) is None
    assert db.get(CoverLetter, cb_id) is not None
    assert db.get(Application, app_id).cover_letter_id == c2_id


def test_select_rejects_master_and_missing_or_foreign_documents(client: Any, db: Any, user: Any) -> None:
    master = make_master_resume(db, user)
    resp_master = client.post(f"/api/v1/documents/{master.id}/select", json={}, headers=HEADERS)
    assert resp_master.status_code == 400

    missing = client.post(f"/api/v1/documents/{uuid.uuid4()}/select", json={}, headers=HEADERS)
    assert missing.status_code == 404

    other = User(id=str(uuid.uuid4()), email=f"other-{uuid.uuid4().hex[:8]}@example.com", name="Other")
    db.add(other)
    db.commit()
    job = make_job(db, title="Role A")
    foreign = _make_resume(db, other, kind="tailored", version=1, job_id=job.id)
    resp_foreign = client.post(f"/api/v1/documents/{foreign.id}/select", json={}, headers=HEADERS)
    assert resp_foreign.status_code == 404


def test_apply_defaults_to_selected_tailored_resume_and_cover(db: Any, user: Any) -> None:
    make_master_resume(db, user, approved=True)
    job = make_job(db, title="Selected Version Job")
    _make_resume(db, user, kind="tailored", version=2, job_id=job.id, selected=False)
    selected_resume = _make_resume(db, user, kind="tailored", version=3, job_id=job.id, selected=True)
    _make_cover(db, user, kind="tailored", version=2, job_id=job.id, selected=False)
    selected_cover = _make_cover(db, user, kind="tailored", version=3, job_id=job.id, selected=True)

    app = apply_to_job(
        db, user=user, job=job, mode="review",
        resume_id=None, cover_letter_id=None, idempotency_key="selected-version-apply",
    )
    assert app.resume_id == selected_resume.id
    assert app.cover_letter_id == selected_cover.id
