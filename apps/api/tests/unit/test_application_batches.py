"""Bounded apply batches over HTTP: preflight contract, consent gate,
ownership (404 for another user's batch), pause/resume/cancel, and the
route-ordering guard that keeps ``/applications/batches`` from being
swallowed by ``/applications/{application_id}``.
"""
from __future__ import annotations

import importlib
import time
import uuid

import pytest
from _helpers import HEADERS, make_job
from sqlalchemy import delete

from src.models.models import ApplicationBatch, ApplicationBatchItem, User

BATCH_KEYS = {"id", "mode", "status", "consentConfirmed", "maxItems", "counts",
              "createdAt", "updatedAt", "items"}
COUNT_KEYS = {"total", "completed", "readyToSubmit", "applied", "waitingForUser",
              "expired", "submissionUnknown", "failed"}


@pytest.fixture(autouse=True)
def _clean_batch_tables(db):
    """The shared conftest clean-up predates these tables."""
    yield
    db.execute(delete(ApplicationBatchItem))
    db.execute(delete(ApplicationBatch))
    db.commit()


@pytest.fixture()
def started(monkeypatch):
    """Record run_batch instead of starting it: the real thread opens its
    own SessionLocal, which in tests is not the in-memory test DB."""
    applications_router = importlib.import_module("src.plugins.applications.router")

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(applications_router, "run_batch",
                        lambda batch_id, user_id: calls.append((batch_id, user_id)))
    return calls


def _make_batch(db, user_id: str, *, status: str = "running") -> ApplicationBatch:
    batch = ApplicationBatch(id=str(uuid.uuid4()), user_id=user_id, mode="review",
                             status=status, consent_confirmed=True, max_items=2, total=1)
    db.add(batch)
    db.commit()
    return batch


def _other_user(db) -> User:
    other = User(id=str(uuid.uuid4()), email=f"{uuid.uuid4().hex[:8]}@example.com",
                 name="Other User")
    db.add(other)
    db.commit()
    return other


def test_preflight_returns_contract_shape(client, db, user):
    job = make_job(db)
    r = client.post("/api/v1/applications/batches/preflight",
                    json={"mode": "review", "jobIds": [job.id]}, headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"ready", "eligible", "blocked", "checks"}
    assert isinstance(body["ready"], bool)
    assert isinstance(body["eligible"], int) and isinstance(body["blocked"], int)
    assert isinstance(body["checks"], list) and body["checks"]
    for check in body["checks"]:
        assert {"key", "label", "ok", "detail"} <= set(check)
        assert isinstance(check["ok"], bool)


def test_batches_path_is_not_shadowed_by_application_id_route(client, db, user):
    r = client.get("/api/v1/applications/batches", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json() == []


def test_auto_without_consent_is_422_and_persists_nothing(client, db, user, started):
    job = make_job(db)
    r = client.post("/api/v1/applications/batches",
                    json={"mode": "auto", "jobIds": [job.id], "consentConfirmed": False},
                    headers=HEADERS)
    assert r.status_code == 422, r.text
    assert db.query(ApplicationBatch).count() == 0
    assert db.query(ApplicationBatchItem).count() == 0
    assert started == []


def test_create_starts_run_and_returns_batch_contract(client, db, user, started):
    job = make_job(db)
    r = client.post("/api/v1/applications/batches",
                    json={"mode": "review", "jobIds": [job.id], "consentConfirmed": True},
                    headers=HEADERS)
    assert r.status_code == 201, r.text
    body = r.json()
    assert BATCH_KEYS <= set(body)
    assert set(body["counts"]) == COUNT_KEYS
    assert body["consentConfirmed"] is True
    for _ in range(100):
        if started:
            break
        time.sleep(0.01)
    assert started == [(body["id"], user.id)]

    listed = client.get("/api/v1/applications/batches", headers=HEADERS).json()
    assert [b["id"] for b in listed] == [body["id"]]

    detail = client.get(f"/api/v1/applications/batches/{body['id']}", headers=HEADERS)
    assert detail.status_code == 200, detail.text
    assert [item["jobId"] for item in detail.json()["items"]] == [job.id]


def test_cross_user_get_and_pause_are_404(client, db, user):
    other = _other_user(db)
    batch = _make_batch(db, other.id)
    assert client.get(f"/api/v1/applications/batches/{batch.id}",
                      headers=HEADERS).status_code == 404
    assert client.post(f"/api/v1/applications/batches/{batch.id}/pause",
                       headers=HEADERS).status_code == 404


def test_pause_resume_cancel_transitions(client, db, user, started):
    batch = _make_batch(db, user.id, status="running")

    paused = client.post(f"/api/v1/applications/batches/{batch.id}/pause", headers=HEADERS)
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "paused"

    resumed = client.post(f"/api/v1/applications/batches/{batch.id}/resume", headers=HEADERS)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "queued"
    # Resume re-dispatches the runner on a background thread.
    for _ in range(100):
        if started:
            break
        time.sleep(0.01)
    assert started == [(batch.id, user.id)]

    cancelled = client.post(f"/api/v1/applications/batches/{batch.id}/cancel", headers=HEADERS)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"

    assert client.post(f"/api/v1/applications/batches/{batch.id}/resume",
                       headers=HEADERS).status_code == 409


def test_create_with_unknown_job_is_404_not_500(client, db, user, started):
    job = make_job(db)
    r = client.post("/api/v1/applications/batches",
                    json={"mode": "review",
                          "jobIds": [job.id, str(uuid.uuid4())],
                          "consentConfirmed": True}, headers=HEADERS)
    assert r.status_code == 404, r.text
    assert r.json()["message"] == "Job not found"
    assert db.query(ApplicationBatch).count() == 0
    assert db.query(ApplicationBatchItem).count() == 0
    assert started == []


def test_preflight_with_unknown_job_is_not_a_500(client, db, user):
    r = client.post("/api/v1/applications/batches/preflight",
                    json={"mode": "review", "jobIds": [str(uuid.uuid4())]},
                    headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["ready"] is False


def test_batch_stays_visible_and_cancellable_after_profile_switch(client, db, user, started):
    """The control plane is owner-scoped: a profile switch never hides a batch."""
    job = make_job(db)
    created = client.post("/api/v1/applications/batches",
                          json={"mode": "review", "jobIds": [job.id],
                                "consentConfirmed": True}, headers=HEADERS)
    assert created.status_code == 201, created.text
    batch_id = created.json()["id"]

    # GET /profiles creates the active profile; then a second one is activated.
    assert client.get("/api/v1/profiles", headers=HEADERS).status_code == 200
    second = client.post("/api/v1/profiles", headers=HEADERS,
                         json={"name": "AI Consultant", "activate": True})
    assert second.status_code == 201, second.text

    listed = client.get("/api/v1/applications/batches", headers=HEADERS)
    assert [b["id"] for b in listed.json()] == [batch_id]
    assert client.get(f"/api/v1/applications/batches/{batch_id}",
                      headers=HEADERS).status_code == 200
    paused = client.post(f"/api/v1/applications/batches/{batch_id}/pause", headers=HEADERS)
    assert paused.status_code == 200, paused.text
    cancelled = client.post(f"/api/v1/applications/batches/{batch_id}/cancel", headers=HEADERS)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"

