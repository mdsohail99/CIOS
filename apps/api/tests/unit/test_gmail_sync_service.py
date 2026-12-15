"""Gmail move guard (design §8, wave-2c).

The Gmail implementation moved verbatim from ``routers/email.py`` to
``services/gmail_sync.py``; the router keeps only endpoints. Static
guard (same pattern as ``test_no_router_imports_another_router``):
the router must no longer *define* the moved names, the service must
define them, and the scheduler must import them from the service —
not from the router.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
from fastapi import HTTPException

SRC = Path(__file__).resolve().parents[2] / "src"

MOVED_NAMES = {
    "_load_gmail_client", "_register_oauth_state", "_consume_oauth_state",
    "_gmail_redirect_uri", "_google_client_credentials",
    "classify_email", "process_email",
}
MOVED_CONSTANTS = {"KIND_MAP", "STATUS_ORDER", "ALLOWED_DOMAINS"}


def _defined_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_router_no_longer_defines_gmail_implementation():
    defined = _defined_names(SRC / "routers" / "email.py")
    assert MOVED_NAMES.isdisjoint(defined), (
        f"routers/email.py still defines: {sorted(MOVED_NAMES & defined)}")
    assert MOVED_CONSTANTS.isdisjoint(defined), (
        f"routers/email.py still defines: {sorted(MOVED_CONSTANTS & defined)}")


def test_gmail_sync_service_defines_moved_names():
    defined = _defined_names(SRC / "services" / "gmail_sync.py")
    assert MOVED_NAMES <= defined, f"missing from gmail_sync.py: {sorted(MOVED_NAMES - defined)}"
    assert MOVED_CONSTANTS <= defined, f"missing from gmail_sync.py: {sorted(MOVED_CONSTANTS - defined)}"


def test_router_imports_moved_names_from_service():
    source = (SRC / "routers" / "email.py").read_text(encoding="utf-8")
    assert "from ..services.gmail_sync import" in source
    assert "from ..routers.email import" not in source
    assert "from .gmail_sync import" not in source  # router is not in services/


def test_scheduler_imports_from_gmail_sync_not_router():
    source = (SRC / "services" / "email_scheduler.py").read_text(encoding="utf-8")
    assert "from .gmail_sync import _load_gmail_client, handle_interview_invite, process_email" in source
    assert "from ..routers.email import" not in source


def test_moved_functions_are_the_same_objects():
    # The router re-exports the moved names so pre-existing imports
    # (tests, gmail_client fallback) keep working; they must be the
    # service's objects, not copies.
    import src.routers.email as router_email
    from src.services import gmail_sync

    for name in ("_load_gmail_client", "process_email", "classify_email"):
        assert getattr(router_email, name) is getattr(gmail_sync, name), name


def test_classify_email_from_service():
    from src.services.gmail_sync import classify_email

    assert classify_email("Job offer — Software Engineer", "hiring@acme.example") == ("offer", 0.92)
    assert classify_email("Interview invitation", "hiring@acme.example") == ("interview", 0.88)
    assert classify_email("We regret to inform you", "hiring@acme.example") == ("rejection", 0.88)
    assert classify_email("Hello", "friend@example.com") == ("other", 0.5)


def test_process_email_disallowed_domain_still_403(db, user, monkeypatch):
    from src.services import gmail_sync
    from src.services.gmail_sync import process_email

    monkeypatch.setattr(gmail_sync, "ALLOWED_DOMAINS", ["acme.example"])
    with pytest.raises(HTTPException) as excinfo:
        process_email(db, user, gmail_id="gmail-403", subject="Thank you for applying",
                      sender="hiring@other.example")
    assert excinfo.value.status_code == 403
    assert gmail_sync.ALLOWED_DOMAINS == ["acme.example"]


def test_load_gmail_client_from_service():
    from src.services.gmail_sync import _load_gmail_client

    client = _load_gmail_client()
    assert hasattr(client, "sync_gmail_for_user")
    assert client.SCOPES == ["https://www.googleapis.com/auth/gmail.readonly",
                             "https://www.googleapis.com/auth/gmail.send"]
