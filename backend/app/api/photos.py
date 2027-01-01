"""Photo group organization, authorized related files, and relationship review."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, aliased

from app.api.deps import (
    get_client_ip, require_admin, require_collection_editor, require_non_guest, require_search,
    require_shared_collection_for_guest, serialize_visible_assets, token_allows,
)
from app.core.security import log_audit
from app.database import get_db
from app.models.asset import Asset
from app.models.catalog import CatalogMembership, CatalogOccurrence, CatalogRelationship
from app.models.photography import PhotoGroup, PhotoLink
from app.models.taxonomy import AssetTag, Collection, CollectionAsset, Favorite, Tag
from app.models.user import User
from app.services.catalog_access import Operation, asset_access, library_access, relationship_access
from app.services.descriptors import slugify
from app.services.photo_groups import ORIGINAL_ROLES, photo_membership
from app.services.search import bump_catalog_generation

router = APIRouter(prefix="/api/photos", tags=["photography"])
_RELATED_ROLES = (*ORIGINAL_ROLES, "sidecar", "finished_edit")


class PhotoTagRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class ReviewRequest(BaseModel):
    decision: Literal["accepted", "rejected"]


def _visible_group(db: Session, group_id: str, user: User) -> PhotoGroup:
    membership = photo_membership(user.id).subquery()
    group = db.scalar(select(PhotoGroup).where(
        PhotoGroup.id == group_id, library_access(PhotoGroup.library_id, user.id),
        PhotoGroup.id.in_(select(membership.c.group_id)),
    ))
    if group is None:
        raise HTTPException(status_code=404, detail="Photograph not found")
    return group


def _group_tags(db: Session, group_id: str):
    return [
        {"id": tag.id, "name": tag.name, "slug": tag.slug, "color": tag.color}
        for tag in db.scalars(
            select(Tag).join(AssetTag, AssetTag.tag_id == Tag.id).where(AssetTag.item_id == group_id).order_by(Tag.name),
        )
    ]


def photo_group_detail(db: Session, group_id: str, user: User, request: Request) -> dict:
    _visible_group(db, group_id, user)
    membership = photo_membership(user.id, _RELATED_ROLES).subquery()
    rows = db.execute(
        select(Asset, membership.c.role).join(membership, membership.c.asset_id == Asset.id)
        .where(membership.c.group_id == group_id).order_by(Asset.original_name),
    ).all()
    group_links = db.scalars(select(PhotoLink).where(PhotoLink.group_id == group_id)).all()
    relation_ids = {(link.occurrence_id, link.role): link.relationship_id for link in group_links}
    favorite_ids = set(db.scalars(select(Favorite.asset_id).where(
        Favorite.user_id == user.id, Favorite.asset_id.in_([asset.id for asset, _role in rows]),
    )))
    summaries = serialize_visible_assets(db, [row[0] for row in rows], user, request, favorite_ids=favorite_ids)
    files: dict[str, dict] = {}
    for (asset, role), summary in zip(rows, summaries, strict=True):
        relation = relation_ids[(asset.id, role)]
        # Search permission never implies access to a related derivative or original.
        if summary["primary_preview_url"] and not relationship_access(db, relation, user.id, Operation.PREVIEW):
            summary["primary_preview_url"] = None
            summary["has_video"] = False
        download = token_allows(request, Operation.DOWNLOAD) and relationship_access(db, relation, user.id, Operation.DOWNLOAD)
        summary.update(role=role, download_url=f"/api/downloads/assets/{asset.id}" if download else None)
        if not download:
            summary["display_path"] = None
        if asset.id not in files or role != "original":
            files[asset.id] = summary
    collections = db.scalars(
        select(Collection).join(CollectionAsset, CollectionAsset.collection_id == Collection.id)
        .where(CollectionAsset.item_id == group_id)
        .where(
            or_(Collection.scope != "personal", Collection.owner_id == user.id, user.role == "admin"),
        )
        .order_by(Collection.name)
    )
    is_fav = (
        db.scalar(select(Favorite.id).where(Favorite.item_id == group_id, Favorite.user_id == user.id))
        is not None
    )
    return {
        "id": group_id,
        "is_favorite": is_fav,
        "tags": _group_tags(db, group_id),
        "files": list(files.values()),
        "collections": [{"id": collection.id, "name": collection.name} for collection in collections],
    }


@router.get("/review")
def list_photo_reviews(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    anchor = aliased(CatalogOccurrence)
    original = aliased(Asset)
    visible = select(Asset.id).where(asset_access(admin.id)).correlate(None)
    rows = db.execute(
        select(CatalogRelationship, PhotoLink, Asset, original)
        .join(PhotoLink, PhotoLink.relationship_id == CatalogRelationship.id)
        .join(PhotoGroup, PhotoGroup.id == PhotoLink.group_id)
        .join(CatalogOccurrence, CatalogOccurrence.id == PhotoLink.occurrence_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .join(anchor, anchor.id == PhotoLink.anchor_id)
        .join(original, original.id == anchor.container_asset_id)
        .where(
            CatalogRelationship.decision == "suggested", PhotoLink.source_revision == CatalogOccurrence.source_revision,
            PhotoLink.anchor_revision == anchor.source_revision, original.id.in_(visible),
            library_access(PhotoGroup.library_id, admin.id), asset_access(admin.id),
        ).order_by(CatalogRelationship.id),
    )
    return {"items": [
        {"id": relation.id, "group_id": link.group_id, "file_id": asset.id, "filename": asset.original_name,
         "original_id": original.id, "original_filename": original.original_name,
         "role": link.role, "confidence": relation.confidence, "evidence": relation.evidence}
        for relation, link, asset, original in rows
    ]}


@router.post("/review/{relationship_id}")
def review_photo_relationship(
    relationship_id: str, body: ReviewRequest, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    anchor = aliased(CatalogOccurrence)
    visible = select(Asset.id).where(asset_access(admin.id)).correlate(None)
    row = db.execute(
        select(CatalogRelationship, PhotoLink)
        .join(PhotoLink, PhotoLink.relationship_id == CatalogRelationship.id)
        .join(CatalogOccurrence, CatalogOccurrence.id == PhotoLink.occurrence_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .join(anchor, anchor.id == PhotoLink.anchor_id)
        .where(CatalogRelationship.id == relationship_id, asset_access(admin.id),
               PhotoLink.source_revision == CatalogOccurrence.source_revision,
               PhotoLink.anchor_revision == anchor.source_revision, anchor.container_asset_id.in_(visible))
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Current review item not found")
    relation, link = row
    _visible_group(db, link.group_id, admin)
    if link.role == "original" or relation.decision != "suggested":
        raise HTTPException(status_code=409, detail="Review item has already been resolved")
    relation.decision = body.decision
    relation.reviewed_by = admin.id
    mem = db.get(CatalogMembership, (link.group_id, link.occurrence_id, link.role))
    if mem is not None:
        mem.state = "active" if body.decision == "accepted" else "ignored"
    bump_catalog_generation(db)
    log_audit(db, "photo_relationship_review", "catalog_relationship", relation.id, user=admin,
              details={"decision": body.decision, "evidence_revision": relation.evidence_revision},
              ip_address=get_client_ip(request))
    return {"id": relation.id, "decision": relation.decision}


@router.get("/{group_id}")
def get_photo_group(
    group_id: str, request: Request, user: User = Depends(require_search), db: Session = Depends(get_db),
):
    return photo_group_detail(db, group_id, user, request)


@router.post("/{group_id}/favorite")
def toggle_photo_favorite(
    group_id: str, user: User = Depends(require_non_guest), db: Session = Depends(get_db),
):
    _visible_group(db, group_id, user)
    favorite = db.scalar(select(Favorite).where(Favorite.item_id == group_id, Favorite.user_id == user.id))
    if favorite is None:
        db.add(Favorite(item_id=group_id, asset_id=None, user_id=user.id, provenance="photo_group"))
    else:
        db.delete(favorite)
    db.commit()
    return {"is_favorite": favorite is None}


@router.post("/{group_id}/tags")
def add_photo_tag(
    group_id: str, body: PhotoTagRequest, user: User = Depends(require_non_guest), db: Session = Depends(get_db),
):
    _visible_group(db, group_id, user)
    slug = slugify(body.name)
    if not slug:
        raise HTTPException(status_code=422, detail="Tag name is empty")
    tag = db.scalar(select(Tag).where(Tag.slug == slug))
    if tag is None:
        tag = Tag(name=body.name.strip(), slug=slug)
        db.add(tag)
        db.flush()
    existing = db.scalar(select(AssetTag).where(AssetTag.item_id == group_id, AssetTag.tag_id == tag.id))
    if existing is None:
        db.add(AssetTag(item_id=group_id, asset_id=None, tag_id=tag.id, added_by=user.id, provenance="photo_group"))
        bump_catalog_generation(db)
    db.commit()
    return {"items": _group_tags(db, group_id)}


@router.delete("/{group_id}/tags/{tag_id}")
def remove_photo_tag(
    group_id: str, tag_id: str, user: User = Depends(require_non_guest), db: Session = Depends(get_db),
):
    _visible_group(db, group_id, user)
    link = db.scalar(select(AssetTag).where(AssetTag.item_id == group_id, AssetTag.tag_id == tag_id))
    if link is not None:
        db.delete(link)
        bump_catalog_generation(db)
        db.commit()
    return {"items": _group_tags(db, group_id)}


def _require_photo_collection(db: Session, user: User, group_id: str, collection_id: str) -> None:
    _visible_group(db, group_id, user)
    collection = db.get(Collection, collection_id)
    if collection is None or (
        collection.scope == "personal" and collection.owner_id != user.id and user.role != "admin"
    ):
        raise HTTPException(status_code=404, detail="Collection not found")
    require_shared_collection_for_guest(user, collection.scope)


@router.put("/{group_id}/collections/{collection_id}")
def add_photo_to_collection(
    group_id: str, collection_id: str, user: User = Depends(require_collection_editor), db: Session = Depends(get_db),
):
    _require_photo_collection(db, user, group_id, collection_id)
    db.execute(insert(CollectionAsset).values(
        collection_id=collection_id, item_id=group_id, added_by=user.id, provenance="photo_group",
    ).on_conflict_do_nothing(index_elements=[CollectionAsset.collection_id, CollectionAsset.item_id]))
    db.commit()
    return {"status": "added"}


@router.delete("/{group_id}/collections/{collection_id}")
def remove_photo_from_collection(
    group_id: str, collection_id: str, user: User = Depends(require_collection_editor), db: Session = Depends(get_db),
):
    _require_photo_collection(db, user, group_id, collection_id)
    db.execute(delete(CollectionAsset).where(
        CollectionAsset.item_id == group_id, CollectionAsset.collection_id == collection_id,
    ))
    db.commit()
    return {"status": "removed"}
