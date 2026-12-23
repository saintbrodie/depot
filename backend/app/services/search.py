"""Full-text FTS5 search engine, faceted filtering, and pluggable semantic search hook."""

from __future__ import annotations

import json
import re
from typing import Any, Protocol

from sqlalchemy import and_, asc, desc, func, or_, select, text
from sqlalchemy.orm import Session

from app.models.asset import Asset, AssetLink, AssetPreview, AssetVersion
from app.models.library import Library
from app.models.taxonomy import AssetNote, AssetTag, Category, CollectionAsset, Tag


class SemanticSearchProvider(Protocol):
    """Extension hook for Phase 4 local (Ollama) or external semantic vector search."""

    def is_enabled(self) -> bool: ...
    def search(self, db: Session, query: str, limit: int = 50) -> list[tuple[str, float]]: ...


class NoopSemanticProvider:
    def is_enabled(self) -> bool:
        return False

    def search(self, db: Session, query: str, limit: int = 50) -> list[tuple[str, float]]:
        return []


semantic_provider: SemanticSearchProvider = NoopSemanticProvider()


def sync_asset_fts(db: Session, asset_id: str) -> None:
    """Keep SQLite FTS5 row synchronized with asset metadata, tags, filenames, and public notes."""
    bind = db.get_bind()
    if bind.dialect.name != "sqlite":
        return

    asset = db.get(Asset, asset_id)
    db.execute(text("DELETE FROM assets_fts WHERE asset_id = :aid"), {"aid": asset_id})
    if asset is None:
        return

    cat_name = ""
    if asset.category_id:
        cat = db.get(Category, asset.category_id)
        if cat:
            cat_name = cat.name

    tags = db.scalars(
        select(Tag.name).join(AssetTag, AssetTag.tag_id == Tag.id).where(AssetTag.asset_id == asset_id)
    ).all()
    ver_names = db.scalars(select(AssetVersion.relative_path).where(AssetVersion.asset_id == asset_id)).all()
    team_notes = db.scalars(
        select(AssetNote.content).where(AssetNote.asset_id == asset_id, AssetNote.visibility == "team")
    ).all()

    tech = json.loads(asset.technical_metadata_json or "{}")
    tech_parts = [
        " ".join(json.loads(asset.ue_versions_json or "[]")),
        asset.package_format,
        str(tech.get("friendly_name") or ""),
        str(tech.get("marketplace_category") or ""),
        " ".join(tech.get("marketplace_tags") or []),
        " ".join(tech.get("modules") or []),
    ]

    db.execute(
        text(
            """
            INSERT INTO assets_fts (
                asset_id, title, original_name, description, publisher,
                category_name, subcategory, tags_text, filenames_text,
                technical_text, notes_text
            ) VALUES (
                :aid, :title, :original_name, :description, :publisher,
                :category_name, :subcategory, :tags_text, :filenames_text,
                :technical_text, :notes_text
            )
            """
        ),
        {
            "aid": asset.id,
            "title": asset.title or "",
            "original_name": asset.original_name or "",
            "description": asset.description or "",
            "publisher": asset.publisher or "",
            "category_name": cat_name,
            "subcategory": asset.subcategory or "",
            "tags_text": " ".join(tags),
            "filenames_text": " ".join([asset.relative_path, *ver_names]),
            "technical_text": " ".join(p for p in tech_parts if p),
            "notes_text": " ".join(team_notes),
        },
    )


def _build_fts_match_expr(raw_query: str) -> str:
    tokens = re.findall(r"[\w.+-]+", raw_query.strip(), flags=re.UNICODE)
    cleaned: list[str] = []
    for tok in tokens[:12]:
        safe = tok.replace('"', "")
        if len(safe) >= 1:
            cleaned.append(f'"{safe}"*')
    return " AND ".join(cleaned)


def search_assets(
    db: Session,
    *,
    q: str | None = None,
    library_id: str | None = None,
    category_slug: str | None = None,
    subcategory: str | None = None,
    tag_slugs: list[str] | None = None,
    publisher: str | None = None,
    ue_version: str | None = None,
    package_format: str | None = None,
    min_size: int | None = None,
    max_size: int | None = None,
    collection_id: str | None = None,
    availability: str | None = None,
    has_preview: bool | None = None,
    has_link: bool | None = None,
    favorites_user_id: str | None = None,
    sort: str = "relevance",
    page: int = 1,
    page_size: int = 36,
    include_facets: bool = True,
) -> dict[str, Any]:
    page = max(1, page)
    page_size = max(1, min(120, page_size))

    stmt = select(Asset)
    rank_map: dict[str, float] = {}

    # 1. Full-text search via FTS5 (BM25 ranked)
    if q and q.strip():
        fts_expr = _build_fts_match_expr(q)
        if fts_expr:
            rows = db.execute(
                text(
                    """
                    SELECT asset_id, bm25(assets_fts, 10.0, 6.0, 3.0, 4.0, 3.0, 2.0, 5.0, 3.0, 2.0, 1.0) AS score
                    FROM assets_fts
                    WHERE assets_fts MATCH :expr
                    ORDER BY score ASC
                    LIMIT 1000
                    """
                ),
                {"expr": fts_expr},
            ).all()
            rank_map = {r[0]: float(r[1]) for r in rows}

        # Optional semantic blend hook for Phase 4
        if semantic_provider.is_enabled():
            for aid, sim in semantic_provider.search(db, q, limit=100):
                rank_map[aid] = min(rank_map.get(aid, 0.0), -sim * 5.0)

        if not rank_map:
            return {
                "items": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
                "total_pages": 0,
                "facets": _compute_facets(db) if include_facets else {},
            }
        stmt = stmt.where(Asset.id.in_(list(rank_map.keys())))

    # 2. Facet filters
    conditions = []
    if library_id:
        conditions.append(Asset.library_id == library_id)
    if category_slug:
        cat = db.scalar(select(Category).where(Category.slug == category_slug))
        if cat:
            conditions.append(Asset.category_id == cat.id)
        else:
            conditions.append(Asset.category_id == "__none__")
    if subcategory:
        conditions.append(Asset.subcategory == subcategory)
    if publisher:
        conditions.append(Asset.publisher == publisher)
    if package_format:
        conditions.append(Asset.package_format == package_format)
    if availability:
        conditions.append(Asset.availability_status == availability)
    if ue_version:
        # Match JSON element exactly: "5.4"
        conditions.append(Asset.ue_versions_json.like(f'%"{ue_version}"%'))
    if min_size is not None:
        conditions.append(Asset.total_size_bytes >= min_size)
    if max_size is not None:
        conditions.append(Asset.total_size_bytes <= max_size)
    if tag_slugs:
        for tslug in tag_slugs:
            subq = (
                select(AssetTag.asset_id)
                .join(Tag, Tag.id == AssetTag.tag_id)
                .where(Tag.slug == tslug)
            )
            conditions.append(Asset.id.in_(subq))
    if collection_id:
        subq = select(CollectionAsset.asset_id).where(CollectionAsset.collection_id == collection_id)
        conditions.append(Asset.id.in_(subq))
    if favorites_user_id:
        from app.models.taxonomy import Favorite

        subq = select(Favorite.asset_id).where(Favorite.user_id == favorites_user_id)
        conditions.append(Asset.id.in_(subq))
    if has_preview is True:
        subq = select(AssetPreview.asset_id).where(AssetPreview.media_type == "image")
        conditions.append(Asset.id.in_(subq))
    elif has_preview is False:
        subq = select(AssetPreview.asset_id).where(AssetPreview.media_type == "image")
        conditions.append(~Asset.id.in_(subq))
    if has_link is True:
        subq = select(AssetLink.asset_id)
        conditions.append(Asset.id.in_(subq))
    elif has_link is False:
        subq = select(AssetLink.asset_id)
        conditions.append(~Asset.id.in_(subq))

    if conditions:
        stmt = stmt.where(and_(*conditions))

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0

    # 3. Sorting
    if sort == "relevance" and rank_map:
        matched_ids = list(db.scalars(stmt.with_only_columns(Asset.id)).all())
        matched_ids.sort(key=lambda aid: rank_map.get(aid, 0.0))
        start = (page - 1) * page_size
        page_ids = matched_ids[start : start + page_size]
        if page_ids:
            by_id = {a.id: a for a in db.scalars(select(Asset).where(Asset.id.in_(page_ids))).all()}
            items = [by_id[aid] for aid in page_ids if aid in by_id]
        else:
            items = []
    else:
        if sort == "name_asc":
            stmt = stmt.order_by(asc(func.lower(Asset.title)))
        elif sort == "name_desc":
            stmt = stmt.order_by(desc(func.lower(Asset.title)))
        elif sort == "size_desc":
            stmt = stmt.order_by(desc(Asset.total_size_bytes), asc(Asset.title))
        elif sort == "size_asc":
            stmt = stmt.order_by(asc(Asset.total_size_bytes), asc(Asset.title))
        elif sort == "popular":
            stmt = stmt.order_by(desc(Asset.download_count), desc(Asset.view_count), desc(Asset.indexed_at))
        elif sort == "modified_desc":
            stmt = stmt.order_by(desc(func.coalesce(Asset.source_mtime, 0)), desc(Asset.indexed_at))
        else:  # recent / default
            stmt = stmt.order_by(desc(Asset.indexed_at), asc(func.lower(Asset.title)))
        items = list(db.scalars(stmt.offset((page - 1) * page_size).limit(page_size)).all())

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size if total > 0 else 0,
        "facets": _compute_facets(db) if include_facets else {},
    }


def _compute_facets(db: Session) -> dict[str, Any]:
    cats = db.execute(
        select(Category.slug, Category.name, Category.color, func.count(Asset.id))
        .outerjoin(Asset, Asset.category_id == Category.id)
        .group_by(Category.id)
        .order_by(Category.sort_order, Category.name)
    ).all()

    fmts = db.execute(
        select(Asset.package_format, func.count(Asset.id))
        .group_by(Asset.package_format)
        .order_by(desc(func.count(Asset.id)))
    ).all()

    pubs = db.execute(
        select(Asset.publisher, func.count(Asset.id))
        .where(Asset.publisher.is_not(None), Asset.publisher != "")
        .group_by(Asset.publisher)
        .order_by(desc(func.count(Asset.id)))
        .limit(40)
    ).all()

    libs = db.execute(
        select(Library.id, Library.name, Library.health_status, func.count(Asset.id))
        .outerjoin(Asset, Asset.library_id == Library.id)
        .group_by(Library.id)
        .order_by(Library.name)
    ).all()

    tags = db.execute(
        select(Tag.slug, Tag.name, Tag.color, func.count(AssetTag.id))
        .join(AssetTag, AssetTag.tag_id == Tag.id)
        .group_by(Tag.id)
        .order_by(desc(func.count(AssetTag.id)), Tag.name)
        .limit(50)
    ).all()

    # Aggregate UE versions from JSON strings
    ver_counts: dict[str, int] = {}
    for (vjson,) in db.execute(select(Asset.ue_versions_json)).all():
        try:
            for v in json.loads(vjson or "[]"):
                ver_counts[v] = ver_counts.get(v, 0) + 1
        except Exception:
            continue

    def _ver_sort(pair: tuple[str, int]):
        try:
            a, b = pair[0].split(".")
            return (int(a), int(b))
        except Exception:
            return (0, 0)

    ue_versions = [
        {"value": v, "count": c}
        for v, c in sorted(ver_counts.items(), key=_ver_sort, reverse=True)
    ]

    return {
        "categories": [{"slug": s, "name": n, "color": col, "count": c} for s, n, col, c in cats],
        "formats": [{"value": f, "count": c} for f, c in fmts],
        "publishers": [{"value": p, "count": c} for p, c in pubs],
        "libraries": [{"id": lid, "name": n, "health_status": hs, "count": c} for lid, n, hs, c in libs],
        "tags": [{"slug": s, "name": n, "color": col, "count": c} for s, n, col, c in tags],
        "ue_versions": ue_versions,
    }
