"""Assign permanent readable addresses to asset pages."""

import sqlite3
from pathlib import Path

from alembic import op

revision = "0014_asset_routes"
down_revision = "0013_inference_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    ddl = Path(__file__).resolve().parents[1] / "asset_routes_0014.sql"
    statement = ""
    for line in ddl.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            bind.exec_driver_sql(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError("Incomplete asset URL migration SQL.")


def downgrade() -> None:
    raise RuntimeError("Restore a validated catalog backup to roll back this migration.")
