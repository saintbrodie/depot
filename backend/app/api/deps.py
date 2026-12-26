"""FastAPI authentication, authorization, and serialization helpers."""

from __future__ import annotations

import json
import secrets
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.path_guard import resolve_display_path
from app.core.security import (
    SESSION_COOKIE_NAME,
    hash_password,
    resolve_api_token,
    resolve_session_token,
)
from app.database import get_db
from app.models.asset import Asset, AssetPreview
from app.models.job import AppSetting
from app.models.library import Library
from app.models.taxonomy import Favorite
from app.models.user import ApiToken, User
from app.services.catalog_access import (
    Operation, asset_access, check_download_eligibility, preview_allowed, token_operations, visible_asset,
)


def get_bool_setting(db: Session, key: str, default: bool) -> bool:
    row = db.get(AppSetting, key)
    if row is None:
        return default
    try:
        val = json.loads(row.value_json)
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.lower() in ("true", "1", "yes")
        return bool(val)
    except Exception:
        return default


def is_auth_required(db: Session) -> bool:
    return get_bool_setting(db, "auth_required", get_settings().auth_enabled)


def is_self_registration_allowed(db: Session) -> bool:
    return get_bool_setting(db, "allow_self_registration", False)


def get_no_login_role(db: Session) -> str:
    row = db.get(AppSetting, "no_login_role")
    if row is None:
        return "user"
    try:
        val = json.loads(row.value_json)
        return "admin" if val == "admin" else "user"
    except Exception:
        return "user"


def get_or_create_guest_user(db: Session) -> User:
    guest = db.scalar(
        select(User).where(User.username == "guest", User.auth_provider == "guest").limit(1)
    )
    if guest is None:
        guest = User(
            username="guest",
            email="guest@local.depot",
            display_name="Guest Visitor",
            password_hash=hash_password(secrets.token_urlsafe(32)),
            role="user",
            is_active=True,
            auth_provider="guest",
            must_change_password=False,
        )
        db.add(guest)
        db.commit()
        db.refresh(guest)
    return guest


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    # 1. Authorization: Bearer <api_token>
    authorization = request.headers.get("Authorization", "").split(maxsplit=1)
    if authorization and authorization[0].lower() == "bearer":
        raw_token = authorization[1].strip() if len(authorization) == 2 else ""
        resolved = resolve_api_token(db, raw_token)
        if resolved:
            request.state.api_token = resolved[1]
            return resolved[0]
        raise HTTPException(status_code=401, detail="Invalid API token")

    # 2. Session cookie
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return resolve_session_token(db, cookie_token)

    return None


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_optional_user),
) -> User:
    if user is not None:
        return user
    if not is_auth_required(db):
        if get_no_login_role(db) == "admin":
            fallback = db.scalar(select(User).where(User.role == "admin", User.is_active.is_(True)).limit(1))
            if fallback:
                return fallback
        return get_or_create_guest_user(db)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
    )


def request_token(request: Request) -> ApiToken | None:
    return getattr(request.state, "api_token", None)


def require_operation(request: Request, operation: Operation) -> None:
    if not token_allows(request, operation):
        raise HTTPException(status_code=403, detail="API token scope does not allow this operation")


def token_allows(request: Request, operation: Operation) -> bool:
    token = request_token(request)
    return token is None or operation in token_operations(token.scopes_json)


def require_search(request: Request, user: User = Depends(get_current_user)) -> User:
    require_operation(request, Operation.SEARCH)
    return user


def require_preview(request: Request, user: User = Depends(get_current_user)) -> User:
    require_operation(request, Operation.PREVIEW)
    return user


def require_download(request: Request, user: User = Depends(get_current_user)) -> User:
    require_operation(request, Operation.DOWNLOAD)
    return user


def require_export(request: Request, user: User = Depends(get_current_user)) -> User:
    if user.auth_provider == "guest":
        raise HTTPException(status_code=403, detail="Sign in to request exports")
    require_operation(request, Operation.EXPORT)
    return user


def require_non_guest(request: Request, user: User = Depends(get_current_user)) -> User:
    if user.auth_provider == "guest":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Sign in as an administrator or user account to make changes.",
        )
    if request_token(request) is not None:
        raise HTTPException(status_code=403, detail="A browser session is required for this operation")
    return user


def require_admin(request: Request, user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator privileges required",
        )
    require_operation(request, Operation.ADMIN)
    return user


def require_asset(db: Session, asset_id: str, user: User, operation: Operation = Operation.SEARCH) -> Asset:
    asset = visible_asset(db, asset_id, user.id, operation)
    if asset is None:
        raise HTTPException(status_code=404, detail="Asset not found")
    return asset


def get_client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def serialize_user(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "display_name": user.display_name,
        "role": user.role,
        "is_active": user.is_active,
        "auth_provider": user.auth_provider,
        "is_guest": user.auth_provider == "guest",
        "must_change_password": user.must_change_password,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }


def serialize_library(lib: Library) -> dict[str, Any]:
    return {
        "id": lib.id,
        "name": lib.name,
        "library_type": lib.library_type,
        "root_path": lib.root_path,
        "unc_path": lib.unc_path,
        "access_mode": lib.access_mode,
        "enabled": lib.enabled,
        "health_status": lib.health_status,
        "last_health_check_at": lib.last_health_check_at.isoformat() if lib.last_health_check_at else None,
        "last_error": lib.last_error,
        "scan_schedule_cron": lib.scan_schedule_cron,
        "scan_concurrency": lib.scan_concurrency,
        "discovery_config": json.loads(lib.discovery_config_json or "{}"),
        "last_scan_at": lib.last_scan_at.isoformat() if lib.last_scan_at else None,
        "asset_count": lib.asset_count,
        "total_size_bytes": lib.total_size_bytes,
        "created_at": lib.created_at.isoformat() if lib.created_at else None,
        "updated_at": lib.updated_at.isoformat() if lib.updated_at else None,
    }


def serialize_asset_summary(
    asset: Asset,
    *,
    favorite_ids: set[str] | None = None,
    show_previews: bool = True,
    show_path: bool = True,
    permitted_previews: list[AssetPreview] | None = None,
) -> dict[str, Any]:
    previews = asset.previews if permitted_previews is None else permitted_previews
    primary_img = next(
        (p for p in previews if p.media_type == "image" and p.is_primary),
        next((p for p in previews if p.media_type == "image"), None),
    )
    has_video = any(p.media_type == "video" for p in previews)
    cat = asset.category
    lib = asset.library
    return {
        "id": asset.id,
        "library_id": asset.library_id,
        "library_name": lib.name if lib else None,
        "library_health": lib.health_status if lib else "unknown",
        "title": asset.title,
        "slug": asset.slug,
        "original_name": asset.original_name,
        "publisher": asset.publisher,
        "category": (
            {"id": cat.id, "slug": cat.slug, "name": cat.name, "color": cat.color}
            if cat
            else None
        ),
        "subcategory": asset.subcategory,
        "package_format": asset.package_format,
        "total_size_bytes": asset.total_size_bytes,
        "ue_versions": json.loads(asset.ue_versions_json or "[]"),
        "version_count": len(asset.versions),
        "link_count": sum(link.status != "stale" for link in asset.links),
        "availability_status": asset.availability_status,
        "enrichment_status": asset.enrichment_status,
        "is_demo": asset.is_demo,
        "is_favorite": (asset.id in favorite_ids) if favorite_ids is not None else False,
        "primary_preview_url": f"/api/media/thumbnails/{primary_img.id}" if show_previews and primary_img else None,
        "has_video": show_previews and has_video,
        "tags": [{"id": at.tag.id, "name": at.tag.name, "slug": at.tag.slug, "color": at.tag.color} for at in asset.asset_tags if at.tag],
        "view_count": asset.view_count,
        "download_count": asset.download_count,
        "source_mtime": asset.source_mtime,
        "display_path": (resolve_display_path(lib, asset.relative_path) if lib else asset.relative_path) if show_path else None,
        "indexed_at": asset.indexed_at.isoformat() if asset.indexed_at else None,
    }


def _serialize_version_entry(
    db: Session,
    asset: Asset,
    v: Any,
    *,
    show_download: bool,
    show_path: bool,
) -> dict[str, Any]:
    eligible, blocked_reason, _ = check_download_eligibility(db, asset, v)
    allow_dl = show_download and eligible
    return {
        "id": v.id,
        "label": v.label,
        "ue_version": v.ue_version,
        "package_format": v.package_format,
        "relative_path": v.relative_path if show_path else None,
        "part_count": len(json.loads(v.part_paths_json or "[]")),
        "size_bytes": v.size_bytes,
        "is_primary": v.is_primary,
        "availability_status": v.availability_status,
        "requires_zip_build": v.package_format in ("extracted_folder", "uproject", "uplugin", "vaultcache"),
        "download_url": f"/api/downloads/assets/{asset.id}?version_id={v.id}" if allow_dl else None,
        "download_blocked_reason": blocked_reason if (show_download and not eligible) else None,
    }


def serialize_asset_detail(
    db: Session,
    asset: Asset,
    user: User,
    *,
    show_previews: bool = True,
    show_path: bool = True,
    show_download: bool = True,
) -> dict[str, Any]:
    fav = db.scalar(
        select(Favorite.id).where(Favorite.user_id == user.id, Favorite.asset_id == asset.id)
    )
    previews = [p for p in asset.previews if preview_allowed(db, p, asset, user.id)] if show_previews else []
    summary = serialize_asset_summary(
        asset, favorite_ids={asset.id} if fav else set(), show_previews=show_previews, show_path=show_path,
        permitted_previews=previews,
    )
    lib = asset.library

    # Visible notes based on role/ownership
    visible_notes = []
    for n in sorted(asset.notes, key=lambda x: x.created_at, reverse=True):
        if n.visibility == "team":
            allowed = True
        elif n.visibility == "admin":
            allowed = user.role == "admin"
        else:
            allowed = (n.user_id == user.id) or (user.role == "admin")
        if allowed:
            visible_notes.append(
                {
                    "id": n.id,
                    "content": n.content,
                    "visibility": n.visibility,
                    "author": n.user.display_name if n.user else "System",
                    "user_id": n.user_id,
                    "created_at": n.created_at.isoformat() if n.created_at else None,
                    "updated_at": n.updated_at.isoformat() if n.updated_at else None,
                }
            )

    # Visible collections
    collections = []
    for cl in asset.collection_links:
        col = cl.collection
        if col is None:
            continue
        if col.scope == "personal" and col.owner_id != user.id and user.role != "admin":
            continue
        collections.append(
            {
                "id": col.id,
                "name": col.name,
                "scope": col.scope,
                "project_code": col.project_code,
                "color": col.color,
            }
        )

    technical = json.loads(asset.technical_metadata_json or "{}")
    technical.pop("manual_override_baseline", None)
    summary.update(
        {
            "description": asset.description,
            "relative_path": asset.relative_path if show_path else None,
            "local_root_path": (resolve_display_path(lib, asset.relative_path, prefer_unc=False) if lib else asset.relative_path) if show_path else None,
            "file_count": asset.file_count,
            "technical_metadata": technical,
            "manual_override_fields": json.loads(asset.manual_override_fields_json or "[]"),
            "versions": [
                _serialize_version_entry(db, asset, v, show_download=show_download, show_path=show_path)
                for v in sorted(asset.versions, key=lambda x: (not x.is_primary, -(x.size_bytes or 0)))
            ],
            "links": [
                {
                    "id": l.id,
                    "url": l.url,
                    "normalized_url": l.normalized_url,
                    "marketplace": l.marketplace,
                    "source_file": l.source_file,
                    "title_hint": l.title_hint,
                    "status": l.status,
                    "http_status": l.http_status,
                    "last_error": l.last_error,
                    "last_checked_at": l.last_checked_at.isoformat() if l.last_checked_at else None,
                }
                for l in asset.links if l.status != "stale"
            ],
            "previews": [
                {
                    "id": p.id,
                    "media_type": p.media_type,
                    "origin": p.origin,
                    "mime_type": p.mime_type,
                    "url": f"/api/media/thumbnails/{p.id}",
                    "remote_url": p.remote_url if show_path else None,
                    "width": p.width,
                    "height": p.height,
                    "is_primary": p.is_primary,
                }
                for p in sorted(previews, key=lambda x: (not x.is_primary, x.media_type != "image", x.sort_order))
            ] if show_previews else [],
            "collections": collections,
            "notes": visible_notes,
            "manifest_entry_count": asset.manifest.entry_count if asset.manifest else None,
            "created_at": asset.created_at.isoformat() if asset.created_at else None,
            "updated_at": asset.updated_at.isoformat() if asset.updated_at else None,
        }
    )
    return summary


def serialize_visible_assets(
    db: Session, assets: list[Asset], user: User, request: Request, *, favorite_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    if not assets:
        return []
    ids = [asset.id for asset in assets]

    def permitted(operation: Operation) -> set[str]:
        if not token_allows(request, operation):
            return set()
        return set(db.scalars(select(Asset.id).where(Asset.id.in_(ids), asset_access(user.id, operation))))

    previews = permitted(Operation.PREVIEW)
    paths = permitted(Operation.DOWNLOAD) if request_token(request) is None else set()
    return [
        serialize_asset_summary(
            asset, favorite_ids=favorite_ids, show_previews=asset.id in previews, show_path=asset.id in paths,
            permitted_previews=[p for p in asset.previews if preview_allowed(db, p, asset, user.id)]
            if asset.id in previews else [],
        )
        for asset in assets
    ]


def serialize_sequence_cards(db: Session, ids: list[str], user: User, request: Request) -> list[dict]:
    from app.services.catalog import build_product_detail

    cards = []
    for item_id in ids:
        detail = build_product_detail(
            db, item_id, user, show_previews=token_allows(request, Operation.PREVIEW), show_download=False,
        )
        if detail is None:
            continue
        gallery = detail["gallery"]
        library = db.get(Library, detail["library_id"])
        cards.append({
            "id": item_id, "item_id": item_id, "library_id": detail["library_id"],
            "library_name": detail["library_name"], "library_health": library.health_status if library else "unknown",
            "title": detail["title"], "original_name": detail["title"],
            "package_format": detail["format"], "result_kind": "pack", "product_kind": "image_sequence",
            "virtual_item": True, "slug": "", "publisher": detail["original_publisher"],
            "category": None, "subcategory": None, "source_mtime": None, "indexed_at": None,
            "enrichment_status": "no_link",
            "total_size_bytes": sum(member["size_bytes"] or 0 for member in detail["contents"]["members"]),
            "is_favorite": detail["is_favorite"], "is_demo": False,
            "primary_preview_url": gallery[0]["url"] if gallery else None, "has_video": False,
            "tags": detail["tags"], "ue_versions": [], "version_count": 0, "link_count": 0,
            "download_count": 0, "view_count": 0, "availability_status": detail["availability_status"],
            "display_path": "",
        })
    return cards


def include_sequence_search_cards(
    db: Session, result: dict, physical_cards: list[dict], user: User, request: Request,
) -> list[dict]:
    sequence_ids = result.get("sequence_ids", [])
    if not sequence_ids:
        return physical_cards
    cards = {card["id"]: card for card in physical_cards}
    cards.update({card["id"]: card for card in serialize_sequence_cards(db, sequence_ids, user, request)})
    return [cards[item_id] for item_id in result["page_order"] if item_id in cards]
