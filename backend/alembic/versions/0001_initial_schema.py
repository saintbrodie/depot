"""Initial Depot schema with FTS5 full-text index.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-23
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app import models  # noqa: F401
from app.database import Base

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FTS5_CREATE_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS assets_fts USING fts5(
    asset_id UNINDEXED,
    title,
    original_name,
    description,
    publisher,
    category_name,
    subcategory,
    tags_text,
    filenames_text,
    technical_text,
    notes_text,
    tokenize='unicode61 remove_diacritics 2'
);
"""


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    if bind.dialect.name == "sqlite":
        op.execute(sa.text(FTS5_CREATE_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        op.execute(sa.text("DROP TABLE IF EXISTS assets_fts"))
    Base.metadata.drop_all(bind=bind)
