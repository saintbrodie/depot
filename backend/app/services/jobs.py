"""Lightweight persistent SQLite background job queue with restart recovery."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import case, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_session_factory
from app.models.asset import Asset
from app.models.catalog import CatalogItem
from app.models.job import BackgroundJob
from app.services.archives import enforce_archive_cache_limit
from app.services.derivatives import (
    DERIVATIVE_JOB_TYPES,
    clean_abandoned_derivative_scratch,
    generate_asset_derivatives,
    generate_library_derivatives,
)
from app.services.enrichment import (
    USER_AGENT,
    enrich_asset_sync,
    enrich_from_zip_archive,
    enrich_vigilante_and_local_heuristics,
    external_enrichment_allowed,
)
from app.services.folder_delivery import BundleError
from app.services.format_inspection import WORKFLOW_JOB, inspect_catalog_workflow
from app.services.indexer import reindex_single_asset, scan_library
from app.services.scan_process import SCAN_JOB_TYPES, ScannerProcess, ScannerProcessError
from app.services.zip_exports import ZIP_EXPORT_JOB, clean_abandoned_zip_scratch, run_zip_export
from app.services.prepared_packages import PREPARED_PACKAGE_JOB, clean_prepared_packages, run_prepared_package
from app.services.discovery_policy import POLICY_REVIEW_JOB, run_policy_review
from app.models.library import Library

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def enqueue_job(
    db: Session,
    job_type: str,
    *,
    library_id: str | None = None,
    asset_id: str | None = None,
    payload: dict[str, Any] | None = None,
    created_by: str | None = None,
) -> BackgroundJob:
    job = BackgroundJob(
        job_type=job_type,
        library_id=library_id,
        asset_id=asset_id,
        status="queued",
        stage="Queued",
        payload_json=json.dumps(payload or {}),
        created_by=created_by,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


class JobWorker:
    def __init__(self) -> None:
        self._tasks: list[asyncio.Task] = []
        self._stop_event: asyncio.Event | None = None
        self._scanner = ScannerProcess()

    async def start(self) -> None:
        self._stop_event = asyncio.Event()
        # Recover any orphaned running jobs from an unclean restart
        factory = get_session_factory()
        with factory() as db:
            orphans = db.scalars(
                select(BackgroundJob).where(BackgroundJob.status == "running")
            ).all()
            for j in orphans:
                j.status = "queued"
                j.stage = "Resuming after server restart"
            if orphans:
                db.commit()
        try:
            clean_abandoned_zip_scratch()
        except (BundleError, OSError):
            logger.warning("ZIP export scratch could not be maintained")
        try:
            clean_prepared_packages(startup=True)
        except (BundleError, OSError, ValueError):
            logger.warning("Prepared package scratch could not be maintained")
        try:
            clean_abandoned_derivative_scratch()
        except OSError:
            logger.warning("Derivative scratch could not be maintained")
        concurrency = max(1, get_settings().derivative_max_concurrency)
        self._tasks = [
            asyncio.create_task(self._loop(lane="general"), name="depot-job-worker"),
            asyncio.create_task(self._loop(lane="exports"), name="depot-export-worker"),
            asyncio.create_task(self._inference_loop(), name="depot-inference-worker"),
            *[
                asyncio.create_task(self._loop(lane="derivatives"), name=f"depot-derivative-worker-{idx}")
                for idx in range(concurrency)
            ],
        ]
        logger.info("Background job worker started")

    async def _inference_loop(self) -> None:
        stop_event = self._stop_event
        if stop_event is None:
            return
        while not stop_event.is_set():
            try:
                await asyncio.to_thread(self._run_inference_tick)
            except Exception as exc:
                logger.exception("Error in automatic inference worker tick: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass

    def _run_inference_tick(self) -> None:
        from app.models.ai import AiLibraryPolicy, InferenceHost, InferenceJob
        from app.services.inference import run_automatic_inference_tick

        factory = get_session_factory()
        with factory() as db:
            has_host = db.scalar(
                select(InferenceHost.id)
                .where(
                    InferenceHost.enabled.is_(True),
                    InferenceHost.paused.is_(False),
                    InferenceHost.schedule_mode != "manual",
                )
                .limit(1)
            )
            if has_host is None:
                return
            has_work = db.scalar(
                select(AiLibraryPolicy.library_id)
                .where(
                    AiLibraryPolicy.allow_inference.is_(True),
                    AiLibraryPolicy.processing_mode == "automatic",
                )
                .limit(1)
            ) or db.scalar(
                select(InferenceJob.id)
                .where(InferenceJob.status.in_(("queued", "running")))
                .limit(1)
            )
            if has_work is None:
                return
            run_automatic_inference_tick(db)

    async def stop(self) -> None:
        if self._stop_event:
            self._stop_event.set()
        try:
            for task in self._tasks:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        finally:
            self._tasks.clear()
            try:
                await asyncio.to_thread(self._scanner.close)
            except ScannerProcessError:
                logger.exception("Scanner could not be reaped during shutdown")
        logger.info("Background job worker stopped")

    async def _loop(self, *, lane: str) -> None:
        stop_event = self._stop_event
        if stop_event is None:
            return
        while not stop_event.is_set():
            job_id: str | None = None
            job_type: str | None = None
            factory = get_session_factory()
            try:
                with factory() as db:
                    if lane == "exports":
                        predicate = BackgroundJob.job_type.in_((ZIP_EXPORT_JOB, PREPARED_PACKAGE_JOB))
                    elif lane == "derivatives":
                        predicate = BackgroundJob.job_type.in_(DERIVATIVE_JOB_TYPES)
                    else:
                        predicate = (
                            (~BackgroundJob.job_type.in_((ZIP_EXPORT_JOB, PREPARED_PACKAGE_JOB)))
                            & (~BackgroundJob.job_type.in_(DERIVATIVE_JOB_TYPES))
                        )
                    priority = [case((BackgroundJob.job_type == "generate_derivatives", 0), else_=1)] if lane == "derivatives" else []
                    next_job = (
                        select(BackgroundJob.id, BackgroundJob.job_type).where(BackgroundJob.status == "queued", predicate)
                        .order_by(*priority, BackgroundJob.created_at.asc())
                        .limit(1)
                    )
                    candidate = db.execute(next_job).first()
                    if candidate is not None:
                        job_type = candidate.job_type
                        job_id = db.scalar(update(BackgroundJob).where(
                            BackgroundJob.id == candidate.id, BackgroundJob.status == "queued",
                        ).values(status="running", started_at=_utcnow(), stage="Starting").returning(BackgroundJob.id))
                        db.commit()
            except Exception as exc:
                logger.exception("Error polling job queue: %s", exc)

            if job_id:
                try:
                    if job_type == PREPARED_PACKAGE_JOB:
                        await asyncio.to_thread(run_prepared_package, job_id, stop_event.is_set)
                    elif lane == "exports":
                        await asyncio.to_thread(run_zip_export, job_id, stop_event.is_set)
                    elif job_type in SCAN_JOB_TYPES:
                        await asyncio.to_thread(self._execute_scan_job, job_id, stop_event.is_set)
                    else:
                        await asyncio.to_thread(self._execute_job, job_id)
                except Exception as exc:
                    logger.exception("Unhandled error in %s worker for job %s: %s", lane, job_id, exc)
                    try:
                        with factory() as err_db:
                            err_db.execute(update(BackgroundJob).where(
                                BackgroundJob.id == job_id, BackgroundJob.status == "running",
                            ).values(status="failed", stage="Failed", error_message=str(exc)[:1000], finished_at=_utcnow()))
                            err_db.commit()
                    except Exception:
                        logger.exception("Failed recording unhandled error for job %s", job_id)
            else:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=1.5)
                except asyncio.TimeoutError:
                    pass

    def _execute_scan_job(self, job_id: str, stopping: Callable[[], bool]) -> None:
        factory = get_session_factory()
        active_job = update(BackgroundJob).where(BackgroundJob.id == job_id, BackgroundJob.status == "running")
        for attempt in range(2):
            try:
                if self._scanner.run(job_id, stopping):
                    return
                break
            except ScannerProcessError:
                if stopping():
                    # Startup will requeue under the catalog fence once the old child exits.
                    return
                if attempt:
                    raise
                with factory() as db:
                    retry = db.execute(active_job.values(stage="Resuming after scanner restart")).rowcount
                    db.commit()
                if not retry:
                    return
                logger.warning("Scanner exited during job %s. Restarting from committed observations.", job_id)

        with factory() as db:
            db.execute(active_job.values(status="queued", stage="Resuming after server restart"))
            db.commit()

    def _execute_job(self, job_id: str, *, scanner_stopping: Callable[[], bool] | None = None) -> None:
        factory = get_session_factory()
        with factory() as db:
            job = db.get(BackgroundJob, job_id)
            if job is None or job.status != "running":
                return

            active_job = update(BackgroundJob).where(BackgroundJob.id == job_id, BackgroundJob.status == "running")
            current_details: dict[str, Any] = {}

            def _update_details(details: dict[str, Any]) -> None:
                nonlocal current_details
                current_details = {**details, "updated_at": _utcnow().isoformat()}

            def _progress(cur: int, total: int, stage: str) -> None:
                progress = {"progress_current": cur, "progress_total": total, "stage": stage[:190]}
                if current_details:
                    progress["checkpoint_json"] = json.dumps(current_details, default=str)
                # The scanner owns its final reconciliation and generation transaction.
                if scanner_stopping is not None and current_details.get("phase") == "finalizing":
                    return
                db.execute(active_job.values(**progress))
                db.commit()

            last_cancel_poll = 0.0
            cached_cancelled = False

            def _cancelled() -> bool:
                nonlocal last_cancel_poll, cached_cancelled
                if (cached_cancelled or (scanner_stopping is not None and scanner_stopping())
                        or (self._stop_event is not None and self._stop_event.is_set())):
                    cached_cancelled = True
                    return True
                now = time.monotonic()
                if now - last_cancel_poll < 0.5:
                    return False
                last_cancel_poll = now
                # Poll through a separate read session so progress writes cannot mask a cancellation.
                with factory() as observer:
                    if observer.scalar(select(BackgroundJob.status).where(BackgroundJob.id == job_id)) == "cancelled":
                        cached_cancelled = True
                        return True
                return False

            try:
                payload = json.loads(job.payload_json or "{}")
                if job.job_type == POLICY_REVIEW_JOB:
                    result = run_policy_review(db, job, payload, _cancelled, _progress)
                elif job.job_type == "scan_library" and job.library_id:
                    result = scan_library(
                        db,
                        job.library_id,
                        force=bool(payload.get("force", False)),
                        compute_dir_sizes=bool(payload.get("compute_dir_sizes", False)),
                        progress_cb=_progress,
                        cancelled=_cancelled,
                        allow_empty_root=bool(payload.get("allow_empty_root", False)),
                        details_cb=_update_details,
                        job_id=job.id,
                        **({"subtree": payload["subtree"], "scope_stamp": payload.get("scope_stamp")}
                           if payload.get("subtree") is not None else {}),
                    )
                elif job.job_type == "reindex_asset" and job.asset_id:
                    _progress(0, 1, "Reindexing asset")
                    result = reindex_single_asset(db, job.asset_id, cancelled=_cancelled)
                    _progress(1, 1, "Reindex complete")
                elif job.job_type == "enrich_asset" and job.asset_id:
                    _progress(0, 1, "Extracting local metadata")
                    result = enrich_asset_sync(db, job.asset_id, rate_limit_sec=0.35, max_images=5)
                    _progress(1, 1, f"Enrichment: {result.get('status')}")
                elif job.job_type == "enrich_library" and job.library_id:
                    only_pending = bool(payload.get("only_pending", True))
                    stmt = select(Asset.id).where(
                        Asset.library_id == job.library_id,
                        ~Asset.id.in_(select(CatalogItem.id).where(
                            CatalogItem.handler_id.in_(("photography", "automatic"))
                            | CatalogItem.kind.in_(("photo", "photo_sidecar", "camera_original")),
                        )),
                    )
                    if only_pending:
                        stmt = stmt.where(
                            Asset.enrichment_status.in_(["pending", "failed", "error", "no_link"])
                        )
                    asset_ids = list(db.scalars(stmt.order_by(Asset.relative_path)).all())
                    total = len(asset_ids)
                    allow_external = external_enrichment_allowed(db)
                    stats = {
                        "status": "completed",
                        "total": total,
                        "enriched": 0,
                        "local_enriched": 0,
                        "blocked": 0,
                        "broken": 0,
                        "failed": 0,
                        "external_blocked": not allow_external,
                    }
                    if total == 0:
                        _progress(0, 0, "All assets already enriched")
                        result = stats
                    else:
                        lib = db.get(Library, job.library_id)
                        enrich_started = time.monotonic()
                        recent_enriched: deque[str] = deque(maxlen=8)
                        client = (
                            httpx.Client(
                                headers={
                                    "User-Agent": USER_AGENT,
                                    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
                                    "Accept-Language": "en-US,en;q=0.8",
                                },
                                follow_redirects=True,
                                timeout=14.0,
                            )
                            if allow_external
                            else None
                        )
                        try:
                            for idx, aid in enumerate(asset_ids, start=1):
                                db.refresh(job)
                                if job.status == "cancelled":
                                    return
                                asset = db.get(Asset, aid)
                                if asset is None:
                                    continue
                                title_short = (asset.title or asset.original_name or "")[:48]
                                recent_enriched.append((asset.relative_path or asset.original_name or "")[:140])
                                elapsed = max(0.01, time.monotonic() - enrich_started)
                                rate = round(idx / elapsed, 1)
                                eta = int(round((total - idx) / rate)) if rate > 0 and idx < total else 0
                                _update_details({
                                    "phase": "enriching",
                                    "phase_label": "Extracting local metadata" if not allow_external else "Enriching metadata",
                                    "current_path": (asset.relative_path or asset.original_name or "")[:180],
                                    "completed": stats["enriched"] + stats["local_enriched"],
                                    "failed": stats["failed"] + stats["broken"],
                                    "rate_per_sec": rate,
                                    "rate_unit": "assets/s",
                                    "eta_seconds": eta,
                                    "recent_items": list(reversed(recent_enriched)),
                                })
                                _progress(idx, total, f"Processing {idx:,}/{total:,} — {title_short}")
                                rel_parts = [p for p in asset.relative_path.replace("\\", "/").casefold().split("/") if p]
                                is_vig = "vigilante" in rel_parts[:2]
                                if is_vig and not asset.links:
                                    from app.services.search import bump_catalog_generation

                                    if lib:
                                        enrich_from_zip_archive(db, asset, lib)
                                    enrich_vigilante_and_local_heuristics(db, asset)
                                    asset.enrichment_status = "local_enriched" if asset.description else "local_only"
                                    bump_catalog_generation(db)
                                    db.commit()
                                    stats["local_enriched"] += 1
                                    continue
                                try:
                                    res = enrich_asset_sync(
                                        db,
                                        aid,
                                        client=client,
                                        allow_fab_search_fallback=False,
                                        rate_limit_sec=0.35,
                                        max_images=5,
                                    )
                                except Exception as item_exc:
                                    logger.warning("Enrichment failed for asset %s: %s", aid, item_exc)
                                    db.rollback()
                                    job = db.get(BackgroundJob, job_id)
                                    if job is None or job.status == "cancelled":
                                        return
                                    stats["failed"] += 1
                                    continue
                                st = res.get("status", "failed")
                                if st == "enriched":
                                    stats["enriched"] += 1
                                elif st == "local_enriched":
                                    stats["local_enriched"] += 1
                                elif st == "blocked":
                                    stats["blocked"] += 1
                                elif st == "broken":
                                    stats["broken"] += 1
                                elif st != "local_only":
                                    stats["failed"] += 1
                        finally:
                            if client is not None:
                                client.close()
                        result = stats
                elif job.job_type == WORKFLOW_JOB and job.asset_id:
                    _progress(0, 1, "Inspecting workflow structure")
                    result = inspect_catalog_workflow(db, job.asset_id, payload.get("source_revision"), cancelled=_cancelled)
                    _progress(1, 1, "Workflow inspection finished")
                elif job.job_type == "generate_derivatives" and job.asset_id:
                    _progress(0, 1, "Generating derivatives")
                    result = generate_asset_derivatives(
                        db,
                        job.asset_id,
                        include_video_proxy=payload.get("include_video_proxy"),
                        expected_revision=payload.get("source_revision"),
                        cancelled=_cancelled,
                    )
                    _progress(1, 1, f"Derivatives: {result.get('status')}")
                elif job.job_type == "generate_library_derivatives" and job.library_id:
                    result = generate_library_derivatives(
                        db,
                        job.library_id,
                        include_video_proxy=payload.get("include_video_proxy"),
                        progress_cb=_progress,
                        cancelled=_cancelled,
                        details_cb=_update_details,
                    )
                elif job.job_type == "cache_cleanup":
                    _progress(0, 1, "Cleaning archive cache")
                    result = enforce_archive_cache_limit()
                    clean_prepared_packages()
                    _progress(1, 1, "Cache cleanup complete")
                else:
                    raise ValueError(f"Unsupported job type: {job.job_type}")

                domain_status = str(result.get("status") or "completed")
                if domain_status == "cancelled" and scanner_stopping is not None and scanner_stopping():
                    # The supervisor requeues after the child has relinquished the catalog.
                    return
                status = "completed"
                stage = "Completed"
                error = None
                if domain_status == "cancelled":
                    status, stage = "cancelled", "Cancelled"
                elif domain_status == "failed":
                    status, stage = "failed", "Failed"
                    if result.get("error"):
                        error = str(result["error"])[:1000]
                elif domain_status == "offline":
                    stage = "Offline — source unavailable"
                    if result.get("error"):
                        error = str(result["error"])[:1000]
                elif domain_status == "partial":
                    stage = "Partial coverage"
                final = dict(status=status, stage=stage, error_message=error, result_json=json.dumps(result, default=str),
                             finished_at=_utcnow())
                if current_details:
                    current_details["phase"] = domain_status
                    if job.job_type == "scan_library":
                        current_details["phase_label"] = "Inventory ready" if domain_status == "completed" else stage
                        current_details["retryable_gaps"] = len((result.get("coverage") or {}).get("gaps", []))
                    current_details["coverage_status"] = domain_status
                    current_details["eta_seconds"] = None
                    current_details["updated_at"] = _utcnow().isoformat()
                    final["checkpoint_json"] = json.dumps(current_details, default=str)
                db.execute(active_job.values(**final))
                db.commit()
            except Exception as exc:
                logger.exception("Job %s (%s) failed", job_id, getattr(job, "job_type", "unknown"))
                try:
                    db.rollback()
                except Exception:
                    pass
                if scanner_stopping is None or not scanner_stopping():
                    failed = dict(status="failed", error_message=str(exc)[:1000], stage="Failed", finished_at=_utcnow())
                    if current_details:
                        current_details["phase"] = "failed"
                        current_details["eta_seconds"] = None
                        current_details["updated_at"] = _utcnow().isoformat()
                        failed["checkpoint_json"] = json.dumps(current_details, default=str)
                    db.execute(active_job.values(**failed))
                    db.commit()


job_worker = JobWorker()
