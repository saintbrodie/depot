"""ID-based streaming downloads with HTTP Range resume and cached on-demand ZIP generation."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import stat
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.api.deps import get_client_ip, require_asset, require_download
from app.core.path_guard import PathSecurityError
from app.core.security import log_audit
from app.database import get_db
from app.models.asset import Asset, AssetVersion
from app.models.job import DownloadHistory
from app.models.library import Library
from app.models.user import User
from app.services.archives import build_cached_zip_for_directory, get_compression_semaphore
from app.services.catalog_access import Operation, asset_access
from app.services.handlers import library_reader
from app.services.schema import CatalogSchemaError

router = APIRouter(prefix="/api/downloads", tags=["downloads"])

STREAM_CHUNK = 1024 * 1024  # 1 MiB


def attachment_header(filename: str) -> str:
    if all(32 <= ord(char) < 127 and char not in '"\\' for char in filename):
        return f'attachment; filename="{filename}"'
    return f"attachment; filename*=utf-8''{quote(filename, safe='')}"


def _stream_file_range(file_path: Path, start: int, end: int):
    with file_path.open("rb") as f:
        f.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = f.read(min(STREAM_CHUNK, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


@router.get("/assets/{asset_id}")
async def download_asset(
    asset_id: str,
    request: Request,
    version_id: str | None = Query(default=None),
    user: User = Depends(require_download),
    db: Session = Depends(get_db),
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

    rel_path = version.relative_path if version else asset.relative_path
    try:
        source_path = library_reader(library.id, library.root_path).resolve_path(rel_path)
        source_mode = source_path.stat().st_mode
    except (PathSecurityError, CatalogSchemaError) as exc:
        raise HTTPException(status_code=403, detail="Source path is outside the read-only library scope") from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Source asset is currently offline or missing on storage") from exc

    delivery_mode = "direct"
    if stat.S_ISDIR(source_mode):
        # Build/reuse cached ZIP inside Depot's separate archive cache (never writes to source!)
        sem = get_compression_semaphore()
        async with sem:
            served_path = await asyncio.to_thread(build_cached_zip_for_directory, source_path, asset, version)
        download_name = f"{source_path.name}.zip"
        delivery_mode = "zip_cache"
    elif stat.S_ISREG(source_mode):
        served_path = source_path
        download_name = source_path.name
    else:
        raise HTTPException(status_code=403, detail="Source is not a regular file or directory")

    file_size = served_path.stat().st_size
    content_type = mimetypes.guess_type(download_name)[0] or "application/octet-stream"

    # HTTP Range support for resumable direct downloads
    range_header = request.headers.get("range")
    start = 0
    end = max(0, file_size - 1)
    status_code = 200
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": attachment_header(download_name),
        "X-Depot-Delivery-Mode": delivery_mode,
    }

    if range_header and range_header.startswith("bytes=") and file_size > 0:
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

    # Record download history only on full start (start == 0)
    if start == 0:
        asset.download_count = (asset.download_count or 0) + 1
        db.add(
            DownloadHistory(
                asset_id=asset.id,
                version_id=version.id if version else None,
                user_id=user.id,
                filename=download_name,
                bytes_sent=file_size,
                delivery_mode=delivery_mode,
                ip_address=get_client_ip(request),
            )
        )
        db.commit()
        log_audit(
            db,
            "asset_download",
            "asset",
            asset.id,
            user=user,
            details={"filename": download_name, "mode": delivery_mode, "size": file_size},
            ip_address=get_client_ip(request),
        )

    return StreamingResponse(
        _stream_file_range(served_path, start, end),
        status_code=status_code,
        media_type=content_type,
        headers=headers,
    )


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
