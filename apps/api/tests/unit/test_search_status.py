"""Job search source status endpoint + StateStore independence tests."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from _helpers import HEADERS

from src.core.observability import evaluate_alerts
from src.core.state_store import reset_state_store
from src.routers import search_status as search_status_router


def test_search_status_lists_all_sources(client, tmp_path, monkeypatch):
    monkeypatch.setenv("CIOS_VAULT_DIR", str(tmp_path / "vault"))
    for env_key in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "CIOS_SECRET_ADZUNA_APP_ID", "CIOS_SECRET_ADZUNA_API_KEY"):
        monkeypatch.delenv(env_key, raising=False)
    reset_state_store()
    try:
        r = client.get("/api/v1/search/status", headers=HEADERS)
        assert r.status_code == 200
        sources = r.json()["sources"]
        assert [s["source"] for s in sources] == [
            "linkedin", "adzuna",
            "greenhouse", "ashby", "lever", "smartrecruiters", "direct",
            "remotive", "himalayas", "remoteok", "arbeitnow",
            "hackernews", "idealist", "bayt", "themuse",
            "builtin", "ycombinator",
        ]
        for s in sources:
            assert s["status"] in {"ok", "error", "blocked", "disabled", "never-run"}
            assert s["refreshIntervalHours"] == 6
            assert isinstance(s["fetched"], int) and isinstance(s["ingestedNew"], int)
    finally:
        reset_state_store()


def test_search_status_and_alerts_work_purely_from_state_store_without_disk_file(
    client, db, user, tmp_path, monkeypatch
):
    """Multi-replica cloud path: even when no status.json exists on disk,
    recording status in StateStore drives BOTH GET /api/v1/search/status AND
    evaluate_alerts(db)."""
    import src.core.observability.alerts as alerts_mod

    missing_file = tmp_path / "does-not-exist" / "status.json"
    assert not missing_file.exists()
    monkeypatch.setattr(search_status_router, "_STATUS_FILE", missing_file)
    monkeypatch.setattr(alerts_mod, "_SEARCH_STATUS_FILE", missing_file)

    reset_state_store()
    try:
        # Before recording anything: everything is never-run and alerts are clear.
        r0 = client.get("/api/v1/search/status", headers=HEADERS)
        assert r0.status_code == 200
        by_name0 = {s["source"]: s for s in r0.json()["sources"]}
        assert by_name0["remotive"]["status"] == "never-run"
        assert by_name0["linkedin"]["status"] == "never-run"

        old_ts = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
        now_ts = datetime.now(UTC).isoformat()
        search_status_router.record_search_status({
            "remotive": {
                "status": "ok",
                "fetched": 12,
                "ingested_new": 4,
                "updated": 1,
                "skipped": 7,
                "last_run": now_ts,
                "last_success": now_ts,
            },
            "linkedin": {
                "status": "error",
                "error": "rate_limited",
                "last_run": old_ts,
                "last_success": old_ts,
            },
        })

        # 1) GET /api/v1/search/status serves live StateStore records.
        r1 = client.get("/api/v1/search/status", headers=HEADERS)
        assert r1.status_code == 200
        by_name1 = {s["source"]: s for s in r1.json()["sources"]}
        assert by_name1["remotive"]["status"] == "ok"
        assert by_name1["remotive"]["fetched"] == 12
        assert by_name1["remotive"]["ingestedNew"] == 4
        assert by_name1["remotive"]["lastSuccessAt"] == now_ts
        assert by_name1["linkedin"]["status"] == "error"
        assert by_name1["linkedin"]["error"] == "rate_limited"

        # 2) evaluate_alerts reads StateStore directly (no disk status.json!).
        evaluation = evaluate_alerts(db, gmail_connected=False)
        rules = {a["rule"]: a for a in evaluation["alerts"]}
        assert rules["search_source_failure_30m"]["status"] == "firing"
        assert "linkedin" in rules["search_source_failure_30m"]["message"]
    finally:
        reset_state_store()


def test_search_status_reports_disabled_sources_honestly(client, tmp_path, monkeypatch):
    monkeypatch.setenv("CIOS_VAULT_DIR", str(tmp_path / "vault"))
    for env_key in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "CIOS_SECRET_ADZUNA_APP_ID", "CIOS_SECRET_ADZUNA_API_KEY"):
        monkeypatch.delenv(env_key, raising=False)
    missing_file = tmp_path / "missing-status.json"
    monkeypatch.setattr(search_status_router, "_STATUS_FILE", missing_file)
    reset_state_store()
    try:
        r = client.get("/api/v1/search/status", headers=HEADERS)
        assert r.status_code == 200
        by_name = {s["source"]: s for s in r.json()["sources"]}
        for slug in ("adzuna", "bayt"):
            assert by_name[slug]["status"] == "disabled", slug
            assert by_name[slug]["error"], f"{slug} should explain why it is disabled"
        assert by_name["adzuna"]["error"] == "Connect your Adzuna App ID and App Key below to enable."
        assert "profile" in by_name["bayt"]["error"].lower()
        assert "open bayt in browser" in by_name["bayt"]["error"].lower()
        for slug in ("linkedin", "remotive", "greenhouse"):
            assert by_name[slug]["status"] == "never-run", slug
    finally:
        reset_state_store()


def test_discover_dry_run_tests_source_without_persisting_jobs(client, db, user, monkeypatch):
    import importlib
    from types import SimpleNamespace as _NS

    from src.models.models import Job

    jobs_router = importlib.import_module("src.plugins.jobs.router")
    seen: dict[str, object] = {}

    def _fake_run(_db, _job_model, *, query, location="", source=None,
                  sources=None, headed_sources=None, remote_only=False,
                  state_store=None, dry_run=False):
        seen.update(sources=sources, dry_run=dry_run)
        return {
            "totals": {"ingested_new": 5, "updated": 0, "skipped": 0, "merged_duplicates": 0},
            "sources": {
                "linkedin": {
                    "status": "ok",
                    "fetched": 5,
                    "ingested_new": 5,
                    "updated": 0,
                    "skipped": 0,
                    "breaker": "CLOSED",
                }
            },
        }

    reset_state_store()
    try:
        before_count = db.query(Job).count()
        monkeypatch.setattr(
            jobs_router, "_load_search_ingest", lambda: _NS(run_discover_for_api=_fake_run)
        )
        r = client.post(
            "/api/v1/jobs/discover",
            json={"sources": ["linkedin"], "dryRun": True},
            headers=HEADERS,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert seen == {"sources": ["linkedin"], "dry_run": True}
        assert body["ingestedNew"] == 0
        assert body["updated"] == 0
        assert "nothing saved" in body["message"].lower()
        assert db.query(Job).count() == before_count
        # Status telemetry records ok + fetched=5, with ingested_new=0.
        status_r = client.get("/api/v1/search/status", headers=HEADERS)
        by_name = {s["source"]: s for s in status_r.json()["sources"]}
        assert by_name["linkedin"]["status"] == "ok"
        assert by_name["linkedin"]["fetched"] == 5
        assert by_name["linkedin"]["ingestedNew"] == 0
    finally:
        reset_state_store()


def test_adzuna_config_crud_test_probe_discover_and_gdpr_delete(client, db, user, tmp_path, monkeypatch):
    import importlib
    from types import SimpleNamespace as _NS

    from src.core.adzuna_config import (
        ADZUNA_DISABLED_REASON,
        adzuna_api_key_secret_name,
        adzuna_app_id_secret_name,
        adzuna_country_config_key,
    )
    from src.core.vault import has_secret
    from src.models.models import AuditLog, ConfigEntry

    monkeypatch.setenv("CIOS_VAULT_DIR", str(tmp_path / "vault"))
    for env_key in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "CIOS_SECRET_ADZUNA_APP_ID", "CIOS_SECRET_ADZUNA_API_KEY"):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setattr(search_status_router, "_STATUS_FILE", tmp_path / "missing-status.json")
    reset_state_store()

    try:
        # 1. Initially unconfigured -> disabled in status & POST /test returns 400.
        r0 = client.get("/api/v1/search/adzuna/config", headers=HEADERS)
        assert r0.status_code == 200
        assert r0.json()["configured"] is False
        assert r0.json()["appIdHint"] is None
        assert r0.json()["country"] is None
        assert "au" in r0.json()["supportedCountries"]

        t0 = client.post("/api/v1/search/adzuna/test", headers=HEADERS)
        assert t0.status_code == 400

        # Seed a stale disabled status entry to verify PUT clears it.
        search_status_router.record_search_status({
            "adzuna": {"status": "disabled", "error": ADZUNA_DISABLED_REASON},
        })

        # 2. Invalid payloads rejected with 422.
        assert client.put(
            "/api/v1/search/adzuna/config",
            json={"appId": "   ", "appKey": "key-123"},
            headers=HEADERS,
        ).status_code == 422
        assert client.put(
            "/api/v1/search/adzuna/config",
            json={"appId": "adz-12345678", "appKey": "key-secret-xyz", "country": "xx"},
            headers=HEADERS,
        ).status_code == 422

        # 3. Valid PUT saves secrets in per-user Vault, country in ConfigEntry, clears stale disabled status.
        raw_id = "adz-app-987654"
        raw_key = "adz-secret-key-supersecret"
        put_r = client.put(
            "/api/v1/search/adzuna/config",
            json={"appId": raw_id, "appKey": raw_key, "country": "au"},
            headers=HEADERS,
        )
        assert put_r.status_code == 200, put_r.text
        put_body = put_r.json()
        assert put_body["configured"] is True
        assert put_body["appIdHint"] == "ad…54"
        assert put_body["country"] == "au"
        assert raw_id not in put_r.text and raw_key not in put_r.text

        assert has_secret(adzuna_app_id_secret_name(str(user.id))) is True
        assert has_secret(adzuna_api_key_secret_name(str(user.id))) is True

        # Status now reports adzuna as enabled (never-run) with no stale error.
        st_r = client.get("/api/v1/search/status", headers=HEADERS)
        assert st_r.status_code == 200
        adz_status = next(s for s in st_r.json()["sources"] if s["source"] == "adzuna")
        assert adz_status["status"] == "never-run"
        assert adz_status["error"] is None

        # Audit logs never contain raw secrets.
        for row in db.query(AuditLog).all():
            assert raw_id not in str(row.details or "")
            assert raw_key not in str(row.details or "")

        # 4. POST /test runs lightweight live probe and redacts secrets from errors.
        probe_calls: list[dict] = []

        def _fake_fetch_ok(**kwargs):
            probe_calls.append(kwargs)
            return [{"source": "adzuna", "external_id": "1", "content_hash": "0" * 64}]

        monkeypatch.setattr(search_status_router, "_load_fetch_adzuna", lambda: _fake_fetch_ok)
        test_ok = client.post("/api/v1/search/adzuna/test", headers=HEADERS)
        assert test_ok.status_code == 200, test_ok.text
        assert test_ok.json()["ok"] is True
        assert test_ok.json()["sampleCount"] == 1
        assert probe_calls[0]["country"] == "au"
        assert probe_calls[0]["results_per_page"] == 1
        assert probe_calls[0]["max_pages"] == 1
        assert probe_calls[0]["app_id"] == raw_id
        assert probe_calls[0]["api_key"] == raw_key

        def _fake_fetch_err(**_kwargs):
            raise RuntimeError(f"upstream failed with app_id={raw_id} app_key={raw_key}")

        monkeypatch.setattr(search_status_router, "_load_fetch_adzuna", lambda: _fake_fetch_err)
        test_err = client.post("/api/v1/search/adzuna/test", headers=HEADERS)
        assert test_err.status_code == 200
        assert test_err.json()["ok"] is False
        assert raw_id not in test_err.json()["message"]
        assert raw_key not in test_err.json()["message"]
        assert "[REDACTED]" in test_err.json()["message"]

        # 5. POST /api/v1/jobs/discover forwards per-user Adzuna credentials without auditing secrets.
        jobs_router = importlib.import_module("src.plugins.jobs.router")
        seen_creds: list[object] = []

        def _fake_discover(_db, _job_model, *, adzuna_credentials=None, **_kwargs):
            seen_creds.append(adzuna_credentials)
            return {
                "totals": {"ingested_new": 0, "updated": 0, "skipped": 0, "merged_duplicates": 0},
                "sources": {"adzuna": {"status": "ok", "fetched": 0}},
            }

        monkeypatch.setattr(
            jobs_router, "_load_search_ingest", lambda: _NS(run_discover_for_api=_fake_discover)
        )
        disc_r = client.post("/api/v1/jobs/discover", json={"sources": ["adzuna"]}, headers=HEADERS)
        assert disc_r.status_code == 200, disc_r.text
        assert seen_creds == [{"app_id": raw_id, "api_key": raw_key, "country": "au"}]
        for row in db.query(AuditLog).all():
            assert raw_id not in str(row.details or "")
            assert raw_key not in str(row.details or "")

        # 6. DELETE removes Vault secrets + ConfigEntry and returns unconfigured state.
        del_r = client.delete("/api/v1/search/adzuna/config", headers=HEADERS)
        assert del_r.status_code == 200
        assert del_r.json()["configured"] is False
        assert has_secret(adzuna_app_id_secret_name(str(user.id))) is False
        assert has_secret(adzuna_api_key_secret_name(str(user.id))) is False
        assert (
            db.query(ConfigEntry)
            .filter(
                ConfigEntry.user_id == str(user.id),
                ConfigEntry.key == adzuna_country_config_key(str(user.id)),
            )
            .first()
            is None
        )

        # 7. GDPR POST /api/v1/data/delete also wipes Adzuna Vault secrets & ConfigEntry.
        assert client.put(
            "/api/v1/search/adzuna/config",
            json={"appId": raw_id, "appKey": raw_key, "country": "gb"},
            headers=HEADERS,
        ).status_code == 200
        gdpr_r = client.post("/api/v1/data/delete", json={"confirm": True}, headers=HEADERS)
        assert gdpr_r.status_code == 200, gdpr_r.text
        assert gdpr_r.json()["vaultKeysRemoved"] >= 2
        assert has_secret(adzuna_app_id_secret_name(str(user.id))) is False
        assert has_secret(adzuna_api_key_secret_name(str(user.id))) is False
    finally:
        reset_state_store()
