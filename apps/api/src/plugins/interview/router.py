"""Voice interview: status, STT key management, record -> transcribe -> score.

Audio is uploaded, transcribed, and then discarded — it is never
stored on disk or in the DB (see docs/data/schema.md: audio lives in
object storage only when stored; here it is not stored at all). Only
the transcript, rubric and score are kept, in the VoiceSession row
(retention 90 days, see routers/admin.py). The transcript is never
written to the audit log.
"""
from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ...core.audit import write_audit
from ...core.database import get_db
from ...core.llm import get_routing_config
from ...core.plugins import require_permission, require_plugin_enabled
from ...core.redaction import redact_text, scrubbing_secret
from ...core.security import get_current_user
from ...core.vault import delete_secret, has_secret, set_secret
from ...models.models import Application, VoiceSession
from ...schemas import (
    InterviewPrepOut,
    VoiceRubricOut,
    VoiceSessionOut,
    VoiceStatusOut,
    VoiceSTTProviderOut,
    VoiceTTSProviderOut,
)
from .services import voice as voice_svc
from .services.prep import get_or_build_interview_prep
from .services.voice import STTError, TTSError, score_answer

router = APIRouter(tags=["Voice"], dependencies=[Depends(require_plugin_enabled("interview"))])

MAX_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB — about 10 minutes of Opus/WebM speech
ALLOWED_MIME = {"audio/webm", "audio/mp4", "audio/wav", "audio/ogg", "audio/mpeg",
                "audio/x-wav", "video/webm"}

RUBRIC_LINES = [
    "Structure (STAR) — Situation, Task, Action, Result, each 0–5",
    "Relevance to the question — how much of the question the answer covers, 0–5",
    "Specificity — concrete numbers and details, 0–5",
    "Concision — length against a 1–2 minute spoken answer, 0–5",
    "Total = sum of the four × 5 (0–100). No score is given when the transcript is empty or too short.",
]


def _stt_out(provider, user_id: str) -> VoiceSTTProviderOut:
    return VoiceSTTProviderOut(id=provider.id, name=provider.name,
                               requiresKey=provider.requires_key,
                               envVar=provider.env_var,
                               configured=voice_svc.stt_key_available(provider, user_id))


def _tts_out(provider, user_id: str) -> VoiceTTSProviderOut:
    return VoiceTTSProviderOut(id=provider.id, name=provider.name,
                               requiresKey=provider.requires_key,
                               envVar=provider.env_var,
                               configured=voice_svc.tts_key_available(provider, user_id))


def _voice_privacy_locked(db: Session, user_id: str) -> bool:
    return bool(get_routing_config(db, str(user_id)).get("localOnlyPrivacyLock"))


def _enforce_voice_privacy_lock(db: Session, user_id: str, provider) -> None:
    if _voice_privacy_locked(db, user_id) and not getattr(provider, "is_local", False):
        raise HTTPException(
            status_code=403,
            detail="LOCAL_ONLY_PRIVACY_LOCK: Local-Only Privacy Lock blocks non-local voice providers",
        )


@router.get("/api/v1/voice/status", response_model=VoiceStatusOut)
def voice_status(db: Session = Depends(get_db), user=Depends(get_current_user)):
    locked = _voice_privacy_locked(db, str(user.id))
    raw_stt = voice_svc.list_stt_providers()
    raw_tts = voice_svc.list_tts_providers()
    providers = [_stt_out(p, user.id) for p in raw_stt]
    tts_providers = [_tts_out(p, user.id) for p in raw_tts]
    can_transcribe = any(
        out.configured and (not locked or getattr(p, "is_local", False))
        for p, out in zip(raw_stt, providers, strict=True)
    )
    can_speak = any(
        out.configured and (not locked or getattr(p, "is_local", False))
        for p, out in zip(raw_tts, tts_providers, strict=True)
    )
    return VoiceStatusOut(canRecord=True, canTranscribe=can_transcribe,
                          ready=can_transcribe, sttProviders=providers,
                          canSpeak=can_speak, ttsProviders=tts_providers,
                          rubric=RUBRIC_LINES)


class STTKeyIn(BaseModel):
    apiKey: str


class STTKeyStatusOut(BaseModel):
    providerId: str
    hasApiKey: bool = False


def _check_stt(provider_id: str):
    provider = voice_svc.get_stt_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Unknown STT provider")
    return provider


@router.post("/api/v1/voice/stt/{provider_id}/key", response_model=STTKeyStatusOut)
def store_stt_key(provider_id: str, body: STTKeyIn,
                  db: Session = Depends(get_db), user=Depends(get_current_user),
                  _perm=Depends(require_permission("interview", "providers.write"))):
    """Store this user's API key for an STT provider in the secure vault.
    The key is never returned, logged, or written to the audit log —
    responses carry only ``hasApiKey``."""
    provider = _check_stt(provider_id)
    key = (body.apiKey or "").strip()
    if not key:
        raise HTTPException(status_code=422, detail="API key is required")
    if len(key) > 4096:
        raise HTTPException(status_code=422, detail="API key is too long")
    set_secret(provider.vault_key_name(user.id), key)
    write_audit(db, actor=f"user:{user.id}", action="voice.stt_key_stored",
                entity_type="stt-provider", entity_id=provider_id, user_id=user.id,
                details={"has_api_key": True})
    db.commit()
    return STTKeyStatusOut(providerId=provider_id, hasApiKey=True)


@router.get("/api/v1/voice/stt/{provider_id}/key", response_model=STTKeyStatusOut)
def stt_key_status(provider_id: str, db: Session = Depends(get_db), user=Depends(get_current_user),
                   _perm=Depends(require_permission("interview", "interviews.read"))):
    provider = _check_stt(provider_id)
    return STTKeyStatusOut(providerId=provider_id,
                           hasApiKey=has_secret(provider.vault_key_name(user.id)))


@router.delete("/api/v1/voice/stt/{provider_id}/key", response_model=STTKeyStatusOut)
def revoke_stt_key(provider_id: str, db: Session = Depends(get_db), user=Depends(get_current_user),
                   _perm=Depends(require_permission("interview", "providers.write"))):
    provider = _check_stt(provider_id)
    delete_secret(provider.vault_key_name(user.id))
    write_audit(db, actor=f"user:{user.id}", action="voice.stt_key_revoked",
                entity_type="stt-provider", entity_id=provider_id, user_id=user.id,
                details={"has_api_key": False})
    db.commit()
    return STTKeyStatusOut(providerId=provider_id, hasApiKey=False)


class TTSKeyStatusOut(BaseModel):
    providerId: str
    hasApiKey: bool = False


def _check_tts(provider_id: str):
    provider = voice_svc.get_tts_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Unknown TTS provider")
    return provider


@router.post("/api/v1/voice/tts/{provider_id}/key", response_model=TTSKeyStatusOut)
def store_tts_key(provider_id: str, body: STTKeyIn,
                  db: Session = Depends(get_db), user=Depends(get_current_user),
                  _perm=Depends(require_permission("interview", "providers.write"))):
    """Store this user's API key for a TTS provider in the secure vault.
    The key is never returned, logged, or written to the audit log —
    responses carry only ``hasApiKey``. A TTS key is separate from
    the STT key for the same provider: each side is stored and revoked
    on its own."""
    provider = _check_tts(provider_id)
    key = (body.apiKey or "").strip()
    if not key:
        raise HTTPException(status_code=422, detail="API key is required")
    if len(key) > 4096:
        raise HTTPException(status_code=422, detail="API key is too long")
    set_secret(provider.vault_key_name(user.id), key)
    write_audit(db, actor=f"user:{user.id}", action="voice.tts_key_stored",
                entity_type="tts-provider", entity_id=provider_id, user_id=user.id,
                details={"has_api_key": True})
    db.commit()
    return TTSKeyStatusOut(providerId=provider_id, hasApiKey=True)


@router.get("/api/v1/voice/tts/{provider_id}/key", response_model=TTSKeyStatusOut)
def tts_key_status(provider_id: str, db: Session = Depends(get_db), user=Depends(get_current_user),
                   _perm=Depends(require_permission("interview", "interviews.read"))):
    provider = _check_tts(provider_id)
    return TTSKeyStatusOut(providerId=provider_id,
                           hasApiKey=has_secret(provider.vault_key_name(user.id)))


@router.delete("/api/v1/voice/tts/{provider_id}/key", response_model=TTSKeyStatusOut)
def revoke_tts_key(provider_id: str, db: Session = Depends(get_db), user=Depends(get_current_user),
                   _perm=Depends(require_permission("interview", "providers.write"))):
    provider = _check_tts(provider_id)
    delete_secret(provider.vault_key_name(user.id))
    write_audit(db, actor=f"user:{user.id}", action="voice.tts_key_revoked",
                entity_type="tts-provider", entity_id=provider_id, user_id=user.id,
                details={"has_api_key": False})
    db.commit()
    return TTSKeyStatusOut(providerId=provider_id, hasApiKey=False)


MAX_SPEAK_CHARS = 4000  # OpenAI speech input limit is 4096 characters


class SpeakIn(BaseModel):
    text: str
    providerId: str | None = None
    voice: str | None = None


@router.post("/api/v1/voice/speak")
def speak_text(body: SpeakIn, db: Session = Depends(get_db), user=Depends(get_current_user),
               _perm=Depends(require_permission("interview", "interviews.write"))):
    """Speak the agent's question: synthesise the text with this
    user's own TTS provider and return the audio (audio/mpeg).
    The audio is per-session — held in memory for this response
    only, never stored on disk or in the DB, and never written to
    the audit log (only the provider and character count are)."""
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="Text to speak is required")
    if len(text) > MAX_SPEAK_CHARS:
        raise HTTPException(status_code=422,
                            detail=f"Text is too long to speak in one go (max {MAX_SPEAK_CHARS} characters)")
    provider = None
    if body.providerId:
        provider = voice_svc.get_tts_provider(body.providerId)
        if not provider:
            raise HTTPException(status_code=404, detail="Unknown TTS provider")
        if not voice_svc.tts_key_available(provider, user.id):
            raise HTTPException(status_code=409, detail=(
                f"No API key is configured for {provider.name}. Add your own key "
                f"in Settings → Providers → Voice (POST /api/v1/voice/tts/{provider.id}/key)."))
    else:
        provider = voice_svc.first_configured_tts_provider(user.id)
        if not provider:
            configured = voice_svc.list_tts_providers()
            hint = ""
            if configured:
                p = configured[0]
                hint = (f" For example, add your own key for {p.name} in "
                        f"Settings → Providers → Voice (POST /api/v1/voice/tts/{p.id}/key).")
            raise HTTPException(status_code=409, detail=(
                "No text-to-speech provider is configured, so this question cannot be "
                f"spoken aloud.{hint}"))
    _enforce_voice_privacy_lock(db, str(user.id), provider)
    api_key = voice_svc.resolve_tts_key(provider, user.id)
    if not api_key:
        raise HTTPException(status_code=409, detail=f"No API key is configured for {provider.name}.")
    with scrubbing_secret(api_key):
        try:
            result = provider.synthesize(text, api_key=api_key, voice=body.voice)
        except TTSError as exc:
            raise HTTPException(status_code=502, detail=redact_text(str(exc))) from exc
    write_audit(db, actor=f"user:{user.id}", action="voice.spoken",
                entity_type="tts-provider", entity_id=provider.id, user_id=user.id,
                details={"chars": len(text), "voice": result.voice})
    db.commit()
    return Response(content=result.audio, media_type=result.content_type,
                    headers={"Content-Disposition": "inline; filename=\"question.mp3\"",
                             "Cache-Control": "no-store"})


def _session_out(row: VoiceSession, question: str | None = None) -> VoiceSessionOut:
    stored = row.transcript or {}
    if isinstance(stored, str):
        try:
            stored = json.loads(stored)
        except ValueError:  # malformed JSON: treat the transcript as plain text
            stored = {"text": stored}
    rubric = [VoiceRubricOut(**item) for item in (stored.get("rubric") or [])]
    return VoiceSessionOut(id=row.id, applicationId=row.application_id,
                           question=question or stored.get("question"),
                           transcript=stored.get("text"),
                           wordCount=int(stored.get("wordCount") or 0),
                           sttProvider=stored.get("sttProvider"),
                           score=row.score,
                           scorable=row.score is not None,
                           rubric=rubric, feedback=row.feedback or "",
                           createdAt=row.created_at)


@router.get("/api/v1/voice/sessions", response_model=list[VoiceSessionOut])
def list_voice_sessions(limit: int = Query(default=20, ge=1, le=100),
                        db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows = (db.query(VoiceSession).filter(VoiceSession.user_id == user.id)
            .order_by(VoiceSession.created_at.desc()).limit(limit).all())
    return [_session_out(r) for r in rows]


@router.get("/api/v1/voice/sessions/{session_id}", response_model=VoiceSessionOut)
def get_voice_session(session_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    row = db.query(VoiceSession).filter(VoiceSession.id == session_id,
                                        VoiceSession.user_id == user.id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Voice session not found")
    return _session_out(row)


@router.post("/api/v1/voice/sessions", response_model=VoiceSessionOut, status_code=201)
async def create_voice_session(
        audio: UploadFile = File(...),
        applicationId: str | None = Form(default=None),
        question: str | None = Form(default=None),
        providerId: str | None = Form(default=None),
        db: Session = Depends(get_db), user=Depends(get_current_user),
        _perm=Depends(require_permission("interview", "interviews.write"))):
    """Record -> transcribe -> score, in one call. The audio bytes are
    held in memory only for the transcription call and then dropped."""
    mime = (audio.content_type or "").split(";")[0].strip().lower()
    if mime not in ALLOWED_MIME:
        raise HTTPException(status_code=422, detail=f"Unsupported audio type: {mime or 'unknown'}")
    raw = await audio.read()
    if len(raw) == 0:
        raise HTTPException(status_code=422, detail="Empty audio file")
    if len(raw) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=422, detail="Audio is too large (max 10 MB)")
    if applicationId:
        app = db.query(Application).filter(Application.id == applicationId,
                                           Application.user_id == user.id).first()
        if not app:
            raise HTTPException(status_code=404, detail="Application not found")

    provider = None
    if providerId:
        provider = voice_svc.get_stt_provider(providerId)
        if not provider:
            raise HTTPException(status_code=404, detail="Unknown STT provider")
        if not voice_svc.stt_key_available(provider, user.id):
            raise HTTPException(status_code=409, detail=(
                f"No API key is configured for {provider.name}. Add your own key "
                f"in Settings → Providers → Voice (POST /api/v1/voice/stt/{provider.id}/key)."))
    else:
        provider = voice_svc.first_configured_provider(user.id)
        if not provider:
            configured = voice_svc.list_stt_providers()
            hint = ""
            if configured:
                p = configured[0]
                hint = (f" For example, add your own key for {p.name} in "
                        f"Settings → Providers → Voice (POST /api/v1/voice/stt/{p.id}/key).")
            raise HTTPException(status_code=409, detail=(
                "No speech-to-text provider is configured, so this recording cannot be "
                f"transcribed or scored.{hint}"))

    _enforce_voice_privacy_lock(db, str(user.id), provider)
    api_key = voice_svc.resolve_stt_key(provider, user.id)
    if not api_key:
        raise HTTPException(status_code=409, detail=f"No API key is configured for {provider.name}.")
    with scrubbing_secret(api_key):
        try:
            result = provider.transcribe(raw, mime, api_key=api_key)
        except STTError as exc:
            raise HTTPException(status_code=502, detail=redact_text(str(exc))) from exc
    # Audio bytes drop out of scope here; nothing persists them.
    del raw

    scored = score_answer(result.text, question)
    rubric_json = [{"dimension": d.dimension, "label": d.label, "score": d.score,
                    "maxScore": d.max_score, "reason": d.reason} for d in scored.dimensions]
    row = VoiceSession(
        id=str(uuid.uuid4()), user_id=user.id, application_id=applicationId,
        transcript={"text": result.text, "wordCount": scored.word_count,
                    "sttProvider": provider.id, "question": question,
                    "rubric": rubric_json if scored.scorable else []},
        score=scored.total, feedback=scored.feedback,
        audio_retention_until=None)  # audio is not stored, so nothing to retain
    db.add(row)
    write_audit(db, actor=f"user:{user.id}", action="voice.session_created",
                entity_type="voice-session", entity_id=row.id, user_id=user.id,
                details={"application_id": applicationId, "stt_provider": provider.id,
                         "word_count": scored.word_count, "scorable": scored.scorable,
                         "score": scored.total})
    db.commit()
    db.refresh(row)
    return _session_out(row, question=question)


# --- Interview prep (moved from routers/skills.py; design §2.1 V2) ---


@router.get("/api/v1/interviews/prep", response_model=InterviewPrepOut)
def interview_prep(
    applicationId: uuid.UUID,
    refresh: bool = Query(default=False),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    pack = get_or_build_interview_prep(db, user, str(applicationId), refresh=refresh)
    return InterviewPrepOut(**pack)
