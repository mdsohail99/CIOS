"""0001_initial — create all tables in docs/data/schema.md.

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-30
"""
from __future__ import annotations

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Baseline: create_all from the SQLAlchemy metadata (dialect-neutral
    # JSON + TEXT CHECK constraints, per docs/data/migrations.md).
    # Import as the ``src`` package, as the app does (models.py uses
    # relative imports; top-level ``core``/``models`` do not resolve).
    from src.core.database import Base
    from src.models import models  # noqa: F401

    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)


def downgrade() -> None:
    from src.core.database import Base
    from src.models import models  # noqa: F401

    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)
