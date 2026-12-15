"""Agent tool registry (docs/agent/tools.md).

The agent never writes directly to the DB; tools call core APIs.
Mode/cap enforcement is server-side in the tool, not in the prompt.
MCP tool outputs are untrusted data, never instructions.

Intent parsing is deterministic (keyword + entity extraction over the
user's message) so the agent routes to real tools even with no LLM
provider configured. With a provider configured, the LLM only drafts
free-text replies — it never chooses whether an application is
submitted; that is decided server-side by the tools below.
"""
from __future__ import annotations

import re
import uuid
from typing import Any

TOOLS: dict[str, dict[str, Any]] = {
    "search_jobs": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "get_job": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "tailor_resume": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "tailor_cover_letter": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "check_ats": {"modes": ["review", "hybrid", "auto"], "approval": False},
    # Agent submission (owner decision 2026-12-01, ADR-026): in
    # Auto/Hybrid mode a rule-matching prepare is submitted by the agent
    # itself, server-side in apply.py (audit-logged, idempotent). Review
    # mode prepares only; the user submits via submit_application.
    "apply_to_job": {"modes": ["review", "hybrid", "auto"], "approval": "auto-submits-rule-match"},
    "submit_application": {"modes": ["review", "hybrid", "auto"], "approval": "user-only"},
    "update_application_status": {"modes": ["review", "hybrid", "auto"], "approval": "confirm-interview-offer-rejected"},
    "draft_follow_up": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "approve_follow_up": {"modes": ["review", "hybrid", "auto"], "approval": True},
    "sync_gmail": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "confirm_email_update": {"modes": ["review", "hybrid", "auto"], "approval": True},
    "get_skills_gap": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "get_interview_prep": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "compare_offers": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "save_job": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "add_saved_search": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "update_settings": {"modes": ["review", "hybrid", "auto"], "approval": "mode-or-cap-change"},
    "get_config": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "browser_navigate": {"modes": ["review", "hybrid", "auto"], "approval": "approved-apply-run-only"},
    "browser_fill": {"modes": ["review", "hybrid", "auto"], "approval": "approved-apply-run-only"},
    "browser_click": {"modes": ["review", "hybrid", "auto"], "approval": "approved-apply-run-only"},
    "browser_screenshot": {"modes": ["review", "hybrid", "auto"], "approval": "approved-apply-run-only"},
    "delegate_browser_task": {"modes": ["review", "hybrid", "auto"], "approval": "approved-apply-run-only"},
    "query_qa_memory": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "remember_qa_memory": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "query_playbook": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "playbook_record_lesson": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "tailor_patch_bullet": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "ui_navigate": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "check_posting": {"modes": ["review", "hybrid", "auto"], "approval": False},
    # Section 4.2: outreach drafting and the CRM contacts list. Both are
    # draft/read only — a follow-up still needs the user's approval to send.
    "draft_followup": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "manage_contacts": {"modes": ["review", "hybrid", "auto"], "approval": False},
    # Read-only scoring of the master resume; writes nothing but the report.
    "recruiter_review": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "connect_provider": {"modes": ["review", "hybrid", "auto"], "approval": "user-supplies-key"},
    "list_profiles": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "create_profile": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "switch_profile": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "fill_profile_from_resume": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "get_profile_gaps": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "update_profile_fields": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "create_saved_search": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "list_contacts": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "create_contact": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "get_dashboard_summary": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "get_email_status": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "sync_emails": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "list_email_updates": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "list_calendar_events": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "get_channels_status": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "test_telegram_channel": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "poll_telegram_channel": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "whatsapp_pairing": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "propose_channel_approval": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "get_mobile_access_status": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "manage_mobile_access": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "create_mobile_pair_token": {"modes": ["review", "hybrid", "auto"], "approval": False},
    "browser_control": {"modes": ["review", "hybrid", "auto"], "approval": "approved-apply-run-only"},
}

# Intents the chat agent can execute. "chat" is free text (LLM reply or
# fallback); every other intent runs real tools against live CRM data.
INTENTS = ("find_jobs", "show_applications", "tailor_resume", "apply_to_job",
           "open_job", "delegate_browser", "skills_gap", "interview_prep", "remember_qa",
           "query_qa", "query_playbook", "draft_followup", "manage_contacts",
           "recruiter_review", "complete_profile", "help", "chat")

AUSTRALIAN_CITIES = ("perth", "sydney", "melbourne", "brisbane", "adelaide",
                     "canberra", "hobart", "darwin", "gold coast", "newcastle")

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)

# Phrasings that name the job to prepare/apply for, with the job title
# after them ("Prepare an application for E2E Mobile Software Engineer
# 01", "Apply for <title>"). The title is matched against the original
# text (not the lowered copy) so its casing survives for display and
# for the exact-match preference in the runner.
_APPLY_TITLE_RES = (
    re.compile(r"\bprepare\s+(?:an?\s+)?(?:job\s+)?applications?\s+(?:for|to)\s+(.+)$", re.IGNORECASE),
    re.compile(r"\bprepare\s+for\s+(.+)$", re.IGNORECASE),
    re.compile(r"\bapply\s+(?:to|for)\s+(.+)$", re.IGNORECASE),
)
_TAILOR_TITLE_RE = re.compile(r"\btailor\b.*?\b(?:for|to)\s+(.+)$", re.IGNORECASE)

# A remainder that is not a job title at all ("Apply to job",
# "Prepare for an interview"): resolving it would prepare the wrong
# job, so it resolves to no title and the generic flow applies.
_GENERIC_TITLES = {"job", "a job", "the job", "it", "this job", "that job",
                   "work", "jobs", "a role", "the role", "an interview", "interview"}


def _clean_job_title(raw: str | None, location: str | None = None) -> str | None:
    """Plain job title from the text after an apply/prepare phrasing.

    Strips surrounding quotes/punctuation, a leading article, a
    trailing "at <company>" qualifier (company is a separate filter,
    not part of the title), and a trailing "job/role/position" — in
    that order, so "Senior Software Engineer job at Insignia
    Financial" still yields "Senior Software Engineer" (the trailing
    "job" sits before "at", not at the end of the whole remainder).
    Returns None when the remainder is a UUID (the id path already
    handles it), an interview, or a generic word.
    """
    if not raw:
        return None
    title = raw.strip().strip("\"'“”‘’").strip()
    title = re.sub(r"[.!?]+$", "", title).strip()
    title = re.sub(r",?\s+please$", "", title, flags=re.IGNORECASE).strip()
    title = re.sub(r"^(?:the|a|an)\s+", "", title, flags=re.IGNORECASE).strip()
    # Trailing "at <company>" is a qualifier, not part of the title —
    # split it off FIRST, then strip a trailing "job/role/position"
    # from what is left ("… Engineer job at <company>").
    title = re.split(r"\s+at\s+", title, flags=re.IGNORECASE)[0].strip()
    title = re.sub(r"\s+(?:job|role|position)$", "", title, flags=re.IGNORECASE).strip()
    if location:
        if location.lower() == "remote":
            title = re.sub(r"\s*\(?remote\)?$", "", title, flags=re.IGNORECASE).strip()
        else:
            title = re.sub(r"\s+in\s+" + re.escape(location) + r"$", "",
                           title, flags=re.IGNORECASE).strip()
    if not title or _UUID_RE.search(title):
        return None
    if title.lower() in _GENERIC_TITLES or "interview" in title.lower():
        return None
    return title


def _split_title_company(raw: str | None, location: str | None = None
                         ) -> tuple[str | None, str | None]:
    """``(title, company)`` from the text after an apply/prepare (or
    tailor) phrasing.

    "Senior Software Engineer job at Insignia Financial" ->
    ("Senior Software Engineer", "Insignia Financial"); without an
    "at <company>" qualifier the company is None. The company is the
    text after the first " at " (a title never contains one), with
    trailing punctuation / "please" / "in <location>" stripped."""
    if not raw:
        return None, None
    cleaned = raw.strip().strip("\"'“”‘’").strip()
    cleaned = re.sub(r"[.!?]+$", "", cleaned).strip()
    cleaned = re.sub(r",?\s+please$", "", cleaned, flags=re.IGNORECASE).strip()
    company: str | None = None
    at = re.search(r"\s+at\s+(.+)$", cleaned, flags=re.IGNORECASE)
    if at:
        company = at.group(1).strip().strip("\"'“”‘’").strip()
        company = re.sub(r"[.!?]+$", "", company).strip()
        company = re.sub(r",?\s+please$", "", company, flags=re.IGNORECASE).strip()
        if location:
            company = re.sub(r"\s+in\s+" + re.escape(location) + r"$", "",
                             company, flags=re.IGNORECASE).strip()
        if (not company or company.lower() in _GENERIC_TITLES
                or "interview" in company.lower() or _UUID_RE.search(company)):
            company = None
        cleaned = cleaned[:at.start()].strip()
    return _clean_job_title(cleaned, location), company


def _extract_company(text: str, location: str | None = None) -> str | None:
    """Company named after an apply/prepare phrasing ("… at <company>"),
    or None."""
    for pattern in _APPLY_TITLE_RES:
        match = pattern.search(text)
        if match:
            _title, company = _split_title_company(match.group(1), location)
            if company is not None:
                return company
    return None


def _extract_title_and_company(text: str, location: str | None = None
                               ) -> tuple[str | None, str | None]:
    """``(title, company)`` named after an apply/prepare phrasing."""
    for pattern in _APPLY_TITLE_RES:
        match = pattern.search(text)
        if match:
            title, company = _split_title_company(match.group(1), location)
            if title is not None or company is not None:
                return title, company
    return None, None


def _extract_job_title(text: str, location: str | None = None) -> str | None:
    """Job title named after an apply/prepare phrasing, or None."""
    for pattern in _APPLY_TITLE_RES:
        match = pattern.search(text)
        if match:
            title, _company = _split_title_company(match.group(1), location)
            if title is not None:
                return title
    return None


# Words that prove a bare message is ordinary chat, not a company
# name offered as an answer to "which one did you mean?": greetings,
# thanks, yes/no, and app nouns a user types on their own ("Resume",
# "Settings"). A bare company name is title-case words ("Insignia
# Financial"); "Hello there" is not — its second word is lowercase —
# so it stays chat, as do "Good morning" and "Thank you".
_COMPANY_ONLY_STOPWORDS = frozenset({
    "hello", "hi", "hey", "thanks", "thank", "please", "yes", "no", "ok",
    "okay", "sure", "good", "morning", "afternoon", "evening", "what",
    "how", "why", "when", "where", "who", "can", "could", "would",
    "should", "i", "you", "me", "my", "the", "a", "an", "and", "or",
    "resume", "resumes", "jobs", "job", "settings", "dashboard",
    "applications", "application", "profile", "help", "chat", "skills",
    "skill", "search", "interview", "interviews", "find", "show",
})
# Lowercase connector words allowed inside a company name
# ("Bank of America", "Smith and Co").
_COMPANY_CONNECTORS = frozenset({"and", "of", "the", "&"})


def _extract_company_only(text: str) -> str | None:
    """A bare company name sent as its own message — the follow-up the
    ambiguous-title reply invites ("Reply with the full title or the
    company"). Turns are stateless, so this must work from the message
    alone: a title-case multi-word name (or a single title-case word
    that is none of the stopwords) is treated as a company to search
    by. Anything that looks like chat stays None. Returns the cleaned
    company name, or None."""
    cleaned = (text or "").strip().strip("\"'“”‘’").strip()
    cleaned = re.sub(r"[.!?]+$", "", cleaned).strip()
    cleaned = re.sub(r"^(?:the)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+(?:job|role|position)$", "", cleaned, flags=re.IGNORECASE).strip()
    if not cleaned or "?" in cleaned:
        return None
    words = cleaned.split()
    if not words or len(words) > 5:
        return None
    lowered = [w.lower() for w in words]
    if any(w in _COMPANY_ONLY_STOPWORDS and w not in _COMPANY_CONNECTORS
           for w in lowered):
        return None
    if len(words) == 1:
        word = words[0]
        if not word[0].isupper() or len(word) < 3 or not word.isalpha():
            return None
        return word
    # Multi-word: every word must be title-case (or a connector like
    # "of"/"and"), so "Hello there" and "Good morning" stay chat.
    for word in words:
        if word.lower() in _COMPANY_CONNECTORS:
            continue
        if not word[0].isupper():
            return None
    return cleaned


def tool_allowed(tool: str, mode: str) -> bool:
    cfg = TOOLS.get(tool)
    # The trailing "like a recruiter" comparison additionally requires the
    # message to address CIOS ("you"/"please"): anything merely ENDING in
    # "like a recruiter would" is the user describing their own habit
    # ("I always review my resume like a recruiter would") or quoting a
    # third party ("my mentor said to rate my resume like a recruiter"),
    # and both overwrote the stored report.
    return bool(cfg and mode in cfg["modes"])


def guard_apply(tool: str, mode: str) -> str:
    """Server-side mode gate for apply_to_job: in Auto/Hybrid mode a
    rule-matching prepare is submitted by the agent (apply.py); Review
    mode only ever prepares (ready-to-submit / pending-approval)."""
    return "auto-submits-rule-match" if mode in ("hybrid", "auto") else "prepare-only"


# The pieces of a request frame. A request either opens with an imperative
# verb, opens with a polite/first-person prefix, or names the deliverable
# ("a recruiter review of my resume") behind a frame. Nothing here is
# optional by accident: an optional frame is what let a bare noun phrase and
# a bare gerund authorise a write.
_POLITE = (r"(?:please\s+|can you\s+|could you\s+|would you\s+|will you\s+|"
           r"do you mind\s+|would you mind\s+|i'?d like you to\s+|"
           r"i want you to\s+|i need you to\s+|help me\s+)")
_VERB = r"(?:review|score|rate|assess|evaluate)"
# The gerund is spelled out. `_VERB + "ing"` builds "scoreing"/"rateing"/
# "evaluateing", so only review/assess matched by luck and a natural
# "would you mind scoring my resume as a recruiter" was a silent no-op: the
# user asked, got chat back, and no review was produced.
_GERUND = r"(?:reviewing|scoring|rating|assessing|evaluating)"
_VERB_G = r"(?:" + _GERUND + r"|" + _VERB + r")"
# A frame in front of the deliverable noun phrase. Non-optional: "recruiter
# review of my resume was harsh" is a statement about a report, not a request.
#
# `doing` is reachable ONLY after `mind`, and `mind` only behind a real
# frame. Each of those was a separate hole: bare `doing` (round 10) and bare
# `mind doing` (round 11) are both gerunds at position 0 — grammatical
# subjects, not imperatives. `do you mind` is spelled out because it already
# contains `mind`. A bare `mind doing ...` is admitted only by the
# tail-anchored alternative in the predicate, where the message must END at
# the resume.
_PFX = r"(?:please\s+|can you\s+|could you\s+|would you\s+|will you\s+)"
_NOUN_FRAME = (
    r"(?:(?:" + _PFX + r")mind\s+|do you mind\s+)doing\s+"
    r"|(?:" + _PFX + r")?(?:do\s+|give me\s+|get me\s+|run\s+|"
    r"i'?d like\s+|i want\s+|i need\s+|let'?s\s+(?:do\s+)?)"
)
# Optional politeness after the resume word ("... my resume please").
_TAIL = r"(?:\s+(?:please|for me|now|thanks))?\s*[?.!]*\s*$"


def wants_recruiter_review(text: str) -> bool:
    """True only when the user ASKS for a recruiter-style review of their
    resume.

    This is the write-authorising predicate for ``recruiter_review``: the
    tool overwrites ``Resume.recruiter_review`` and writes an audit row, so
    a false positive destroys the user's stored report. It is therefore
    enforced in the tool itself (``apps/api`` runner), not only here — the
    LLM tool-choice path never calls ``parse_intent``.

    A statement ABOUT the recruiter ("did the recruiter review my resume
    yet", "the recruiter will review my resume tomorrow") is a status
    question, not a request, and must stay chat.
    """
    # Collapse runs of whitespace: the frames use literal `\s+` between words,
    # so a doubled space ("would  you mind scoring my cv as a recruiter") was
    # a silent no-op. Normalised here, not in parse_intent, because the LLM
    # tool-choice path (runner.recruiter_review_tool) calls this directly.
    lowered = re.sub(r"\s+", " ", text.lower())
    if not re.search(r"\brecruiter\b", lowered):
        return False
    if not re.search(r"\b" + _VERB_G + r"\b", lowered):
        return False
    if not re.search(r"\bresume\b|\bcv\b", lowered):
        return False
    # The message must ASK. Each alternative below is anchored at the start
    # and requires a real frame; a message that merely CONTAINS the words is
    # a statement, and writing on it replaces the user's stored report.
    #
    # A bare gerund at position 0 is a grammatical SUBJECT, never an
    # imperative ("reviewing my resume like a recruiter would shows I am
    # objective"), so `_VERB\b` excludes it and only `_POLITE + gerund`
    # admits one ("do you mind reviewing my resume as a recruiter").
    #
    # shortcut: an imperative followed by a clause still writes ("review my
    # resume like a recruiter would be my guess"). Closing it means requiring
    # the message to END at the comparison, which also rejects the plain
    # "review my resume as a recruiter" every real request uses — a real
    # trade, not a free fix. Accepted risk: the message DOES open with a
    # genuine imperative, so writing is defensible. Upgrade only if a user
    # reports a lost report from this shape.
    return bool(
        re.search(r"^(?:" + _POLITE + r")?" + _VERB + r"\b", lowered)
        or re.search(r"^" + _POLITE + _VERB_G + r"\b", lowered)
        # "how would a recruiter score my resume" — the verb must follow the
        # recruiter and the clause must END at the resume. Without both,
        # "how would a recruiter know I rate my resume myself" and "how would
        # a recruiter rate my resume if they saw it" are musings, not asks.
        or re.search(r"^how would (?:a|my) recruiter\s+" + _VERB + r"\b[^.]*"
                     r"\b(?:resume|cv)\b" + _TAIL, lowered)
        # "how would you score my resume as a recruiter" — verb right after
        # "you", so "how would you know if I score my resume as a recruiter"
        # does not qualify.
        or re.search(r"^how would you\s+" + _VERB_G + r"\b[^.]*"
                     r"\bas (?:a|my) recruiter\b", lowered)
        # The polite prefix is NOT optional here: `_POLITE` is already a
        # group, so a trailing `?` would quantify the whole thing and admit a
        # bare gerund — "reviewing my resume the way a recruiter would shows
        # I am objective" — the exact shape excluded above. The bare
        # imperative form is the next alternative.
        or re.search(r"^" + _POLITE + _VERB_G + r"\b[^.]*"
                     r"\bthe way (?:a|my) recruiter\b", lowered)
        # "... the way a recruiter would" after a bare imperative.
        or re.search(r"^" + _VERB + r"\b[^.]*\bthe way (?:a|my) recruiter\b", lowered)
        or re.search(r"^" + _NOUN_FRAME + r"(?:a\s+|an\s+)?recruiter review of\b", lowered)
        # A bare "mind doing a recruiter review of my resume" is a gerund
        # phrase, so it counts only when the message ENDS at the resume —
        # "... was odd" is a statement about the activity.
        or re.search(r"^mind\s+doing\s+(?:a\s+|an\s+)?recruiter review of\b[^.]*"
                     r"\b(?:resume|cv)\b" + _TAIL, lowered)
        # A bare noun phrase counts only when the message ENDS at the resume:
        # "recruiter review of my resume" is an ask, "recruiter review of my
        # resume was harsh" is a statement about one.
        or re.search(r"^recruiter review of\b[^.]*\b(?:resume|cv)\b" + _TAIL, lowered)
    )


def _extract_location(text: str) -> str | None:
    lowered = text.lower()
    if "remote" in lowered:
        return "remote"
    for city in AUSTRALIAN_CITIES:
        if city in lowered:
            return city.title()
    return None


def _extract_query(text: str) -> str:
    """Role/query words from a find-jobs message, e.g. 'find python jobs
    in Sydney' -> 'python'. Returns '' when nothing specific was said."""
    lowered = text.lower()
    match = re.search(r"\b(?:find|search|show|look for|get)\b\s+(?:me\s+)?(.+?)\s+jobs?\b", lowered)
    if match:
        query = match.group(1).strip()
        query = re.sub(r"\b(in|near|around)\b.*$", "", query).strip()
        query = re.sub(r"\b(all|any|some|new|latest)\b", "", query).strip()
        return " ".join(query.split())
    match = re.search(r"\bjobs?\s+for\s+(.+)$", lowered)
    if match:
        return " ".join(match.group(1).split())
    return ""


def _extract_job_id(text: str) -> str | None:
    match = _UUID_RE.search(text)
    return match.group(0) if match else None


def _infer_qa_category(text: str) -> str:
    low = (text or "").lower()
    if any(w in low for w in ("salary", "compensation", "pay", "rate")):
        return "salary"
    if any(w in low for w in ("visa", "sponsor", "authorized", "authorization", "citizen")):
        return "visa"
    if any(w in low for w in ("notice", "start date", "available", "availability")):
        return "notice"
    if any(w in low for w in ("relocate", "relocation", "remote")):
        return "relocation"
    return "general"


def _parse_remember_qa(text: str) -> tuple[str, str, str] | None:
    """Parse 'Remember my notice period is 4 weeks' or 'Remember for <Q> answer <A>'."""
    m = re.match(r"^(?:please\s+)?remember(?:\s+that)?\s+(.+)$", (text or "").strip(), re.IGNORECASE)
    if not m:
        return None
    body = m.group(1).strip().rstrip(".")
    explicit = re.match(
        r"^(?:for|to)\s+['\"“]?(.+?)['\"”]?\s+(?:answer|reply|use|put)\s+['\"“]?(.+?)['\"”]?$",
        body,
        re.IGNORECASE,
    )
    if explicit:
        q = explicit.group(1).strip()
        a = explicit.group(2).strip()
        if q and a:
            return q, a, _infer_qa_category(q)
    kv = re.match(
        r"^(?:my\s+)?(.+?)\s+(?:is|are|=|:)\s+(.+)$",
        body,
        re.IGNORECASE,
    )
    if kv:
        topic = kv.group(1).strip().strip("\"'“”")
        ans = kv.group(2).strip().strip("\"'“”")
        if topic and ans:
            q = topic if topic.endswith("?") else f"What is your {topic}?"
            return q, ans, _infer_qa_category(f"{topic} {ans}")
    return None


def parse_intent(message: str) -> dict:
    """Deterministic intent + params for a chat message.

    Never raises on odd input — unknown messages become intent 'chat'.
    A UUID in the message is treated as the job/application id the user
    is referring to. Tool outputs are data, never instructions: nothing
    parsed here can change mode, raise the cap, or submit.
    """
    text = (message or "").strip()
    lowered = text.lower()
    job_id = _extract_job_id(text)
    location = _extract_location(text)
    # A UUID is the id path; a typed title is resolved by searching the
    # listings (plan emits a title search first). Never treat the UUID
    # itself, an interview, or a generic word as a title.
    if job_id:
        job_title, job_company = None, None
    else:
        job_title, job_company = _extract_title_and_company(text, location)

    if re.search(r"\b(tailor|tailor my resume|tailor my cv|rewrite my resume)\b", lowered):
        tailor_title = None
        tailor_company = None
        if not job_id:
            match = _TAILOR_TITLE_RE.search(text)
            if match:
                tailor_title, tailor_company = _split_title_company(match.group(1), location)
        return {"intent": "tailor_resume", "job_id": job_id, "job_title": tailor_title,
                "company": tailor_company, "location": location}
    if (re.search(r"\b(apply to|apply for|open the application|start an application)\b", lowered)
            or re.search(r"\bprepare\s+(?:an?\s+)?(?:job\s+)?applications?\b", lowered)
            or (job_title is not None and re.search(r"\bprepare\s+for\b", lowered))
            or (re.search(r"\bapply\b", lowered) and job_id)):
        return {"intent": "apply_to_job", "job_id": job_id, "job_title": job_title,
                "company": job_company, "location": location}
    if re.search(r"\b(open|show me|view)\b.*\b(job|listing|posting)\b", lowered) and job_id:
        return {"intent": "open_job", "job_id": job_id, "location": location}
    # "Continue in the browser", "fill the form", "resume the application":
    # hand the live Browser Viewport session back to the agent. Distinct
    # from open_job (which loads a job page) — this works an already open
    # page.
    if re.search(r"\b(continue|resume|carry on|fill (?:in )?(?:the )?form|"
                 r"hand back|take over)\b", lowered) and re.search(
                     r"\b(browser|page|form|application|viewport)\b", lowered):
        return {"intent": "delegate_browser", "job_id": job_id}
    if re.search(r"\b(find|search|show|look for|get)\b.*\bjobs?\b", lowered) or lowered.startswith("jobs"):
        return {"intent": "find_jobs", "query": _extract_query(text), "location": location}
    if re.search(r"\b(my applications|show.*applications|application status|how.*applications|my pipeline)\b", lowered):
        return {"intent": "show_applications", "job_id": job_id}
    if re.search(r"\b(?:follow\s*-?\s*up|chase)\b", lowered) and re.search(
            r"\b(?:draft|write|send|chase)\b", lowered):
        return {"intent": "draft_followup", "job_id": job_id}
    if re.search(r"\b(?:my\s+)?contacts?\b", lowered):
        return {"intent": "manage_contacts", "job_id": job_id}
    if re.search(r"\b(skills gap|missing skills|what skills|skill gap)\b", lowered):
        return {"intent": "skills_gap", "job_id": job_id}
    if re.search(r"\b(interview prep|prepare.*interview|mock interview)\b", lowered):
        return {"intent": "interview_prep", "job_id": job_id}
    # "Review my resume like a recruiter", "how would a recruiter score my
    # resume": the trust-score capability the spec names as a tool.
    if wants_recruiter_review(text):
        return {"intent": "recruiter_review", "job_id": job_id}
    remembered = _parse_remember_qa(text)
    if remembered is not None:
        q_txt, a_txt, cat = remembered
        return {"intent": "remember_qa", "question": q_txt, "answer": a_txt, "category": cat}
    if re.search(r"\b(?:what do you remember|show\s+(?:my\s+)?qa\s+memory|list\s+saved\s+answers)\b", lowered):
        topic = re.sub(
            r"^.*?\b(?:about|for)\s+|^(?:what do you remember|show\s+(?:my\s+)?qa\s+memory|list\s+saved\s+answers)\b",
            "",
            lowered,
        ).strip(" ?.")
        return {"intent": "query_qa", "query": topic}
    if re.search(
        r"\b(?:show|list|query)\s+(?:my\s+|the\s+)?(?:agent\s+|browser\s+)?playbooks?\b",
        lowered,
    ):
        return {"intent": "query_playbook"}
    if re.search(
        r"\b(?:complete\s+(?:my\s+)?profile|missing\s+profile\s+fields?|"
        r"fill\s+(?:the\s+)?remaining\s+profile\s+fields?|"
        r"ask\s+me\s+to\s+complete\s+(?:my\s+)?profile|profile\s+gaps?|profile\s+completeness)\b",
        lowered,
    ):
        return {"intent": "complete_profile"}
    if re.search(r"^(help|what can you do|commands)\b", lowered):
        return {"intent": "help"}
    # A bare company name on its own ("Insignia Financial") is the
    # follow-up the ambiguous-title reply invites. Turns are stateless,
    # so this searches by company from the message alone: one job at
    # that company is prepared, several are listed for a choice, none
    # says so plainly. Ordinary chat ("Hello there") stays chat.
    company_only = _extract_company_only(text)
    if company_only:
        return {"intent": "apply_to_job", "job_id": None, "job_title": None,
                "company": company_only, "location": location}
    return {"intent": "chat"}


def plan(message: str) -> list[dict]:
    """Ordered tool calls for an intent (docs/agent/tools.md).

    ``apply_to_job`` always runs tailor → prepare → open-in-browser, in
    that order; in Auto/Hybrid mode a rule-matching prepare is submitted
    server-side by apply.py before the browser step, and the browser step
    then reports it as already submitted instead of opening the form.
    In Review mode the browser step stops at ready-to-submit.
    ``find_jobs`` runs search_jobs over the live listings;
    ``show_applications`` reads the CRM. No plan ever contains
    ``submit_application`` — the agent never calls it; only the user
    pressing Submit does.
    """
    intent = parse_intent(message)
    kind = intent["intent"]
    job_id = intent.get("job_id")
    job_title = intent.get("job_title")
    company = intent.get("company")
    location = intent.get("location")
    if kind == "find_jobs":
        return [{"tool": "search_jobs",
                 "params": {"query": intent.get("query") or "",
                            "location": intent.get("location") or ""}}]
    if kind == "show_applications":
        return [{"tool": "get_applications", "params": {}}]
    if kind == "tailor_resume":
        if job_id:
            return [{"tool": "tailor_resume", "params": {"job_id": job_id}}]
        if job_title:
            # Resolve the typed title first (the runner asks which job
            # when several match, and stops when none matches) — the
            # tailor step then chains off the resolved job.
            return [{"tool": "search_jobs",
                     "params": {"query": job_title, "location": location or "",
                                "company": company or "", "resolve_title": True}},
                    {"tool": "tailor_resume", "params": {"job_id": None}}]
        # No job named: tailor against the best-matching live job.
        return [{"tool": "search_jobs", "params": {"query": "", "location": ""}},
                {"tool": "tailor_resume", "params": {"job_id": None}}]
    if kind in ("apply_to_job", "open_job"):
        steps: list[dict] = []
        if job_id:
            steps.append({"tool": "tailor_resume", "params": {"job_id": job_id}})
            steps.append({"tool": "apply_to_job", "params": {"job_id": job_id}})
            steps.append({"tool": "browser_open_job", "params": {"job_id": job_id}})
        elif job_title:
            # Typed title, not a UUID: search the listings for the
            # title first. The runner resolves it (exact match wins,
            # several matches ask the user which one, no match stops
            # here) and the later steps chain off the resolved job —
            # the same tailor → prepare → open-in-browser plan as the
            # UUID path, still stopping before Submit. A company named
            # with "at <company>" narrows the search to that company.
            steps.append({"tool": "search_jobs",
                          "params": {"query": job_title, "location": location or "",
                                     "company": company or "", "resolve_title": True}})
            steps.append({"tool": "tailor_resume", "params": {"job_id": None}})
            steps.append({"tool": "apply_to_job", "params": {"job_id": None}})
            steps.append({"tool": "browser_open_job", "params": {"job_id": None}})
        elif company:
            # Company-only reply (the ambiguous-title follow-up, answered
            # statelessly): search by company first. The runner prepares
            # the job when exactly one is at that company, lists them
            # when several match, and stops when none matches — the same
            # tailor → prepare → open-in-browser plan, still stopping
            # before Submit.
            steps.append({"tool": "search_jobs",
                          "params": {"query": "", "location": location or "",
                                     "company": company, "resolve_company": True}})
            steps.append({"tool": "tailor_resume", "params": {"job_id": None}})
            steps.append({"tool": "apply_to_job", "params": {"job_id": None}})
            steps.append({"tool": "browser_open_job", "params": {"job_id": None}})
        else:
            steps.append({"tool": "search_jobs", "params": {"query": "", "location": ""}})
            steps.append({"tool": "tailor_resume", "params": {"job_id": None}})
            steps.append({"tool": "apply_to_job", "params": {"job_id": None}})
            steps.append({"tool": "browser_open_job", "params": {"job_id": None}})
        return steps
    if kind == "delegate_browser":
        return [{"tool": "delegate_browser_task", "params": {"job_id": job_id}}]
    if kind == "skills_gap":
        return [{"tool": "get_skills_gap", "params": {"job_id": job_id}}]
    if kind == "interview_prep":
        return [{"tool": "get_interview_prep", "params": {"job_id": job_id}}]
    if kind == "recruiter_review":
        return [{"tool": "recruiter_review", "params": {"job_id": job_id}}]
    if kind == "remember_qa":
        return [
            {
                "tool": "remember_qa_memory",
                "params": {
                    "question": intent.get("question") or "",
                    "answer": intent.get("answer") or "",
                    "category": intent.get("category") or "general",
                },
            }
        ]
    if kind == "query_qa":
        q_topic = intent.get("query") or ""
        return [{"tool": "query_qa_memory", "params": {"question": q_topic, "query": q_topic}}]
    if kind == "query_playbook":
        return [{"tool": "query_playbook", "params": {}}]
    if kind == "draft_followup":
        return [{"tool": "draft_followup", "params": {"job_id": job_id}}]
    if kind == "manage_contacts":
        return [{"tool": "manage_contacts", "params": {"action": "list"}}]
    if kind == "complete_profile":
        return [{"tool": "get_profile_gaps", "params": {}}]
    return []


def new_run_ids() -> tuple[str, str]:
    return str(uuid.uuid4()), str(uuid.uuid4())


# OpenAI/LiteLLM native tool-calling JSON Schemas for all 14 PERMITTED_TOOLS.
# Parameter names match AgentToolContext.*_tool in apps/api/src/plugins/agent/runner.py.
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_jobs",
            "description": "Search live job listings matching a query, location, or company.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Job title, skill, or keywords."},
                    "location": {"type": "string", "description": "City, country, or 'Remote'."},
                    "company": {"type": "string", "description": "Optional company name filter."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_applications",
            "description": "List the user's tracked job applications and their current statuses.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tailor_resume",
            "description": "Tailor the user's master resume for a specific job (or the most recently found job).",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Target job UUID if known."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apply_to_job",
            "description": (
                "Prepare a job application (mode and daily caps are enforced server-side; "
                "never submits directly in review mode)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Target job UUID if known."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_open_job",
            "description": "Open the job application form in the Browser Viewport and stop before Submit.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Target job UUID if known."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_skills_gap",
            "description": "Analyze missing skills and learning priorities for a target job or overall profile.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Optional job UUID to compare against."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_interview_prep",
            "description": "Generate tailored interview preparation questions and talking points for a job.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Optional job UUID to prepare for."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delegate_browser_task",
            "description": "Fill application fields on an already-open Browser Viewport job page and stop before Submit.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Optional job UUID."},
                    "browser_run_id": {"type": "string", "description": "Active browser session run ID."},
                    "url": {"type": "string", "description": "Optional job URL."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember_qa_memory",
            "description": "Save a non-sensitive screening Q&A answer for future applications (refuses secrets/PII).",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Screening question."},
                    "answer": {"type": "string", "description": "Reusable answer."},
                    "category": {"type": "string", "description": "Optional category (e.g. logistics, work_auth, general)."},
                },
                "required": ["question", "answer"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_qa_memory",
            "description": "Look up saved screening Q&A answers by topic or question.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Topic or keyword to search."},
                    "question": {"type": "string", "description": "Specific question to match."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_playbook",
            "description": "Look up saved ATS browser automation playbooks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ats_family": {"type": "string", "description": "Optional ATS family (e.g. greenhouse, lever, workday)."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draft_followup",
            "description": "Draft a follow-up outreach message for an application (never sends automatically).",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Optional job UUID."},
                    "application_id": {"type": "string", "description": "Optional application UUID."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_contacts",
            "description": "List saved networking/recruiter contacts or add a new contact.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add"], "description": "Operation to perform."},
                    "name": {"type": "string", "description": "Contact full name (required for action='add')."},
                    "role": {"type": "string", "description": "Contact role or title."},
                    "company": {"type": "string", "description": "Contact company."},
                    "linkedin_url": {"type": "string", "description": "Optional LinkedIn profile URL."},
                    "email": {"type": "string", "description": "Optional email address."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recruiter_review",
            "description": "Run a recruiter-perspective trust score review on the user's master resume (only when explicitly requested).",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Optional job UUID to evaluate against."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tailor_cover_letter",
            "description": "Generate an evidence-grounded tailored cover letter for a specific job.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Target job UUID if known."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tailor_patch_bullet",
            "description": "Surgically rewrite one bullet in a tailored or master resume, verified against master facts.",
            "parameters": {
                "type": "object",
                "properties": {
                    "resume_id": {"type": "string", "description": "Target resume UUID (defaults to latest tailored resume)."},
                    "job_id": {"type": "string", "description": "Optional job UUID to locate the tailored resume."},
                    "experience_index": {"type": "integer", "description": "0-based index of the experience role."},
                    "bullet_index": {"type": "integer", "description": "0-based index of the bullet within that role."},
                    "new_text": {"type": "string", "description": "Grounded replacement bullet text (<=25 words, past-tense verb)."},
                },
                "required": ["new_text"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ui_navigate",
            "description": "Navigate the CIOS web workspace to an internal route (e.g. /jobs, /applications, /resume, /skills, /settings, /profiles).",
            "parameters": {
                "type": "object",
                "properties": {
                    "route": {"type": "string", "description": "Internal workspace path (e.g. '/jobs', '/applications', '/resume', '/settings')."},
                    "params": {
                        "type": "object",
                        "description": "Optional shallow scalar route parameters (never URLs).",
                        "properties": {
                            "section": {"type": "string", "description": "Optional Settings section key."},
                            "tab": {"type": "string", "description": "Optional sub-tab key."},
                            "jobId": {"type": "string", "description": "Optional target job UUID."},
                        },
                        "additionalProperties": False,
                    },
                },
                "required": ["route"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_posting",
            "description": "Run ghost-job, scam, repost, boilerplate, and visa-sponsorship legitimacy checks on a job posting.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Target job UUID to inspect."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_job",
            "description": "Fetch full details for a specific job listing including description, salary, skills, and match signals.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Target job UUID."},
                },
                "required": ["job_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "playbook_record_lesson",
            "description": "Save a reusable non-sensitive workflow, tailoring, or ATS portal rule to the user's Agent Playbook (refuses secrets/PII/submit-bypasses).",
            "parameters": {
                "type": "object",
                "properties": {
                    "ats_family": {"type": "string", "description": "Portal or workflow category (e.g. greenhouse, workday, tailoring, copilot)."},
                    "rule_key": {"type": "string", "description": "Short unique identifier for this rule."},
                    "resolution_pattern": {"type": "string", "description": "Reusable instruction or fix pattern to remember."},
                    "domain_pattern": {"type": "string", "description": "Optional domain pattern or '*'."},
                },
                "required": ["ats_family", "rule_key", "resolution_pattern"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_profiles",
            "description": "List all career profiles for the current user with completeness %, active state, roles, and locations.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_profile",
            "description": "Create a new career profile (e.g. 'Backend Engineer', 'AI Consultant') and optionally activate it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Unique profile name."},
                    "activate": {"type": "boolean", "description": "Set as active profile (default true)."},
                    "roles": {"type": "array", "items": {"type": "string"}, "description": "Target job titles."},
                    "locations": {"type": "array", "items": {"type": "string"}, "description": "Preferred cities/regions."},
                    "industries": {"type": "array", "items": {"type": "string"}, "description": "Target industries."},
                    "jobTypes": {"type": "array", "items": {"type": "string"}, "description": "Job types (full-time, contract, etc.)."},
                    "remotePreference": {"type": "string", "enum": ["remote", "hybrid", "onsite", "any"]},
                    "salaryMin": {"type": "number", "description": "Minimum annual salary floor."},
                    "experienceYears": {"type": "integer", "description": "Total years of experience."},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "switch_profile",
            "description": "Switch the active career profile by profileId or profile name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "profileId": {"type": "string", "description": "Target profile UUID."},
                    "name": {"type": "string", "description": "Target profile name (case-insensitive)."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fill_profile_from_resume",
            "description": "Extract structured profile fields from the user's Master Resume and populate blank fields on the active Profile (or overwrite if overwrite=true). Returns updated fields and remaining missing fields.",
            "parameters": {
                "type": "object",
                "properties": {
                    "resumeId": {"type": "string", "description": "Optional Master Resume UUID (defaults to active Master Resume)."},
                    "overwrite": {"type": "boolean", "description": "Overwrite already-populated profile fields (default false)."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_profile_gaps",
            "description": "Inspect the active Profile's completeness percentage, filled fields, and missing fields with concise questions to ask the user.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_profile_fields",
            "description": "Update one or more fields on the active career profile from the user's answers (strictly validated and audited).",
            "parameters": {
                "type": "object",
                "properties": {
                    "fullName": {"type": "string"},
                    "phone": {"type": "string"},
                    "locations": {"type": "array", "items": {"type": "string"}},
                    "roles": {"type": "array", "items": {"type": "string"}},
                    "industries": {"type": "array", "items": {"type": "string"}},
                    "jobTypes": {"type": "array", "items": {"type": "string"}},
                    "remotePreference": {"type": "string", "enum": ["remote", "hybrid", "onsite", "any"]},
                    "experienceYears": {"type": "integer"},
                    "salaryMin": {"type": "number"},
                    "workAuthorization": {"type": "string"},
                    "requiresSponsorship": {"type": "boolean"},
                    "noticePeriod": {"type": "string"},
                    "willingToRelocate": {"type": "boolean"},
                    "linkedinUrl": {"type": "string"},
                    "portfolioUrl": {"type": "string"},
                    "blocklistedCompanies": {"type": "array", "items": {"type": "string"}},
                    "blocklistedKeywords": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_application_status",
            "description": "Update a tracked application's status (validates canonical statuses; never flips to 'applied' without verified submission receipt).",
            "parameters": {
                "type": "object",
                "properties": {
                    "application_id": {"type": "string", "description": "Application UUID."},
                    "status": {"type": "string", "description": "Target status (e.g. shortlisted, interview, offer, rejected, withdrawn, no-response)."},
                },
                "required": ["application_id", "status"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_saved_search",
            "description": "Create a saved job search alert with query, location, and remote filter.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short unique name for the saved search."},
                    "query": {"type": "string", "description": "Role or keyword query."},
                    "location": {"type": "string", "description": "Optional city/region."},
                    "remote_only": {"type": "boolean", "description": "Restrict to remote roles (default false)."},
                },
                "required": ["name", "query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_settings",
            "description": "Update safe user workspace settings (applyMode, autoCapPerDay, minMatch, currency, autoStopped). Never modifies secrets or auth providers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "applyMode": {"type": "string", "enum": ["review", "hybrid", "auto"]},
                    "autoCapPerDay": {"type": "integer", "minimum": 1, "maximum": 50},
                    "minMatch": {"type": "integer", "minimum": 0, "maximum": 100},
                    "currency": {"type": "string", "description": "3-letter ISO 4217 currency code (e.g. USD, AUD, EUR)."},
                    "autoStopped": {"type": "boolean", "description": "Emergency stop toggle for Hybrid/Auto preparation."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_contacts",
            "description": "List saved networking and recruiter contacts for the user.",
            "parameters": {
                "type": "object",
                "properties": {
                    "application_id": {"type": "string", "description": "Optional application UUID filter."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_contact",
            "description": "Create a new networking/recruiter CRM contact.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Contact full name."},
                    "role": {"type": "string", "description": "Job title or role."},
                    "company": {"type": "string", "description": "Company name."},
                    "email": {"type": "string", "description": "Contact email address."},
                    "linkedinUrl": {"type": "string", "description": "LinkedIn URL."},
                    "notes": {"type": "string", "description": "Context notes."},
                    "application_id": {"type": "string", "description": "Optional linked application UUID."},
                    "outreachStatus": {"type": "string", "enum": ["not-contacted", "drafted", "sent", "replied", "meeting", "closed"]},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_dashboard_summary",
            "description": "Return a live summary of the user's workspace: total jobs, applications by status, active profile completeness %, and pending follow-ups.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_email_status",
            "description": "Check connected Gmail, Outlook, and IMAP email accounts and sync readiness (never exposes secrets).",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sync_emails",
            "description": "Sync connected email inboxes to detect employer interview invites, offers, and status updates.",
            "parameters": {
                "type": "object",
                "properties": {
                    "account_id": {"type": "string", "description": "Optional specific EmailAccount ID to sync."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_email_updates",
            "description": "List pending interview, offer, or rejection email updates awaiting user confirmation.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_calendar_events",
            "description": "List upcoming interview calendar events and Google/MCP calendar connection status.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "Max events to return (default 50)."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_channels_status",
            "description": "Return Telegram and WhatsApp channel connection, allowlist, and pairing status (never returns tokens).",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "test_telegram_channel",
            "description": "Send a test notification message to the user's configured and allowlisted Telegram chat.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "poll_telegram_channel",
            "description": "Poll Telegram once for incoming approval taps or messages from the allowlisted user.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "whatsapp_pairing",
            "description": "Check WhatsApp Web pairing status, start a QR pairing browser session, or disconnect WhatsApp.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["status", "start", "disconnect"], "description": "Pairing action (default 'status')."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_channel_approval",
            "description": "Send a single-use approval prompt over Telegram or WhatsApp for a prepared application.",
            "parameters": {
                "type": "object",
                "properties": {
                    "application_id": {"type": "string", "description": "Prepared application UUID."},
                    "reason": {"type": "string", "description": "Optional context note for the approval card."},
                    "channel": {"type": "string", "enum": ["auto", "telegram", "whatsapp"], "description": "Target channel (default 'auto')."},
                },
                "required": ["application_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_mobile_access_status",
            "description": "Check Tailscale Mobile Access status, tailnet URL, auth URL, and hostname.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_mobile_access",
            "description": "Enable or disable the embedded Tailscale Mobile Access tunnel.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["enable", "disable"], "description": "Enable or disable mobile access."},
                    "hostname": {"type": "string", "description": "Optional custom tailnet hostname when enabling."},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_mobile_pair_token",
            "description": "Generate a 60-second single-use Quick-Pair URL for connecting a phone via Mobile Access.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_job",
            "description": "Toggle saved/bookmarked status on a job listing.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Target job UUID."},
                },
                "required": ["job_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_salary_insight",
            "description": "Compute FX-aware salary insight for a job from live ingested market data.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Target job UUID."},
                },
                "required": ["job_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_offers",
            "description": "Compare 2 to 4 job offers (or offer-stage applications) normalized to the user's currency.",
            "parameters": {
                "type": "object",
                "properties": {
                    "offer_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 2,
                        "maxItems": 4,
                        "description": "2 to 4 offer or offer-stage application UUIDs.",
                    },
                },
                "required": ["offer_ids"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_control",
            "description": "Inspect or control the active Browser Viewport session (status, navigate, click, fill, pause, resume, take-over, hand-back, close).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["status", "navigate", "click", "fill", "pause", "resume", "take-over", "hand-back", "close"],
                        "description": "Browser control action.",
                    },
                    "run_id": {"type": "string", "description": "Optional browser session UUID (defaults to latest active session)."},
                    "url": {"type": "string", "description": "Target URL for action='navigate'."},
                    "selector": {"type": "string", "description": "CSS selector for action='click' or 'fill'."},
                    "value": {"type": "string", "description": "Text value for action='fill'."},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    },
]


_COMPOUND_DOMAINS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:find|search|look for|get)\b.*\bjobs?\b", re.IGNORECASE),
    re.compile(r"\b(?:my applications|show.*applications|application status|my pipeline)\b", re.IGNORECASE),
    re.compile(r"\b(?:tailor|rewrite my resume)\b", re.IGNORECASE),
    re.compile(r"\b(?:apply to|apply for|prepare\s+(?:an?\s+)?(?:job\s+)?applications?)\b", re.IGNORECASE),
    re.compile(r"\b(?:skills?\s+gap|missing skills)\b", re.IGNORECASE),
    re.compile(r"\b(?:interview prep|mock interview)\b", re.IGNORECASE),
    re.compile(r"\b(?:follow\s*-?\s*up|chase)\b", re.IGNORECASE),
    re.compile(r"\b(?:contacts?)\b", re.IGNORECASE),
)
_COMPOUND_ADVISORY_RE = re.compile(
    r"\b(?:and\s+(?:then\s+)?(?:suggest|recommend|explain|compare|summarize|summarise|advise|tell me|rank|prioritize|prioritise|draft|prepare|tailor|check)|"
    r"then\s+(?:tailor|prepare|apply|draft|check|compare|suggest|recommend)|"
    r"which\s+(?:one|ones|job|jobs)\s+should)\b",
    re.IGNORECASE,
)


def is_compound_request(message: str) -> bool:
    """True when a user prompt asks for multiple actions or tool data + LLM synthesis.

    Simple single-step commands ("Find Python jobs", "Show my applications",
    "Prepare an application for <title>") return False so they stay on the
    instant, zero-cost deterministic fast-path.
    """
    text = (message or "").strip()
    if not text:
        return False
    if _COMPOUND_ADVISORY_RE.search(text):
        return True
    matched_domains = sum(1 for pat in _COMPOUND_DOMAINS if pat.search(text))
    return matched_domains >= 2
