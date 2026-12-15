"""Applications list pagination: a real opaque cursor, correct hasMore.

Regression test for the QA milestone finding: with 21 applications,
``GET /api/v1/applications?limit=20`` returned 20 items with
``nextCursor: null, hasMore: false`` — the 21st row was unreachable.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from _helpers import HEADERS, make_job

from src.models.models import Application


def _seed_apps(db, user, n=21, same_created_at=False):
    """n draft applications on distinct jobs. Same created_at for all
    rows when asked, to exercise the (created_at, id) tiebreak."""
    base = datetime.now(UTC).replace(microsecond=0)
    ids = []
    for i in range(n):
        job = make_job(db)
        app = Application(id=str(uuid.uuid4()), user_id=user.id, job_id=job.id, status="draft")
        app.created_at = base if same_created_at else base - timedelta(seconds=i)
        db.add(app)
        ids.append(app.id)
    db.commit()
    return ids


def _page(client, **params):
    r = client.get("/api/v1/applications", params=params, headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def _collect_all(client, limit):
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        body = _page(client, **params)
        pages += 1
        assert pages <= 10, "paging did not terminate"
        seen.extend(item["id"] for item in body["items"])
        cursor = body["pagination"]["nextCursor"]
        if not body["pagination"]["hasMore"]:
            assert cursor is None
            break
        assert cursor is not None
    return seen


def test_21_rows_page_through_with_limit_20(client, db, user):
    ids = _seed_apps(db, user, n=21)
    first = _page(client, limit=20)
    assert len(first["items"]) == 20
    assert first["pagination"]["hasMore"] is True
    assert first["pagination"]["nextCursor"]
    second = _page(client, limit=20, cursor=first["pagination"]["nextCursor"])
    assert len(second["items"]) == 1
    assert second["pagination"]["hasMore"] is False
    assert second["pagination"]["nextCursor"] is None
    seen = [item["id"] for item in first["items"]] + [item["id"] for item in second["items"]]
    assert sorted(seen) == sorted(ids)  # every row exactly once


def test_paging_small_pages_no_duplicates_no_missing(client, db, user):
    ids = _seed_apps(db, user, n=21)
    seen = _collect_all(client, limit=5)
    assert len(seen) == 21 and len(set(seen)) == 21
    assert sorted(seen) == sorted(ids)


def test_paging_with_identical_created_at(client, db, user):
    """Rows sharing one created_at still page exactly once (id tiebreak)."""
    ids = _seed_apps(db, user, n=21, same_created_at=True)
    seen = _collect_all(client, limit=7)
    assert len(seen) == 21 and len(set(seen)) == 21
    assert sorted(seen) == sorted(ids)


def test_single_page_when_everything_fits(client, db, user):
    _seed_apps(db, user, n=21)
    body = _page(client, limit=100)
    assert len(body["items"]) == 21
    assert body["pagination"]["hasMore"] is False
    assert body["pagination"]["nextCursor"] is None


def test_invalid_cursor_is_422(client, db, user):
    _seed_apps(db, user, n=1)
    r = client.get("/api/v1/applications", params={"limit": 20, "cursor": "not-a-cursor"},
                   headers=HEADERS)
    assert r.status_code == 422, r.text


def test_paging_respects_status_filter(client, db, user):
    _seed_apps(db, user, n=21)
    body = _page(client, limit=20, status="draft")
    assert len(body["items"]) == 20 and body["pagination"]["hasMore"] is True
    body2 = _page(client, limit=20, status="applied")
    assert body2["items"] == [] and body2["pagination"]["hasMore"] is False
