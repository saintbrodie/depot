"""Authorized thumbnail and local preview media serving by preview ID."""

from __future__ import annotations

import mimetypes

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import request_token, require_operation, require_preview
from app.api.downloads import deliver_asset
from app.config import get_settings
from app.core.path_guard import PathSecurityError, safe_resolve_under_root
from app.database import get_db
from app.models.asset import AssetPreview
from app.models.catalog import CatalogItem, CatalogOccurrence
from app.models.library import Library
from app.models.user import User
from app.services.catalog_access import (
    Operation, intact_container_allowed, library_access, occurrence_access, preview_allowed, preview_source, visible_asset,
)
from app.services.folder_delivery import BundleError, regular_file_revision
from app.services.handlers import library_reader
from app.services.media_inspectors import FONT_FORMATS, render_font_sample
from app.services.schema import CatalogSchemaError
from app.services.playback import is_playback_preview, playback_revision, stream_type

router = APIRouter(prefix="/api/media", tags=["media"])


class FontSampleRequest(BaseModel):
    text: str = Field(min_length=1, max_length=160)


@router.post("/font-samples/{asset_id}")
def font_sample(
    asset_id: str, body: FontSampleRequest, user: User = Depends(require_preview), db: Session = Depends(get_db),
):
    asset = visible_asset(db, asset_id, user.id, Operation.PREVIEW)
    if asset is None or asset.package_format not in FONT_FORMATS or asset.availability_status != "available":
        raise HTTPException(status_code=404, detail="Font sample unavailable")
    library = db.get(Library, asset.library_id)
    if library is None:
        raise HTTPException(status_code=404, detail="Font sample unavailable")
    try:
        path = library_reader(library.id, library.root_path, policy=library.discovery_config_json).resolve_path(asset.relative_path)
        before = regular_file_revision(path)
        content = render_font_sample(path, body.text)
        if regular_file_revision(path) != before:
            raise HTTPException(status_code=409, detail="The source changed while rendering the sample")
    except (OSError, BundleError, CatalogSchemaError, PathSecurityError):
        raise HTTPException(status_code=404, detail="Font sample unavailable")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return Response(content, media_type="image/webp", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/thumbnails/{preview_id}")
async def serve_preview(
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
        item = db.get(CatalogItem, preview.item_id)
        if item is None or db.scalar(
            select(Library.id).where(Library.id == item.library_id, library_access(Library.id, user.id, Operation.PREVIEW))
        ) is None:
            raise HTTPException(status_code=404, detail="Preview not found")
        if item.asset_id:
            asset = visible_asset(db, item.asset_id, user.id, Operation.PREVIEW)
            if asset is None:
                raise HTTPException(status_code=404, detail="Preview not found")
    else:
        raise HTTPException(status_code=404, detail="Preview not found")

    if not preview_allowed(db, preview, asset, user.id):
        raise HTTPException(status_code=404, detail="Preview not found")

    if is_playback_preview(preview) or preview.origin == "derivative_gif":
        source, occurrence_id = preview_source(db, preview, asset)
        if source is None or occurrence_id != preview.input_occurrence_id or source.availability_status != "available":
            raise HTTPException(status_code=404, detail="Playback preview unavailable")
        library = db.get(Library, source.library_id)
        try:
            path = library_reader(library.id, library.root_path, policy=library.discovery_config_json).resolve_path(source.relative_path)
            revision = regular_file_revision(path)
        except (PathSecurityError, CatalogSchemaError, BundleError, OSError):
            raise HTTPException(status_code=404, detail="Playback preview unavailable")
        if playback_revision(source.id, revision) != preview.source_revision:
            raise HTTPException(status_code=404, detail="Playback preview unavailable")
    elif preview.origin == "local" and (preview.source_relative_path or "").casefold().endswith(".gif"):
        try:
            path = library_reader(asset.library_id, asset.library.root_path,
                                  policy=asset.library.discovery_config_json).resolve_path(preview.source_relative_path)
            if preview.source_revision != f"local-file:{regular_file_revision(path)}":
                raise HTTPException(status_code=404, detail="Preview unavailable")
        except (PathSecurityError, CatalogSchemaError, BundleError, OSError, AttributeError):
            raise HTTPException(status_code=404, detail="Preview unavailable")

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

    # Raw legacy companion links require an exact cataloged input and both grants.
    source, occurrence_id = preview_source(db, preview, asset)
    if occurrence_id and not db.scalar(select(CatalogOccurrence.id).where(
        CatalogOccurrence.id == occurrence_id, occurrence_access(CatalogOccurrence, Operation.DOWNLOAD),
    )):
        raise HTTPException(status_code=404, detail="Preview file unavailable")
    if source is not None and source.relative_path == preview.source_relative_path:
        content_type = mimetypes.guess_type(source.relative_path)[0]
        if content_type in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
            require_operation(request, Operation.DOWNLOAD)
            return await deliver_asset(db, request, source.id, user, inline_type=content_type)
    raise HTTPException(status_code=404, detail="Preview file unavailable")


@router.get("/stream/{asset_id}")
async def stream_media(
    asset_id: str, request: Request,
    user: User = Depends(require_preview), db: Session = Depends(get_db),
):
    """Original media playback shares download authorization, validators and transfer auditing."""
    require_operation(request, Operation.DOWNLOAD)
    asset = visible_asset(db, asset_id, user.id, Operation.PREVIEW)
    if (asset is None or visible_asset(db, asset.id, user.id, Operation.DOWNLOAD) is None
            or not intact_container_allowed(db, asset.id, Operation.PREVIEW)):
        raise HTTPException(status_code=404, detail="Media unavailable")
    content_type = stream_type(asset.relative_path)
    if content_type is None:
        raise HTTPException(status_code=415, detail="Unsupported playback format")
    return await deliver_asset(db, request, asset.id, user, inline_type=content_type)
