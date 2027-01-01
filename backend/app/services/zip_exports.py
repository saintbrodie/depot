"""Private, principal-bound jobs for selected ZIP members."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import BinaryIO
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.path_guard import PathSecurityError
from app.database import get_session_factory
from app.models.asset import Asset
from app.models.catalog import CatalogLibraryPolicy, CatalogOccurrence, ZipExportRequest
from app.models.job import BackgroundJob
from app.models.user import ApiToken, User
from app.services.catalog_access import Operation, occurrence_access, scope_revision, token_operations, visible_asset
from app.services.folder_delivery import (
    MAX_MEMBERS, BundleError, file_revision, readonly_source_opener, regular_file_revision,
)
from app.services.handlers import library_reader
from app.services.schema import CatalogSchemaError
from app.services.zip_members import ZipMember, inspect_zip, write_selected_zip

ZIP_EXPORT_JOB = "export_zip_members"
_ATTRIBUTION_NAMES = {"attribution", "copying", "credits", "license", "licence", "notice"}
_cache_lock = Lock()
_active_streams: dict[Path, int] = {}
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ZipExportPlan:
    path: Path
    file_revision: tuple[int, ...]
    source_revision: str
    catalog_revision: str
    selected: tuple[ZipMember, ...]

    @property
    def selected_ids(self) -> frozenset[str]:
        return frozenset(member.id for member in self.selected)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> float:
    return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp()


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True).encode()).hexdigest()


def _source(db: Session, asset_id: str, user_id: str, operation: Operation) -> tuple[Asset, Path]:
    asset = visible_asset(db, asset_id, user_id, operation)
    if asset is None:
        raise BundleError("ZIP asset not available", 404)
    if asset.package_format != "zip" or not asset.relative_path.lower().endswith(".zip"):
        raise BundleError("Selected delivery requires a standalone ZIP", 422)
    try:
        path = library_reader(asset.library_id, asset.library.root_path, policy=asset.library.discovery_config_json).resolve_path(asset.relative_path)
        regular_file_revision(path)
    except (OSError, PathSecurityError, CatalogSchemaError) as exc:
        raise BundleError("ZIP source is not available", 503) from exc
    return asset, path


def _read_manifest(path: Path, asset_id: str, revision: tuple[int, ...]) -> tuple[ZipMember, ...]:
    try:
        with open(path, "rb", opener=readonly_source_opener) as source:
            if file_revision(os.fstat(source.fileno())) != revision:
                raise BundleError("ZIP source changed")
            members = inspect_zip(source, asset_id)
            if file_revision(os.fstat(source.fileno())) != revision:
                raise BundleError("ZIP source changed")
            return members
    except OSError as exc:
        raise BundleError("ZIP source is not available", 503) from exc


def _member_policies(db: Session, asset_id: str, operation: Operation):
    base = select(CatalogOccurrence).where(
        CatalogOccurrence.container_asset_id == asset_id, CatalogOccurrence.member_key != "",
    )
    known = {row.member_key: row for row in db.scalars(base)}
    if not known:
        return known, set()
    if operation == Operation.SEARCH:
        allowed = set(db.scalars(base.with_only_columns(CatalogOccurrence.member_key).where(
            occurrence_access(CatalogOccurrence, operation),
        )))
        return known, allowed
    # For EXPORT/DOWNLOAD, un-overridden L1 member rows inherit container rights;
    # explicit member overrides must independently satisfy occurrence_access.
    allowed = set()
    for name, row in known.items():
        if row.allowed_operations_json is None and row.license_status == "unknown":
            allowed.add(name)
    overridden = set(db.scalars(base.with_only_columns(CatalogOccurrence.member_key).where(
        occurrence_access(CatalogOccurrence, operation),
    )))
    allowed.update(overridden)
    return known, allowed


def list_zip_members(db: Session, asset_id: str, user_id: str) -> tuple[ZipMember, ...]:
    _, path = _source(db, asset_id, user_id, Operation.SEARCH)
    revision = regular_file_revision(path)
    members = _read_manifest(path, asset_id, revision)
    known, allowed = _member_policies(db, asset_id, Operation.SEARCH)
    return tuple(member for member in members if member.name not in known or member.name in allowed)


def _rights(occurrence: CatalogOccurrence) -> tuple:
    return (
        occurrence.id, occurrence.source_revision, occurrence.owner, occurrence.license_reference,
        occurrence.license_status, occurrence.provenance_json, occurrence.allowed_operations_json,
        occurrence.policy_revision,
    )


def _check_principal(db: Session, user_id: str, token_id: str | None, downloading: bool) -> None:
    user = db.get(User, user_id)
    if user is None or not user.is_active or user.auth_provider == "guest":
        raise BundleError("Export is not available", 404)
    if token_id is not None:
        token = db.get(ApiToken, token_id)
        scopes = token_operations(token.scopes_json) if token else frozenset()
        if (
            token is None or token.user_id != user_id or not token.is_active
            or (token.expires_at is not None and _stamp(token.expires_at) <= time.time())
            or Operation.EXPORT not in scopes or (downloading and Operation.DOWNLOAD not in scopes)
        ):
            raise BundleError("Export is not available", 404)


def _catalog_revision(
    db: Session, asset: Asset, selected: tuple[ZipMember, ...], *, downloading: bool = False,
) -> str:
    source = db.scalar(select(CatalogOccurrence).where(
        CatalogOccurrence.container_asset_id == asset.id, CatalogOccurrence.member_key == "",
    ))
    if source is None:
        raise BundleError("Export is not available", 404)
    known, allowed = _member_policies(db, asset.id, Operation.EXPORT)
    if downloading and known:
        _, download_allowed = _member_policies(db, asset.id, Operation.DOWNLOAD)
        allowed &= download_allowed
    member_rights = []
    for member in selected:
        occurrence = known.get(member.name)
        if occurrence is not None:
            if member.name not in allowed:
                raise BundleError("One or more selected components are unavailable", 404)
            member_rights.append(_rights(occurrence))
    policy = db.get(CatalogLibraryPolicy, asset.library_id)
    return _digest([
        asset.id, asset.library_id, asset.library.root_path, asset.relative_path, asset.content_fingerprint,
        _rights(source), policy.revision if policy else None, member_rights, db.scalar(select(scope_revision(asset.library_id))),
    ])


def plan_zip_export(
    db: Session, asset_id: str, user_id: str, token_id: str | None,
    selected_ids: frozenset[str], *, downloading: bool = False,
) -> ZipExportPlan:
    _check_principal(db, user_id, token_id, downloading)
    asset, path = _source(db, asset_id, user_id, Operation.EXPORT)
    if downloading and visible_asset(db, asset_id, user_id, Operation.DOWNLOAD) is None:
        raise BundleError("Export is not available", 404)
    try:
        revision = regular_file_revision(path)
        path_ctime = path.lstat().st_ctime_ns
    except OSError as exc:
        raise BundleError("ZIP source is not available", 503) from exc
    members = _read_manifest(path, asset_id, revision)
    selected = {member for member in members if member.id in selected_ids}
    if not selected or len(selected) != len(selected_ids):
        raise BundleError("One or more selected components are unavailable", 404)
    parents = {parent for member in selected for parent in PurePosixPath(member.name).parents}
    selected.update(
        member for member in members
        if PurePosixPath(member.name).parent in parents
        and PurePosixPath(member.name).stem.casefold() in _ATTRIBUTION_NAMES
    )
    if len(selected) > MAX_MEMBERS:
        raise BundleError("Too many selected components including attribution", 413)
    ordered = tuple(sorted(selected, key=lambda member: member.id))
    catalog_revision = _catalog_revision(db, asset, ordered, downloading=downloading)
    source_revision = _digest([
        "zip-members-v1", catalog_revision, str(path), revision, path_ctime,
        [(member.id, member.size, member.crc) for member in ordered],
    ])
    return ZipExportPlan(path, revision, source_revision, catalog_revision, ordered)


def _cache_path(job_id: str) -> Path:
    settings = get_settings()
    cache = settings.archive_cache_dir / "zip_exports"
    if cache.resolve() != settings.data_path.resolve() / "archive_cache" / "zip_exports":
        raise BundleError("ZIP export storage is unavailable", 503)
    return cache / f"{job_id}.zip"


def _fresh(job: BackgroundJob) -> bool:
    return job.finished_at is not None and (
        time.time() - _stamp(job.finished_at) < get_settings().zip_export_ttl_seconds
    )


def _readable_result(job: BackgroundJob) -> bool:
    return job.status == "completed" and _fresh(job) and _cache_path(job.id).is_file()


def queue_zip_export(
    db: Session, asset_id: str, user_id: str, token_id: str | None, selected_ids: frozenset[str],
) -> BackgroundJob:
    plan = plan_zip_export(db, asset_id, user_id, token_id, selected_ids)
    key = _digest([user_id, token_id, plan.source_revision, sorted(plan.selected_ids)])
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    existing_job_id = db.scalar(select(ZipExportRequest.job_id).where(ZipExportRequest.request_key == key))
    queued = db.get(BackgroundJob, existing_job_id) if existing_job_id else None
    if queued is not None and (
        queued.status in ("queued", "running") or _readable_result(queued)
    ):
        db.commit()
        return queued
    active_count = db.scalar(select(func.count(BackgroundJob.id)).where(
        BackgroundJob.job_type == ZIP_EXPORT_JOB, BackgroundJob.status.in_(("queued", "running")),
    ))
    if active_count >= get_settings().zip_export_queue_limit:
        raise BundleError("ZIP export queue is full", 503)
    if queued is None:
        queued = BackgroundJob(id=str(uuid4()), job_type=ZIP_EXPORT_JOB, asset_id=asset_id, created_by=user_id)
        db.add(queued)
        db.flush()
        db.add(ZipExportRequest(
            job_id=queued.id, request_key=key, asset_id=asset_id, token_id=token_id,
            source_revision=plan.source_revision, selected_ids_json=json.dumps(sorted(selected_ids)),
        ))
    queued.status = "queued"
    queued.stage = "Queued"
    queued.error_message = None
    queued.started_at = queued.finished_at = None
    db.commit()
    return queued


def owned_zip_job(db: Session, job_id: str, user_id: str, token_id: str | None):
    request = db.get(ZipExportRequest, job_id)
    job = db.get(BackgroundJob, job_id)
    if (
        request is None or job is None or job.created_by != user_id or request.token_id != token_id
        or visible_asset(db, request.asset_id, user_id, Operation.EXPORT) is None
    ):
        raise BundleError("Export job not found", 404)
    return job, request


def export_status(job: BackgroundJob) -> str:
    if job.status != "completed":
        return job.status
    return "ready" if _readable_result(job) else "expired"


def _make_cache_space(directory: Path, allocation: int, target: Path) -> None:
    settings = get_settings()
    ttl = settings.zip_export_ttl_seconds
    ceiling = settings.zip_export_cache_mib * 1024**2
    if allocation > ceiling:
        raise BundleError("ZIP export exceeds the result cache limit", 413)
    now = time.time()
    existing = []
    total = allocation
    for path in directory.glob("*.zip"):
        info = path.stat()
        if path == target and not _active_streams.get(path):
            continue
        existing.append((info.st_mtime, info.st_size, path))
        total += info.st_size
    for saved_at, size, path in sorted(existing):
        if not _active_streams.get(path) and (now - saved_at >= ttl or total > ceiling):
            path.unlink(missing_ok=True)
            total -= size
    if total > ceiling or _active_streams.get(target):
        raise BundleError("ZIP export cache is busy", 503)


def clean_abandoned_zip_scratch() -> None:
    cache = _cache_path("unused").parent
    if cache.is_dir():
        for path in cache.glob("depot-zip-*.part"):
            path.unlink(missing_ok=True)


def run_zip_export(job_id: str, stopping: Callable[[], bool]) -> None:
    factory = get_session_factory()

    def cancelled() -> bool:
        if stopping():
            return True
        with factory() as observer:
            return observer.scalar(select(BackgroundJob.status).where(BackgroundJob.id == job_id)) != "running"

    temporary = None
    try:
        with factory() as db:
            job = db.get(BackgroundJob, job_id)
            request = db.get(ZipExportRequest, job_id)
            if job is None or job.status != "running" or request is None:
                return
            user_id = job.created_by
            selected_ids = frozenset(json.loads(request.selected_ids_json))
            asset_id, token_id = request.asset_id, request.token_id
            plan = plan_zip_export(db, asset_id, user_id, token_id, selected_ids)
            if plan.source_revision != request.source_revision:
                raise BundleError("ZIP source or license changed")
        destination = _cache_path(job_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with (
            open(plan.path, "rb", opener=readonly_source_opener) as source,
            tempfile.NamedTemporaryFile(
                mode="w+b", dir=destination.parent, prefix="depot-zip-", suffix=".part", delete=False,
            ) as output,
        ):
            temporary = Path(output.name)
            if file_revision(os.fstat(source.fileno())) != plan.file_revision:
                raise BundleError("ZIP source changed")
            write_selected_zip(source, output, asset_id, plan.selected_ids, cancelled)
            if file_revision(os.fstat(source.fileno())) != plan.file_revision:
                raise BundleError("ZIP source changed")
            size = output.tell()
            output.flush()
            os.fsync(output.fileno())
        with factory() as db:
            if plan_zip_export(db, asset_id, user_id, token_id, selected_ids) != plan:
                raise BundleError("ZIP source or license changed")
        with factory() as db, _cache_lock:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            job = db.get(BackgroundJob, job_id)
            if job is None or job.status != "running" or stopping():
                return
            _check_principal(db, user_id, token_id, False)
            asset = visible_asset(db, asset_id, user_id, Operation.EXPORT)
            if asset is None or _catalog_revision(db, asset, plan.selected) != plan.catalog_revision:
                raise BundleError("ZIP source or license changed")
            _make_cache_space(destination.parent, size, destination)
            temporary.replace(destination)
            job.status, job.stage, job.finished_at = "completed", "Ready", _utcnow()
            db.commit()
    except Exception:
        logger.exception("Selected ZIP export %s failed", job_id)
        with factory() as db:
            job = db.get(BackgroundJob, job_id)
            if job is not None and job.status == "running" and not stopping():
                job.status, job.stage, job.finished_at = "failed", "Export could not be verified", _utcnow()
                db.commit()
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.warning("ZIP export scratch could not be removed")


def open_zip_result(
    db: Session, job: BackgroundJob, request: ZipExportRequest,
) -> tuple[BinaryIO, Callable[[], None]]:
    plan = plan_zip_export(
        db, request.asset_id, job.created_by, request.token_id, frozenset(json.loads(request.selected_ids_json)),
        downloading=True,
    )
    if plan.source_revision != request.source_revision:
        raise BundleError("ZIP source or license changed")
    with _cache_lock:
        if not _readable_result(job):
            raise BundleError("Export result is unavailable or expired", 410)
        path = _cache_path(job.id)
        try:
            handle = path.open("rb")
        except FileNotFoundError as exc:
            raise BundleError("Export result is unavailable or expired", 410) from exc
        _active_streams[path] = _active_streams.get(path, 0) + 1

    def release() -> None:
        with _cache_lock:
            handle.close()
            count = _active_streams[path] - 1
            if count:
                _active_streams[path] = count
            else:
                del _active_streams[path]

    return handle, release
