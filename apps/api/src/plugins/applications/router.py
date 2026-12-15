"""Applications router: list/get/update-status, apply, follow-ups, offers."""
from __future__ import annotations

import base64
import json
import re
import threading
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ...core.apply import apply_to_job, submit_application, validate_status_transition
from ...core.audit import write_audit
from ...core.database import get_db
from ...core.event_bus import publish
from ...core.fx import FxUnavailable, convert, get_rates
from ...core.plugins import get_registry, require_permission, require_plugin_enabled
from ...core.rules_engine import parse_min_salary
from ...core.security import get_current_user, get_user_settings
from ...core.storage import get_artifact_storage, user_artifact_prefix
from ...core.user_prefs import effective_currency
from ...models.models import (
    AgentInputRequest,
    Application,
    ApplicationBatchItem,
    ApplicationEvent,
    AutomationRule,
    CalendarEvent,
    Email,
    FollowUp,
    FollowUpTemplate,
    Interview,
    InterviewPrep,
    Job,
    NetworkingContact,
    Offer,
    Profile,
    RejectionLearningEvent,
    VoiceSession,
)
from ...schemas import (
    ApplicationBatchOut,
    ApplicationOut,
    ApplicationPage,
    ApplicationUpdateIn,
    AutomationRuleCreate,
    AutomationRuleOut,
    AutomationRuleType,
    AutomationRuleUpdate,
    BatchCreateIn,
    BatchPreflightIn,
    BatchPreflightOut,
    ContactIn,
    ContactOut,
    ContactPatch,
    FollowUpOut,
    FollowUpTemplateCreate,
    FollowUpTemplateOut,
    FollowUpTemplateRenderIn,
    FollowUpTemplateRenderOut,
    FollowUpTemplateUpdate,
    OfferComparisonOut,
    OfferOut,
    Pagination,
    RejectionLearningOut,
    SalaryOut,
)
from ...serializers import application_to_out as _app_out
from .services import contacts as contacts_svc
from .services import rejection_learning as rejection_svc
from .services.batch_service import (
    act_on_batch_item,
    control_batch,
    create_batch,
    get_batch,
    list_batches,
    preflight,
    run_batch,
    serialize_batch,
    serialize_batch_item,
)
from .services.follow_up import (
    get_follow_up_schedule,
    is_due_for_follow_up,
    llm_drafter,
    llm_follow_up_draft,
    mark_follow_up_done,
    overdue_follow_ups,
    schedule_cadence,
    serialize_schedule,
    snooze_follow_up,
)

router = APIRouter(tags=["Applications"], dependencies=[Depends(require_plugin_enabled("applications"))])


# NB: _app_out lives in serializers.application_to_out (core, shared);
# it is imported here under its old name so existing call sites below
# are unchanged. Do not re-define it here — a second copy would drift.


class ApplyIn(BaseModel):
    mode: str
    resumeId: str | None = None
    coverLetterId: str | None = None
    onlyDisclosed: bool | None = None
    salaryFloor: float | None = None
    minMatch: int | None = None


@router.post("/api/v1/jobs/{job_id}/apply", response_model=ApplicationOut, status_code=201)
def apply(job_id: uuid.UUID, body: ApplyIn, idempotency_key: str = Header(..., alias="Idempotency-Key"),
          db: Session = Depends(get_db), user=Depends(get_current_user),
          _perm=Depends(require_permission("applications", "applications.write"))):
    if body.mode not in ("review", "hybrid", "auto"):
        raise HTTPException(status_code=422, detail="Invalid mode")
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    app = apply_to_job(db, user=user, job=job, mode=body.mode, resume_id=body.resumeId,
                       cover_letter_id=body.coverLetterId, idempotency_key=idempotency_key,
                       only_disclosed=body.onlyDisclosed, salary_floor=body.salaryFloor,
                       min_match=body.minMatch)
    return _app_out(app, db)


# Batch routes are declared before /api/v1/applications/{application_id}:
# Starlette matches in declaration order and its str path converter accepts
# "batches", so a later declaration would answer GET /batches with a 422
# UUID-parse error instead of the batch list.


@router.post("/api/v1/applications/batches/preflight", response_model=BatchPreflightOut)
def batch_preflight(body: BatchPreflightIn, db: Session = Depends(get_db),
                    user=Depends(get_current_user),
                    _perm=Depends(require_permission("applications", "applications.read"))):
    return preflight(db, user=user, mode=body.mode, job_ids=body.jobIds)


def _dispatch_batch(batch, user) -> None:
    """run_batch is synchronous and opens its own session, so it always
    runs on a daemon thread — never inline on the request loop."""
    threading.Thread(target=run_batch, args=(batch.id, user.id), daemon=True,
                     name=f"cios-batch-{batch.id}").start()


class _BatchCreateBody(BatchCreateIn):
    idempotencyKey: str | None = None


@router.post("/api/v1/applications/batches", response_model=ApplicationBatchOut, status_code=201)
def create_application_batch(body: _BatchCreateBody, db: Session = Depends(get_db),
                             user=Depends(get_current_user),
                             _perm=Depends(require_permission("applications", "applications.write"))):
    batch = create_batch(db, user=user, mode=body.mode, job_ids=body.jobIds,
                         consent_confirmed=body.consentConfirmed, max_items=body.maxItems,
                         idempotency_key=body.idempotencyKey)
    if batch.status == "queued":
        _dispatch_batch(batch, user)
    return serialize_batch(batch)


@router.get("/api/v1/applications/batches", response_model=list[ApplicationBatchOut])
def list_application_batches(db: Session = Depends(get_db), user=Depends(get_current_user),
                             _perm=Depends(require_permission("applications", "applications.read"))):
    return [serialize_batch(b) for b in list_batches(db, user=user)]


@router.get("/api/v1/applications/batches/{batch_id}", response_model=ApplicationBatchOut)
def get_application_batch(batch_id: uuid.UUID, db: Session = Depends(get_db),
                          user=Depends(get_current_user),
                          _perm=Depends(require_permission("applications", "applications.read"))):
    return serialize_batch(get_batch(db, user=user, batch_id=str(batch_id)), include_items=True)


@router.post("/api/v1/applications/batches/{batch_id}/pause", response_model=ApplicationBatchOut)
def pause_application_batch(batch_id: uuid.UUID, db: Session = Depends(get_db),
                            user=Depends(get_current_user),
                            _perm=Depends(require_permission("applications", "applications.write"))):
    return serialize_batch(control_batch(db, user=user, batch_id=str(batch_id), action="pause"))


@router.post("/api/v1/applications/batches/{batch_id}/resume", response_model=ApplicationBatchOut)
def resume_application_batch(batch_id: uuid.UUID, db: Session = Depends(get_db),
                             user=Depends(get_current_user),
                             _perm=Depends(require_permission("applications", "applications.write"))):
    batch = control_batch(db, user=user, batch_id=str(batch_id), action="resume")
    _dispatch_batch(batch, user)
    return serialize_batch(batch)


@router.post("/api/v1/applications/batches/{batch_id}/cancel", response_model=ApplicationBatchOut)
def cancel_application_batch(batch_id: uuid.UUID, db: Session = Depends(get_db),
                             user=Depends(get_current_user),
                             _perm=Depends(require_permission("applications", "applications.write"))):
    return serialize_batch(control_batch(db, user=user, batch_id=str(batch_id), action="cancel"))


@router.post("/api/v1/applications/batches/{batch_id}/items/{item_id}/{action}")
def act_application_batch_item(
    batch_id: uuid.UUID,
    item_id: uuid.UUID,
    action: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    item = act_on_batch_item(
        db,
        user=user,
        batch_id=str(batch_id),
        item_id=str(item_id),
        action=action,
    )
    return serialize_batch_item(item)


# Contacts and rejection learning are declared here, before
# /api/v1/applications/{application_id}: same declaration-order rule as the
# batch routes above — "rejection-learning" would otherwise be parsed as a
# UUID and 422.


@router.get("/api/v1/contacts", response_model=list[ContactOut])
def list_contacts(applicationId: str | None = Query(default=None),
                  db: Session = Depends(get_db), user=Depends(get_current_user),
                  _perm=Depends(require_permission("applications", "applications.read"))):
    return contacts_svc.list_contacts(db, user=user, application_id=applicationId)


@router.post("/api/v1/contacts", response_model=ContactOut, status_code=201)
def create_contact(body: ContactIn, db: Session = Depends(get_db),
                   user=Depends(get_current_user),
                   _perm=Depends(require_permission("applications", "applications.write"))):
    return contacts_svc.create_contact(db, user=user, payload=body)


# Proposals declared BEFORE /{contact_id} so "proposals" is never parsed as a UUID.
@router.get("/api/v1/contacts/proposals")
def list_contact_proposals(
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    return {"proposals": contacts_svc.list_proposals(db, user=user, status=status)}


@router.post("/api/v1/contacts/proposals/{proposal_id}/confirm")
def confirm_contact_proposal(
    proposal_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    return contacts_svc.confirm_proposal(db, user=user, proposal_id=str(proposal_id))


@router.post("/api/v1/contacts/proposals/{proposal_id}/dismiss")
def dismiss_contact_proposal(
    proposal_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    return contacts_svc.dismiss_proposal(db, user=user, proposal_id=str(proposal_id))


@router.get("/api/v1/contacts/{contact_id}/activity")
def get_contact_activity(
    contact_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    return {"activities": contacts_svc.list_contact_activity(db, user=user, contact_id=str(contact_id))}


@router.patch("/api/v1/contacts/{contact_id}", response_model=ContactOut)
def update_contact(contact_id: uuid.UUID, body: ContactPatch, db: Session = Depends(get_db),
                   user=Depends(get_current_user),
                   _perm=Depends(require_permission("applications", "applications.write"))):
    return contacts_svc.update_contact(db, user=user, contact_id=str(contact_id), payload=body)


@router.delete("/api/v1/contacts/{contact_id}", status_code=204)
def delete_contact(contact_id: uuid.UUID, db: Session = Depends(get_db),
                   user=Depends(get_current_user),
                   _perm=Depends(require_permission("applications", "applications.write"))):
    contacts_svc.delete_contact(db, user=user, contact_id=str(contact_id))
    return Response(status_code=204)


@router.get("/api/v1/applications/rejection-learning", response_model=list[RejectionLearningOut])
def list_rejection_learning(db: Session = Depends(get_db), user=Depends(get_current_user),
                            _perm=Depends(require_permission("applications", "applications.read"))):
    return rejection_svc.list_events(db, user=user)


@router.post("/api/v1/applications/rejection-learning/{event_id}/accept",
             response_model=RejectionLearningOut)
def accept_rejection_learning(event_id: uuid.UUID, db: Session = Depends(get_db),
                              user=Depends(get_current_user),
                              _perm=Depends(require_permission("applications", "applications.write"))):
    return rejection_svc.accept_event(db, user=user, event_id=str(event_id))


@router.post("/api/v1/applications/rejection-learning/{event_id}/dismiss",
             response_model=RejectionLearningOut)
def dismiss_rejection_learning(event_id: uuid.UUID, db: Session = Depends(get_db),
                               user=Depends(get_current_user),
                               _perm=Depends(require_permission("applications", "applications.write"))):
    return rejection_svc.dismiss_event(db, user=user, event_id=str(event_id))


@router.get("/api/v1/applications/follow-ups/overdue", response_model=list[ApplicationOut])
def list_overdue_follow_ups(db: Session = Depends(get_db), user=Depends(get_current_user),
                            _perm=Depends(require_permission("applications", "applications.read"))):
    """>7-day no-reply applications with no follow-up sent yet.

    Declared before /api/v1/applications/{application_id} for the same
    declaration-order reason as the batch and rejection-learning routes.
    """
    raw_days = get_registry().get_plugin_config(db, user.id, "applications").get("followUpAfterDays", 7)
    days = int(raw_days) if isinstance(raw_days, (int, float, str)) else 7
    apps = (
        db.query(Application)
        .filter(
            Application.user_id == user.id,
            Application.deleted_at.is_(None),
            Application.applied_at.is_not(None),
        )
        .all()
    )
    chased = [r[0] for r in db.query(FollowUp.application_id).filter(
        FollowUp.user_id == user.id, FollowUp.status == "sent").all()]
    return [_app_out(a, db) for a in overdue_follow_ups(apps, followed_up_ids=chased,
                                                        follow_up_after_days=days)]


# --- Automation Rules CRUD (Phase 10.1) -------------------------------------


def _rule_out(rule: AutomationRule) -> AutomationRuleOut:
    return AutomationRuleOut(
        id=rule.id,
        profileId=rule.profile_id,
        name=rule.name,
        ruleType=cast(AutomationRuleType, rule.rule_type),
        value=rule.value,
        enabled=bool(rule.enabled),
        createdAt=rule.created_at,
        updatedAt=rule.updated_at,
    )


def _validate_rule_value(rule_type: str, value: str) -> None:
    if rule_type == "min_salary" and parse_min_salary(value) is None:
        raise HTTPException(
            status_code=422,
            detail="min_salary value must be a non-negative finite number",
        )


@router.get("/api/v1/rules", response_model=list[AutomationRuleOut])
def list_rules(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    rows = (
        db.query(AutomationRule)
        .filter(AutomationRule.user_id == str(user.id))
        .order_by(AutomationRule.created_at.desc(), AutomationRule.id.desc())
        .all()
    )
    return [_rule_out(r) for r in rows]


@router.post("/api/v1/rules", response_model=AutomationRuleOut, status_code=201)
def create_rule(
    body: AutomationRuleCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    _validate_rule_value(body.ruleType, body.value)
    profile_id: str | None = None
    if body.profileId is not None:
        profile = (
            db.query(Profile)
            .filter(Profile.id == body.profileId, Profile.user_id == str(user.id))
            .first()
        )
        if not profile:
            raise HTTPException(status_code=404, detail="Profile not found")
        profile_id = profile.id
    rule = AutomationRule(
        id=str(uuid.uuid4()),
        user_id=str(user.id),
        profile_id=profile_id,
        name=body.name,
        rule_type=body.ruleType,
        value=body.value,
        enabled=bool(body.enabled),
    )
    db.add(rule)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="rule.created",
        entity_type="automation_rule",
        entity_id=rule.id,
        user_id=str(user.id),
        details={"rule_type": rule.rule_type, "enabled": rule.enabled},
    )
    db.commit()
    db.refresh(rule)
    return _rule_out(rule)


@router.patch("/api/v1/rules/{rule_id}", response_model=AutomationRuleOut)
def update_rule(
    rule_id: uuid.UUID,
    body: AutomationRuleUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    rule = (
        db.query(AutomationRule)
        .filter(AutomationRule.id == str(rule_id), AutomationRule.user_id == str(user.id))
        .first()
    )
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    new_type = body.ruleType if body.ruleType is not None else rule.rule_type
    new_value = body.value if body.value is not None else rule.value
    _validate_rule_value(new_type, new_value)
    if body.name is not None:
        rule.name = body.name
    if body.ruleType is not None:
        rule.rule_type = body.ruleType
    if body.value is not None:
        rule.value = body.value
    if body.enabled is not None:
        rule.enabled = bool(body.enabled)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="rule.updated",
        entity_type="automation_rule",
        entity_id=rule.id,
        user_id=str(user.id),
        details={"rule_type": rule.rule_type, "enabled": rule.enabled},
    )
    db.commit()
    db.refresh(rule)
    return _rule_out(rule)


@router.delete("/api/v1/rules/{rule_id}")
def delete_rule(
    rule_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    rid = str(rule_id)
    rule = (
        db.query(AutomationRule)
        .filter(AutomationRule.id == rid, AutomationRule.user_id == str(user.id))
        .first()
    )
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    db.delete(rule)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="rule.deleted",
        entity_type="automation_rule",
        entity_id=rid,
        user_id=str(user.id),
        details={},
    )
    db.commit()
    return {"deleted": True, "id": rid}


# --- Follow-Up Templates CRUD + Safe Render (Phase 10.3) --------------------

_TEMPLATE_VAR_RE = re.compile(r"\{\{(company|role|contactName|appliedDate)\}\}")


def _template_out(tpl: FollowUpTemplate) -> FollowUpTemplateOut:
    return FollowUpTemplateOut(
        id=tpl.id,
        name=tpl.name,
        subject=tpl.subject,
        body=tpl.body or "",
        createdAt=tpl.created_at,
        updatedAt=tpl.updated_at,
    )


def _render_template_text(text: str, variables: dict[str, str]) -> str:
    return _TEMPLATE_VAR_RE.sub(lambda match: variables[match.group(1)], text)


@router.get("/api/v1/follow-up-templates", response_model=list[FollowUpTemplateOut])
def list_follow_up_templates(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    rows = (
        db.query(FollowUpTemplate)
        .filter(FollowUpTemplate.user_id == str(user.id))
        .order_by(FollowUpTemplate.created_at.desc(), FollowUpTemplate.id.desc())
        .all()
    )
    return [_template_out(t) for t in rows]


@router.post("/api/v1/follow-up-templates", response_model=FollowUpTemplateOut, status_code=201)
def create_follow_up_template(
    body: FollowUpTemplateCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    tpl = FollowUpTemplate(
        id=str(uuid.uuid4()),
        user_id=str(user.id),
        name=body.name,
        subject=body.subject,
        body=body.body,
    )
    db.add(tpl)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="follow_up_template.created",
        entity_type="follow_up_template",
        entity_id=tpl.id,
        user_id=str(user.id),
        details={},
    )
    db.commit()
    db.refresh(tpl)
    return _template_out(tpl)


@router.patch("/api/v1/follow-up-templates/{template_id}", response_model=FollowUpTemplateOut)
def update_follow_up_template(
    template_id: uuid.UUID,
    body: FollowUpTemplateUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    tpl = (
        db.query(FollowUpTemplate)
        .filter(FollowUpTemplate.id == str(template_id), FollowUpTemplate.user_id == str(user.id))
        .first()
    )
    if not tpl:
        raise HTTPException(status_code=404, detail="Follow-up template not found")
    if body.name is not None:
        tpl.name = body.name
    if body.subject is not None:
        tpl.subject = body.subject
    if body.body is not None:
        tpl.body = body.body
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="follow_up_template.updated",
        entity_type="follow_up_template",
        entity_id=tpl.id,
        user_id=str(user.id),
        details={},
    )
    db.commit()
    db.refresh(tpl)
    return _template_out(tpl)


@router.delete("/api/v1/follow-up-templates/{template_id}")
def delete_follow_up_template(
    template_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    tid = str(template_id)
    tpl = (
        db.query(FollowUpTemplate)
        .filter(FollowUpTemplate.id == tid, FollowUpTemplate.user_id == str(user.id))
        .first()
    )
    if not tpl:
        raise HTTPException(status_code=404, detail="Follow-up template not found")
    db.delete(tpl)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="follow_up_template.deleted",
        entity_type="follow_up_template",
        entity_id=tid,
        user_id=str(user.id),
        details={},
    )
    db.commit()
    return {"deleted": True, "id": tid}


@router.post(
    "/api/v1/follow-up-templates/{template_id}/render",
    response_model=FollowUpTemplateRenderOut,
)
def render_follow_up_template(
    template_id: uuid.UUID,
    body: FollowUpTemplateRenderIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    tpl = (
        db.query(FollowUpTemplate)
        .filter(FollowUpTemplate.id == str(template_id), FollowUpTemplate.user_id == str(user.id))
        .first()
    )
    if not tpl:
        raise HTTPException(status_code=404, detail="Follow-up template not found")
    variables = {
        "company": body.company.strip() or "your team",
        "role": body.role.strip() or "this role",
        "contactName": body.contactName.strip() or "Hiring Team",
        "appliedDate": body.appliedDate.strip() or "recently",
    }
    return FollowUpTemplateRenderOut(
        subject=_render_template_text(tpl.subject or "", variables),
        body=_render_template_text(tpl.body or "", variables),
    )


# --- Soft-delete Trash (declared before /api/v1/applications/{application_id}) ---


@router.get("/api/v1/applications/trash", response_model=list[ApplicationOut])
def list_trashed_applications(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    rows = (
        db.query(Application)
        .filter(Application.user_id == str(user.id), Application.deleted_at.is_not(None))
        .order_by(Application.deleted_at.desc(), Application.id.desc())
        .all()
    )
    return [_app_out(a, db) for a in rows]


@router.post("/api/v1/applications/{application_id}/submit", response_model=ApplicationOut)
def submit(application_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
           _perm=Depends(require_permission("applications", "applications.submit"))):
    """User presses Submit himself. This is the ONLY endpoint that submits
    an application on the user's behalf — the agent never calls it, and
    agent submission (in Auto/Hybrid mode, for a rule-matching prepare)
    goes through the same single submit_application() function in
    apply.py, never through this endpoint. Idempotent: submitting an
    already-applied application returns it unchanged."""
    app = db.query(Application).filter(Application.id == str(application_id), Application.user_id == user.id).first()
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    return _app_out(submit_application(db, user=user, application=app, submitted_by="user"), db)


def _applications_cursor_encode(created_at: datetime, application_id: str) -> str:
    """Opaque keyset cursor: the last-seen (created_at, id) pair, so
    paging never skips or repeats a row. Same base64-JSON shape as the
    jobs cursor (services/job_search.py)."""
    payload = {"c": created_at.isoformat(), "i": application_id}
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def _applications_cursor_decode(cursor: str | None) -> tuple[datetime | None, str | None]:
    if not cursor:
        return None, None
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor).decode())
        created_at = datetime.fromisoformat(data["c"])
        # SQLite stores datetimes without timezone info; compare naive.
        if created_at.tzinfo is not None:
            created_at = created_at.replace(tzinfo=None)
        return created_at, str(data["i"])
    except (ValueError, KeyError, TypeError) as exc:
        # Every way a client cursor can be malformed: bad base64/UTF-8 or
        # JSON (ValueError), a non-object payload or non-int offset
        # (TypeError/ValueError), a missing key (KeyError).
        raise HTTPException(status_code=422, detail="Invalid cursor") from exc


@router.get("/api/v1/applications", response_model=ApplicationPage)
def list_applications(status: str | None = None, limit: int = Query(default=20, ge=1, le=100),
                      cursor: str | None = None, db: Session = Depends(get_db),
                      user=Depends(get_current_user),
                      _perm=Depends(require_permission("applications", "applications.read"))):
    q = db.query(Application).filter(Application.user_id == user.id, Application.deleted_at.is_(None))
    if status:
        q = q.filter(Application.status == status)
    cursor_created_at, cursor_id = _applications_cursor_decode(cursor)
    if cursor_created_at is not None:
        # Keyset page: strictly after the last-seen row in
        # (created_at desc, id desc) order, so rows sharing a
        # created_at still page exactly once.
        q = q.filter((Application.created_at < cursor_created_at)
                      | ((Application.created_at == cursor_created_at)
                         & (Application.id < cursor_id)))
    rows = q.order_by(Application.created_at.desc(), Application.id.desc()).limit(limit + 1).all()
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = (_applications_cursor_encode(page[-1].created_at, page[-1].id)
                   if has_more and page else None)
    return ApplicationPage(items=[_app_out(a, db) for a in page],
                           pagination=Pagination(nextCursor=next_cursor, hasMore=has_more))


def _sanitize_tags(raw_tags: list[str]) -> list[str]:
    clean: list[str] = []
    seen: set[str] = set()
    for raw in raw_tags:
        tag = str(raw).strip()[:40]
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        clean.append(tag)
        if len(clean) >= 20:
            break
    return clean


@router.get("/api/v1/applications/{application_id}", response_model=ApplicationOut)
def get_application(application_id: uuid.UUID, include_deleted: bool = False,
                    db: Session = Depends(get_db), user=Depends(get_current_user),
                    _perm=Depends(require_permission("applications", "applications.read"))):
    q = db.query(Application).filter(Application.id == str(application_id), Application.user_id == user.id)
    if not include_deleted:
        q = q.filter(Application.deleted_at.is_(None))
    app = q.first()
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    return _app_out(app, db)


@router.patch("/api/v1/applications/{application_id}", response_model=ApplicationOut)
def update_application(
    application_id: uuid.UUID,
    body: ApplicationUpdateIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    app = (
        db.query(Application)
        .filter(
            Application.id == str(application_id),
            Application.user_id == str(user.id),
            Application.deleted_at.is_(None),
        )
        .first()
    )
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    if body.notes is not None:
        app.notes_json = [
            {"id": n.id, "text": n.text[:2000], "createdAt": n.createdAt}
            for n in body.notes
        ]
    if body.tags is not None:
        app.tags_json = _sanitize_tags(body.tags)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="application.updated",
        entity_type="application",
        entity_id=app.id,
        user_id=str(user.id),
        details={
            "notes_count": len(app.notes_json or []),
            "tags_count": len(app.tags_json or []),
        },
    )
    db.commit()
    db.refresh(app)
    return _app_out(app, db)


@router.post("/api/v1/applications/{application_id}/restore", response_model=ApplicationOut)
def restore_application(
    application_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    app = (
        db.query(Application)
        .filter(Application.id == str(application_id), Application.user_id == str(user.id))
        .first()
    )
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    app.deleted_at = None
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="application.restored",
        entity_type="application",
        entity_id=app.id,
        user_id=str(user.id),
        details={},
    )
    db.commit()
    db.refresh(app)
    return _app_out(app, db)


@router.delete("/api/v1/applications/{application_id}")
def delete_application(
    application_id: uuid.UUID,
    permanent: bool = Query(default=False),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    uid = str(user.id)
    app_id = str(application_id)
    app = db.query(Application).filter(Application.id == app_id, Application.user_id == uid).first()
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")

    if not permanent:
        app.deleted_at = datetime.now(UTC)
        write_audit(
            db,
            actor=f"user:{uid}",
            action="application.soft_deleted",
            entity_type="application",
            entity_id=app_id,
            user_id=uid,
            details={"permanent": False},
        )
        db.commit()
        return {"deleted": True, "permanent": False, "id": app_id}

    shot_key = app.confirmation_screenshot_key
    db.query(Email).filter(Email.application_id == app_id, Email.user_id == uid).update(
        {"application_id": None}, synchronize_session=False
    )
    db.query(NetworkingContact).filter(
        NetworkingContact.application_id == app_id, NetworkingContact.user_id == uid
    ).update({"application_id": None}, synchronize_session=False)
    db.query(RejectionLearningEvent).filter(
        RejectionLearningEvent.application_id == app_id, RejectionLearningEvent.user_id == uid
    ).update({"application_id": None}, synchronize_session=False)
    db.query(ApplicationBatchItem).filter(
        ApplicationBatchItem.application_id == app_id, ApplicationBatchItem.user_id == uid
    ).update({"application_id": None}, synchronize_session=False)
    db.query(AgentInputRequest).filter(
        AgentInputRequest.application_id == app_id, AgentInputRequest.user_id == uid
    ).update({"application_id": None}, synchronize_session=False)

    interview_ids = [
        r[0] for r in db.query(Interview.id).filter(Interview.application_id == app_id, Interview.user_id == uid).all()
    ]
    if interview_ids:
        db.query(CalendarEvent).filter(
            CalendarEvent.interview_id.in_(interview_ids), CalendarEvent.user_id == uid
        ).update({"interview_id": None}, synchronize_session=False)
    for child in (ApplicationEvent, FollowUp, Offer, InterviewPrep, VoiceSession, Interview):
        db.query(child).filter(child.application_id == app_id, child.user_id == uid).delete(
            synchronize_session=False
        )
    db.delete(app)
    write_audit(
        db,
        actor=f"user:{uid}",
        action="application.deleted",
        entity_type="application",
        entity_id=app_id,
        user_id=uid,
        details={"had_screenshot": bool(shot_key), "permanent": True},
    )
    db.commit()

    storage = get_artifact_storage()
    try:
        storage.delete_prefix(f"{user_artifact_prefix(uid)}applications/{app_id}/")
        if shot_key:
            storage.delete(shot_key)
    except (OSError, ValueError, NotImplementedError):
        pass
    return Response(status_code=204)


@router.get("/api/v1/applications/{application_id}/confirmation-screenshot")
def get_confirmation_screenshot(
    application_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    app = (
        db.query(Application)
        .filter(Application.id == str(application_id), Application.user_id == user.id)
        .first()
    )
    if not app or not app.confirmation_screenshot_key:
        raise HTTPException(status_code=404, detail="Confirmation screenshot not found")
    try:
        data = get_artifact_storage().get(app.confirmation_screenshot_key)
    except (OSError, ValueError, NotImplementedError):
        data = None
    if data is None:
        raise HTTPException(status_code=404, detail="Confirmation screenshot not found")
    return Response(
        content=data,
        media_type="image/png",
        headers={"X-Content-Type-Options": "nosniff"},
    )


class StatusIn(BaseModel):
    status: str
    note: str | None = None
    confirmed: bool | None = None


@router.patch("/api/v1/applications/{application_id}/status", response_model=ApplicationOut)
def update_status(application_id: uuid.UUID, body: StatusIn, db: Session = Depends(get_db),
                  user=Depends(get_current_user),
                  _perm=Depends(require_permission("applications", "applications.write"))):
    if body.status not in (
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
    ):
        raise HTTPException(status_code=422, detail="Invalid status")
    app = (
        db.query(Application)
        .filter(
            Application.id == str(application_id),
            Application.user_id == user.id,
            Application.deleted_at.is_(None),
        )
        .first()
    )
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    if body.status == "applied":
        # Single submit gate: marking an application applied ALWAYS goes
        # through submit_application (sets applied_at, audit-logs,
        # idempotent). A status PATCH must never set applied directly.
        return _app_out(submit_application(db, user=user, application=app, submitted_by="user"), db)
    validate_status_transition(app.status, body.status)
    old = app.status
    app.status = body.status
    if body.status == "offer":
        existing_offer = db.query(Offer).filter(Offer.application_id == app.id, Offer.user_id == user.id).first()
        if existing_offer is None:
            job = db.query(Job).filter(Job.id == app.job_id).first()
            db.add(Offer(
                id=str(uuid.uuid4()),
                user_id=user.id,
                application_id=app.id,
                salary_currency=job.salary_currency if job else None,
                salary_min=job.salary_min if job else None,
                salary_max=job.salary_max if job else None,
                pay_period=job.pay_period if job else None,
                remote=bool(job.remote) if job else False,
            ))
    db.add(ApplicationEvent(id=str(uuid.uuid4()), application_id=app.id, user_id=user.id,
                            event_type="status_changed", from_status=old, to_status=body.status,
                            actor=f"user:{user.id}", details={"note": body.note} if body.note else {}))
    # Bus event (design §6.2 S3): the activity subscriber writes the
    # application.status_changed audit row from this payload. The
    # applied branch above must NOT publish this event — it goes through
    # submit_application, which publishes application.submitted (S2).
    #
    # Publish BEFORE commit, unlike routers/email.py: a subscriber raising
    # here rolls the whole PATCH back, so the status change and its
    # learning event can never disagree. email.py commits first because
    # its confirmation must outlive a failing subscriber.
    publish("application.status_changed", {"application_id": app.id, "job_id": app.job_id,
                                           "user_id": user.id, "from": old, "to": body.status,
                                           "note": body.note, "db": db})
    db.commit()
    db.refresh(app)
    return _app_out(app, db)


@router.post("/api/v1/applications/{application_id}/follow-up/draft", response_model=FollowUpOut, status_code=201)
def draft_follow_up(application_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                    _perm=Depends(require_permission("applications", "applications.write"))):
    app = (
        db.query(Application)
        .filter(
            Application.id == str(application_id),
            Application.user_id == user.id,
            Application.deleted_at.is_(None),
        )
        .first()
    )
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    # Effective follow-up window from plugin config (design §7.2):
    # manifest default 7, overridable per user via plugin config.
    raw_days = get_registry().get_plugin_config(db, user.id, "applications").get("followUpAfterDays", 7)
    days = int(raw_days) if isinstance(raw_days, (int, float, str)) else 7
    if not is_due_for_follow_up(app.status, app.applied_at or app.created_at,
                                follow_up_after_days=days):
        raise HTTPException(status_code=409, detail=f"Follow-up is only drafted after {days} days with no reply")
    job = db.query(Job).filter(Job.id == app.job_id).first()
    subject, body_text, _source = llm_follow_up_draft(
        job.title if job else "", job.company if job else "", user.name or "",
        drafter=llm_drafter(db, user))
    fu = FollowUp(id=str(uuid.uuid4()), user_id=user.id, application_id=app.id,
                  subject=subject, body=body_text, status="draft")
    db.add(fu)
    db.commit()
    db.refresh(fu)
    return FollowUpOut(id=fu.id, applicationId=fu.application_id, subject=fu.subject or "",
                       body=fu.body or "", status=fu.status, createdAt=fu.created_at, updatedAt=fu.updated_at)


class ApproveFollowUpIn(BaseModel):
    # Recipient for the follow-up email. Optional: when omitted, the
    # sender of the most recent employer email linked to this
    # application is used; when no address is known at all, approval
    # still happens but nothing is sent (sent=False + sendReason).
    to: str | None = None


def _follow_up_out(fu, *, sent: bool = False, sent_to: str | None = None,
                   send_reason: str | None = None) -> FollowUpOut:
    return FollowUpOut(id=fu.id, applicationId=fu.application_id, subject=fu.subject or "",
                       body=fu.body or "", status=fu.status, sent=sent, sentTo=sent_to,
                       sendReason=send_reason, sentAt=fu.sent_at,
                       createdAt=fu.created_at, updatedAt=fu.updated_at)


@router.post("/api/v1/follow-ups/{follow_up_id}/approve", response_model=FollowUpOut)
def approve_follow_up(follow_up_id: uuid.UUID, body: ApproveFollowUpIn | None = None,
                      db: Session = Depends(get_db), user=Depends(get_current_user),
                      _perm=Depends(require_permission("applications", "applications.write"))):
    """Approve a drafted follow-up AND send it from the user's own
    Gmail when a recipient is known and that user granted gmail.send
    access. The recipient is the ``to`` address when given, else the
    sender of the most recent employer email linked to the
    application. When no recipient is known, or Gmail send is not
    available for this user, the follow-up is approved but NOT sent —
    the response says so (sent=False + sendReason) and the status
    stays "approved" so it can be sent later. A successful send flips
    the status to "sent" with sent_at, and publishes follow_up.sent."""
    fu = db.query(FollowUp).filter(FollowUp.id == str(follow_up_id), FollowUp.user_id == user.id).first()
    if not fu:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    if fu.status != "draft":
        raise HTTPException(status_code=409, detail="Follow-up already approved")
    # Recipient: explicit address wins; otherwise the most recent
    # employer email for this application (its sender is a real
    # address from the user's own inbox, never invented).
    recipient = ((body.to or "").strip() if body else "")
    if not recipient:
        latest = (db.query(Email).filter(Email.user_id == user.id,
                                         Email.application_id == fu.application_id)
                  .order_by(Email.received_at.desc()).first())
        recipient = (latest.sender or "").strip() if latest else ""
    # Send first, then record the outcome in one commit: a failed send
    # never leaves a half-approved row, and a successful send is
    # recorded as "sent" with sent_at in the same write.
    sent = False
    send_reason: str | None = None
    if not recipient or "@" not in recipient:
        send_reason = "no_recipient"
    else:
        try:
            from ...services.gmail_sync import send_gmail_message

            send_gmail_message(db, str(user.id), recipient, fu.subject or "",
                               fu.body or "")
            sent = True
        except RuntimeError:
            # Not connected / no send consent / client cannot send.
            send_reason = "gmail_send_not_available"
        except Exception:  # noqa: BLE001 — Gmail API failure: approved, not sent
            send_reason = "send_failed"
    fu.status = "sent" if sent else "approved"
    if sent:
        fu.sent_at = datetime.now(UTC)
    # Bus event (design §6.2 S6): the activity subscriber writes the
    # follow_up.approved audit row from this payload.
    publish("follow_up.approved", {"follow_up_id": fu.id, "application_id": fu.application_id,
                                   "user_id": user.id, "db": db})
    if sent:
        publish("follow_up.sent", {"follow_up_id": fu.id, "application_id": fu.application_id,
                                   "user_id": user.id, "to": recipient, "db": db})
    db.commit()
    db.refresh(fu)
    return _follow_up_out(fu, sent=sent, sent_to=recipient if sent else None,
                          send_reason=None if sent else send_reason)


class _SnoozeFollowUpIn(BaseModel):
    days: int = 7


@router.get("/api/v1/applications/{application_id}/follow-up-schedule")
def list_application_follow_up_schedule(
    application_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    rows = get_follow_up_schedule(db, str(user.id), str(application_id))
    return [serialize_schedule(r) for r in rows]


@router.post("/api/v1/applications/{application_id}/follow-up-schedule", status_code=201)
def create_application_follow_up_schedule(
    application_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    row = schedule_cadence(db, str(user.id), str(application_id))
    return serialize_schedule(row)


@router.post("/api/v1/follow-up-schedule/{schedule_id}/done")
def complete_follow_up_schedule_item(
    schedule_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    done, next_row = mark_follow_up_done(db, str(user.id), str(schedule_id))
    return {
        "completed": serialize_schedule(done),
        "next": serialize_schedule(next_row) if next_row is not None else None,
    }


@router.post("/api/v1/follow-up-schedule/{schedule_id}/snooze")
def snooze_follow_up_schedule_item(
    schedule_id: uuid.UUID,
    body: _SnoozeFollowUpIn | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    days = body.days if body is not None else 7
    row = snooze_follow_up(db, str(user.id), str(schedule_id), days=days)
    return serialize_schedule(row)


class OfferUpsertIn(BaseModel):
    currency: str | None = None
    min: float | None = None
    max: float | None = None
    payPeriod: str | None = "year"
    leaveDays: int | None = None
    remote: bool = False
    growthNotes: str = ""


def _offer_out(o: Offer) -> OfferOut:
    disclosed = o.salary_min is not None or o.salary_max is not None
    return OfferOut(
        id=o.id,
        applicationId=o.application_id,
        salary=SalaryOut(
            currency=o.salary_currency,
            min=float(o.salary_min) if o.salary_min is not None else None,
            max=float(o.salary_max) if o.salary_max is not None else None,
            payPeriod=o.pay_period,
            disclosed=disclosed,
        ),
        leaveDays=o.leave_days,
        remote=bool(o.remote),
        growthNotes=o.growth_notes or "",
        createdAt=o.created_at,
    )


def _annualized_in_user_currency(o: Offer, target_currency: str, rates: Any) -> float:
    raw = float(o.salary_max if o.salary_max is not None else (o.salary_min or 0))
    if raw <= 0:
        return 0.0
    period = (o.pay_period or "year").strip().lower()
    if period in ("hour", "hourly"):
        raw *= 2080.0
    elif period in ("day", "daily"):
        raw *= 260.0
    elif period in ("month", "monthly"):
        raw *= 12.0
    cur = (o.salary_currency or "").strip().upper()
    if not cur or cur == target_currency.upper():
        return raw
    if rates is None:
        return 0.0
    converted = convert(raw, cur, target_currency.upper(), rates)
    return float(converted) if converted is not None else 0.0


@router.get("/api/v1/applications/{application_id}/offer", response_model=OfferOut)
def get_application_offer(
    application_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    app = (
        db.query(Application)
        .filter(
            Application.id == str(application_id),
            Application.user_id == user.id,
            Application.deleted_at.is_(None),
        )
        .first()
    )
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    offer = (
        db.query(Offer)
        .filter(Offer.application_id == app.id, Offer.user_id == user.id)
        .order_by(Offer.created_at.desc())
        .first()
    )
    if offer is None:
        if app.status != "offer":
            raise HTTPException(status_code=404, detail="Offer not found")
        job = db.query(Job).filter(Job.id == app.job_id).first()
        offer = Offer(
            id=str(uuid.uuid4()),
            user_id=user.id,
            application_id=app.id,
            salary_currency=job.salary_currency if job else None,
            salary_min=job.salary_min if job else None,
            salary_max=job.salary_max if job else None,
            pay_period=job.pay_period if job else None,
            remote=bool(job.remote) if job else False,
        )
        db.add(offer)
        db.commit()
        db.refresh(offer)
    return _offer_out(offer)


@router.put("/api/v1/applications/{application_id}/offer", response_model=OfferOut)
def upsert_application_offer(
    application_id: uuid.UUID,
    body: OfferUpsertIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.write")),
):
    app = (
        db.query(Application)
        .filter(
            Application.id == str(application_id),
            Application.user_id == user.id,
            Application.deleted_at.is_(None),
        )
        .first()
    )
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    offer = (
        db.query(Offer)
        .filter(Offer.application_id == app.id, Offer.user_id == user.id)
        .order_by(Offer.created_at.desc())
        .first()
    )
    if offer is None:
        offer = Offer(id=str(uuid.uuid4()), user_id=user.id, application_id=app.id)
        db.add(offer)
    offer.salary_currency = (body.currency or "").strip().upper() or None
    offer.salary_min = Decimal(str(body.min)) if body.min is not None else None
    offer.salary_max = Decimal(str(body.max)) if body.max is not None else None
    offer.pay_period = (body.payPeriod or "year").strip().lower() if body.payPeriod else None
    offer.leave_days = body.leaveDays
    offer.remote = bool(body.remote)
    offer.growth_notes = body.growthNotes or ""
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="offer.saved",
        entity_type="application",
        entity_id=app.id,
        user_id=user.id,
        details={"currency": offer.salary_currency, "has_salary": body.min is not None or body.max is not None},
    )
    db.commit()
    db.refresh(offer)
    return _offer_out(offer)


@router.get("/api/v1/offers/compare", response_model=OfferComparisonOut)
def compare_offers(
    offerIds: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    _perm=Depends(require_permission("applications", "applications.read")),
):
    ids = list(dict.fromkeys(x.strip() for x in offerIds.split(",") if x.strip()))
    if not 2 <= len(ids) <= 4:
        raise HTTPException(status_code=422, detail="Provide 2-4 offerIds")
    resolved: list[Offer] = []
    for item_id in ids:
        offer = db.query(Offer).filter(Offer.id == item_id, Offer.user_id == user.id).first()
        if offer is None:
            offer = (
                db.query(Offer)
                .filter(Offer.application_id == item_id, Offer.user_id == user.id)
                .order_by(Offer.created_at.desc())
                .first()
            )
        if offer is None:
            app = db.query(Application).filter(
                Application.id == item_id,
                Application.user_id == user.id,
                Application.status == "offer",
                Application.deleted_at.is_(None),
            ).first()
            if app is not None:
                job = db.query(Job).filter(Job.id == app.job_id).first()
                offer = Offer(
                    id=str(uuid.uuid4()),
                    user_id=user.id,
                    application_id=app.id,
                    salary_currency=job.salary_currency if job else None,
                    salary_min=job.salary_min if job else None,
                    salary_max=job.salary_max if job else None,
                    pay_period=job.pay_period if job else None,
                    remote=bool(job.remote) if job else False,
                )
                db.add(offer)
                db.flush()
        if offer is not None:
            resolved.append(offer)
    if len(resolved) != len(ids):
        raise HTTPException(status_code=404, detail="One or more offers not found")
    db.commit()
    user_settings = get_user_settings(db, uuid.UUID(str(user.id)))
    target_cur = effective_currency(user_settings.currency, user_settings.locale)
    need_fx = any(
        (o.salary_currency or "").strip().upper() not in ("", target_cur.upper())
        and (o.salary_min is not None or o.salary_max is not None)
        for o in resolved
    )
    rates = None
    if need_fx:
        try:
            rates = get_rates(target_cur)
        except FxUnavailable:
            rates = None
    resolved.sort(key=lambda o: _annualized_in_user_currency(o, target_cur, rates), reverse=True)
    return OfferComparisonOut(offers=[_offer_out(o) for o in resolved])
