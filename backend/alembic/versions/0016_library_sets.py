"""Create ordered multi-location views over existing physical connections."""
from pathlib import Path

from alembic import op

revision = "0016_library_sets"
down_revision = "0015_library_scope"
branch_labels = depends_on = None


def upgrade() -> None:
    ddl = Path(__file__).resolve().parents[1] / "library_sets_0016.sql"
    for statement in ddl.read_text(encoding="utf-8").split(";"):
        if statement.strip():
            op.get_bind().exec_driver_sql(statement)


def downgrade() -> None:
    raise RuntimeError("Restore a matched catalog backup to roll back library sets.")
