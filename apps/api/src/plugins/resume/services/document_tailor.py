"""Evidence-grounded resume & cover-letter tailoring pipeline (Plan -> Rewrite -> Verify -> Judge).

Preserves zero-fabrication invariants via ``fact_provenance``, enforces
structural/quality gates via ``document_quality``, scores ATS alignment via
``ats_scorer``, fails open on semantic judge errors/timeouts via
``tailoring_judge``, guards monthly cost caps BEFORE every retry, and supports
deterministic zero-LLM offline fallback plus Privacy Lock enforcement.
"""
from __future__ import annotations

import copy
import difflib
import json
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ....core.fx import FxUnavailable, convert, get_rates
from ....core.llm import LlmRouterError, PrivacyLockError, complete, resolve_task_route
from ....core.observability import get_logger
from ....core.redaction import redact_text
from ....core.security import get_user_settings
from ....core.user_prefs import effective_currency
from ....models.models import AgentRun, Job, JobSkill, Skill
from ....services.matching import (
    canonical_skill,
    detect_language,
    extract_skills_from_text,
)
from .ats_scorer import score_before_after
from .bullet_patcher import BULLET, Block, normalize_block_text
from .document_quality import (
    FORBIDDEN_BUZZWORDS,
    FORBIDDEN_OPENERS,
    RESUME_FORBIDDEN_PHRASES,
    assess_document,
    cover_word_budget,
    remediation_text,
    resume_word_budget,
)
from .fact_provenance import (
    build_ground_corpus,
    cover_content_to_text,
    find_ungrounded_facts,
    flatten_structured_text,
    sanitize_text_injections,
    strip_ungrounded_sentences,
    summarize,
    verify_and_sanitize_resume_content,
)
from .tailoring_blocks import (
    cover_dict_to_markdown,
    cover_paragraph_targets,
    parse_resume_blocks,
    resume_dict_to_markdown,
)
from .tailoring_context import build_tailoring_context, clean_job_description
from .tailoring_judge import JudgeResult, current_judge_threshold, judge_document
from .tailoring_plan import build_allowed_facts, build_tailoring_plan

log = get_logger(__name__)

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "agent" / "prompts"
_MAX_ATTEMPTS = 3  # 1 initial draft + max 2 regenerations when judge < threshold
_ISO2_RE = re.compile(r"^[a-z]{2}$")
RESUME_BASE_TOKENS = 4096
COVER_BASE_TOKENS = 3200
MAX_GENERATION_TOKENS = 32000
MAX_BUDGET_ESCALATIONS = 2


def _adaptive_token_budget(
    master_text: str,
    base_tokens: int,
    *,
    max_cap: int = MAX_GENERATION_TOKENS,
) -> int:
    """Scale token budget to master length with reasoning headroom, clamped to [base, max_cap]."""
    if not master_text or not master_text.strip():
        return base_tokens
    estimated = int(len(master_text.split()) * 1.3)
    scaled = int(estimated * 2.5)
    return max(base_tokens, min(scaled, max_cap))


def _complete_with_budget_escalation(
    db: Session,
    user: Any,
    *,
    task: str,
    prompt: str,
    base_max_tokens: int,
    temperature: float = 0.2,
    pii_values: dict[str, str] | None = None,
    litellm_fn: Any = None,
) -> dict[str, Any]:
    """Call LLM ``complete`` with bounded 2x token escalation on length exhaustion / empty reply."""
    budget = max(512, min(int(base_max_tokens), MAX_GENERATION_TOKENS))
    total_cost_usd = 0.0
    last_resp: dict[str, Any] = {}
    for attempt_idx in range(1 + MAX_BUDGET_ESCALATIONS):
        resp = complete(
            db,
            user,
            task=task,
            prompt=prompt,
            temperature=temperature,
            max_tokens=budget,
            contains_resume=True,
            pii_values=pii_values,
            litellm_fn=litellm_fn,
        )
        total_cost_usd += float(resp.get("costUsd") or 0.0)
        last_resp = dict(resp)
        last_resp["costUsd"] = round(total_cost_usd, 6)
        content = str(resp.get("content") or "").strip()
        finish_reason = str(resp.get("finishReason") or "").lower()
        truncated_json = finish_reason == "length" and (
            not content or (content.lstrip().startswith("{") and not content.rstrip().endswith("}"))
        )
        if content and not truncated_json:
            return last_resp
        if attempt_idx >= MAX_BUDGET_ESCALATIONS:
            return last_resp
        next_budget = min(budget * 2, MAX_GENERATION_TOKENS) if finish_reason == "length" else budget
        if next_budget == budget and content:
            return last_resp
        cap_hit, _ = _route_cap_reached(db, user, task=task)
        if cap_hit:
            return last_resp
        log.warning(
            "tailoring.budget_escalate task=%s attempt=%d finish_reason=%s budget=%d next_budget=%d",
            task,
            attempt_idx + 1,
            finish_reason or "empty",
            budget,
            next_budget,
        )
        budget = next_budget
    return last_resp

_LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "pt": "Portuguese",
    "it": "Italian",
    "nl": "Dutch",
    "ar": "Arabic",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "hi": "Hindi",
}

_LOCALE_COVER_TEMPLATES: dict[str, dict[str, str]] = {
    "en": {
        "greeting": "Dear Hiring Manager,",
        "opening": "My hands-on delivery background aligns directly with the {role} role at {company}.",
        "experience_lead": "Across my recent experience ({roles}), I delivered practical results grounded in {skills}.",
        "fallback_lead": "My background in {skills} positions me to contribute quickly to {company}.",
        "closing": "Thank you for considering my application to {company}.",
        "signoff": "Kind regards,",
    },
    "de": {
        "greeting": "Sehr geehrtes Recruiting-Team,",
        "opening": "Mit großem Interesse bewerbe ich mich auf die Position als {role} bei {company}.",
        "experience_lead": "In meinen bisherigen Stationen ({roles}) habe ich praxisnahe Ergebnisse mit {skills} umgesetzt.",
        "fallback_lead": "Meine fundierte Erfahrung mit {skills} ermöglicht es mir, {company} direkt zu unterstützen.",
        "closing": "Vielen Dank für die Prüfung meiner Bewerbung bei {company}.",
        "signoff": "Mit freundlichen Grüßen,",
    },
    "fr": {
        "greeting": "Madame, Monsieur,",
        "opening": "Je vous adresse ma candidature pour le poste de {role} au sein de {company}.",
        "experience_lead": "Au cours de mes expériences ({roles}), j'ai obtenu des résultats concrets en {skills}.",
        "fallback_lead": "Mon expérience confirmée en {skills} me permet de contribuer rapidement chez {company}.",
        "closing": "Je vous remercie de l'attention portée à ma candidature chez {company}.",
        "signoff": "Cordialement,",
    },
    "es": {
        "greeting": "Estimado equipo de selección,",
        "opening": "Presento mi candidatura para el puesto de {role} en {company}.",
        "experience_lead": "En mi trayectoria reciente ({roles}), he logrado resultados sólidos utilizando {skills}.",
        "fallback_lead": "Mi experiencia comprobada con {skills} me permite aportar valor inmediato a {company}.",
        "closing": "Agradezco su consideración para formar parte de {company}.",
        "signoff": "Atentamente,",
    },
    "ar": {
        "greeting": "تحية طيبة وبعد،",
        "opening": "أتقدم بطلبي للانضمام إلى {company} في وظيفة {role}.",
        "experience_lead": "خلال مسيرتي المهنية ({roles})، قدمت نتائج عملية مرتكزة على {skills}.",
        "fallback_lead": "تؤهلني خبرتي العملية في {skills} للمساهمة الفعالة مع فريق {company}.",
        "closing": "شكراً لاهتمامكم بطلبي للانضمام إلى {company}.",
        "signoff": "مع أطيب التحيات،",
    },
}


def load_prompt_contract(template_name: str) -> str:
    """Read an agent markdown prompt contract (stripping YAML frontmatter)."""
    path = _PROMPTS_DIR / f"{template_name}.md"
    if not path.is_file():
        return ""
    raw = path.read_text(encoding="utf-8")
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            return parts[2].strip()
    return raw.strip()


def _valid_iso2(code: Any) -> str | None:
    val = str(code or "").strip().lower()
    if _ISO2_RE.fullmatch(val):
        return val
    return None


def resolve_target_language(
    language_mode: str | None = "auto",
    *,
    job_language: str | None = None,
    job_text: str = "",
    master_content: dict[str, Any] | None = None,
) -> str:
    """Resolve ISO 639-1 target language from ``language_mode``.

    - ``"job"`` -> ``job.language`` if set, else detected language of job text
    - ``"master"`` -> master resume's ``language`` (or detected language, else ``"en"``)
    - ``"auto"`` -> ``job.language`` if non-empty, else master language, else ``"en"``
    - explicit 2-letter code (e.g. ``"de"``, ``"FR"``) -> normalized lowercase code
    """
    mode = (language_mode or "auto").strip().lower()
    m_data = master_content or {}
    master_lang = _valid_iso2(m_data.get("language"))
    job_lang = _valid_iso2(job_language)

    if mode == "job":
        return job_lang or detect_language(job_text or "")
    if mode == "master":
        if master_lang:
            return master_lang
        master_text = flatten_structured_text(m_data)
        return detect_language(master_text) if master_text.strip() else "en"
    if mode == "auto" or not mode:
        if job_lang:
            return job_lang
        if master_lang:
            return master_lang
        return "en"
    explicit = _valid_iso2(mode)
    return explicit or "en"


def _user_currency_code(db: Session, user: Any) -> str:
    settings = get_user_settings(db, user.id)
    return effective_currency(settings.currency, settings.locale)


def _cost_in_currency(cost_usd: float, target_currency: str) -> tuple[float | None, float | None]:
    """Convert ``cost_usd`` to ``(cost_in_target, cost_aud)`` using core.fx."""
    if cost_usd <= 0:
        return 0.0, 0.0
    ccy = (target_currency or "AUD").strip().upper()
    if ccy == "USD":
        return float(cost_usd), None
    try:
        rates = get_rates("USD")
        in_ccy = convert(cost_usd, "USD", ccy, rates)
        in_aud = convert(cost_usd, "USD", "AUD", rates)
        return in_ccy, in_aud
    except FxUnavailable:
        return None, None


def _record_llm_cost_run(
    db: Session,
    user: Any,
    *,
    kind: str,
    provider: str | None,
    model: str | None,
    cost_usd: float,
    currency: str,
) -> float | None:
    """Persist an ``AgentRun`` ledger row for a tailoring/judge LLM call and return cost in ``currency``."""
    cost_in_ccy, cost_aud = _cost_in_currency(cost_usd, currency)
    now = datetime.now(UTC)
    run = AgentRun(
        id=str(uuid.uuid4()),
        user_id=str(user.id),
        trace_id=str(uuid.uuid4()),
        kind=kind,
        status="succeeded",
        provider=provider,
        model=model,
        cost_usd=cost_usd,
        cost_aud=cost_aud,
        cost_amount=cost_in_ccy,
        cost_currency=currency if cost_in_ccy is not None else None,
        started_at=now,
        ended_at=now,
    )
    db.add(run)
    db.commit()
    return cost_in_ccy if cost_in_ccy is not None else (float(cost_usd) if currency == "USD" else None)


def _route_cap_reached(
    db: Session,
    user: Any,
    *,
    task: str = "tailoring",
    estimated_next_cost: float = 0.0,
) -> tuple[bool, dict[str, Any]]:
    """Return ``(blocked_or_over_cap, route_info)`` BEFORE invoking the LLM."""
    route = resolve_task_route(db, user, task=task)
    status = str(route.get("status") or "")
    reason = str(route.get("blocked_reason") or "").lower()
    if status == "blocked" and ("cost cap" in reason or "exchange rates" in reason):
        return True, route
    cap = route.get("cost_cap")
    spent = route.get("cost_spent")
    if cap is not None and spent is not None:
        if float(spent) >= float(cap):
            return True, route
        if estimated_next_cost > 0 and (float(spent) + float(estimated_next_cost)) > float(cap):
            return True, route
    return False, route


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").strip()
    fence = re.match(r"^```(?:json)?\s*\n?", text, flags=re.IGNORECASE)
    if fence:
        text = text[fence.end():]
    if text.rstrip().endswith("```"):
        text = text.rstrip()[:-3].rstrip()
    return text


def _extract_pii_map(master_content: dict[str, Any], user: Any) -> dict[str, str]:
    values: dict[str, str] = {}
    name = str((master_content or {}).get("name") or getattr(user, "name", "") or "").strip()
    if name:
        values["name"] = name
    email = str((master_content or {}).get("email") or getattr(user, "email", "") or "").strip()
    if email:
        values["email"] = email
    phone = str((master_content or {}).get("phone") or "").strip()
    if phone:
        values["phone"] = phone
    return values


def _build_resume_tailor_prompt(
    *,
    master_content: dict[str, Any],
    job: Job,
    matched: list[str],
    missing: list[str],
    allowed_facts: dict[str, str],
    target_language: str,
    previous_feedback: str = "",
) -> str:
    prompt_contract = load_prompt_contract("tailor-resume")
    lang_label = _LANGUAGE_NAMES.get(target_language, target_language)
    jd_clean = clean_job_description(job.description or "")
    jd_haystack = f"{job.title or ''} {jd_clean} {' '.join(matched)}".lower()
    fact_keys = sorted(allowed_facts.keys())
    fact_keys.sort(
        key=lambda fid: (
            0 if any(tok in jd_haystack for tok in re.findall(r"[a-z0-9]{3,}", str(allowed_facts.get(fid, "")).lower())) else 1,
            fid,
        )
    )
    allowed_json = json.dumps(fact_keys, ensure_ascii=False)
    master_json = json.dumps(master_content or {}, ensure_ascii=False, indent=2)
    master_md_preview = resume_dict_to_markdown(master_content)
    master_words = len(master_md_preview.split())
    w_min, w_max = resume_word_budget(master_md_preview if master_words >= 120 else None)
    banned_list = ", ".join(f'"{p}"' for p in RESUME_FORBIDDEN_PHRASES)
    feedback_section = f"\n\n### REVISION FEEDBACK TO FIX:\n{previous_feedback}\n" if previous_feedback else ""
    return (
        f"{prompt_contract}\n\n"
        f"TARGET ROLE: {job.title}\n"
        f"TARGET COMPANY: {job.company}\n"
        f"OUTPUT LANGUAGE (ISO 639-1): {target_language} ({lang_label})\n\n"
        f"CRAFT & STRUCTURE RULES:\n"
        f"- Summary: 2-3 sentences naming '{job.title}' and '{job.company}', anchored in strongest master qualifications.\n"
        f"- Experience bullets: for each role index, return tailored 'bullets' (past-tense action verbs, <=25 words each, max 5 bullets/role, ordered by relevance to '{job.title}'). Omit 'detail' when returning 'bullets'; return 'detail' only for master roles that have no bullets.\n"
        f"- Skills: return 'skills_order' reordering ONLY existing master skills by relevance to '{job.title}'.\n"
        f"- Length budget: keep total resume length within {w_min}-{w_max} words (master has {master_words} words).\n"
        f"- Banned filler phrases (NEVER use): {banned_list}.\n\n"
        f"LANGUAGE RULE:\n"
        f"- Write tailored summary prose and tailored experience bullets/detail in {lang_label} ({target_language}).\n"
        f"- Preserve factual entities verbatim: employer/company names, dates, numbers, and skill tokens.\n\n"
        f"ANTI-FABRICATION RULE:\n"
        f"- Allowed hard facts from master: {allowed_json}\n"
        f"- Matched skills to highlight: {', '.join(matched) or '(none)'}\n"
        f"- Missing skills (NEVER add to summary/skills/experience): {', '.join(missing) or '(none)'}\n"
        f"{feedback_section}\n"
        f"=== MASTER RESUME JSON ===\n{master_json}\n\n"
        f"=== JOB DESCRIPTION ===\n{jd_clean[:3000]}\n\n"
        f"Return ONLY valid JSON with shape:\n"
        f'{{"summary": "<2-3 sentence tailored summary in {target_language}>", '
        f'"experience": [{{"index": 0, "bullets": ["<tailored past-tense bullet <=25 words>"], '
        f'"detail": "<only for roles with no bullets; never repeat role/company/dates>"}}], '
        f'"highlighted_skills": ["<matched skill from master>"], '
        f'"skills_order": ["<existing master skills reordered by job relevance>"]}}'
    )


def _parse_resume_llm_response(
    raw: str,
    master_content: dict[str, Any],
    *,
    job_title: str,
    matched: list[str],
    missing: list[str],
    target_language: str,
) -> dict[str, Any]:
    cleaned = _strip_json_fences(raw)
    draft = copy.deepcopy(master_content or {})
    draft["tailored_for"] = job_title
    draft["highlighted_skills"] = list(matched)
    draft["gaps"] = list(missing)
    draft["language"] = target_language

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            payload = json.loads(cleaned[start:end + 1])
            if isinstance(payload, dict):
                if isinstance(payload.get("summary"), str) and payload["summary"].strip():
                    draft["summary"] = payload["summary"].strip()
                skills_order = payload.get("skills_order")
                if isinstance(skills_order, list) and isinstance(draft.get("skills"), list):
                    existing_map = {
                        str(s).strip().lower(): str(s).strip()
                        for s in draft["skills"]
                        if str(s).strip()
                    }
                    reordered: list[str] = []
                    seen_sk: set[str] = set()
                    for raw_sk in skills_order:
                        sk_low = str(raw_sk).strip().lower()
                        if sk_low in existing_map and sk_low not in seen_sk:
                            seen_sk.add(sk_low)
                            reordered.append(existing_map[sk_low])
                    if reordered:
                        for orig in draft["skills"]:
                            o_low = str(orig).strip().lower()
                            if o_low and o_low not in seen_sk:
                                seen_sk.add(o_low)
                                reordered.append(str(orig).strip())
                        draft["skills"] = reordered
                exp_updates = payload.get("experience")
                if isinstance(exp_updates, list) and isinstance(draft.get("experience"), list):
                    for pos, upd in enumerate(exp_updates):
                        if not isinstance(upd, dict):
                            continue
                        raw_idx = upd.get("index", pos)
                        idx = raw_idx if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) else pos
                        if 0 <= idx < len(draft["experience"]) and isinstance(draft["experience"][idx], dict):
                            target_entry = draft["experience"][idx]
                            had_bullets = isinstance(target_entry.get("bullets"), list) and bool(target_entry["bullets"])
                            bullets_updated = False
                            if isinstance(upd.get("bullets"), list):
                                b_list: list[str] = []
                                for bi, raw_b in enumerate(upd["bullets"][:5]):
                                    cand_b = str(raw_b).strip()
                                    if not cand_b:
                                        continue
                                    try:
                                        norm_b = normalize_block_text(
                                            Block.make("resume", BULLET, bi, "- item", 0),
                                            cand_b,
                                        )
                                        b_list.append(re.sub(r"^[*\-+]\s+", "", norm_b).strip())
                                    except ValueError:
                                        continue
                                if b_list:
                                    target_entry["bullets"] = b_list
                                    bullets_updated = True
                            if isinstance(upd.get("detail"), str) and upd["detail"].strip():
                                det_clean = upd["detail"].strip()
                                target_entry["detail"] = det_clean
                                # Sync bullets when a model/legacy response supplies only `detail`
                                # for a bulleted master role so PDF/DOCX exports reflect the edit.
                                if had_bullets and not bullets_updated:
                                    split_lines = [
                                        re.sub(r"^[*\-+•]\s+", "", ln.strip()).strip()
                                        for ln in det_clean.splitlines()
                                        if ln.strip()
                                    ]
                                    if split_lines:
                                        target_entry["bullets"] = split_lines[:5]
                        elif idx >= len(draft["experience"]):
                            # Preserve extra entry in pre-verify draft so fact_provenance
                            # explicitly flags and strips hallucinated extra roles.
                            draft["experience"].append(dict(upd))
                return draft
        except (ValueError, TypeError):
            pass

    if cleaned.strip():
        draft["summary"] = cleaned.strip()
    return draft


def _build_cover_tailor_prompt(
    *,
    master_content: dict[str, Any],
    master_cover_content: dict[str, Any] | None,
    job: Job,
    matched: list[str],
    missing: list[str],
    candidate_name: str,
    target_language: str,
    previous_feedback: str = "",
) -> str:
    prompt_contract = load_prompt_contract("tailor-cover-letter")
    lang_label = _LANGUAGE_NAMES.get(target_language, target_language)
    feedback_section = f"\n\n### REVISION FEEDBACK TO FIX:\n{previous_feedback}\n" if previous_feedback else ""
    master_resume_json = json.dumps(master_content or {}, ensure_ascii=False, indent=2)
    master_cover_json = json.dumps(master_cover_content or {}, ensure_ascii=False, indent=2)
    master_cover_txt = cover_content_to_text(master_cover_content) if master_cover_content else ""
    target_total, target_body = cover_paragraph_targets(master_cover_txt)
    master_resume_txt = flatten_structured_text(master_content)
    combined_master_txt = "\n".join(part for part in (master_resume_txt, master_cover_txt) if part)
    # Quality gate budgets against the combined master resume + master cover letter.
    c_min, c_max = cover_word_budget(
        combined_master_txt if len(combined_master_txt.split()) >= 80 else None
    )
    # Steer into the upper half of the gate budget while leaving headroom under the ceiling.
    t_lo = min(c_max - 20, c_min + max(30, int((c_max - c_min) * 0.15)))
    t_hi = max(t_lo, min(c_max - 20, t_lo + 150))
    banned_openers = ", ".join(f'"{p}"' for p in FORBIDDEN_OPENERS)
    banned_buzz = ", ".join(f'"{p}"' for p in FORBIDDEN_BUZZWORDS)
    body_shape = ", ".join(['"..."'] * target_body)
    return (
        f"{prompt_contract}\n\n"
        f"CANDIDATE NAME: {candidate_name}\n"
        f"TARGET ROLE: {job.title}\n"
        f"TARGET COMPANY: {job.company}\n"
        f"OUTPUT LANGUAGE (ISO 639-1): {target_language} ({lang_label})\n\n"
        f"REQUIREMENTS:\n"
        f"- Write greeting, opening, bodyParagraphs (EXACTLY {target_body} body paragraph{'s' if target_body != 1 else ''}), and closing in {lang_label} ({target_language}). The letter MUST contain exactly {target_total} content paragraphs total (1 opening + {target_body} body + 1 closing) — the same paragraph count as the master cover letter; preserve every master paragraph's topic, evidence, and metrics in order and NEVER add or merge paragraphs.\n"
        f"- Length budget (STRICT): {t_lo}-{t_hi} words total across greeting, opening, bodyParagraphs, and closing; anything under {c_min} words is rejected. Each bodyParagraph MUST be 4-6 full sentences (roughly 120-160 words). Count your words before returning; if under {t_lo}, expand grounded evidence from the master documents.\n"
        f"- Opening sentence MUST use the achievement-first formula: [concrete achievement from master] + [maps directly to / aligns with] + exact role '{job.title}' + exact company '{job.company}'.\n"
        f"- Use ONLY grounded employers, roles, years, metrics, and matched skills ({', '.join(matched) or 'none'}).\n"
        f"- NEVER invent missing skills ({', '.join(missing) or 'none'}) or new employers.\n"
        f"- NEVER use banned openers: {banned_openers}.\n"
        f"- NEVER use filler buzzwords: {banned_buzz}.\n"
        f"{feedback_section}\n"
        f"=== MASTER RESUME JSON ===\n{master_resume_json}\n\n"
        f"=== MASTER COVER LETTER (if any) ===\n{master_cover_json}\n\n"
        f"=== JOB DESCRIPTION ===\n{clean_job_description(job.description or '')[:2500]}\n\n"
        f"Return ONLY valid JSON with shape:\n"
        f'{{"greeting": "...", "opening": "...", "bodyParagraphs": [{body_shape}], "closing": "..."}}'
    )


def _merge_paragraphs_to_count(paras: list[str], target: int) -> list[str]:
    """Merge adjacent paragraphs (shortest pair first) until count == target, keeping all text."""
    out = [p.strip() for p in paras if p.strip()]
    if target <= 0:
        return out
    while len(out) > target:
        idx = min(range(len(out) - 1), key=lambda i: len(out[i].split()) + len(out[i + 1].split()))
        out[idx : idx + 2] = [f"{out[idx]} {out[idx + 1]}".strip()]
    return out


def _split_paragraph_text(text: str) -> tuple[str, str] | None:
    """Split one paragraph into two balanced halves at a sentence (or word) boundary."""
    clean = (text or "").strip()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()]
    if len(sents) >= 2:
        mid = len(sents) // 2
        return " ".join(sents[:mid]), " ".join(sents[mid:])
    words = clean.split()
    if len(words) >= 12:
        mid = len(words) // 2
        return " ".join(words[:mid]), " ".join(words[mid:])
    return None


def _split_paragraphs_to_count(paras: list[str], target: int) -> list[str]:
    """Split the longest splittable paragraphs until count == target."""
    out = [p.strip() for p in paras if p.strip()]
    while len(out) < target:
        candidates = [
            (i, len(out[i].split()))
            for i in range(len(out))
            if _split_paragraph_text(out[i]) is not None
        ]
        if not candidates:
            break
        idx = max(candidates, key=lambda pair: pair[1])[0]
        halves = _split_paragraph_text(out[idx])
        if not halves:
            break
        out[idx : idx + 1] = [halves[0], halves[1]]
    return out


def _fit_cover_paragraph_count(
    paras: list[str], target: int, *, fallback: list[str] | None = None
) -> list[str]:
    """Force a cover body to exactly ``target`` paragraphs without dropping text."""
    out = [p.strip() for p in paras if p.strip()]
    target = max(1, target)
    if not out:
        out = [p.strip() for p in (fallback or []) if p.strip()]
    if len(out) > target:
        out = _merge_paragraphs_to_count(out, target)
    if len(out) < target:
        out = _split_paragraphs_to_count(out, target)
    if len(out) < target and fallback:
        seen = {" ".join(p.lower().split()) for p in out}
        for fb in fallback:
            fb_clean = fb.strip()
            canon = " ".join(fb_clean.lower().split())
            if fb_clean and canon not in seen:
                out.append(fb_clean)
                seen.add(canon)
                if len(out) >= target:
                    break
        if len(out) > target:
            out = _merge_paragraphs_to_count(out, target)
        if len(out) < target:
            out = _split_paragraphs_to_count(out, target)
    return out


def _deterministic_cover_content(
    *,
    master_content: dict[str, Any],
    job: Job,
    matched: list[str],
    candidate_name: str,
    target_language: str,
    master_cover_text: str = "",
) -> dict[str, Any]:
    tmpl = _LOCALE_COVER_TEMPLATES.get(target_language, _LOCALE_COVER_TEMPLATES["en"])
    _, target_body = cover_paragraph_targets(master_cover_text)
    role = (job.title or "Role").strip()
    company = (job.company or "Company").strip()
    master = master_content or {}
    raw_skills = master.get("skills") or []
    master_skills = (
        [str(s).strip() for s in raw_skills if str(s).strip()]
        if isinstance(raw_skills, list)
        else []
    )
    skills_pool = matched or master_skills[:6]
    skills_txt = ", ".join(skills_pool) if skills_pool else "core engineering practices"

    exp_heads: list[str] = []
    exp_sections: list[str] = []
    lead_achievement = ""
    for idx, item in enumerate((master.get("experience") or [])[:4]):
        if not isinstance(item, dict):
            continue
        r = str(item.get("role") or item.get("title") or "").strip()
        c = str(item.get("company") or "").strip()
        d = str(item.get("dates") or "").strip()
        if not d:
            start = str(item.get("start") or "").strip()
            end = str(item.get("end") or "").strip()
            if start or end:
                d = f"{start} - {end}".strip(" -")
        if idx < 2:
            if r and c:
                exp_heads.append(f"{r} — {c}")
            elif r or c:
                exp_heads.append(r or c)
        bullets_raw = item.get("bullets")
        bullets: list[str] = []
        if isinstance(bullets_raw, list):
            bullets = [str(b).strip().rstrip(".") for b in bullets_raw if str(b).strip()]
        if not bullets:
            detail = str(item.get("detail") or "").strip()
            if detail:
                bullets = [
                    part.strip().rstrip(".")
                    for part in re.split(r"(?<=[.!?])\s+", detail)
                    if part.strip()
                ]
        if not lead_achievement and bullets:
            lead_achievement = bullets[0]
        head = ""
        if r and c:
            head = f"I worked as {r} at {c}"
        elif r:
            head = f"I worked as {r}"
        elif c:
            head = f"I worked at {c}"
        if head and d:
            head = f"{head} ({d})"
        parts = [f"{head}."] if head else []
        if bullets:
            parts.append(" ".join(f"{b}." for b in bullets[: (3 if head else 2)]))
        if parts:
            exp_sections.append(" ".join(parts))

    summary = str(master.get("summary") or "").strip()
    summary_sents = (
        [s.strip() for s in re.split(r"(?<=[.!?])\s+", summary) if s.strip()]
        if summary
        else []
    )

    if target_language == "en" and lead_achievement:
        opening = f"{lead_achievement} aligns directly with the {role} role at {company}."
    else:
        opening = tmpl["opening"].format(role=role, company=company)

    if exp_heads:
        p1 = tmpl["experience_lead"].format(roles="; ".join(exp_heads), skills=skills_txt)
    else:
        p1 = tmpl["fallback_lead"].format(skills=skills_txt, company=company)

    extras: list[str] = []
    if target_language == "en":
        projects_raw = master.get("projects")
        if isinstance(projects_raw, list):
            for item in projects_raw[:2]:
                if isinstance(item, str) and item.strip():
                    extras.append(item.strip().rstrip(".") + ".")
                elif isinstance(item, dict):
                    name = str(item.get("name") or item.get("title") or "").strip()
                    detail = str(item.get("detail") or item.get("description") or "").strip()
                    if name and detail:
                        extras.append(f"Project work includes {name}: {detail.rstrip('.')}.")
                    elif name or detail:
                        extras.append(f"Project work includes {name or detail.rstrip('.')}.")
        edu_raw = master.get("education")
        if isinstance(edu_raw, list):
            for item in edu_raw[:2]:
                if not isinstance(item, dict):
                    continue
                degree = str(
                    item.get("degree") or item.get("qualification") or item.get("field") or ""
                ).strip()
                inst = str(item.get("institution") or item.get("school") or "").strip()
                year = str(item.get("year") or "").strip()
                txt = " from ".join(part for part in (degree, inst) if part) or inst
                if year and txt:
                    txt = f"{txt} ({year})"
                elif year:
                    txt = year
                if txt:
                    extras.append(f"Education: {txt}.")
        certs_raw = master.get("certifications")
        cert_names: list[str] = []
        if isinstance(certs_raw, list):
            for cert in certs_raw[:5]:
                if isinstance(cert, dict):
                    cname = str(cert.get("name") or cert.get("title") or "").strip()
                    if cname:
                        cert_names.append(cname)
                elif str(cert).strip():
                    cert_names.append(str(cert).strip())
        if cert_names:
            extras.append(f"Certifications include {', '.join(cert_names)}.")
        if master_skills:
            extras.append(f"Core skills include {', '.join(master_skills[:12])}.")

    greeting = tmpl["greeting"]
    closing_core = tmpl["closing"].format(role=role, company=company)
    closing = f"{closing_core}\n\n{tmpl['signoff']}\n{candidate_name}"

    resume_text = flatten_structured_text(master)
    combined = "\n".join(part for part in (resume_text, master_cover_text) if part)
    combined_words = len(combined.split())
    if combined_words >= 80:
        floor, ceiling = cover_word_budget(combined)
    else:
        floor, ceiling = 0, 10**9
    max_words = max(floor, ceiling - 3) if floor else 10**9

    def _words(body_parts: list[str]) -> int:
        full = "\n\n".join([greeting, opening, *body_parts, closing])
        return len(full.split())

    body: list[str] = [p1]
    optional: list[str] = []
    if summary_sents and target_language == "en":
        optional.append(" ".join(summary_sents[:2]))
    if target_language == "en":
        optional.extend(exp_sections)
        optional.extend(extras)
    for block in optional:
        if not block.strip():
            continue
        if _words([*body, block]) <= max_words:
            body.append(block)

    if target_language == "en" and floor and _words(body) < floor:
        banned = tuple(FORBIDDEN_OPENERS) + tuple(FORBIDDEN_BUZZWORDS)
        cover_sents = [
            s.strip()
            for s in re.split(r"(?<=[.!?])\s+|\n+", master_cover_text or "")
            if s.strip()
        ]
        used_low = {" ".join(s.lower().split()) for s in [greeting, opening, *body, closing]}
        top_up: list[str] = []
        for sent in cover_sents:
            clean = sent.lstrip("-*• ").strip()
            if len(clean.split()) < 5 or clean.startswith("#"):
                continue
            low = clean.lower()
            if "@" in clean or "http" in low or "[" in clean or "|" in clean:
                continue
            if any(
                low.startswith(p)
                for p in (
                    "dear ",
                    "hi ",
                    "hello ",
                    "kind regards",
                    "best regards",
                    "warm regards",
                    "sincerely",
                    "regards",
                    "thank you for your consideration",
                )
            ):
                continue
            if any(p in low for p in banned):
                continue
            if " ".join(low.split()) in used_low:
                continue
            if clean[-1] not in ".!?":
                clean = f"{clean}."
            if _words([*body, " ".join([*top_up, clean])]) > max_words:
                continue
            top_up.append(clean)
            used_low.add(" ".join(low.split()))
            if _words([*body, " ".join(top_up)]) >= floor + 3:
                break
        if top_up:
            # Keep the V2 paragraph count intact: fold top-up evidence into existing paragraphs.
            for sent in top_up:
                target_idx = min(range(len(body)), key=lambda i: len(body[i].split()))
                body[target_idx] = f"{body[target_idx]} {sent}".strip()

    if len(body) != target_body:
        body = _fit_cover_paragraph_count(body, target_body)

    full_text = "\n\n".join([greeting, opening, *body, closing])
    return {
        "greeting": greeting,
        "opening": opening,
        "bodyParagraphs": body,
        "closing": closing,
        "text": full_text,
        "language": target_language,
        "atsKeywords": list(matched),
        "tailored_for": role,
        "company": company,
    }


def _top_up_cover_length(
    draft: dict[str, Any],
    *,
    fallback: dict[str, Any],
    master_cover_text: str,
    corpus: str,
    floor: int,
    ceiling: int,
) -> None:
    """Append grounded master evidence when a fast draft undershoots the cover-letter floor."""
    body = [str(p).strip() for p in (draft.get("bodyParagraphs") or []) if str(p).strip()]
    greeting = str(draft.get("greeting") or "")
    opening = str(draft.get("opening") or "")
    closing = str(draft.get("closing") or "")

    def _word_count(paras: list[str]) -> int:
        return len("\n\n".join([greeting, opening, *paras, closing]).split())

    if _word_count(body) >= floor:
        return

    banned = tuple(FORBIDDEN_OPENERS) + tuple(FORBIDDEN_BUZZWORDS)
    existing_canon = [
        " ".join(part.lower().split())
        for part in [greeting, opening, *body, closing]
        if part.strip()
    ]
    existing_words = set(re.findall(r"[a-z0-9]{4,}", " ".join(existing_canon)))

    fallback_paras = [
        str(p).strip() for p in (fallback.get("bodyParagraphs") or []) if str(p).strip()
    ]
    cover_sentences = [
        s.strip().lstrip("-*• ").strip()
        for s in re.split(r"(?<=[.!?])\s+|\n+", master_cover_text or "")
        if s.strip()
    ]
    cover_chunks: list[str] = []
    buf: list[str] = []
    for sent in cover_sentences:
        low = sent.lower()
        skip = (
            len(sent.split()) < 5
            or sent.startswith("#")
            or "@" in sent
            or "http" in low
            or "[" in sent
            or "|" in sent
            or any(
                low.startswith(p)
                for p in (
                    "dear ",
                    "hi ",
                    "hello ",
                    "kind regards",
                    "best regards",
                    "warm regards",
                    "sincerely",
                    "regards",
                    "thank you for your consideration",
                )
            )
            or any(p in low for p in banned)
        )
        if skip:
            if buf:
                cover_chunks.append(" ".join(buf))
                buf = []
            continue
        buf.append(sent if sent[-1] in ".!?" else f"{sent}.")
        if sum(len(s.split()) for s in buf) >= 35:
            cover_chunks.append(" ".join(buf))
            buf = []
    if buf:
        cover_chunks.append(" ".join(buf))

    candidates = [*fallback_paras[1:], *cover_chunks, *fallback_paras[:1]]
    for attempt in (1, 2):
        for block in candidates:
            clean = block.strip()
            if not clean or len(clean.split()) < 6:
                continue
            low = clean.lower()
            if any(p in low for p in banned):
                continue
            canon = " ".join(low.split())
            if any(canon[:80] in ex or ex[:80] in canon for ex in existing_canon):
                continue
            if any(
                difflib.SequenceMatcher(None, canon, ex).ratio() >= 0.85
                for ex in existing_canon
            ):
                continue
            block_words = set(re.findall(r"[a-z0-9]{4,}", low))
            if (
                attempt == 1
                and block_words
                and len(block_words & existing_words) / len(block_words) > 0.6
            ):
                continue
            grounded, stripped = strip_ungrounded_sentences(
                clean, corpus, fallback="", target_language="en"
            )
            if stripped or not grounded or len(grounded.split()) < 6:
                continue
            if not body:
                trial = [grounded]
            else:
                # Fold into the shortest existing paragraph so the paragraph count stays exact.
                target_idx = min(range(len(body)), key=lambda i: len(body[i].split()))
                trial = list(body)
                trial[target_idx] = f"{trial[target_idx]} {grounded}".strip()
            trial_words = _word_count(trial)
            if trial_words > ceiling:
                continue
            body = trial
            existing_canon.append(" ".join(grounded.lower().split()))
            existing_words |= block_words
            if trial_words >= floor:
                draft["bodyParagraphs"] = body
                return
        if _word_count(body) >= floor:
            break

    draft["bodyParagraphs"] = body


def _parse_and_sanitize_cover(
    raw: str,
    *,
    master_content: dict[str, Any],
    master_cover_text: str = "",
    job: Job,
    matched: list[str],
    candidate_name: str,
    target_language: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    fallback = _deterministic_cover_content(
        master_content=master_content,
        job=job,
        matched=matched,
        candidate_name=candidate_name,
        target_language=target_language,
        master_cover_text=master_cover_text,
    )
    cleaned = _strip_json_fences(raw)
    draft = copy.deepcopy(fallback)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    parsed_ok = False
    if start != -1 and end > start:
        try:
            payload = json.loads(cleaned[start:end + 1])
            if isinstance(payload, dict):
                if isinstance(payload.get("greeting"), str) and payload["greeting"].strip():
                    draft["greeting"] = payload["greeting"].strip()
                if isinstance(payload.get("opening"), str) and payload["opening"].strip():
                    draft["opening"] = payload["opening"].strip()
                if isinstance(payload.get("bodyParagraphs"), list):
                    paras = [str(p).strip() for p in payload["bodyParagraphs"] if str(p).strip()]
                    if paras:
                        draft["bodyParagraphs"] = paras
                if isinstance(payload.get("closing"), str) and payload["closing"].strip():
                    draft["closing"] = payload["closing"].strip()
                parsed_ok = True
        except (ValueError, TypeError):
            parsed_ok = False

    if not parsed_ok and cleaned.strip():
        paras = [p.strip() for p in re.split(r"\n\s*\n", cleaned) if p.strip()]
        if paras:
            draft["opening"] = paras[0]
            if len(paras) > 1:
                draft["bodyParagraphs"] = paras[1:-1] if len(paras) > 2 else [paras[1]]

    # Fill accidental placeholder tokens deterministically before provenance verify.
    for key in ("opening", "closing"):
        val = str(draft.get(key) or "")
        val = val.replace("[company name]", job.company).replace("[Company Name]", job.company)
        val = val.replace("[job title]", job.title).replace("[Job Title]", job.title)
        draft[key] = val

    corpus = build_ground_corpus(
        master_resume=flatten_structured_text(master_content),
        master_cover=master_cover_text,
        job_title=job.title,
        job_company=job.company,
        profile={"name": candidate_name},
    )
    flagged: list[dict[str, Any]] = []

    clean_greeting, greeting_flags = strip_ungrounded_sentences(
        draft["greeting"], corpus, fallback=fallback["greeting"], target_language=target_language
    )
    draft["greeting"] = clean_greeting or fallback["greeting"]
    for item in greeting_flags:
        flagged.append({"section": "greeting", **item})

    clean_opening, stripped_open = strip_ungrounded_sentences(
        draft["opening"],
        corpus,
        fallback=fallback["opening"],
        target_language=target_language,
        allow_target_role_in_opening=True,
    )
    draft["opening"] = clean_opening
    for item in stripped_open:
        flagged.append({"section": "opening", **item})

    clean_paras: list[str] = []
    for idx, para in enumerate(draft.get("bodyParagraphs") or []):
        cp, stripped_p = strip_ungrounded_sentences(
            para, corpus, fallback="", target_language=target_language
        )
        for item in stripped_p:
            flagged.append({"section": f"bodyParagraphs[{idx}]", **item})
        if cp:
            clean_paras.append(cp)
    draft["bodyParagraphs"] = clean_paras or list(fallback["bodyParagraphs"])

    clean_closing, stripped_close = strip_ungrounded_sentences(
        draft["closing"], corpus, fallback=fallback["closing"], target_language=target_language
    )
    draft["closing"] = clean_closing
    for item in stripped_close:
        flagged.append({"section": "closing", **item})

    # Re-sanitize greeting/opening/bodyParagraphs/closing for residual injection artifacts.
    for fld in ("greeting", "opening", "closing"):
        val_clean, extra_inj = sanitize_text_injections(str(draft.get(fld) or ""))
        draft[fld] = val_clean or fallback[fld]
        for item in extra_inj:
            flagged.append({"section": fld, **item})

    post_paras: list[str] = []
    for idx, para in enumerate(draft.get("bodyParagraphs") or []):
        p_clean, extra_inj = sanitize_text_injections(str(para or ""))
        for item in extra_inj:
            flagged.append({"section": f"bodyParagraphs[{idx}]", **item})
        if p_clean:
            post_paras.append(p_clean)
    draft["bodyParagraphs"] = post_paras or list(fallback["bodyParagraphs"])

    _, target_body = cover_paragraph_targets(master_cover_text)
    draft["bodyParagraphs"] = _fit_cover_paragraph_count(
        draft["bodyParagraphs"],
        target_body,
        fallback=list(fallback["bodyParagraphs"]),
    )

    # Ensure exact company + role appear in opening for cover quality gates.
    opening_low = draft["opening"].lower()
    if job.company.lower() not in opening_low or job.title.lower() not in opening_low:
        draft["opening"] = f"{fallback['opening']} {draft['opening']}".strip()

    combined_master_txt = "\n".join(
        part for part in (flatten_structured_text(master_content), master_cover_text) if part
    )
    if target_language == "en" and len(combined_master_txt.split()) >= 80:
        floor, ceiling = cover_word_budget(combined_master_txt)
        _top_up_cover_length(
            draft,
            fallback=fallback,
            master_cover_text=master_cover_text,
            corpus=corpus,
            floor=floor,
            ceiling=ceiling,
        )

    draft["text"] = "\n\n".join(
        [draft["greeting"], draft["opening"], *draft["bodyParagraphs"], draft["closing"]]
    )
    draft["language"] = target_language
    draft["atsKeywords"] = list(matched)

    merged_prov = _audit_cover_provenance(draft, corpus, target_language=target_language)

    grounding_report = {
        "grounded": merged_prov["total"] == 0,
        "strippedCount": len(flagged),
        "flaggedCount": len(flagged),
        "flaggedClaims": flagged,
        "ungrounded": merged_prov,
        "summary": (
            f"Stripped {len(flagged)} ungrounded claim(s); {summarize(merged_prov)}"
            if flagged
            else summarize(merged_prov)
        ),
    }
    return draft, grounding_report


def _audit_cover_provenance(
    cover_content: dict[str, Any],
    corpus: str,
    *,
    target_language: str = "en",
) -> dict[str, Any]:
    """Audit cover letter provenance: opening allows framed target role; body/closing stay strict."""
    open_prov = find_ungrounded_facts(
        str(cover_content.get("opening") or ""),
        corpus,
        target_language=target_language,
        allow_target_role_in_opening=True,
    )
    body_prov = find_ungrounded_facts(
        "\n\n".join(
            [
                str(cover_content.get("greeting") or ""),
                *(str(p) for p in (cover_content.get("bodyParagraphs") or [])),
                str(cover_content.get("closing") or ""),
            ]
        ),
        corpus,
        target_language=target_language,
        allow_target_role_in_opening=False,
    )
    merged: dict[str, Any] = {}
    total = 0
    for key in (
        "technologies",
        "years",
        "numbers",
        "employers",
        "entities",
        "credentials_and_titles",
        "obfuscated",
    ):
        vals = sorted(set(open_prov.get(key, [])) | set(body_prov.get(key, [])))
        merged[key] = vals
        total += len(vals)
    merged["total"] = total
    return merged


def _deterministic_resume_content(
    master_content: dict[str, Any],
    *,
    job: Job,
    matched: list[str],
    missing: list[str],
    target_language: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tailored = copy.deepcopy(master_content or {})
    tailored["tailored_for"] = job.title
    tailored["highlighted_skills"] = list(matched)
    tailored["gaps"] = list(missing)
    tailored["language"] = target_language
    diff: list[dict[str, Any]] = []
    if matched:
        diff.append({"field": "highlighted_skills", "before": "", "after": ", ".join(matched)})
    if missing:
        diff.append({"field": "gaps", "before": "", "after": ", ".join(missing)})
    return tailored, diff


def _build_diff_vs_master(
    master_content: dict[str, Any],
    tailored_content: dict[str, Any],
    *,
    matched: list[str],
    missing: list[str],
) -> list[dict[str, Any]]:
    diff: list[dict[str, Any]] = []
    if matched:
        diff.append({"field": "highlighted_skills", "before": "", "after": ", ".join(matched)})
    if missing:
        diff.append({"field": "gaps", "before": "", "after": ", ".join(missing)})

    old_sum = str((master_content or {}).get("summary") or "")
    new_sum = str((tailored_content or {}).get("summary") or "")
    if new_sum and new_sum != old_sum:
        diff.append({"field": "summary", "before": old_sum, "after": new_sum})

    m_exp = (master_content or {}).get("experience") or []
    t_exp = (tailored_content or {}).get("experience") or []
    for idx, m_item in enumerate(m_exp):
        if idx < len(t_exp) and isinstance(m_item, dict) and isinstance(t_exp[idx], dict):
            old_det = str(m_item.get("detail") or "")
            new_det = str(t_exp[idx].get("detail") or "")
            if new_det and new_det != old_det:
                diff.append({"field": f"experience[{idx}].detail", "before": old_det, "after": new_det})
            old_b = [str(b) for b in (m_item.get("bullets") or []) if str(b).strip()]
            new_b = [str(b) for b in (t_exp[idx].get("bullets") or []) if str(b).strip()]
            if new_b and new_b != old_b:
                diff.append({
                    "field": f"experience[{idx}].bullets",
                    "before": "\n".join(old_b),
                    "after": "\n".join(new_b),
                })
    old_sk = [str(s) for s in ((master_content or {}).get("skills") or []) if str(s).strip()]
    new_sk = [str(s) for s in ((tailored_content or {}).get("skills") or []) if str(s).strip()]
    if new_sk and new_sk != old_sk:
        diff.append({"field": "skills", "before": ", ".join(old_sk), "after": ", ".join(new_sk)})
    return diff


def job_required_skills(db: Session, job: Job) -> list[str]:
    req = [
        r[0]
        for r in db.query(Skill.name)
        .join(JobSkill, JobSkill.skill_id == Skill.id)
        .filter(JobSkill.job_id == job.id)
        .all()
    ]
    if req:
        return [canonical_skill(s) for s in req]
    return extract_skills_from_text(f"{job.title} {job.description or ''}")


def _grounded_evidence_percent(
    ats_breakdown: Any,
    matched: list[str],
    required: list[str],
    grounding_report: dict[str, Any] | None = None,
) -> float | None:
    """Compute genuine grounded requirement coverage percentage (0..100), or None when unmeasured."""
    _ = ats_breakdown
    if not required:
        return None
    ungrounded_techs: set[str] = set()
    if isinstance(grounding_report, dict):
        raw_ungrounded = grounding_report.get("ungrounded") or {}
        if isinstance(raw_ungrounded, dict):
            ungrounded_techs = {
                str(t).strip().lower() for t in (raw_ungrounded.get("technologies") or [])
            }
    verified_matched = [
        s for s in matched if str(s).strip().lower() not in ungrounded_techs
    ]
    pct = (len(verified_matched) / len(required)) * 100.0
    return round(max(0.0, min(100.0, pct)), 1)


def run_resume_tailor_pipeline(
    db: Session,
    user: Any,
    job: Job,
    master_content: dict[str, Any],
    *,
    language_mode: str = "auto",
    litellm_fn: Any = None,
) -> Iterator[dict[str, Any]]:
    """Generator running Plan -> Rewrite -> Verify -> Judge for a resume."""
    req = job_required_skills(db, job)
    master_text = flatten_structured_text(master_content)
    ctx = build_tailoring_context(master_text, job.title, job.company, job.description)
    master_lower = master_text.lower()
    matched = [s for s in req if s in master_lower]
    missing = [s for s in req if s not in master_lower]

    target_language = resolve_target_language(
        language_mode,
        job_language=getattr(job, "language", None),
        job_text=f"{job.title or ''} {ctx.cleaned_description}",
        master_content=master_content,
    )

    master_md = resume_dict_to_markdown(master_content)
    blocks = parse_resume_blocks(master_md)
    allowed_facts = build_allowed_facts(master_text)
    plan_summary = build_tailoring_plan(
        master_text=master_text,
        blocks=blocks,
        matched_skills=matched,
        missing_skills=missing,
        target_role=job.title,
        target_company=job.company,
        target_language=target_language,
    )

    yield {
        "stage": "plan",
        "status": "completed",
        "detail": f"Planned tailoring in {target_language} ({len(matched)} matched, {len(missing)} gaps).",
        "progress": 20,
        "language": target_language,
        "plan": plan_summary,
        "sourceFingerprint": ctx.source_fingerprint,
        "incompleteReasons": list(ctx.incomplete_reasons),
    }

    route = resolve_task_route(db, user, task="tailoring")
    route_status = str(route.get("status") or "")
    route_reason = str(route.get("blocked_reason") or "")
    offline_or_locked = route_status == "not_configured" or bool(route.get("privacy_locked"))
    initially_capped = route_status == "blocked" and (
        "cost cap" in route_reason.lower() or "exchange rates" in route_reason.lower()
    )

    currency = _user_currency_code(db, user)
    pii_values = _extract_pii_map(master_content, user)

    if offline_or_locked or initially_capped or route_status == "blocked":
        det_content, diff = _deterministic_resume_content(
            master_content,
            job=job,
            matched=matched,
            missing=missing,
            target_language=target_language,
        )
        sanitized, grounding_report = verify_and_sanitize_resume_content(
            det_content,
            master_content,
            target_company=job.company,
            target_role=job.title,
            target_language=target_language,
        )
        cand_md = resume_dict_to_markdown(sanitized)
        b_ats, a_ats, ats_rep = score_before_after(
            master_content, sanitized, {"title": job.title, "description": ctx.cleaned_description, "required_skills": req}
        )
        quality = assess_document(
            document_type="resume",
            candidate_text=cand_md,
            master_text=master_md,
            target_company=job.company,
            target_role=job.title,
            evidence_score=_grounded_evidence_percent(ats_rep, matched, req, grounding_report),
            evidence_scale="percent",
            target_language=target_language,
        )
        judge_status = "skipped_cap_reached" if initially_capped else "deterministic"
        judge_feedback: dict[str, Any] = {
            "status": judge_status,
            "score": None,
            "issues": [],
            "reason": route_reason or "deterministic fallback (offline or privacy-locked)",
            "provider": route.get("provider"),
            "model": route.get("model"),
        }
        yield {
            "stage": "verify",
            "status": "completed",
            "detail": "Verified deterministic fallback against master resume.",
            "progress": 85,
        }
        yield {
            "stage": "complete",
            "status": "completed",
            "detail": "Tailored resume ready.",
            "progress": 100,
            "result": {
                "content": sanitized,
                "diff_vs_master": diff,
                "ats_score": a_ats,
                "atsBefore": b_ats,
                "atsAfter": a_ats,
                "atsReport": {
                    "requiredPresent": ats_rep.required_present,
                    "requiredMissing": ats_rep.required_missing,
                    "similarityHints": ats_rep.similarity_hints,
                },
                "matched": matched,
                "missing": missing,
                "gaps": missing,
                "language": target_language,
                "judgeScore": None,
                "judgeStatus": judge_status,
                "judgeFeedback": judge_feedback,
                "groundingReport": grounding_report,
                "qualityReport": quality.to_manifest(),
                "plan": plan_summary,
                "sourceFingerprint": ctx.source_fingerprint,
                "incompleteReasons": list(ctx.incomplete_reasons),
                "attempts": 0,
            },
        }
        return

    threshold = current_judge_threshold()
    previous_feedback = ""
    best: dict[str, Any] | None = None
    attempts_run = 0
    final_judge_status = "deterministic"

    for attempt in range(1, _MAX_ATTEMPTS + 1):
        attempts_run = attempt
        yield {
            "stage": "rewrite",
            "status": "running",
            "detail": f"Drafting tailored resume (attempt {attempt}/{_MAX_ATTEMPTS}) in {target_language}…",
            "progress": min(75, 30 + (attempt - 1) * 15),
            "attempt": attempt,
        }
        prompt = _build_resume_tailor_prompt(
            master_content=master_content,
            job=job,
            matched=matched,
            missing=missing,
            allowed_facts=allowed_facts,
            target_language=target_language,
            previous_feedback=previous_feedback,
        )
        attempt_cost_ccy = 0.0
        resume_budget = _adaptive_token_budget(master_md, RESUME_BASE_TOKENS)
        try:
            resp = _complete_with_budget_escalation(
                db,
                user,
                task="tailoring",
                prompt=prompt,
                temperature=0.2,
                base_max_tokens=resume_budget,
                pii_values=pii_values,
                litellm_fn=litellm_fn,
            )
        except (PrivacyLockError, LlmRouterError, RuntimeError, ValueError, TypeError, TimeoutError, OSError) as exc:
            log.warning("tailoring.resume llm_failed attempt=%d err=%s", attempt, type(exc).__name__)
            err_msg = redact_text(str(exc)).lower()
            if "cost cap" in err_msg:
                final_judge_status = "skipped_cap_reached"
            break

        gen_cost_usd = float(resp.get("costUsd") or 0.0)
        recorded = _record_llm_cost_run(
            db,
            user,
            kind="tailoring",
            provider=resp.get("provider"),
            model=resp.get("model"),
            cost_usd=gen_cost_usd,
            currency=currency,
        )
        if recorded is not None:
            attempt_cost_ccy += recorded

        raw_draft = _parse_resume_llm_response(
            str(resp.get("content") or ""),
            master_content,
            job_title=job.title,
            matched=matched,
            missing=missing,
            target_language=target_language,
        )
        sanitized, grounding_report = verify_and_sanitize_resume_content(
            raw_draft,
            master_content,
            target_company=job.company,
            target_role=job.title,
            target_language=target_language,
        )
        cand_md = resume_dict_to_markdown(sanitized)
        b_ats, a_ats, ats_rep = score_before_after(
            master_content, sanitized, {"title": job.title, "description": ctx.cleaned_description, "required_skills": req}
        )
        quality = assess_document(
            document_type="resume",
            candidate_text=cand_md,
            master_text=master_md,
            target_company=job.company,
            target_role=job.title,
            evidence_score=_grounded_evidence_percent(ats_rep, matched, req, grounding_report),
            evidence_scale="percent",
            target_language=target_language,
        )
        diff = _build_diff_vs_master(master_content, sanitized, matched=matched, missing=missing)

        yield {
            "stage": "verify",
            "status": "completed",
            "detail": (
                f"Provenance check: {grounding_report['summary']}; "
                f"ATS {b_ats} -> {a_ats}."
            ),
            "progress": min(85, 45 + (attempt - 1) * 15),
            "attempt": attempt,
            "groundingReport": grounding_report,
        }

        if not quality.publishable:
            judge_res = JudgeResult(
                threshold=threshold,
                status="skipped_quality_gate",
                verdict="fail",
                issues=[i.message for i in quality.hard_issues[:5]],
            )
        else:
            yield {
                "stage": "judge",
                "status": "running",
                "detail": f"Evaluating tailored resume quality (attempt {attempt}/{_MAX_ATTEMPTS})…",
                "progress": min(92, 55 + (attempt - 1) * 15),
                "attempt": attempt,
            }
            judge_res = judge_document(
                db,
                user,
                document_type="resume",
                candidate_text=cand_md,
                master_text=master_md,
                target_company=job.company,
                target_role=job.title,
                job_description=ctx.cleaned_description,
                target_language=target_language,
                threshold=threshold,
                litellm_fn=litellm_fn,
            )
            if not judge_res.parse_failed or judge_res.cost_usd > 0:
                j_recorded = _record_llm_cost_run(
                    db,
                    user,
                    kind="judge",
                    provider=judge_res.provider,
                    model=judge_res.model,
                    cost_usd=float(judge_res.cost_usd or 0.0),
                    currency=currency,
                )
                if j_recorded is not None:
                    attempt_cost_ccy += j_recorded

        cand_bundle = {
            "content": sanitized,
            "diff_vs_master": diff,
            "ats_score": a_ats,
            "atsBefore": b_ats,
            "atsAfter": a_ats,
            "atsReport": {
                "requiredPresent": ats_rep.required_present,
                "requiredMissing": ats_rep.required_missing,
                "similarityHints": ats_rep.similarity_hints,
            },
            "matched": matched,
            "missing": missing,
            "gaps": missing,
            "language": target_language,
            "judgeScore": round(judge_res.score) if judge_res.score is not None else None,
            "judgeStatus": judge_res.status,
            "judgeFeedback": judge_res.to_dict(),
            "groundingReport": grounding_report,
            "qualityReport": quality.to_manifest(),
            "plan": plan_summary,
            "sourceFingerprint": ctx.source_fingerprint,
            "incompleteReasons": list(ctx.incomplete_reasons),
            "attempts": attempt,
        }

        rank_tuple = (
            1 if quality.publishable else 0,
            -int(grounding_report["strippedCount"]),
            float(judge_res.score if judge_res.score is not None else threshold),
        )
        if best is None or rank_tuple > best["_rank"]:
            best = {**cand_bundle, "_rank": rank_tuple}

        final_judge_status = judge_res.status

        # Fail-open on judge unavailable/timeout or passing score
        if judge_res.status == "skipped_unavailable" and quality.publishable:
            break
        if judge_res.passed and quality.publishable:
            break
        if attempt >= _MAX_ATTEMPTS:
            break

        # Cost-cap guard BEFORE next regeneration attempt
        cap_hit, _next_route = _route_cap_reached(
            db, user, task="tailoring", estimated_next_cost=attempt_cost_ccy
        )
        if cap_hit:
            final_judge_status = "skipped_cap_reached"
            best["judgeStatus"] = "skipped_cap_reached"
            best["judgeFeedback"] = {**best["judgeFeedback"], "status": "skipped_cap_reached"}
            break

        feedback_bits = list(judge_res.issues or [])
        rem = remediation_text(quality)
        if rem:
            feedback_bits.append(rem)
        previous_feedback = "\n".join(f"- {b}" for b in feedback_bits)

    if best is None:
        det_content, diff = _deterministic_resume_content(
            master_content,
            job=job,
            matched=matched,
            missing=missing,
            target_language=target_language,
        )
        sanitized, grounding_report = verify_and_sanitize_resume_content(
            det_content,
            master_content,
            target_company=job.company,
            target_role=job.title,
            target_language=target_language,
        )
        cand_md = resume_dict_to_markdown(sanitized)
        b_ats, a_ats, ats_rep = score_before_after(
            master_content, sanitized, {"title": job.title, "description": ctx.cleaned_description, "required_skills": req}
        )
        quality = assess_document(
            document_type="resume",
            candidate_text=cand_md,
            master_text=master_md,
            target_company=job.company,
            target_role=job.title,
            evidence_score=_grounded_evidence_percent(ats_rep, matched, req, grounding_report),
            evidence_scale="percent",
            target_language=target_language,
        )
        best = {
            "content": sanitized,
            "diff_vs_master": diff,
            "ats_score": a_ats,
            "atsBefore": b_ats,
            "atsAfter": a_ats,
            "atsReport": {
                "requiredPresent": ats_rep.required_present,
                "requiredMissing": ats_rep.required_missing,
                "similarityHints": ats_rep.similarity_hints,
            },
            "matched": matched,
            "missing": missing,
            "gaps": missing,
            "language": target_language,
            "judgeScore": None,
            "judgeStatus": final_judge_status,
            "judgeFeedback": {"status": final_judge_status, "score": None, "issues": []},
            "groundingReport": grounding_report,
            "qualityReport": quality.to_manifest(),
            "plan": plan_summary,
            "sourceFingerprint": ctx.source_fingerprint,
            "incompleteReasons": list(ctx.incomplete_reasons),
            "attempts": 0,
        }
    else:
        best.pop("_rank", None)
        best["attempts"] = attempts_run

    yield {
        "stage": "complete",
        "status": "completed",
        "detail": "Resume tailoring completed.",
        "progress": 100,
        "result": best,
    }


def run_cover_letter_tailor_pipeline(
    db: Session,
    user: Any,
    job: Job,
    master_content: dict[str, Any],
    *,
    master_cover_content: dict[str, Any] | None = None,
    language_mode: str = "auto",
    litellm_fn: Any = None,
) -> dict[str, Any]:
    """Run Plan -> Rewrite -> Verify -> Judge for a job-tailored cover letter."""
    req = job_required_skills(db, job)
    master_text = flatten_structured_text(master_content)
    master_cover_text = cover_content_to_text(master_cover_content) if master_cover_content else ""
    combined_master_text = "\n".join(part for part in (master_text, master_cover_text) if part)
    ctx = build_tailoring_context(combined_master_text, job.title, job.company, job.description)
    master_lower = combined_master_text.lower()
    matched = [s for s in req if s in master_lower]
    missing = [s for s in req if s not in master_lower]

    target_language = resolve_target_language(
        language_mode,
        job_language=getattr(job, "language", None),
        job_text=f"{job.title or ''} {ctx.cleaned_description}",
        master_content=master_content,
    )
    candidate_name = str(
        (master_content or {}).get("name") or getattr(user, "name", "") or "Candidate"
    ).strip()

    route = resolve_task_route(db, user, task="tailoring")
    route_status = str(route.get("status") or "")
    route_reason = str(route.get("blocked_reason") or "")
    offline_or_locked = route_status == "not_configured" or bool(route.get("privacy_locked"))
    initially_capped = route_status == "blocked" and (
        "cost cap" in route_reason.lower() or "exchange rates" in route_reason.lower()
    )

    if offline_or_locked or initially_capped or route_status == "blocked":
        det_cover = _deterministic_cover_content(
            master_content=master_content,
            job=job,
            matched=matched,
            candidate_name=candidate_name,
            target_language=target_language,
            master_cover_text=master_cover_text,
        )
        cover_md = cover_dict_to_markdown(det_cover, candidate_name=candidate_name)
        corpus = build_ground_corpus(
            master_resume=master_text,
            master_cover=master_cover_text,
            job_title=job.title,
            job_company=job.company,
            profile={"name": candidate_name},
        )
        prov = _audit_cover_provenance(det_cover, corpus, target_language=target_language)
        grounding_report = {
            "grounded": prov["total"] == 0,
            "strippedCount": 0,
            "flaggedCount": 0,
            "flaggedClaims": [],
            "ungrounded": prov,
            "summary": summarize(prov),
        }
        quality = assess_document(
            document_type="cover",
            candidate_text=cover_md,
            master_text=combined_master_text,
            target_company=job.company,
            target_role=job.title,
            evidence_score=_grounded_evidence_percent(None, matched, req, grounding_report),
            evidence_scale="percent",
            target_language=target_language,
        )
        judge_status = "skipped_cap_reached" if initially_capped else "deterministic"
        return {
            "content": det_cover,
            "language": target_language,
            "judgeScore": None,
            "judgeStatus": judge_status,
            "judgeFeedback": {"status": judge_status, "score": None, "issues": [], "reason": route_reason or "deterministic"},
            "groundingReport": grounding_report,
            "qualityReport": quality.to_manifest(),
            "matched": matched,
            "missing": missing,
            "sourceFingerprint": ctx.source_fingerprint,
            "incompleteReasons": list(ctx.incomplete_reasons),
            "attempts": 0,
        }

    currency = _user_currency_code(db, user)
    pii_values = _extract_pii_map(master_content, user)
    threshold = current_judge_threshold()
    previous_feedback = ""
    best: dict[str, Any] | None = None
    attempts_run = 0
    final_judge_status = "deterministic"

    for attempt in range(1, _MAX_ATTEMPTS + 1):
        attempts_run = attempt
        prompt = _build_cover_tailor_prompt(
            master_content=master_content,
            master_cover_content=master_cover_content,
            job=job,
            matched=matched,
            missing=missing,
            candidate_name=candidate_name,
            target_language=target_language,
            previous_feedback=previous_feedback,
        )
        attempt_cost_ccy = 0.0
        cover_budget = _adaptive_token_budget(master_cover_text or master_text, COVER_BASE_TOKENS)
        try:
            resp = _complete_with_budget_escalation(
                db,
                user,
                task="tailoring",
                prompt=prompt,
                temperature=0.2,
                base_max_tokens=cover_budget,
                pii_values=pii_values,
                litellm_fn=litellm_fn,
            )
        except (PrivacyLockError, LlmRouterError, RuntimeError, ValueError, TypeError, TimeoutError, OSError) as exc:
            log.warning("tailoring.cover llm_failed attempt=%d err=%s", attempt, type(exc).__name__)
            if "cost cap" in redact_text(str(exc)).lower():
                final_judge_status = "skipped_cap_reached"
            break

        gen_cost_usd = float(resp.get("costUsd") or 0.0)
        rec = _record_llm_cost_run(
            db,
            user,
            kind="tailoring",
            provider=resp.get("provider"),
            model=resp.get("model"),
            cost_usd=gen_cost_usd,
            currency=currency,
        )
        if rec is not None:
            attempt_cost_ccy += rec

        draft_cover, grounding_report = _parse_and_sanitize_cover(
            str(resp.get("content") or ""),
            master_content=master_content,
            master_cover_text=master_cover_text,
            job=job,
            matched=matched,
            candidate_name=candidate_name,
            target_language=target_language,
        )
        cover_md = cover_dict_to_markdown(draft_cover, candidate_name=candidate_name)
        quality = assess_document(
            document_type="cover",
            candidate_text=cover_md,
            master_text=combined_master_text,
            target_company=job.company,
            target_role=job.title,
            evidence_score=_grounded_evidence_percent(None, matched, req, grounding_report),
            evidence_scale="percent",
            target_language=target_language,
        )

        if not quality.publishable:
            judge_res = JudgeResult(
                threshold=threshold,
                status="skipped_quality_gate",
                verdict="fail",
                issues=[i.message for i in quality.hard_issues[:5]],
            )
        else:
            judge_res = judge_document(
                db,
                user,
                document_type="cover",
                candidate_text=cover_md,
                master_text=master_text,
                target_company=job.company,
                target_role=job.title,
                job_description=ctx.cleaned_description,
                target_language=target_language,
                threshold=threshold,
                litellm_fn=litellm_fn,
            )
            if not judge_res.parse_failed or judge_res.cost_usd > 0:
                j_rec = _record_llm_cost_run(
                    db,
                    user,
                    kind="judge",
                    provider=judge_res.provider,
                    model=judge_res.model,
                    cost_usd=float(judge_res.cost_usd or 0.0),
                    currency=currency,
                )
                if j_rec is not None:
                    attempt_cost_ccy += j_rec

        cand = {
            "content": draft_cover,
            "language": target_language,
            "judgeScore": round(judge_res.score) if judge_res.score is not None else None,
            "judgeStatus": judge_res.status,
            "judgeFeedback": judge_res.to_dict(),
            "groundingReport": grounding_report,
            "qualityReport": quality.to_manifest(),
            "matched": matched,
            "missing": missing,
            "sourceFingerprint": ctx.source_fingerprint,
            "incompleteReasons": list(ctx.incomplete_reasons),
            "attempts": attempt,
        }
        rank_tuple = (
            1 if quality.publishable else 0,
            -int(grounding_report["strippedCount"]),
            float(judge_res.score if judge_res.score is not None else threshold),
        )
        if best is None or rank_tuple > best["_rank"]:
            best = {**cand, "_rank": rank_tuple}

        final_judge_status = judge_res.status
        if judge_res.status == "skipped_unavailable" and quality.publishable:
            break
        if judge_res.passed and quality.publishable:
            break
        if attempt >= _MAX_ATTEMPTS:
            break

        cap_hit, _ = _route_cap_reached(db, user, task="tailoring", estimated_next_cost=attempt_cost_ccy)
        if cap_hit:
            final_judge_status = "skipped_cap_reached"
            best["judgeStatus"] = "skipped_cap_reached"
            best["judgeFeedback"] = {**best["judgeFeedback"], "status": "skipped_cap_reached"}
            break

        feedback_bits = list(judge_res.issues or [])
        rem = remediation_text(quality)
        if rem:
            feedback_bits.append(rem)
        previous_feedback = "\n".join(f"- {b}" for b in feedback_bits)

    if best is None:
        det_cover = _deterministic_cover_content(
            master_content=master_content,
            job=job,
            matched=matched,
            candidate_name=candidate_name,
            target_language=target_language,
            master_cover_text=master_cover_text,
        )
        cover_md = cover_dict_to_markdown(det_cover, candidate_name=candidate_name)
        corpus = build_ground_corpus(
            master_resume=master_text,
            master_cover=master_cover_text,
            job_title=job.title,
            job_company=job.company,
            profile={"name": candidate_name},
        )
        prov = _audit_cover_provenance(det_cover, corpus, target_language=target_language)
        grounding_report = {
            "grounded": prov["total"] == 0,
            "strippedCount": 0,
            "flaggedCount": 0,
            "flaggedClaims": [],
            "ungrounded": prov,
            "summary": summarize(prov),
        }
        quality = assess_document(
            document_type="cover",
            candidate_text=cover_md,
            master_text=combined_master_text,
            target_company=job.company,
            target_role=job.title,
            evidence_score=_grounded_evidence_percent(None, matched, req, grounding_report),
            evidence_scale="percent",
            target_language=target_language,
        )
        return {
            "content": det_cover,
            "language": target_language,
            "judgeScore": None,
            "judgeStatus": final_judge_status,
            "judgeFeedback": {"status": final_judge_status, "score": None, "issues": []},
            "groundingReport": grounding_report,
            "qualityReport": quality.to_manifest(),
            "matched": matched,
            "missing": missing,
            "sourceFingerprint": ctx.source_fingerprint,
            "incompleteReasons": list(ctx.incomplete_reasons),
            "attempts": 0,
        }

    best.pop("_rank", None)
    best["attempts"] = attempts_run
    return best
