"""Virtual organization API: categories, tags, collections, favorites, and internal notes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import require_admin, require_asset, require_non_guest, require_search, serialize_visible_assets
from app.api.photos import photo_group_detail
from app.database import get_db
from app.models.asset import Asset
from app.models.photography import PhotoCollection
from app.models.taxonomy import (
    AssetNote,
    AssetTag,
    Category,
    Collection,
    CollectionAsset,
    Favorite,
    Tag,
)
from app.models.user import User
from app.services.catalog_access import asset_access
from app.services.descriptors import slugify
from app.services.photo_groups import photo_membership
from app.services.search import sync_asset_fts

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


class CollectionCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=140)
    description: str = ""
    scope: str = Field(default="team", pattern="^(personal|team|project)$")
    project_code: str | None = None
    color: str = "#f59e0b"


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
    db.commit()
    return {"status": "deleted"}


# ---- Collections ----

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
            select(func.count(PhotoCollection.group_id)).where(
                PhotoCollection.collection_id == c.id, PhotoCollection.group_id.in_(select(membership.c.group_id)),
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
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    col = Collection(
        name=body.name.strip(),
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
        select(PhotoCollection.group_id).where(
            PhotoCollection.collection_id == col.id, PhotoCollection.group_id.in_(select(membership.c.group_id)),
        ).order_by(PhotoCollection.group_id),
    ).all()
    items.extend(_photo_cards(db, group_ids, user, request))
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
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    col = db.get(Collection, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    if col.scope == "personal" and col.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    require_asset(db, body.asset_id, user)
    existing = db.scalar(
        select(CollectionAsset).where(
            CollectionAsset.collection_id == col.id, CollectionAsset.asset_id == body.asset_id
        )
    )
    if existing is None:
        db.add(CollectionAsset(collection_id=col.id, asset_id=body.asset_id, added_by=user.id))
        db.commit()
    return {"status": "added"}


@router.delete("/collections/{collection_id}/assets/{asset_id}")
def remove_asset_from_collection(
    collection_id: str,
    asset_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    col = db.get(Collection, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    if col.scope == "personal" and col.owner_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    require_asset(db, asset_id, user)
    existing = db.scalar(
        select(CollectionAsset).where(
            CollectionAsset.collection_id == col.id, CollectionAsset.asset_id == asset_id
        )
    )
    if existing:
        db.delete(existing)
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
        ids = list(db.scalars(select(PhotoFavorite.group_id).where(
            PhotoFavorite.user_id == user.id, PhotoFavorite.group_id.in_(select(membership.c.group_id)),
        )))
        items.extend(_photo_cards(db, ids, user, request))
    return {"items": items}


@router.post("/favorites/{asset_id}")
def toggle_favorite(
    asset_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    require_asset(db, asset_id, user)
    existing = db.scalar(
        select(Favorite).where(Favorite.user_id == user.id, Favorite.asset_id == asset_id)
    )
    if existing:
        db.delete(existing)
        db.commit()
        return {"is_favorite": False}
    db.add(Favorite(user_id=user.id, asset_id=asset_id))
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
    slug = slugify(body.name)
    tag = db.scalar(select(Tag).where(Tag.slug == slug))
    if tag is None:
        tag = Tag(name=body.name.strip(), slug=slug, color=body.color)
        db.add(tag)
        db.flush()
    existing = db.scalar(
        select(AssetTag).where(AssetTag.asset_id == asset_id, AssetTag.tag_id == tag.id)
    )
    if existing is None:
        db.add(AssetTag(asset_id=asset_id, tag_id=tag.id, added_by=user.id))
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
    existing = db.scalar(
        select(AssetTag).where(AssetTag.asset_id == asset_id, AssetTag.tag_id == tag_id)
    )
    if existing:
        db.delete(existing)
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
    note = AssetNote(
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
    require_asset(db, note.asset_id, user)
    if note.user_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Permission denied")
    aid = note.asset_id
    db.delete(note)
    db.commit()
    sync_asset_fts(db, aid)
    db.commit()
    return {"status": "deleted"}
