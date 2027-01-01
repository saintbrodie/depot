"""Queue and resume authorized prepared package deliveries."""

import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy.orm import Session

from app.api.assets import DeliveryPlanRequest
from app.api.deps import get_client_ip, request_token, require_download, require_non_guest
from app.api.downloads import FileTransferResponse, _stream_handle_range, attachment_header
from app.database import get_db, get_session_factory
from app.models.job import DownloadHistory
from app.models.user import User
from app.services.catalog_access import Operation, visible_asset
from app.services.client_mapping import mapped_client_path
from app.services.delivery import DeliveryError
from app.services.prepared_packages import (
    cancel_package, open_package, owned_package, prepared_status, queue_package, review_package,
)


router = APIRouter(prefix="/api/packages", tags=["packages"])
_RANGE = re.compile(r"bytes=([0-9]{0,20})-([0-9]{0,20})")


class PreparePackageRequest(DeliveryPlanRequest):
    confirmation: str = Field(min_length=1, max_length=240)


def _token_id(request: Request) -> str | None:
    token = request_token(request)
    return token.id if token else None


def _selection(body: DeliveryPlanRequest) -> dict:
    return body.model_dump(include={"scope", "version_id", "selected_member_ids", "occurrence_id"})


@router.get("/location/{asset_id}")
def copy_client_location(
    asset_id: str, platform: str, request: Request, user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    asset = visible_asset(db, asset_id, user.id, Operation.DOWNLOAD)
    path = mapped_client_path(asset, user, platform, token=request_token(request) is not None) if asset else None
    if path is None:
        raise HTTPException(status_code=404, detail="Client location unavailable")
    return {"path": path}


@router.post("/items/{item_id}/preview")
def preview_prepared_package(
    item_id: str, body: DeliveryPlanRequest, request: Request, user: User = Depends(require_download),
    db: Session = Depends(get_db),
):
    try:
        return review_package(db, item_id, user.id, _token_id(request), _selection(body))
    except DeliveryError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.post("/items/{item_id}", status_code=202)
def enqueue_prepared_package(
    item_id: str, body: PreparePackageRequest, request: Request, user: User = Depends(require_download),
    db: Session = Depends(get_db),
):
    try:
        return prepared_status(queue_package(
            db, item_id, user.id, _token_id(request), _selection(body), body.confirmation,
        ))
    except DeliveryError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/{job_id}")
def get_prepared_status(
    job_id: str, request: Request, user: User = Depends(require_download), db: Session = Depends(get_db),
):
    try:
        job, _ = owned_package(db, job_id, user.id, _token_id(request))
        return prepared_status(job)
    except DeliveryError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.delete("/{job_id}")
def delete_prepared_package(
    job_id: str, request: Request, user: User = Depends(require_download), db: Session = Depends(get_db),
):
    try:
        job, _ = owned_package(db, job_id, user.id, _token_id(request))
        cancel_package(db, job)
    except DeliveryError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {"status": "cancelled"}


@router.get("/{job_id}/file")
def download_prepared_package(
    job_id: str, request: Request, user: User = Depends(require_download), db: Session = Depends(get_db),
):
    try:
        job, payload = owned_package(db, job_id, user.id, _token_id(request))
        handle, result = open_package(db, job, payload)
    except DeliveryError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    etag = f'"{result["etag"]}"'
    headers = {"ETag": etag, "Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff",
               "Cache-Control": "private, no-store", "Content-Disposition": attachment_header(result["filename"])}
    if request.headers.get("if-none-match") in ("*", etag):
        handle.close()
        return Response(status_code=304, headers=headers)
    size = result["size"]
    start, end, status_code = 0, size - 1, 200
    requested = request.headers.get("range")
    if requested and request.headers.get("if-range", etag) == etag:
        match = _RANGE.fullmatch(requested.strip())
        if match and (match[1] or match[2]):
            if match[1]:
                start = int(match[1])
                end = min(end, int(match[2])) if match[2] else end
            else:
                start = max(0, size - int(match[2]))
            if start <= end:
                status_code = 206
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        if status_code != 206:
            handle.close()
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
    headers["Content-Length"] = str(end - start + 1)
    requester, ip = user.id, get_client_ip(request)
    response = FileTransferResponse(
        _stream_handle_range(handle, start, end), media_type="application/zip", headers=headers, status_code=status_code,
    )
    response.close = handle.close

    def record(sent, complete):
        with get_session_factory()() as transfer:
            transfer.add(DownloadHistory(
                asset_id=result["asset_id"], item_id=result["item_id"], manifest_id=result["manifest_id"],
                user_id=requester, filename=result["filename"], bytes_sent=sent, ip_address=ip,
                delivery_mode="zip_prepared", completion_status="completed" if complete else "interrupted",
            ))
            transfer.commit()

    response.record_transfer = record
    return response
