"""Wave 3 Track Z5 tests: Activity detail/export/purge/SSE and CRM activity/proposals."""
from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from _helpers import HEADERS
from sqlalchemy import delete

from src.core.audit import write_audit
from src.models.models import (
    AuditLog,
    ContactActivity,
    ContactProposal,
    NetworkingContact,
    User,
)


@pytest.fixture(autouse=True)
def _clean_crm_and_audit(db):
    for model in (ContactActivity, ContactProposal, NetworkingContact, AuditLog):
        db.execute(delete(model))
    db.commit()
    yield
    for model in (ContactActivity, ContactProposal, NetworkingContact, AuditLog):
        db.execute(delete(model))
    db.commit()


def _make_other_user(db, role: str = "user") -> User:
    other = User(id=str(uuid.uuid4()), email=f"other-{uuid.uuid4()}@example.com", role=role)
    db.add(other)
    db.commit()
    return other


# -- Activity log -----------------------------------------------------------


def test_audit_export_json_csv_redaction_and_formula_neutralization(client, db, user):
    other = _make_other_user(db)
    write_audit(
        db,
        actor="=HYPERLINK(\"http://evil\")",
        action="+danger",
        entity_type="-type",
        entity_id="@id",
        user_id=user.id,
        details={"api_key": "sk-super-secret-value-123456", "note": "hello"},
    )
    write_audit(
        db,
        actor="\ttab",
        action="\rcr",
        entity_type="test",
        entity_id="sys-1",
        user_id=None,
        details={"msg": "system"},
    )
    write_audit(
        db,
        actor="user:other",
        action="other.secret",
        entity_type="test",
        entity_id="other-1",
        user_id=other.id,
        details={"msg": "private"},
    )
    db.commit()

    # Non-admin sees own + system rows only, never other's row.
    user.role = "user"
    db.commit()

    rj = client.get("/api/v1/audit-log/export", params={"format": "json"}, headers=HEADERS)
    assert rj.status_code == 200, rj.text
    entries = rj.json()["entries"]
    assert len(entries) == 2
    assert all(e["entityId"] != "other-1" for e in entries)
    raw = json.dumps(entries)
    assert "sk-super-secret" not in raw
    assert "REDACTED" in raw

    rc = client.get("/api/v1/audit-log/export", params={"format": "csv"}, headers=HEADERS)
    assert rc.status_code == 200, rc.text
    assert rc.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(rc.text)))
    assert len(rows) == 2
    by_entity = {row["entityId"].lstrip("'"): row for row in rows}
    ev = by_entity["@id"]
    assert ev["actor"].startswith("'=")
    assert ev["action"].startswith("'+")
    assert ev["entityType"].startswith("'-")
    assert ev["entityId"].startswith("'@")
    sys_ev = by_entity["sys-1"]
    assert sys_ev["actor"].startswith("'\t")
    assert sys_ev["action"].startswith("'\r")

    # Admin sees all rows including other user's row.
    user.role = "admin"
    db.commit()
    ra = client.get("/api/v1/audit-log/export", params={"format": "json"}, headers=HEADERS)
    assert ra.status_code == 200, ra.text
    assert len(ra.json()["entries"]) == 3


def test_audit_stream_detail_and_cross_user_404(client, db, user):
    other = _make_other_user(db)
    own_row = write_audit(
        db,
        actor=f"user:{user.id}",
        action="resume.updated",
        entity_type="resume",
        entity_id="res-1",
        user_id=user.id,
        details={"token": "bearer-secret-9999", "ok": True},
    )
    other_row = write_audit(
        db,
        actor=f"user:{other.id}",
        action="resume.updated",
        entity_type="resume",
        entity_id="res-other",
        user_id=other.id,
        details={"ok": True},
    )
    user.role = "user"
    db.commit()

    stream = client.get("/api/v1/audit-log/stream", params={"limit": 10, "once": "true"}, headers=HEADERS)
    assert stream.status_code == 200, stream.text
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert ": keepalive" in stream.text
    events = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
    assert [e["id"] for e in events] == [own_row.id]
    assert "bearer-secret-9999" not in stream.text

    detail = client.get(f"/api/v1/audit-log/{own_row.id}", headers=HEADERS)
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == own_row.id
    assert "bearer-secret-9999" not in detail.text

    cross = client.get(f"/api/v1/audit-log/{other_row.id}", headers=HEADERS)
    assert cross.status_code == 404

    missing = client.get(f"/api/v1/audit-log/{uuid.uuid4()}", headers=HEADERS)
    assert missing.status_code == 404


def test_audit_purge_requires_owner_or_admin_and_deletes_old_rows(client, db, user):
    old_row = write_audit(
        db,
        actor="system",
        action="old.event",
        entity_type="sys",
        entity_id="old-1",
        user_id=user.id,
    )
    new_row = write_audit(
        db,
        actor="system",
        action="new.event",
        entity_type="sys",
        entity_id="new-1",
        user_id=user.id,
    )
    old_row.created_at = datetime.now(UTC) - timedelta(days=45)
    new_row.created_at = datetime.now(UTC) - timedelta(days=2)
    user.role = "user"
    db.commit()

    denied = client.post("/api/v1/audit-log/purge", json={"olderThanDays": 30}, headers=HEADERS)
    assert denied.status_code == 403

    user.role = "owner"
    db.commit()

    bad = client.post("/api/v1/audit-log/purge", json={"olderThanDays": 0}, headers=HEADERS)
    assert bad.status_code == 422

    purged = client.post("/api/v1/audit-log/purge", json={"olderThanDays": 30}, headers=HEADERS)
    assert purged.status_code == 200, purged.text
    assert purged.json() == {"deleted": 1}

    remaining = db.query(AuditLog).all()
    assert [r.id for r in remaining] == [new_row.id]


# -- CRM contact activity & proposals --------------------------------------


def test_contact_activity_tracks_create_and_status_change_and_isolates_user(client, db, user):
    other = _make_other_user(db)

    created = client.post(
        "/api/v1/contacts",
        json={"name": "Grace Hopper", "company": "USN", "outreachStatus": "not-contacted"},
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    contact_id = created.json()["id"]

    # Non-status edit does not append a status-change activity.
    note_patch = client.patch(
        f"/api/v1/contacts/{contact_id}",
        json={"notes": "Met at conference"},
        headers=HEADERS,
    )
    assert note_patch.status_code == 200, note_patch.text

    # Status change appends an "updated" activity.
    status_patch = client.patch(
        f"/api/v1/contacts/{contact_id}",
        json={"outreachStatus": "sent"},
        headers=HEADERS,
    )
    assert status_patch.status_code == 200, status_patch.text

    act_resp = client.get(f"/api/v1/contacts/{contact_id}/activity", headers=HEADERS)
    assert act_resp.status_code == 200, act_resp.text
    activities = act_resp.json()["activities"]
    kinds = {a["kind"] for a in activities}
    assert kinds == {"created", "updated"}
    updated_ev = next(a for a in activities if a["kind"] == "updated")
    assert updated_ev["details"] == {"from": "not-contacted", "to": "sent"}

    other_contact = NetworkingContact(
        id=str(uuid.uuid4()),
        user_id=other.id,
        name="Private Contact",
        outreach_status="not-contacted",
    )
    db.add(other_contact)
    db.commit()
    cross = client.get(f"/api/v1/contacts/{other_contact.id}/activity", headers=HEADERS)
    assert cross.status_code == 404


def test_contact_proposals_route_order_confirm_dismiss_and_isolation(client, db, user):
    other = _make_other_user(db)
    p1 = ContactProposal(
        id=str(uuid.uuid4()),
        user_id=user.id,
        name="Ada Lovelace",
        email="ada@example.com",
        company="Analytical Ltd",
        role="Recruiter",
        status="pending",
    )
    p2 = ContactProposal(
        id=str(uuid.uuid4()),
        user_id=user.id,
        name="Alan Turing",
        email="alan@example.com",
        company="Bletchley",
        role="Hiring Manager",
        status="pending",
    )
    p_other = ContactProposal(
        id=str(uuid.uuid4()),
        user_id=other.id,
        name="Other Person",
        status="pending",
    )
    db.add_all([p1, p2, p_other])
    db.commit()

    # /proposals must not be captured by /{contact_id} UUID parser.
    listed = client.get("/api/v1/contacts/proposals", params={"status": "pending"}, headers=HEADERS)
    assert listed.status_code == 200, listed.text
    ids = {p["id"] for p in listed.json()["proposals"]}
    assert ids == {p1.id, p2.id}

    confirmed = client.post(f"/api/v1/contacts/proposals/{p1.id}/confirm", headers=HEADERS)
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["proposal"]["status"] == "confirmed"
    new_contact_id = body["contact"]["id"]
    assert body["contact"]["name"] == "Ada Lovelace"

    db.expire_all()
    p1_row = db.query(ContactProposal).filter(ContactProposal.id == p1.id).first()
    assert p1_row.status == "confirmed" and p1_row.resolved_at is not None

    acts = client.get(f"/api/v1/contacts/{new_contact_id}/activity", headers=HEADERS)
    assert acts.status_code == 200, acts.text
    assert any(a["kind"] == "proposal_confirmed" for a in acts.json()["activities"])

    # Double confirm rejected.
    dup = client.post(f"/api/v1/contacts/proposals/{p1.id}/confirm", headers=HEADERS)
    assert dup.status_code == 409

    dismissed = client.post(f"/api/v1/contacts/proposals/{p2.id}/dismiss", headers=HEADERS)
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json()["proposal"]["status"] == "dismissed"

    db.expire_all()
    p2_row = db.query(ContactProposal).filter(ContactProposal.id == p2.id).first()
    assert p2_row.status == "dismissed" and p2_row.resolved_at is not None

    dup_dismiss = client.post(f"/api/v1/contacts/proposals/{p2.id}/dismiss", headers=HEADERS)
    assert dup_dismiss.status_code == 409

    cross_confirm = client.post(f"/api/v1/contacts/proposals/{p_other.id}/confirm", headers=HEADERS)
    assert cross_confirm.status_code == 404
    cross_dismiss = client.post(f"/api/v1/contacts/proposals/{p_other.id}/dismiss", headers=HEADERS)
    assert cross_dismiss.status_code == 404
