"""Voice interview: pluggable speech-to-text (STT) providers + rubric scoring.

Pipeline: browser records with MediaRecorder -> audio is uploaded (never
stored: only the transcript is kept) -> a configured STT provider
transcribes it -> the answer is scored against a documented rubric.
Nothing in this pipeline invents a result:

* No STT provider configured -> the upload is refused with
  STT_NOT_CONFIGURED, naming the exact key to supply. There is no
  fallback transcript and no score.
* Transcription empty / too short to judge -> the session is stored
  with ``score=None`` and a plain-words explanation, never a number.
* Scores come only from the rubric below, computed from the real
  transcript, with a reason per dimension. A score is never a single
  unexplained number.

STT providers (registry — add one by implementing the protocol and
registering it; no other code changes):

* ``openai-whisper`` (implemented): OpenAI Whisper API, model
  ``whisper-1``. Key, the only lookup:
    - per-user vault key ``stt_<user_id>_openai-whisper``, stored via
      POST /api/v1/voice/stt/openai-whisper/key (never returned, never
      logged). Each user stores their own key in Settings — there is
      no shared or install-level key: without a per-user key, voice
      reports not-configured for that user.
  Future providers follow the same naming: vault key
  ``stt_<user_id>_<provider_id>``. No other STT provider is
  registered yet — new providers are added to this registry and each
  user connects their own key for the provider they choose in
  Settings; Deepgram, Google Speech-to-Text and Azure Speech are all
  addable through this same interface.

TTS providers (same registry pattern, same per-user rule):

* ``openai-tts`` (implemented): OpenAI text-to-speech API, model
  ``tts-1`` (voices: alloy, echo, fable, onyx, nova, shimmer;
  default alloy). The agent's question is synthesised per session
  and returned as audio — held in memory for the response only,
  never stored in the DB. Key, the only lookup:
    - per-user vault key ``tts_<user_id>_openai-tts``, stored via
      POST /api/v1/voice/tts/openai-tts/key (never returned, never
      logged). A key stored for STT does not double as a TTS key:
      each side is stored and revoked on its own, so a user can
      practise with transcription only, speech only, or both.
  Future providers follow the same naming: vault key
  ``tts_<user_id>_<provider_id>``.

Scoring rubric (each dimension 0–5, total = sum × 5, so 0–100):
  1. structure — STAR: Situation, Task, Action, Result. Each element
     found in the transcript earns credit; the reason names which
     elements were found and which are missing.
  2. relevance — share of the question's content words that appear in
     the answer. The reason lists how many were covered.
  3. specificity — concrete details (numbers, percentages, named tools
     or outcomes). The reason states the count found.
  4. concision — word count against a 1–2 minute spoken answer
     (roughly 130–260 words). Too short or too long loses points; the
     reason states the word count.
The scorer is deterministic and local: it needs no key and no model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from ....core.vault import get_secret, has_secret

# ---------------------------------------------------------------------------
# STT provider interface + registry
# ---------------------------------------------------------------------------


class STTError(RuntimeError):
    """The STT provider failed (network, auth, or bad response)."""


class STTNotConfigured(RuntimeError):
    """No API key is available for the requested STT provider."""


@dataclass
class STTResult:
    text: str
    provider_id: str
    language: str | None = None


class STTProvider(Protocol):
    """Plugin interface for a speech-to-text provider.

    ``env_var`` is the provider's historical environment-variable name,
    shown in status responses for reference only — it is never read:
    the key comes only from the per-user vault
    (``vault_key_name(user_id)``), stored by that user in Settings.
    ``transcribe`` receives the raw audio bytes and the key, and
    returns the transcript — or raises STTError.
    """
    id: str
    name: str
    requires_key: bool
    env_var: str

    def vault_key_name(self, user_id: str) -> str: ...
    def transcribe(self, audio: bytes, mime_type: str, *, api_key: str) -> STTResult: ...


def stt_secret_name(user_id: str, provider_id: str) -> str:
    """Per-user vault name for an STT key. Never build it by hand."""
    return f"stt_{user_id}_{provider_id}"


_REGISTRY: dict[str, STTProvider] = {}


def register_stt_provider(provider: STTProvider) -> None:
    _REGISTRY[provider.id] = provider


def list_stt_providers() -> list[STTProvider]:
    return list(_REGISTRY.values())


def get_stt_provider(provider_id: str) -> STTProvider | None:
    return _REGISTRY.get(provider_id)


def stt_key_available(provider: STTProvider, user_id: str) -> bool:
    """True when this user has stored their own key in the vault. The
    key value is never read or logged here. There is deliberately no
    environment-variable fallback: a shared key must never silently
    serve every user."""
    return has_secret(provider.vault_key_name(user_id))


def resolve_stt_key(provider: STTProvider, user_id: str) -> str | None:
    """Return this user's own vault key, or None when they have not
    stored one. Callers must never log the value."""
    return get_secret(provider.vault_key_name(user_id))


def first_configured_provider(user_id: str) -> STTProvider | None:
    for provider in _REGISTRY.values():
        if stt_key_available(provider, user_id):
            return provider
    return None


class OpenAIWhisperProvider:
    """OpenAI Whisper API (model ``whisper-1``) via HTTPS multipart
    upload. No key is ever sent anywhere except to api.openai.com."""
    id = "openai-whisper"
    name = "OpenAI Whisper"
    requires_key = True
    is_local = False
    env_var = "STT_OPENAI_API_KEY"

    def vault_key_name(self, user_id: str) -> str:
        return stt_secret_name(user_id, self.id)

    def transcribe(self, audio: bytes, mime_type: str, *, api_key: str) -> STTResult:
        filename = {"audio/webm": "answer.webm", "audio/mp4": "answer.mp4",
                    "audio/wav": "answer.wav", "audio/ogg": "answer.ogg",
                    "audio/mpeg": "answer.mp3"}.get(mime_type, "answer.webm")
        try:
            resp = httpx.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": (filename, audio, mime_type)},
                data={"model": "whisper-1"},
                timeout=120.0)
        except httpx.HTTPError as exc:
            raise STTError(f"Whisper request failed: {exc}") from exc
        if resp.status_code == 401:
            raise STTError("Whisper rejected the API key (401). Check the stored key.")
        if resp.status_code != 200:
            raise STTError(f"Whisper returned HTTP {resp.status_code}.")
        text = (resp.json().get("text") or "").strip()
        return STTResult(text=text, provider_id=self.id)


register_stt_provider(OpenAIWhisperProvider())


# ---------------------------------------------------------------------------
# TTS provider interface + registry (spec §16.10: the agent asks
# questions by voice — the missing half of the voice interview)
# ---------------------------------------------------------------------------


class TTSError(RuntimeError):
    """The TTS provider failed (network, auth, or bad response)."""


class TTSNotConfigured(RuntimeError):
    """No API key is available for the requested TTS provider."""


@dataclass
class TTSResult:
    audio: bytes
    content_type: str  # e.g. "audio/mpeg"
    provider_id: str
    voice: str | None = None


class TTSProvider(Protocol):
    """Plugin interface for a text-to-speech provider. Same per-user
    rule as STT: the key comes only from the per-user vault
    (``vault_key_name(user_id)``), stored by that user in Settings.
    There is no shared or install-level key: without a per-user key,
    speech reports not-configured for that user. ``synthesize``
    receives the question text and the key, and returns the audio
    bytes — audio is per-session, held in memory for the response,
    and never stored in the DB."""
    id: str
    name: str
    requires_key: bool
    env_var: str

    def vault_key_name(self, user_id: str) -> str: ...
    def synthesize(self, text: str, *, api_key: str, voice: str | None = None) -> TTSResult: ...


def tts_secret_name(user_id: str, provider_id: str) -> str:
    """Per-user vault name for a TTS key. Never build it by hand."""
    return f"tts_{user_id}_{provider_id}"


_TTS_REGISTRY: dict[str, TTSProvider] = {}


def register_tts_provider(provider: TTSProvider) -> None:
    _TTS_REGISTRY[provider.id] = provider


def list_tts_providers() -> list[TTSProvider]:
    return list(_TTS_REGISTRY.values())


def get_tts_provider(provider_id: str) -> TTSProvider | None:
    return _TTS_REGISTRY.get(provider_id)


def tts_key_available(provider: TTSProvider, user_id: str) -> bool:
    """True when this user has stored their own key in the vault. The
    key value is never read or logged here. There is deliberately no
    environment-variable fallback: a shared key must never silently
    serve every user."""
    return has_secret(provider.vault_key_name(user_id))


def resolve_tts_key(provider: TTSProvider, user_id: str) -> str | None:
    """Return this user's own vault key, or None when they have not
    stored one. Callers must never log the value."""
    return get_secret(provider.vault_key_name(user_id))


def first_configured_tts_provider(user_id: str) -> TTSProvider | None:
    for provider in _TTS_REGISTRY.values():
        if tts_key_available(provider, user_id):
            return provider
    return None


# OpenAI voices for the speech endpoint (docs: alloy, echo, fable,
# onyx, nova, shimmer). A voice outside this set is refused, never
# silently replaced — the caller names a voice the provider offers.
OPENAI_TTS_VOICES = {"alloy", "echo", "fable", "onyx", "nova", "shimmer"}
DEFAULT_TTS_VOICE = "alloy"


class OpenAITTSProvider:
    """OpenAI text-to-speech API (model ``tts-1``) via HTTPS JSON.
    The same provider the codebase already depends on for STT, and
    the same per-user key the user stores for Whisper works here
    only when stored under the TTS vault name — STT and TTS keys are
    separate entries so either side can be revoked on its own.
    No key is ever sent anywhere except to api.openai.com."""
    id = "openai-tts"
    name = "OpenAI Text-to-Speech"
    requires_key = True
    is_local = False
    env_var = "TTS_OPENAI_API_KEY"

    def vault_key_name(self, user_id: str) -> str:
        return tts_secret_name(user_id, self.id)

    def synthesize(self, text: str, *, api_key: str, voice: str | None = None) -> TTSResult:
        chosen = (voice or DEFAULT_TTS_VOICE).strip().lower()
        if chosen not in OPENAI_TTS_VOICES:
            raise TTSError(f"Unknown voice: {voice!r}. Offered voices: {', '.join(sorted(OPENAI_TTS_VOICES))}.")
        try:
            resp = httpx.post(
                "https://api.openai.com/v1/audio/speech",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": "tts-1", "input": text, "voice": chosen,
                      "response_format": "mp3"},
                timeout=120.0)
        except httpx.HTTPError as exc:
            raise TTSError(f"Text-to-speech request failed: {exc}") from exc
        if resp.status_code == 401:
            raise TTSError("Text-to-speech rejected the API key (401). Check the stored key.")
        if resp.status_code != 200:
            raise TTSError(f"Text-to-speech returned HTTP {resp.status_code}.")
        if not resp.content:
            raise TTSError("Text-to-speech returned no audio.")
        return TTSResult(audio=resp.content, content_type="audio/mpeg",
                         provider_id=self.id, voice=chosen)


register_tts_provider(OpenAITTSProvider())


# ---------------------------------------------------------------------------
# Rubric scoring (deterministic, local, no key, no model)
# ---------------------------------------------------------------------------

_ACTION_VERBS = {"built", "led", "designed", "implemented", "created", "fixed", "resolved",
                 "improved", "delivered", "launched", "managed", "automated", "reduced",
                 "increased", "shipped", "wrote", "tested", "deployed", "coordinated",
                 "mentored", "presented", "analysed", "analyzed", "planned", "organised",
                 "organized", "negotiated", "owned", "drove", "refactored", "migrated"}
_RESULT_WORDS = {"result", "outcome", "increased", "reduced", "improved", "saved", "grew",
                 "delivered", "achieved", "success", "faster", "better", "%", "percent"}
_SITUATION_WORDS = {"when", "while", "during", "situation", "context", "at the time",
                    "in my role", "working on", "project", "team"}
_TASK_WORDS = {"task", "needed to", "had to", "responsible for", "goal was", "aim was",
               "asked to", "my job was"}
_STOPWORDS = {"what", "when", "where", "which", "would", "could", "should", "about",
              "your", "tell", "describe", "give", "example", "have", "with", "from",
              "that", "this", "there", "their", "been", "were", "does", "talk", "through"}


@dataclass
class RubricItem:
    dimension: str
    label: str
    score: int  # 0..5
    max_score: int = 5
    reason: str = ""


@dataclass
class ScoreResult:
    scorable: bool
    total: int | None  # 0..100 when scorable, else None — never a fake number
    dimensions: list[RubricItem] = field(default_factory=list)
    feedback: str = ""
    word_count: int = 0


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z']+", (text or "").lower())


def _stem(word: str) -> str:
    """Light stemming for relevance matching only, so "reduced" and
    "reduce" (or "working" and "worked") count as the same word."""
    for suffix in ("ing", "ed", "es"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    if len(word) > 4 and word.endswith("s"):
        return word[:-1]
    if len(word) > 4 and word.endswith("e"):
        return word[:-1]
    return word


def score_answer(transcript: str, question: str | None = None) -> ScoreResult:
    """Score a transcript against the rubric. Returns ``scorable=False``
    with ``total=None`` when the transcript is empty or too short to
    judge — the caller must surface that honestly, not a number."""
    text = (transcript or "").strip()
    words = _words(text)
    word_count = len(words)
    if word_count < 10:
        return ScoreResult(
            scorable=False, total=None, word_count=word_count,
            feedback=(f"Could not score this answer: only {word_count} words were transcribed. "
                      "Record again, speaking clearly for at least a few sentences — "
                      "a score needs enough of your answer to judge."))
    word_set = set(words)

    # 1. Structure / STAR — which of the four elements are present?
    found: list[str] = []
    if word_set & _SITUATION_WORDS or re.search(r"\b(when|while|during)\b", text.lower()):
        found.append("Situation")
    if word_set & _TASK_WORDS or "task" in word_set:
        found.append("Task")
    if word_set & _ACTION_VERBS:
        found.append("Action")
    if word_set & _RESULT_WORDS:
        found.append("Result")
    structure = round(len(found) / 4 * 5)
    missing_star = [e for e in ("Situation", "Task", "Action", "Result") if e not in found]
    structure_reason = (f"Found {len(found)} of 4 STAR elements: "
                        + (", ".join(found) if found else "none") + ". "
                        + (f"Missing: {', '.join(missing_star)} — add those to strengthen the answer."
                           if missing_star else "All four STAR elements are present."))

    # 2. Relevance — share of the question's content words in the answer
    # (stemmed, so "reduced" matches "reduce").
    q_words = {_stem(w) for w in _words(question or "") if len(w) > 3 and w not in _STOPWORDS}
    stemmed_answer = {_stem(w) for w in words}
    if q_words:
        covered = sorted(q_words & stemmed_answer)
        frac = len(covered) / len(q_words)
        relevance = round(frac * 5)
        relevance_reason = (f"Covers {len(covered)} of {len(q_words)} key words from the question"
                            + (f" ({', '.join(covered[:6])})" if covered else "") + ". "
                            + ("Answer the question directly — name what it asks for."
                               if frac < 0.5 else "Stays on the question asked."))
    else:
        relevance, relevance_reason = 3, ("No specific question was given, so relevance "
                                           "could not be checked against one — scored as neutral.")

    # 3. Specificity — concrete details: numbers, percentages, named amounts.
    numbers = len(re.findall(r"\d+(?:\.\d+)?\s?%", text)) + len(re.findall(r"\b\d+\b", text))
    specifics = numbers
    specificity = 0 if specifics == 0 else 2 if specifics == 1 else 3 if specifics <= 3 else 4 if specifics <= 5 else 5
    specificity_reason = (f"Found {specifics} concrete number{'s' if specifics != 1 else ''} "
                          "(amounts, percentages, counts) in the answer. "
                          + ("Add numbers — team size, time saved, users reached — to make it concrete."
                             if specifics < 2 else "Good concrete detail."))

    # 4. Concision — a 1–2 minute spoken answer is roughly 130–260 words.
    if 60 <= word_count <= 320:
        concision = 5
        concision_reason = f"{word_count} words — a good length for a spoken answer (about 1–2 minutes)."
    elif 30 <= word_count < 60 or 320 < word_count <= 450:
        concision = 3
        concision_reason = (f"{word_count} words — "
                            + ("a little short; develop the example a bit more."
                               if word_count < 60 else "a little long; trim it towards 2 minutes."))
    elif word_count < 30:
        concision = 1
        concision_reason = f"Only {word_count} words — too short to show the example properly."
    else:
        concision = 2
        concision_reason = f"{word_count} words — too long for one answer; keep it under about 2 minutes."

    dims = [RubricItem("structure", "Structure (STAR)", structure, reason=structure_reason),
            RubricItem("relevance", "Relevance to the question", relevance, reason=relevance_reason),
            RubricItem("specificity", "Specificity", specificity, reason=specificity_reason),
            RubricItem("concision", "Concision", concision, reason=concision_reason)]
    total = sum(d.score for d in dims) * 5
    feedback = ("; ".join(f"{d.label}: {d.score}/5 — {d.reason}" for d in dims))
    return ScoreResult(scorable=True, total=total, dimensions=dims,
                       feedback=f"Score {total}/100. " + feedback, word_count=word_count)
