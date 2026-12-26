"""Authorized thumbnail and local preview media serving by preview ID."""

from __future__ import annotations

import mimetypes

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import request_token, require_preview
from app.config import get_settings
from app.core.path_guard import PathSecurityError, safe_resolve_under_root
from app.database import get_db
from app.models.asset import AssetPreview
from app.models.catalog import CatalogItem
from app.models.library import Library
from app.models.user import User
from app.services.catalog_access import Operation, preview_allowed, preview_source, visible_asset
from app.services.folder_delivery import BundleError, regular_file_revision
from app.services.handlers import library_reader
from app.services.schema import CatalogSchemaError

router = APIRouter(prefix="/api/media", tags=["media"])


@router.get("/thumbnails/{preview_id}")
def serve_preview(
    preview_id: str,
    request: Request,
    user: User = Depends(require_preview),
    db: Session = Depends(get_db),
):
    preview = db.get(AssetPreview, preview_id)
    if preview is None or preview.state in ("revoked", "stale"):
        raise HTTPException(status_code=404, detail="Preview not found")
    asset = None
    if preview.asset_id is not None:
        asset = visible_asset(db, preview.asset_id, user.id, Operation.PREVIEW)
        if asset is None:
            raise HTTPException(status_code=404, detail="Preview not found")
    elif preview.item_id is not None:
        from sqlalchemy import select
        from app.services.catalog_access import library_access

        item = db.get(CatalogItem, preview.item_id)
        if item is None or db.scalar(
            select(Library.id).where(Library.id == item.library_id, library_access(Library.id, user.id, Operation.PREVIEW))
        ) is None:
            raise HTTPException(status_code=404, detail="Preview not found")
    else:
        raise HTTPException(status_code=404, detail="Preview not found")

    if not preview_allowed(db, preview, asset, user.id):
        raise HTTPException(status_code=404, detail="Preview not found")

    settings = get_settings()

    # 1. Cached thumbnail in Depot's local thumbnails directory
    if preview.cached_filename:
        try:
            cached = safe_resolve_under_root(str(settings.thumbnails_dir), preview.cached_filename)
            if cached.is_file():
                st = cached.stat()
                etag = f'W/"{preview.id}-{st.st_mtime_ns}-{st.st_size}"'
                # private, no-cache ensures browser always revalidates authorization while avoiding re-downloading bytes.
                media_type = preview.mime_type or "image/webp"
                cache_headers = {
                    "Cache-Control": "private, no-cache",
                    "ETag": etag,
                    "X-Content-Type-Options": "nosniff",
                }
                if media_type == "image/svg+xml" or cached.suffix.lower() == ".svg":
                    media_type = "image/svg+xml"
                    cache_headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
                if request.headers.get("if-none-match") == etag:
                    return Response(status_code=304, headers=cache_headers)
                return FileResponse(
                    cached,
                    media_type=media_type,
                    headers=cache_headers,
                )
        except PathSecurityError:
            raise HTTPException(status_code=403, detail="Invalid preview path")

    # Only the legacy browser workflow retains companion-file fallback.
    if asset is None:
        raise HTTPException(status_code=404, detail="Preview file unavailable")
    item = db.get(CatalogItem, asset.id)
    if (
        preview.origin == "photography"
        or preview.origin.startswith("derivative_")
        or (item and item.handler_id in {"photography", "automatic"})
        or request_token(request) is not None
        or visible_asset(db, asset.id, user.id, Operation.DOWNLOAD) is None
    ):
        raise HTTPException(status_code=404, detail="Preview file unavailable")

    # 2. Local preview image or video read directly from read-only library root
    if preview.source_relative_path:
        source, _ = preview_source(db, preview, asset)
        if source is None or visible_asset(db, source.id, user.id, Operation.DOWNLOAD) is None:
            raise HTTPException(status_code=404, detail="Preview file unavailable")
        lib = db.get(Library, asset.library_id)
        if lib:
            try:
                local_file = safe_resolve_under_root(lib.root_path, preview.source_relative_path)
                if local_file.is_file():
                    mt = mimetypes.guess_type(local_file.name)[0] or preview.mime_type or "application/octet-stream"
                    return FileResponse(local_file, media_type=mt, headers={"Cache-Control": "private, no-store"})
            except PathSecurityError:
                raise HTTPException(status_code=403, detail="Invalid preview source path")

    # Phase 1C: Automatic remote preview redirects are blocked pending Milestone M.
    raise HTTPException(status_code=404, detail="Preview file unavailable")


_STREAMABLE_MEDIA_TYPES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/mp4",
}


@router.get("/stream/{asset_id}")
def stream_media(
    asset_id: str,
    user: User = Depends(require_preview),
    db: Session = Depends(get_db),
):
    """Authorized read-only direct stream for browser-playable audio and video assets (supports HTTP Range)."""
    asset = visible_asset(db, asset_id, user.id, Operation.PREVIEW)
    if asset is None:
        raise HTTPException(status_code=404, detail="Media asset not found")
    lib = db.get(Library, asset.library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    try:
        local_file = library_reader(lib.id, lib.root_path).resolve_path(asset.relative_path)
        regular_file_revision(local_file)
    except (PathSecurityError, CatalogSchemaError):
        raise HTTPException(status_code=403, detail="Invalid media source path")
    except (BundleError, OSError):
        raise HTTPException(status_code=404, detail="Media file unavailable")
    media_type = _STREAMABLE_MEDIA_TYPES.get(local_file.suffix.lower())
    if media_type is None:
        raise HTTPException(status_code=415, detail="Asset format is not directly streamable")
    return FileResponse(
        local_file,
        media_type=media_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
