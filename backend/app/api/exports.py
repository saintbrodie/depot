"""Scoped, private requests and result downloads for selected archive components."""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import (
    get_client_ip, request_token, require_download, require_export, require_operation, require_search,
    token_allows,
)
from app.api.downloads import STREAM_CHUNK, BundleResponse, attachment_header
from app.core.security import log_audit
from app.database import get_db
from app.models.user import User
from app.services.catalog_access import Operation, visible_asset
from app.services.folder_delivery import MAX_MEMBERS, BundleError
from app.services.zip_exports import (
    export_status, list_zip_members, open_zip_result, owned_zip_job, queue_zip_export,
)

router = APIRouter(prefix="/api", tags=["exports"])


class ArchiveExportRequest(BaseModel):
    member_ids: list[UUID] = Field(min_length=1, max_length=MAX_MEMBERS)
    profile: Literal["zip-members"] = "zip-members"


@contextmanager
def _http_bundle_errors():
    try:
        yield
    except BundleError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="ZIP storage is unavailable") from exc


def _token_id(request: Request) -> str | None:
    token = request_token(request)
    return token.id if token else None


@router.get("/assets/{asset_id}/zip-members")
def archive_members(
    asset_id: str, request: Request,
    user: User = Depends(require_search), db: Session = Depends(get_db),
):
    with _http_bundle_errors():
        members = list_zip_members(db, asset_id, user.id)
    return {
        "members": [{"id": member.id, "name": member.name, "size_bytes": member.size} for member in members],
        "can_request_export": user.auth_provider != "guest" and token_allows(request, Operation.EXPORT)
        and visible_asset(db, asset_id, user.id, Operation.EXPORT) is not None,
    }


@router.post("/assets/{asset_id}/exports", status_code=202)
def request_archive_export(
    asset_id: str, body: ArchiveExportRequest, request: Request,
    user: User = Depends(require_export), db: Session = Depends(get_db),
):
    selected_ids = frozenset(str(member_id) for member_id in body.member_ids)
    if len(selected_ids) != len(body.member_ids):
        raise HTTPException(status_code=422, detail="Select distinct component IDs")
    with _http_bundle_errors():
        job = queue_zip_export(db, asset_id, user.id, _token_id(request), selected_ids)
        state = export_status(job)
    log_audit(db, "zip_export_requested", "asset", asset_id, user=user,
              details={"job_id": job.id, "selection_count": len(selected_ids)}, ip_address=get_client_ip(request))
    return {"job_id": job.id, "status": state}


@router.get("/jobs/{job_id}")
def archive_export_status(
    job_id: UUID, request: Request,
    user: User = Depends(require_export), db: Session = Depends(get_db),
):
    with _http_bundle_errors():
        job, export = owned_zip_job(db, str(job_id), user.id, _token_id(request))
        state = export_status(job)
    can_fetch = token_allows(request, Operation.DOWNLOAD) and visible_asset(
        db, export.asset_id, user.id, Operation.DOWNLOAD,
    ) is not None
    return {
        "job_id": job.id, "status": state, "stage": job.stage,
        "download_url": f"/api/exports/{job.id}/download" if state == "ready" and can_fetch else None,
    }


@router.post("/jobs/{job_id}/cancel")
def cancel_archive_export(
    job_id: UUID, request: Request,
    user: User = Depends(require_export), db: Session = Depends(get_db),
):
    with _http_bundle_errors():
        db.rollback()
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        job, _ = owned_zip_job(db, str(job_id), user.id, _token_id(request))
        if job.status in ("queued", "running"):
            job.status = "cancelled"
            job.stage = "Cancelled"
            job.finished_at = datetime.now(timezone.utc)
        db.commit()
        return {"job_id": job.id, "status": export_status(job)}


@router.get("/exports/{job_id}/download")
def download_archive_export(
    job_id: UUID, request: Request,
    user: User = Depends(require_download), db: Session = Depends(get_db),
):
    require_operation(request, Operation.EXPORT)
    with _http_bundle_errors():
        job, export = owned_zip_job(db, str(job_id), user.id, _token_id(request))
        handle, release = open_zip_result(db, job, export)
    try:
        size = os.fstat(handle.fileno()).st_size
        log_audit(db, "zip_export_download", "asset", export.asset_id, user=user,
                  details={"job_id": job.id, "bytes": size}, ip_address=get_client_ip(request))
        response = BundleResponse(
            iter(lambda: handle.read(STREAM_CHUNK), b""), media_type="application/zip",
            headers={
                "Content-Disposition": attachment_header("selected-components.zip"),
                "Content-Length": str(size),
                "Cache-Control": "private, no-store",
            },
        )
        response.close = release
        return response
    except BaseException:
        release()
        raise
