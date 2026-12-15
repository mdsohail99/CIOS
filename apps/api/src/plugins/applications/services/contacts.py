"""Networking contacts: CRUD over ``networking_contacts``.

Scoped strictly by ``user_id``. ``profile_id`` is not a filter here — the same
rule as the batch control plane: a contact must never disappear because the
active profile changed. ``application_id`` is an optional link, validated
against the caller's own applications.
"""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ....models.models import Application, ContactActivity, ContactProposal, NetworkingContact
from ....schemas import OUTREACH_STATUSES, ContactIn, ContactOut, ContactPatch


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo is not None else value.replace(tzinfo=UTC)).isoformat()


def _append_activity(
    db: Session,
    *,
    user_id: str,
    contact_id: str,
    kind: str,
    summary: str,
    details: dict[str, Any] | None = None,
) -> ContactActivity:
    entry = ContactActivity(
        id=str(uuid.uuid4()),
        user_id=user_id,
        contact_id=contact_id,
        kind=kind,
        summary=summary,
        details_json=json.dumps(details or {}, sort_keys=True, default=str),
    )
    db.add(entry)
    return entry


def _proposal_out(row: ContactProposal) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "email": row.email,
        "company": row.company,
        "role": row.role,
        "status": row.status,
        "applicationId": row.application_id,
        "emailId": row.email_id,
        "createdAt": _iso(row.created_at),
    }


def _out(row: NetworkingContact) -> ContactOut:
    return ContactOut(
        id=row.id,
        applicationId=row.application_id,
        name=row.name,
        role=row.role,
        company=row.company,
        linkedinUrl=row.linkedin_url,
        email=row.email,
        tags=list(row.tags or []),
        notes=row.notes,
        outreachStatus=row.outreach_status,
        createdAt=row.created_at,
        updatedAt=row.updated_at,
    )


def _validate_status(status: str | None) -> None:
    if status is not None and status not in OUTREACH_STATUSES:
        raise HTTPException(status_code=422, detail="Invalid outreach status")


def _validate_application(db: Session, user, application_id: str | None) -> None:
    """An application link must point at one of the caller's own applications."""
    if application_id is None:
        return
    owned = (
        db.query(Application.id)
        .filter(Application.id == application_id, Application.user_id == user.id)
        .first()
    )
    if owned is None:
        raise HTTPException(status_code=404, detail="Application not found")


def _get_owned(db: Session, user, contact_id: str) -> NetworkingContact:
    row = (
        db.query(NetworkingContact)
        .filter(NetworkingContact.id == contact_id, NetworkingContact.user_id == user.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Contact not found")
    return row


def list_contacts(db: Session, *, user, application_id: str | None = None) -> list[ContactOut]:
    q = db.query(NetworkingContact).filter(NetworkingContact.user_id == user.id)
    if application_id:
        q = q.filter(NetworkingContact.application_id == application_id)
    rows = q.order_by(NetworkingContact.created_at.desc(), NetworkingContact.id.desc()).all()
    return [_out(r) for r in rows]


def create_contact(db: Session, *, user, payload: ContactIn) -> ContactOut:
    _validate_status(payload.outreachStatus)
    _validate_application(db, user, payload.applicationId)
    row = NetworkingContact(
        user_id=user.id,
        application_id=payload.applicationId,
        name=payload.name.strip(),
        role=payload.role,
        company=payload.company,
        linkedin_url=payload.linkedinUrl,
        email=payload.email,
        tags=list(payload.tags or []),
        notes=payload.notes,
        outreach_status=payload.outreachStatus,
    )
    db.add(row)
    db.flush()
    _append_activity(
        db,
        user_id=user.id,
        contact_id=row.id,
        kind="created",
        summary=f"Created contact {row.name}",
        details={"outreachStatus": row.outreach_status},
    )
    db.commit()
    db.refresh(row)
    return _out(row)


def update_contact(db: Session, *, user, contact_id: str, payload: ContactPatch) -> ContactOut:
    row = _get_owned(db, user, contact_id)
    old_status = row.outreach_status
    _validate_status(payload.outreachStatus)
    if payload.applicationId is not None:
        _validate_application(db, user, payload.applicationId)
    # ``exclude_unset`` so a PATCH that omits a field never blanks it.
    fields = payload.model_dump(exclude_unset=True)
    mapping = {
        "name": "name",
        "role": "role",
        "company": "company",
        "linkedinUrl": "linkedin_url",
        "email": "email",
        "tags": "tags",
        "notes": "notes",
        "outreachStatus": "outreach_status",
        "applicationId": "application_id",
    }
    for key, column in mapping.items():
        if key in fields:
            value = fields[key]
            if key == "name" and isinstance(value, str):
                value = value.strip()
            setattr(row, column, value)
    if row.outreach_status != old_status:
        _append_activity(
            db,
            user_id=user.id,
            contact_id=row.id,
            kind="updated",
            summary=f"Status changed from {old_status} to {row.outreach_status}",
            details={"from": old_status, "to": row.outreach_status},
        )
    db.commit()
    db.refresh(row)
    return _out(row)


def delete_contact(db: Session, *, user, contact_id: str) -> None:
    row = _get_owned(db, user, contact_id)
    db.delete(row)
    db.commit()


def list_contact_activity(db: Session, *, user, contact_id: str) -> list[dict[str, Any]]:
    row = _get_owned(db, user, contact_id)
    entries = (
        db.query(ContactActivity)
        .filter(ContactActivity.user_id == user.id, ContactActivity.contact_id == row.id)
        .order_by(ContactActivity.created_at.desc(), ContactActivity.id.desc())
        .all()
    )
    out: list[dict[str, Any]] = []
    for e in entries:
        try:
            details = json.loads(e.details_json or "{}")
            if not isinstance(details, dict):
                details = {}
        except (TypeError, ValueError):
            details = {}
        out.append({
            "id": e.id,
            "kind": e.kind,
            "summary": e.summary,
            "details": details,
            "createdAt": _iso(e.created_at),
        })
    return out


def list_proposals(db: Session, *, user, status: str | None = None) -> list[dict[str, Any]]:
    q = db.query(ContactProposal).filter(ContactProposal.user_id == user.id)
    if status:
        q = q.filter(ContactProposal.status == status)
    rows = q.order_by(ContactProposal.created_at.desc(), ContactProposal.id.desc()).all()
    return [_proposal_out(r) for r in rows]


def _get_owned_proposal(db: Session, user, proposal_id: str) -> ContactProposal:
    proposal = (
        db.query(ContactProposal)
        .filter(ContactProposal.id == proposal_id, ContactProposal.user_id == user.id)
        .first()
    )
    if proposal is None:
        raise HTTPException(status_code=404, detail="Contact proposal not found")
    return proposal


def confirm_proposal(db: Session, *, user, proposal_id: str) -> dict[str, Any]:
    proposal = _get_owned_proposal(db, user, proposal_id)
    if proposal.status != "pending":
        raise HTTPException(status_code=409, detail=f"Proposal already {proposal.status}")
    app_id = proposal.application_id
    if app_id is not None:
        owned_app = (
            db.query(Application.id)
            .filter(Application.id == app_id, Application.user_id == user.id)
            .first()
        )
        if owned_app is None:
            app_id = None
    contact = NetworkingContact(
        id=str(uuid.uuid4()),
        user_id=user.id,
        application_id=app_id,
        name=proposal.name.strip(),
        role=proposal.role,
        company=proposal.company,
        email=proposal.email,
        tags=[],
        outreach_status="not-contacted",
    )
    db.add(contact)
    db.flush()
    _append_activity(
        db,
        user_id=user.id,
        contact_id=contact.id,
        kind="proposal_confirmed",
        summary=f"Confirmed contact proposal for {contact.name}",
        details={
            "proposalId": proposal.id,
            "emailId": proposal.email_id,
            "applicationId": app_id,
        },
    )
    proposal.status = "confirmed"
    proposal.resolved_at = datetime.now(UTC)
    db.commit()
    db.refresh(proposal)
    db.refresh(contact)
    return {
        "proposal": _proposal_out(proposal),
        "contact": _out(contact).model_dump(mode="json"),
    }


def dismiss_proposal(db: Session, *, user, proposal_id: str) -> dict[str, Any]:
    proposal = _get_owned_proposal(db, user, proposal_id)
    if proposal.status != "pending":
        raise HTTPException(status_code=409, detail=f"Proposal already {proposal.status}")
    proposal.status = "dismissed"
    proposal.resolved_at = datetime.now(UTC)
    db.commit()
    db.refresh(proposal)
    return {"proposal": _proposal_out(proposal)}
