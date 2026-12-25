"""Asset catalog, versions, links, previews, manifests, and embeddings models."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return str(uuid.uuid4())


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("library_id", "relative_path", name="uq_assets_library_relpath"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    library_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("libraries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    relative_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    publisher: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)

    category_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("categories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    subcategory: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)

    package_format: Mapped[str] = mapped_column(String(64), nullable=False, default="extracted_folder", index=True)
    total_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_mtime: Mapped[float | None] = mapped_column(Float, nullable=True)
    content_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False, default="")

    ue_versions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    technical_metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    availability_status: Mapped[str] = mapped_column(String(32), nullable=False, default="available", index=True)
    enrichment_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    manual_override_fields_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    view_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    download_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_viewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    indexed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    library = relationship("Library", back_populates="assets")
    category = relationship("Category", back_populates="assets")
    versions = relationship("AssetVersion", back_populates="asset", cascade="all, delete-orphan")
    links = relationship("AssetLink", back_populates="asset", cascade="all, delete-orphan")
    previews = relationship("AssetPreview", back_populates="asset", cascade="all, delete-orphan")
    manifest = relationship(
        "AssetFileManifest", back_populates="asset", uselist=False, cascade="all, delete-orphan"
    )
    asset_tags = relationship("AssetTag", back_populates="asset", cascade="all, delete-orphan")
    collection_links = relationship("CollectionAsset", back_populates="asset", cascade="all, delete-orphan")
    favorites = relationship("Favorite", back_populates="asset", cascade="all, delete-orphan")
    notes = relationship("AssetNote", back_populates="asset", cascade="all, delete-orphan")
    embedding = relationship(
        "AssetEmbedding", back_populates="asset", uselist=False, cascade="all, delete-orphan"
    )


class AssetVersion(Base):
    __tablename__ = "asset_versions"
    __table_args__ = (
        UniqueConstraint("asset_id", "relative_path", name="uq_asset_versions_relpath"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    asset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    ue_version: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    package_format: Mapped[str] = mapped_column(String(64), nullable=False, default="zip")
    relative_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    part_paths_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    source_mtime: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    availability_status: Mapped[str] = mapped_column(String(32), nullable=False, default="available")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    asset = relationship("Asset", back_populates="versions")


class AssetLink(Base):
    __tablename__ = "asset_links"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    asset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    normalized_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    marketplace: Mapped[str] = mapped_column(String(64), nullable=False, default="other", index=True)
    source_file: Mapped[str | None] = mapped_column(String(512), nullable=True)
    title_hint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="unchecked", index=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    asset = relationship("Asset", back_populates="links")


class AssetPreview(Base):
    __tablename__ = "asset_previews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="CASCADE"), nullable=True, index=True
    )
    item_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    input_occurrence_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    media_type: Mapped[str] = mapped_column(String(16), nullable=False, default="image")  # image | video
    origin: Mapped[str] = mapped_column(String(32), nullable=False, default="local")  # local | marketplace | manual
    source_relative_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    remote_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    cached_filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False, default="image/webp")
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_revision: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    profile: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    generator_revision: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="ready")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    asset = relationship("Asset", back_populates="previews")


class AssetFileManifest(Base):
    __tablename__ = "asset_file_manifests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    asset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    entries_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    entry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    scanned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    asset = relationship("Asset", back_populates="manifest")


class AssetEmbedding(Base):
    """Reserved storage for Phase 4 semantic vector search (local Ollama or external)."""

    __tablename__ = "asset_embeddings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    asset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    vector_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    asset = relationship("Asset", back_populates="embedding")
