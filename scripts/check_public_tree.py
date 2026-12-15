"""Verify the tracked git tree is clean for the public `main` release branch.

Usage:
    python scripts/check_public_tree.py

Exits 0 if all tracked files comply with the public-release allowlist and
hygiene rules; exits 1 listing every violation otherwise.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_PATH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("dev/e2e test folder", re.compile(r"^tests/")),
    ("unused infra scaffold", re.compile(r"^(?:infra/|docker-compose\.yaml$)")),
    ("empty prototype/taxonomy scaffold", re.compile(r"^(?:prototype/|packages/skills-taxonomy/)")),
    ("internal docs (only docs/api/openapi.yaml allowed)", re.compile(r"^docs/(?!api/openapi\.yaml$)")),
    ("owner-only distribution doc", re.compile(r"(?:^|/)DISTRIBUTION-SETUP\.md$")),
    ("dev-only release sync helper", re.compile(r"^scripts/sync_dev_to_main\.py$")),
    ("redundant .gitkeep placeholder", re.compile(r"(?:^|/)\.gitkeep$")),
    ("local env file", re.compile(r"(?:^|/)\.env(?:\.|$)")),
    ("local database/backup/log artifact", re.compile(r"\.(?:db|sqlite|sqlite3|bak|log)$")),
)

ALLOWED_EXACT_PATHS = frozenset({".env.example"})

FORBIDDEN_CONTENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("internal hidden_files ref", re.compile(r"hidden_" + r"files")),
    ("internal owner decision note", re.compile(r"owner decision " + r"2026-11-30", re.IGNORECASE)),
    ("UTF-8 mojibake em-dash", re.compile("\u00e2\u20ac\u201d")),
)

_FORBIDDEN_EMAIL_SHA256 = frozenset({
    "aac1a43673ec4c8d7444ac14371d03e20fcb87dbe50605974081f691a9e5a842",
})
_FORBIDDEN_WINUSER_SHA256 = frozenset({
    "dfaf9ed95da8d1e28edc338c1b660723841de8d58bd70a5de12d33dec4eea3dd",
})
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_WIN_USER_RE = re.compile(r"C:\\Users\\([^\\\s\"']+)", re.IGNORECASE)

SELF_REL = "scripts/check_public_tree.py"


def _tracked_files() -> list[str]:
    out = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=REPO_ROOT, text=True, encoding="utf-8", errors="replace"
    )
    return [p for p in out.split("\0") if p]


def check_paths(paths: list[str]) -> list[str]:
    violations: list[str] = []
    for path in paths:
        if path in ALLOWED_EXACT_PATHS:
            continue
        for reason, pat in FORBIDDEN_PATH_PATTERNS:
            if pat.search(path):
                violations.append(f"[PATH] {path} ({reason})")
                break
    return violations


def check_contents(paths: list[str]) -> list[str]:
    violations: list[str] = []
    for rel in paths:
        if rel == SELF_REL:
            continue
        full = REPO_ROOT / rel
        if not full.is_file():
            continue
        try:
            raw = full.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="ignore")
        for reason, pat in FORBIDDEN_CONTENT_PATTERNS:
            if pat.search(text):
                violations.append(f"[CONTENT] {rel} ({reason})")
        if any(hashlib.sha256(m.lower().encode()).hexdigest() in _FORBIDDEN_EMAIL_SHA256 for m in _EMAIL_RE.findall(text)):
            violations.append(f"[CONTENT] {rel} (personal email)")
        if any(hashlib.sha256(m.lower().encode()).hexdigest() in _FORBIDDEN_WINUSER_SHA256 for m in _WIN_USER_RE.findall(text)):
            violations.append(f"[CONTENT] {rel} (personal Windows user path)")
    return violations


def main() -> int:
    paths = _tracked_files()
    violations = check_paths(paths) + check_contents(paths)
    if violations:
        print(f"FAIL: {len(violations)} public-tree hygiene violation(s) found:", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print(f"OK: public release tree is clean ({len(paths)} tracked files).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
