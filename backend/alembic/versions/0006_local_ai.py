"""Add local AI hosts, incremental vectors, observations, review suggestions, and content hashes."""

import sqlite3
from pathlib import Path

from alembic import op

revision = "0006_local_ai"
down_revision = "0005_zip_exports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    ddl = Path(__file__).resolve().parents[1] / "local_ai_0006.sql"
    statement = ""
    for line in ddl.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            bind.exec_driver_sql(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError("Incomplete local AI migration SQL.")


def downgrade() -> None:
    raise RuntimeError("Restore a validated catalog backup to roll back this migration.")
