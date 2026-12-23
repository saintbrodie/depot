"""Additive catalog records. Existing Asset and AssetVersion IDs remain authoritative."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Float, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.models.asset import Asset, AssetVersion
from app.models.job import BackgroundJob
from app.models.library import Library
from app.models.user import User


class CatalogBase(DeclarativeBase):
    """Keep newer tables outside revision 0001's live Base.metadata.create_all."""


class CatalogItem(CatalogBase):
    __tablename__ = "catalog_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    library_id: Mapped[str] = mapped_column(ForeignKey(Library.id, ondelete="CASCADE"), index=True)
    asset_id: Mapped[str | None] = mapped_column(ForeignKey(Asset.id, ondelete="CASCADE"), unique=True)
    kind: Mapped[str] = mapped_column(String(48), index=True)
    format: Mapped[str] = mapped_column(String(64), index=True)
    handler_id: Mapped[str] = mapped_column(String(64))
    handler_revision: Mapped[str] = mapped_column(String(32))
    capability_json: Mapped[str] = mapped_column(Text, default="{}")
    technical_json: Mapped[str] = mapped_column(Text, default="{}")


class CatalogOccurrence(CatalogBase):
    __tablename__ = "catalog_occurrences"
    __table_args__ = (
        UniqueConstraint("container_asset_id", "member_key", name="uq_catalog_occurrence_locator"),
        CheckConstraint("license_status IN ('unknown', 'known', 'restricted')", name="ck_catalog_license_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), index=True)
    container_asset_id: Mapped[str] = mapped_column(ForeignKey(Asset.id, ondelete="CASCADE"))
    version_id: Mapped[str | None] = mapped_column(ForeignKey(AssetVersion.id, ondelete="CASCADE"))
    # An ordinary file uses an empty member key. Archive entries use container-local keys.
    member_key: Mapped[str] = mapped_column(String(1024), default="")
    source_revision: Mapped[str] = mapped_column(String(128))
    owner: Mapped[str | None] = mapped_column(String(255))
    license_reference: Mapped[str | None] = mapped_column(Text)
    license_status: Mapped[str] = mapped_column(String(24), default="unknown")
    provenance_json: Mapped[str] = mapped_column(Text, default="{}")
    policy_revision: Mapped[str] = mapped_column(String(64), default="legacy")
    allowed_operations_json: Mapped[str | None] = mapped_column(Text)


class CatalogApplication(CatalogBase):
    __tablename__ = "catalog_applications"

    item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), primary_key=True)
    application: Mapped[str] = mapped_column(String(96), primary_key=True)
    version: Mapped[str] = mapped_column(String(48), primary_key=True, default="")
    evidence: Mapped[str] = mapped_column(Text)


class CatalogRelationship(CatalogBase):
    __tablename__ = "catalog_relationships"
    __table_args__ = (
        UniqueConstraint("parent_id", "occurrence_id", "role", "evidence_revision", name="uq_catalog_relationship"),
        CheckConstraint("decision IN ('suggested', 'accepted', 'rejected')", name="ck_catalog_relationship_decision"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_catalog_relationship_confidence"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    parent_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), index=True)
    occurrence_id: Mapped[str] = mapped_column(ForeignKey(CatalogOccurrence.id, ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(32))
    method: Mapped[str] = mapped_column(String(48))
    evidence: Mapped[str] = mapped_column(Text)
    evidence_revision: Mapped[str] = mapped_column(String(128))
    confidence: Mapped[float] = mapped_column(Float)
    decision: Mapped[str] = mapped_column(String(16))
    reviewed_by: Mapped[str | None] = mapped_column(ForeignKey(User.id, ondelete="SET NULL"))
    allowed_operations_json: Mapped[str | None] = mapped_column(Text)


class CatalogLibraryGrant(CatalogBase):
    __tablename__ = "catalog_library_grants"

    library_id: Mapped[str] = mapped_column(ForeignKey(Library.id, ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey(User.id, ondelete="CASCADE"), primary_key=True)
    operation: Mapped[str] = mapped_column(String(24), primary_key=True)


class FolderDeliveryManifest(CatalogBase):
    __tablename__ = "folder_delivery_manifests"

    asset_id: Mapped[str] = mapped_column(ForeignKey(Asset.id, ondelete="CASCADE"), primary_key=True)
    revision: Mapped[str] = mapped_column(String(36))
    # Required IDs remain in the manifest even if a relationship later disappears.
    relationship_ids_json: Mapped[str] = mapped_column(Text)


class ZipExportRequest(CatalogBase):
    __tablename__ = "zip_export_requests"

    job_id: Mapped[str] = mapped_column(ForeignKey(BackgroundJob.id, ondelete="CASCADE"), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(64), unique=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey(Asset.id, ondelete="CASCADE"))
    # Keep the historical identifier after revocation. Clearing it would broaden job ownership.
    token_id: Mapped[str | None] = mapped_column(String(36))
    source_revision: Mapped[str] = mapped_column(String(64))
    selected_ids_json: Mapped[str] = mapped_column(Text)


class CatalogLibraryPolicy(CatalogBase):
    __tablename__ = "catalog_library_policies"

    library_id: Mapped[str] = mapped_column(ForeignKey(Library.id, ondelete="CASCADE"), primary_key=True)
    revision: Mapped[str] = mapped_column(String(64))


class CatalogScanCoverage(CatalogBase):
    __tablename__ = "catalog_scan_coverage"
    __table_args__ = (
        CheckConstraint(
            "status IN ('complete', 'partial', 'offline', 'failed', 'cancelled')",
            name="ck_catalog_scan_status",
        ),
        Index("ix_catalog_scan_library_finished", "library_id", "finished_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    library_id: Mapped[str] = mapped_column(ForeignKey(Library.id, ondelete="CASCADE"))
    handler_id: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    coverage_json: Mapped[str] = mapped_column(Text)
    finished_at: Mapped[str] = mapped_column(String(40))
