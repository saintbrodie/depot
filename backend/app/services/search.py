"""Full-text FTS5 search engine, faceted filtering, and pluggable semantic search hook."""

from __future__ import annotations

import json
import os
import re
from pathlib import PurePosixPath
from typing import Any, Protocol

from sqlalchemy import and_, asc, case, column, desc, exists, func, literal_column, or_, select, table, text, true
from sqlalchemy.orm import Session, aliased, selectinload

from app.models.asset import Asset, AssetLink, AssetPreview, AssetVersion
from app.models.catalog import CatalogApplication, CatalogItem, CatalogOccurrence
from app.models.library import Library
from app.models.photography import PhotoCollection, PhotoFavorite, PhotoLink, PhotoTag
from app.models.taxonomy import AssetNote, AssetTag, Category, CollectionAsset, Tag
from app.services.catalog_access import (
    Operation, _library_case_sensitive_sql, asset_access, library_access, occurrence_access,
)


def _folder_prefix_filter(folder: str, library_model=None, *, recursive: bool = True):
    """Indexable prefix match respecting per-library case sensitivity and optional direct-only mode."""
    prefix_ci = folder.lower() + "/"
    prefix_hi = folder.lower() + "0"
    prefix_cs = folder + "/"
    lower_rel = func.lower(Asset.relative_path)
    ci_range = and_(lower_rel >= prefix_ci, lower_rel < prefix_hi)
    cs_exact = func.substr(Asset.relative_path, 1, len(prefix_cs)) == prefix_cs
    if library_model is not None:
        base = and_(ci_range, or_(~_library_case_sensitive_sql(library_model), cs_exact))
    else:
        lib_q = aliased(Library)
        base = and_(
            ci_range,
            exists(
                select(1)
                .select_from(lib_q)
                .where(
                    lib_q.id == Asset.library_id,
                    or_(~_library_case_sensitive_sql(lib_q), cs_exact),
                )
                .correlate(Asset)
            ),
        )
    if recursive:
        return base
    # Direct children only: no additional '/' after `folder/`
    remainder = func.substr(Asset.relative_path, len(prefix_cs) + 1)
    return and_(base, func.instr(remainder, "/") == 0)
from app.services.photo_groups import photo_membership
from app.services.photography import CAMERA_JPEGS, RAW_FORMATS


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


def _asset_summary_eager_options():
    return (
        selectinload(Asset.library),
        selectinload(Asset.category),
        selectinload(Asset.previews),
        selectinload(Asset.versions),
        selectinload(Asset.links),
        selectinload(Asset.asset_tags).selectinload(AssetTag.tag),
    )


def _rollup_folder_counts(rel_paths) -> list[dict[str, Any]]:
    """Fast O(N + U*depth) folder prefix counts using leaf aggregation instead of PurePosixPath."""
    leaf_counts: dict[str, int] = {}
    for (rel_path,) in rel_paths:
        if not rel_path:
            continue
        pos = rel_path.rfind("/")
        if pos <= 0:
            continue
        parent = rel_path[:pos]
        leaf_counts[parent] = leaf_counts.get(parent, 0) + 1
    folder_counts: dict[str, int] = {}
    for parent, cnt in leaf_counts.items():
        cur = parent
        while cur:
            folder_counts[cur] = folder_counts.get(cur, 0) + cnt
            pos = cur.rfind("/")
            if pos <= 0:
                break
            cur = cur[:pos]
    return [
        {"value": prefix, "count": cnt}
        for prefix, cnt in sorted(folder_counts.items(), key=lambda item: item[0].casefold())[:100]
    ]


def sync_asset_fts(
    db: Session,
    asset_id: str,
    *,
    is_new: bool = False,
    asset: Asset | None = None,
    cat_name: str | None = None,
    version_paths: list[str] | None = None,
) -> None:
    """Keep SQLite FTS5 row synchronized with O(log N) rowid-aligned updates."""
    bind = db.get_bind()
    if bind.dialect.name != "sqlite":
        return

    if asset is None:
        asset = db.get(Asset, asset_id)

    asset_rowid = (
        db.execute(text("SELECT rowid FROM assets WHERE id = :aid"), {"aid": asset_id}).scalar()
        if asset is not None
        else None
    )

    if not is_new:
        deleted_via_rowid = False
        if asset_rowid is not None:
            matched = db.execute(
                text("SELECT rowid FROM assets_fts WHERE rowid = :rid AND asset_id = :aid"),
                {"rid": asset_rowid, "aid": asset_id},
            ).scalar()
            if matched is not None:
                db.execute(text("DELETE FROM assets_fts WHERE rowid = :rid"), {"rid": asset_rowid})
                deleted_via_rowid = True
        if not deleted_via_rowid:
            db.execute(text("DELETE FROM assets_fts WHERE asset_id = :aid"), {"aid": asset_id})

    if asset is None:
        return

    if cat_name is None:
        cat_name = ""
        if asset.category_id:
            cat = db.get(Category, asset.category_id)
            if cat:
                cat_name = cat.name

    if is_new:
        tags: list[str] = []
        ver_names = version_paths if version_paths is not None else []
        team_notes: list[str] = []
    else:
        tags = list(
            db.scalars(
                select(Tag.name).join(AssetTag, AssetTag.tag_id == Tag.id).where(AssetTag.asset_id == asset_id)
            ).all()
        )
        ver_names = (
            version_paths
            if version_paths is not None
            else list(db.scalars(select(AssetVersion.relative_path).where(AssetVersion.asset_id == asset_id)).all())
        )
        team_notes = list(
            db.scalars(
                select(AssetNote.content).where(AssetNote.asset_id == asset_id, AssetNote.visibility == "team")
            ).all()
        )

    tech = json.loads(asset.technical_metadata_json or "{}")
    creative = tech.get("creative", {})
    media = tech.get("media", {}) if isinstance(tech.get("media"), dict) else {}
    tech_parts = [
        " ".join(json.loads(asset.ue_versions_json or "[]")),
        asset.package_format,
        str(tech.get("friendly_name") or ""),
        str(tech.get("marketplace_category") or ""),
        " ".join(tech.get("marketplace_tags") or []),
        " ".join(tech.get("modules") or []),
        creative.get("kind", ""),
        " ".join(creative.get("applications", [])),
        str(media.get("video_codec") or ""),
        str(media.get("audio_codec") or ""),
        str(media.get("font_family") or ""),
        str(media.get("map_role") or ""),
        str(media.get("title") or ""),
        str(media.get("text_excerpt") or "")[:1000],
    ]

    use_rowid = False
    if asset_rowid is not None:
        occupied = db.execute(
            text("SELECT 1 FROM assets_fts WHERE rowid = :rid"), {"rid": asset_rowid}
        ).scalar()
        use_rowid = occupied is None

    params = {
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
    }

    if use_rowid:
        params["rid"] = asset_rowid
        db.execute(
            text(
                """
                INSERT INTO assets_fts (
                    rowid, asset_id, title, original_name, description, publisher,
                    category_name, subcategory, tags_text, filenames_text,
                    technical_text, notes_text
                ) VALUES (
                    :rid, :aid, :title, :original_name, :description, :publisher,
                    :category_name, :subcategory, :tags_text, :filenames_text,
                    :technical_text, :notes_text
                )
                """
            ),
            params,
        )
    else:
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
            params,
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
    kind: str | None = None,
    application: str | None = None,
    folder: str | None = None,
    folder_recursive: bool = True,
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
    viewer_id: str | None = None,
    previews_allowed: bool = True,
    group_photos: bool = False,
    mode: str = "keyword",
) -> dict[str, Any]:
    page = max(1, page)
    page_size = max(1, min(120, page_size))

    stmt = select(Asset)
    rank_map: dict[str, float] = {}

    conditions = []
    if viewer_id is not None:
        conditions.append(asset_access(viewer_id))
    has_photo_links = (
        viewer_id is not None
        and group_photos
        and db.scalar(select(PhotoLink.group_id).limit(1)) is not None
    )
    has_photo_sidecars = (
        viewer_id is not None
        and group_photos
        and not package_format
        and db.scalar(
            select(CatalogItem.id).where(CatalogItem.kind == "photo_sidecar").limit(1)
        ) is not None
    )
    membership = photo_membership(viewer_id).cte("photo_membership_cte") if has_photo_links else None
    if library_id:
        conditions.append(Asset.library_id == library_id)
    if kind:
        conditions.append(Asset.id.in_(select(CatalogItem.asset_id).where(CatalogItem.kind == kind)))
    if application:
        conditions.append(Asset.id.in_(select(CatalogApplication.item_id).where(
            CatalogApplication.application == application,
        )))
    if folder:
        conditions.append(_folder_prefix_filter(folder, recursive=folder_recursive))
    elif not folder_recursive:
        # Root level only in Explorer/Bridge folder view: no '/' in relative_path
        conditions.append(func.instr(Asset.relative_path, "/") == 0)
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
        family = {"raw": RAW_FORMATS, "jpeg": CAMERA_JPEGS}.get(package_format) if group_photos else None
        conditions.append(Asset.package_format.in_(family) if family else Asset.package_format == package_format)
    elif has_photo_sidecars:
        conditions.append(~Asset.id.in_(select(CatalogItem.asset_id).where(
            CatalogItem.kind == "photo_sidecar", CatalogItem.asset_id.is_not(None),
        )))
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
                .where(Tag.slug == tslug, AssetTag.asset_id.is_not(None))
            )
            direct = Asset.id.in_(subq)
            if membership is not None:
                shared = (
                    select(membership.c.asset_id)
                    .join(AssetTag, AssetTag.item_id == membership.c.group_id)
                    .join(Tag, Tag.id == AssetTag.tag_id)
                    .where(Tag.slug == tslug)
                )
                direct = or_(direct, Asset.id.in_(shared))
            conditions.append(direct)
    if collection_id:
        subq = select(CollectionAsset.asset_id).where(
            CollectionAsset.collection_id == collection_id, CollectionAsset.asset_id.is_not(None),
        )
        direct = Asset.id.in_(subq)
        if membership is not None:
            shared = select(membership.c.asset_id).join(
                CollectionAsset, CollectionAsset.item_id == membership.c.group_id,
            )
            direct = or_(direct, Asset.id.in_(shared.where(CollectionAsset.collection_id == collection_id)))
        conditions.append(direct)
    if favorites_user_id:
        from app.models.taxonomy import Favorite

        subq = select(Favorite.asset_id).where(
            Favorite.user_id == favorites_user_id, Favorite.asset_id.is_not(None),
        )
        direct = Asset.id.in_(subq)
        if membership is not None:
            shared = select(membership.c.asset_id).join(
                Favorite, Favorite.item_id == membership.c.group_id,
            )
            direct = or_(direct, Asset.id.in_(shared.where(Favorite.user_id == favorites_user_id)))
        conditions.append(direct)
    if has_preview is not None:
        has_visible_preview = and_(
            previews_allowed,
            asset_access(viewer_id, Operation.PREVIEW) if viewer_id is not None else true(),
            Asset.id.in_(select(AssetPreview.asset_id).where(AssetPreview.media_type == "image")),
        )
        conditions.append(has_visible_preview if has_preview else ~has_visible_preview)
    if has_link is True:
        subq = select(AssetLink.asset_id)
        conditions.append(Asset.id.in_(subq))
    elif has_link is False:
        subq = select(AssetLink.asset_id)
        conditions.append(~Asset.id.in_(subq))

    if conditions:
        stmt = stmt.where(and_(*conditions))

    # Restrict candidates before the FTS limit so hidden or unrelated hits cannot crowd out visible results.
    search_mode_actual = "keyword"
    fallback_reason: str | None = None
    retrieval_evidence: dict[str, dict[str, Any]] = {}
    if q and q.strip():
        eligible = stmt.with_only_columns(Asset.id)
        fts_expr = _build_fts_match_expr(q)
        keyword_ranked: list[str] = []
        if fts_expr:
            fts = table("assets_fts", column("asset_id"))
            score = literal_column("bm25(assets_fts, 10.0, 6.0, 3.0, 4.0, 3.0, 2.0, 5.0, 3.0, 2.0, 1.0)")
            rows = db.execute(
                select(fts.c.asset_id, score)
                .where(text("assets_fts MATCH :expr").bindparams(expr=fts_expr), fts.c.asset_id.in_(eligible))
                .order_by(score, fts.c.asset_id)
                .limit(1000)
            ).all()
            keyword_ranked = [row[0] for row in rows]
            rank_map = {row[0]: float(row[1]) for row in rows}
        if semantic_provider.is_enabled():
            candidates = dict(semantic_provider.search(db, q, limit=100))
            for aid in db.scalars(eligible.where(Asset.id.in_(candidates))):
                rank_map[aid] = min(rank_map.get(aid, 0.0), -candidates[aid] * 5.0)
                if aid not in keyword_ranked:
                    keyword_ranked.append(aid)

        # Opt-in retrieval-only observations (strictly off by default per library policy)
        from app.services.retrieval import (
            find_active_host_for_op,
            reciprocal_rank_fusion,
            search_compatible_vectors,
            search_unreviewed_observations,
        )
        eligible_ids = set(db.scalars(eligible).all())
        obs_hits = search_unreviewed_observations(db, q, eligible_ids)
        if obs_hits:
            retrieval_evidence.update(obs_hits)
            for aid in obs_hits:
                if aid not in rank_map:
                    rank_map[aid] = 0.0
                    keyword_ranked.append(aid)

        if mode in {"semantic", "hybrid"}:
            from app.services.inference import library_ai_policy

            scope_allows_embed = True
            if library_id:
                scope_allows_embed, _ = library_ai_policy(db, library_id)
            else:
                from app.models.ai import AiLibraryPolicy

                scope_allows_embed = (
                    db.scalar(
                        select(AiLibraryPolicy.library_id)
                        .where(AiLibraryPolicy.allow_inference.is_(True))
                        .limit(1)
                    )
                    is not None
                )
            active_host = find_active_host_for_op(db, "text_embed") if scope_allows_embed else None
            if not scope_allows_embed:
                fallback_reason = "inference_disabled_for_scope"
            elif active_host is None:
                fallback_reason = "embedding_provider_unavailable"
            else:
                from app.config import get_settings
                from app.services.inference_adapters import (
                    InferencePolicyError,
                    InferenceUnavailableError,
                    get_adapter,
                )
                host, model = active_host
                try:
                    query_vec = get_adapter(host.provider).embed_text(
                        host.endpoint_url, model, q.strip(),
                        timeout=float(host.timeout_seconds), secret_ref=host.secret_ref,
                    )
                    sem_hits = search_compatible_vectors(
                        db, query_vec,
                        modality="text", provider=host.provider, model=model,
                        model_revision="default", eligible_ids=eligible_ids, limit=200,
                    )
                    sem_ranked = [aid for aid, _ in sem_hits]
                    if mode == "semantic":
                        rank_map = {aid: -score for aid, score in sem_hits}
                        search_mode_actual = "semantic"
                    else:
                        fused = reciprocal_rank_fusion([keyword_ranked, sem_ranked], k=get_settings().rrf_k)
                        rank_map = {aid: -score for aid, score in fused}
                        search_mode_actual = "hybrid"
                except (InferencePolicyError, InferenceUnavailableError):
                    fallback_reason = "embedding_provider_unavailable"
        stmt = stmt.where(Asset.id.in_(rank_map))

    if membership is not None:
        items, group_ids, matches, total = _grouped_page(db, stmt, membership, sort, rank_map, page, page_size)
        return {
            "items": items, "photo_group_ids": group_ids, "photo_group_matches": matches,
            "total": total, "page": page, "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
            "facets": _compute_facets(db, viewer_id, group_photos=True, library_id=library_id) if include_facets else {},
            "search_mode_actual": search_mode_actual,
            "fallback_reason": fallback_reason,
            "retrieval_evidence": retrieval_evidence,
        }

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0

    # 3. Sorting
    eager = _asset_summary_eager_options()
    if sort == "relevance" and rank_map:
        matched_ids = list(db.scalars(stmt.with_only_columns(Asset.id)).all())
        matched_ids.sort(key=lambda aid: (rank_map.get(aid, 0.0), aid))
        start = (page - 1) * page_size
        page_ids = matched_ids[start : start + page_size]
        if page_ids:
            by_id = {
                a.id: a
                for a in db.scalars(select(Asset).options(*eager).where(Asset.id.in_(page_ids))).all()
            }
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
        items = list(db.scalars(stmt.options(*eager).offset((page - 1) * page_size).limit(page_size)).all())

    return {
        "items": items,
        "photo_group_ids": {},
        "photo_group_matches": {},
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size if total > 0 else 0,
        "facets": _compute_facets(db, viewer_id, group_photos=group_photos, library_id=library_id) if include_facets else {},
        "search_mode_actual": search_mode_actual,
        "fallback_reason": fallback_reason,
        "retrieval_evidence": retrieval_evidence,
    }


def _grouped_page(db, stmt, membership, sort, rank_map, page, page_size):
    # An ambiguous file cannot collapse results across multiple groups.
    eligible_members = select(
        membership.c.asset_id, func.min(membership.c.group_id).label("group_id"),
    ).group_by(membership.c.asset_id).having(func.count(func.distinct(membership.c.group_id)) == 1).subquery()
    group = eligible_members.c.group_id
    title = func.lower(Asset.title)
    sort_keys = {
        "name_asc": ((title, False),),
        "name_desc": ((title, True),),
        "size_desc": ((Asset.total_size_bytes, True), (title, False)),
        "size_asc": ((Asset.total_size_bytes, False), (title, False)),
        "popular": ((Asset.download_count, True), (Asset.view_count, True), (Asset.indexed_at, True)),
        "modified_desc": ((func.coalesce(Asset.source_mtime, 0), True), (Asset.indexed_at, True)),
    }
    keys = ((case(rank_map, value=Asset.id, else_=0), False),) if sort == "relevance" and rank_map else sort_keys.get(
        sort, ((Asset.indexed_at, True), (title, False)),
    )
    keys = (*keys, (Asset.id, False))
    projected = [field.label(f"sort_{idx}") for idx, (field, _) in enumerate(keys)]
    ranked = (
        stmt.outerjoin(eligible_members, eligible_members.c.asset_id == Asset.id)
        .with_only_columns(
            Asset.id.label("asset_id"), group, *projected,
            func.row_number().over(
                partition_by=func.coalesce(group, Asset.id),
                order_by=[desc(field) if reverse else asc(field) for field, reverse in keys],
            ).label("row_number"),
        )
    ).subquery()
    winning = select(ranked).where(ranked.c.row_number == 1)
    total = db.scalar(select(func.count()).select_from(winning.subquery())) or 0
    order = [desc(ranked.c[f"sort_{idx}"]) if reverse else asc(ranked.c[f"sort_{idx}"])
             for idx, (_, reverse) in enumerate(keys)]
    rows = db.execute(winning.order_by(*order).offset((page - 1) * page_size).limit(page_size)).all()
    page_ids = [row.asset_id for row in rows]
    assets = (
        {
            a.id: a
            for a in db.scalars(
                select(Asset).options(*_asset_summary_eager_options()).where(Asset.id.in_(page_ids))
            )
        }
        if page_ids
        else {}
    )
    ids = {row.asset_id: row.group_id for row in rows if row.group_id}
    matches: dict[str, list[str]] = {}
    if ids:
        for member, group_id in db.execute(
            select(ranked.c.asset_id, ranked.c.group_id).where(ranked.c.group_id.in_(ids.values()))
            .order_by(ranked.c.asset_id)
        ):
            matches.setdefault(group_id, []).append(member)
    return [assets[row.asset_id] for row in rows], ids, matches, total


def search_components(
    db: Session,
    *,
    q: str | None = None,
    library_id: str | None = None,
    folder: str | None = None,
    kind: str | None = None,
    package_format: str | None = None,
    application: str | None = None,
    page: int = 1,
    page_size: int = 36,
    viewer_id: str | None = None,
) -> dict[str, Any]:
    """Search independently addressable archive components with container and member rights enforced."""
    page = max(1, page)
    page_size = max(1, min(120, page_size))

    stmt = (
        select(CatalogOccurrence, CatalogItem, Asset, Library)
        .join(CatalogItem, CatalogItem.id == CatalogOccurrence.item_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .join(Library, Library.id == Asset.library_id)
        .where(
            CatalogOccurrence.member_key != "",
            Asset.availability_status != "missing",
        )
    )
    if viewer_id is not None:
        stmt = stmt.where(
            asset_access(viewer_id, Operation.SEARCH),
            occurrence_access(CatalogOccurrence, Operation.SEARCH),
        )
    if library_id:
        stmt = stmt.where(Asset.library_id == library_id)
    if folder:
        stmt = stmt.where(_folder_prefix_filter(folder, Library))
    if kind:
        stmt = stmt.where(CatalogItem.kind == kind)
    if package_format:
        stmt = stmt.where(CatalogItem.format == package_format)
    if application:
        stmt = stmt.where(CatalogItem.id.in_(select(CatalogApplication.item_id).where(
            CatalogApplication.application == application,
        )))
    if q and q.strip():
        tokens = re.findall(r"[\w.+-]+", q.strip(), flags=re.UNICODE)[:12]
        for tok in tokens:
            pattern = f"%{tok.lower()}%"
            stmt = stmt.where(or_(
                func.lower(CatalogOccurrence.member_key).like(pattern),
                func.lower(Asset.title).like(pattern),
                func.lower(Asset.relative_path).like(pattern),
                func.lower(CatalogItem.kind).like(pattern),
                func.lower(CatalogItem.format).like(pattern),
            ))

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(
        stmt.order_by(asc(Asset.relative_path), asc(CatalogOccurrence.member_key), asc(CatalogOccurrence.id))
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "rows": rows,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size if total > 0 else 0,
    }


def _compute_facets(
    db: Session,
    viewer_id: str | None = None,
    *,
    group_photos: bool = False,
    library_id: str | None = None,
) -> dict[str, Any]:
    visible = asset_access(viewer_id) if viewer_id is not None else true()
    scoped_visible = and_(visible, Asset.library_id == library_id) if library_id else visible
    visible_library = library_access(Library.id, viewer_id) if viewer_id is not None else true()

    def _ver_sort(pair: tuple[str, int]):
        try:
            a, b = pair[0].split(".")
            return (int(a), int(b))
        except Exception:
            return (0, 0)

    has_photo_links = (
        group_photos
        and viewer_id is not None
        and db.scalar(select(PhotoLink.group_id).limit(1)) is not None
    )

    if not has_photo_links:
        has_sidecars = (
            group_photos
            and viewer_id is not None
            and db.scalar(
                select(CatalogItem.id).where(CatalogItem.kind == "photo_sidecar").limit(1)
            ) is not None
        )
        no_sidecar = (
            ~Asset.id.in_(
                select(CatalogItem.asset_id).where(
                    CatalogItem.kind == "photo_sidecar", CatalogItem.asset_id.is_not(None),
                )
            )
            if has_sidecars
            else true()
        )
        card_visible = and_(visible, no_sidecar) if has_sidecars else visible
        card_scoped = and_(scoped_visible, no_sidecar) if has_sidecars else scoped_visible

        cat_counts = dict(
            db.execute(
                select(Asset.category_id, func.count(Asset.id))
                .where(card_scoped, Asset.category_id.is_not(None))
                .group_by(Asset.category_id)
            ).all()
        )
        cats = [
            {"slug": slug, "name": name, "color": color, "count": cat_counts.get(cid, 0)}
            for cid, slug, name, color in db.execute(
                select(Category.id, Category.slug, Category.name, Category.color)
                .order_by(Category.sort_order, Category.name)
            ).all()
        ]
        lib_counts = dict(
            db.execute(
                select(Asset.library_id, func.count(Asset.id))
                .where(card_visible)
                .group_by(Asset.library_id)
            ).all()
        )
        libs = [
            {"id": lid, "name": name, "health_status": hs, "count": lib_counts.get(lid, 0)}
            for lid, name, hs in db.execute(
                select(Library.id, Library.name, Library.health_status)
                .where(visible_library)
                .order_by(Library.name)
            ).all()
        ]
        fmts = db.execute(
            select(Asset.package_format, func.count(Asset.id))
            .where(scoped_visible, Asset.package_format.is_not(None))
            .group_by(Asset.package_format)
            .order_by(desc(func.count(Asset.id)), Asset.package_format)
        ).all()
        formats = [{"value": f, "count": c} for f, c in fmts]
        if group_photos and (raw_count := sum(c for f, c in fmts if f in RAW_FORMATS)):
            formats.insert(0, {"value": "raw", "count": raw_count})

        publishers = [
            {"value": p, "count": c}
            for p, c in db.execute(
                select(Asset.publisher, func.count(Asset.id))
                .where(scoped_visible, Asset.publisher.is_not(None), Asset.publisher != "")
                .group_by(Asset.publisher)
                .order_by(desc(func.count(Asset.id)), Asset.publisher)
                .limit(40)
            ).all()
        ]

        ver_counts: dict[str, int] = {}
        for (vjson,) in db.execute(
            select(Asset.ue_versions_json).where(
                scoped_visible,
                Asset.ue_versions_json != "[]",
                Asset.ue_versions_json != "",
            )
        ).all():
            try:
                for v in json.loads(vjson):
                    ver_counts[v] = ver_counts.get(v, 0) + 1
            except Exception:
                pass
        ue_versions = [
            {"value": v, "count": c}
            for v, c in sorted(ver_counts.items(), key=_ver_sort, reverse=True)
        ]

        has_any_visible = bool(fmts)
        if has_any_visible:
            folders = _rollup_folder_counts(
                db.execute(
                    select(Asset.relative_path).where(
                        card_scoped,
                        func.instr(Asset.relative_path, "/") > 0,
                    )
                ).all()
            )
            tags = [
                {"slug": slug, "name": name, "color": color, "count": cnt}
                for slug, name, color, cnt in db.execute(
                    select(Tag.slug, Tag.name, Tag.color, func.count(AssetTag.id))
                    .join(AssetTag, AssetTag.tag_id == Tag.id)
                    .join(Asset, Asset.id == AssetTag.asset_id)
                    .where(scoped_visible)
                    .group_by(Tag.id)
                    .order_by(desc(func.count(AssetTag.id)), Tag.name)
                    .limit(50)
                ).all()
            ]
            kinds = [
                {"value": kind, "count": cnt}
                for kind, cnt in db.execute(
                    select(CatalogItem.kind, func.count(CatalogItem.asset_id))
                    .join(Asset, Asset.id == CatalogItem.asset_id)
                    .where(card_scoped)
                    .group_by(CatalogItem.kind)
                    .order_by(CatalogItem.kind)
                ).all()
            ]
            applications = [
                {"value": name, "count": cnt}
                for name, cnt in db.execute(
                    select(CatalogApplication.application, func.count(func.distinct(CatalogApplication.item_id)))
                    .join(Asset, Asset.id == CatalogApplication.item_id)
                    .where(card_scoped)
                    .group_by(CatalogApplication.application)
                    .order_by(CatalogApplication.application)
                ).all()
            ]
        else:
            folders = []
            tags = []
            kinds = []
            applications = []

        return {
            "categories": cats,
            "formats": formats,
            "kinds": kinds,
            "applications": applications,
            "folders": folders,
            "publishers": publishers,
            "libraries": libs,
            "tags": tags,
            "ue_versions": ue_versions,
        }

    category_counts = (
        select(Category.slug, Category.name, Category.color, func.count(Asset.id))
        .outerjoin(Asset, and_(Asset.category_id == Category.id, scoped_visible))
        .group_by(Category.id)
        .order_by(Category.sort_order, Category.name)
    )
    library_counts = (
        select(Library.id, Library.name, Library.health_status, func.count(Asset.id))
        .outerjoin(Asset, and_(Asset.library_id == Library.id, visible))
        .where(visible_library)
        .group_by(Library.id)
        .order_by(Library.name)
    )
    membership = photo_membership(viewer_id).cte("facet_photo_membership") if viewer_id is not None else None
    facet_cards = select(Asset.id.label("asset_id"), Asset.id.label("card_id")).where(scoped_visible).subquery()
    if membership is not None:
        accepted = select(
            membership.c.asset_id, func.min(membership.c.group_id).label("group_id"),
        ).group_by(membership.c.asset_id).having(func.count(func.distinct(membership.c.group_id)) == 1).subquery()
        cards = (
            select(Asset.id.label("asset_id"), func.coalesce(accepted.c.group_id, Asset.id).label("card_id"))
            .outerjoin(accepted, accepted.c.asset_id == Asset.id)
            .where(scoped_visible, ~Asset.id.in_(select(CatalogItem.asset_id).where(
                CatalogItem.kind == "photo_sidecar", CatalogItem.asset_id.is_not(None),
            )))
        ).subquery()
        count = func.count(func.distinct(cards.c.card_id))
        facet_cards = cards
        category_counts = category_counts.outerjoin(cards, cards.c.asset_id == Asset.id).with_only_columns(
            Category.slug, Category.name, Category.color, count,
        )
        all_cards = (
            select(Asset.id.label("asset_id"), func.coalesce(accepted.c.group_id, Asset.id).label("card_id"))
            .outerjoin(accepted, accepted.c.asset_id == Asset.id)
            .where(visible, ~Asset.id.in_(select(CatalogItem.asset_id).where(
                CatalogItem.kind == "photo_sidecar", CatalogItem.asset_id.is_not(None),
            )))
        ).subquery()
        library_counts = library_counts.outerjoin(all_cards, all_cards.c.asset_id == Asset.id).with_only_columns(
            Library.id, Library.name, Library.health_status, func.count(func.distinct(all_cards.c.card_id)),
        )
    cats = db.execute(category_counts).all()

    fmts = db.execute(
        select(Asset.package_format, func.count(Asset.id))
        .where(scoped_visible)
        .group_by(Asset.package_format)
        .order_by(desc(func.count(Asset.id)))
    ).all()

    pubs = db.execute(
        select(Asset.publisher, func.count(Asset.id))
        .where(Asset.publisher.is_not(None), Asset.publisher != "", scoped_visible)
        .group_by(Asset.publisher)
        .order_by(desc(func.count(Asset.id)))
        .limit(40)
    ).all()

    libs = db.execute(library_counts).all()

    tags = db.execute(
        select(Tag.slug, Tag.name, Tag.color, func.count(AssetTag.id))
        .join(AssetTag, AssetTag.tag_id == Tag.id)
        .join(Asset, Asset.id == AssetTag.asset_id)
        .where(scoped_visible)
        .group_by(Tag.id)
        .order_by(desc(func.count(AssetTag.id)), Tag.name)
        .limit(50)
    ).all()
    if membership is not None:
        visible_groups = (
            select(membership.c.group_id)
            .join(Asset, Asset.id == membership.c.asset_id)
            .where(scoped_visible)
        )
        shared_tags = db.execute(
            select(Tag.slug, Tag.name, Tag.color, func.count(func.distinct(AssetTag.item_id)))
            .join(AssetTag, AssetTag.tag_id == Tag.id)
            .where(AssetTag.asset_id.is_(None), AssetTag.item_id.in_(visible_groups))
            .group_by(Tag.id)
        ).all()
        merged = {slug: (name, color, count) for slug, name, color, count in tags}
        for slug, name, color, count in shared_tags:
            merged[slug] = (name, color, merged.get(slug, (name, color, 0))[2] + count)
        tags = [(slug, *values) for slug, values in sorted(merged.items(), key=lambda item: (-item[1][2], item[1][0]))[:50]]

    # Aggregate UE versions from JSON strings (only rows with non-empty versions)
    ver_counts = {}
    for (vjson,) in db.execute(
        select(Asset.ue_versions_json).where(
            scoped_visible,
            Asset.ue_versions_json != "[]",
            Asset.ue_versions_json != "",
        )
    ).all():
        try:
            for v in json.loads(vjson or "[]"):
                ver_counts[v] = ver_counts.get(v, 0) + 1
        except Exception:
            continue

    ue_versions = [
        {"value": v, "count": c}
        for v, c in sorted(ver_counts.items(), key=_ver_sort, reverse=True)
    ]

    formats = [{"value": f, "count": c} for f, c in fmts]
    if raw_count := sum(count for fmt, count in fmts if fmt in RAW_FORMATS):
        formats.insert(0, {"value": "raw", "count": raw_count})
    unique_cards = func.count(func.distinct(facet_cards.c.card_id))
    kinds = db.execute(select(CatalogItem.kind, unique_cards)
                       .join(facet_cards, facet_cards.c.asset_id == CatalogItem.asset_id)
                       .group_by(CatalogItem.kind).order_by(CatalogItem.kind)).all()
    applications = db.execute(select(CatalogApplication.application, unique_cards)
                              .join(facet_cards, facet_cards.c.asset_id == CatalogApplication.item_id)
                              .group_by(CatalogApplication.application).order_by(CatalogApplication.application)).all()
    folder_cards: dict[str, set[str]] = {}
    for rel_path, card_id in db.execute(
        select(Asset.relative_path, facet_cards.c.card_id)
        .join(facet_cards, facet_cards.c.asset_id == Asset.id)
        .where(func.instr(Asset.relative_path, "/") > 0)
    ).all():
        if not rel_path:
            continue
        pos = rel_path.rfind("/")
        while pos > 0:
            prefix = rel_path[:pos]
            folder_cards.setdefault(prefix, set()).add(card_id)
            pos = rel_path.rfind("/", 0, pos)
    folders = [
        {"value": prefix, "count": len(cards)}
        for prefix, cards in sorted(folder_cards.items(), key=lambda item: item[0].casefold())[:100]
    ]
    return {
        "categories": [{"slug": s, "name": n, "color": col, "count": c} for s, n, col, c in cats],
        "formats": formats,
        "kinds": [{"value": kind, "count": count} for kind, count in kinds],
        "applications": [{"value": name, "count": count} for name, count in applications],
        "folders": folders,
        "publishers": [{"value": p, "count": c} for p, c in pubs],
        "libraries": [{"id": lid, "name": n, "health_status": hs, "count": c} for lid, n, hs, c in libs],
        "tags": [{"slug": s, "name": n, "color": col, "count": c} for s, n, col, c in tags],
        "ue_versions": ue_versions,
    }
