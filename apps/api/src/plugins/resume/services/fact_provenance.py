"""Deterministic hard-fact provenance checking and claim sanitization.

Extracts high-signal hard facts from tailored resume/cover-letter prose —
technologies, years, numeric metrics, employers, and capitalized entities — and
verifies each against an allowlist corpus built strictly from the candidate's
OWN master sources (never the job description's wanted skills).
"""
from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any

# ── Tier 1: technologies ────────────────────────────────────────────────────
_TECH_MULTIWORD = [
    "github actions", "google cloud", "c++", "c#", "objective-c",
    "node.js", "nodejs", "react native", "next.js", "vue.js",
    "tailwind css", "django rest framework", "scikit-learn",
]
_TECH_WORDS = {
    "python", "fastapi", "django", "flask", "pytorch", "tensorflow", "langchain",
    "react", "vue", "angular", "typescript", "javascript", "postgresql", "postgres",
    "mysql", "mongodb", "redis", "kafka", "docker", "kubernetes", "aws", "gcp",
    "azure", "terraform", "ansible", "jenkins", "graphql", "grpc", "java", "kotlin",
    "scala", "rust", "ruby", "php", "golang", "swift", "git", "linux", "bash",
    "pandas", "numpy", "spark", "airflow", "dynamodb", "lambda", "playwright",
    "jest", "selenium", "stripe", "webpack", "vite", "tailwind", "html", "css",
    "sass", "rabbitmq", "elasticsearch", "snowflake", "databricks", "kubeflow",
    "tableau", "excel", "sqlite", "mssql", "nestjs", "nextjs", "express",
}

# ── Tier 4: employer-like proper nouns ──────────────────────────────────────
_EMPLOYER_SUFFIXES = {
    "labs", "corp", "corporation", "inc", "llc", "ltd", "technologies", "systems",
    "solutions", "company", "group", "industries", "partners", "studios", "works",
    "software", "digital", "analytics", "co", "gmbh", "ag", "sa", "sas", "sarl",
    "pty",
}

_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_NUMBER_RE = re.compile(
    r"\$?\d[\d,]*(?:\.\d+)?(?:\s*(?:percent|prozent|pct|bps|ms|bn|gb|tb|%|k|m|x)(?![a-z]))?",
    re.IGNORECASE,
)
_SINGLE_LETTER_LANG_RE = re.compile(
    r"(?<![A-Za-z0-9_+#.&-])(Go|C|R)(?![A-Za-z0-9_+#&-])"
)
_PROPER_PHRASE_RE = re.compile(r"\b([A-Z][A-Za-z&.]+(?:\s+[A-Z&.][A-Za-z&.]*)+)\b")
_ENTITY_PHRASE_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&.]+(?:(?:\s+(?:of|for|&))?\s+[A-Z][A-Za-z0-9&.]+)+)\b"
)
_EX_PREFIX_RE = re.compile(r"\b(?:Ex|Former|Ehemaliger|Ancien)-([A-Z][A-Za-z0-9&]{1,})\b")
_ACRONYM_RE = re.compile(r"\b([A-Z]{2,})\b")

_LEADING_PROSE_CAPS = {
    "a", "an", "the", "at", "in", "on", "by", "for", "from", "with", "to", "of",
    "as", "my", "our", "their", "your", "during", "after", "before", "since",
    "through", "across", "under", "over", "using", "via", "led", "built",
    "designed", "developed", "created", "implemented", "optimized", "scaled",
    "managed", "architected", "delivered", "worked", "joined", "attended",
    "graduated", "earned", "received", "completed", "targeted", "targeting",
    "spearheaded", "pioneered", "established", "mentored", "collaborated",
    "building", "designing", "developing", "creating", "implementing", "optimizing",
    "optimising", "scaling", "managing", "architecting", "delivering", "working",
    "joining", "mentoring", "collaborating", "leading", "driving", "improving",
    "launching", "shipping", "automating", "streamlining", "overseeing",
    "maintaining", "supporting", "handling", "cutting", "reducing", "increasing",
    "achieving", "founding", "earning", "receiving", "completing", "attending",
    "graduating", "establishing", "pioneering", "spearheading",
    "ex", "former",
}
_CONNECTOR_WORDS = {"of", "at", "for", "and", "the", "in", "on", "und", "mit", "für", "de", "et", "à", "en", "&"}
_SAFE_ACRONYMS = {
    "API", "APIS", "SDK", "CLI", "SQL", "NOSQL", "HTTP", "HTTPS", "REST",
    "JSON", "XML", "YAML", "CSV", "PDF", "HTML", "CSS", "CI", "CD", "UI",
    "UX", "QA", "E2E", "LLM", "AI", "ML", "NLP", "RAG", "AWS", "GCP", "SLA",
    "SLO", "KPI", "ROI", "OKR", "SAAS", "B2B", "B2C", "MVP", "POC", "PR",
    "RFC", "SSO", "MFA", "JWT", "RBAC", "CRUD", "ORM", "DOM", "URL", "URI",
    "UUID", "CPU", "GPU", "RAM", "OS", "DB", "SSH", "TLS", "DNS", "TCP",
    "UDP", "GDPR", "DSGVO", "SOC", "HIPAA", "ISO", "US", "USA", "UK", "EU",
    "SWE", "SRE", "PM", "EM", "HR", "IT", "RD", "CV", "ATS",
}
# Elevated seniority / executive titles & academic degrees MUST NEVER be globally
# allowlisted — they must be grounded in the candidate's own master documents.
_ELEVATED_SENIORITY_TERMS = {
    "senior", "sr", "staff", "principal", "lead", "chief", "head",
    "architect", "director", "officer", "vice", "president", "executive",
    "vp", "svp", "evp", "avp", "cto", "ceo", "cfo", "coo", "cio", "ciso",
    "cpo", "cro", "distinguished", "fellow",
}
_DEGREE_CREDENTIAL_TERMS = {
    "phd", "ph.d", "doctorate", "doctoral", "mba", "bsc", "b.sc", "msc",
    "m.sc", "beng", "meng", "bachelor", "bachelors", "masters", "master's",
    "master of science", "master of arts", "bachelor of science", "bachelor of arts",
    "bs", "ms", "ba", "ma", "jd", "ll.m",
}
_SENIORITY_OR_DEGREE_RE = re.compile(
    r"(?<![a-z0-9])("
    + "|".join(re.escape(t) for t in sorted(_ELEVATED_SENIORITY_TERMS | _DEGREE_CREDENTIAL_TERMS, key=len, reverse=True))
    + r")(?![a-z0-9])",
    re.IGNORECASE,
)
_TARGET_ROLE_PREFIX = "__TARGET_ROLE__:"

_ROLE_AND_PROSE_WORDS = {
    "junior", "associate", "assistant", "intern", "engineer", "engineering",
    "developer", "analyst", "scientist", "designer", "consultant", "specialist",
    "coordinator", "administrator", "technician", "backend", "frontend", "full",
    "stack", "fullstack", "platform", "systems", "software", "data", "machine",
    "learning", "cloud", "devops", "site", "reliability", "security",
    "product", "project", "program", "technical", "solutions", "support",
    "operations", "quality", "assurance", "research", "mobile", "web",
    "infrastructure", "distributed", "application", "enterprise", "dear",
    "hiring", "manager", "team", "kind", "warm", "best", "regards", "sincerely", "yours",
    "truly", "respectfully", "summary", "experience", "education", "skills",
    "projects", "certifications", "profile", "objective", "overview",
    "contact", "references", "role", "position", "company", "remote",
    "hybrid", "onsite", "english", "german", "french", "spanish", "arabic",
    "i", "we", "my", "our", "january", "february", "march", "april", "may",
    "june", "july", "august", "september", "october", "november", "december",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct",
    "nov", "dec", "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday",
}

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u00ad]")
_HOMOGLYPH_MAP = str.maketrans({
    # Cyrillic uppercase
    "\u0410": "A", "\u0412": "B", "\u0421": "C", "\u0415": "E", "\u041d": "H",
    "\u0406": "I", "\u0407": "I", "\u0408": "J", "\u041a": "K", "\u041c": "M",
    "\u041e": "O", "\u0420": "P", "\u0405": "S", "\u0422": "T", "\u0423": "Y",
    "\u0425": "X", "\u0417": "3", "\u04c0": "I",
    # Cyrillic lowercase & extended lookalikes
    "\u0430": "a", "\u0432": "b", "\u0441": "c", "\u0435": "e", "\u04bb": "h",
    "\u0456": "i", "\u0457": "i", "\u0458": "j", "\u043a": "k", "\u043c": "m",
    "\u043e": "o", "\u0440": "p", "\u0455": "s", "\u0442": "t", "\u0443": "y",
    "\u0445": "x", "\u0433": "r", "\u043f": "n", "\u044c": "b",
    "\u04cf": "l", "\u0501": "d", "\u051b": "q", "\u051d": "w",
    # Greek uppercase
    "\u0391": "A", "\u0392": "B", "\u0395": "E", "\u0396": "Z", "\u0397": "H",
    "\u0399": "I", "\u039a": "K", "\u039c": "M", "\u039d": "N", "\u039f": "O",
    "\u03a1": "P", "\u03a4": "T", "\u03a5": "Y", "\u03a7": "X",
    # Greek lowercase
    "\u03b1": "a", "\u03b5": "e", "\u03b9": "i", "\u03ba": "k", "\u03bc": "m",
    "\u03bd": "v", "\u03bf": "o", "\u03c1": "p", "\u03c3": "c", "\u03c4": "t",
    "\u03c5": "y", "\u03c7": "x",
    # Small/dotless Latin & compatibility lookalikes
    "\u0131": "i", "\u0237": "j", "\u0261": "g", "\u1d04": "c", "\u1d07": "e",
    "\u1d0f": "o", "\u1d18": "p", "\ua731": "s", "\uff20": "@",
})
_NON_CYRILLIC_GREEK_LOCALES = frozenset({"ru", "uk", "bg", "sr", "be", "mk", "el"})

_DANGEROUS_PAIRED_TAG_RE = re.compile(
    r"<\s*(script|style|system|instruction[s]?|prompt|developer|tool_call|assistant|user)\b[^>]*>.*?<\s*/\s*\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_PAIRED_PROMPT_BLOCK_RE = re.compile(
    r"<\|im_start\|>.*?<\|im_end\|>|"
    r"<\|system\|>.*?<\|/system\|>|"
    r"\[INST\].*?\[/INST\]|"
    r"\[SYS\].*?\[/SYS\]|"
    r"\[SYSTEM\].*?\[/SYSTEM\]|"
    r"\[ASSISTANT\].*?\[/ASSISTANT\]|"
    r"\[USER\].*?\[/USER\]",
    re.IGNORECASE | re.DOTALL,
)
_PROMPT_DELIM_RE = re.compile(
    r"<\|[^|\r\n>]{1,64}\|>|\[/?(?:INST|SYS|SYSTEM|ASSISTANT|USER)\]",
    re.IGNORECASE,
)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z!][a-zA-Z0-9:_-]*(?:\s+[^<>]*)?/?>")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INLINE_MD_INJECTION_RE = re.compile(
    r"(?<=[.!?])\s+(?:#{1,6}\s+[^\r\n]*|>{1,3}\s+[^\r\n]*|(?:[-*_]\s*){3,}$)"
)
_MD_HEADING_LINE_RE = re.compile(r"^\s*#{1,6}(?:\s+.*|\s*)$")
_MD_HR_LINE_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_MD_BLOCKQUOTE_LINE_RE = re.compile(r"^\s*>.*$")
_MD_CODEFENCE_LINE_RE = re.compile(r"^\s*```.*$")
_COVER_TARGET_FRAME_RE = re.compile(
    r"(?:\b(?:apply(?:ing)?\s+(?:for|to)|application\s+(?:for|to)|position\s+(?:at|with|of)|"
    r"role\s+(?:at|with|of)|aligns?\s+with|opening\s+(?:for|at)|interested\s+in|join(?:ing)?\s+.{0,40}\s+as|"
    r"bewerbe\s+ich\s+mich|candidature\s+pour|puesto\s+de)\b|للانضمام\s+إلى|في\s+وظيفة)",
    re.IGNORECASE,
)

# Non-English capitalized common/resume nouns (e.g. German nouns are capitalized)
# so localized target-language prose does not falsely trigger entity alarms,
# while invented brand/company names (Google, Stripe, Meta, etc.) still fail.
_MULTILINGUAL_PROSE_WORDS = {
    # German
    "softwareentwickler", "entwickler", "ingenieur", "berufserfahrung",
    "erfahrung", "erfahrener", "erfahrene", "leitender", "leitende",
    "kenntnisse", "fähigkeiten", "zusammenfassung", "profil",
    "ausbildung", "studium", "projekte", "lösungen", "systeme", "anwendungen",
    "webanwendungen", "datenbanken", "architektur", "qualität", "zusammenarbeit",
    "verantwortung", "leitung", "entwicklung", "betrieb", "unternehmen", "stelle",
    "bewerbung", "damen", "herren", "sehr", "geehrte", "mit", "freundlichen",
    "grüßen", "grüssen", "vielen", "dank", "jahren", "jahre", "fokus",
    "anfragen", "kunden", "services", "team", "plattform",
    # French
    "ingénieur", "développeur", "expérience", "compétences", "résumé",
    "formation", "projets", "systèmes", "applications", "données",
    "architecture", "solutions", "équipe", "entreprise", "poste",
    "candidature", "madame", "monsieur", "cordialement", "bonjour",
    # Spanish / Portuguese / Italian / Dutch
    "ingeniero", "desarrollador", "experiencia", "habilidades", "resumen",
    "educación", "proyectos", "sistemas", "equipo", "empresa", "puesto",
    "estimado", "estimada", "atentamente", "engenheiro", "experiência",
    "ingegnere", "sviluppatore", "ontwikkelaar", "ervaring",
}

_TARGET_EMPLOYER_PREFIX = "__TARGET_EMPLOYER__:"


def _canon_number(tok: str) -> str:
    t = unicodedata.normalize("NFKC", tok).lower().replace(",", "")
    t = t.replace("prozent", "%").replace("percent", "%").replace("pct", "%")
    return re.sub(r"\s+", "", t).rstrip(".")


def extract_technologies(text: str) -> set[str]:
    """Technologies mentioned in ``text`` (canonical lowercase tokens)."""
    if not text:
        return set()
    low = text.lower()
    found = {t for t in _TECH_MULTIWORD if t in low}
    for w in _TECH_WORDS:
        if w in ("c++", "c#"):
            if w in low:
                found.add(w)
        elif re.search(rf"\b{re.escape(w)}\b", low):
            found.add(w)
    for m in _SINGLE_LETTER_LANG_RE.finditer(text):
        tok = m.group(1)
        after = text[m.end():]
        before = text[:m.start()]
        if after.startswith("."):
            if re.match(r"\.[A-Za-z0-9]", after):
                continue
            if re.search(r"(?:^|[A-Z][a-z]+|Dr\.|Mr\.|Ms\.|Mrs\.)\s+$", before):
                continue
        if tok == "Go" and re.match(
            r"\s+(?:to|for|through|beyond|live|forward|with\s+the)\b", after, re.IGNORECASE
        ):
            continue
        if tok in ("C", "R") and re.search(
            r"\b(?:series|option|plan|grade|type|part|section|appendix|vitamin|class)\s+$",
            before,
            re.IGNORECASE,
        ):
            continue
        found.add(tok.lower())
    return found


def extract_years(text: str) -> set[str]:
    if not text:
        return set()
    return set(_YEAR_RE.findall(text))


def extract_numbers(text: str) -> set[str]:
    """Canonical metric and standalone numeric tokens excluding calendar years."""
    if not text:
        return set()
    out: set[str] = set()
    for m in _NUMBER_RE.finditer(text):
        tok = _canon_number(m.group(0))
        if not any(ch.isdigit() for ch in tok):
            continue
        if re.fullmatch(r"(?:19|20)\d{2}", tok):
            continue
        out.add(tok)
    return out


def _canon_entity_phrase(words: list[str]) -> str:
    cleaned = [w.strip(".,;:()[]{}").lower() for w in words if w.strip(".,;:()[]{}")]
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9&äöüßéèêàçñ ]", "", " ".join(cleaned))).strip()


def _is_non_entity_phrase(canon: str, *, allow_multilingual_prose: bool = False) -> bool:
    if not canon:
        return True
    if canon in _TECH_MULTIWORD or canon in _TECH_WORDS:
        return True
    parts = [w for w in canon.split() if w and w not in _CONNECTOR_WORDS]
    if not parts:
        return True
    prose_pool = _ROLE_AND_PROSE_WORDS | _TECH_WORDS
    if allow_multilingual_prose:
        prose_pool = prose_pool | _MULTILINGUAL_PROSE_WORDS
    return all(w in prose_pool for w in parts)


def extract_employers(text: str) -> set[str]:
    """Employer-like capitalized phrases (canonical lowercase, punctuation-stripped)."""
    if not text:
        return set()
    found: set[str] = set()
    for seg in re.split(r"[.!?\n]+", text):
        for phrase in _PROPER_PHRASE_RE.findall(seg):
            words = [w.strip(".").lower() for w in phrase.split() if w.strip(".")]
            while len(words) > 1 and words[0] in _LEADING_PROSE_CAPS:
                words.pop(0)
            if len(words) >= 2 and words[-1] in _EMPLOYER_SUFFIXES:
                canon = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", " ".join(words))).strip()
                if canon:
                    found.add(canon)
    return found


def extract_entities(
    text: str,
    *,
    allow_multilingual_prose: bool = False,
    target_language: str = "en",
) -> set[str]:
    """Capitalized proper nouns, Ex-<Org> prefixes, organizations, and non-trivial acronyms."""
    if not text:
        return set()
    employers = extract_employers(text)
    found: set[str] = set()
    lang_code = (target_language or "en").strip().lower()
    for m in _EX_PREFIX_RE.finditer(text):
        org = _canon_entity_phrase([m.group(1)])
        if org and not _is_non_entity_phrase(org, allow_multilingual_prose=allow_multilingual_prose):
            found.add(org)

    for line in re.split(r"[\r\n]+", text):
        for seg in re.split(r"(?<=[.!?])\s+|(?<=[:—–])\s+", line):
            s = seg.strip()
            if not s:
                continue
            s_no_bullet = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", s)
            offset = len(s) - len(s_no_bullet)
            covered_spans: list[tuple[int, int]] = []
            for m in _ENTITY_PHRASE_RE.finditer(s):
                words = m.group(1).split()
                while words and words[0].strip(".").lower() in _LEADING_PROSE_CAPS:
                    words.pop(0)
                while words and words[-1].strip(".").lower() in {"i", "we", "my", "our"}:
                    words.pop()
                if not words:
                    continue
                canon = _canon_entity_phrase(words)
                if canon and canon not in employers and not _is_non_entity_phrase(
                    canon, allow_multilingual_prose=allow_multilingual_prose
                ):
                    found.add(canon)
                    covered_spans.append((m.start(), m.end()))
            # German grammar capitalizes every common noun mid-sentence; skip single-word
            # Proper-Noun guessing in German prose while still catching multi-word orgs,
            # Ex-<Org>, employers, acronyms, technologies, years, and metrics.
            if lang_code != "de":
                for m in re.finditer(r"\b([A-Z][a-zA-Z0-9&]{1,})\b", s):
                    if m.start() <= offset:
                        continue
                    if any(a <= m.start() and m.end() <= b for a, b in covered_spans):
                        continue
                    tok = m.group(1)
                    if tok.isupper():
                        continue
                    canon = _canon_entity_phrase([tok])
                    if canon and canon not in employers and not _is_non_entity_phrase(
                        canon, allow_multilingual_prose=allow_multilingual_prose
                    ):
                        found.add(canon)
            for m in _ACRONYM_RE.finditer(s):
                acr = m.group(1)
                if acr in _SAFE_ACRONYMS:
                    continue
                canon = acr.lower()
                if canon not in employers and not _is_non_entity_phrase(
                    canon, allow_multilingual_prose=allow_multilingual_prose
                ):
                    found.add(canon)
    return found


def sanitize_text_injections(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Strip prompt/control/XML/script tags and injected structural Markdown lines."""
    if not text:
        return "", []
    cleaned = str(text)
    stripped_events: list[dict[str, Any]] = []

    def _record(kind: str, snippet: str) -> None:
        item = snippet.strip()
        if item:
            stripped_events.append(
                {"claim": item[:240], "reasons": kind, "ungrounded": {"injection": [item[:120]], "total": 1}}
            )

    cleaned = _CONTROL_CHARS_RE.sub("", cleaned)

    for pat, label in (
        (_DANGEROUS_PAIRED_TAG_RE, "control_tag_injection"),
        (_PAIRED_PROMPT_BLOCK_RE, "control_tag_injection"),
        (_PROMPT_DELIM_RE, "control_tag_injection"),
        (_HTML_COMMENT_RE, "control_tag_injection"),
        (_HTML_TAG_RE, "control_tag_injection"),
    ):
        matches = [m.group(0) for m in pat.finditer(cleaned)]
        if matches:
            for raw_hit in matches:
                _record(label, raw_hit)
            cleaned = pat.sub(" ", cleaned)

    # Remove structural markdown lines AND inline headings/quotes/HRs after sentence terminators
    safe_lines: list[str] = []
    for raw_line in cleaned.splitlines():
        ln = raw_line.strip()
        if not ln:
            continue
        inline_hits = [m.group(0) for m in _INLINE_MD_INJECTION_RE.finditer(ln)]
        if inline_hits:
            for hit in inline_hits:
                _record("markdown_injection", hit)
            ln = _INLINE_MD_INJECTION_RE.sub("", ln).strip()
            if not ln:
                continue
        if (
            _MD_HEADING_LINE_RE.match(ln)
            or _MD_HR_LINE_RE.match(ln)
            or _MD_BLOCKQUOTE_LINE_RE.match(ln)
            or _MD_CODEFENCE_LINE_RE.match(ln)
        ):
            _record("markdown_injection", ln)
            continue
        if "```" in ln:
            _record("markdown_injection", ln)
            ln = ln.replace("```", "").strip()
            if not ln:
                continue
        safe_lines.append(ln)

    result = re.sub(r"[ \t]{2,}", " ", " ".join(safe_lines)).strip()
    return result, stripped_events


def build_ground_corpus(
    master_resume: str = "",
    master_cover: str = "",
    job_title: str = "",
    job_company: str = "",
    profile: dict[str, Any] | None = None,
) -> str:
    """Concatenate the candidate's OWN grounded sources into one allowlist text.

    Deliberately excludes job descriptions and wanted-skill lists so missing JD
    skills never count as grounded candidate facts. ``job_company`` and
    ``job_title`` are isolated behind explicit prefixes so target mentions in a
    cover opening stay controlled without letting target titles bleed into
    resume claims.
    """
    parts = [master_resume or "", master_cover or ""]
    if profile:
        for v in profile.values():
            if isinstance(v, str):
                parts.append(v)
            elif isinstance(v, (list, tuple, set)):
                parts.extend(str(x) for x in v)
    cleaned_parts = [
        "\n".join(
            line
            for line in p.split("\n")
            if not line.startswith((_TARGET_EMPLOYER_PREFIX, _TARGET_ROLE_PREFIX))
        )
        for p in parts
        if p
    ]
    if job_company:
        safe_company = re.sub(r"[\r\n]+", " ", str(job_company)).strip()
        if safe_company:
            cleaned_parts.append(f"{_TARGET_EMPLOYER_PREFIX}{safe_company}")
    if job_title:
        safe_title = re.sub(r"[\r\n]+", " ", str(job_title)).strip()
        if safe_title:
            cleaned_parts.append(f"{_TARGET_ROLE_PREFIX}{safe_title}")
    return "\n".join(p for p in cleaned_parts if p)


def _split_target_markers(corpus: str) -> tuple[str, str, str]:
    candidate_lines: list[str] = []
    target_employers: list[str] = []
    target_roles: list[str] = []
    for line in corpus.split("\n"):
        if line.startswith(_TARGET_EMPLOYER_PREFIX):
            target_employers.append(line[len(_TARGET_EMPLOYER_PREFIX):])
        elif line.startswith(_TARGET_ROLE_PREFIX):
            target_roles.append(line[len(_TARGET_ROLE_PREFIX):])
        else:
            candidate_lines.append(line)
    return "\n".join(candidate_lines), "\n".join(target_employers), "\n".join(target_roles)


def _detect_mixed_script_tokens(text: str) -> list[str]:
    """Identify tokens mixing Latin with Cyrillic or Greek characters (homoglyph spoofing)."""
    if not text:
        return []
    flagged: list[str] = []
    for tok in re.findall(r"[^\s.,;:!?()\[\]{}\"'`]+", text):
        scripts: set[str] = set()
        for ch in tok:
            if not ch.isalpha():
                continue
            name = unicodedata.name(ch, "")
            if name.startswith("LATIN"):
                scripts.add("LATIN")
            elif name.startswith("CYRILLIC"):
                scripts.add("CYRILLIC")
            elif name.startswith("GREEK"):
                scripts.add("GREEK")
        if "LATIN" in scripts and ("CYRILLIC" in scripts or "GREEK" in scripts):
            flagged.append(tok)
    return sorted(set(flagged))


def _fold_unicode(text: str, *, target_language: str = "en") -> str:
    """NFKC fold, strip invisible zero-width chars, and normalize confusable homoglyphs."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text)
    norm = _ZERO_WIDTH_RE.sub("", norm)
    lang = (target_language or "en").strip().lower()
    if lang not in _NON_CYRILLIC_GREEK_LOCALES:
        return norm.translate(_HOMOGLYPH_MAP)
    # In Cyrillic/Greek locales, still translate mixed-script spoof tokens.
    parts = re.split(r"(\s+)", norm)
    out: list[str] = []
    for part in parts:
        if _detect_mixed_script_tokens(part):
            out.append(part.translate(_HOMOGLYPH_MAP))
        else:
            out.append(part)
    return "".join(out)


def extract_credentials_and_seniority(text: str) -> set[str]:
    """Extract elevated seniority/executive titles and academic degree credentials."""
    if not text:
        return set()
    found: set[str] = set()
    for m in _SENIORITY_OR_DEGREE_RE.finditer(text.lower()):
        tok = m.group(1).lower().rstrip(".")
        if tok == "masters" or tok == "master's":
            tok = "masters"
        elif tok == "bachelors":
            tok = "bachelor"
        found.add(tok)
    return found


def _corpus_words(text: str) -> set[str]:
    if not text:
        return set()
    return set(re.findall(r"[a-z0-9äöüßéèêàçñ]+", text.lower()))


def _entity_is_grounded(
    ent: str,
    allowed_low: str,
    allowed_words: set[str],
    *,
    allow_multilingual_prose: bool = False,
) -> bool:
    if re.search(rf"(?<![a-z0-9]){re.escape(ent)}(?![a-z0-9])", allowed_low):
        return True
    parts = [w for w in ent.split() if w and w not in _CONNECTOR_WORDS]
    if not parts:
        return True
    safe_words = allowed_words | _TECH_WORDS | _ROLE_AND_PROSE_WORDS
    if allow_multilingual_prose:
        safe_words = safe_words | _MULTILINGUAL_PROSE_WORDS
    return all(w in safe_words for w in parts)


def find_ungrounded_facts(
    text: str,
    corpus: str,
    *,
    target_language: str = "en",
    allow_target_role_in_opening: bool = False,
) -> dict[str, Any]:
    """Return hard facts present in ``text`` but absent from ``corpus``, by tier."""
    if not text:
        return {
            "technologies": [],
            "years": [],
            "numbers": [],
            "employers": [],
            "entities": [],
            "credentials_and_titles": [],
            "obfuscated": [],
            "total": 0,
        }

    mixed_raw = _detect_mixed_script_tokens(unicodedata.normalize("NFKC", _ZERO_WIDTH_RE.sub("", text)))
    text = _fold_unicode(text, target_language=target_language)
    corpus = _fold_unicode(corpus or "", target_language=target_language)
    candidate_corpus, target_employers, target_roles = _split_target_markers(corpus)
    allow_multilingual = (target_language or "en").strip().lower() != "en"

    text_tech = extract_technologies(text)
    corpus_tech = extract_technologies(candidate_corpus)
    if "golang" in corpus_tech:
        corpus_tech = corpus_tech | {"go"}
    if "go" in corpus_tech:
        corpus_tech = corpus_tech | {"golang"}

    ung_tech = sorted(text_tech - corpus_tech)
    ung_years = sorted(extract_years(text) - extract_years(candidate_corpus))
    ung_nums = sorted(extract_numbers(text) - extract_numbers(candidate_corpus))
    ung_emp = sorted(
        extract_employers(text)
        - extract_employers(candidate_corpus)
        - extract_employers(target_employers)
    )

    cand_creds = extract_credentials_and_seniority(candidate_corpus)
    opening_role_creds: set[str] = set()
    if (
        allow_target_role_in_opening
        and target_roles.strip()
        and _COVER_TARGET_FRAME_RE.search(text)
    ):
        opening_role_creds = extract_credentials_and_seniority(target_roles)
    ung_creds = sorted(extract_credentials_and_seniority(text) - cand_creds - opening_role_creds)

    allowed_entity_text = f"{candidate_corpus}\n{target_employers}".lower()
    if opening_role_creds:
        allowed_entity_text = f"{allowed_entity_text}\n{target_roles.lower()}"
    allowed_words = _corpus_words(allowed_entity_text)
    ung_ent = sorted(
        ent
        for ent in extract_entities(
            text,
            allow_multilingual_prose=allow_multilingual,
            target_language=target_language,
        )
        if not _entity_is_grounded(
            ent,
            allowed_entity_text,
            allowed_words,
            allow_multilingual_prose=allow_multilingual,
        )
    )
    ung_obf = sorted(tok.lower() for tok in mixed_raw)
    return {
        "technologies": ung_tech,
        "years": ung_years,
        "numbers": ung_nums,
        "employers": ung_emp,
        "entities": ung_ent,
        "credentials_and_titles": ung_creds,
        "obfuscated": ung_obf,
        "total": (
            len(ung_tech)
            + len(ung_years)
            + len(ung_nums)
            + len(ung_emp)
            + len(ung_ent)
            + len(ung_creds)
            + len(ung_obf)
        ),
    }


def summarize(prov: dict[str, Any] | None) -> str:
    """Compact human-readable summary of ungrounded facts."""
    if not prov or not prov.get("total"):
        return "all hard facts grounded"
    bits = []
    for tier in (
        "employers",
        "entities",
        "credentials_and_titles",
        "obfuscated",
        "technologies",
        "years",
        "numbers",
    ):
        vals = prov.get(tier) or []
        if vals:
            bits.append(f"{tier}={', '.join(vals[:6])}")
    return "; ".join(bits)


def _split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", text or "") if p.strip()]
    return parts


def strip_ungrounded_sentences(
    text: str,
    corpus: str,
    *,
    fallback: str = "",
    target_language: str = "en",
    allow_target_role_in_opening: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    """Sanitize control/Markdown injections, then strip sentences with ungrounded hard facts."""
    if not (text or "").strip():
        return fallback, []
    sanitized_text, injection_flags = sanitize_text_injections(text)
    if not sanitized_text:
        return fallback, injection_flags

    prov_all = find_ungrounded_facts(
        sanitized_text,
        corpus,
        target_language=target_language,
        allow_target_role_in_opening=allow_target_role_in_opening,
    )
    if prov_all["total"] == 0:
        return sanitized_text.strip(), injection_flags

    kept: list[str] = []
    stripped: list[dict[str, Any]] = list(injection_flags)
    for sent in _split_sentences(sanitized_text):
        sent_prov = find_ungrounded_facts(
            sent,
            corpus,
            target_language=target_language,
            allow_target_role_in_opening=allow_target_role_in_opening,
        )
        if sent_prov["total"] > 0:
            stripped.append(
                {
                    "claim": sent,
                    "reasons": summarize(sent_prov),
                    "ungrounded": sent_prov,
                }
            )
        else:
            kept.append(sent)

    if kept:
        return " ".join(kept), stripped
    return fallback, stripped


def flatten_structured_text(content: Any) -> str:
    parts: list[str] = []

    def _walk(val: Any) -> None:
        if isinstance(val, dict):
            for k, v in val.items():
                if k in (
                    "tailored_for",
                    "gaps",
                    "missing",
                    "groundingReport",
                    "judgeFeedback",
                    "recruiterReview",
                    "language",
                ):
                    continue
                _walk(v)
        elif isinstance(val, list):
            for item in val:
                _walk(item)
        elif isinstance(val, str) and val.strip():
            parts.append(val.strip())

    _walk(content)
    return "\n".join(parts)


def cover_content_to_text(content: Any) -> str:
    """Extract cover-letter prose once from stored content.

    The UI persists masters as ``{body, text, paragraphs}``; flattening every
    string leaf triple-counts the letter and inflates word budgets. Prefer
    ``body`` then ``text``, otherwise assemble the structured fields once.
    """
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, dict):
        return flatten_structured_text(content)
    for key in ("body", "text"):
        val = content.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    parts: list[str] = []
    greeting = str(content.get("greeting") or "").strip()
    if greeting:
        parts.append(greeting)
    opening = str(content.get("opening") or "").strip()
    if opening:
        parts.append(opening)
    paras = content.get("bodyParagraphs") or content.get("paragraphs") or []
    if isinstance(paras, list):
        parts.extend(str(p).strip() for p in paras if str(p).strip())
    closing = str(content.get("closing") or "").strip()
    if closing:
        parts.append(closing)
    return "\n\n".join(parts) if parts else flatten_structured_text(content)


def verify_and_sanitize_resume_content(
    tailored_content: dict[str, Any],
    master_content: dict[str, Any],
    *,
    target_company: str = "",
    target_role: str = "",
    target_language: str = "en",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify structured tailored resume content against master and strip fabrications."""
    master_text = flatten_structured_text(master_content)
    corpus = build_ground_corpus(
        master_resume=master_text,
        job_title=target_role,
        job_company=target_company,
        profile={},
    )
    sanitized = copy.deepcopy(master_content or {})
    flagged: list[dict[str, Any]] = []

    # 1. Summary: keep rewritten summary only after stripping ungrounded sentences.
    candidate_summary = str((tailored_content or {}).get("summary") or "").strip()
    master_summary = str((master_content or {}).get("summary") or "").strip()
    if candidate_summary:
        clean_summary, stripped_sum = strip_ungrounded_sentences(
            candidate_summary,
            corpus,
            fallback=master_summary,
            target_language=target_language,
        )
        sanitized["summary"] = clean_summary
        for item in stripped_sum:
            flagged.append({"section": "summary", **item})

    # 2. Experience: preserve exact master employers/dates/roles count & identity;
    # only allow tailored detail/bullets that pass hard-fact provenance.
    master_exp = list((master_content or {}).get("experience") or [])
    cand_exp = list((tailored_content or {}).get("experience") or [])
    if master_exp:
        verified_exp: list[dict[str, Any]] = []
        for idx, m_item in enumerate(master_exp):
            entry = copy.deepcopy(m_item)
            if idx < len(cand_exp) and isinstance(cand_exp[idx], dict):
                c_item = cand_exp[idx]
                m_detail = str(m_item.get("detail") or "").strip()
                c_detail = str(c_item.get("detail") or "").strip()
                if c_detail:
                    clean_detail, stripped_det = strip_ungrounded_sentences(
                        c_detail,
                        corpus,
                        fallback=m_detail,
                        target_language=target_language,
                    )
                    entry["detail"] = clean_detail
                    for item in stripped_det:
                        flagged.append({"section": f"experience[{idx}].detail", **item})
                if isinstance(m_item.get("bullets"), list) or isinstance(c_item.get("bullets"), list):
                    m_bullets = [str(b) for b in (m_item.get("bullets") or [])]
                    c_bullets = [str(b) for b in (c_item.get("bullets") or m_bullets)]
                    clean_bullets: list[str] = []
                    for b_idx, m_b in enumerate(m_bullets):
                        cand_b = c_bullets[b_idx] if b_idx < len(c_bullets) else m_b
                        clean_b, stripped_b = strip_ungrounded_sentences(
                            cand_b,
                            corpus,
                            fallback=m_b,
                            target_language=target_language,
                        )
                        if clean_b:
                            clean_bullets.append(clean_b)
                        for item in stripped_b:
                            flagged.append(
                                {"section": f"experience[{idx}].bullets[{b_idx}]", **item}
                            )
                    # Reject any extra ungrounded bullets added beyond master count
                    for extra_b in c_bullets[len(m_bullets):]:
                        clean_extra_b, inj_extra = sanitize_text_injections(extra_b)
                        for item in inj_extra:
                            flagged.append({"section": f"experience[{idx}].extra_bullet", **item})
                        if not clean_extra_b:
                            continue
                        prov_extra = find_ungrounded_facts(
                            clean_extra_b, corpus, target_language=target_language
                        )
                        if prov_extra["total"] > 0:
                            flagged.append(
                                {
                                    "section": f"experience[{idx}].extra_bullet",
                                    "claim": clean_extra_b,
                                    "reasons": summarize(prov_extra),
                                    "ungrounded": prov_extra,
                                }
                            )
                    if clean_bullets:
                        entry["bullets"] = clean_bullets
            verified_exp.append(entry)
        # Any extra invented roles beyond master_exp length are stripped and recorded
        for extra_idx, extra_role in enumerate(cand_exp[len(master_exp):], start=len(master_exp)):
            claim_txt = flatten_structured_text(extra_role)
            prov_extra = find_ungrounded_facts(claim_txt, corpus, target_language=target_language)
            flagged.append(
                {
                    "section": f"experience[{extra_idx}]",
                    "claim": claim_txt[:240],
                    "reasons": summarize(prov_extra) if prov_extra["total"] else "extra employer entry not in master",
                    "ungrounded": prov_extra,
                }
            )
        sanitized["experience"] = verified_exp

    # 3. Education & skills stay grounded strictly to master (allowing relevance reordering).
    master_skills = [str(s) for s in ((master_content or {}).get("skills") or [])]
    master_skills_by_low = {s.strip().lower(): s for s in master_skills if s.strip()}
    master_skills_low = set(master_skills_by_low)
    reordered_skills: list[str] = []
    seen_reordered: set[str] = set()
    for extra_skill in (tailored_content or {}).get("skills") or []:
        s_str = str(extra_skill).strip()
        s_low = s_str.lower()
        if s_low in master_skills_by_low:
            if s_low not in seen_reordered:
                seen_reordered.add(s_low)
                reordered_skills.append(master_skills_by_low[s_low])
        elif s_str and s_low not in master_text.lower():
            flagged.append(
                {
                    "section": "skills",
                    "claim": s_str,
                    "reasons": f"technologies={s_low}",
                    "ungrounded": {"technologies": [s_low], "total": 1},
                }
            )
    if reordered_skills:
        for ms in master_skills:
            if ms.strip().lower() not in seen_reordered:
                reordered_skills.append(ms)
        sanitized["skills"] = reordered_skills
    else:
        sanitized["skills"] = master_skills

    # 4. Copy safe metadata fields (`tailored_for`, `highlighted_skills`, `gaps`, `language`)
    if (tailored_content or {}).get("tailored_for"):
        clean_tf, tf_inj = sanitize_text_injections(str(tailored_content["tailored_for"]))
        for item in tf_inj:
            flagged.append({"section": "tailored_for", **item})
        if clean_tf:
            sanitized["tailored_for"] = clean_tf
    if "highlighted_skills" in (tailored_content or {}):
        safe_highlighted: list[str] = []
        for s in tailored_content.get("highlighted_skills") or []:
            raw_s = str(s).strip()
            clean_s, s_inj = sanitize_text_injections(raw_s)
            for item in s_inj:
                flagged.append({"section": "highlighted_skills", **item})
            if not clean_s:
                continue
            folded_s = _fold_unicode(clean_s, target_language=target_language).lower()
            if _detect_mixed_script_tokens(clean_s):
                flagged.append(
                    {
                        "section": "highlighted_skills",
                        "claim": raw_s,
                        "reasons": f"obfuscated={folded_s}",
                        "ungrounded": {"obfuscated": [raw_s.lower()], "total": 1},
                    }
                )
                continue
            if folded_s in master_skills_low or folded_s in _fold_unicode(master_text, target_language=target_language).lower():
                safe_highlighted.append(clean_s)
            else:
                flagged.append(
                    {
                        "section": "highlighted_skills",
                        "claim": raw_s,
                        "reasons": f"technologies={folded_s}",
                        "ungrounded": {"technologies": [folded_s], "total": 1},
                    }
                )
        sanitized["highlighted_skills"] = safe_highlighted
    if "gaps" in (tailored_content or {}):
        sanitized["gaps"] = list(tailored_content.get("gaps") or [])
    if (tailored_content or {}).get("language"):
        sanitized["language"] = tailored_content["language"]

    final_prov = find_ungrounded_facts(
        flatten_structured_text(sanitized), corpus, target_language=target_language
    )
    report = {
        "grounded": final_prov["total"] == 0,
        "strippedCount": len(flagged),
        "flaggedCount": len(flagged),
        "flaggedClaims": flagged,
        "ungrounded": final_prov,
        "summary": (
            f"Stripped {len(flagged)} ungrounded claim(s); {summarize(final_prov)}"
            if flagged
            else summarize(final_prov)
        ),
    }
    return sanitized, report
