"""Alembic environment configured for Depot SQLAlchemy 2.0 models."""

from __future__ import annotations

from contextlib import nullcontext
from logging.config import fileConfig

from alembic import context
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, pool

from app import models  # noqa: F401 - register all models on Base.metadata
from app.config import get_settings
from app.database import Base
from app.models.catalog import CatalogBase
from app.models import ai as _ai  # noqa: F401 - register local AI tables
from app.models import universal as _universal  # noqa: F401 - register M8 universal UI tables
from app.models import photography as _photography  # noqa: F401 - register catalog tables
from app.services.schema import CatalogSchemaError, catalog_lock, catalog_path, upgrade_sqlite

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = [Base.metadata, CatalogBase.metadata]


def run_migrations_online() -> None:
    engine = config.attributes.get("engine")
    owned_engine = engine is None
    if owned_engine:
        engine = create_engine(get_settings().resolved_database_url, poolclass=pool.NullPool)
    invocation = getattr(config.cmd_opts, "cmd", None)
    operation = invocation[0].__name__ if invocation else "upgrade"

    def apply(connection) -> None:
        context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()

    try:
        path = catalog_path(engine)
        if operation in {"current", "check", "revision"}:
            with engine.connect() as connection:
                apply(connection)
            return
        if operation != "upgrade":
            raise CatalogSchemaError("Only forward catalog upgrades are allowed. Restore a verified backup for recovery.")
        head = ScriptDirectory.from_config(config).get_current_head()
        requested = context.get_revision_argument()
        if requested != head:
            raise CatalogSchemaError("Upgrade to the complete catalog head.")
        lock = nullcontext() if config.attributes.get("locked") else catalog_lock(path)
        with lock, engine.begin() as connection:
            upgrade_sqlite(
                connection, path, head, lambda: apply(connection),
                allow_existing=not config.attributes.get("startup", False),
            )
    finally:
        if owned_engine:
            engine.dispose()


if context.is_offline_mode():
    raise CatalogSchemaError("Catalog upgrades require a live connection for schema and backup validation.")
else:
    run_migrations_online()
