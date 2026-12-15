"""Router/API integration tests for Section 2.2 tailoring endpoints."""
from __future__ import annotations

import json
import uuid

from _helpers import HEADERS, make_job, make_master_resume


def test_tailor_resume_endpoint_with_language_mode_and_validation(client, db, user):
    make_master_resume(db, user, approved=True)
    job = make_job(
        db,
        title="Softwareentwickler Python",
        description="Wir suchen einen erfahrenen Entwickler mit Python, React und SQL Kenntnissen.",
    )
    job.language = "de"
    db.commit()

    bad = client.post(
        f"/api/v1/jobs/{job.id}/tailor-resume",
        json={"languageMode": "invalid-lang"},
        headers=HEADERS,
    )
    assert bad.status_code == 422, bad.text

    r = client.post(
        f"/api/v1/jobs/{job.id}/tailor-resume",
        json={"languageMode": "job"},
        headers=HEADERS,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "tailored"
    assert body["jobId"] == job.id
    assert body["language"] == "de"
    assert isinstance(body["diffVsMaster"], list)
    assert body["judgeStatus"] is not None
    assert isinstance(body["atsBefore"], int)
    assert isinstance(body["atsAfter"], int)
    assert isinstance(body["qualityReport"], dict)
    assert isinstance(body["groundingReport"], dict)


def test_tailor_cover_letter_and_list_cover_letters_isolated(client, db, user):
    from src.models.models import CoverLetter, Profile, User

    make_master_resume(db, user, approved=True)
    other_user = User(id=str(uuid.uuid4()), email=f"other-{uuid.uuid4()}@example.com")
    db.add(other_user)
    other_profile = Profile(id=str(uuid.uuid4()), user_id=other_user.id, name="Other")
    db.add(other_profile)
    db.add(
        CoverLetter(
            id=str(uuid.uuid4()),
            user_id=other_user.id,
            profile_id=other_profile.id,
            kind="tailored",
            version=1,
            approved=False,
            content={"body": "Secret other cover letter"},
        )
    )
    db.commit()

    job = make_job(db, title="Senior Python Engineer")
    r = client.post(
        f"/api/v1/jobs/{job.id}/tailor-cover-letter",
        json={"languageMode": "en"},
        headers=HEADERS,
    )
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["kind"] == "tailored"
    assert created["jobId"] == job.id
    assert created["language"] == "en"
    assert created["judgeStatus"] is not None
    assert isinstance(created["qualityReport"], dict)
    assert isinstance(created["groundingReport"], dict)

    listed = client.get(
        "/api/v1/cover-letters",
        params={"kind": "tailored", "jobId": job.id},
        headers=HEADERS,
    )
    assert listed.status_code == 200, listed.text
    items = listed.json()
    assert [c["id"] for c in items] == [created["id"]]
    assert all(c["userId"] == user.id for c in items)


def test_tailor_stream_sse_and_prevalidation(client, db, user):
    make_master_resume(db, user, approved=True)
    job = make_job(db, title="Backend Engineer")

    bad = client.get(
        f"/api/v1/jobs/{job.id}/tailor-stream",
        params={"languageMode": "klingon"},
        headers=HEADERS,
    )
    assert bad.status_code == 422, bad.text

    missing = client.get(
        f"/api/v1/jobs/{uuid.uuid4()}/tailor-stream",
        headers=HEADERS,
    )
    assert missing.status_code == 404, missing.text

    r = client.get(
        f"/api/v1/jobs/{job.id}/tailor-stream",
        params={"languageMode": "en", "includeCoverLetter": "true"},
        headers=HEADERS,
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    events = [
        json.loads(line[6:])
        for line in r.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events, r.text
    assert any(ev.get("stage") == "plan" for ev in events)
    complete = [ev for ev in events if ev.get("stage") == "complete"]
    assert len(complete) == 1
    assert complete[0].get("resumeId")
    assert complete[0].get("coverLetterId")


def test_tailoring_runs_persist_immutable_artifact_sha256_and_isolate_user(client, db, user):
    import hashlib

    from sqlalchemy import delete

    from src.models.models import TailoringArtifact, TailoringRun, User

    db.execute(delete(TailoringArtifact))
    db.execute(delete(TailoringRun))
    db.commit()

    make_master_resume(db, user, approved=True)
    job = make_job(db, title="Platform Engineer", description="Python, Docker, SQL.")

    r1 = client.post(f"/api/v1/jobs/{job.id}/tailor-resume", json={"languageMode": "en"}, headers=HEADERS)
    assert r1.status_code == 201, r1.text
    r2 = client.post(f"/api/v1/jobs/{job.id}/tailor-resume", json={"languageMode": "en"}, headers=HEADERS)
    assert r2.status_code == 201, r2.text
    rc = client.post(f"/api/v1/jobs/{job.id}/tailor-cover-letter", json={"languageMode": "en"}, headers=HEADERS)
    assert rc.status_code == 201, rc.text

    other = User(id=str(uuid.uuid4()), email=f"other-tr-{uuid.uuid4()}@example.com")
    db.add(other)
    db.add(
        TailoringRun(
            id=str(uuid.uuid4()),
            user_id=other.id,
            job_id=job.id,
            kind="resume",
            status="ready",
        )
    )
    db.commit()

    resp = client.get(f"/api/v1/jobs/{job.id}/tailoring-runs", headers=HEADERS)
    assert resp.status_code == 200, resp.text
    runs = resp.json()["runs"]
    assert len(runs) == 3
    assert all(r["jobId"] == job.id and r["status"] == "ready" for r in runs)
    assert sum(1 for r in runs if r["kind"] == "resume") == 2
    assert sum(1 for r in runs if r["kind"] == "cover_letter") == 1
    for r in runs:
        assert r["sourceFingerprint"] and len(r["sourceFingerprint"]) == 64
        assert len(r["artifacts"]) == 1
        art_meta = r["artifacts"][0]
        art_row = db.query(TailoringArtifact).filter(TailoringArtifact.id == art_meta["id"]).first()
        assert art_row is not None
        assert art_row.sha256 == hashlib.sha256(art_row.content_json.encode("utf-8")).hexdigest()
        assert art_meta["sha256"] == art_row.sha256

    resume_versions = sorted(
        r["artifacts"][0]["version"] for r in runs if r["kind"] == "resume"
    )
    assert resume_versions == [1, 2]

    missing = client.get(f"/api/v1/jobs/{uuid.uuid4()}/tailoring-runs", headers=HEADERS)
    assert missing.status_code == 404


def test_tailoring_quality_gate_records_failed_run(client, db, user, monkeypatch):
    from sqlalchemy import delete

    from src.models.models import TailoringRun
    from src.plugins.resume.services import tailoring as tailoring_svc

    db.execute(delete(TailoringRun))
    db.commit()

    make_master_resume(db, user, approved=True)
    job = make_job(db, title="QA Gate Job")

    def _bad_pipeline(*_args, **_kwargs):
        yield {
            "stage": "complete",
            "status": "completed",
            "result": {
                "content": {"summary": "bad"},
                "ats_score": 10,
                "atsBefore": 10,
                "atsAfter": 10,
                "judgeScore": 15,
                "diff_vs_master": [],
                "qualityReport": {
                    "publishable": False,
                    "hard_issues": [{"code": "EMPTY", "message": "Missing required sections"}],
                },
            },
        }

    monkeypatch.setattr(tailoring_svc, "run_resume_tailor_pipeline", _bad_pipeline)
    resp = client.post(f"/api/v1/jobs/{job.id}/tailor-resume", json={"languageMode": "en"}, headers=HEADERS)
    assert resp.status_code == 422, resp.text
    assert "QUALITY_GATE" in resp.text

    failed = db.query(TailoringRun).filter(TailoringRun.user_id == user.id, TailoringRun.job_id == job.id).all()
    assert len(failed) == 1
    assert failed[0].status == "failed"
    assert failed[0].kind == "resume"
    assert "EMPTY" in (failed[0].error_message or "")
