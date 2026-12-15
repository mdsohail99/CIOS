"""0009_rename_cost_cap_key — rename the stored provider cost-cap key.

The provider security settings live in the ``config`` table
(``plugin_id = 'provider:<id>'``, ``key = 'security'``) as a JSON
object. F3 re-denominated the cap's VALUE in the user's effective
currency, but the key inside that JSON was still named
``costCapAudPerMonth`` — a lie in the stored data, the API, and the
Settings surface. F13 renames the key to ``costCapPerMonth``
everywhere (API fields, frontend types, tests, openapi.yaml); this
migration renames the stored key itself.

Idempotency (same defensive pattern as 0005/0006/0008): ``init_db()``
runs ``create_all`` BEFORE the migrations, so on a fresh database
there is no legacy key to rename and this is a no-op. On an old
database the legacy key is renamed in place; on a half-migrated
database (both keys present — e.g. a new write landed between a
partial run and a retry) the new key's value wins and the legacy
key is dropped, never overwriting the new value with the old one.
Only provider security rows are touched; no other ``config`` row
is read or written. The downgrade mirrors the upgrade (new key's
value wins in the other direction).

Revision ID: 0009_rename_cost_cap_key
Revises: 0008_fx_cost_currency
Create Date: 2026-12-01
"""
from __future__ import annotations

import json
import logging

import sqlalchemy as sa

from alembic import op

revision = "0009_rename_cost_cap_key"
down_revision = "0008_fx_cost_currency"
branch_labels = None
depends_on = None

log = logging.getLogger(__name__)

OLD_KEY = "costCapAudPerMonth"
NEW_KEY = "costCapPerMonth"


def _rename_key(bind, *, old: str, new: str) -> int:
    """Rename ``old`` to ``new`` inside every provider security JSON
    value in the ``config`` table. Returns the number of rows changed.
    A no-op when the table is absent, when no row carries the old
    key, and when a row already carries only the new key. When a row
    carries both keys, the ``new`` value is kept and ``old`` is
    dropped (the newer write wins either way)."""
    if "config" not in sa.inspect(bind).get_table_names():
        return 0
    config = sa.Table("config", sa.MetaData(), autoload_with=bind)
    rows = bind.execute(
        sa.select(config.c.id, config.c.value).where(
            config.c.plugin_id.like("provider:%"),
            config.c.key == "security",
        )
    ).fetchall()
    changed = 0
    for row_id, value in rows:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                continue
        if not isinstance(value, dict) or old not in value:
            continue
        updated = dict(value)
        if new not in updated:
            updated[new] = updated[old]
        del updated[old]
        bind.execute(
            config.update().where(config.c.id == row_id).values(value=updated)
        )
        changed += 1
    if changed:
        log.info("Renamed stored provider cost-cap key %r -> %r in %d row(s).",
                 old, new, changed)
    return changed


def upgrade() -> None:
    _rename_key(op.get_bind(), old=OLD_KEY, new=NEW_KEY)


def downgrade() -> None:
    _rename_key(op.get_bind(), old=NEW_KEY, new=OLD_KEY)
