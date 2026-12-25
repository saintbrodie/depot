"""Virtual organization models: categories, tags, collections, favorites, and notes."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return str(uuid.uuid4())


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    icon: Mapped[str] = mapped_column(String(64), nullable=False, default="box")
    color: Mapped[str] = mapped_column(String(32), nullable=False, default="#38bdf8")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    assets = relationship("Asset", back_populates="category")


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True, index=True)
    color: Mapped[str] = mapped_column(String(32), nullable=False, default="#64748b")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    asset_tags = relationship("AssetTag", back_populates="tag", cascade="all, delete-orphan")


class AssetTag(Base):
    __tablename__ = "asset_tags"
    __table_args__ = (UniqueConstraint("item_id", "tag_id", name="uq_asset_tag_item"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    item_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="CASCADE"), nullable=True, index=True
    )
    tag_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tags.id", ondelete="CASCADE"), nullable=False, index=True
    )
    added_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    provenance: Mapped[str] = mapped_column(String(32), nullable=False, default="legacy")

    asset = relationship("Asset", back_populates="asset_tags")
    tag = relationship("Tag", back_populates="asset_tags")

    def __init__(self, **kwargs):
        if kwargs.get("item_id") is None and kwargs.get("asset_id") is not None:
            kwargs["item_id"] = kwargs["asset_id"]
        super().__init__(**kwargs)


class Collection(Base):
    __tablename__ = "collections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    slug: Mapped[str] = mapped_column(String(180), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scope: Mapped[str] = mapped_column(String(24), nullable=False, default="team", index=True)  # personal|team|project
    project_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    color: Mapped[str] = mapped_column(String(32), nullable=False, default="#f59e0b")
    owner_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    owner = relationship("User")
    asset_links = relationship("CollectionAsset", back_populates="collection", cascade="all, delete-orphan")


class CollectionAsset(Base):
    __tablename__ = "collection_assets"
    __table_args__ = (UniqueConstraint("collection_id", "item_id", name="uq_collection_item"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    collection_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("collections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    item_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="CASCADE"), nullable=True, index=True
    )
    added_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    provenance: Mapped[str] = mapped_column(String(32), nullable=False, default="legacy")

    collection = relationship("Collection", back_populates="asset_links")
    asset = relationship("Asset", back_populates="collection_links")

    def __init__(self, **kwargs):
        if kwargs.get("item_id") is None and kwargs.get("asset_id") is not None:
            kwargs["item_id"] = kwargs["asset_id"]
        super().__init__(**kwargs)


class Favorite(Base):
    __tablename__ = "favorites"
    __table_args__ = (UniqueConstraint("user_id", "item_id", name="uq_favorite_user_item"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    item_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="CASCADE"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    provenance: Mapped[str] = mapped_column(String(32), nullable=False, default="legacy")

    user = relationship("User")
    asset = relationship("Asset", back_populates="favorites")

    def __init__(self, **kwargs):
        if kwargs.get("item_id") is None and kwargs.get("asset_id") is not None:
            kwargs["item_id"] = kwargs["asset_id"]
        super().__init__(**kwargs)


class AssetNote(Base):
    __tablename__ = "asset_notes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    item_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    visibility: Mapped[str] = mapped_column(String(24), nullable=False, default="team")  # private|team|admin
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    asset = relationship("Asset", back_populates="notes")
    user = relationship("User")

    def __init__(self, **kwargs):
        if kwargs.get("item_id") is None and kwargs.get("asset_id") is not None:
            kwargs["item_id"] = kwargs["asset_id"]
        super().__init__(**kwargs)
