"""Shared unit-test helpers.

Lives in its own module (not ``conftest.py``) because ``tests/evals`` also
has a ``conftest.py``: pytest imports both as the top-level module
``conftest``, so ``from _helpers import ...`` resolved to whichever was
imported first and broke collection when both suites ran in one
invocation. Importing ``_helpers`` is unambiguous.
"""
from __future__ import annotations

import hashlib
import os
import sys
import uuid

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("CIOS_INSTALL_TOKEN", "test-install-token-01")
os.environ.setdefault("CIOS_JWT_SECRET", "test-jwt-secret-1234")
os.environ.setdefault("CIOS_VAULT_BACKEND", "env")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from src.core.database import Base, get_db
from src.main import app
from src.models.models import Job, Resume, Settings

ENGINE = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSession = sessionmaker(bind=ENGINE, autoflush=False, autocommit=False, future=True)
Base.metadata.create_all(bind=ENGINE)

HEADERS = {"X-CIOS-Install-Token": "test-install-token-01"}


def _override_db():
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = _override_db


def make_job(db, **overrides):
    title = overrides.pop("title", "Software Engineer")
    company = overrides.pop("company", "Acme Pty Ltd")
    location = overrides.pop("location", "Perth, WA")
    desc = overrides.pop("description", "Build software with Python and React in Perth.")
    job = Job(id=str(uuid.uuid4()), source=overrides.pop("source", "adzuna"),
              external_id=overrides.pop("external_id", str(uuid.uuid4())),
              content_hash=hashlib.sha256(f"{title}|{company}|{location}|{desc}".encode()).hexdigest(),
              title=title, company=company, location=location, job_type=overrides.pop("job_type", "full-time"),
              salary_currency=overrides.pop("salary_currency", "AUD"), salary_min=overrides.pop("salary_min", 90000),
              salary_max=overrides.pop("salary_max", 120000), pay_period="year",
              salary_disclosed=overrides.pop("salary_disclosed", True), description=desc,
              url=overrides.pop("url", "https://example.com/job/1"), scam_signals=[], scam_score=0, **overrides)
    db.add(job)
    db.commit()
    return job


def make_master_resume(db, user, *, approved=True):
    content = {"name": "Test User", "skills": ["python", "react", "sql"],
               "experience": [{"role": "Software Engineer", "company": "Acme"}]}
    latest = db.query(Resume).filter(Resume.user_id == user.id, Resume.kind == "master").order_by(Resume.version.desc()).first()
    r = Resume(id=str(uuid.uuid4()), user_id=user.id, kind="master", version=(latest.version + 1) if latest else 1,
               approved=approved, content=content)
    db.add(r)
    db.commit()
    return r


def set_auto_mode(db, user, cap=10):
    s = db.query(Settings).filter(Settings.user_id == user.id).first()
    if not s:
        s = Settings(id=str(uuid.uuid4()), user_id=user.id, mode="auto", auto_cap_per_day=cap)
        db.add(s)
    else:
        s.mode = "auto"
        s.auto_cap_per_day = cap
    db.commit()
    return s
