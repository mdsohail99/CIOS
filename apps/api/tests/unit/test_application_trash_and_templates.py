"""Phase 10.2 & 10.3 tests: Soft-Delete Trash/Restore, Notes/Tags, and Follow-Up Templates."""
from __future__ import annotations

import uuid

import pytest
from _helpers import HEADERS, make_job
from sqlalchemy import delete, text

from src.core.config import settings as app_settings
from src.core.storage import get_artifact_storage, reset_artifact_storage
from src.models.models import (
    Application,
    Email,
    FollowUp,
    FollowUpTemplate,
    NetworkingContact,
    Offer,
)


@pytest.fixture(autouse=True)
def _clean_templates(db):
    db.execute(delete(FollowUpTemplate))
    db.commit()
    yield
    db.execute(delete(FollowUpTemplate))
    db.commit()


@pytest.fixture(autouse=True)
def _disable_rate_limits():
    old = app_settings.rate_limit_enabled
    app_settings.rate_limit_enabled = False
    yield
    app_settings.rate_limit_enabled = old


def _register_user(client, email: str) -> dict[str, str]:
    r = client.post(
        "/auth/register",
        json={"email": email, "password": "Password12345", "name": email.split("@")[0]},
    )
    assert r.status_code == 201, r.text
    token = r.json()["accessToken"]
    client.cookies.clear()
    return {"Authorization": f"Bearer {token}"}


def _create_app(client, db, *, key: str = "trash-app-1", headers: dict[str, str] | None = None) -> str:
    job = make_job(db)
    r = client.post(
        f"/api/v1/jobs/{job.id}/apply",
        json={"mode": "review"},
        headers={**(headers or HEADERS), "Idempotency-Key": key},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


# --- Phase 10.2: Soft-Delete Trash, Restore, and Permanent A-05 Cascade -----


def test_soft_delete_hides_from_list_shows_in_trash_and_restores(client, db, user):
    app_id = _create_app(client, db, key="soft-del-1")

    # Initially visible in main list, absent from trash.
    assert [a["id"] for a in client.get("/api/v1/applications", headers=HEADERS).json()["items"]] == [app_id]
    assert client.get("/api/v1/applications/trash", headers=HEADERS).json() == []

    # Default DELETE is soft-delete.
    d = client.delete(f"/api/v1/applications/{app_id}", headers=HEADERS)
    assert d.status_code == 200, d.text
    assert d.json() == {"deleted": True, "permanent": False, "id": app_id}

    # Hidden from main list, visible in /trash with deletedAt set.
    assert client.get("/api/v1/applications", headers=HEADERS).json()["items"] == []
    trash = client.get("/api/v1/applications/trash", headers=HEADERS)
    assert trash.status_code == 200
    assert len(trash.json()) == 1
    assert trash.json()[0]["id"] == app_id
    assert trash.json()[0]["deletedAt"] is not None

    # Restore brings it back to main list and empties /trash.
    restored = client.post(f"/api/v1/applications/{app_id}/restore", headers=HEADERS)
    assert restored.status_code == 200, restored.text
    assert restored.json()["id"] == app_id
    assert restored.json()["deletedAt"] is None
    assert [a["id"] for a in client.get("/api/v1/applications", headers=HEADERS).json()["items"]] == [app_id]
    assert client.get("/api/v1/applications/trash", headers=HEADERS).json() == []


def test_permanent_delete_preserves_a05_fk_cascade_and_artifact_cleanup(
    client, db, user, tmp_path, monkeypatch
):
    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    reset_artifact_storage()
    try:
        db.execute(text("PRAGMA foreign_keys=ON"))
        storage = get_artifact_storage()

        app_id = _create_app(client, db, key="perm-del-1")
        shot_key = f"users/{user.id}/applications/{app_id}/confirm.png"
        storage.put(shot_key, b"\x89PNG\r\n\x1a\n", content_type="image/png")
        app_row = db.query(Application).filter(Application.id == app_id).one()
        app_row.confirmation_screenshot_key = shot_key
        em_id = str(uuid.uuid4())
        ct_id = str(uuid.uuid4())
        fu_id = str(uuid.uuid4())
        of_id = str(uuid.uuid4())
        em = Email(id=em_id, user_id=user.id, application_id=app_id, gmail_id="gm-p10", subject="Re")
        ct = NetworkingContact(id=ct_id, user_id=user.id, application_id=app_id, name="Alice")
        fu = FollowUp(id=fu_id, user_id=user.id, application_id=app_id, subject="S", body="B")
        of = Offer(id=of_id, user_id=user.id, application_id=app_id)
        db.add_all([em, ct, fu, of])
        db.commit()

        # Soft-delete first, then permanently purge from trash.
        assert client.delete(f"/api/v1/applications/{app_id}", headers=HEADERS).status_code == 200
        assert storage.exists(shot_key) is True  # soft-delete keeps artifacts

        perm = client.delete(f"/api/v1/applications/{app_id}?permanent=true", headers=HEADERS)
        assert perm.status_code == 204
        assert storage.exists(shot_key) is False

        db.expire_all()
        assert db.query(Application).filter(Application.id == app_id).count() == 0
        assert db.query(FollowUp).filter(FollowUp.id == fu_id).count() == 0
        assert db.query(Offer).filter(Offer.id == of_id).count() == 0
        assert db.query(Email).filter(Email.id == em_id).one().application_id is None
        assert db.query(NetworkingContact).filter(NetworkingContact.id == ct_id).one().application_id is None
    finally:
        db.rollback()
        db.execute(text("PRAGMA foreign_keys=OFF"))
        db.commit()
        reset_artifact_storage()


def test_trash_and_notes_cross_user_isolation(client, db, user):
    app_id = _create_app(client, db, key="iso-app-1")
    other_headers = _register_user(client, "trash-other@example.com")

    assert client.delete(f"/api/v1/applications/{app_id}", headers=other_headers).status_code == 404
    assert client.patch(
        f"/api/v1/applications/{app_id}",
        json={"tags": ["hijack"]},
        headers=other_headers,
    ).status_code == 404
    assert client.post(f"/api/v1/applications/{app_id}/restore", headers=other_headers).status_code == 404

    assert client.delete(f"/api/v1/applications/{app_id}", headers=HEADERS).status_code == 200
    assert client.get("/api/v1/applications/trash", headers=other_headers).json() == []


def test_trashed_applications_cannot_be_submitted_and_excluded_from_dashboard_and_state(
    client, db, user
):
    job = make_job(db)
    r = client.post(
        f"/api/v1/jobs/{job.id}/apply",
        json={"mode": "review"},
        headers={**HEADERS, "Idempotency-Key": "trash-submit-guard-1"},
    )
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]

    # Before soft-delete: visible in /dashboard/stats and /state.
    assert client.get("/api/v1/dashboard/stats", headers=HEADERS).json()["totalPrepared"] == 1
    state_before = client.get("/api/v1/state", headers=HEADERS).json()
    assert state_before["stats"]["totalPrepared"] == 1
    assert [a["id"] for a in state_before["applications"]] == [app_id]

    # Soft-delete moves it to Trash.
    assert client.delete(f"/api/v1/applications/{app_id}", headers=HEADERS).status_code == 200

    # Submitting a trashed application MUST fail with 409.
    sub = client.post(f"/api/v1/applications/{app_id}/submit", headers=HEADERS)
    assert sub.status_code == 409, sub.text
    assert "trash" in sub.json()["message"].lower()

    # Re-applying to the same job while trashed returns 409 pointing at Trash.
    reapply = client.post(
        f"/api/v1/jobs/{job.id}/apply",
        json={"mode": "review"},
        headers={**HEADERS, "Idempotency-Key": "trash-reapply-2"},
    )
    assert reapply.status_code == 409, reapply.text
    assert "trash" in reapply.json()["message"].lower()

    # Active mutation endpoints hide trashed applications (404).
    assert client.patch(
        f"/api/v1/applications/{app_id}",
        json={"tags": ["nope"]},
        headers=HEADERS,
    ).status_code == 404
    assert client.patch(
        f"/api/v1/applications/{app_id}/status",
        json={"status": "interview"},
        headers=HEADERS,
    ).status_code == 404

    # Excluded from /dashboard/stats, /state, and /dashboard/funnel.
    stats_after = client.get("/api/v1/dashboard/stats", headers=HEADERS).json()
    assert stats_after["totalApplied"] == 0
    assert stats_after["totalPrepared"] == 0
    state_after = client.get("/api/v1/state", headers=HEADERS).json()
    assert state_after["stats"]["totalPrepared"] == 0
    assert state_after["applications"] == []
    funnel_after = client.get("/api/v1/dashboard/funnel", headers=HEADERS).json()
    assert funnel_after["funnel"][0]["count"] == 0


# --- Phase 10.3: Notes & Tags persistence and sanitization ------------------


def test_application_notes_and_tags_patch_persistence(client, db, user):
    app_id = _create_app(client, db, key="notes-tags-1")
    long_note = "A" * 2500
    many_tags = [f"  tag-{i}  " for i in range(25)] + ["TAG-0", "", "   ", "x" * 60]

    resp = client.patch(
        f"/api/v1/applications/{app_id}",
        json={
            "notes": [
                {"id": "n-1", "text": "Spoke with recruiter", "createdAt": "2026-12-10T01:00:00Z"},
                {"id": "n-2", "text": long_note, "createdAt": "2026-12-10T02:00:00Z"},
            ],
            "tags": many_tags,
        },
        headers=HEADERS,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["notes"]) == 2
    assert body["notes"][0]["text"] == "Spoke with recruiter"
    assert len(body["notes"][1]["text"]) == 2000
    assert len(body["tags"]) == 20
    assert body["tags"][0] == "tag-0"
    assert len({t.lower() for t in body["tags"]}) == 20

    # Verify tag length cap (40 chars) & persistence on GET.
    resp2 = client.patch(
        f"/api/v1/applications/{app_id}",
        json={"tags": ["  " + ("z" * 55) + "  ", "Priority", "priority"]},
        headers=HEADERS,
    )
    assert resp2.status_code == 200
    assert resp2.json()["tags"] == ["z" * 40, "Priority"]

    fetched = client.get(f"/api/v1/applications/{app_id}", headers=HEADERS)
    assert fetched.status_code == 200
    assert fetched.json()["tags"] == ["z" * 40, "Priority"]
    assert len(fetched.json()["notes"]) == 2


# --- Phase 10.3: Follow-Up Templates CRUD & safe rendering ------------------


def test_follow_up_templates_crud_render_and_isolation(client, db, user):
    created = client.post(
        "/api/v1/follow-up-templates",
        json={
            "name": "7-day check-in",
            "subject": "Following up: {{role}} at {{company}}",
            "body": (
                "Hi {{contactName}},\n"
                "Checking in on my {{role}} application to {{company}} "
                "(applied {{appliedDate}}). Literal braces {0.__class__} stay safe."
            ),
        },
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    tpl = created.json()
    tpl_id = tpl["id"]

    listed = client.get("/api/v1/follow-up-templates", headers=HEADERS)
    assert listed.status_code == 200
    assert [t["id"] for t in listed.json()] == [tpl_id]

    # Render with variables (including a variable value containing another placeholder).
    rendered = client.post(
        f"/api/v1/follow-up-templates/{tpl_id}/render",
        json={
            "company": "Acme {{role}} Labs",
            "role": "Staff Engineer",
            "contactName": "Jordan",
            "appliedDate": "2026-12-01",
        },
        headers=HEADERS,
    )
    assert rendered.status_code == 200, rendered.text
    assert rendered.json()["subject"] == "Following up: Staff Engineer at Acme {{role}} Labs"
    assert "Hi Jordan," in rendered.json()["body"]
    assert "(applied 2026-12-01)" in rendered.json()["body"]
    assert "{0.__class__}" in rendered.json()["body"]

    # Blank optional fields (e.g. contactName omitted) fall back cleanly without broken punctuation.
    rendered_blank = client.post(
        f"/api/v1/follow-up-templates/{tpl_id}/render",
        json={"company": "Orbit Corp", "role": "Backend Engineer", "contactName": "", "appliedDate": ""},
        headers=HEADERS,
    )
    assert rendered_blank.status_code == 200, rendered_blank.text
    assert "Hi Hiring Team," in rendered_blank.json()["body"]
    assert "Hi ," not in rendered_blank.json()["body"]
    assert "(applied recently)" in rendered_blank.json()["body"]

    # Update template.
    updated = client.patch(
        f"/api/v1/follow-up-templates/{tpl_id}",
        json={"name": "10-day check-in"},
        headers=HEADERS,
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "10-day check-in"

    # Cross-user isolation.
    other_headers = _register_user(client, "tpl-other@example.com")
    assert client.get("/api/v1/follow-up-templates", headers=other_headers).json() == []
    assert client.patch(
        f"/api/v1/follow-up-templates/{tpl_id}",
        json={"name": "Hijack"},
        headers=other_headers,
    ).status_code == 404
    assert client.post(
        f"/api/v1/follow-up-templates/{tpl_id}/render",
        json={"company": "X"},
        headers=other_headers,
    ).status_code == 404
    assert client.delete(f"/api/v1/follow-up-templates/{tpl_id}", headers=other_headers).status_code == 404

    # Delete template.
    deleted = client.delete(f"/api/v1/follow-up-templates/{tpl_id}", headers=HEADERS)
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": tpl_id}
    assert client.get("/api/v1/follow-up-templates", headers=HEADERS).json() == []
