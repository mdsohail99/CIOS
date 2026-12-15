"""Alembic env — SQLite local / PostgreSQL cloud share one history."""
from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Import as the ``src`` package (as the app and tests do): models.py uses
# relative imports (``from ..core.database import Base``), so importing
# it as top-level ``models`` fails. The alembic run must use the same
# package path as the application.
from src.core.database import Base  # noqa: E402
from src.models import models  # noqa: E402,F401

config = context.config
if config.config_file_name is not None:
    # NOTE (2026-12-01, test-isolation): fileConfig() defaults to
    # disable_existing_loggers=True, which sets disabled=True on every
    # logger created before the migration runs — including the
    # application's own loggers (e.g. src.core.event_bus). After any
    # in-process Alembic run (migration tests, or init_db() on real
    # startup) those loggers went silent: event-bus handler failures
    # were never logged and caplog saw nothing, which made
    # test_failing_subscriber_never_breaks_publisher fail whenever
    # it ran after a migration test in the same process. Alembic's own
    # loggers (root/sqlalchemy/alembic) are still configured from the
    # ini; only the stomping of pre-existing loggers is disabled.
    fileConfig(config.config_file_name, disable_existing_loggers=False)
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = os.environ.get("CIOS_DATABASE_URL") or config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    cfg = config.get_section(config.config_ini_section, {})
    cfg["sqlalchemy.url"] = os.environ.get("CIOS_DATABASE_URL") or cfg.get("sqlalchemy.url", "sqlite:///./cios.db")
    connectable = engine_from_config(cfg, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
