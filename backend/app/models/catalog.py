"""Additive catalog records. Existing Asset and AssetVersion IDs remain authoritative."""

from __future__ import annotations

from sqlalchemy import BigInteger, CheckConstraint, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.models.asset import Asset, AssetVersion
from app.models.job import BackgroundJob
from app.models.library import Library
from app.models.user import User


class CatalogBase(DeclarativeBase):
    """Keep newer tables outside revision 0001's live Base.metadata.create_all."""


class AssetRoute(CatalogBase):
    """Reserve addresses even after deletion so old links never name a different asset."""

    __tablename__ = "asset_routes"

    slug: Mapped[str] = mapped_column(String(255), primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(36), unique=True)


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
    state: Mapped[str] = mapped_column(String(24), default="available")
    last_seen_scan_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    observed_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    observed_mtime_ns: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    parent_occurrence_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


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


class CatalogLegacyMapping(CatalogBase):
    __tablename__ = "catalog_legacy_mappings"

    legacy_kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    legacy_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), index=True)
    occurrence_id: Mapped[str | None] = mapped_column(ForeignKey(CatalogOccurrence.id, ondelete="SET NULL"), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default="")


class CatalogGroup(CatalogBase):
    __tablename__ = "catalog_groups"
    __table_args__ = (
        UniqueConstraint("library_id", "group_kind", "boundary_key", "split_subkey", name="uq_catalog_group_boundary"),
        Index("ix_catalog_groups_lib_kind", "library_id", "group_kind"),
    )

    item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), primary_key=True)
    library_id: Mapped[str] = mapped_column(ForeignKey(Library.id, ondelete="CASCADE"))
    group_kind: Mapped[str] = mapped_column(String(32))
    boundary_key: Mapped[str] = mapped_column(String(1024))
    split_subkey: Mapped[str] = mapped_column(String(128), default="")
    group_revision: Mapped[str] = mapped_column(String(128), default="")
    prior_locators_json: Mapped[str] = mapped_column(Text, default="[]")


class CatalogDecision(CatalogBase):
    __tablename__ = "catalog_decisions"
    __table_args__ = (
        CheckConstraint("is_current IN (0, 1)", name="ck_catalog_decision_current"),
        Index("ix_catalog_decisions_item", "item_id", "scope"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    scope: Mapped[str] = mapped_column(String(32))
    target_key: Mapped[str] = mapped_column(String(255))
    item_id: Mapped[str | None] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), nullable=True)
    actor_id: Mapped[str | None] = mapped_column(ForeignKey(User.id, ondelete="SET NULL"), nullable=True)
    action: Mapped[str] = mapped_column(String(32))
    rule_name: Mapped[str] = mapped_column(String(64), default="")
    evidence_revision: Mapped[str] = mapped_column(String(128), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    previous_decision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    is_current: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[str] = mapped_column(String(40), default="")


class CatalogMembership(CatalogBase):
    __tablename__ = "catalog_memberships"
    __table_args__ = (
        CheckConstraint("state IN ('active', 'suggested', 'split', 'ignored', 'missing')", name="ck_catalog_membership_state"),
        Index("ix_catalog_memberships_occ", "occurrence_id", "role"),
        Index("ix_catalog_memberships_parent_state", "parent_item_id", "state"),
    )

    parent_item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), primary_key=True)
    occurrence_id: Mapped[str] = mapped_column(ForeignKey(CatalogOccurrence.id, ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    relationship_id: Mapped[str | None] = mapped_column(ForeignKey(CatalogRelationship.id, ondelete="SET NULL"), nullable=True)
    decision_id: Mapped[str | None] = mapped_column(ForeignKey(CatalogDecision.id, ondelete="SET NULL"), nullable=True)
    state: Mapped[str] = mapped_column(String(24), default="active")
    source_revision: Mapped[str] = mapped_column(String(128), default="")
    anchor_occurrence_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    anchor_revision: Mapped[str] = mapped_column(String(128), default="")


class CatalogProduct(CatalogBase):
    __tablename__ = "catalog_products"
    __table_args__ = (
        CheckConstraint("product_kind IN ('pack', 'project', 'published_collection', 'standalone')", name="ck_catalog_product_kind"),
        CheckConstraint("inventory_state IN ('complete', 'partial', 'excluded', 'unknown')", name="ck_catalog_product_inventory"),
    )

    item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), primary_key=True)
    product_kind: Mapped[str] = mapped_column(String(32), index=True)
    local_boundary_key: Mapped[str] = mapped_column(String(1024), default="")
    profile_revision: Mapped[str] = mapped_column(String(128), default="1")
    inventory_state: Mapped[str] = mapped_column(String(24), default="unknown")
    cover_preview_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    title_override: Mapped[str | None] = mapped_column(String(255), nullable=True)
    description_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    creator_credits_json: Mapped[str] = mapped_column(Text, default="[]")
    original_publisher: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default="")
    updated_at: Mapped[str] = mapped_column(String(40), default="")


class CatalogProductChild(CatalogBase):
    __tablename__ = "catalog_product_children"
    __table_args__ = (
        CheckConstraint("parent_item_id != child_item_id", name="ck_catalog_product_child_no_self"),
        CheckConstraint("state IN ('active', 'suggested', 'split', 'ignored', 'missing')", name="ck_catalog_product_child_state"),
    )

    parent_item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), primary_key=True)
    child_item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String(32), default="component")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    evidence_revision: Mapped[str] = mapped_column(String(128), default="")
    decision_id: Mapped[str | None] = mapped_column(ForeignKey(CatalogDecision.id, ondelete="SET NULL"), nullable=True)
    state: Mapped[str] = mapped_column(String(24), default="active")


class CatalogProductSource(CatalogBase):
    __tablename__ = "catalog_product_sources"
    __table_args__ = (
        CheckConstraint(
            "association_state IN ('verified_local', 'confirmed', 'suggested', 'rejected', 'unlinked', 'stale', 'conflict')",
            name="ck_product_source_assoc",
        ),
        CheckConstraint(
            "fetch_status IN ('disabled', 'not_fetched', 'fetched', 'unavailable', 'denied', 'rate_limited', 'invalid')",
            name="ck_product_source_fetch",
        ),
        Index("ix_catalog_product_sources_item", "item_id", "provider_key"),
        Index("ix_catalog_product_sources_ext", "provider_key", "external_id"),
    )

    source_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"))
    asset_link_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    provider_key: Mapped[str] = mapped_column(String(64))
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    canonical_url: Mapped[str] = mapped_column(String(2048), default="")
    evidence_type: Mapped[str] = mapped_column(String(64), default="legacy_unknown")
    evidence_revision: Mapped[str] = mapped_column(String(128), default="")
    association_state: Mapped[str] = mapped_column(String(32), default="suggested")
    fetch_status: Mapped[str] = mapped_column(String(32), default="disabled")
    review_decision_id: Mapped[str | None] = mapped_column(ForeignKey(CatalogDecision.id, ondelete="SET NULL"), nullable=True)
    last_observed_at: Mapped[str] = mapped_column(String(40), default="")


class CatalogProductField(CatalogBase):
    __tablename__ = "catalog_product_fields"
    __table_args__ = (
        CheckConstraint(
            "provenance IN ('manual', 'approved_suggestion', 'local_fact', 'listing', 'inferred', 'legacy_unknown')",
            name="ck_product_field_provenance",
        ),
        CheckConstraint(
            "status IN ('active', 'stale', 'revoked', 'superseded')",
            name="ck_product_field_status",
        ),
        Index("ix_catalog_product_fields_item_field", "item_id", "field_name", "status"),
    )

    item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    field_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True, default=0)
    revision: Mapped[str] = mapped_column(String(64), primary_key=True, default="1")
    value_json: Mapped[str] = mapped_column(Text)
    provenance: Mapped[str] = mapped_column(String(32), default="legacy_unknown")
    evidence: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="active")
    observed_at: Mapped[str] = mapped_column(String(40), default="")
    expires_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class DeliveryManifest(CatalogBase):
    __tablename__ = "delivery_manifests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('planned', 'staged', 'completed', 'failed', 'expired', 'revoked', 'cancelled')",
            name="ck_delivery_manifest_status",
        ),
        Index("ix_delivery_manifests_item", "item_id", "status"),
        Index("ix_delivery_manifests_rev", "item_id", "selection_revision"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey(CatalogItem.id, ondelete="CASCADE"))
    requester_user_id: Mapped[str | None] = mapped_column(ForeignKey(User.id, ondelete="SET NULL"), nullable=True)
    token_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    scope: Mapped[str] = mapped_column(String(32))
    version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    selection_revision: Mapped[str] = mapped_column(String(128))
    policy_revision: Mapped[str] = mapped_column(String(128), default="")
    output_type: Mapped[str] = mapped_column(String(32))
    output_filename: Mapped[str] = mapped_column(String(512))
    member_count: Mapped[int] = mapped_column(Integer, default=0)
    source_bytes_total: Mapped[int] = mapped_column(BigInteger, default=0)
    output_bytes_total: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    manifest_digest: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(24), default="planned")
    blocker_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    staged_filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    attribution_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[str] = mapped_column(String(40), default="")
    completed_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    expires_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class DeliveryMember(CatalogBase):
    __tablename__ = "delivery_members"
    __table_args__ = (
        Index("ix_delivery_members_occ", "occurrence_id"),
    )

    manifest_id: Mapped[str] = mapped_column(ForeignKey(DeliveryManifest.id, ondelete="CASCADE"), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    occurrence_id: Mapped[str | None] = mapped_column(ForeignKey(CatalogOccurrence.id, ondelete="SET NULL"), nullable=True)
    source_relative_path: Mapped[str] = mapped_column(String(1024))
    output_name: Mapped[str] = mapped_column(String(1024))
    role: Mapped[str] = mapped_column(String(32), default="payload")
    source_revision: Mapped[str] = mapped_column(String(128), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
