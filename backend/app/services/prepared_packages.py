"""Durable, principal-bound delivery packages built by the existing export worker."""

import hashlib
import hmac
import json
import logging
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.path_guard import safe_resolve_under_root
from app.database import get_session_factory
from app.models.job import BackgroundJob
from app.models.user import ApiToken, User
from app.services.catalog_access import Operation, token_operations
from app.services.delivery import DeliveryError, execute_delivery_plan, plan_item_delivery
from app.services.folder_delivery import regular_file_revision


PREPARED_PACKAGE_JOB = "prepare_package"
_REVIEW_TTL = 900
_MIB = 1024**2
_logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> float:
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()


def _root() -> Path:
    data = get_settings().data_path
    path = safe_resolve_under_root(str(data), "prepared-packages")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cache_file(job_id: str, suffix: str = ".zip") -> Path:
    return safe_resolve_under_root(str(_root()), f"{UUID(job_id)}{suffix}")


def _principal(db: Session, user_id: str, token_id: str | None) -> tuple[User, frozenset[str] | None]:
    user = db.get(User, user_id)
    if user is None or not user.is_active or user.auth_provider == "guest":
        raise DeliveryError("Package unavailable.", 404)
    if token_id is None:
        return user, None
    token = db.get(ApiToken, token_id)
    if (token is None or token.user_id != user.id or not token.is_active
            or (token.expires_at is not None and _stamp(token.expires_at) <= time.time())):
        raise DeliveryError("Package unavailable.", 404)
    scopes = token_operations(token.scopes_json)
    if not {Operation.SEARCH, Operation.DOWNLOAD} <= scopes:
        raise DeliveryError("Package unavailable.", 404)
    return user, scopes


def _plan(db, item_id, user, token_id, scopes, selection, *, strong):
    plan = plan_item_delivery(db, item_id, user, token_id=token_id, token_scopes=scopes,
                              prepared=True, verify_contents=strong, **selection)
    if not plan.eligible:
        raise DeliveryError(plan.blocker_reason or "The selected package is unavailable.", plan.blocker_status)
    if plan.output_type != "zip":
        raise DeliveryError("Use original download for an individual file.", 422)
    settings = get_settings()
    estimate = plan.source_bytes_total + plan.member_count * 2304
    if plan.member_count > settings.prepared_package_max_files or estimate > settings.prepared_package_max_mib * _MIB:
        raise DeliveryError("The file set exceeds the prepared package limit.", 413)
    return plan, estimate


def _review_signature(stamp: int, user_id: str, token_id: str | None, item_id: str, strong: str, metadata: str) -> str:
    fields = json.dumps(["depot-prepared-package-v1", stamp, user_id, token_id, item_id, strong, metadata]).encode()
    return hmac.digest(get_settings().secret_key.encode(), fields, "sha256").hex()


def review_package(db: Session, item_id: str, user_id: str, token_id: str | None, selection: dict) -> dict:
    user, scopes = _principal(db, user_id, token_id)
    plan, estimate = _plan(db, item_id, user, token_id, scopes, selection, strong=True)
    metadata, _ = _plan(db, item_id, user, token_id, scopes, selection, strong=False)
    stamp = int(time.time())
    signature = _review_signature(stamp, user_id, token_id, item_id, plan.selection_revision, metadata.selection_revision)
    return {**plan.to_dict(), "estimated_bytes": estimate, "confirmation": f"{stamp}.{plan.selection_revision}.{metadata.selection_revision}.{signature}"}


def _review_revisions(confirmation, user_id, token_id, item_id):
    try:
        stamp, strong, metadata, signature = confirmation.split(".")
        seconds = int(stamp)
    except ValueError as exc:
        raise DeliveryError("Review the current package before preparing it.", 409) from exc
    if not signature.isascii() or not 0 <= time.time() - seconds < _REVIEW_TTL or not hmac.compare_digest(
        signature, _review_signature(seconds, user_id, token_id, item_id, strong, metadata)
    ):
        raise DeliveryError("Package review expired or changed. Review the selection again.", 409)
    return strong, metadata


def _drop(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        _logger.debug("Prepared package cleanup will retry after the file handle closes.")


def _fresh(job: BackgroundJob) -> bool:
    return (job.finished_at is not None
            and time.time() < _stamp(job.finished_at) + get_settings().prepared_package_ttl_seconds)


def clean_prepared_packages(*, startup: bool = False) -> None:
    root = _root()
    with get_session_factory()() as db:
        for path in root.iterdir():
            if path.suffix not in {".zip", ".part"}:
                continue
            try:
                job_id = str(UUID(path.stem))
            except ValueError:
                continue
            job = db.get(BackgroundJob, job_id)
            if path.suffix == ".part":
                if startup or job is None or job.status not in {"queued", "running"}:
                    _drop(path)
            elif job is None or job.job_type != PREPARED_PACKAGE_JOB or (startup and job.status != "completed") or (
                job.status not in {"queued", "running"} and (job.status != "completed" or not _fresh(job))
            ):
                _drop(path)


def queue_package(db: Session, item_id: str, user_id: str, token_id: str | None, selection: dict, confirmation: str):
    strong, metadata = _review_revisions(confirmation, user_id, token_id, item_id)
    user, scopes = _principal(db, user_id, token_id)
    plan, estimate = _plan(db, item_id, user, token_id, scopes, selection, strong=False)
    if plan.selection_revision != metadata:
        raise DeliveryError("The selected files changed. Review the package again.", 409)
    payload = {
        "item_id": item_id, "token_id": token_id, "selection": selection,
        "strong_revision": strong, "metadata_revision": metadata, "estimate": estimate,
    }
    clean_prepared_packages()
    root = _root()
    settings = get_settings()
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    try:
        ready = db.scalar(select(BackgroundJob).where(
            BackgroundJob.job_type == PREPARED_PACKAGE_JOB, BackgroundJob.created_by == user_id,
            BackgroundJob.status == "completed", BackgroundJob.payload_json == json.dumps(payload),
        ).order_by(BackgroundJob.finished_at.desc()).limit(1))
        if ready is not None and _fresh(ready) and _cache_file(ready.id).is_file():
            db.commit()
            return ready
        active = db.scalars(select(BackgroundJob).where(
            BackgroundJob.job_type == PREPARED_PACKAGE_JOB, BackgroundJob.status.in_(("queued", "running")),
        )).all()
        reservations = 0
        count = 0
        for job in active:
            existing = json.loads(job.payload_json)
            reservations += existing["estimate"]
            if job.created_by == user_id:
                count += 1
                if existing == payload:
                    db.commit()
                    return job
        if count >= settings.prepared_package_user_limit:
            raise DeliveryError("Too many packages are already queued for this account.", 429)
        used = sum(path.stat().st_size for path in root.glob("*.zip") if path.is_file())
        usage = shutil.disk_usage(root)
        if (used + reservations + estimate > settings.prepared_package_cache_mib * _MIB
                or usage.free - reservations - estimate < usage.total // 10):
            raise DeliveryError("Package scratch storage has insufficient reserved space.", 503)
        job = BackgroundJob(id=str(uuid4()), created_by=user_id, library_id=plan.library_id, asset_id=plan.asset_id,
                            job_type=PREPARED_PACKAGE_JOB, status="queued", stage="Package queued",
                            payload_json=json.dumps(payload), progress_total=plan.source_bytes_total)
        db.add(job)
        db.commit()
        return job
    except BaseException:
        db.rollback()
        raise


def owned_package(db: Session, job_id: str, user_id: str, token_id: str | None) -> tuple[BackgroundJob, dict]:
    job = db.get(BackgroundJob, job_id)
    if job is None or job.job_type != PREPARED_PACKAGE_JOB or job.created_by != user_id:
        raise DeliveryError("Package unavailable.", 404)
    payload = json.loads(job.payload_json)
    if payload["token_id"] != token_id:
        raise DeliveryError("Package unavailable.", 404)
    _principal(db, user_id, token_id)
    return job, payload


def prepared_status(job: BackgroundJob) -> dict:
    status = "expired" if job.status == "completed" and not _fresh(job) else job.status
    return {"id": job.id, "status": status, "stage": job.stage, "bytes_written": job.progress_current,
            "bytes_total": job.progress_total, "error": job.error_message}


def cancel_package(db: Session, job: BackgroundJob) -> None:
    changed = db.execute(update(BackgroundJob).where(
        BackgroundJob.id == job.id, BackgroundJob.status.in_(("queued", "running", "completed")),
    ).values(status="cancelled", stage="Package cancelled", finished_at=_now())).rowcount
    db.commit()
    if changed:
        _drop(_cache_file(job.id))


def run_prepared_package(job_id: str, stopping) -> None:
    factory = get_session_factory()
    current = 0
    last_check = 0.0
    cancelled_state = False

    def cancelled():
        nonlocal last_check, cancelled_state
        if stopping():
            return True
        now = time.monotonic()
        if now - last_check >= 0.2:
            with factory() as db:
                cancelled_state = db.scalar(select(BackgroundJob.status).where(BackgroundJob.id == job_id)) != "running"
            last_check = now
        return cancelled_state

    last_progress = 0.0

    def progress(bytes_written, total):
        nonlocal current, last_progress
        current = bytes_written
        now = time.monotonic()
        if now - last_progress >= 1:
            with factory() as db:
                db.execute(update(BackgroundJob).where(BackgroundJob.id == job_id, BackgroundJob.status == "running")
                           .values(progress_current=bytes_written, progress_total=total, stage="Staging package"))
                db.commit()
            last_progress = now

    temporary = _cache_file(job_id, ".part")
    target = _cache_file(job_id)
    try:
        with factory() as db:
            job = db.get(BackgroundJob, job_id)
            if job is None or job.status != "running" or stopping():
                return
            payload = json.loads(job.payload_json)
            user_id, token_id = job.created_by, payload["token_id"]
            user, scopes = _principal(db, user_id, token_id)
            result = execute_delivery_plan(
                db, payload["item_id"], user, **payload["selection"], token_id=token_id, token_scopes=scopes,
                expected_selection_revision=payload["strong_revision"], require_selection_revision=True,
                prepared_output=temporary, cancelled=cancelled, progress=progress,
            )
            with result.staged_handle as output:
                output.flush()
                os.fsync(output.fileno())
                output.seek(0)
                etag_hash = hashlib.sha256()
                while chunk := output.read(1024**2):
                    if cancelled():
                        raise DeliveryError("Package cancelled.", 409)
                    etag_hash.update(chunk)
            artifact = {
                "filename": result.output_filename, "size": result.size_bytes, "etag": etag_hash.hexdigest(),
                "manifest_id": result.manifest_id, "file_revision": regular_file_revision(temporary),
                "item_id": result.plan.item_id, "asset_id": result.plan.asset_id,
            }
        with factory() as db:
            user, scopes = _principal(db, user_id, token_id)
            metadata, _ = _plan(db, payload["item_id"], user, token_id, scopes, payload["selection"], strong=False)
            if metadata.selection_revision != payload["metadata_revision"]:
                raise DeliveryError("Package source or permission changed.", 409)
        with factory() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            job = db.get(BackgroundJob, job_id)
            if job is None or job.status != "running" or stopping():
                return
            user, scopes = _principal(db, user_id, token_id)
            metadata, _ = _plan(db, payload["item_id"], user, token_id, scopes, payload["selection"], strong=False)
            if metadata.selection_revision != payload["metadata_revision"]:
                raise DeliveryError("Package source or permission changed.", 409)
            temporary.replace(target)
            artifact["file_revision"] = regular_file_revision(target)
            job.result_json = json.dumps(artifact)
            job.status, job.stage, job.finished_at = "completed", "Package ready", _now()
            job.progress_current = job.progress_total
            db.commit()
    except (DeliveryError, OSError) as exc:
        with factory() as db:
            job = db.get(BackgroundJob, job_id)
            if job is not None and job.status == "running" and not stopping():
                job.status, job.stage, job.finished_at = "failed", "Package unavailable", _now()
                job.error_message = str(exc) if isinstance(exc, DeliveryError) else "Package scratch storage is unavailable."
                job.progress_current = current
                db.commit()
        _drop(target)
    finally:
        _drop(temporary)


def open_package(db: Session, job: BackgroundJob, payload: dict):
    if job.status != "completed":
        raise DeliveryError("Package is not ready.", 409)
    if not _fresh(job):
        _drop(_cache_file(job.id))
        raise DeliveryError("Package expired. Prepare it again.", 410)
    user, scopes = _principal(db, job.created_by, payload["token_id"])
    try:
        metadata, _ = _plan(db, payload["item_id"], user, payload["token_id"], scopes, payload["selection"], strong=False)
        if metadata.selection_revision != payload["metadata_revision"]:
            raise DeliveryError("Package source or permission changed.", 409)
    except DeliveryError:
        cancel_package(db, job)
        raise DeliveryError("Package unavailable.", 404)
    outcome = json.loads(job.result_json)
    try:
        path = _cache_file(job.id)
        if list(regular_file_revision(path)) != outcome["file_revision"]:
            raise DeliveryError("Package unavailable.", 404)
        from app.services.delivery import open_checked_file

        handle = open_checked_file(path, tuple(outcome["file_revision"]))
    except OSError as exc:
        raise DeliveryError("Package unavailable.", 404) from exc
    return handle, outcome
