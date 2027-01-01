"""Ordered views over physical library connections."""
from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.catalog import CatalogBase
from app.models.job import BackgroundJob
from app.models.library import Library
from app.models.user import User


class LibrarySet(CatalogBase):
    __tablename__ = "library_sets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey(User.id, ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(160))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    shared_with_team: Mapped[bool] = mapped_column(Boolean, default=False)
    request_id: Mapped[str] = mapped_column(String(36))
    request_digest: Mapped[str] = mapped_column(String(64))


class LibrarySetMember(CatalogBase):
    __tablename__ = "library_set_members"
    set_id: Mapped[str] = mapped_column(ForeignKey("library_sets.id", ondelete="CASCADE"), primary_key=True)
    library_id: Mapped[str] = mapped_column(ForeignKey(Library.id, ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)
    scan_job_id: Mapped[str | None] = mapped_column(ForeignKey(BackgroundJob.id, ondelete="SET NULL"))
