"""ID-based streaming downloads with HTTP Range resume and cached on-demand ZIP generation."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import stat
from collections.abc import Callable
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from anyio import CancelScope
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.types import Message, Receive, Scope, Send

from app.api.deps import (
    get_client_ip, get_current_user, get_optional_user, require_admin, require_asset,
    require_download, require_operation, request_token,
)
from app.core.path_guard import PathSecurityError
from app.core.security import log_audit
from app.database import get_db
from app.models.asset import Asset, AssetVersion
from app.models.job import DownloadHistory
from app.models.library import Library
from app.models.user import User
from app.services.archives import get_compression_semaphore
from app.services.catalog_access import Operation, asset_access, check_download_eligibility, intact_container_allowed
from app.services.delivery import execute_delivery_plan, open_checked_file, record_direct_transfer
from app.services.folder_delivery import (
    MAX_MEMBERS, BundleError, approve_folder_manifest, regular_file_revision,
    resolve_folder_plan, stage_folder_bundle,
)
from app.services.handlers import library_reader
from app.services.schema import CatalogSchemaError

router = APIRouter(prefix="/api/downloads", tags=["downloads"])

STREAM_CHUNK = 1024 * 1024  # 1 MiB
_folder_bundle_slots = BoundedSemaphore(2)


class FolderManifestRequest(BaseModel):
    payload_ids: list[UUID] = Field(min_length=1, max_length=MAX_MEMBERS)
    attribution_ids: list[UUID] = Field(default_factory=list, max_length=MAX_MEMBERS)


class BundleResponse(StreamingResponse):
    close: Callable[[], None]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.close()


class FileTransferResponse(BundleResponse):
    """Finalize history only after the response body has been sent."""

    record_transfer: Callable[[int, bool], None]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        sent = 0
        complete = False

        async def count_bytes(message: Message) -> None:
            nonlocal sent, complete
            await send(message)
            if message["type"] == "http.response.body":
                sent += len(message.get("body", b""))
                complete = not message.get("more_body", False)

        try:
            await super().__call__(scope, receive, count_bytes)
        finally:
            with CancelScope(shield=True):
                await run_in_threadpool(
                    self.record_transfer, sent, complete and sent == int(self.headers["content-length"]),
                )


def attachment_header(filename: str) -> str:
    if all(32 <= ord(char) < 127 and char not in '"\\' for char in filename):
        return f'attachment; filename="{filename}"'
    return f"attachment; filename*=utf-8''{quote(filename, safe='')}"


def _stream_handle_range(handle, start: int, end: int):
    handle.seek(start)
    remaining = end - start + 1
    while remaining > 0:
        chunk = handle.read(min(STREAM_CHUNK, remaining))
        if not chunk:
            break
        remaining -= len(chunk)
        yield chunk


@router.put("/assets/{asset_id}/bundle-manifest")
def approve_asset_bundle(
    asset_id: str,
    body: FolderManifestRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    require_operation(request, Operation.SEARCH)
    asset = require_asset(db, asset_id, admin)
    count = len(body.payload_ids) + len(body.attribution_ids)
    members = {str(member_id): "delivery_payload" for member_id in body.payload_ids}
    members.update({str(member_id): "delivery_attribution" for member_id in body.attribution_ids})
    if count > MAX_MEMBERS or count != len(members):
        raise HTTPException(status_code=422, detail="Bundle requires distinct members within the allowed count")
    try:
        manifest = approve_folder_manifest(db, asset, admin.id, members)
        log_audit(db, "folder_bundle_approved", "asset", asset.id, user=admin,
                  details={"revision": manifest.revision, "member_count": len(members)}, ip_address=get_client_ip(request))
    except BundleError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except (OSError, PathSecurityError, CatalogSchemaError) as exc:
        raise HTTPException(status_code=409, detail="Bundle source or required input is unavailable") from exc
    return {"revision": manifest.revision, "member_count": len(members)}


@router.get("/assets/{asset_id}/bundle")
def download_approved_bundle(
    asset_id: str,
    request: Request,
    user: User = Depends(require_download),
    db: Session = Depends(get_db),
):
    if not _folder_bundle_slots.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="Folder bundle capacity is in use", headers={"Retry-After": "2"})
    output = None
    preserve_stream = False

    def release():
        if output is not None:
            output.close()
        _folder_bundle_slots.release()

    try:
        user_id = user.id
        plan = resolve_folder_plan(db, asset_id, user_id)
        output = stage_folder_bundle(plan)
        # End the initial snapshot and check current credentials and source policy before serving bytes.
        db.rollback()
        refreshed = get_current_user(request, db, get_optional_user(request, db))
        require_operation(request, Operation.DOWNLOAD)
        if refreshed.id != user_id or resolve_folder_plan(db, asset_id, user_id) != plan:
            raise BundleError("Bundle changed during delivery")
        size = os.fstat(output.fileno()).st_size
        log_audit(db, "folder_bundle_download", "asset", asset_id, user=refreshed,
                  details={"revision": plan.revision, "size": size}, ip_address=get_client_ip(request))
        response = BundleResponse(
            iter(lambda: output.read(STREAM_CHUNK), b""), media_type="application/zip",
            headers={
                "Content-Disposition": attachment_header(f"{Path(plan.directory).name}-components.zip"),
                "Content-Length": str(size),
                "Cache-Control": "private, no-store",
            },
        )
        response.close = release
        preserve_stream = True
        return response
    except BundleError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    finally:
        if not preserve_stream:
            release()


@router.get("/assets/{asset_id}")
async def download_asset(
    asset_id: str,
    request: Request,
    version_id: str | None = Query(default=None),
    user: User = Depends(require_download),
    db: Session = Depends(get_db),
):
    return await deliver_asset(db, request, asset_id, user, version_id)


async def deliver_asset(
    db: Session, request: Request, asset_id: str, user: User, version_id: str | None = None,
    *, inline_type: str | None = None,
):
    asset = require_asset(db, asset_id, user, Operation.DOWNLOAD)
    library = db.get(Library, asset.library_id)
    if library is None:
        raise HTTPException(status_code=404, detail="Library not found")

    version: AssetVersion | None = None
    if version_id:
        version = db.get(AssetVersion, version_id)
        if version is None or version.asset_id != asset.id:
            raise HTTPException(status_code=404, detail="Asset version not found")
    else:
        version = next((v for v in asset.versions if v.is_primary), None) or (
            asset.versions[0] if asset.versions else None
        )

    eligible, blocked_reason, blocked_status = check_download_eligibility(db, asset, version)
    if not eligible:
        raise HTTPException(status_code=blocked_status, detail=blocked_reason or "Download unavailable")

    rel_path = version.relative_path if version else asset.relative_path
    if inline_type and (rel_path != asset.relative_path or asset.availability_status != "available"):
        raise HTTPException(status_code=404, detail="Media unavailable")
    try:
        source_path = library_reader(library.id, library.root_path, policy=library.discovery_config_json).resolve_path(rel_path)
        source_mode = source_path.lstat().st_mode
    except (PathSecurityError, CatalogSchemaError) as exc:
        raise HTTPException(status_code=403, detail="Source path is outside the read-only library scope") from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Source asset is currently offline or missing on storage") from exc

    if inline_type and not stat.S_ISREG(source_mode):
        raise HTTPException(status_code=404, detail="Media unavailable")
    delivery_mode = "direct"
    staged_handle = None
    if stat.S_ISDIR(source_mode):
        token = request_token(request)
        sem = get_compression_semaphore()
        try:
            async with sem:
                result = await asyncio.to_thread(
                    execute_delivery_plan, db, asset.id, user, scope="directory_release",
                    version_id=version.id if version else None, token_id=token.id if token else None,
                    ip_address=get_client_ip(request),
                )
            staged_handle = result.staged_handle
            assert staged_handle is not None
        except BundleError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        except (PathSecurityError, CatalogSchemaError) as exc:
            raise HTTPException(status_code=403, detail="Source path is outside the read-only library scope") from exc
        except OSError as exc:
            raise HTTPException(status_code=503, detail="Source directory is unavailable during delivery") from exc
        download_name = f"{source_path.name}.zip"
        delivery_mode = "zip_cache"
        file_size = os.fstat(staged_handle.fileno()).st_size
    elif stat.S_ISREG(source_mode):
        try:
            frev = regular_file_revision(source_path)
        except BundleError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=503, detail="Source asset is currently offline or missing on storage") from exc
        download_name = source_path.name
        file_size = frev[2]
        file_etag = f'"{frev[0]}-{frev[1]}-{frev[2]}-{frev[3]}"'
        if inline_type:
            if (file_size != asset.total_size_bytes or asset.source_mtime is None
                    or abs(asset.source_mtime - frev[3] / 1_000_000_000) > 0.000001):
                raise HTTPException(status_code=409, detail="Media changed. Rescan the library.")
            if request.headers.get("if-none-match") == file_etag:
                return Response(status_code=304, headers={"ETag": file_etag, "Cache-Control": "private, no-store"})
    else:
        raise HTTPException(status_code=403, detail="Source is not a regular file or directory")

    content_type = inline_type or mimetypes.guess_type(download_name)[0] or "application/octet-stream"

    # HTTP Range + If-Range support for resumable direct downloads on verified revision
    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")
    start = 0
    end = max(0, file_size - 1)
    status_code = 200
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": "inline" if inline_type else attachment_header(download_name),
        "X-Content-Type-Options": "nosniff",
        "X-Depot-Delivery-Mode": delivery_mode,
    }
    if staged_handle is None:
        headers["ETag"] = file_etag

    if range_header and range_header.startswith("bytes=") and file_size > 0:
        if if_range and staged_handle is None and if_range.strip() != file_etag:
            start, end, status_code = 0, file_size - 1, 200
        else:
            try:
                range_spec = range_header[6:].split(",")[0].strip()
                s_str, e_str = range_spec.split("-", 1)
                if s_str:
                    start = int(s_str)
                    end = int(e_str) if e_str else file_size - 1
                elif e_str:
                    suffix = int(e_str)
                    start = max(0, file_size - suffix)
                    end = file_size - 1
                if start >= file_size or start > end:
                    if staged_handle is not None:
                        staged_handle.close()
                    raise HTTPException(status_code=416, detail="Requested range not satisfiable")
                end = min(end, file_size - 1)
                status_code = 206
                headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
            except ValueError:
                start = 0
                end = file_size - 1

    sent_length = (end - start + 1) if file_size > 0 else 0
    headers["Content-Length"] = str(sent_length)
    headers["Cache-Control"] = "private, no-store"

    if start == 0 or inline_type:
        log_audit(
            db,
            "media_stream" if inline_type else "asset_download",
            "asset",
            asset.id,
            user=user,
            details={"filename": download_name, "mode": delivery_mode, "size": file_size},
            ip_address=get_client_ip(request),
        )

    if staged_handle is not None:
        response = BundleResponse(
            _stream_handle_range(staged_handle, start, end),
            status_code=status_code,
            media_type=content_type,
            headers=headers,
        )
        response.close = staged_handle.close
        return response

    from app.services.catalog import resolve_item_id_for_asset

    asset_id_for_history = asset.id
    item_id = resolve_item_id_for_asset(db, asset.id) or asset.id
    version_id_for_history = version.id if version else None
    user_id, ip = user.id, get_client_ip(request)
    try:
        handle = open_checked_file(source_path, frev)
    except BundleError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Source asset is currently offline or missing on storage") from exc
    response = FileTransferResponse(
        _stream_handle_range(handle, start, end),
        status_code=status_code,
        media_type=content_type,
        headers=headers,
    )
    response.close = handle.close
    response.record_transfer = lambda sent, completed: record_direct_transfer(
        asset_id=asset_id_for_history, item_id=item_id, version_id=version_id_for_history, user_id=user_id,
        filename=download_name, ip_address=ip, sent_bytes=sent, completed=completed,
    )
    return response


@router.get("/history")
def download_history(
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(require_download),
    db: Session = Depends(get_db),
):
    stmt = (
        select(DownloadHistory).join(Asset, Asset.id == DownloadHistory.asset_id)
        .where(asset_access(user.id, Operation.DOWNLOAD))
        .order_by(desc(DownloadHistory.created_at)).limit(limit)
    )
    if user.role != "admin":
        stmt = stmt.where(DownloadHistory.user_id == user.id)
    rows = db.scalars(stmt).all()
    items = []
    for r in rows:
        asset = db.get(Asset, r.asset_id)
        dl_user = db.get(User, r.user_id) if r.user_id else None
        items.append(
            {
                "id": r.id,
                "asset_id": r.asset_id,
                "asset_title": asset.title if asset else "Removed",
                "filename": r.filename,
                "bytes_sent": r.bytes_sent,
                "delivery_mode": r.delivery_mode,
                "username": dl_user.username if dl_user else "unknown",
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return {"items": items}
