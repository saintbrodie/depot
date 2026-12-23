"""Add private, restartable ZIP export requests."""

from pathlib import Path

from alembic import op

revision = "0005_zip_exports"
down_revision = "0004_folder_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ddl = Path(__file__).resolve().parents[1] / "zip_exports_0005.sql"
    op.get_bind().exec_driver_sql(ddl.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise RuntimeError("Restore a validated catalog backup to roll back this migration.")
