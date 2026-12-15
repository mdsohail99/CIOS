"""Deterministic ATS scorer (V2 ATSScorer parity + V3 ats_score alignment)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from ....services.matching import ats_score as v3_ats_formula
from ....services.matching import canonical_skill, extract_skills_from_text
from .fact_provenance import flatten_structured_text


@dataclass
class ATSReport:
    score: float
    required_present: list[str] = field(default_factory=list)
    required_missing: list[str] = field(default_factory=list)
    nice_to_have_present: list[str] = field(default_factory=list)
    nice_to_have_missing: list[str] = field(default_factory=list)
    similarity_hints: list[tuple[str, str]] = field(default_factory=list)
    v3_score: int = 55


SIMILARITY_MAP = {
    "fastapi": "flask",
    "flask": "fastapi",
    "django": "flask",
    "typescript": "javascript",
    "javascript": "typescript",
    "react": "vue",
    "vue": "react",
    "angular": "react",
    "aws": "gcp",
    "gcp": "aws",
    "azure": "aws",
    "docker": "kubernetes",
    "kubernetes": "docker",
    "terraform": "pulumi",
    "postgresql": "mysql",
    "mysql": "postgresql",
    "mongodb": "postgresql",
    "redis": "memcached",
    "graphql": "rest",
    "rest": "graphql",
}

COMMON_TECH_SKILLS = [
    "python", "java", "javascript", "typescript", "golang", "go", "rust", "c++", "c#", "ruby",
    "php", "swift", "kotlin", "scala", "perl", "r", "matlab",
    "react", "angular", "vue", "svelte", "next.js", "nuxt", "node.js", "express",
    "django", "flask", "fastapi", "spring", "rails", "laravel", "asp.net",
    "postgresql", "mysql", "mongodb", "redis", "elasticsearch", "cassandra", "sqlite",
    "docker", "kubernetes", "terraform", "ansible", "jenkins", "github actions",
    "aws", "gcp", "azure", "heroku", "cloudflare",
    "kafka", "rabbitmq", "nats",
    "graphql", "rest", "grpc",
    "pytorch", "tensorflow", "scikit-learn", "pandas", "numpy",
    "html", "css", "sass", "tailwind", "bootstrap",
    "git", "linux", "bash", "nginx", "apache",
]


class ATSScorer:
    """Deterministic ATS coverage analyzer combining required/nice-to-have weights and V3 formula."""

    def score(
        self,
        job_description: str,
        resume_text: str,
        profile: dict[str, Any] | None = None,
        *,
        required_skills: list[str] | None = None,
    ) -> ATSReport:
        jd_lower = (job_description or "").lower()
        resume_lower = (resume_text or "").lower()
        prof = profile or {}
        profile_skills = self._parse_profile_skills(prof.get("primary_skills", []))

        if required_skills:
            required = [canonical_skill(str(s)) for s in required_skills if str(s).strip()]
            nice_to_have: list[str] = []
        else:
            required = self._extract_required(jd_lower)
            nice_to_have = self._extract_nice_to_have(jd_lower)
            if not required and not nice_to_have:
                required = self._extract_skill_words(jd_lower)

        required_present: list[str] = []
        required_missing: list[str] = []
        nice_to_have_present: list[str] = []
        nice_to_have_missing: list[str] = []
        hints: list[tuple[str, str]] = []

        candidate_skills = list(
            set(
                [canonical_skill(s) for s in profile_skills]
                + [canonical_skill(s) for s in self._extract_skill_words(resume_lower)]
                + extract_skills_from_text(resume_lower)
            )
        )

        for skill in required:
            if self._candidate_has(skill, candidate_skills, resume_lower):
                required_present.append(skill)
            elif skill in SIMILARITY_MAP:
                similar = SIMILARITY_MAP[skill]
                if self._candidate_has(similar, candidate_skills, resume_lower):
                    required_missing.append(skill)
                    hints.append((skill.title(), similar.title()))
                else:
                    required_missing.append(skill)
            else:
                required_missing.append(skill)

        for skill in nice_to_have:
            if self._candidate_has(skill, candidate_skills, resume_lower):
                nice_to_have_present.append(skill)
            elif skill in SIMILARITY_MAP:
                similar = SIMILARITY_MAP[skill]
                if self._candidate_has(similar, candidate_skills, resume_lower):
                    nice_to_have_missing.append(skill)
                    hints.append((skill.title(), similar.title()))
                else:
                    nice_to_have_missing.append(skill)
            else:
                nice_to_have_missing.append(skill)

        weighted_present = len(required_present) * 2 + len(nice_to_have_present)
        weighted_total = len(required) * 2 + len(nice_to_have)
        weighted_pct = round((weighted_present / weighted_total) * 100, 1) if weighted_total else 0.0
        v3_val = v3_ats_formula(len(required_present), len(required))

        return ATSReport(
            score=weighted_pct,
            required_present=required_present,
            required_missing=required_missing,
            nice_to_have_present=nice_to_have_present,
            nice_to_have_missing=nice_to_have_missing,
            similarity_hints=hints,
            v3_score=v3_val,
        )

    def _candidate_has(self, skill: str, candidate_skills: list[str], resume_lower: str) -> bool:
        canon = canonical_skill(skill)
        if canon in candidate_skills or skill in candidate_skills:
            return True
        if len(canon) >= 2 and re.search(rf"(?<![a-z0-9]){re.escape(canon)}(?![a-z0-9])", resume_lower):
            return True
        for cs in candidate_skills:
            if len(cs) >= 3 and len(canon) >= 3 and (canon in cs or cs in canon):
                return True
        return False

    def _extract_required(self, text: str) -> list[str]:
        skills: list[str] = []
        patterns = [
            r"(?:require|must have|required|need|essential|minimum|looking for|seeking|seeks)\s*[:\-]?\s*([^.\n]+)",
            r"(\d+\+?\s*years?\s+(?:of\s+)?experience\s+(?:with|in)?\s*[^.\n]+)",
        ]
        for pat in patterns:
            for match in re.finditer(pat, text, re.IGNORECASE):
                skills.extend(self._extract_skill_words(match.group(1)))
        return list(dict.fromkeys(skills))

    def _extract_nice_to_have(self, text: str) -> list[str]:
        skills: list[str] = []
        patterns = [
            r"(?:nice to have|preferred|bonus|plus|desired|good to have)\s*[:\-]?\s*([^.\n]+)",
        ]
        for pat in patterns:
            for match in re.finditer(pat, text, re.IGNORECASE):
                group_val = match.group(1)
                if group_val:
                    skills.extend(self._extract_skill_words(group_val))
        return list(dict.fromkeys(skills))

    def _extract_skill_words(self, text: str) -> list[str]:
        known = list(dict.fromkeys(list(SIMILARITY_MAP.keys()) + list(SIMILARITY_MAP.values()) + COMMON_TECH_SKILLS))
        text_lower = text.lower()
        found: list[str] = []
        for skill in known:
            if len(skill) >= 2 and re.search(rf"(?<![a-z0-9]){re.escape(skill)}(?![a-z0-9])", text_lower):
                found.append(skill)
        return found

    def _parse_profile_skills(self, raw: Any) -> list[str]:
        if not raw:
            return []
        if isinstance(raw, list):
            return [str(s).strip().lower() for s in raw if str(s).strip()]
        raw_str = str(raw).strip()
        if raw_str.startswith("["):
            try:
                parsed = json.loads(raw_str)
                if isinstance(parsed, list):
                    return [str(s).strip().lower() for s in parsed if str(s).strip()]
            except (ValueError, TypeError):
                return []
        return [s.strip().lower() for s in raw_str.split(",") if s.strip()]


def score_before_after(
    master_content: dict[str, Any],
    tailored_content: dict[str, Any],
    job: dict[str, Any],
) -> tuple[int, int, ATSReport]:
    """Compute canonical V3 ATS score before and after tailoring plus detailed ATSReport."""
    scorer = ATSScorer()
    title = str(job.get("title") or "")
    desc = str(job.get("description") or "")
    req_raw = job.get("required_skills") or extract_skills_from_text(f"{title} {desc}")
    required = [canonical_skill(str(s)) for s in req_raw if str(s).strip()]

    master_text = flatten_structured_text(master_content)
    tailored_text = flatten_structured_text(tailored_content)

    master_report = scorer.score(desc, master_text, required_skills=required)
    tailored_report = scorer.score(desc, tailored_text, required_skills=required)
    return master_report.v3_score, tailored_report.v3_score, tailored_report
