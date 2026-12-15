"""submitApplication: the user-facing submit endpoint. The single submit
function underneath is also how the agent submits in Auto/Hybrid
(owner decision 2026-12-01, ADR-026); this file tests the user pressing
Submit himself. Idempotent; 404 for unknown applications."""
from __future__ import annotations

from _helpers import HEADERS, make_job, make_master_resume, set_auto_mode

from src.models.models import Application


def _prepare(client, job_id, mode="auto", key="k"):
    r = client.post(f"/api/v1/jobs/{job_id}/apply", json={"mode": mode},
                    headers={**HEADERS, "Idempotency-Key": key})
    assert r.status_code == 201, r.text
    return r.json()


def test_user_submit_submits_prepared_application(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    # Review prepare (never auto-submits) so the user Submit is the
    # submission under test.
    app = _prepare(client, make_job(db).id, mode="review", key="sub-1")
    assert app["status"] == "pending-approval"
    r = client.post(f"/api/v1/applications/{app['id']}/submit", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "applied"
    assert r.json()["appliedAt"] is not None
    row = db.query(Application).filter(Application.id == app["id"]).first()
    assert row.status == "applied" and row.applied_at is not None


def test_user_submit_from_pending_approval(client, db, user):
    make_master_resume(db, user, approved=True)
    app = _prepare(client, make_job(db).id, mode="review", key="sub-2")
    assert app["status"] == "pending-approval"
    r = client.post(f"/api/v1/applications/{app['id']}/submit", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "applied"


def test_submit_is_idempotent(client, db, user):
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    app = _prepare(client, make_job(db).id, key="sub-3")
    first = client.post(f"/api/v1/applications/{app['id']}/submit", headers=HEADERS)
    second = client.post(f"/api/v1/applications/{app['id']}/submit", headers=HEADERS)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["appliedAt"] == second.json()["appliedAt"]
    assert db.query(Application).filter(Application.user_id == user.id).count() == 1


def test_submit_unknown_application_404(client, db, user):
    r = client.post("/api/v1/applications/00000000-0000-0000-0000-000000000000/submit", headers=HEADERS)
    assert r.status_code == 404


def test_submit_requires_auth(client, db, user):
    make_master_resume(db, user, approved=True)
    app = _prepare(client, make_job(db).id, mode="review", key="sub-4")
    assert client.post(f"/api/v1/applications/{app['id']}/submit").status_code == 401


def test_user_submit_allowed_from_waiting_for_user_and_submission_unknown_and_status_patch_outcomes(
    client, db, user
):
    make_master_resume(db, user, approved=True)
    app = _prepare(client, make_job(db).id, mode="review", key="sub-5")
    for status in ("waiting-for-user", "submission-unknown", "expired"):
        r_st = client.patch(
            f"/api/v1/applications/{app['id']}/status", json={"status": status}, headers=HEADERS
        )
        assert r_st.status_code == 200, r_st.text
        assert r_st.json()["status"] == status

    r_wait = client.patch(
        f"/api/v1/applications/{app['id']}/status", json={"status": "waiting-for-user"}, headers=HEADERS
    )
    assert r_wait.status_code == 409  # expired is terminal under strict FSM

    app2 = _prepare(client, make_job(db).id, mode="review", key="sub-6")
    r_wait2 = client.patch(
        f"/api/v1/applications/{app2['id']}/status", json={"status": "waiting-for-user"}, headers=HEADERS
    )
    assert r_wait2.status_code == 200
    r_sub = client.post(f"/api/v1/applications/{app2['id']}/submit", headers=HEADERS)
    assert r_sub.status_code == 200
    assert r_sub.json()["status"] == "applied"
    assert client.get(
        f"/api/v1/applications/{app2['id']}/confirmation-screenshot", headers=HEADERS
    ).status_code == 404
