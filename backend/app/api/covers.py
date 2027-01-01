"""Admin controls for the artwork used on an asset's catalog card."""

import zipfile

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, update
from sqlalchemy.orm import Session

from app.api.deps import get_client_ip, require_admin, require_asset, require_operation, serialize_cover_state
from app.core.path_guard import PathSecurityError
from app.core.security import log_audit
from app.database import get_db
from app.models.asset import Asset, AssetPreview
from app.models.user import User
from app.services.catalog_access import Operation, intact_container_allowed, preview_allowed
from app.services.covers import (
    COVER_OVERRIDE_KEY, MAX_ARTWORK_BYTES, CoverImageError, artwork_from_zip, cache_cover_artwork, cover_cache_path,
)
from app.services.handlers import library_reader

router = APIRouter(prefix="/api/assets", tags=["asset covers"])


class CoverChoice(BaseModel):
    preview_id: str | None


def _authorized_asset(asset_id: str, request: Request, admin: User, db: Session) -> Asset:
    require_operation(request, Operation.PREVIEW)
    require_asset(db, asset_id, admin)
    return require_asset(db, asset_id, admin, Operation.PREVIEW)


def _cover_response(db: Session, asset: Asset, admin: User) -> dict:
    return serialize_cover_state(asset, [p for p in asset.previews if preview_allowed(db, p, asset, admin.id)])


def _write_choice(db: Session, asset: Asset, preview_id: str | None) -> None:
    target = f"$.{COVER_OVERRIDE_KEY}"
    value = (
        func.json_set(Asset.technical_metadata_json, target, preview_id)
        if preview_id else func.json_remove(Asset.technical_metadata_json, target)
    )
    db.execute(
        update(Asset).where(Asset.id == asset.id).values(technical_metadata_json=value),
        execution_options={"synchronize_session": False},
    )


def _audit_cover(db: Session, asset: Asset, admin: User, request: Request, action: str, preview_id: str | None) -> None:
    log_audit(db, action, "asset", asset.id, admin, {"preview_id": preview_id}, get_client_ip(request))
    db.expire(asset, ["technical_metadata_json", "previews"])


def _save_artwork(
    db: Session, asset: Asset, raw: bytes, admin: User, request: Request, *, from_zip: bool,
) -> dict:
    try:
        preview = cache_cover_artwork(
            asset, raw, origin="zip_artwork" if from_zip else "uploaded_cover",
            source_revision=asset.content_fingerprint if from_zip else "",
        )
    except CoverImageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        db.add(preview)
        if not from_zip:
            _write_choice(db, asset, preview.id)
        _audit_cover(db, asset, admin, request, "discover_cover" if from_zip else "upload_cover", preview.id)
    except Exception:
        db.rollback()
        cover_cache_path(preview.cached_filename).unlink(missing_ok=True)
        raise
    return _cover_response(db, asset, admin)


@router.put("/{asset_id}/cover")
def set_asset_cover(
    asset_id: str, choice: CoverChoice, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    asset = _authorized_asset(asset_id, request, admin, db)
    if choice.preview_id is not None:
        preview = db.get(AssetPreview, choice.preview_id)
        if (
            preview is None or preview.asset_id != asset.id or preview.media_type != "image"
            or not (preview.cached_filename or preview.source_relative_path) or not preview_allowed(db, preview, asset, admin.id)
        ):
            raise HTTPException(status_code=404, detail="Cover preview is unavailable for this asset")
    _write_choice(db, asset, choice.preview_id)
    _audit_cover(db, asset, admin, request, "set_cover", choice.preview_id)
    return _cover_response(db, asset, admin)


@router.post("/{asset_id}/cover", status_code=201)
def upload_asset_cover(
    asset_id: str, request: Request, file: UploadFile = File(...),
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    asset = _authorized_asset(asset_id, request, admin, db)
    raw = file.file.read(MAX_ARTWORK_BYTES + 1)
    if len(raw) > MAX_ARTWORK_BYTES:
        raise HTTPException(status_code=413, detail="Cover images must be 12 MB or smaller")
    return _save_artwork(db, asset, raw, admin, request, from_zip=False)


@router.post("/{asset_id}/cover/discover")
def discover_asset_cover(
    asset_id: str, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    asset = _authorized_asset(asset_id, request, admin, db)
    if asset.package_format != "zip" or not asset.relative_path.lower().endswith(".zip"):
        raise HTTPException(status_code=409, detail="Artwork discovery requires a standalone ZIP")
    if not intact_container_allowed(db, asset.id, Operation.PREVIEW):
        raise HTTPException(status_code=404, detail="ZIP artwork is unavailable for this asset")
    for preview in asset.previews:
        if (preview.origin == "zip_artwork" and preview_allowed(db, preview, asset, admin.id)
                and preview.cached_filename and cover_cache_path(preview.cached_filename).is_file()):
            return _cover_response(db, asset, admin)
    try:
        path = library_reader(asset.library_id, asset.library.root_path, policy=asset.library.discovery_config_json).resolve_path(asset.relative_path)
        raw = artwork_from_zip(path)
    except (OSError, PathSecurityError, zipfile.BadZipFile) as exc:
        raise HTTPException(status_code=409, detail="Could not read the source ZIP") from exc
    if raw is None:
        raise HTTPException(status_code=404, detail="No cover-sized artwork or screenshots found inside this ZIP")
    return _save_artwork(db, asset, raw, admin, request, from_zip=True)
