"""Router/API integration tests for Section 2.3 recruiter review & interview prep."""
from __future__ import annotations

import uuid

from _helpers import HEADERS, make_job, make_master_resume

from src.models.models import Application, Resume, User


def test_recruiter_review_endpoint_success_404_and_cross_user_isolation(client, db, user):
    master = make_master_resume(db, user, approved=True)
    job = make_job(
        db,
        title="Senior Python Engineer",
        company="Acme Pty Ltd",
        description="Build Python and PostgreSQL APIs with Kubernetes deployment.",
    )

    r_ok = client.post(
        f"/api/v1/resumes/{master.id}/recruiter-review",
        json={"jobId": job.id},
        headers=HEADERS,
    )
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert 0 <= body["trustScore"] <= 100
    assert body["verdict"] in {"YES", "MAYBE", "NO"}
    assert len(body["predictedQuestions"]) >= 5
    assert isinstance(body["whyMe"], list)
    assert isinstance(body["concerns"], list)

    db.refresh(master)
    assert master.recruiter_review is not None
    assert master.recruiter_review["verdict"] == body["verdict"]

    # Unknown resume or unknown job -> 404
    r_no_resume = client.post(
        f"/api/v1/resumes/{uuid.uuid4()}/recruiter-review",
        json={"jobId": job.id},
        headers=HEADERS,
    )
    assert r_no_resume.status_code == 404

    r_no_job = client.post(
        f"/api/v1/resumes/{master.id}/recruiter-review",
        json={"jobId": str(uuid.uuid4())},
        headers=HEADERS,
    )
    assert r_no_job.status_code == 404

    # Cross-user isolation: another user's resume -> 404
    other_user = User(id=str(uuid.uuid4()), email=f"other-{uuid.uuid4()}@example.com")
    db.add(other_user)
    other_resume = Resume(
        id=str(uuid.uuid4()),
        user_id=other_user.id,
        kind="master",
        version=1,
        approved=True,
        content={"name": "Other User", "skills": ["python"]},
    )
    db.add(other_resume)
    db.commit()

    r_other = client.post(
        f"/api/v1/resumes/{other_resume.id}/recruiter-review",
        headers=HEADERS,
    )
    assert r_other.status_code == 404


def test_interview_prep_endpoint_consumes_recruiter_review_and_refresh(client, db, user):
    master = make_master_resume(db, user, approved=True)
    job = make_job(
        db,
        title="Backend Platform Engineer",
        company="Nimbus Systems",
        description="Design Python microservices, React dashboards, and Terraform pipelines.",
    )
    tailored_resp = client.post(
        f"/api/v1/jobs/{job.id}/tailor-resume",
        json={"resumeId": master.id},
        headers=HEADERS,
    )
    assert tailored_resp.status_code == 201, tailored_resp.text
    tailored_id = tailored_resp.json()["id"]

    rev_resp = client.post(
        f"/api/v1/resumes/{tailored_id}/recruiter-review",
        json={"jobId": job.id},
        headers=HEADERS,
    )
    assert rev_resp.status_code == 200, rev_resp.text
    verdict = rev_resp.json()["verdict"]

    app = Application(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=master.profile_id,
        job_id=job.id,
        resume_id=tailored_id,
        status="pending-approval",
        mode="review",
    )
    db.add(app)
    db.commit()

    prep_r = client.get(
        "/api/v1/interviews/prep",
        params={"applicationId": app.id},
        headers=HEADERS,
    )
    assert prep_r.status_code == 200, prep_r.text
    prep = prep_r.json()
    assert prep["applicationId"] == app.id
    assert prep["resumeId"] == tailored_id
    assert len(prep["questions"]) >= 5
    assert isinstance(prep["concerns"], list) and len(prep["concerns"]) >= 1
    assert prep["recruiterReviewSummary"] is not None
    assert prep["recruiterReviewSummary"]["verdict"] == verdict

    refresh_r = client.get(
        "/api/v1/interviews/prep",
        params={"applicationId": app.id, "refresh": "true"},
        headers=HEADERS,
    )
    assert refresh_r.status_code == 200, refresh_r.text
    assert len(refresh_r.json()["questions"]) >= 5

    missing_r = client.get(
        "/api/v1/interviews/prep",
        params={"applicationId": str(uuid.uuid4())},
        headers=HEADERS,
    )
    assert missing_r.status_code == 404
