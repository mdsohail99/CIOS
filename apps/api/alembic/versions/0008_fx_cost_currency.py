"""0008_fx_cost_currency — record LLM spend with its currency + real FX rate.

Adds the re-denominated cost columns to ``agent_runs`` and
``agent_logs`` (see models.AgentRun): the exact USD cost from
LiteLLM, the converted amount in the user's currency, and the FX
rate / as-of date / source that produced it, so every converted
amount is traceable to a real fetched rate. The legacy ``cost_aud``
column is kept (existing readers still sum it).

Idempotency (same defensive pattern as 0005/0006): ``init_db()``
runs ``create_all`` BEFORE the migrations, so on a fresh database
these columns already exist when this migration runs — each
``add_column`` / ``drop_column`` is guarded by an inspector check,
so the migration converges on a fresh DB, an old DB, and a
half-migrated DB alike instead of failing with "duplicate column".

Revision ID: 0008_fx_cost_currency
Revises: 0007_auth_provider_legacy_seed_cleanup
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0008_fx_cost_currency"
down_revision = "0007_auth_provider_legacy_seed_cleanup"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("cost_usd", sa.Numeric(10, 4)),
    ("cost_amount", sa.Numeric(10, 4)),
    ("cost_currency", sa.String(3)),
    ("cost_fx_rate", sa.Numeric(12, 6)),
    ("cost_fx_as_of", sa.String(10)),
    ("cost_fx_source", sa.String(50)),
)


def _has_column(table: str, column: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return any(col["name"] == column for col in insp.get_columns(table))


def upgrade() -> None:
    for table in ("agent_runs", "agent_logs"):
        for name, coltype in _COLUMNS:
            # Fresh DBs already have the column (create_all runs
            # first in init_db); only add it when it is missing.
            if not _has_column(table, name):
                op.add_column(table, sa.Column(name, coltype, nullable=True))


def downgrade() -> None:
    for table in ("agent_runs", "agent_logs"):
        for name, _coltype in reversed(_COLUMNS):
            if _has_column(table, name):
                op.drop_column(table, name)
