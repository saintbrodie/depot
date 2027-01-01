"""Asset browsing, search, detail, manifest, manual editing, and bulk actions API."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Literal

from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, HttpUrl
from sqlalchemy import desc, or_, select
from sqlalchemy.orm import Session

from app.api.deps import (
    get_client_ip,
    include_virtual_search_cards,
    require_admin,
    require_asset,
    require_download,
    require_non_guest,
    require_preview,
    require_search,
    request_token,
    serialize_asset_detail,
    serialize_cover_state,
    serialize_visible_assets,
    token_allows,
)
from app.api.photos import photo_group_detail
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.core.security import log_audit
from app.database import get_db
from app.models.asset import Asset
from app.models.job import BackgroundJob
from app.models.catalog import AssetRoute, CatalogApplication, CatalogGroup, CatalogItem, CatalogOccurrence, CatalogRelationship, FolderDeliveryManifest
from app.models.library import Library
from app.models.taxonomy import AssetNote, AssetTag, Category, Collection, CollectionAsset, Favorite, Tag
from app.models.universal import BulkChangeBatch
from app.models.user import User
from app.services.agent_context import DEFAULT_LIMIT, DEFAULT_MAX_BYTES, MAX_LIMIT, MAX_MAX_BYTES, MIN_MAX_BYTES, build_agent_context
from app.services.archives import get_or_build_manifest
from app.services.catalog import (
    CREATIVE_GROUP_KINDS,
    LEGACY_SEQUENCE_FRAME_PREFIX,
    apply_group_decision,
    build_product_detail,
    get_current_decision,
    record_web_source,
    record_product_field,
    resolve_catalog_item,
    resolve_item_id_for_asset,
    undo_catalog_decision,
    visible_group_members,
)
from app.services.catalog_access import (
    Operation, asset_access, check_download_eligibility, intact_container_allowed,
    occurrence_access, preview_allowed, relationship_access, token_operations, visible_asset,
)
from app.services.descriptors import slugify
from app.services.folder_context import build_folder_browser
from app.services.folder_delivery import BundleError, resolve_folder_plan
from app.services.group_reviews import GroupReviewError, move_member, set_group_cover, undo_member_move
from app.services.jobs import enqueue_job
from app.services.photo_groups import photo_membership
from app.services.library_sets import member_scope
from app.services.search import CursorMismatchError, bump_catalog_generation, search_assets, search_components, sync_asset_fts, sync_item_fts
from app.services.track_lists import review_track_list

router = APIRouter(prefix="/api/assets", tags=["assets"])
search_router = APIRouter(prefix="/api/search", tags=["search"])
items_router = APIRouter(prefix="/api/items", tags=["items"])


class AgentContextRequest(BaseModel):
    query: str | None = Field(default=None, max_length=500)
    task: str | None = Field(default=None, max_length=500)
    library_set_id: str | None = None
    library_id: str | None = None
    category: str | None = None
    kind: str | None = Field(default=None, max_length=48)
    application: str | None = Field(default=None, max_length=96)
    package_format: str | None = None
    folder: str | None = Field(default=None, max_length=1024)
    tags: list[str] = Field(default_factory=list, max_length=20)
    availability: str | None = None
    mode: Literal["keyword", "semantic", "hybrid"] = "keyword"
    include_unreviewed: bool = False
    result_mode: Literal["combined", "packs", "files"] = "combined"
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    max_bytes: int = Field(default=DEFAULT_MAX_BYTES, ge=MIN_MAX_BYTES, le=MAX_MAX_BYTES)
    cursor: str | None = Field(default=None, max_length=512)


def _caller_operations(request: Request, user: User) -> frozenset[str]:
    tok = request_token(request)
    if tok is not None:
        return token_operations(tok.scopes_json)
    if user.auth_provider == "guest":
        return frozenset((Operation.SEARCH, Operation.PREVIEW, Operation.DOWNLOAD))
    ops = {Operation.SEARCH, Operation.PREVIEW, Operation.DOWNLOAD, Operation.EXPORT}
    if user.role == "admin":
        ops.add(Operation.ADMIN)
    return frozenset(ops)


@search_router.post("/context")
def search_context_endpoint(
    body: AgentContextRequest,
    request: Request,
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    try:
        return build_agent_context(
            db,
            user,
            allowed_ops=_caller_operations(request, user),
            query=body.query,
            task=body.task,
            library_id=body.library_id,
            library_set_id=body.library_set_id,
            category=body.category,
            kind=body.kind,
            application=body.application,
            package_format=body.package_format,
            folder=body.folder,
            tags=body.tags,
            availability=body.availability,
            mode=body.mode,
            include_unreviewed=body.include_unreviewed,
            result_mode=body.result_mode,
            limit=body.limit,
            max_bytes=body.max_bytes,
            cursor=body.cursor,
        )
    except CursorMismatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (PathSecurityError, ValueError) as exc:
        msg = str(exc)
        if msg.startswith("restart_required:"):
            raise HTTPException(status_code=409, detail=msg) from exc
        raise HTTPException(status_code=422, detail=msg) from exc


MetadataField = Literal["title", "description", "publisher", "category_slug", "subcategory", "ue_versions"]


class AssetUpdateRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    publisher: str | None = None
    category_slug: str | None = None
    subcategory: str | None = None
    ue_versions: list[str] | None = None
    clear_overrides: list[MetadataField] = Field(default_factory=list, max_length=6)


class AssetWebSourceRequest(BaseModel):
    url: HttpUrl
    summary: str = Field(default="", max_length=1200)
    use_as_description: bool = False


class BulkActionRequest(BaseModel):
    asset_ids: list[str] = Field(default_factory=list, max_length=500)
    photo_group_ids: list[str] = Field(default_factory=list, max_length=500)
    action: str = Field(
        pattern="^(add_tags|remove_tags|add_to_collection|set_category|set_publisher|reindex|enrich)$"
    )
    tag_names: list[str] = Field(default_factory=list)
    collection_id: str | None = None
    category_slug: str | None = None
    publisher: str | None = None


def _favorite_set(db: Session, user_id: str) -> set[str]:
    return set(db.scalars(select(Favorite.asset_id).where(Favorite.user_id == user_id)).all())


def _serialize_components(db: Session, rows, user: User, request: Request) -> list[dict]:
    if not rows:
        return []
    item_ids = [item.id for _, item, _, _ in rows]
    apps_by_item: dict[str, list[str]] = {}
    for item_id, app_name in db.execute(
        select(CatalogApplication.item_id, CatalogApplication.application).where(CatalogApplication.item_id.in_(item_ids))
    ).all():
        apps_by_item.setdefault(item_id, []).append(app_name)

    token_can_export = user.auth_provider != "guest" and token_allows(request, Operation.EXPORT)
    container_export_cache: dict[str, bool] = {}
    serialized: list[dict] = []
    for occurrence, item, container, library in rows:
        if container.id not in container_export_cache:
            container_export_cache[container.id] = (
                token_can_export
                and visible_asset(db, container.id, user.id, Operation.EXPORT) is not None
            )
        member_override_ok = (
            (occurrence.allowed_operations_json is None and occurrence.license_status == "unknown")
            or db.scalar(select(CatalogOccurrence.id).where(
                CatalogOccurrence.id == occurrence.id, occurrence_access(CatalogOccurrence, Operation.EXPORT),
            )) is not None
        )
        can_export = container_export_cache[container.id] and member_override_ok
        technical = json.loads(item.technical_json or "{}")
        serialized.append({
            "id": occurrence.id,
            "member_key": occurrence.member_key,
            "container_asset_id": container.id,
            "container_title": container.title,
            "container_relative_path": container.relative_path,
            "library_id": library.id,
            "library_name": library.name,
            "kind": item.kind,
            "format": item.format,
            "size_bytes": technical.get("size_bytes"),
            "applications": sorted(set(apps_by_item.get(item.id, ()))),
            "confidence": technical.get("confidence"),
            "evidence": technical.get("evidence"),
            "can_request_export": can_export,
            "export_url": f"/api/assets/{container.id}/exports" if can_export else None,
        })
    return serialized


@router.get("")
def list_assets(
    request: Request,
    q: str | None = Query(default=None),
    library_set_id: str | None = Query(default=None),
    library_id: str | None = Query(default=None),
    category: str | None = Query(default=None),
    subcategory: str | None = Query(default=None),
    tags: str | None = Query(default=None, description="Comma-separated tag slugs"),
    publisher: str | None = Query(default=None),
    ue_version: str | None = Query(default=None),
    package_format: str | None = Query(default=None),
    kind: str | None = Query(default=None, max_length=48),
    application: str | None = Query(default=None, max_length=96),
    folder: str | None = Query(default=None, max_length=1024),
    folder_recursive: bool = Query(default=True),
    min_size: int | None = Query(default=None),
    max_size: int | None = Query(default=None),
    collection_id: str | None = Query(default=None),
    availability: str | None = Query(default=None),
    has_preview: bool | None = Query(default=None),
    has_link: bool | None = Query(default=None),
    favorites_only: bool = Query(default=False),
    sort: str = Query(default="recent"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=36, ge=1, le=120),
    include_facets: bool = Query(default=True),
    facet_scope: Literal["results", "catalog"] | None = None,
    group_photos: bool = Query(default=False),
    include_components: bool = Query(default=False),
    mode: Literal["keyword", "semantic", "hybrid"] = Query(default="keyword"),
    include_unreviewed: bool = Query(default=False),
    result_mode: Literal["combined", "packs", "files"] = Query(default="combined"),
    cursor: str | None = Query(default=None, max_length=512),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    try:
        folder = normalize_relative_path(folder) if folder is not None else None
    except PathSecurityError as exc:
        raise HTTPException(status_code=422, detail="Folder filter must be source-relative") from exc
    tag_slugs = [t.strip() for t in tags.split(",") if t.strip()] if tags else None
    if collection_id:
        collection = db.get(Collection, collection_id)
        if collection is None or (
            collection.scope == "personal" and collection.owner_id != user.id and user.role != "admin"
        ):
            raise HTTPException(status_code=404, detail="Collection not found")
    try:
        result = search_assets(
            db,
            q=q,
            library_id=library_id,
            library_set_id=library_set_id,
            category_slug=category,
            subcategory=subcategory,
            tag_slugs=tag_slugs,
            publisher=publisher,
            ue_version=ue_version,
            package_format=package_format,
            kind=kind,
            application=application,
            folder=folder,
            folder_recursive=folder_recursive,
            min_size=min_size,
            max_size=max_size,
            collection_id=collection_id,
            availability=availability,
            has_preview=has_preview,
            has_link=has_link,
            favorites_user_id=user.id if favorites_only else None,
            sort="relevance" if (q and sort == "recent") else sort,
            page=page,
            page_size=page_size,
            include_facets=include_facets,
            catalog_facets=None if facet_scope is None else facet_scope == "catalog",
            viewer_id=user.id,
            previews_allowed=token_allows(request, Operation.PREVIEW),
            group_photos=group_photos,
            mode=mode,
            include_unreviewed=include_unreviewed,
            include_sequences=True,
            result_mode=result_mode,
            cursor=cursor,
        )
    except CursorMismatchError as exc:
        raise HTTPException(status_code=409, detail={"code": "restart_required", "message": str(exc)}) from exc
    favs = _favorite_set(db, user.id)
    items = serialize_visible_assets(db, result["items"], user, request, favorite_ids=favs)
    evidence_map = result.get("retrieval_evidence") or {}
    result_meta = result.get("result_meta") or {}
    for item in items:
        if item["id"] in evidence_map:
            item["retrieval_evidence"] = evidence_map[item["id"]]
        meta = result_meta.get(item["id"])
        if meta:
            item["item_id"] = meta["item_id"]
            item["result_kind"] = meta["result_kind"]
            item["product_kind"] = meta["product_kind"]
            item["parent_context"] = meta["parent_context"]
            item["matched_member_count"] = meta["matched_member_count"]
            item["matching_members"] = meta["matching_members"]
            item["matching_members_cursor"] = meta["matching_members_cursor"]
            item["association_status"] = meta["association_status"]
        else:
            item["item_id"] = item["id"]
            item["result_kind"] = "file"
            item["parent_context"] = None
            item["matched_member_count"] = 0
            item["matching_members"] = []
    for item in items:
        group_id = result.get("photo_group_ids", {}).get(item["id"])
        if group_id is None:
            continue
        group = photo_group_detail(db, group_id, user, request)
        selected = next((file for file in group["files"] if file["id"] == item["id"]), None)
        group["displayed_member_id"] = item["id"]
        group["matched_member_ids"] = result["photo_group_matches"][group_id]
        group["selected_download_id"] = selected["id"] if selected and selected["download_url"] else None
        item["photo_group"] = group
        if not item["primary_preview_url"]:
            item["primary_preview_url"] = next(
                (file["primary_preview_url"] for file in group["files"]
                 if file["role"] in {"original", "camera_jpeg"} and file["primary_preview_url"]),
                None,
            )
    payload = {
        "items": include_virtual_search_cards(db, result, items, user, request),
        "total": result["total"],
        "page": result["page"],
        "page_size": result["page_size"],
        "total_pages": result["total_pages"],
        "facets": result["facets"],
        "search_mode_actual": result.get("search_mode_actual", "keyword"),
        "fallback_reason": result.get("fallback_reason"),
        "result_mode": result.get("result_mode", result_mode),
        "requested_result_mode": result.get("requested_result_mode", result_mode),
        "intent_reason": result.get("intent_reason", "broad_browse"),
        "catalog_generation": result.get("catalog_generation", 1),
        "next_cursor": result.get("next_cursor"),
    }
    if include_components or (result_mode == "files" and q and q.strip()):
        container_filters = []
        if category:
            container_filters.append(Asset.category_id.in_(select(Category.id).where(Category.slug == category)))
        if subcategory:
            container_filters.append(Asset.subcategory == subcategory)
        if publisher:
            container_filters.append(Asset.publisher == publisher)
        if ue_version:
            container_filters.append(Asset.ue_versions_json.like(f'%"{ue_version}"%'))
        if availability:
            container_filters.append(Asset.availability_status == availability)
        if favorites_only or collection_id or tag_slugs or has_preview is True or has_link is True:
            # Archive members have no independent curation, preview or listing in this release.
            container_filters.append(False)
        comp_result = search_components(
            db, q=q, library_id=library_id, library_set_id=library_set_id, folder=folder, kind=kind,
            package_format=package_format, application=application,
            page=page, page_size=page_size, viewer_id=user.id,
            folder_recursive=folder_recursive, container_filters=tuple(container_filters),
            min_size=min_size, max_size=max_size,
            include_facets=include_facets and facet_scope != "catalog",
        )
        payload["components"] = _serialize_components(db, comp_result["rows"], user, request)
        payload["component_total"] = comp_result["total"]
        payload["component_total_pages"] = comp_result["total_pages"]
        if comp_result["facets"]:
            payload["component_facets"] = comp_result["facets"]
    return payload


@router.get("/folders")
def list_folders(
    request: Request,
    library_set_id: str | None = Query(default=None),
    library_id: str | None = Query(default=None),
    folder: str | None = Query(default=None, max_length=1024),
    include_tree: bool = Query(default=True),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    """Explorer/Bridge folder hierarchy, breadcrumbs, subfolder pack context, and 2x2 mosaic previews."""
    try:
        clean_folder = normalize_relative_path(folder) if folder is not None else None
    except PathSecurityError as exc:
        raise HTTPException(status_code=422, detail="Folder filter must be source-relative") from exc
    return build_folder_browser(
        db,
        viewer_id=user.id,
        library_id=library_id,
        library_set_id=library_set_id,
        folder=clean_folder,
        include_tree=include_tree,
        previews_allowed=token_allows(request, Operation.PREVIEW),
    )


@router.get("/components")
def list_components(
    request: Request,
    q: str | None = Query(default=None),
    library_set_id: str | None = Query(default=None),
    library_id: str | None = Query(default=None),
    folder: str | None = Query(default=None, max_length=1024),
    kind: str | None = Query(default=None, max_length=48),
    package_format: str | None = Query(default=None),
    application: str | None = Query(default=None, max_length=96),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=36, ge=1, le=120),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    try:
        folder = normalize_relative_path(folder) if folder is not None else None
    except PathSecurityError as exc:
        raise HTTPException(status_code=422, detail="Folder filter must be source-relative") from exc
    result = search_components(
        db, q=q, library_id=library_id, library_set_id=library_set_id, folder=folder, kind=kind,
        package_format=package_format, application=application,
        page=page, page_size=page_size, viewer_id=user.id,
    )
    return {
        "items": _serialize_components(db, result["rows"], user, request),
        "total": result["total"],
        "page": result["page"],
        "page_size": result["page_size"],
        "total_pages": result["total_pages"],
    }


@router.get("/shelves")
def get_shelves(request: Request, library_set_id: str | None = None, library_id: str | None = None,
                user: User = Depends(require_search), db: Session = Depends(get_db)):
    favs = _favorite_set(db, user.id)
    visible = select(Asset).where(asset_access(user.id))
    members = member_scope(db, library_set_id, user.id, library_id)
    if members is not None:
        visible = visible.where(Asset.library_id.in_(members))
    elif library_id:
        visible = visible.where(Asset.library_id == library_id)
    recent_added = db.scalars(visible.order_by(desc(Asset.indexed_at)).limit(8)).all()
    recent_viewed = db.scalars(
        visible.where(Asset.last_viewed_at.is_not(None)).order_by(desc(Asset.last_viewed_at)).limit(8)
    ).all()
    top_downloaded = db.scalars(
        visible.where(Asset.download_count > 0).order_by(desc(Asset.download_count)).limit(8)
    ).all()
    return {
        "recently_added": serialize_visible_assets(db, recent_added, user, request, favorite_ids=favs),
        "recently_viewed": serialize_visible_assets(db, recent_viewed, user, request, favorite_ids=favs),
        "frequently_downloaded": serialize_visible_assets(db, top_downloaded, user, request, favorite_ids=favs),
    }


@router.get("/{asset_id}")
def get_asset_detail(
    asset_id: str,
    request: Request,
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    asset = visible_asset(db, asset_id, user.id)
    if asset is None:
        route = db.get(AssetRoute, asset_id.lower())
        if route is None:
            raise HTTPException(status_code=404, detail="Asset not found")
        asset = require_asset(db, route.asset_id, user)

    asset.view_count = (asset.view_count or 0) + 1
    asset.last_viewed_at = datetime.now(timezone.utc)
    db.commit()

    detail = _visible_detail(db, asset, user, request)

    # Related assets (same category or subcategory)
    rel_stmt = select(Asset).where(Asset.id != asset.id, asset_access(user.id))
    if asset.category_id:
        rel_stmt = rel_stmt.where(Asset.category_id == asset.category_id)
    related = db.scalars(rel_stmt.order_by(desc(Asset.download_count), desc(Asset.indexed_at)).limit(6)).all()
    favs = _favorite_set(db, user.id)
    detail["related_assets"] = serialize_visible_assets(db, related, user, request, favorite_ids=favs)
    return detail


def _visible_detail(db: Session, asset: Asset, user: User, request: Request):
    def allowed(operation: Operation) -> bool:
        return token_allows(request, operation) and visible_asset(db, asset.id, user.id, operation) is not None

    from app.services.playback import stream_type

    download = allowed(Operation.DOWNLOAD)
    can_preview = allowed(Operation.PREVIEW)
    eligible, blocked_reason, _ = check_download_eligibility(db, asset)
    intact_download = download and eligible
    detail = serialize_asset_detail(
        db, asset, user, show_download=download, show_path=download and intact_container_allowed(db, asset.id, Operation.DOWNLOAD) and request_token(request) is None,
        show_previews=can_preview,
    )
    detail["download_url"] = f"/api/downloads/assets/{asset.id}" if intact_download else None
    detail["original_stream_url"] = (
        f"/api/media/stream/{asset.id}"
        if intact_download and can_preview and asset.availability_status == "available"
        and stream_type(asset.relative_path) and intact_container_allowed(db, asset.id, Operation.PREVIEW) else None
    )
    detail["download_blocked_reason"] = blocked_reason if (download and not eligible) else None
    if not intact_container_allowed(db, asset.id, Operation.SEARCH):
        detail["manifest_entry_count"] = None
        detail["file_count"] = None
    if asset.package_format == "zip" and asset.relative_path.lower().endswith(".zip"):
        detail["zip_member_selection"] = True
    if download and db.get(FolderDeliveryManifest, asset.id) is not None:
        try:
            resolve_folder_plan(db, asset.id, user.id)
        except BundleError:
            pass
        else:
            detail["component_bundle_url"] = f"/api/downloads/assets/{asset.id}/bundle"
    item = db.get(CatalogItem, asset.id)
    if item is not None:
        detail["catalog_kind"] = item.kind
        detail["handler_id"] = item.handler_id
        detail["capabilities"] = json.loads(item.capability_json)
        detail["applications"] = sorted(set(db.scalars(select(CatalogApplication.application).where(
            CatalogApplication.item_id == asset.id,
        ))))
    occurrence = db.get(CatalogOccurrence, asset.id)
    if occurrence is not None:
        detail["source_rights"] = {
            "owner": occurrence.owner, "license_status": occurrence.license_status,
            "license_reference": occurrence.license_reference,
        }
    if item is not None and item.handler_id == "photography":
        membership = photo_membership(user.id, ("original", "camera_jpeg", "sidecar", "finished_edit")).subquery()
        originals = photo_membership(user.id).subquery()
        related = db.execute(
            select(membership.c.group_id, membership.c.role)
            .where(membership.c.asset_id == asset.id, membership.c.group_id.in_(select(originals.c.group_id)))
            .order_by(membership.c.role, membership.c.group_id)
        ).first()
        if related:
            detail["photo_group"] = photo_group_detail(db, related.group_id, user, request)
            detail["photo_role"] = related.role
    rels = db.scalars(
        select(CatalogRelationship).where(
            CatalogRelationship.decision == "accepted",
            or_(
                CatalogRelationship.method == "automatic",
                CatalogRelationship.role.in_(("shared_texture", "proxy", "screenshot")),
            ),
            or_(CatalogRelationship.parent_id == asset.id, CatalogRelationship.occurrence_id == asset.id),
        ).order_by(CatalogRelationship.role, CatalogRelationship.id)
    ).all()
    visible_rels: list[dict] = []
    for rel in rels:
        if not relationship_access(db, rel.id, user.id, Operation.SEARCH):
            continue
        direction = "outgoing" if rel.parent_id == asset.id else "incoming"
        other_id = rel.occurrence_id if direction == "outgoing" else rel.parent_id
        other = visible_asset(db, other_id, user.id, Operation.SEARCH)
        if other is None:
            continue
        visible_rels.append({
            "id": rel.id,
            "direction": direction,
            "role": rel.role,
            "related_asset_id": other.id,
            "related_title": other.title,
            "related_format": other.package_format,
            "evidence": rel.evidence,
            "method": rel.method,
            "confidence": rel.confidence,
            "can_download": (
                token_allows(request, Operation.DOWNLOAD)
                and relationship_access(db, rel.id, user.id, Operation.DOWNLOAD)
            ),
        })
    detail["relationships"] = visible_rels
    return detail


@router.patch("/{asset_id}")
def update_asset(
    asset_id: str,
    body: AssetUpdateRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    asset = require_asset(db, asset_id, admin)
    _apply_asset_metadata(db, asset, body)
    db.commit()
    db.refresh(asset)
    log_audit(db, "asset_edit", "asset", asset.id, user=admin, ip_address=get_client_ip(request))
    return _visible_detail(db, asset, admin, request)


def _apply_asset_metadata(db: Session, asset: Asset, body: AssetUpdateRequest) -> None:
    overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
    tech = json.loads(asset.technical_metadata_json or "{}")
    baseline = tech.get("manual_override_baseline") or {}
    updates = body.model_dump(exclude={"clear_overrides"}, exclude_none=True)
    if set(body.clear_overrides).intersection(updates):
        raise HTTPException(status_code=422, detail="A field cannot be edited and reset in the same request")
    if body.category_slug is not None:
        cat = db.scalar(select(Category).where(Category.slug == body.category_slug))
        if cat is None:
            raise HTTPException(status_code=400, detail="Unknown category")
        updates["category_slug"] = cat.id
    for name in ("title", "publisher", "subcategory"):
        if name in updates:
            updates[name] = updates[name].strip() or ("" if name == "title" else None)
    if body.ue_versions is not None:
        updates["ue_versions"] = json.dumps(sorted(set(body.ue_versions)))

    for field in body.clear_overrides:
        key = "category_id" if field == "category_slug" else field
        attr = "ue_versions_json" if field == "ue_versions" else key
        if key not in overrides:
            continue
        if key not in baseline:
            raise HTTPException(status_code=409, detail=f"Scan the library to recover the catalog value for {field}")
        setattr(asset, attr, baseline.pop(key))
        overrides.remove(key)
    for field, value in updates.items():
        key = "category_id" if field == "category_slug" else field
        attr = "ue_versions_json" if field == "ue_versions" else key
        if key not in overrides:
            baseline[key] = getattr(asset, attr)
        setattr(asset, attr, value)
        overrides.add(key)
    if "title" in updates or "title" in body.clear_overrides:
        asset.slug = slugify(asset.title)

    if baseline:
        tech["manual_override_baseline"] = baseline
    else:
        tech.pop("manual_override_baseline", None)
    asset.technical_metadata_json = json.dumps(tech)
    asset.manual_override_fields_json = json.dumps(sorted(overrides))
    sync_asset_fts(db, asset.id)
    bump_catalog_generation(db)


class TrackListRequest(BaseModel):
    library_id: str = Field(min_length=1, max_length=36)
    folder: str = Field(default="", max_length=1024)
    text: str = Field(min_length=1, max_length=65536)


class ApplyTrackListRequest(TrackListRequest):
    revision: str = Field(min_length=64, max_length=64)
    selected_asset_ids: list[str] = Field(min_length=1, max_length=500)


def _review_track_rows(db: Session, admin: User, body: TrackListRequest) -> dict:
    try:
        folder = normalize_relative_path(body.folder) if body.folder else ""
        return review_track_list(db, admin.id, body.library_id, folder, body.text)
    except (ValueError, PathSecurityError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/track-list/preview")
def preview_track_titles(body: TrackListRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return _review_track_rows(db, admin, body)


@router.post("/track-list/apply")
def apply_track_titles(
    body: ApplyTrackListRequest, request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    review = _review_track_rows(db, admin, body)
    if body.revision != review["revision"]:
        raise HTTPException(status_code=409, detail="The track list or catalog changed. Review the matches again.")
    matches = {row["asset_id"]: row for row in review["matches"]}
    selected = set(body.selected_asset_ids)
    if not selected <= matches.keys():
        raise HTTPException(status_code=422, detail="Select only reviewed track matches.")
    snapshots = []
    for asset_id in sorted(selected):
        asset = visible_asset(db, asset_id, admin.id, Operation.SEARCH)
        row = matches[asset_id]
        if asset is None or asset.title != row["current_title"] or asset.content_fingerprint != row["source_revision"]:
            raise HTTPException(status_code=409, detail="The track catalog changed. Review the matches again.")
        title_override = "title" in json.loads(asset.manual_override_fields_json or "[]")
        snapshots.append({"id": asset.id, "before": asset.title, "after": row["title"], "was_overridden": title_override})
        _apply_asset_metadata(db, asset, AssetUpdateRequest(title=row["title"]))
    batch = BulkChangeBatch(
        id=str(uuid4()), user_id=admin.id, action="track_titles",
        summary_json=json.dumps({"count": len(snapshots)}),
        undo_snapshot_json=json.dumps({"action": "track_titles", "tracks": snapshots}),
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    db.add(batch)
    db.commit()
    log_audit(db, "track_title_import", "bulk_change", batch.id, user=admin,
              details={"count": len(snapshots)}, ip_address=get_client_ip(request))
    return {"batch_id": batch.id, "applied": len(snapshots)}


def _validate_public_reference(url: str) -> None:
    from app.services.source_evidence import public_reference

    try:
        public_reference(url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{asset_id}/web-sources", status_code=201)
def add_asset_web_source(
    asset_id: str,
    body: AssetWebSourceRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    asset = require_asset(db, asset_id, admin)
    item_id = resolve_item_id_for_asset(db, asset.id)
    if item_id is None:
        raise HTTPException(status_code=409, detail="Index this asset before adding a product source")
    url = str(body.url)
    _validate_public_reference(url)
    summary = body.summary.strip()
    if body.use_as_description and not summary:
        raise HTTPException(status_code=422, detail="Enter a summary to use as the asset description")
    source = record_web_source(db, item_id, url, summary)
    if body.use_as_description:
        _apply_asset_metadata(db, asset, AssetUpdateRequest(description=summary))
    log_audit(db, "confirm_web_source", "asset", asset.id, user=admin,
              details={"source_id": source.source_id, "description_applied": body.use_as_description},
              ip_address=get_client_ip(request))
    return {"source_id": source.source_id, "description_applied": body.use_as_description}


@router.get("/{asset_id}/similar")
def get_similar_assets(
    asset_id: str,
    modality: Literal["image", "text"] = Query(default="image"),
    limit: int = Query(default=12, ge=1, le=60),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    from app.services.retrieval import find_similar_assets

    require_asset(db, asset_id, user)
    return find_similar_assets(db, asset_id, user.id, modality=modality, limit=limit)


@router.get("/{asset_id}/manifest")
def get_asset_manifest(
    asset_id: str,
    refresh: bool = Query(default=False),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    asset = require_asset(db, asset_id, user)
    if not intact_container_allowed(db, asset_id, Operation.SEARCH):
        raise HTTPException(status_code=404, detail="Package manifest not available")
    library = db.get(Library, asset.library_id)
    if library is None:
        raise HTTPException(status_code=404, detail="Library not found")
    try:
        return get_or_build_manifest(db, asset, library, refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Unable to inspect package manifest: {exc}")


@router.post("/{asset_id}/reindex")
def reindex_asset(
    asset_id: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    require_asset(db, asset_id, admin)
    job = enqueue_job(db, "reindex_asset", asset_id=asset_id, created_by=admin.id)
    return {"job_id": job.id, "status": job.status}


class DerivativesRequest(BaseModel):
    include_video_proxy: bool | None = None


@router.post("/{asset_id}/derivatives", status_code=202)
def generate_asset_derivatives_endpoint(
    asset_id: str,
    body: DerivativesRequest = DerivativesRequest(),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    asset = require_asset(db, asset_id, admin)
    payload = {"include_video_proxy": body.include_video_proxy, "source_revision": asset.content_fingerprint}
    active = db.scalar(select(BackgroundJob).where(
        BackgroundJob.asset_id == asset.id, BackgroundJob.job_type == "generate_derivatives",
        BackgroundJob.status.in_(("queued", "running")), BackgroundJob.payload_json == json.dumps(payload),
    ).limit(1))
    if active:
        return {"job_id": active.id, "status": active.status}
    job = enqueue_job(
        db,
        "generate_derivatives",
        asset_id=asset_id,
        payload=payload,
        created_by=admin.id,
    )
    return {"job_id": job.id, "status": job.status}


@router.post("/{asset_id}/enrich")
def enrich_asset(
    asset_id: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    require_asset(db, asset_id, admin)
    item = db.get(CatalogItem, asset_id)
    if item is not None and item.handler_id in {"photography", "automatic"}:
        raise HTTPException(status_code=409, detail="This source is cataloged by local inspection")
    job = enqueue_job(db, "enrich_asset", asset_id=asset_id, created_by=admin.id)
    return {"job_id": job.id, "status": job.status}


@router.get("/{asset_id}/previews")
def get_asset_previews(
    asset_id: str,
    user: User = Depends(require_preview),
    db: Session = Depends(get_db),
):
    asset = require_asset(db, asset_id, user, Operation.PREVIEW)
    state = serialize_cover_state(asset, [p for p in asset.previews if preview_allowed(db, p, asset, user.id)])
    return {
        "asset_id": asset.id,
        "previews": [
            {
                key: preview[key] for key in ("id", "media_type", "url", "is_primary")
            }
            for preview in state["previews"]
        ],
    }


@router.get("/{asset_id}/download-info")
def get_asset_download_info(
    asset_id: str,
    version_id: str | None = Query(default=None),
    user: User = Depends(require_download),
    db: Session = Depends(get_db),
):
    asset = require_asset(db, asset_id, user, Operation.DOWNLOAD)
    selected_version = None
    if version_id:
        selected_version = next((v for v in asset.versions if v.id == version_id), None)
        if selected_version is None:
            raise HTTPException(status_code=404, detail="Asset version not found")
        url = f"/api/downloads/assets/{asset.id}?version_id={version_id}"
    else:
        url = f"/api/downloads/assets/{asset.id}"
    eligible, blocked_reason, blocked_status = check_download_eligibility(db, asset, selected_version)
    if not eligible:
        raise HTTPException(status_code=blocked_status, detail=blocked_reason or "Download unavailable")
    return {
        "asset_id": asset.id,
        "download_url": url,
        "auth_header_required": "Authorization: Bearer <token>",
        "read_only": True,
    }


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_bulk_targets(db: Session, body: BulkActionRequest, user: User) -> tuple[list[str], list[str]]:
    if body.action in ("set_publisher", "reindex", "enrich") and user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required for this bulk action")
    asset_ids = list(
        db.scalars(select(Asset.id).where(Asset.id.in_(body.asset_ids), asset_access(user.id)))
    ) if body.asset_ids else []
    group_ids: list[str] = []
    if body.photo_group_ids:
        if body.action not in ("add_tags", "remove_tags", "add_to_collection"):
            raise HTTPException(status_code=422, detail="This action requires specific files.")
        membership = photo_membership(user.id).subquery()
        group_ids = list(
            db.scalars(
                select(membership.c.group_id).where(membership.c.group_id.in_(body.photo_group_ids)).distinct()
            )
        )
    return asset_ids, group_ids


def _validate_bulk_params(db: Session, body: BulkActionRequest, user: User) -> tuple[Category | None, Collection | None]:
    cat: Category | None = None
    col: Collection | None = None
    if body.action == "add_to_collection":
        if not body.collection_id:
            raise HTTPException(status_code=400, detail="collection_id is required")
        col = db.get(Collection, body.collection_id)
        if col is None:
            raise HTTPException(status_code=404, detail="Collection not found")
        if col.scope == "personal" and col.owner_id != user.id and user.role != "admin":
            raise HTTPException(status_code=403, detail="Cannot modify another user's personal collection")
    elif body.action == "set_category":
        cat = db.scalar(select(Category).where(Category.slug == body.category_slug))
        if cat is None:
            raise HTTPException(status_code=400, detail="Unknown category")
    return cat, col


@router.post("/bulk/preview")
def bulk_action_preview(
    body: BulkActionRequest,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    asset_ids, group_ids = _resolve_bulk_targets(db, body, user)
    cat, col = _validate_bulk_params(db, body, user)
    changes: list[dict] = []
    warnings: list[str] = []
    affected_count = 0
    reversible = body.action in ("add_tags", "remove_tags", "add_to_collection", "set_category", "set_publisher")

    assets = list(db.scalars(select(Asset).where(Asset.id.in_(asset_ids)))) if asset_ids else []
    if body.action in ("add_tags", "remove_tags"):
        clean_tags = [t.strip() for t in body.tag_names if t and t.strip()]
        if not clean_tags:
            warnings.append("No tag names provided.")
        slugs = [slugify(t) for t in clean_tags]
        for asset in assets:
            existing_slugs = {at.tag.slug for at in asset.asset_tags if at.tag}
            delta = [t for t, s in zip(clean_tags, slugs) if (s not in existing_slugs if body.action == "add_tags" else s in existing_slugs)]
            if delta:
                affected_count += 1
            changes.append({
                "asset_id": asset.id,
                "title": asset.title,
                "before": sorted(existing_slugs),
                "after": sorted(existing_slugs | set(slugs)) if body.action == "add_tags" else sorted(existing_slugs - set(slugs)),
            })
        affected_count += len(group_ids)
    elif body.action == "add_to_collection" and col is not None:
        for asset in assets:
            exists = db.scalar(
                select(CollectionAsset.id).where(CollectionAsset.collection_id == col.id, CollectionAsset.asset_id == asset.id)
            )
            if exists is None:
                affected_count += 1
            changes.append({
                "asset_id": asset.id,
                "title": asset.title,
                "before": "in collection" if exists else "not in collection",
                "after": col.name,
            })
        affected_count += len(group_ids)
    elif body.action == "set_category" and cat is not None:
        for asset in assets:
            before_slug = asset.category.slug if asset.category else "uncategorized"
            if asset.category_id != cat.id:
                affected_count += 1
            changes.append({
                "asset_id": asset.id,
                "title": asset.title,
                "before": before_slug,
                "after": cat.slug,
            })
    elif body.action == "set_publisher":
        pub_val = (body.publisher or "").strip() or None
        for asset in assets:
            if asset.publisher != pub_val:
                affected_count += 1
            changes.append({
                "asset_id": asset.id,
                "title": asset.title,
                "before": asset.publisher or "(none)",
                "after": pub_val or "(none)",
            })
    else:
        for asset in assets:
            changes.append({"asset_id": asset.id, "title": asset.title, "before": "indexed", "after": f"queue {body.action}"})
        affected_count = len(assets)

    if len(body.asset_ids) > len(asset_ids):
        warnings.append(f"{len(body.asset_ids) - len(asset_ids)} selected asset(s) are hidden or unavailable and will be skipped.")

    return {
        "action": body.action,
        "target_count": len(asset_ids) + len(group_ids),
        "affected_count": affected_count,
        "reversible": reversible,
        "changes": changes[:100],
        "warnings": warnings,
    }


@router.post("/bulk")
def bulk_action(
    body: BulkActionRequest,
    request: Request,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    affected = 0
    jobs_queued = 0

    asset_ids, group_ids = _resolve_bulk_targets(db, body, user)
    if not asset_ids and not group_ids:
        return {"status": "ok", "affected": 0, "jobs_queued": 0, "batch_id": None, "reversible": False}

    cat, col = _validate_bulk_params(db, body, user)
    undo_snapshot: dict = {"action": body.action}

    if body.action in ("add_tags", "remove_tags"):
        added_asset_tags: list[list[str]] = []
        removed_asset_tags: list[list[str]] = []
        added_photo_tags: list[list[str]] = []
        removed_photo_tags: list[list[str]] = []
        for tname in body.tag_names:
            tname_clean = tname.strip()
            if not tname_clean:
                continue
            tslug = slugify(tname_clean)
            tag = db.scalar(select(Tag).where(Tag.slug == tslug))
            if body.action == "add_tags" and tag is None:
                tag = Tag(name=tname_clean, slug=tslug)
                db.add(tag)
                db.flush()
            if tag is None:
                continue
            for aid in asset_ids:
                item_id = resolve_item_id_for_asset(db, aid) or aid
                existing = db.scalar(
                    select(AssetTag).where(AssetTag.item_id == item_id, AssetTag.tag_id == tag.id)
                )
                if body.action == "add_tags" and existing is None:
                    db.add(AssetTag(item_id=item_id, asset_id=aid, tag_id=tag.id, added_by=user.id))
                    added_asset_tags.append([aid, tag.id])
                    affected += 1
                elif body.action == "remove_tags" and existing is not None:
                    db.delete(existing)
                    removed_asset_tags.append([aid, tag.id])
                    affected += 1
            for group_id in group_ids:
                shared = db.scalar(select(AssetTag).where(AssetTag.item_id == group_id, AssetTag.tag_id == tag.id))
                if body.action == "add_tags" and shared is None:
                    db.add(AssetTag(item_id=group_id, asset_id=None, tag_id=tag.id, added_by=user.id, provenance="photo_group"))
                    added_photo_tags.append([group_id, tag.id])
                    affected += 1
                elif body.action == "remove_tags" and shared is not None:
                    db.delete(shared)
                    removed_photo_tags.append([group_id, tag.id])
                    affected += 1
        db.flush()
        for aid in asset_ids:
            sync_asset_fts(db, aid)
        undo_snapshot.update({
            "added_asset_tags": added_asset_tags,
            "removed_asset_tags": removed_asset_tags,
            "added_photo_tags": added_photo_tags,
            "removed_photo_tags": removed_photo_tags,
        })

    elif body.action == "add_to_collection" and col is not None:
        added_col_assets: list[list[str]] = []
        added_col_photos: list[list[str]] = []
        for aid in asset_ids:
            item_id = resolve_item_id_for_asset(db, aid) or aid
            exists = db.scalar(
                select(CollectionAsset).where(
                    CollectionAsset.collection_id == col.id, CollectionAsset.item_id == item_id
                )
            )
            if exists is None:
                db.add(CollectionAsset(collection_id=col.id, item_id=item_id, asset_id=aid, added_by=user.id))
                added_col_assets.append([col.id, aid])
                affected += 1
        for group_id in group_ids:
            exists = db.scalar(
                select(CollectionAsset).where(
                    CollectionAsset.collection_id == col.id, CollectionAsset.item_id == group_id
                )
            )
            if exists is None:
                db.add(CollectionAsset(
                    collection_id=col.id, item_id=group_id, asset_id=None, added_by=user.id, provenance="photo_group",
                ))
                added_col_photos.append([group_id, col.id])
                affected += 1
        undo_snapshot.update({
            "added_collection_assets": added_col_assets,
            "added_collection_photos": added_col_photos,
        })

    elif body.action == "set_category" and cat is not None:
        prior_assets: list[dict] = []
        for aid in asset_ids:
            asset = db.get(Asset, aid)
            if asset is None:
                continue
            prior_assets.append({
                "asset_id": aid,
                "category_id": asset.category_id,
                "manual_override_fields_json": asset.manual_override_fields_json or "[]",
            })
            asset.category_id = cat.id
            overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
            overrides.add("category_id")
            asset.manual_override_fields_json = json.dumps(sorted(overrides))
            sync_asset_fts(db, aid)
            affected += 1
        undo_snapshot["prior_assets"] = prior_assets

    elif body.action == "set_publisher":
        pub_val = (body.publisher or "").strip() or None
        prior_assets = []
        for aid in asset_ids:
            asset = db.get(Asset, aid)
            if asset is None:
                continue
            prior_assets.append({
                "asset_id": aid,
                "publisher": asset.publisher,
                "manual_override_fields_json": asset.manual_override_fields_json or "[]",
            })
            asset.publisher = pub_val
            overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
            overrides.add("publisher")
            asset.manual_override_fields_json = json.dumps(sorted(overrides))
            sync_asset_fts(db, aid)
            affected += 1
        undo_snapshot["prior_assets"] = prior_assets

    elif body.action == "reindex":
        for aid in asset_ids:
            enqueue_job(db, "reindex_asset", asset_id=aid, created_by=user.id)
            jobs_queued += 1
        return {"status": "ok", "affected": affected, "jobs_queued": jobs_queued, "batch_id": None, "reversible": False}

    elif body.action == "enrich":
        for aid in asset_ids:
            enqueue_job(db, "enrich_asset", asset_id=aid, created_by=user.id)
            jobs_queued += 1
        return {"status": "ok", "affected": affected, "jobs_queued": jobs_queued, "batch_id": None, "reversible": False}

    batch = BulkChangeBatch(
        id=str(uuid4()),
        user_id=user.id,
        action=body.action,
        summary_json=json.dumps({
            "affected": affected,
            "target_assets": len(asset_ids),
            "target_photo_groups": len(group_ids),
            "category_slug": body.category_slug,
            "tag_names": body.tag_names,
            "collection_id": body.collection_id,
            "publisher": body.publisher,
        }),
        undo_snapshot_json=json.dumps(undo_snapshot),
        created_at=_iso_now(),
    )
    db.add(batch)
    if affected and body.action in ("set_category", "set_publisher", "add_tags", "remove_tags"):
        bump_catalog_generation(db)
    db.commit()
    log_audit(
        db,
        "bulk_action",
        "bulk_batch",
        batch.id,
        user=user,
        details={"action": body.action, "affected": affected, "asset_count": len(asset_ids)},
        ip_address=get_client_ip(request),
    )
    return {"status": "ok", "affected": affected, "jobs_queued": jobs_queued, "batch_id": batch.id, "reversible": True}


@router.post("/bulk/{batch_id}/undo")
def undo_bulk_action(
    batch_id: str,
    request: Request,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    batch = db.get(BulkChangeBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Bulk change batch not found")
    if batch.user_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Only the batch owner or an administrator can undo this change")
    if batch.reverted_at is not None:
        raise HTTPException(status_code=409, detail="Bulk change batch has already been reverted")

    snapshot = json.loads(batch.undo_snapshot_json or "{}")
    action = snapshot.get("action") or batch.action
    restored = 0
    touched_assets: set[str] = set()

    def _can_edit(aid: str) -> bool:
        return visible_asset(db, aid, user.id, Operation.SEARCH) is not None

    if action == "track_titles":
        if user.role != "admin":
            raise HTTPException(status_code=403, detail="Administrator access is required.")
        tracks = []
        for row in snapshot.get("tracks", []):
            asset = visible_asset(db, row["id"], user.id, Operation.SEARCH)
            if asset is None or asset.title != row["after"]:
                raise HTTPException(status_code=409, detail="A track title or its permissions changed after the import.")
            tracks.append((asset, row))
        for asset, row in tracks:
            change = (AssetUpdateRequest(title=row["before"]) if row["was_overridden"]
                      else AssetUpdateRequest(clear_overrides=["title"]))
            _apply_asset_metadata(db, asset, change)
            restored += 1
    elif action in ("add_tags", "remove_tags"):
        for aid, tag_id in snapshot.get("added_asset_tags", []):
            if not _can_edit(aid):
                continue
            item_id = resolve_item_id_for_asset(db, aid) or aid
            row = db.scalar(select(AssetTag).where(AssetTag.item_id == item_id, AssetTag.tag_id == tag_id))
            if row is not None:
                db.delete(row)
                touched_assets.add(aid)
                restored += 1
        for aid, tag_id in snapshot.get("removed_asset_tags", []):
            if not _can_edit(aid) or db.get(Tag, tag_id) is None:
                continue
            item_id = resolve_item_id_for_asset(db, aid) or aid
            row = db.scalar(select(AssetTag).where(AssetTag.item_id == item_id, AssetTag.tag_id == tag_id))
            if row is None:
                db.add(AssetTag(item_id=item_id, asset_id=aid, tag_id=tag_id, added_by=user.id))
                touched_assets.add(aid)
                restored += 1
        for gid, tag_id in snapshot.get("added_photo_tags", []):
            row = db.scalar(select(AssetTag).where(AssetTag.item_id == gid, AssetTag.tag_id == tag_id))
            if row is not None:
                db.delete(row)
                restored += 1
        for gid, tag_id in snapshot.get("removed_photo_tags", []):
            if db.get(Tag, tag_id) is not None and db.scalar(
                select(AssetTag).where(AssetTag.item_id == gid, AssetTag.tag_id == tag_id)
            ) is None:
                db.add(AssetTag(item_id=gid, asset_id=None, tag_id=tag_id, added_by=user.id, provenance="photo_group"))
                restored += 1

    elif action == "add_to_collection":
        for col_id, aid in snapshot.get("added_collection_assets", []):
            if not _can_edit(aid):
                continue
            item_id = resolve_item_id_for_asset(db, aid) or aid
            row = db.scalar(
                select(CollectionAsset).where(CollectionAsset.collection_id == col_id, CollectionAsset.item_id == item_id)
            )
            if row is not None:
                db.delete(row)
                restored += 1
        for gid, col_id in snapshot.get("added_collection_photos", []):
            row = db.scalar(
                select(CollectionAsset).where(CollectionAsset.collection_id == col_id, CollectionAsset.item_id == gid)
            )
            if row is not None:
                db.delete(row)
                restored += 1

    elif action == "set_category":
        for entry in snapshot.get("prior_assets", []):
            aid = entry["asset_id"]
            if not _can_edit(aid):
                continue
            asset = db.get(Asset, aid)
            if asset is None:
                continue
            asset.category_id = entry.get("category_id")
            asset.manual_override_fields_json = entry.get("manual_override_fields_json", "[]")
            touched_assets.add(aid)
            restored += 1

    elif action == "set_publisher":
        for entry in snapshot.get("prior_assets", []):
            aid = entry["asset_id"]
            if not _can_edit(aid):
                continue
            asset = db.get(Asset, aid)
            if asset is None:
                continue
            asset.publisher = entry.get("publisher")
            asset.manual_override_fields_json = entry.get("manual_override_fields_json", "[]")
            touched_assets.add(aid)
            restored += 1

    db.flush()
    for aid in touched_assets:
        sync_asset_fts(db, aid)
    batch.reverted_at = _iso_now()
    batch.reverted_by = user.id
    if restored and batch.action in ("set_category", "set_publisher", "add_tags", "remove_tags"):
        bump_catalog_generation(db)
    db.commit()
    log_audit(
        db,
        "bulk_action_undo",
        "bulk_batch",
        batch.id,
        user=user,
        details={"action": action, "restored": restored},
        ip_address=get_client_ip(request),
    )
    return {"status": "reverted", "batch_id": batch.id, "restored": restored}


# ---- Phase 2B: Unified Item-Level Endpoints (Physical, Virtual Products, Groups) ----


class ItemTagRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    color: str = "#64748b"


class ItemNoteRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    visibility: Literal["private", "team", "admin"] = "team"


class GroupDecisionRequest(BaseModel):
    action: Literal["keep_together", "show_separately", "ignore"]
    reason: str = Field(default="", max_length=500)
    expected_revision: str | None = Field(default=None, max_length=128)


class GroupCoverRequest(BaseModel):
    occurrence_id: str | None = Field(default=None, max_length=36)


class GroupMoveRequest(BaseModel):
    occurrence_id: str = Field(min_length=1, max_length=36)
    target_item_id: str = Field(min_length=1, max_length=36)


def _require_visible_item(db: Session, item_id: str, user: User):
    item, asset, occ = resolve_catalog_item(db, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")
    if asset is not None:
        if visible_asset(db, asset.id, user.id, Operation.SEARCH) is None:
            raise HTTPException(status_code=404, detail="Item not found")
    else:
        from app.services.catalog_access import library_access

        if db.scalar(select(Library.id).where(Library.id == item.library_id, library_access(Library.id, user.id))) is None:
            raise HTTPException(status_code=404, detail="Item not found")
        group = db.get(CatalogGroup, item.id)
        if group and group.group_kind in CREATIVE_GROUP_KINDS and not visible_group_members(
            db, item.id, user.id, include_inactive=True,
        ):
            raise HTTPException(status_code=404, detail="Item not found")
        if occ is not None and occ.member_key.startswith(LEGACY_SEQUENCE_FRAME_PREFIX):
            if (
                visible_asset(db, occ.container_asset_id, user.id, Operation.SEARCH) is None
                or db.scalar(select(CatalogOccurrence.id).where(
                    CatalogOccurrence.id == occ.id, occurrence_access(CatalogOccurrence, Operation.SEARCH),
                )) is None
            ):
                raise HTTPException(status_code=404, detail="Item not found")
    return item, asset, occ


@items_router.get("/{item_id}")
def get_item_detail(
    item_id: str,
    request: Request,
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    _require_visible_item(db, item_id, user)
    detail = build_product_detail(
        db,
        item_id,
        user,
        show_previews=token_allows(request, Operation.PREVIEW),
        show_download=token_allows(request, Operation.DOWNLOAD),
        show_path=token_allows(request, Operation.DOWNLOAD) and request_token(request) is None,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="Item not found")
    return detail


class ProductMetadataRequest(BaseModel):
    description: str = Field(max_length=12000)


@items_router.patch("/{item_id}/metadata")
def edit_item_description(
    item_id: str, body: ProductMetadataRequest, request: Request, admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item, asset, _ = _require_visible_item(db, item_id, admin)
    if asset:
        _apply_asset_metadata(db, asset, AssetUpdateRequest(description=body.description))
    else:
        record_product_field(db, item.id, source_id="manual:description", field_name="description",
                             value=body.description, provenance="manual", evidence="Edited in product detail")
        db.flush()
        sync_item_fts(db, item.id)
        bump_catalog_generation(db)
    db.commit()
    log_audit(db, "edit_description", "catalog_item", item.id, user=admin, details={"field": "description"},
              ip_address=get_client_ip(request))
    return {"item_id": item.id, "description": body.description}


@items_router.post("/{item_id}/favorite")
def toggle_item_favorite(
    item_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    item, asset, _ = _require_visible_item(db, item_id, user)
    existing = db.scalar(
        select(Favorite).where(Favorite.user_id == user.id, Favorite.item_id == item.id)
    )
    if existing is not None:
        db.delete(existing)
        db.commit()
        return {"item_id": item.id, "is_favorite": False}
    db.add(Favorite(
        user_id=user.id,
        item_id=item.id,
        asset_id=asset.id if asset else None,
        provenance="item" if asset is None else "legacy",
    ))
    db.commit()
    return {"item_id": item.id, "is_favorite": True}


@items_router.post("/{item_id}/tags")
def add_item_tag(
    item_id: str,
    body: ItemTagRequest,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    item, asset, _ = _require_visible_item(db, item_id, user)
    slug = slugify(body.name)
    if not slug:
        raise HTTPException(status_code=422, detail="Tag name is empty")
    tag = db.scalar(select(Tag).where(Tag.slug == slug))
    if tag is None:
        tag = Tag(name=body.name.strip(), slug=slug, color=body.color)
        db.add(tag)
        db.flush()
    existing = db.scalar(select(AssetTag).where(AssetTag.item_id == item.id, AssetTag.tag_id == tag.id))
    if existing is None:
        db.add(AssetTag(
            item_id=item.id,
            asset_id=asset.id if asset else None,
            tag_id=tag.id,
            added_by=user.id,
            provenance="item" if asset is None else "legacy",
        ))
        db.flush()
        sync_item_fts(db, item.id)
        bump_catalog_generation(db)
        db.commit()
    return {"id": tag.id, "name": tag.name, "slug": tag.slug, "color": tag.color}


@items_router.delete("/{item_id}/tags/{tag_id}")
def remove_item_tag(
    item_id: str,
    tag_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    item, _, _ = _require_visible_item(db, item_id, user)
    existing = db.scalar(select(AssetTag).where(AssetTag.item_id == item.id, AssetTag.tag_id == tag_id))
    if existing is not None:
        db.delete(existing)
        db.flush()
        sync_item_fts(db, item.id)
        bump_catalog_generation(db)
        db.commit()
    return {"status": "removed"}


@items_router.post("/{item_id}/notes", status_code=201)
def create_item_note(
    item_id: str,
    body: ItemNoteRequest,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    item, asset, _ = _require_visible_item(db, item_id, user)
    if body.visibility == "admin" and user.role != "admin":
        raise HTTPException(status_code=403, detail="Only administrators can create admin-only notes")
    note = AssetNote(
        item_id=item.id,
        asset_id=asset.id if asset else None,
        user_id=user.id,
        content=body.content.strip(),
        visibility=body.visibility,
    )
    db.add(note)
    if body.visibility == "team":
        db.flush()
        sync_item_fts(db, item.id)
        bump_catalog_generation(db)
    db.commit()
    db.refresh(note)
    return {
        "id": note.id,
        "item_id": item.id,
        "content": note.content,
        "visibility": note.visibility,
        "author": user.display_name,
        "user_id": user.id,
        "created_at": note.created_at.isoformat() if note.created_at else None,
    }


@items_router.post("/{item_id}/decisions")
def record_item_group_decision(
    item_id: str,
    body: GroupDecisionRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item, _, _ = _require_visible_item(db, item_id, admin)
    group = db.get(CatalogGroup, item.id)
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    if body.expected_revision is not None and body.expected_revision != group.group_revision:
        raise HTTPException(status_code=409, detail="Group changed. Reload before reviewing it again.")
    decision = apply_group_decision(
        db,
        item.id,
        action=body.action,
        actor_id=admin.id,
        reason=body.reason,
        evidence_revision=group.group_revision,
    )
    db.commit()
    log_audit(
        db,
        "catalog_group_decision",
        "catalog_item",
        item.id,
        user=admin,
        details={"decision_id": decision.id, "action": decision.action},
        ip_address=get_client_ip(request),
    )
    return {"decision_id": decision.id, "item_id": item.id, "action": decision.action}


@items_router.put("/{item_id}/group-cover")
def update_group_cover(
    item_id: str, body: GroupCoverRequest, request: Request, admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item, asset, _ = _require_visible_item(db, item_id, admin)
    group = db.get(CatalogGroup, item.id)
    if asset is not None or group is None or group.group_kind not in CREATIVE_GROUP_KINDS:
        raise HTTPException(status_code=404, detail="Group not found")
    try:
        set_group_cover(db, item.id, admin.id, body.occurrence_id)
    except GroupReviewError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    db.commit()
    log_audit(db, "group_cover", "catalog_item", item.id, user=admin,
              details={"occurrence_id": body.occurrence_id}, ip_address=get_client_ip(request))
    return {"occurrence_id": body.occurrence_id}


@items_router.get("/{item_id}/group-targets")
def list_group_targets(item_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    from app.models.catalog import CatalogProduct

    item, _, _ = _require_visible_item(db, item_id, admin)
    return {"groups": [
        {"item_id": target_id, "title": title, "location": boundary.rsplit("/", 2)[-2] if "/" in boundary else ""}
        for target_id, title, boundary in db.execute(
            select(CatalogGroup.item_id, CatalogProduct.title_override, CatalogGroup.boundary_key)
            .join(CatalogProduct, CatalogProduct.item_id == CatalogGroup.item_id)
            .where(CatalogGroup.library_id == item.library_id, CatalogGroup.item_id != item.id,
                   CatalogGroup.group_kind.in_(CREATIVE_GROUP_KINDS - {"variant_kit"}))
            .order_by(CatalogProduct.title_override, CatalogGroup.item_id).limit(200)
        ) if visible_group_members(db, target_id, admin.id)
    ]}


@items_router.post("/{item_id}/member-moves")
def reassign_group_member(
    item_id: str, body: GroupMoveRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    source, _, _ = _require_visible_item(db, item_id, admin)
    target, _, _ = _require_visible_item(db, body.target_item_id, admin)
    try:
        decision = move_member(db, source, target, body.occurrence_id, admin.id)
    except GroupReviewError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    db.commit()
    return {"decision_id": decision.id}


@items_router.post("/{item_id}/member-moves/{decision_id}/undo")
def undo_group_member_move(
    item_id: str, decision_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    item, _, _ = _require_visible_item(db, item_id, admin)
    try:
        decision = undo_member_move(db, item.id, decision_id, admin.id)
    except GroupReviewError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    db.commit()
    return {"decision_id": decision.id}


@items_router.post("/{item_id}/decisions/{decision_id}/undo")
def undo_item_group_decision(
    item_id: str,
    decision_id: str,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item, _, _ = _require_visible_item(db, item_id, admin)
    current = get_current_decision(db, "grouping", f"group:{item.id}")
    if current is None or current.id != decision_id:
        raise HTTPException(status_code=404, detail="Current decision not found")
    try:
        undone = undo_catalog_decision(db, decision_id, actor_id=admin.id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    db.commit()
    log_audit(
        db,
        "catalog_group_decision_undo",
        "catalog_item",
        item.id,
        user=admin,
        details={"decision_id": undone.id, "reverted_decision_id": decision_id},
        ip_address=get_client_ip(request),
    )
    return {"decision_id": undone.id, "item_id": item.id, "action": undone.action}


class DeliveryPlanRequest(BaseModel):
    scope: Literal[
        "direct_file",
        "unreal_version",
        "intact_archive",
        "directory_release",
        "virtual_sequence",
        "multipart_set",
        "approved_subset",
        "zip_members",
    ] | None = None
    version_id: str | None = None
    occurrence_id: str | None = None
    selected_member_ids: list[str] | None = Field(default=None, max_length=256)
    selection_revision: str | None = Field(default=None, max_length=128)


def _caller_token_scopes(request: Request) -> frozenset[str] | None:
    tok = request_token(request)
    if tok is None:
        return None
    from app.services.catalog_access import token_operations

    return token_operations(tok.scopes_json)


@items_router.post("/{item_id}/delivery-plan")
def create_item_delivery_plan(
    item_id: str,
    body: DeliveryPlanRequest,
    request: Request,
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    """Side-effect-free delivery preview returning exact scope, entries, size, selection_revision, and any blocker."""
    from app.services.delivery import DeliveryError, plan_item_delivery

    token = request_token(request)
    try:
        plan = plan_item_delivery(
            db,
            item_id,
            user,
            scope=body.scope,
            version_id=body.version_id,
            selected_member_ids=body.selected_member_ids,
            occurrence_id=body.occurrence_id,
            token_scopes=_caller_token_scopes(request),
            token_id=token.id if token else None,
        )
    except DeliveryError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return plan.to_dict()


@items_router.post("/{item_id}/deliver")
def execute_item_delivery(
    item_id: str,
    body: DeliveryPlanRequest,
    request: Request,
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    """Execute a verified delivery plan (bound to selection_revision if provided) and stream exact bytes."""
    from app.api.downloads import BundleResponse, FileTransferResponse, _stream_handle_range, attachment_header
    from app.services.delivery import DeliveryError, execute_delivery_plan, record_direct_transfer

    tok = request_token(request)
    try:
        delivered = execute_delivery_plan(
            db,
            item_id,
            user,
            scope=body.scope,
            version_id=body.version_id,
            selected_member_ids=body.selected_member_ids,
            occurrence_id=body.occurrence_id,
            expected_selection_revision=body.selection_revision,
            require_selection_revision=True,
            token_scopes=_caller_token_scopes(request),
            token_id=tok.id if tok else None,
            ip_address=get_client_ip(request),
        )
    except DeliveryError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": attachment_header(delivered.output_filename),
        "Content-Length": str(delivered.size_bytes),
        "Cache-Control": "private, no-store",
        "X-Depot-Delivery-Scope": delivered.plan.scope,
        "X-Depot-Selection-Revision": delivered.plan.selection_revision,
        "X-Depot-Manifest-Id": delivered.manifest_id,
        "ETag": f'"{delivered.plan.selection_revision}"',
    }
    log_audit(
        db,
        "item_delivery",
        "catalog_item",
        delivered.plan.item_id,
        user=user,
        details={
            "manifest_id": delivered.manifest_id,
            "scope": delivered.plan.scope,
            "member_count": delivered.plan.member_count,
            "bytes": delivered.size_bytes,
        },
        ip_address=get_client_ip(request),
    )

    if delivered.staged_handle is not None:
        handle = delivered.staged_handle
        resp = BundleResponse(
            _stream_handle_range(handle, 0, max(0, delivered.size_bytes - 1)),
            media_type=delivered.content_type,
            headers=headers,
        )
        resp.close = handle.close
        return resp

    handle = delivered.file_handle
    assert handle is not None
    user_id, ip = user.id, get_client_ip(request)

    def record(sent: int, complete: bool) -> None:
        record_direct_transfer(
            asset_id=delivered.plan.asset_id, item_id=delivered.plan.item_id,
            version_id=delivered.plan.version_id, user_id=user_id, filename=delivered.output_filename,
            ip_address=ip, sent_bytes=sent, completed=complete, manifest_id=delivered.manifest_id,
        )
    # Support HTTP Range + If-Range on verified single-file delivery
    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")
    etag = headers["ETag"]
    start = 0
    end = max(0, delivered.size_bytes - 1)
    status_code = 200
    if range_header and range_header.startswith("bytes=") and delivered.size_bytes > 0:
        if if_range and if_range.strip() != etag:
            # RFC 9110: mismatched If-Range sends complete 200 representation rather than stale slice
            start, end, status_code = 0, delivered.size_bytes - 1, 200
        else:
            try:
                spec = range_header[6:].split(",")[0].strip()
                s_str, e_str = spec.split("-", 1)
                if s_str:
                    start = int(s_str)
                    end = int(e_str) if e_str else delivered.size_bytes - 1
                elif e_str:
                    start = max(0, delivered.size_bytes - int(e_str))
                    end = delivered.size_bytes - 1
                if start >= delivered.size_bytes or start > end:
                    handle.close()
                    record(0, False)
                    raise HTTPException(status_code=416, detail="Requested range not satisfiable")
                end = min(end, delivered.size_bytes - 1)
                status_code = 206
                headers["Content-Range"] = f"bytes {start}-{end}/{delivered.size_bytes}"
                headers["Content-Length"] = str(end - start + 1)
            except ValueError:
                start, end, status_code = 0, delivered.size_bytes - 1, 200

    response = FileTransferResponse(
        _stream_handle_range(handle, start, end),
        status_code=status_code,
        media_type=delivered.content_type,
        headers=headers,
    )
    response.close = handle.close
    response.record_transfer = record
    return response


@items_router.get("/{item_id}/members")
def list_item_members(
    item_id: str,
    request: Request,
    q: str | None = Query(default=None),
    role: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    """Return paged authorized members of a product/pack/sequence (never leaks restricted siblings)."""
    from pathlib import PurePosixPath
    from app.models.catalog import CatalogMembership

    item, _, _ = _require_visible_item(db, item_id, user)
    stmt = (
        select(CatalogMembership, CatalogOccurrence)
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
        .where(
            CatalogMembership.parent_item_id == item.id, CatalogMembership.state == "active",
            occurrence_access(CatalogOccurrence, Operation.SEARCH),
        )
        .order_by(CatalogMembership.sort_order.asc(), CatalogMembership.role.asc(), CatalogOccurrence.id.asc())
    )
    if role:
        stmt = stmt.where(CatalogMembership.role == role)
    rows = db.execute(stmt).all()

    q_low = (q or "").strip().casefold()
    show_dl = token_allows(request, Operation.DOWNLOAD)
    authorized: list[dict] = []
    role_counts: dict[str, int] = {}
    for mem, occ in rows:
        member_asset = visible_asset(db, occ.container_asset_id, user.id, Operation.SEARCH)
        if member_asset is None:
            continue
        title = member_asset.title if occ.member_key == "" else PurePosixPath(occ.member_key).name
        orig = member_asset.original_name if occ.member_key == "" else PurePosixPath(occ.member_key).name
        if q_low and q_low not in title.casefold() and q_low not in orig.casefold() and q_low not in (member_asset.relative_path or "").casefold():
            continue
        role_counts[mem.role] = role_counts.get(mem.role, 0) + 1
        member_item = db.get(CatalogItem, occ.item_id)
        can_dl = show_dl and visible_asset(db, member_asset.id, user.id, Operation.DOWNLOAD) is not None
        authorized.append({
            "item_id": occ.item_id,
            "asset_id": member_asset.id if occ.member_key == "" else None,
            "occurrence_id": occ.id,
            "role": mem.role,
            "title": title,
            "original_name": orig,
            "kind": member_item.kind if member_item else "unknown",
            "format": member_item.format if member_item else member_asset.package_format,
            "size_bytes": occ.observed_size_bytes if occ.observed_size_bytes is not None else member_asset.total_size_bytes,
            "availability_status": member_asset.availability_status,
            "download_url": f"/api/downloads/assets/{member_asset.id}" if (can_dl and occ.member_key == "") else None,
        })
    page_rows = authorized[offset : offset + limit]
    return {
        "item_id": item.id,
        "total": len(authorized),
        "offset": offset,
        "limit": limit,
        "has_more": (offset + len(page_rows)) < len(authorized),
        "role_counts": role_counts,
        "items": page_rows,
    }
