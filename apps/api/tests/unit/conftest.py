"""Unit-test fixtures: in-memory SQLite, TestClient, install-token auth."""
from __future__ import annotations

import os

import pytest

# Shared state (engine, session factory, DB override, helpers) lives in
# ``_helpers`` so both this suite and ``tests/evals`` can be collected in
# one invocation without the two ``conftest`` modules colliding.
# Imported first: it sets the test env vars before any src import.
from _helpers import (  # noqa: F401  (re-exported for test modules)
    HEADERS,
    TestingSession,
    _override_db,
    app,
    make_job,
    make_master_resume,
    set_auto_mode,
)
from fastapi.testclient import TestClient
from sqlalchemy import delete


@pytest.fixture(autouse=True)
def _clean_db(db):
    """Per-test isolation: the in-memory DB is shared across the run."""
    from src.models.models import (
        AgentInputRequest,
        AgentLog,
        AgentMessage,
        AgentPlaybook,
        AgentRun,
        AgentThread,
        Application,
        ApplicationBatch,
        ApplicationBatchItem,
        ApplicationEvent,
        AuditLog,
        AutomationRule,
        Base,
        Blocklist,
        CalendarEvent,
        ConfigEntry,
        CoverLetter,
        Email,
        EmailAccount,
        FollowUp,
        FollowUpTemplate,
        Interview,
        InterviewPrep,
        Job,
        JobSkill,
        MarketSkill,
        ModeHistory,
        NetworkingContact,
        Notification,
        Offer,
        Profile,
        QaMemory,
        RejectionLearningEvent,
        Resume,
        RevokedRefreshToken,
        Rule,
        SalaryInsight,
        SavedSearch,
        Settings,
        Skill,
        User,
        UserSkill,
        VoiceSession,
    )
    db.rollback()
    doc_reviews_tbl = Base.metadata.tables.get("document_reviews")
    if doc_reviews_tbl is not None:
        db.execute(doc_reviews_tbl.delete())
    for model in (ApplicationEvent, AuditLog, AgentMessage, AgentThread, AgentInputRequest,
                  AgentLog, AgentRun, QaMemory, AgentPlaybook,
                  ApplicationBatchItem, ApplicationBatch,
                  EmailAccount, Email, Interview, InterviewPrep, FollowUp, FollowUpTemplate,
                  Offer, CalendarEvent, VoiceSession,
                  Notification, UserSkill, JobSkill, MarketSkill,
                  RejectionLearningEvent, NetworkingContact, Application,
                  Resume, CoverLetter, SavedSearch, SalaryInsight,
                  AutomationRule, Rule, Blocklist, ModeHistory,
                  Settings, Profile, ConfigEntry, RevokedRefreshToken, Job, Skill, User):
        db.execute(delete(model))
    db.commit()
    yield


@pytest.fixture(autouse=True)
def _clean_vault():
    """Per-test isolation for the vault's env backend: ``set_secret``
    writes to ``os.environ`` (``CIOS_SECRET_*``), which ``_clean_db``
    never wipes — and secret names embed the user id. The per-install
    holder id is deterministic (derived from the install token), so a
    key stored by one test would otherwise leak into the next test for
    the same holder (previously masked because every test got a fresh
    random seed-user id). Snapshot the pre-test entries and restore
    them afterwards."""
    prefix = "CIOS_SECRET_"
    before = {k: v for k, v in os.environ.items() if k.startswith(prefix)}
    yield
    for key in [k for k in os.environ if k.startswith(prefix) and k not in before]:
        del os.environ[key]
    os.environ.update(before)


@pytest.fixture(autouse=True)
def _clean_browser_store():
    """Per-test isolation for the process-global browser session store
    (``src/plugins/agent/browser_store.py``): the in-memory registry is
    shared across the whole pytest process, and every chat-driven
    browser open registers a session for the (single) holder user.
    Without this, a session left by an earlier test leaks into the
    next one — ``GET /api/v1/agent/browser`` returns a stale session
    instead of ``{"session": None}``. Cleared before and after each
    test so a test can never observe — or leave — a stale session."""
    from src.plugins.agent import browser_store

    browser_store.clear_all()
    yield
    browser_store.clear_all()


@pytest.fixture(autouse=True)
def _clean_event_bus():
    """Per-test isolation for the process-global event bus
    (``src/core/event_bus.py``): subscribers are process-global, and
    only two test modules reset the bus themselves. A subscriber left
    by an earlier test (e.g. a failing one, or one bound to a closed
    DB session) would otherwise fire — or swallow / duplicate work —
    in a later test. Cleared before and after each test; modules that
    need subscribers register them in their own fixture afterwards."""
    from src.core.event_bus import reset

    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _clean_tailnet():
    """Per-test isolation for the process-global TailnetManager singleton."""
    from src.core.tailnet import reset_tailnet_manager

    reset_tailnet_manager()
    yield
    reset_tailnet_manager()


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture()
def db():
    session = TestingSession()
    yield session
    session.close()


@pytest.fixture()
def user(db):
    # Auth via the per-install token resolves to the per-install
    # holder (derived from the install token, no baked-in identity);
    # fixtures use that same identity via the production helper.
    from src.core.security import get_local_install_user

    return get_local_install_user(db)

