"""Virtual organization API: categories, tags, collections, favorites, and internal notes."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.api.deps import (
    get_client_ip,
    include_virtual_search_cards,
    require_admin,
    require_asset,
    require_collection_editor,
    require_non_guest,
    require_search,
    require_shared_collection_for_guest,
    serialize_virtual_cards,
    serialize_visible_assets,
    token_allows,
)
from app.api.photos import photo_group_detail
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.core.security import log_audit
from app.database import get_db
from app.models.asset import Asset
from app.models.catalog import CatalogGroup, CatalogItem, CatalogMembership, CatalogOccurrence, CatalogProductChild
from app.models.taxonomy import (
    AssetNote,
    AssetTag,
    Category,
    Collection,
    CollectionAsset,
    Favorite,
    Tag,
)
from app.models.universal import SmartCollection
from app.models.user import User
from app.services.catalog import CREATIVE_GROUP_KINDS, resolve_catalog_item, resolve_item_id_for_asset
from app.services.catalog_access import Operation, asset_access, library_access
from app.services.descriptors import slugify
from app.services.photo_groups import photo_membership
from app.services.library_sets import SetUnavailable, member_scope
from app.services.search import bump_catalog_generation, search_assets, sync_asset_fts

router = APIRouter(prefix="/api", tags=["organization"])


class CategoryRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = ""
    icon: str = "box"
    color: str = "#38bdf8"
    sort_order: int = 100


class TagRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    color: str = "#64748b"


CollectionName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=140)]


class CollectionCreateRequest(BaseModel):
    name: CollectionName
    description: str = ""
    scope: str = Field(default="team", pattern="^(personal|team|project)$")
    project_code: str | None = None
    color: str = "#f59e0b"


class CollectionUpdateRequest(BaseModel):
    name: CollectionName | None = None
    description: str | None = None
    project_code: str | None = Field(default=None, max_length=64)


class CollectionAssetRequest(BaseModel):
    asset_id: str


class NoteRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    visibility: str = Field(default="team", pattern="^(private|team|admin)$")


# ---- Categories ----

@router.get("/categories")
def list_categories(user: User = Depends(require_search), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Category, func.count(Asset.id))
        .outerjoin(Asset, and_(Asset.category_id == Category.id, asset_access(user.id)))
        .group_by(Category.id)
        .order_by(Category.sort_order, Category.name)
    ).all()
    return {
        "items": [
            {
                "id": c.id,
                "slug": c.slug,
                "name": c.name,
                "description": c.description,
                "icon": c.icon,
                "color": c.color,
                "sort_order": c.sort_order,
                "is_system": c.is_system,
                "asset_count": cnt,
            }
            for c, cnt in rows
        ]
    }


@router.post("/categories", status_code=201)
def create_category(
    body: CategoryRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    slug = slugify(body.name)
    if db.scalar(select(Category).where(Category.slug == slug)):
        raise HTTPException(status_code=409, detail="Category already exists")
    cat = Category(
        slug=slug,
        name=body.name.strip(),
        description=body.description,
        icon=body.icon,
        color=body.color,
        sort_order=body.sort_order,
        is_system=False,
    )
    db.add(cat)
    bump_catalog_generation(db)
    db.commit()
    db.refresh(cat)
    return {"id": cat.id, "slug": cat.slug, "name": cat.name, "color": cat.color}


@router.delete("/categories/{category_id}")
def delete_category(
    category_id: str,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    cat = db.get(Category, category_id)
    if cat is None:
        raise HTTPException(status_code=404, detail="Category not found")
    if cat.is_system:
        raise HTTPException(status_code=400, detail="System categories cannot be deleted")
    db.delete(cat)
    bump_catalog_generation(db)
    db.commit()
    return {"status": "deleted"}


# ---- Tags ----

@router.get("/tags")
def list_tags(user: User = Depends(require_search), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Tag, func.count(Asset.id))
        .outerjoin(AssetTag, AssetTag.tag_id == Tag.id)
        .outerjoin(Asset, and_(Asset.id == AssetTag.asset_id, asset_access(user.id)))
        .group_by(Tag.id)
        .having(or_(func.count(Asset.id) > 0, func.count(AssetTag.id) == 0))
        .order_by(Tag.name)
    ).all()
    return {
        "items": [
            {"id": t.id, "name": t.name, "slug": t.slug, "color": t.color, "asset_count": cnt}
            for t, cnt in rows
        ]
    }


@router.post("/tags", status_code=201)
def create_tag(body: TagRequest, _user: User = Depends(require_non_guest), db: Session = Depends(get_db)):
    slug = slugify(body.name)
    existing = db.scalar(select(Tag).where(Tag.slug == slug))
    if existing:
        return {"id": existing.id, "name": existing.name, "slug": existing.slug, "color": existing.color}
    tag = Tag(name=body.name.strip(), slug=slug, color=body.color)
    db.add(tag)
    db.commit()
    db.refresh(tag)
    return {"id": tag.id, "name": tag.name, "slug": tag.slug, "color": tag.color}


@router.delete("/tags/{tag_id}")
def delete_tag(tag_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    tag = db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    db.delete(tag)
    bump_catalog_generation(db)
    db.commit()
    return {"status": "deleted"}


# ---- Collections ----

def _visible_virtual_ids(user_id: str):
    from app.services.catalog_access import occurrence_access

    children = select(CatalogProductChild.child_item_id).where(
        CatalogProductChild.parent_item_id == CatalogGroup.item_id, CatalogProductChild.state == "active",
    ).correlate(CatalogGroup)
    sources = select(CatalogOccurrence.id).select_from(CatalogMembership).join(
        CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id,
    ).join(Asset, Asset.id == CatalogOccurrence.container_asset_id).where(
        or_(CatalogMembership.parent_item_id == CatalogGroup.item_id, CatalogMembership.parent_item_id.in_(children)),
        CatalogMembership.state != "missing", CatalogOccurrence.state == "available",
        occurrence_access(CatalogOccurrence, Operation.SEARCH), asset_access(user_id),
    ).correlate(CatalogGroup)
    return select(CatalogGroup.item_id).where(
        or_(CatalogGroup.group_kind == "sequence",
            and_(CatalogGroup.group_kind.in_(CREATIVE_GROUP_KINDS), sources.exists())),
        library_access(CatalogGroup.library_id, user_id),
    )


def _require_collection_item(db: Session, target_id: str, user: User) -> tuple[CatalogItem, Asset | None]:
    item, asset, _ = resolve_catalog_item(db, target_id)
    if item is not None:
        if asset is not None:
            require_asset(db, asset.id, user)
            return item, asset
        if db.scalar(_visible_virtual_ids(user.id).where(CatalogGroup.item_id == item.id)):
            return item, None
    raise HTTPException(status_code=404, detail="Item not found")


@router.get("/collections")
def list_collections(user: User = Depends(require_search), db: Session = Depends(get_db)):
    stmt = select(Collection).order_by(Collection.scope, Collection.name)
    if user.role != "admin":
        stmt = stmt.where(
            or_(Collection.scope.in_(["team", "project"]), Collection.owner_id == user.id)
        )
    cols = db.scalars(stmt).all()
    items = []
    for c in cols:
        cnt = db.scalar(
            select(func.count(CollectionAsset.id)).join(Asset, Asset.id == CollectionAsset.asset_id)
            .where(CollectionAsset.collection_id == c.id, asset_access(user.id))
        ) or 0
        membership = photo_membership(user.id).subquery()
        cnt += db.scalar(
            select(func.count(CollectionAsset.id)).where(
                CollectionAsset.collection_id == c.id,
                CollectionAsset.asset_id.is_(None),
                or_(CollectionAsset.item_id.in_(select(membership.c.group_id)),
                    CollectionAsset.item_id.in_(_visible_virtual_ids(user.id))),
            )
        ) or 0
        items.append(
            {
                "id": c.id,
                "name": c.name,
                "slug": c.slug,
                "description": c.description,
                "scope": c.scope,
                "project_code": c.project_code,
                "color": c.color,
                "owner_id": c.owner_id,
                "owner_name": c.owner.display_name if c.owner else "Team",
                "asset_count": cnt,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
        )
    return {"items": items}


@router.post("/collections", status_code=201)
def create_collection(
    body: CollectionCreateRequest,
    user: User = Depends(require_collection_editor),
    db: Session = Depends(get_db),
):
    require_shared_collection_for_guest(user, body.scope)
    col = Collection(
        name=body.name,
        slug=slugify(body.name),
        description=body.description,
        scope=body.scope,
        project_code=(body.project_code or "").strip() or None,
        color=body.color,
        owner_id=user.id,
    )
    db.add(col)
    db.commit()
    db.refresh(col)
    return {
        "id": col.id,
        "name": col.name,
        "slug": col.slug,
        "description": col.description,
        "scope": col.scope,
        "project_code": col.project_code,
        "color": col.color,
        "asset_count": 0,
    }


@router.patch("/collections/{collection_id}")
def update_collection(
    collection_id: str,
    body: CollectionUpdateRequest,
    user: User = Depends(require_collection_editor),
    db: Session = Depends(get_db),
):
    col = db.get(Collection, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    require_shared_collection_for_guest(user, col.scope)
    if user.auth_provider != "guest" and col.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    if body.name is not None:
        col.name = body.name
        col.slug = slugify(body.name)
    if body.description is not None:
        col.description = body.description
    if "project_code" in body.model_fields_set:
        col.project_code = (body.project_code or "").strip() or None
    db.commit()
    return {
        "id": col.id, "name": col.name, "slug": col.slug, "description": col.description,
        "scope": col.scope, "project_code": col.project_code, "color": col.color, "owner_id": col.owner_id,
    }


@router.get("/collections/{collection_id}")
def get_collection(
    collection_id: str,
    request: Request,
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    col = db.get(Collection, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    if col.scope == "personal" and col.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Access denied")
    favs = set(db.scalars(select(Favorite.asset_id).where(Favorite.user_id == user.id)).all())
    assets = db.scalars(
        select(Asset)
        .join(CollectionAsset, CollectionAsset.asset_id == Asset.id)
        .where(CollectionAsset.collection_id == col.id, asset_access(user.id))
        .order_by(CollectionAsset.created_at.desc())
    ).all()
    items = serialize_visible_assets(db, assets, user, request, favorite_ids=favs)
    membership = photo_membership(user.id).subquery()
    group_ids = db.scalars(
        select(CollectionAsset.item_id).where(
            CollectionAsset.collection_id == col.id,
            CollectionAsset.asset_id.is_(None),
            CollectionAsset.item_id.in_(select(membership.c.group_id)),
        ).order_by(CollectionAsset.item_id),
    ).all()
    items.extend(_photo_cards(db, group_ids, user, request))
    virtual_ids = db.scalars(select(CollectionAsset.item_id).where(
        CollectionAsset.collection_id == col.id,
        CollectionAsset.item_id.in_(_visible_virtual_ids(user.id)),
    )).all()
    items.extend(serialize_virtual_cards(db, list(virtual_ids), user, request))
    return {
        "id": col.id,
        "name": col.name,
        "description": col.description,
        "scope": col.scope,
        "project_code": col.project_code,
        "color": col.color,
        "owner_id": col.owner_id,
        "items": items,
    }


@router.delete("/collections/{collection_id}")
def delete_collection(
    collection_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    col = db.get(Collection, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    if col.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    db.delete(col)
    db.commit()
    return {"status": "deleted"}


@router.post("/collections/{collection_id}/assets")
def add_asset_to_collection(
    collection_id: str,
    body: CollectionAssetRequest,
    user: User = Depends(require_collection_editor),
    db: Session = Depends(get_db),
):
    col = db.get(Collection, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    require_shared_collection_for_guest(user, col.scope)
    if col.scope == "personal" and col.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    item, asset = _require_collection_item(db, body.asset_id, user)
    db.execute(insert(CollectionAsset).values(
        collection_id=col.id, item_id=item.id, asset_id=asset.id if asset else None, added_by=user.id,
    ).on_conflict_do_nothing(index_elements=[CollectionAsset.collection_id, CollectionAsset.item_id]))
    db.commit()
    return {"status": "added"}


@router.delete("/collections/{collection_id}/assets/{asset_id}")
def remove_asset_from_collection(
    collection_id: str,
    asset_id: str,
    user: User = Depends(require_collection_editor),
    db: Session = Depends(get_db),
):
    col = db.get(Collection, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    require_shared_collection_for_guest(user, col.scope)
    if col.scope == "personal" and col.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    item, _ = _require_collection_item(db, asset_id, user)
    db.execute(delete(CollectionAsset).where(
        CollectionAsset.collection_id == col.id,
        or_(CollectionAsset.item_id == item.id, CollectionAsset.asset_id == asset_id),
    ))
    db.commit()
    return {"status": "removed"}


# ---- Favorites ----

def _photo_cards(db: Session, group_ids: list[str], user: User, request: Request) -> list[dict]:
    cards = []
    for group_id in group_ids:
        group = photo_group_detail(db, group_id, user, request)
        files = [file for file in group["files"] if file["role"] in {"original", "camera_jpeg"}]
        if files:
            cards.append({**files[0], "photo_group": group, "primary_preview_url": next(
                (file["primary_preview_url"] for file in files if file["primary_preview_url"]), None,
            )})
    return cards


@router.get("/favorites")
def list_favorites(
    request: Request, group_photos: bool = False, user: User = Depends(require_search), db: Session = Depends(get_db),
):
    assets = db.scalars(
        select(Asset)
        .join(Favorite, Favorite.asset_id == Asset.id)
        .where(Favorite.user_id == user.id, asset_access(user.id))
        .order_by(Favorite.created_at.desc())
    ).all()
    favs = {a.id for a in assets}
    items = serialize_visible_assets(db, assets, user, request, favorite_ids=favs)
    if group_photos:
        membership = photo_membership(user.id).subquery()
        ids = list(db.scalars(select(Favorite.item_id).where(
            Favorite.user_id == user.id,
            Favorite.asset_id.is_(None),
            Favorite.item_id.in_(select(membership.c.group_id)),
        )))
        items.extend(_photo_cards(db, ids, user, request))
    virtual_ids = db.scalars(select(Favorite.item_id).where(
        Favorite.user_id == user.id, Favorite.item_id.in_(_visible_virtual_ids(user.id)),
    )).all()
    items.extend(serialize_virtual_cards(db, list(virtual_ids), user, request))
    return {"items": items}


@router.post("/favorites/{asset_id}")
def toggle_favorite(
    asset_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    item, asset = _require_collection_item(db, asset_id, user)
    item_id = item.id
    existing = db.scalar(
        select(Favorite).where(Favorite.user_id == user.id, Favorite.item_id == item_id)
    )
    if existing:
        db.delete(existing)
        db.commit()
        return {"is_favorite": False}
    db.add(Favorite(user_id=user.id, item_id=item_id, asset_id=asset.id if asset else None))
    db.commit()
    return {"is_favorite": True}


# ---- Asset Tags (Single) ----

@router.post("/assets/{asset_id}/tags")
def add_tag_to_asset(
    asset_id: str,
    body: TagRequest,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    require_asset(db, asset_id, user)
    item_id = resolve_item_id_for_asset(db, asset_id) or asset_id
    slug = slugify(body.name)
    tag = db.scalar(select(Tag).where(Tag.slug == slug))
    if tag is None:
        tag = Tag(name=body.name.strip(), slug=slug, color=body.color)
        db.add(tag)
        db.flush()
    existing = db.scalar(
        select(AssetTag).where(AssetTag.item_id == item_id, AssetTag.tag_id == tag.id)
    )
    if existing is None:
        db.add(AssetTag(item_id=item_id, asset_id=asset_id, tag_id=tag.id, added_by=user.id))
        bump_catalog_generation(db)
        db.commit()
        sync_asset_fts(db, asset_id)
        db.commit()
    return {"id": tag.id, "name": tag.name, "slug": tag.slug, "color": tag.color}


@router.delete("/assets/{asset_id}/tags/{tag_id}")
def remove_tag_from_asset(
    asset_id: str,
    tag_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    require_asset(db, asset_id, user)
    item_id = resolve_item_id_for_asset(db, asset_id) or asset_id
    existing = db.scalar(
        select(AssetTag).where(
            or_(AssetTag.item_id == item_id, AssetTag.asset_id == asset_id),
            AssetTag.tag_id == tag_id,
        )
    )
    if existing:
        db.delete(existing)
        bump_catalog_generation(db)
        db.commit()
        sync_asset_fts(db, asset_id)
        db.commit()
    return {"status": "removed"}


# ---- Notes ----

@router.post("/assets/{asset_id}/notes", status_code=201)
def create_note(
    asset_id: str,
    body: NoteRequest,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    require_asset(db, asset_id, user)
    if body.visibility == "admin" and user.role != "admin":
        raise HTTPException(status_code=403, detail="Only administrators can create admin-only notes")
    item_id = resolve_item_id_for_asset(db, asset_id) or asset_id
    note = AssetNote(
        item_id=item_id,
        asset_id=asset_id,
        user_id=user.id,
        content=body.content.strip(),
        visibility=body.visibility,
    )
    db.add(note)
    db.commit()
    db.refresh(note)
    sync_asset_fts(db, asset_id)
    db.commit()
    return {
        "id": note.id,
        "content": note.content,
        "visibility": note.visibility,
        "author": user.display_name,
        "user_id": user.id,
        "created_at": note.created_at.isoformat() if note.created_at else None,
    }


@router.delete("/notes/{note_id}")
def delete_note(
    note_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    note = db.get(AssetNote, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Note not found")
    if note.asset_id is not None:
        require_asset(db, note.asset_id, user)
    else:
        from app.models.library import Library
        from app.services.catalog import resolve_catalog_item
        from app.services.catalog_access import library_access

        item, _, _ = resolve_catalog_item(db, note.item_id)
        if item is None or db.scalar(
            select(Library.id).where(Library.id == item.library_id, library_access(Library.id, user.id))
        ) is None:
            raise HTTPException(status_code=404, detail="Note not found")
    if note.user_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    aid = note.asset_id
    db.delete(note)
    db.commit()
    if aid is not None:
        sync_asset_fts(db, aid)
        db.commit()
    return {"status": "deleted"}


# ---- Smart Collections (saved dynamic queries, re-evaluated per viewer) ----

class SmartCollectionDefinition(BaseModel):
    query_version: Literal["1"] = "1"
    q: str | None = Field(default=None, max_length=500)
    library_id: str | None = None
    library_set_id: str | None = None
    category: str | None = None
    kind: str | None = Field(default=None, max_length=48)
    application: str | None = Field(default=None, max_length=96)
    package_format: str | None = None
    folder: str | None = Field(default=None, max_length=1024)
    tags: list[str] = Field(default_factory=list, max_length=20)
    availability: str | None = None
    has_preview: bool | None = None
    mode: Literal["keyword", "semantic", "hybrid"] = "keyword"
    result_mode: Literal["combined", "packs", "files"] = "combined"
    sort: str = "recent"


class SmartCollectionCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=140)
    description: str = ""
    scope: Literal["personal", "team", "project"] = "team"
    project_code: str | None = None
    color: str = "#38bdf8"
    definition: SmartCollectionDefinition = Field(default_factory=SmartCollectionDefinition)


class SmartCollectionUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=140)
    description: str | None = None
    scope: Literal["personal", "team", "project"] | None = None
    project_code: str | None = None
    color: str | None = None
    definition: SmartCollectionDefinition | None = None


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_definition(raw: str | None) -> dict:
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _run_smart_query(db: Session, definition: dict, user: User, request: Request, *, page: int = 1, page_size: int = 36, group_photos: bool = True) -> dict:
    if definition.get("library_set_id"):
        try:
            member_scope(db, definition["library_set_id"], user.id)
        except SetUnavailable:
            return {"items": [], "total": 0, "page": page, "page_size": page_size, "total_pages": 0,
                    "search_mode_actual": "keyword", "fallback_reason": "set_unavailable"}
    folder = definition.get("folder")
    if folder:
        try:
            folder = normalize_relative_path(folder)
        except PathSecurityError:
            return {"items": [], "total": 0, "page": page, "page_size": page_size, "total_pages": 0, "search_mode_actual": "keyword", "fallback_reason": "invalid_folder"}
    tags = definition.get("tags") or None
    if isinstance(tags, list):
        tags = [str(t).strip() for t in tags if str(t).strip()] or None
    else:
        tags = None
    q = definition.get("q") or None
    sort = definition.get("sort") or "recent"
    if q and sort == "recent":
        sort = "relevance"
    return search_assets(
        db,
        q=q,
        library_id=definition.get("library_id") or None,
        library_set_id=definition.get("library_set_id") or None,
        category_slug=definition.get("category") or None,
        kind=definition.get("kind") or None,
        application=definition.get("application") or None,
        package_format=definition.get("package_format") or None,
        folder=folder or None,
        tag_slugs=tags,
        availability=definition.get("availability") or None,
        has_preview=definition.get("has_preview"),
        mode=definition.get("mode") if definition.get("mode") in ("keyword", "semantic", "hybrid") else "keyword",
        sort=sort,
        page=page,
        page_size=page_size,
        include_facets=False,
        viewer_id=user.id,
        previews_allowed=token_allows(request, Operation.PREVIEW),
        group_photos=group_photos,
        include_sequences=True,
        result_mode=definition.get("result_mode", "combined"),
    )


def _serialize_smart_collection(sc: SmartCollection, asset_count: int) -> dict:
    return {
        "id": sc.id,
        "name": sc.name,
        "slug": sc.slug,
        "description": sc.description,
        "scope": sc.scope,
        "project_code": sc.project_code,
        "color": sc.color,
        "owner_id": sc.owner_id,
        "query_version": sc.query_version,
        "definition": _parse_definition(sc.definition_json),
        "asset_count": asset_count,
        "created_at": sc.created_at,
        "updated_at": sc.updated_at,
    }


@router.get("/smart-collections")
def list_smart_collections(
    request: Request,
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    stmt = select(SmartCollection).order_by(SmartCollection.scope, SmartCollection.name)
    if user.role != "admin":
        stmt = stmt.where(
            or_(SmartCollection.scope.in_(["team", "project"]), SmartCollection.owner_id == user.id)
        )
    rows = db.scalars(stmt).all()
    items = []
    for sc in rows:
        defn = _parse_definition(sc.definition_json)
        res = _run_smart_query(db, defn, user, request, page=1, page_size=1, group_photos=False)
        items.append(_serialize_smart_collection(sc, int(res["total"])))
    return {"items": items}


@router.post("/smart-collections", status_code=201)
def create_smart_collection(
    body: SmartCollectionCreateRequest,
    request: Request,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    defn = body.definition.model_dump()
    member_scope(db, defn.get("library_set_id"), user.id)
    if defn.get("folder"):
        try:
            defn["folder"] = normalize_relative_path(defn["folder"])
        except PathSecurityError as exc:
            raise HTTPException(status_code=422, detail="Folder filter must be source-relative") from exc
    now = _iso_now()
    sc = SmartCollection(
        id=str(uuid4()),
        name=body.name.strip(),
        slug=slugify(body.name),
        description=body.description,
        scope=body.scope,
        project_code=(body.project_code or "").strip() or None,
        color=body.color,
        owner_id=user.id,
        query_version=body.definition.query_version,
        definition_json=json.dumps(defn),
        created_at=now,
        updated_at=now,
    )
    db.add(sc)
    db.commit()
    db.refresh(sc)
    log_audit(
        db,
        "smart_collection_create",
        "smart_collection",
        sc.id,
        user=user,
        details={"name": sc.name, "scope": sc.scope},
        ip_address=get_client_ip(request),
    )
    res = _run_smart_query(db, defn, user, request, page=1, page_size=1, group_photos=False)
    return _serialize_smart_collection(sc, int(res["total"]))


@router.get("/smart-collections/{smart_id}")
def get_smart_collection(
    smart_id: str,
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=36, ge=1, le=120),
    group_photos: bool = Query(default=True),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    sc = db.get(SmartCollection, smart_id)
    if sc is None:
        raise HTTPException(status_code=404, detail="Smart collection not found")
    if sc.scope == "personal" and sc.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Access denied")
    defn = _parse_definition(sc.definition_json)
    res = _run_smart_query(db, defn, user, request, page=page, page_size=page_size, group_photos=group_photos)
    favs = set(db.scalars(select(Favorite.asset_id).where(Favorite.user_id == user.id)).all())
    items = serialize_visible_assets(db, res["items"], user, request, favorite_ids=favs)
    payload = _serialize_smart_collection(sc, int(res["total"]))
    payload.update({
        "items": include_virtual_search_cards(db, res, items, user, request),
        "total": res["total"],
        "page": res["page"],
        "page_size": res["page_size"],
        "total_pages": res["total_pages"],
        "search_mode_actual": res.get("search_mode_actual", "keyword"),
        "fallback_reason": res.get("fallback_reason"),
    })
    return payload


@router.patch("/smart-collections/{smart_id}")
def update_smart_collection(
    smart_id: str,
    body: SmartCollectionUpdateRequest,
    request: Request,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    sc = db.get(SmartCollection, smart_id)
    if sc is None:
        raise HTTPException(status_code=404, detail="Smart collection not found")
    if sc.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    if body.name is not None:
        sc.name = body.name.strip()
        sc.slug = slugify(sc.name)
    if body.description is not None:
        sc.description = body.description
    if body.scope is not None:
        sc.scope = body.scope
    if body.project_code is not None:
        sc.project_code = body.project_code.strip() or None
    if body.color is not None:
        sc.color = body.color
    if body.definition is not None:
        defn = body.definition.model_dump()
        member_scope(db, defn.get("library_set_id"), user.id)
        if defn.get("folder"):
            try:
                defn["folder"] = normalize_relative_path(defn["folder"])
            except PathSecurityError as exc:
                raise HTTPException(status_code=422, detail="Folder filter must be source-relative") from exc
        sc.query_version = body.definition.query_version
        sc.definition_json = json.dumps(defn)
    sc.updated_at = _iso_now()
    db.commit()
    db.refresh(sc)
    log_audit(
        db,
        "smart_collection_update",
        "smart_collection",
        sc.id,
        user=user,
        details={"name": sc.name, "scope": sc.scope},
        ip_address=get_client_ip(request),
    )
    res = _run_smart_query(db, _parse_definition(sc.definition_json), user, request, page=1, page_size=1, group_photos=False)
    return _serialize_smart_collection(sc, int(res["total"]))


@router.delete("/smart-collections/{smart_id}")
def delete_smart_collection(
    smart_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    sc = db.get(SmartCollection, smart_id)
    if sc is None:
        raise HTTPException(status_code=404, detail="Smart collection not found")
    if sc.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    db.delete(sc)
    db.commit()
    return {"status": "deleted"}
