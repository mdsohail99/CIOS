"""Unit tests for rejection learning proposal safety and >=2 threshold."""
from __future__ import annotations

import uuid

from _helpers import make_job

from src.core.profiles import get_or_create_active_profile
from src.models.models import Application, RejectionLearningEvent
from src.plugins.applications.services.rejection_learning import _rule_for, record_rejection


def test_rule_for_rejects_remote_location_and_tech_stack_company_blocklist(db, user):
    profile = get_or_create_active_profile(db, user.id)
    remote_job = make_job(db, title="Backend Engineer", company="RemoteCo", location="Remote", remote=True)
    onsite_job = make_job(db, title="Backend Engineer", company="OnsiteCo", location="Berlin", remote=False)

    assert _rule_for("location", remote_job, profile) is None
    assert _rule_for("tech_stack", onsite_job, profile) is None
    assert _rule_for("location", onsite_job, profile) == {"blocklisted_keywords": ["Berlin"]}


def test_record_rejection_requires_at_least_two_matching_rejections(db, user):
    profile = get_or_create_active_profile(db, user.id)
    profile.salary_min = 100000
    db.commit()

    j1 = make_job(db, title="Eng 1", company="A", salary_max=110000, salary_disclosed=True)
    j2 = make_job(db, title="Eng 2", company="B", salary_max=120000, salary_disclosed=True)
    a1 = Application(id=str(uuid.uuid4()), user_id=user.id, profile_id=profile.id, job_id=j1.id, status="rejected", mode="review")
    a2 = Application(id=str(uuid.uuid4()), user_id=user.id, profile_id=profile.id, job_id=j2.id, status="rejected", mode="review")
    db.add_all([a1, a2])
    db.commit()

    first = record_rejection(db, user=user, application=a1, reason="salary")
    assert first is not None
    assert first.suggestedRule is None

    second = record_rejection(db, user=user, application=a2, reason="salary")
    assert second is not None
    assert second.suggestedRule == {"salary_min": 120000.0}
    assert db.query(RejectionLearningEvent).filter(RejectionLearningEvent.user_id == user.id).count() == 2
