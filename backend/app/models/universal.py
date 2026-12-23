"""Additive ORM models for M8 smart collections and reversible bulk change batches."""

from __future__ import annotations

from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.catalog import CatalogBase
from app.models.user import User


class SmartCollection(CatalogBase):
    __tablename__ = "smart_collections"
    __table_args__ = (
        Index("ix_smart_collections_scope_owner", "scope", "owner_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(140))
    slug: Mapped[str] = mapped_column(String(140))
    description: Mapped[str] = mapped_column(Text, default="")
    scope: Mapped[str] = mapped_column(String(24), default="team")
    project_code: Mapped[str | None] = mapped_column(String(80))
    color: Mapped[str] = mapped_column(String(24), default="#38bdf8")
    owner_id: Mapped[str | None] = mapped_column(ForeignKey(User.id, ondelete="SET NULL"))
    query_version: Mapped[str] = mapped_column(String(16), default="1")
    definition_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[str] = mapped_column(String(40))


class BulkChangeBatch(CatalogBase):
    __tablename__ = "bulk_change_batches"
    __table_args__ = (
        Index("ix_bulk_change_batches_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey(User.id, ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(48))
    summary_json: Mapped[str] = mapped_column(Text, default="{}")
    undo_snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    reverted_at: Mapped[str | None] = mapped_column(String(40))
    reverted_by: Mapped[str | None] = mapped_column(ForeignKey(User.id, ondelete="SET NULL"))
    created_at: Mapped[str] = mapped_column(String(40))
