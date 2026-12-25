"""Additive ORM models for M7 local AI, incremental vectors, review suggestions, and exact hashes."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.asset import Asset
from app.models.catalog import CatalogBase
from app.models.library import Library
from app.models.user import User


class InferenceHost(CatalogBase):
    __tablename__ = "inference_hosts"
    __table_args__ = (
        CheckConstraint("provider IN ('ollama', 'lm_studio', 'mock')", name="ck_inference_host_provider"),
        CheckConstraint("schedule_mode IN ('immediate', 'scheduled', 'manual')", name="ck_inference_host_schedule"),
        CheckConstraint("window_start_hour >= 0 AND window_start_hour <= 23", name="ck_inference_host_window_start"),
        CheckConstraint("window_end_hour >= 0 AND window_end_hour <= 24", name="ck_inference_host_window_end"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    provider: Mapped[str] = mapped_column(String(24))
    endpoint_url: Mapped[str] = mapped_column(String(512))
    secret_ref: Mapped[str | None] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled_operations_json: Mapped[str] = mapped_column(Text, default="[]")
    models_json: Mapped[str] = mapped_column(Text, default="{}")
    allowed_libraries_json: Mapped[str | None] = mapped_column(Text)
    schedule_mode: Mapped[str] = mapped_column(String(16), default="immediate")
    window_timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    window_start_hour: Mapped[int] = mapped_column(Integer, default=0)
    window_end_hour: Mapped[int] = mapped_column(Integer, default=24)
    max_active_jobs: Mapped[int] = mapped_column(Integer, default=1)
    per_op_limits_json: Mapped[str] = mapped_column(Text, default="{}")
    max_queue_depth: Mapped[int] = mapped_column(Integer, default=256)
    max_input_bytes: Mapped[int] = mapped_column(Integer, default=4194304)
    max_pixels: Mapped[int] = mapped_column(Integer, default=2073600)
    batch_size: Mapped[int] = mapped_column(Integer, default=1)
    timeout_seconds: Mapped[float] = mapped_column(Float, default=30.0)
    max_retries: Mapped[int] = mapped_column(Integer, default=2)
    rate_limit_rpm: Mapped[int] = mapped_column(Integer, default=60)
    last_probe_json: Mapped[str | None] = mapped_column(Text)
    last_probe_at: Mapped[str | None] = mapped_column(String(40))
    capabilities_json: Mapped[str] = mapped_column(Text, default="{}")
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[str] = mapped_column(String(40))


DEFAULT_AI_INPUT_SCOPE_JSON = (
    '{"metadata":true,"derivatives":true,"team_notes":false,"private_notes":false,"originals":false}'
)


class AiLibraryPolicy(CatalogBase):
    __tablename__ = "ai_library_policies"

    library_id: Mapped[str] = mapped_column(ForeignKey(Library.id, ondelete="CASCADE"), primary_key=True)
    allow_inference: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_unreviewed_retrieval: Mapped[bool] = mapped_column(Boolean, default=False)
    processing_mode: Mapped[str] = mapped_column(String(16), default="off")
    policy_revision: Mapped[int] = mapped_column(Integer, default=1)
    input_scope_json: Mapped[str] = mapped_column(Text, default=DEFAULT_AI_INPUT_SCOPE_JSON)
    allow_query_embedding: Mapped[bool] = mapped_column(Boolean, default=False)
    last_refill_asset_path: Mapped[str | None] = mapped_column(String(1024))
    updated_at: Mapped[str] = mapped_column(String(40))


class CatalogVector(CatalogBase):
    __tablename__ = "catalog_vectors"
    __table_args__ = (
        CheckConstraint("modality IN ('text', 'image')", name="ck_catalog_vector_modality"),
        CheckConstraint("dimensions > 0", name="ck_catalog_vector_dimensions"),
        UniqueConstraint(
            "asset_id", "modality", "provider", "model", "model_revision",
            "preprocessing_revision", "input_revision", name="uq_catalog_vector_gen",
        ),
        Index("ix_catalog_vectors_compat", "modality", "provider", "model", "model_revision", "dimensions", "is_active"),
        Index("ix_catalog_vectors_asset_active", "asset_id", "modality", "is_active"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey(Asset.id, ondelete="CASCADE"))
    modality: Mapped[str] = mapped_column(String(16))
    input_revision: Mapped[str] = mapped_column(String(128))
    preprocessing_revision: Mapped[str] = mapped_column(String(32), default="v1")
    provider: Mapped[str] = mapped_column(String(32))
    host_id: Mapped[str | None] = mapped_column(ForeignKey(InferenceHost.id, ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(128))
    model_revision: Mapped[str] = mapped_column(String(64), default="default")
    dimensions: Mapped[int] = mapped_column(Integer)
    vector_json: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(40))


class AiObservation(CatalogBase):
    __tablename__ = "ai_observations"
    __table_args__ = (
        CheckConstraint("modality IN ('vision', 'text')", name="ck_ai_observation_modality"),
        CheckConstraint("status IN ('active', 'rejected', 'stale', 'disabled', 'invalid')", name="ck_ai_observation_status"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_ai_observation_confidence"),
        Index("ix_ai_observations_asset_status", "asset_id", "status"),
        Index("ix_ai_observations_lookup", "asset_id", "modality", "source_revision", "model", "prompt_revision"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey(Asset.id, ondelete="CASCADE"))
    source_revision: Mapped[str] = mapped_column(String(128))
    modality: Mapped[str] = mapped_column(String(16))
    host_id: Mapped[str | None] = mapped_column(ForeignKey(InferenceHost.id, ondelete="SET NULL"))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    prompt_revision: Mapped[str] = mapped_column(String(64), default="v1")
    short_description: Mapped[str] = mapped_column(Text, default="")
    structured_json: Mapped[str] = mapped_column(Text, default="{}")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[str] = mapped_column(String(40))


class AiSuggestion(CatalogBase):
    __tablename__ = "ai_suggestions"
    __table_args__ = (
        CheckConstraint("field_name IN ('description', 'category_slug', 'tags')", name="ck_ai_suggestion_field"),
        CheckConstraint("decision IN ('pending', 'approved', 'rejected', 'stale')", name="ck_ai_suggestion_decision"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_ai_suggestion_confidence"),
        UniqueConstraint("asset_id", "field_name", "source_revision", "proposed_value_json", name="uq_ai_suggestion_unique"),
        Index("ix_ai_suggestions_decision_asset", "decision", "asset_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey(Asset.id, ondelete="CASCADE"))
    observation_id: Mapped[str] = mapped_column(ForeignKey(AiObservation.id, ondelete="CASCADE"))
    field_name: Mapped[str] = mapped_column(String(32))
    proposed_value_json: Mapped[str] = mapped_column(Text)
    evidence: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    host_id: Mapped[str | None] = mapped_column(ForeignKey(InferenceHost.id, ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(128))
    source_revision: Mapped[str] = mapped_column(String(128))
    decision: Mapped[str] = mapped_column(String(16), default="pending")
    reviewed_by: Mapped[str | None] = mapped_column(ForeignKey(User.id, ondelete="SET NULL"))
    reviewed_at: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[str] = mapped_column(String(40))


class AssetContentHash(CatalogBase):
    __tablename__ = "asset_content_hashes"
    __table_args__ = (
        Index("ix_asset_content_hashes_digest", "sha256", "byte_size"),
    )

    asset_id: Mapped[str] = mapped_column(ForeignKey(Asset.id, ondelete="CASCADE"), primary_key=True)
    source_revision: Mapped[str] = mapped_column(String(128))
    sha256: Mapped[str] = mapped_column(String(64))
    byte_size: Mapped[int] = mapped_column(BigInteger)
    verified_at: Mapped[str] = mapped_column(String(40))


class InferenceJob(CatalogBase):
    __tablename__ = "inference_jobs"
    __table_args__ = (
        CheckConstraint("operation IN ('text_embed', 'image_embed', 'vision', 'text_generate')", name="ck_inference_job_op"),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name="ck_inference_job_status"),
        CheckConstraint("trigger_mode IN ('immediate', 'scheduled', 'manual')", name="ck_inference_job_trigger"),
        UniqueConstraint(
            "host_id", "asset_id", "operation", "input_revision", "model",
            "model_revision", "prompt_revision", name="uq_inference_job_key",
        ),
        Index("ix_inference_jobs_host_status", "host_id", "status", "created_at"),
        Index("ix_inference_jobs_due", "host_id", "status", "next_retry_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    host_id: Mapped[str] = mapped_column(ForeignKey(InferenceHost.id, ondelete="CASCADE"))
    asset_id: Mapped[str] = mapped_column(ForeignKey(Asset.id, ondelete="CASCADE"))
    operation: Mapped[str] = mapped_column(String(24))
    input_revision: Mapped[str] = mapped_column(String(128))
    model: Mapped[str] = mapped_column(String(128))
    model_revision: Mapped[str] = mapped_column(String(64), default="default")
    prompt_revision: Mapped[str] = mapped_column(String(64), default="v1")
    status: Mapped[str] = mapped_column(String(16), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, default=2)
    trigger_mode: Mapped[str] = mapped_column(String(16), default="immediate")
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[str | None] = mapped_column(String(40))
    next_retry_at: Mapped[str | None] = mapped_column(String(40))
    policy_revision: Mapped[int] = mapped_column(Integer, default=1)
    source_revision: Mapped[str] = mapped_column(String(128), default="")
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[str] = mapped_column(String(40))
