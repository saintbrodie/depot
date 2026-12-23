"""Library connection and relocation audit models."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return str(uuid.uuid4())


class Library(Base):
    __tablename__ = "libraries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    library_type: Mapped[str] = mapped_column(String(64), nullable=False, default="unreal")
    root_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    unc_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    access_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="read_only")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Health & connectivity
    health_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    last_health_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Scanning settings
    scan_schedule_cron: Mapped[str | None] = mapped_column(String(120), nullable=True)
    scan_concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    discovery_config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    last_scan_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Rollup stats
    asset_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    assets = relationship("Asset", back_populates="library", cascade="all, delete-orphan")
    relocation_logs = relationship(
        "LibraryRelocationLog", back_populates="library", cascade="all, delete-orphan"
    )


class LibraryRelocationLog(Base):
    __tablename__ = "library_relocation_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    library_id: Mapped[str] = mapped_column(String(36), ForeignKey("libraries.id", ondelete="CASCADE"), nullable=False, index=True)
    old_root_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    new_root_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    old_unc_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    new_unc_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    matched_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    missing_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    performed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    library = relationship("Library", back_populates="relocation_logs")
