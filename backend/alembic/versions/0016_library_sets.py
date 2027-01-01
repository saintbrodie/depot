"""Create ordered multi-location views over existing physical connections."""
import sqlite3
from pathlib import Path

from alembic import op

revision = "0016_library_sets"
down_revision = "0015_library_scope"
branch_labels = depends_on = None


def upgrade() -> None:
    ddl = Path(__file__).resolve().parents[1] / "library_sets_0016.sql"
    statement = ""
    for line in ddl.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            op.get_bind().exec_driver_sql(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError("Incomplete library sets migration.")


def downgrade() -> None:
    raise RuntimeError("Restore a matched catalog backup to roll back library sets.")
