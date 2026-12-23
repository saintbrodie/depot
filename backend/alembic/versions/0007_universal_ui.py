"""Add smart collections and reversible bulk change batches."""

import sqlite3
from pathlib import Path

from alembic import op

revision = "0007_universal_ui"
down_revision = "0006_local_ai"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    ddl = Path(__file__).resolve().parents[1] / "universal_ui_0007.sql"
    statement = ""
    for line in ddl.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            bind.exec_driver_sql(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError("Incomplete universal UI migration SQL.")


def downgrade() -> None:
    raise RuntimeError("Restore a validated catalog backup to roll back this migration.")
