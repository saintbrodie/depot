"""Asset browsing, search, detail, manifest, manual editing, and bulk actions API."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import desc, or_, select
from sqlalchemy.orm import Session

from app.api.deps import (
    get_client_ip,
    require_admin,
    require_asset,
    require_non_guest,
    require_search,
    request_token,
    serialize_asset_detail,
    serialize_visible_assets,
    token_allows,
)
from app.api.photos import photo_group_detail
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.core.security import log_audit
from app.database import get_db
from app.models.asset import Asset
from app.models.catalog import CatalogApplication, CatalogItem, CatalogOccurrence, CatalogRelationship, FolderDeliveryManifest
from app.models.library import Library
from app.models.photography import PhotoCollection, PhotoTag
from app.models.taxonomy import AssetTag, Category, Collection, CollectionAsset, Favorite, Tag
from app.models.user import User
from app.services.archives import get_or_build_manifest
from app.services.catalog_access import (
    Operation, asset_access, intact_container_allowed, occurrence_access, relationship_access, visible_asset,
)
from app.services.descriptors import slugify
from app.services.folder_delivery import BundleError, resolve_folder_plan
from app.services.jobs import enqueue_job
from app.services.photo_groups import photo_membership
from app.services.search import search_assets, search_components, sync_asset_fts

router = APIRouter(prefix="/api/assets", tags=["assets"])


class AssetUpdateRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    publisher: str | None = None
    category_slug: str | None = None
    subcategory: str | None = None
    ue_versions: list[str] | None = None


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
    group_photos: bool = Query(default=False),
    include_components: bool = Query(default=False),
    mode: Literal["keyword", "semantic", "hybrid"] = Query(default="keyword"),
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
    result = search_assets(
        db,
        q=q,
        library_id=library_id,
        category_slug=category,
        subcategory=subcategory,
        tag_slugs=tag_slugs,
        publisher=publisher,
        ue_version=ue_version,
        package_format=package_format,
        kind=kind,
        application=application,
        folder=folder,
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
        viewer_id=user.id,
        previews_allowed=token_allows(request, Operation.PREVIEW),
        group_photos=group_photos,
        mode=mode,
    )
    favs = _favorite_set(db, user.id)
    items = serialize_visible_assets(db, result["items"], user, request, favorite_ids=favs)
    evidence_map = result.get("retrieval_evidence") or {}
    for item in items:
        if item["id"] in evidence_map:
            item["retrieval_evidence"] = evidence_map[item["id"]]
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
        "items": items,
        "total": result["total"],
        "page": result["page"],
        "page_size": result["page_size"],
        "total_pages": result["total_pages"],
        "facets": result["facets"],
        "search_mode_actual": result.get("search_mode_actual", "keyword"),
        "fallback_reason": result.get("fallback_reason"),
    }
    if include_components:
        comp_result = search_components(
            db, q=q, library_id=library_id, folder=folder, kind=kind,
            package_format=package_format, application=application,
            page=page, page_size=page_size, viewer_id=user.id,
        )
        payload["components"] = _serialize_components(db, comp_result["rows"], user, request)
        payload["component_total"] = comp_result["total"]
    return payload


@router.get("/components")
def list_components(
    request: Request,
    q: str | None = Query(default=None),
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
        db, q=q, library_id=library_id, folder=folder, kind=kind,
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
def get_shelves(request: Request, user: User = Depends(require_search), db: Session = Depends(get_db)):
    favs = _favorite_set(db, user.id)
    visible = select(Asset).where(asset_access(user.id))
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
    asset = require_asset(db, asset_id, user)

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

    download = allowed(Operation.DOWNLOAD)
    intact_download = download and intact_container_allowed(db, asset.id, Operation.DOWNLOAD)
    detail = serialize_asset_detail(
        db, asset, user, show_download=intact_download, show_path=intact_download and request_token(request) is None,
        show_previews=allowed(Operation.PREVIEW),
    )
    detail["download_url"] = f"/api/downloads/assets/{asset.id}" if intact_download else None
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

    overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
    if body.title is not None:
        asset.title = body.title.strip()
        asset.slug = slugify(asset.title)
        overrides.add("title")
    if body.description is not None:
        asset.description = body.description
        overrides.add("description")
    if body.publisher is not None:
        asset.publisher = body.publisher.strip() or None
        overrides.add("publisher")
    if body.category_slug is not None:
        cat = db.scalar(select(Category).where(Category.slug == body.category_slug))
        if cat is None:
            raise HTTPException(status_code=400, detail="Unknown category")
        asset.category_id = cat.id
        overrides.add("category_id")
    if body.subcategory is not None:
        asset.subcategory = body.subcategory.strip() or None
        overrides.add("subcategory")
    if body.ue_versions is not None:
        asset.ue_versions_json = json.dumps(sorted(set(body.ue_versions)))
        overrides.add("ue_versions")

    asset.manual_override_fields_json = json.dumps(sorted(overrides))
    sync_asset_fts(db, asset.id)
    db.commit()
    db.refresh(asset)
    log_audit(db, "asset_edit", "asset", asset.id, user=admin, ip_address=get_client_ip(request))
    return _visible_detail(db, asset, admin, request)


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
    require_asset(db, asset_id, admin)
    job = enqueue_job(
        db,
        "generate_derivatives",
        asset_id=asset_id,
        payload={"include_video_proxy": body.include_video_proxy},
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


@router.post("/bulk")
def bulk_action(
    body: BulkActionRequest,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    affected = 0
    jobs_queued = 0

    if body.action in ("set_category", "set_publisher", "reindex", "enrich") and user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required for this bulk action")
    asset_ids = list(db.scalars(select(Asset.id).where(Asset.id.in_(body.asset_ids), asset_access(user.id))))
    group_ids: list[str] = []
    if body.photo_group_ids:
        if body.action not in ("add_tags", "remove_tags", "add_to_collection"):
            raise HTTPException(status_code=422, detail="This action requires specific files.")
        membership = photo_membership(user.id).subquery()
        group_ids = list(db.scalars(
            select(membership.c.group_id).where(membership.c.group_id.in_(body.photo_group_ids)).distinct()
        ))
    if not asset_ids and not group_ids:
        return {"status": "ok", "affected": 0, "jobs_queued": 0}

    if body.action in ("add_tags", "remove_tags"):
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
                existing = db.scalar(
                    select(AssetTag).where(AssetTag.asset_id == aid, AssetTag.tag_id == tag.id)
                )
                if body.action == "add_tags" and existing is None:
                    db.add(AssetTag(asset_id=aid, tag_id=tag.id, added_by=user.id))
                    affected += 1
                elif body.action == "remove_tags" and existing is not None:
                    db.delete(existing)
                    affected += 1
            for group_id in group_ids:
                shared = db.get(PhotoTag, (group_id, tag.id))
                if body.action == "add_tags" and shared is None:
                    db.add(PhotoTag(group_id=group_id, tag_id=tag.id))
                    affected += 1
                elif body.action == "remove_tags" and shared is not None:
                    db.delete(shared)
                    affected += 1
        db.commit()
        for aid in asset_ids:
            sync_asset_fts(db, aid)
        db.commit()

    elif body.action == "add_to_collection":
        if not body.collection_id:
            raise HTTPException(status_code=400, detail="collection_id is required")
        col = db.get(Collection, body.collection_id)
        if col is None:
            raise HTTPException(status_code=404, detail="Collection not found")
        if col.scope == "personal" and col.owner_id != user.id and user.role != "admin":
            raise HTTPException(status_code=403, detail="Cannot modify another user's personal collection")
        for aid in asset_ids:
            exists = db.scalar(
                select(CollectionAsset).where(
                    CollectionAsset.collection_id == col.id, CollectionAsset.asset_id == aid
                )
            )
            if exists is None:
                db.add(CollectionAsset(collection_id=col.id, asset_id=aid, added_by=user.id))
                affected += 1
        for group_id in group_ids:
            if db.get(PhotoCollection, (group_id, col.id)) is None:
                db.add(PhotoCollection(group_id=group_id, collection_id=col.id))
                affected += 1
        db.commit()

    elif body.action == "set_category":
        cat = db.scalar(select(Category).where(Category.slug == body.category_slug))
        if cat is None:
            raise HTTPException(status_code=400, detail="Unknown category")
        for aid in asset_ids:
            asset = db.get(Asset, aid)
            if asset is None:
                continue
            asset.category_id = cat.id
            overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
            overrides.add("category_id")
            asset.manual_override_fields_json = json.dumps(sorted(overrides))
            sync_asset_fts(db, aid)
            affected += 1
        db.commit()

    elif body.action == "set_publisher":
        pub_val = (body.publisher or "").strip() or None
        for aid in asset_ids:
            asset = db.get(Asset, aid)
            if asset is None:
                continue
            asset.publisher = pub_val
            overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
            overrides.add("publisher")
            asset.manual_override_fields_json = json.dumps(sorted(overrides))
            sync_asset_fts(db, aid)
            affected += 1
        db.commit()

    elif body.action == "reindex":
        for aid in asset_ids:
            enqueue_job(db, "reindex_asset", asset_id=aid, created_by=user.id)
            jobs_queued += 1

    elif body.action == "enrich":
        for aid in asset_ids:
            enqueue_job(db, "enrich_asset", asset_id=aid, created_by=user.id)
            jobs_queued += 1

    return {"status": "ok", "affected": affected, "jobs_queued": jobs_queued}
