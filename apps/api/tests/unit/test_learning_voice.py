"""Learning paths + voice interview (finish-the-plan gaps).

Fake providers are registered ONLY inside these tests and unregistered
afterwards — production ships one learning provider (free-catalogue,
no key) and one STT provider (openai-whisper, key required).
"""
from __future__ import annotations

import io
import uuid

import pytest
from _helpers import HEADERS, make_job, make_master_resume

from src.models.models import JobSkill, Skill
from src.plugins.interview.services.voice import STTResult, register_stt_provider, score_answer
from src.plugins.skills.services import learning as learning_svc
from src.plugins.skills.services.learning import Course

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _add_skill(db, job, name):
    skill = db.query(Skill).filter(Skill.name == name).first()
    if not skill:
        skill = Skill(id=str(uuid.uuid4()), name=name)
        db.add(skill)
        db.commit()
    db.add(JobSkill(id=str(uuid.uuid4()), job_id=job.id, skill_id=skill.id))
    db.commit()


def _job_with_skills(db, skills):
    job = make_job(db, title="Software Engineer")
    for s in skills:
        _add_skill(db, job, s)
    return job


# ---------------------------------------------------------------------------
# Learning: provider interface + registry + fake provider + lift
# ---------------------------------------------------------------------------


class FakeLearningProvider:
    id = "fake-courses"
    name = "Fake Courses"
    requires_key = False
    auth_description = "Test-only fake provider."

    def search_courses(self, skill, *, limit=5, credentials=None):
        if skill.strip().lower() == "kubernetes":
            return [Course(title="Fake Kubernetes 101", provider="Fake Courses",
                           provider_id=self.id, skill="kubernetes",
                           url="https://example.com/fake-k8s",
                           cost_amount=0.0, cost_label="Free",
                           duration_label="Self-paced")]
        return []


@pytest.fixture()
def fake_learning_provider():
    learning_svc.register_learning_provider(FakeLearningProvider())
    yield
    learning_svc._REGISTRY.pop("fake-courses", None)


def test_learning_providers_lists_free_catalogue(client, db, user):
    r = client.get("/api/v1/learning/providers", headers=HEADERS)
    assert r.status_code == 200, r.text
    providers = {p["id"]: p for p in r.json()}
    assert "free-catalogue" in providers
    free = providers["free-catalogue"]
    assert free["requiresKey"] is False
    assert free["enabled"] is False  # nothing connected until the user connects it


def test_learning_courses_empty_until_provider_connected(client, db, user):
    job = _job_with_skills(db, ["python", "react", "sql"])
    make_master_resume(db, user)  # skills: python, react, sql (all matched except none missing)
    r = client.get(f"/api/v1/learning/paths?jobId={job.id}", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["providersSearched"] == []
    assert "No learning provider is connected" in r.json()["note"]


def test_learning_free_catalogue_returns_real_courses_and_honest_lift(client, db, user):
    # Job needs python + kubernetes; resume has python only -> missing kubernetes.
    job = _job_with_skills(db, ["python", "kubernetes"])
    make_master_resume(db, user)  # master skills include python, react, sql
    client.post("/api/v1/learning/providers/free-catalogue/toggle",
                json={"enabled": True}, headers=HEADERS)
    r = client.get(f"/api/v1/learning/courses?skill=python&jobId={job.id}", headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["providersSearched"] == ["free-catalogue"]
    # python is already matched -> lift 0, explained, and courses still real.
    entry = body["missing"][0]
    assert entry["expectedLiftPoints"] == 0
    assert "already matched" in entry["liftExplanation"]
    assert entry["courses"], "free catalogue must return real python courses"
    course = entry["courses"][0]
    assert course["title"] and course["url"].startswith("https://")
    assert course["costLabel"] == "Free"
    assert course["providerId"] == "free-catalogue"


def test_learning_lift_formula_matches_plain_words(client, db, user):
    # 4 required skills, resume matches 1 (python) -> 25%; +1 missing skill -> 50%; lift 25.
    job = _job_with_skills(db, ["python", "react", "sql", "kubernetes"])
    resume = make_master_resume(db, user)
    resume.content = {"name": "Test User", "skills": ["python"]}
    db.commit()
    client.post("/api/v1/learning/providers/free-catalogue/toggle",
                json={"enabled": True}, headers=HEADERS)
    r = client.get(f"/api/v1/learning/courses?skill=react&jobId={job.id}", headers=HEADERS)
    entry = r.json()["missing"][0]
    assert entry["expectedLiftPoints"] == 25
    assert "4 required skills" in entry["liftExplanation"]
    assert "matches 1 of them (25%)" in entry["liftExplanation"]
    assert "2 of 4 (50%)" in entry["liftExplanation"]


def test_learning_lift_needs_a_job(client, db, user):
    client.post("/api/v1/learning/providers/free-catalogue/toggle",
                json={"enabled": True}, headers=HEADERS)
    r = client.get("/api/v1/learning/courses?skill=python", headers=HEADERS)
    entry = r.json()["missing"][0]
    assert entry["expectedLiftPoints"] is None
    assert "Pick a job first" in entry["liftExplanation"]


def test_learning_unknown_skill_returns_empty_not_invented(client, db, user):
    client.post("/api/v1/learning/providers/free-catalogue/toggle",
                json={"enabled": True}, headers=HEADERS)
    r = client.get("/api/v1/learning/courses?skill=underwater-basket-weaving", headers=HEADERS)
    assert r.json()["missing"][0]["courses"] == []


def test_learning_fake_provider_plugs_into_registry(client, db, user, fake_learning_provider):
    client.post("/api/v1/learning/providers/fake-courses/toggle",
                json={"enabled": True}, headers=HEADERS)
    r = client.get("/api/v1/learning/courses?skill=kubernetes", headers=HEADERS)
    entry = r.json()["missing"][0]
    assert len(entry["courses"]) == 1
    assert entry["courses"][0]["title"] == "Fake Kubernetes 101"
    assert entry["courses"][0]["providerId"] == "fake-courses"
    # Unknown provider toggle 404s.
    r = client.post("/api/v1/learning/providers/nope/toggle",
                    json={"enabled": True}, headers=HEADERS)
    assert r.status_code == 404


def test_learning_paths_lists_missing_skills_only(client, db, user):
    job = _job_with_skills(db, ["python", "react"])
    resume = make_master_resume(db, user)
    resume.content = {"name": "Test User", "skills": ["python"]}
    db.commit()
    client.post("/api/v1/learning/providers/free-catalogue/toggle",
                json={"enabled": True}, headers=HEADERS)
    r = client.get(f"/api/v1/learning/paths?jobId={job.id}", headers=HEADERS)
    assert [m["skill"] for m in r.json()["missing"]] == ["react"]


# ---------------------------------------------------------------------------
# Voice: rubric scoring (unit)
# ---------------------------------------------------------------------------

GOOD_ANSWER = (
    "When I was working on the checkout project, my task was to reduce failed payments. "
    "I designed and implemented a retry flow across 3 services and led the rollout. "
    "As a result, failed payments fell by 40 percent and we saved twelve hours a week.")
GOOD_QUESTION = "Tell us about a project where you reduced failed payments"


def test_voice_rubric_scores_good_answer_with_reasons():
    result = score_answer(GOOD_ANSWER, GOOD_QUESTION)
    assert result.scorable is True
    assert result.total == 80  # (5 structure + 5 relevance + 3 specificity + 3 concision) * 5
    assert len(result.dimensions) == 4
    for dim in result.dimensions:
        assert 0 <= dim.score <= 5
        assert dim.reason, "every dimension must carry a reason"
    assert "Structure (STAR): 5/5" in result.feedback


def test_voice_rubric_never_scores_empty_or_garbled():
    for text in ("", "   ", "Yes I did it", "uh um uh"):
        result = score_answer(text, GOOD_QUESTION)
        assert result.scorable is False
        assert result.total is None, "no fake score for an unscoreable answer"
        assert "Could not score" in result.feedback


def test_voice_rubric_penalises_missing_star_and_vagueness():
    vague = ("I think I am a good team player and I like solving problems and working "
             "with people on interesting things every day at work with my team.")
    result = score_answer(vague, GOOD_QUESTION)
    assert result.scorable is True
    dims = {d.dimension: d for d in result.dimensions}
    assert dims["structure"].score < 5
    assert dims["specificity"].score == 0  # no numbers at all
    assert "Missing" in dims["structure"].reason


# ---------------------------------------------------------------------------
# Voice: HTTP pipeline with a fake STT provider
# ---------------------------------------------------------------------------


class FakeSTT:
    id = "fake-stt"
    name = "Fake STT (tests only)"
    requires_key = True
    env_var = "STT_FAKE_API_KEY"
    transcript = GOOD_ANSWER

    def vault_key_name(self, user_id):
        return f"stt_{user_id}_fake-stt"

    def transcribe(self, audio, mime_type, *, api_key):
        assert api_key == "fake-key"
        return STTResult(text=self.transcript, provider_id=self.id)


@pytest.fixture()
def fake_stt(monkeypatch, user):
    fake = FakeSTT()
    register_stt_provider(fake)
    # Per-user vault key for the test user (no env fallback exists any
    # more: the key must be stored per user, as Settings does it).
    monkeypatch.setenv(f"CIOS_SECRET_STT_{user.id}_FAKE-STT".upper(), "fake-key")
    yield fake
    from src.plugins.interview.services.voice import _REGISTRY
    _REGISTRY.pop("fake-stt", None)


def _upload(client, **form):
    files = {"audio": ("answer.webm", io.BytesIO(b"\x00\x01\x02\x03"), "audio/webm")}
    return client.post("/api/v1/voice/sessions", files=files, data=form, headers=HEADERS)


def test_voice_status_not_ready_without_a_key(client, db, user):
    r = client.get("/api/v1/voice/status", headers=HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["canTranscribe"] is False
    assert body["ready"] is False
    assert body["canRecord"] is True
    assert any(p["id"] == "openai-whisper" for p in body["sttProviders"])
    whisper = next(p for p in body["sttProviders"] if p["id"] == "openai-whisper")
    assert whisper["envVar"] == "STT_OPENAI_API_KEY"
    assert whisper["configured"] is False
    assert len(body["rubric"]) == 5


def test_voice_upload_without_stt_configured_is_409_not_a_fake_score(client, db, user):
    r = _upload(client, question=GOOD_QUESTION)
    assert r.status_code == 409, r.text
    assert "STT_OPENAI_API_KEY" in r.json()["message"] or "openai-whisper" in r.json()["message"]


def test_voice_pipeline_record_upload_transcribe_score(client, db, user, fake_stt):
    r = _upload(client, question=GOOD_QUESTION)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["transcript"] == GOOD_ANSWER
    assert body["sttProvider"] == "fake-stt"
    assert body["score"] == 80
    assert body["scorable"] is True
    assert len(body["rubric"]) == 4
    assert all(item["reason"] for item in body["rubric"])
    assert "Score 80/100" in body["feedback"]
    # Stored row round-trips with transcript + scores.
    again = client.get(f"/api/v1/voice/sessions/{body['id']}", headers=HEADERS)
    assert again.status_code == 200
    assert again.json()["score"] == 80
    assert again.json()["transcript"] == GOOD_ANSWER
    listing = client.get("/api/v1/voice/sessions", headers=HEADERS)
    assert len(listing.json()) == 1


def test_voice_empty_transcript_is_stored_unscored(client, db, user, fake_stt):
    fake_stt.transcript = ""
    r = _upload(client, question=GOOD_QUESTION)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["transcript"] == ""
    assert body["score"] is None, "empty transcription must never produce a score"
    assert body["scorable"] is False
    assert body["rubric"] == []
    assert "Could not score" in body["feedback"]


def test_voice_garbled_short_transcript_is_stored_unscored(client, db, user, fake_stt):
    fake_stt.transcript = "uh um uh"
    r = _upload(client, question=GOOD_QUESTION)
    assert r.status_code == 201, r.text
    assert r.json()["score"] is None
    assert r.json()["scorable"] is False


def test_voice_rejects_unsupported_audio_and_empty_file(client, db, user, fake_stt):
    r = client.post("/api/v1/voice/sessions",
                    files={"audio": ("x.txt", io.BytesIO(b"hello"), "text/plain")},
                    headers=HEADERS)
    assert r.status_code == 422
    r = client.post("/api/v1/voice/sessions",
                    files={"audio": ("empty.webm", io.BytesIO(b""), "audio/webm")},
                    headers=HEADERS)
    assert r.status_code == 422


def test_voice_stt_key_roundtrip(client, db, user):
    r = client.post("/api/v1/voice/stt/openai-whisper/key",
                    json={"apiKey": "sk-test"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["hasApiKey"] is True
    # The key itself is never returned.
    assert "sk-test" not in r.text
    status = client.get("/api/v1/voice/stt/openai-whisper/key", headers=HEADERS).json()
    assert status["hasApiKey"] is True
    assert client.get("/api/v1/voice/status", headers=HEADERS).json()["canTranscribe"] is True
    r = client.delete("/api/v1/voice/stt/openai-whisper/key", headers=HEADERS)
    assert r.json()["hasApiKey"] is False


def test_voice_unknown_stt_provider_404s(client, db, user):
    r = client.post("/api/v1/voice/stt/nope/key", json={"apiKey": "x"}, headers=HEADERS)
    assert r.status_code == 404


def test_settings_has_no_submission_flag(client, db, user):
    """The former submission flag was removed (owner decision 2026-12-01,
    ADR-026): Settings must not expose any submission-related key."""
    assert not any("submission" in k.lower()
                   for k in client.get("/api/v1/settings", headers=HEADERS).json())


def test_voice_stt_and_tts_respect_local_only_privacy_lock(client, db, user, monkeypatch):
    import httpx

    calls = []
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: calls.append((a, kw)))

    client.post("/api/v1/voice/stt/openai-whisper/key", json={"apiKey": "sk-stt-test"}, headers=HEADERS)
    client.post("/api/v1/voice/tts/openai-tts/key", json={"apiKey": "sk-tts-test"}, headers=HEADERS)
    client.put(
        "/api/v1/providers/routing",
        json={"localOnlyPrivacyLock": True},
        headers=HEADERS,
    )

    st = client.get("/api/v1/voice/status", headers=HEADERS).json()
    assert st["canTranscribe"] is False
    assert st["canSpeak"] is False

    r_tts = client.post(
        "/api/v1/voice/speak",
        json={"text": "Tell me about a system you designed."},
        headers=HEADERS,
    )
    assert r_tts.status_code == 403
    assert "LOCAL_ONLY_PRIVACY_LOCK" in r_tts.text

    r_stt = client.post(
        "/api/v1/voice/sessions",
        files={"audio": ("answer.webm", io.BytesIO(b"\x1aE\xdf\xa3audio"), "audio/webm")},
        headers=HEADERS,
    )
    assert r_stt.status_code == 403
    assert "LOCAL_ONLY_PRIVACY_LOCK" in r_stt.text
    assert calls == []

