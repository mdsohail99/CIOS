from _helpers import HEADERS, make_job


def test_jobs_list_saved_filter_and_flag(client, db, user):
    j1 = make_job(db, title="Saved Role", company="Alpha Corp")
    j2 = make_job(db, title="Unsaved Role", company="Beta Corp")

    r = client.post(f"/api/v1/jobs/{j1.id}/save", headers=HEADERS)
    assert r.status_code == 200 and r.json()["saved"] is True

    all_jobs = client.get("/api/v1/jobs", headers=HEADERS).json()["items"]
    by_id = {j["id"]: j for j in all_jobs}
    assert by_id[j1.id]["saved"] is True
    assert by_id[j2.id]["saved"] is False

    saved_only = client.get("/api/v1/jobs?saved=true", headers=HEADERS).json()["items"]
    assert [j["id"] for j in saved_only] == [j1.id]
    assert saved_only[0]["saved"] is True

    detail = client.get(f"/api/v1/jobs/{j1.id}", headers=HEADERS).json()
    assert detail["saved"] is True
