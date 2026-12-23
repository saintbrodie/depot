"""Photo organization stays separate from legacy file organization."""

from __future__ import annotations

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.catalog import CatalogBase, CatalogItem, CatalogOccurrence, CatalogRelationship
from app.models.library import Library
from app.models.taxonomy import Collection, Tag
from app.models.user import User


class PhotoGroup(CatalogBase):
    __tablename__ = "photo_groups"
    __table_args__ = (UniqueConstraint("library_id", "capture_key", name="uq_photo_group_capture"),)

    id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), primary_key=True)
    library_id: Mapped[str] = mapped_column(ForeignKey(Library.id, ondelete="CASCADE"), index=True)
    capture_key: Mapped[str] = mapped_column(String(1024))
    folder: Mapped[str] = mapped_column(String(1024))


class PhotoLink(CatalogBase):
    """Point to the current observation while retaining prior reviewed evidence."""

    __tablename__ = "photo_links"
    __table_args__ = (Index("ix_photo_links_occurrence_role", "occurrence_id", "role"),)

    group_id: Mapped[str] = mapped_column(ForeignKey(PhotoGroup.id, ondelete="CASCADE"), primary_key=True)
    occurrence_id: Mapped[str] = mapped_column(ForeignKey(CatalogOccurrence.id, ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    relationship_id: Mapped[str] = mapped_column(ForeignKey(CatalogRelationship.id, ondelete="CASCADE"), unique=True)
    source_revision: Mapped[str] = mapped_column(String(128))
    anchor_id: Mapped[str] = mapped_column(ForeignKey(CatalogOccurrence.id, ondelete="CASCADE"))
    anchor_revision: Mapped[str] = mapped_column(String(128))


class PhotoFavorite(CatalogBase):
    __tablename__ = "photo_favorites"

    group_id: Mapped[str] = mapped_column(ForeignKey(PhotoGroup.id, ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey(User.id, ondelete="CASCADE"), primary_key=True)


class PhotoTag(CatalogBase):
    __tablename__ = "photo_tags"

    group_id: Mapped[str] = mapped_column(ForeignKey(PhotoGroup.id, ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[str] = mapped_column(ForeignKey(Tag.id, ondelete="CASCADE"), primary_key=True)


class PhotoCollection(CatalogBase):
    __tablename__ = "photo_collections"

    group_id: Mapped[str] = mapped_column(ForeignKey(PhotoGroup.id, ondelete="CASCADE"), primary_key=True)
    collection_id: Mapped[str] = mapped_column(ForeignKey(Collection.id, ondelete="CASCADE"), primary_key=True)
