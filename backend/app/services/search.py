"""Full-text FTS5 search engine, faceted filtering, and pluggable semantic search hook."""

from __future__ import annotations

import base64
import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import os
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any, Protocol

from sqlalchemy import Select, and_, asc, case, column, desc, exists, func, literal, literal_column, or_, select, table, text, true
from sqlalchemy.orm import Session, aliased, selectinload

from app.models.asset import Asset, AssetLink, AssetPreview, AssetVersion
from app.models.catalog import (
    CatalogApplication,
    CatalogGroup,
    CatalogItem,
    CatalogMembership,
    CatalogOccurrence,
    CatalogProduct,
    CatalogProductChild,
    CatalogProductSource,
)
from app.models.library import Library
from app.models.photography import PhotoCollection, PhotoFavorite, PhotoLink, PhotoTag
from app.models.taxonomy import AssetNote, AssetTag, Category, CollectionAsset, Favorite, Tag
from app.services.library_sets import member_scope
from app.services.catalog_access import (
    Operation, _library_case_sensitive_sql, asset_access, bulk_search_access, library_access, occurrence_access, permission_revision,
)


class CursorMismatchError(ValueError):
    """Raised when a search cursor does not match the current filters, principal, policy, mode, or generation."""


@dataclass(frozen=True)
class _VirtualSearchHit:
    id: str
    library_id: str
    title: str
    package_format: str
    kind: str
    relative_path: str
    indexed_at: datetime | None
    source_mtime: float | None
    total_size_bytes: int
    member_asset_ids: tuple[str, ...]
    view_count: int = 0
    download_count: int = 0


_FILENAME_EXT_RE = re.compile(r"^[\w .()/+@-]+\.[A-Za-z0-9]{2,8}$")
_PIXELS_RE = re.compile(r"(?<!\w)([1-9]\d{0,4})(?:\s*[x×]\s*([1-9]\d{0,4})\b|\s*(?:px|pixels?)\b)", re.IGNORECASE)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_PRODUCT_PHRASE_TOKENS = frozenset({
    "pack", "packs", "collection", "collections", "kit", "kits", "environment", "environments",
    "project", "projects", "template", "templates", "bundle", "bundles", "materials", "library",
})
_COMPONENT_NOUN_TOKENS = frozenset({
    "texture", "textures", "roughness", "normal", "albedo", "metallic", "displacement",
    "clip", "clips", "loop", "loops", "mesh", "meshes", "shader", "frame", "frames",
    "uasset", "fbx", "blend", "glb", "gltf", "obj", "wav", "mp3", "flac", "mov", "mp4", "aep", "drp", "png", "jpg",
})
_SIDECAR_FILENAMES = frozenset({
    "product.json", "manifest.json", "package.json", "readme.md", "readme.txt",
    "license.txt", "license.md", "license",
})
_SIDECAR_EXTS = frozenset({"url", "webloc", "xmp", "meta"})
_PACK_PRODUCT_KINDS = frozenset({"pack", "project", "published_collection"})


def get_catalog_generation(db: Session) -> int:
    try:
        raw = db.execute(
            text("SELECT value_text FROM catalog_search_meta WHERE key = 'catalog_generation'")
        ).scalar()
        return int(raw) if raw is not None else 1
    except Exception:
        return 1


def bump_catalog_generation(db: Session) -> int:
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        return int(db.execute(
            text(
                "INSERT INTO catalog_search_meta (key, value_text, updated_at) "
                "VALUES ('catalog_generation', '2', :now) "
                "ON CONFLICT(key) DO UPDATE SET value_text = CAST(value_text AS INTEGER) + 1, updated_at = :now "
                "RETURNING value_text"
            ),
            {"now": now_iso},
        ).scalar_one())
    except Exception:
        return get_catalog_generation(db)


def rebuild_folder_index(db: Session, library_id: str) -> None:
    """Rebuild catalog_folder_index offline from cataloged assets for one library."""
    now_iso = datetime.now(timezone.utc).isoformat()
    db.execute(text("DELETE FROM catalog_folder_index WHERE library_id = :lid"), {"lid": library_id})
    rels = db.scalars(select(Asset.relative_path).where(Asset.library_id == library_id)).all()
    counts: dict[str, int] = {}
    for rel in rels:
        if not rel or "/" not in rel:
            continue
        folder = rel.rsplit("/", 1)[0]
        counts[folder] = counts.get(folder, 0) + 1
        parts = folder.split("/")
        for depth in range(1, len(parts)):
            counts.setdefault("/".join(parts[:depth]), 0)
    for folder, cnt in sorted(counts.items()):
        parent = folder.rsplit("/", 1)[0] if "/" in folder else ""
        depth = folder.count("/") + 1
        db.execute(
            text(
                "INSERT INTO catalog_folder_index "
                "(library_id, folder_path, parent_folder, depth, direct_item_count, updated_at) "
                "VALUES (:lid, :fp, :pf, :d, :cnt, :now)"
            ),
            {"lid": library_id, "fp": folder, "pf": parent, "d": depth, "cnt": cnt, "now": now_iso},
        )


def classify_query_intent(
    q: str | None,
    *,
    kind: str | None = None,
    package_format: str | None = None,
    application: str | None = None,
    result_mode: str = "combined",
) -> tuple[str, str]:
    """Classify local query intent without AI: returns (intent: file|product|broad, intent_reason)."""
    if result_mode == "packs":
        return "product", "explicit_packs_mode"
    if result_mode == "files":
        return "file", "explicit_files_mode"
    cleaned = (q or "").strip()
    if not cleaned:
        if package_format or (kind and kind not in {"product", "package", "unity_project", "godot_project", "motion_project", "material_project"}):
            return "file", "component_filter"
        return "broad", "broad_browse"
    if _FILENAME_EXT_RE.match(cleaned) or ("/" in cleaned and "." in cleaned.rsplit("/", 1)[-1]):
        return "file", "exact_filename"
    if _UUID_RE.match(cleaned):
        return "product", "product_id"
    tokens = {t.casefold() for t in re.findall(r"[\w.+-]+", cleaned)}
    if tokens & _PRODUCT_PHRASE_TOKENS and not (tokens & _COMPONENT_NOUN_TOKENS):
        return "product", "product_phrase"
    if (tokens & _COMPONENT_NOUN_TOKENS) or package_format or (
        kind and kind in {"texture", "image", "audio", "video", "model", "font", "vector", "design_document"}
    ):
        return "file", "component_query"
    return "broad", "broad_query"


def _safe_embedding_query(query: str) -> bool:
    from app.services.source_evidence import normalize_reviewed_terms

    try:
        return len(query) <= 280 and bool(normalize_reviewed_terms(query))
    except ValueError:
        return False


def _filters_fingerprint(params: dict[str, Any]) -> str:
    encoded = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def encode_search_cursor(
    *,
    offset: int,
    filters_hash: str,
    principal_id: str,
    policy_hash: str,
    result_mode: str,
    sort: str,
    generation: int,
    last_id: str = "",
) -> str:
    payload = {
        "v": "3",
        "o": max(0, int(offset)),
        "f": filters_hash,
        "u": principal_id,
        "p": policy_hash,
        "m": result_mode,
        "s": sort,
        "g": int(generation),
        "id": last_id,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_search_cursor(
    cursor: str,
    *,
    filters_hash: str,
    principal_id: str,
    policy_hash: str,
    result_mode: str,
    sort: str,
    generation: int,
) -> tuple[int, str]:
    raw = (cursor or "").strip()
    if not raw or len(raw) > 512:
        raise CursorMismatchError("Invalid cursor")
    try:
        padding = "=" * (-len(raw) % 4)
        data = json.loads(base64.urlsafe_b64decode((raw + padding).encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise CursorMismatchError("Invalid cursor") from exc
    if not isinstance(data, dict) or data.get("v") != "3":
        raise CursorMismatchError("Cursor format changed; restart_required")
    if (
        data.get("f") != filters_hash
        or data.get("u") != principal_id
        or data.get("p") != policy_hash
        or data.get("m") != result_mode
        or data.get("s") != sort
        or data.get("g") != int(generation)
    ):
        raise CursorMismatchError("Cursor does not match current query, permissions, or catalog generation; restart_required")
    offset = data.get("o")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise CursorMismatchError("Invalid cursor offset")
    last_id = data.get("id")
    if not isinstance(last_id, str) or not last_id or len(last_id) > 64:
        raise CursorMismatchError("Invalid cursor anchor")
    return offset, last_id


def _anchor_offset(ids, anchor: str | None, offset: int) -> int:
    if anchor is None:
        return offset
    try:
        return next(index + 1 for index, item_id in enumerate(ids) if item_id == anchor)
    except StopIteration:
        raise CursorMismatchError("Cursor anchor is no longer visible; restart_required") from None


def _sort_columns(sort: str, *, grouped: bool = False):
    title = func.lower(Asset.title)
    size_title = title if grouped else Asset.title
    keys = {
        "name_asc": ((title, False),),
        "name_desc": ((title, True),),
        "size_desc": ((Asset.total_size_bytes, True), (size_title, False)),
        "size_asc": ((Asset.total_size_bytes, False), (size_title, False)),
        "popular": ((Asset.download_count, True), (Asset.view_count, True), (Asset.indexed_at, True)),
        "modified_desc": ((func.coalesce(Asset.source_mtime, 0), True), (Asset.indexed_at, True)),
    }.get(sort, ((Asset.indexed_at, True), (title, False)))
    return (*keys, (Asset.id, False))


def _sort_order(keys):
    return [desc(field) if reverse else asc(field) for field, reverse in keys]


def _after_sort_key(keys, anchor_values):
    """Build a lexicographic bound with SQLite's ordering for NULL values."""
    if anchor_values is None:
        raise CursorMismatchError("Cursor anchor is no longer visible; restart_required")
    terms = []
    prefix = []
    for (field, reverse), value in zip(keys, anchor_values, strict=True):
        if reverse:
            if value is not None:
                terms.append(and_(*prefix, or_(field < value, field.is_(None))))
        else:
            terms.append(and_(*prefix, field.is_not(None) if value is None else field > value))
        prefix.append(field == value)
    return or_(*terms)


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


def _write_item_search_document(
    db: Session, item_id: str, fields: dict[str, Any] | None,
) -> None:
    """Maintain an indexed item-to-FTS-row mapping without changing the deployed schema."""
    key = f"items_fts_row:{item_id}"
    row = db.execute(text(
        "SELECT (SELECT value_text FROM catalog_search_meta WHERE key = :key), "
        "EXISTS (SELECT 1 FROM catalog_search_meta WHERE key = 'items_fts_rows_indexed')"
    ), {"key": key}).one()
    rowid, initialized = row
    if not initialized:
        # Existing 0012/0013 catalogs already contain item documents with assigned rowids.
        db.execute(text(
            "DELETE FROM items_fts WHERE rowid NOT IN (SELECT MAX(rowid) FROM items_fts GROUP BY item_id)"
        ))
        db.execute(text(
            "INSERT OR REPLACE INTO catalog_search_meta (key, value_text, updated_at) "
            "SELECT 'items_fts_row:' || item_id, CAST(rowid AS TEXT), '' FROM items_fts WHERE item_id IS NOT NULL"
        ))
        db.execute(text(
            "INSERT OR IGNORE INTO catalog_search_meta (key, value_text, updated_at) "
            "VALUES ('items_fts_rows_indexed', '1', '')"
        ))
        rowid = db.execute(text(
            "SELECT value_text FROM catalog_search_meta WHERE key = :key"
        ), {"key": key}).scalar()
    if rowid is not None:
        # A deleted document's rowid can be reused by SQLite. Check its identity before deletion.
        deleted = db.execute(text("DELETE FROM items_fts WHERE rowid = :rid AND item_id = :iid"),
                             {"rid": int(rowid), "iid": item_id})
        if not deleted.rowcount:
            rowid = None
    if fields is None:
        db.execute(text("DELETE FROM catalog_search_meta WHERE key = :key"), {"key": key})
        return

    result = db.execute(text(
        """
        INSERT INTO items_fts (
            rowid, item_id, library_id, title, original_name, description, publisher,
            creator_credits, category_name, subcategory, tags_text, filenames_text,
            technical_text, notes_text
        ) VALUES (
            :rid, :iid, :lid, :title, :original_name, :description, :publisher,
            :creator_credits, :category_name, :subcategory, :tags_text, :filenames_text,
            :technical_text, :notes_text
        )
        """
    ), {**fields, "rid": int(rowid) if rowid is not None else None, "iid": item_id})
    if rowid is None:
        db.execute(text(
            "INSERT INTO catalog_search_meta (key, value_text, updated_at) VALUES (:key, :rid, '') "
            "ON CONFLICT(key) DO UPDATE SET value_text = :rid"
        ), {"key": key, "rid": str(result.lastrowid)})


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

    if not is_new:
        from app.models.ai import CatalogVector

        active_text = list(db.scalars(select(CatalogVector).where(
            CatalogVector.asset_id == asset_id, CatalogVector.modality == "text", CatalogVector.is_active.is_(True),
        )))
        if active_text:
            from app.services.inference import build_safe_text_input

            db.flush()
            current_revision = build_safe_text_input(db, asset)[1]
            for vector in active_text:
                if vector.input_revision != current_revision:
                    vector.is_active = False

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
    reviewed_text = []
    if tech.get("source_review_revision"):
        from app.services.catalog import resolve_item_id_for_asset, resolve_product_field

        reviewed_item = resolve_item_id_for_asset(db, asset.id) or asset.id
        overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
        reviewed_text = [str(resolve_product_field(db, reviewed_item, key)[0] or "")
                         for key in ("title", "publisher", "description") if key not in overrides]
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
        *reviewed_text,
        str(media.get("text_excerpt") or "")[:1000],
        str((tech.get("local_product_evidence") or {}).get("local_product_id") or ""),
        str((tech.get("platform") or {}).get("engine_version") or ""),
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

    # Also keep item-keyed items_fts synchronized (0012_item_search)
    item_id = asset.id if is_new else db.scalar(
        select(CatalogItem.id).where(CatalogItem.asset_id == asset.id).limit(1)
    ) or asset.id
    prod = db.get(CatalogProduct, item_id)
    _write_item_search_document(
        db, item_id,
        {
            "lid": asset.library_id,
            "title": (prod.title_override if prod and prod.title_override else params["title"]),
            "original_name": params["original_name"],
            "description": (prod.description_override if prod and prod.description_override else params["description"]),
            "publisher": (prod.original_publisher if prod and prod.original_publisher else params["publisher"]),
            "creator_credits": prod.creator_credits_json if prod else "",
            "category_name": params["category_name"],
            "subcategory": params["subcategory"],
            "tags_text": params["tags_text"],
            "filenames_text": params["filenames_text"],
            "technical_text": params["technical_text"],
            "notes_text": params["notes_text"],
        },
    )


def sync_item_fts(db: Session, item_id: str) -> None:
    """Keep items_fts synchronized for virtual items/products without physical Asset rows."""
    bind = db.get_bind()
    if bind.dialect.name != "sqlite":
        return
    item = db.get(CatalogItem, item_id)
    if item is None:
        _write_item_search_document(db, item_id, None)
        return
    if item.asset_id is not None:
        sync_asset_fts(db, item.asset_id)
        return
    prod = db.get(CatalogProduct, item.id)
    from app.services.catalog import resolve_product_field

    description, _ = resolve_product_field(db, item.id, "description",
                                           fallback=prod.description_override if prod else "")
    grp = db.get(CatalogGroup, item.id)
    tags = list(
        db.scalars(select(Tag.name).join(AssetTag, AssetTag.tag_id == Tag.id).where(AssetTag.item_id == item.id)).all()
    )
    team_notes = list(
        db.scalars(select(AssetNote.content).where(AssetNote.item_id == item.id, AssetNote.visibility == "team")).all()
    )
    title = (prod.title_override if prod and prod.title_override else None) or (grp.boundary_key if grp else item.id)
    title, _ = resolve_product_field(db, item.id, "title", fallback=title)
    publisher, _ = resolve_product_field(db, item.id, "publisher", fallback=prod.original_publisher if prod else "")
    _write_item_search_document(
        db, item_id,
        {
            "lid": item.library_id,
            "title": title,
            "original_name": grp.boundary_key if grp else title,
            "description": description or "",
            "publisher": publisher or "",
            "creator_credits": prod.creator_credits_json if prod else "",
            "category_name": "",
            "subcategory": "",
            "tags_text": " ".join(tags),
            "filenames_text": grp.boundary_key if grp else "",
            "technical_text": f"{item.kind} {item.format}",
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
    library_set_id: str | None = None,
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
    catalog_facets: bool | None = None,
    viewer_id: str | None = None,
    previews_allowed: bool = True,
    group_photos: bool = False,
    mode: str = "keyword",
    include_unreviewed: bool = False,
    include_sequences: bool = False,
    result_mode: str = "combined",
    cursor: str | None = None,
    offset_override: int | None = None,
    anchor_override: str | None = None,
) -> dict[str, Any]:
    page = max(1, page)
    page_size = max(1, min(120, page_size))
    requested_result_mode = result_mode if result_mode in ("combined", "packs", "files") else "combined"
    requested_query = q
    dimensions = None
    if q and (pixels := _PIXELS_RE.search(q)):
        dimensions = (int(pixels[1]), int(pixels[2]) if pixels[2] else None)
        q = re.sub(r"\braster\b", "", q[:pixels.start()] + " " + q[pixels.end():], flags=re.IGNORECASE).strip()
    if catalog_facets is None:
        catalog_facets = requested_result_mode == "combined"
    intent, intent_reason = classify_query_intent(
        q, kind=kind, package_format=package_format, application=application, result_mode=requested_result_mode,
    )
    if dimensions and requested_result_mode != "packs":
        intent, intent_reason = "file", "dimensions"
    generation = get_catalog_generation(db)
    member_ids = member_scope(db, library_set_id, viewer_id, library_id)
    policy_hash = None

    def current_policy_hash() -> str:
        nonlocal policy_hash
        if policy_hash is None:
            policy_hash = permission_revision(db, viewer_id or "", library_id, frozenset({Operation.SEARCH}), member_ids)
        return policy_hash
    filters_hash = _filters_fingerprint({
        "q": (requested_query or "").strip(),
        "library_id": library_id,
        "library_set_id": library_set_id,
        "member_ids": member_ids,
        "category_slug": category_slug,
        "subcategory": subcategory,
        "tag_slugs": sorted(tag_slugs) if tag_slugs else None,
        "publisher": publisher,
        "ue_version": ue_version,
        "package_format": package_format,
        "kind": kind,
        "application": application,
        "folder": folder,
        "folder_recursive": folder_recursive,
        "min_size": min_size,
        "max_size": max_size,
        "collection_id": collection_id,
        "availability": availability,
        "has_preview": has_preview,
        "has_link": has_link,
        "favorites_user_id": favorites_user_id,
        "group_photos": group_photos,
        "mode": mode,
        "include_unreviewed": include_unreviewed,
        "include_sequences": include_sequences,
    })
    def cursor_for(offset: int, last_id: str, mode: str = requested_result_mode) -> str:
        return encode_search_cursor(
            offset=offset, filters_hash=filters_hash, principal_id=viewer_id or "", policy_hash=current_policy_hash(),
            result_mode=mode, sort=sort, generation=generation, last_id=last_id,
        )

    effective_offset = (page - 1) * page_size
    anchor = anchor_override
    if cursor:
        effective_offset, anchor = decode_search_cursor(
            cursor,
            filters_hash=filters_hash,
            principal_id=viewer_id or "",
            policy_hash=current_policy_hash(),
            result_mode=requested_result_mode,
            sort=sort,
            generation=generation,
        )
    elif offset_override is not None:
        effective_offset = max(0, int(offset_override))

    stmt = select(Asset)
    rank_map: dict[str, float] = {}

    conditions = []
    if viewer_id is not None:
        conditions.append(bulk_search_access(viewer_id))
    if dimensions:
        conditions.append(_dimensions_match(dimensions))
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
    if member_ids is not None:
        conditions.append(Asset.library_id.in_(member_ids))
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
        subq = select(AssetLink.asset_id).where(AssetLink.status != "stale")
        conditions.append(Asset.id.in_(subq))
    elif has_link is False:
        subq = select(AssetLink.asset_id).where(AssetLink.status != "stale")
        conditions.append(~Asset.id.in_(subq))

    if conditions:
        stmt = stmt.where(and_(*conditions))

    # Restrict candidates before FTS ranking; remove legacy 1,000-hit ceiling (Phase 4A).
    search_mode_actual = "keyword"
    fallback_reason: str | None = None
    retrieval_evidence: dict[str, dict[str, Any]] = {}
    if q and q.strip():
        eligible = stmt.with_only_columns(Asset.id)
        fts_expr = _build_fts_match_expr(q)
        keyword_ranked: list[str] = []
        exact_filenames: set[str] = set()
        if fts_expr:
            fts = table("assets_fts", column("asset_id"))
            score = literal_column("bm25(assets_fts, 10.0, 6.0, 3.0, 4.0, 3.0, 2.0, 5.0, 3.0, 2.0, 1.0)").label("rank")
            matches = select(fts.c.asset_id, score).where(
                text("assets_fts MATCH :expr").bindparams(expr=fts_expr)
            ).cte("fts_matches").prefix_with("MATERIALIZED")
            q_clean = q.strip().casefold()
            exact = select(Asset.id).where(or_(
                func.lower(Asset.original_name) == q_clean,
                func.lower(Asset.relative_path) == q_clean,
                func.lower(Asset.title) == q_clean,
            ))
            if member_ids is not None:
                exact = exact.where(Asset.library_id.in_(member_ids))
            if library_id:
                exact = exact.where(Asset.library_id == library_id)
            candidates = select(matches.c.asset_id).union(exact)
            rows = db.execute(
                stmt.with_only_columns(Asset.id, Asset.original_name, Asset.relative_path, Asset.title, matches.c.rank)
                .outerjoin(matches, matches.c.asset_id == Asset.id)
                .where(Asset.id.in_(candidates))
                .order_by(matches.c.rank, Asset.id)
            ).all()
            exact_only = []
            for aid, orig_name, rel_p, ttl, score in rows:
                if score is not None:
                    keyword_ranked.append(aid)
                    rank_map[aid] = float(score)
                if (orig_name or "").casefold() == q_clean or (rel_p or "").casefold() == q_clean:
                    rank_map[aid] = min(rank_map.get(aid, 0.0), -1000.0)
                    exact_filenames.add(aid)
                elif (ttl or "").casefold() == q_clean:
                    rank_map[aid] = min(rank_map.get(aid, 0.0), -500.0)
                if score is None and aid in rank_map:
                    exact_only.append(aid)
            keyword_ranked = sorted(exact_only + keyword_ranked, key=lambda aid: rank_map[aid])

        from app.models.ai import AiLibraryPolicy
        from app.services.retrieval import (
            find_active_host_for_op,
            reciprocal_rank_fusion,
            search_compatible_vectors,
            search_unreviewed_observations,
        )
        eligible_ids: set[str] | None = None
        if include_unreviewed:
            eligible_ids = set(db.scalars(eligible).all())
            obs_hits = search_unreviewed_observations(db, q, eligible_ids)
            if obs_hits:
                retrieval_evidence.update(obs_hits)
                for aid in obs_hits:
                    if aid not in rank_map:
                        rank_map[aid] = 0.0
                        keyword_ranked.append(aid)

        if mode in {"semantic", "hybrid"} and (exact_filenames or intent_reason == "exact_filename"):
            fallback_reason = "precise_filename_uses_keyword"
        elif mode in {"semantic", "hybrid"} and not _safe_embedding_query(q):
            fallback_reason = "query_contains_local_or_sensitive_text"
        elif mode in {"semantic", "hybrid"}:
            if eligible_ids is None:
                eligible_ids = set(db.scalars(eligible).all())

            requested_libs: set[str] = set()
            if eligible_ids and library_id:
                requested_libs = {library_id}
            elif eligible_ids:
                requested_libs = set(
                    db.scalars(
                        select(Asset.library_id).where(Asset.id.in_(_id_values(eligible_ids))).distinct()
                    ).all()
                )
            # The entire visible scope must authorize sending the query to the model host.
            enabled_libs = set(db.scalars(
                select(AiLibraryPolicy.library_id).where(
                    AiLibraryPolicy.library_id.in_(requested_libs),
                    AiLibraryPolicy.allow_inference.is_(True),
                    AiLibraryPolicy.processing_mode.in_(("manual", "automatic")),
                    AiLibraryPolicy.allow_query_embedding.is_(True),
                )
            ).all()) if requested_libs else set()
            scope_allows_embed = bool(requested_libs) and requested_libs.issubset(enabled_libs)
            active_host = (
                find_active_host_for_op(db, "text_embed", library_ids=requested_libs)
                if scope_allows_embed
                else None
            )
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
                        model_revision="default", host_id=host.id, eligible_ids=eligible_ids, limit=200,
                    )
                    if not sem_hits:
                        fallback_reason = "empty_vector_index"
                    else:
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
        stmt = stmt.where(Asset.id.in_(_id_values(rank_map)))

    visible_group_query = (
        select(CatalogMembership.parent_item_id)
        .join(CatalogItem, CatalogItem.id == CatalogMembership.parent_item_id)
        .where(CatalogMembership.state == "active", CatalogItem.asset_id.is_not(None))
    )
    if member_ids is not None:
        visible_group_query = visible_group_query.where(CatalogItem.library_id.in_(member_ids))
    if library_id:
        visible_group_query = visible_group_query.where(CatalogItem.library_id == library_id)
    if viewer_id:
        visible_group_query = visible_group_query.where(library_access(CatalogItem.library_id, viewer_id))
    has_pack_graph = db.scalar(visible_group_query.limit(1)) is not None
    virtual_hits = []
    if (
        include_sequences and requested_result_mode != "files"
        and (intent != "file" or kind in {"image_sequence", "variant", "variant_kit", "font_family", "material_set"})
        and kind in (None, "image_sequence", "variant", "variant_kit", "font_family", "material_set")
        and not any((category_slug, subcategory, publisher, ue_version, application, has_link, has_preview is not None))
        and availability in (None, "available")
        and search_mode_actual != "semantic"
    ):
        virtual_hits = _search_virtual_groups(
            db, q=q, viewer_id=viewer_id, library_id=library_id, member_ids=member_ids, folder=folder, kind=kind,
            folder_recursive=folder_recursive, package_format=package_format, dimensions=dimensions, collection_id=collection_id,
            favorites_user_id=favorites_user_id, tag_slugs=tag_slugs, min_size=min_size, max_size=max_size,
        )
    needs_mode_projection = has_pack_graph or bool(virtual_hits) or requested_result_mode in ("packs", "files")
    if membership is not None and not needs_mode_projection:
        items, group_ids, matches, total, has_more, winning_ids = _grouped_page(
            db, stmt, membership, sort, rank_map, effective_offset, page_size, anchor,
        )
        return {
            "items": items, "photo_group_ids": group_ids, "photo_group_matches": matches,
            "total": total, "page": page, "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
            "facets": _compute_facets(
                db, viewer_id, group_photos=True, library_id=library_id, member_ids=member_ids,
                projected_ids=None if catalog_facets else winning_ids,
            ) if include_facets else {},
            "search_mode_actual": search_mode_actual,
            "fallback_reason": fallback_reason,
            "retrieval_evidence": retrieval_evidence,
            "result_mode": requested_result_mode,
            "requested_result_mode": requested_result_mode,
            "intent_reason": intent_reason,
            "catalog_generation": generation,
            "next_cursor": cursor_for(effective_offset + len(items), items[-1].id) if has_more and items else None,
            "result_meta": {},
        }

    # Phase 4A: Product/pack collapse, sidecar filtering, and result_mode (combined | packs | files).
    eager = _asset_summary_eager_options()
    if needs_mode_projection:
        return _execute_product_aware_search(
            db,
            stmt=stmt,
            base_conditions=conditions,
            q=q,
            rank_map=rank_map,
            sort=sort,
            page=page,
            page_size=page_size,
            effective_offset=effective_offset,
            anchor=anchor,
            include_facets=include_facets,
            catalog_facets=catalog_facets,
            viewer_id=viewer_id,
            group_photos=group_photos,
            photo_membership_cte=membership if requested_result_mode == "combined" else None,
            virtual_hits=virtual_hits,
            member_ids=member_ids,
            library_id=library_id,
            package_format=package_format,
            kind=kind,
            requested_result_mode=requested_result_mode,
            intent=intent,
            intent_reason=intent_reason,
            search_mode_actual=search_mode_actual,
            fallback_reason=fallback_reason,
            retrieval_evidence=retrieval_evidence,
            generation=generation,
            cursor_for=cursor_for,
        )

    facet_ids = stmt.with_only_columns(Asset.id) if include_facets and not catalog_facets else None

    # 3. Fast SQL path (no active pack memberships & combined mode)
    if sort == "relevance" and rank_map:
        matched_ids = list(db.scalars(stmt.with_only_columns(Asset.id)).all())
        total = len(matched_ids)
        if facet_ids is not None:
            facet_ids = matched_ids
        matched_ids.sort(key=lambda aid: (rank_map.get(aid, 0.0), aid))
        effective_offset = _anchor_offset(matched_ids, anchor, effective_offset)
        page_ids = matched_ids[effective_offset : effective_offset + page_size]
        if page_ids:
            by_id = {
                a.id: a
                for a in db.scalars(select(Asset).options(*eager).where(Asset.id.in_(page_ids))).all()
            }
            items = [by_id[aid] for aid in page_ids if aid in by_id]
        else:
            items = []
        has_more = effective_offset + len(items) < total
    else:
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        keys = _sort_columns(sort)
        if anchor is not None:
            anchor_values = db.execute(stmt.with_only_columns(*(field for field, _ in keys)).where(
                Asset.id == anchor,
            )).one_or_none()
            stmt = stmt.where(_after_sort_key(keys, anchor_values))
        else:
            stmt = stmt.offset(effective_offset)
        items = list(db.scalars(stmt.options(*eager).order_by(*_sort_order(keys)).limit(page_size + 1)))
        has_more = len(items) > page_size
        items = items[:page_size]

    next_cursor = cursor_for(effective_offset + len(items), items[-1].id) if has_more and items else None

    return {
        "items": items,
        "photo_group_ids": {},
        "photo_group_matches": {},
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size if total > 0 else 0,
        "facets": _compute_facets(
            db, viewer_id, group_photos=group_photos, library_id=library_id, member_ids=member_ids, projected_ids=facet_ids,
        ) if include_facets else {},
        "search_mode_actual": search_mode_actual,
        "fallback_reason": fallback_reason,
        "retrieval_evidence": retrieval_evidence,
        "result_mode": requested_result_mode,
        "requested_result_mode": requested_result_mode,
        "intent_reason": intent_reason,
        "catalog_generation": generation,
        "next_cursor": next_cursor,
        "result_meta": {},
    }


def _id_values(ids):
    """Pass a lookup set as one SQLite parameter, regardless of the match count."""
    values = func.json_each(json.dumps(list(ids), separators=(",", ":"))).table_valued("value")
    return select(values.c.value)


def _is_incidental_sidecar(asset, member_roles: set[str]) -> bool:
    name_low = (asset.original_name or "").casefold()
    ext = (asset.package_format or "").casefold()
    if name_low in _SIDECAR_FILENAMES or ext in _SIDECAR_EXTS:
        return True
    if member_roles and member_roles.issubset({"sidecar", "documentation"}):
        return True
    return False


def _dimensions_match(dimensions: tuple[int, int | None]):
    width, height = dimensions
    config = case((func.json_valid(Asset.technical_metadata_json) == 1, Asset.technical_metadata_json), else_="{}")
    actual_width = func.coalesce(*(func.json_extract(config, key) for key in
        ("$.photography.width", "$.media.width", "$.creative.declared_dimensions[0]")))
    actual_height = func.coalesce(*(func.json_extract(config, key) for key in
        ("$.photography.height", "$.media.height", "$.creative.declared_dimensions[1]")))
    return or_(actual_width == width, actual_height == width) if height is None else and_(
        actual_width == width, actual_height == height,
    )


def _search_virtual_groups(
    db: Session, *, q: str | None, viewer_id: str | None, library_id: str | None,
    member_ids: tuple[str, ...] | None,
    folder: str | None, folder_recursive: bool, package_format: str | None, kind: str | None,
    dimensions: tuple[int, int | None] | None, collection_id: str | None,
    favorites_user_id: str | None, tag_slugs: list[str] | None,
    min_size: int | None, max_size: int | None,
) -> list[_VirtualSearchHit]:
    active = select(CatalogMembership.parent_item_id.label("parent_id"), CatalogMembership.occurrence_id).where(
        CatalogMembership.state == "active",
    )
    nested = select(CatalogProductChild.parent_item_id, CatalogMembership.occurrence_id).join(
        CatalogMembership, CatalogMembership.parent_item_id == CatalogProductChild.child_item_id,
    ).where(CatalogProductChild.state == "active", CatalogMembership.state == "active")
    eligible = active.union(nested).subquery()
    stmt = (
        select(
            CatalogGroup.item_id, CatalogGroup.library_id, CatalogGroup.boundary_key,
            CatalogProduct.title_override, CatalogItem.format, CatalogItem.kind,
            Asset.id.label("asset_id"), Asset.indexed_at, Asset.source_mtime,
            func.coalesce(CatalogOccurrence.observed_size_bytes, Asset.total_size_bytes).label("size"),
        )
        .join(CatalogItem, CatalogItem.id == CatalogGroup.item_id)
        .join(CatalogProduct, CatalogProduct.item_id == CatalogGroup.item_id)
        .join(eligible, eligible.c.parent_id == CatalogGroup.item_id)
        .join(CatalogOccurrence, CatalogOccurrence.id == eligible.c.occurrence_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .where(
            CatalogGroup.group_kind.in_(("sequence", "variant", "variant_kit", "font_family", "material_set")),
            CatalogItem.asset_id.is_(None),
            CatalogOccurrence.state == "available", Asset.availability_status == "available",
            Asset.library_id == CatalogGroup.library_id,
        )
    )
    if viewer_id is not None:
        stmt = stmt.where(asset_access(viewer_id), occurrence_access(CatalogOccurrence, Operation.SEARCH))
    if kind:
        stmt = stmt.where(CatalogItem.kind == kind)
    if dimensions:
        stmt = stmt.where(_dimensions_match(dimensions))
    if member_ids is not None:
        stmt = stmt.where(CatalogGroup.library_id.in_(member_ids))
    if library_id:
        stmt = stmt.where(CatalogGroup.library_id == library_id)
    if q and q.strip():
        expression = _build_fts_match_expr(q)
        if not expression:
            return []
        fts = table("items_fts", column("item_id"))
        stmt = stmt.where(or_(
            CatalogGroup.item_id == q.strip(),
            CatalogGroup.item_id.in_(select(fts.c.item_id).where(literal_column("items_fts").match(expression))),
        ))
    if folder:
        stmt = stmt.where(_folder_prefix_filter(folder, recursive=folder_recursive))
    elif not folder_recursive:
        stmt = stmt.where(func.instr(Asset.relative_path, "/") == 0)
    if package_format:
        stmt = stmt.where(or_(CatalogItem.format == package_format,
                              and_(CatalogGroup.group_kind != "sequence", Asset.package_format == package_format)))
    if collection_id:
        stmt = stmt.where(CatalogGroup.item_id.in_(select(CollectionAsset.item_id).where(
            CollectionAsset.collection_id == collection_id,
        )))
    if favorites_user_id:
        stmt = stmt.where(CatalogGroup.item_id.in_(select(Favorite.item_id).where(
            Favorite.user_id == favorites_user_id,
        )))
    for slug in tag_slugs or []:
        stmt = stmt.where(CatalogGroup.item_id.in_(select(AssetTag.item_id).join(Tag).where(Tag.slug == slug)))

    frames = defaultdict(list)
    for row in db.execute(stmt):
        frames[row.item_id].append(row)
    matches = []
    for item_id, members in frames.items():
        first = members[0]
        size = sum(row.size or 0 for row in members)
        if (min_size is not None and size < min_size) or (max_size is not None and size > max_size):
            continue
        matches.append(_VirtualSearchHit(
            id=item_id,
            title=first.title_override or PurePosixPath(first.boundary_key).name,
            library_id=first.library_id,
            package_format=first.format,
            kind=first.kind,
            relative_path=first.boundary_key,
            total_size_bytes=size,
            indexed_at=max((row.indexed_at for row in members if row.indexed_at), default=None),
            source_mtime=max((row.source_mtime for row in members if row.source_mtime), default=None),
            member_asset_ids=tuple(row.asset_id for row in members),
        ))
    return matches


def _execute_product_aware_search(
    db: Session,
    *,
    stmt,
    base_conditions: list,
    q: str | None,
    rank_map: dict[str, float],
    sort: str,
    page: int,
    page_size: int,
    effective_offset: int,
    anchor: str | None,
    include_facets: bool,
    catalog_facets: bool,
    viewer_id: str | None,
    group_photos: bool,
    photo_membership_cte,
    virtual_hits: list[_VirtualSearchHit],
    member_ids: tuple[str, ...] | None,
    library_id: str | None,
    package_format: str | None,
    kind: str | None,
    requested_result_mode: str,
    intent: str,
    intent_reason: str,
    search_mode_actual: str,
    fallback_reason: str | None,
    retrieval_evidence: dict[str, Any],
    generation: int,
    cursor_for,
) -> dict[str, Any]:
    """Authorized product/pack collapse, sidecar suppression, and combined|packs|files projection."""
    q_clean = (q or "").strip().casefold()

    # Rank only the columns needed for the projection. Hydrate cards after paging.
    projection = [
        Asset.id, Asset.title, Asset.original_name, Asset.relative_path, Asset.total_size_bytes,
        Asset.indexed_at, Asset.source_mtime, Asset.view_count, Asset.download_count, Asset.package_format,
        Library.library_type, CatalogItem.id.label("item_id"), CatalogItem.kind,
        func.coalesce(CatalogProduct.product_kind, "standalone").label("product_kind"),
    ]
    if requested_result_mode == "files":
        versions = select(1).where(AssetVersion.asset_id == Asset.id).correlate(Asset)
        projection.append(and_(
            exists(versions),
            ~exists(versions.where(AssetVersion.package_format != "extracted_folder")),
        ).label("directory_versions"))

    def project(query):
        return (
            query.with_only_columns(*projection, maintain_column_froms=True)
            .join(Library, Library.id == Asset.library_id)
            .outerjoin(CatalogItem, CatalogItem.asset_id == Asset.id)
            .outerjoin(CatalogProduct, CatalogProduct.item_id == CatalogItem.id)
        )

    matched_assets = db.execute(project(stmt)).all()
    matched_by_id = {a.id: a for a in matched_assets}

    # Build authorized pack membership map across active memberships
    matched_ids = _id_values(matched_by_id)
    parent_occ_rows = db.execute(
        select(
            CatalogMembership.parent_item_id,
            CatalogItem.asset_id.label("parent_asset_id"),
            CatalogOccurrence.container_asset_id.label("child_asset_id"),
            CatalogMembership.role,
        )
        .join(CatalogItem, CatalogItem.id == CatalogMembership.parent_item_id)
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
        .where(
            CatalogMembership.state == "active",
            CatalogOccurrence.member_key == "",
            CatalogItem.asset_id.is_not(None),
            or_(
                CatalogItem.asset_id.in_(matched_ids),
                CatalogOccurrence.container_asset_id.in_(matched_ids),
            ),
        )
    ).all()

    child_to_parents: dict[str, list[tuple[str, str]]] = {}
    parent_to_children: dict[str, list[tuple[str, str]]] = {}
    child_roles: dict[str, set[str]] = {}
    for _parent_item_id, parent_aid, child_aid, role in parent_occ_rows:
        if not parent_aid or not child_aid:
            continue
        child_to_parents.setdefault(child_aid, []).append((parent_aid, role))
        parent_to_children.setdefault(parent_aid, []).append((child_aid, role))
        child_roles.setdefault(child_aid, set()).add(role)

    # Determine which parent assets are visible to viewer_id (never leak unauthorized parents!)
    candidate_parent_ids = {
        pid
        for cid in matched_by_id
        for pid, _ in child_to_parents.get(cid, ())
    }
    visible_parents = {}
    if candidate_parent_ids:
        p_stmt = select(Asset).where(Asset.id.in_(_id_values(candidate_parent_ids)))
        if viewer_id is not None:
            p_stmt = p_stmt.where(asset_access(viewer_id, Operation.SEARCH))
        if member_ids is not None:
            p_stmt = p_stmt.where(Asset.library_id.in_(member_ids))
        if library_id:
            p_stmt = p_stmt.where(Asset.library_id == library_id)
        visible_parents = {a.id: a for a in db.execute(project(p_stmt))}

    def _is_pack(asset) -> bool:
        if asset.id in parent_to_children:
            return True
        if "lead" in child_roles.get(asset.id, ()):
            return False
        if asset.product_kind in _PACK_PRODUCT_KINDS:
            return True
        if asset.library_type == "unreal":
            return True
        return False

    def _explicitly_allows_sidecar(asset) -> bool:
        if package_format or kind in ("document", "photo_sidecar"):
            return True
        if intent_reason == "exact_filename" and q_clean:
            if (asset.original_name or "").casefold() == q_clean or (asset.relative_path or "").casefold() == q_clean:
                return True
        return False

    # Filter out incidental sidecars from broad queries & default browse
    filtered_matched = {}
    for aid, a in matched_by_id.items():
        if _is_incidental_sidecar(a, child_roles.get(aid, set())) and not _explicitly_allows_sidecar(a):
            continue
        filtered_matched[aid] = a

    # Collect authorized matching members per visible parent
    matched_members_by_parent = defaultdict(list)
    for aid, a in filtered_matched.items():
        for pid, role in child_to_parents.get(aid, ()):
            if pid in visible_parents and role not in ("sidecar", "documentation"):
                matched_members_by_parent[pid].append(a)

    # Also compute total authorized useful members for emitted packs on empty browse
    emitted_assets = {}
    eff_rank: dict[str, float] = dict(rank_map)

    if requested_result_mode == "packs":
        # Direct matching packs
        for aid, a in filtered_matched.items():
            if _is_pack(a):
                emitted_assets[aid] = a
        # Visible parent packs surfaced via authorized useful member matches
        for pid, mems in matched_members_by_parent.items():
            if pid not in emitted_assets and pid in visible_parents:
                emitted_assets[pid] = visible_parents[pid]
                best_mem_rank = min(eff_rank.get(m.id, 0.0) for m in mems)
                eff_rank[pid] = min(eff_rank.get(pid, 0.0), best_mem_rank + 0.5)
    elif requested_result_mode == "files":
        # Only individual files/leaves (exclude directory pack wrappers that contain children)
        for aid, a in filtered_matched.items():
            is_dir_pack = aid in parent_to_children or (
                a.directory_versions and _is_pack(a)
            )
            if not is_dir_pack:
                emitted_assets[aid] = a
    else:
        # combined mode
        if intent == "file":
            # File intent: lead with matching individual files; keep parents only if they independently matched
            for aid, a in filtered_matched.items():
                emitted_assets[aid] = a
                if aid not in parent_to_children:
                    # Slight boost for useful leaves on file intent over parent wrapper
                    eff_rank[aid] = eff_rank.get(aid, 0.0) - 5.0
        else:
            # Broad or product intent: surface matching products (and visible parents of matching members when
            # product phrase or direct title matches), collapsing matching descendants under their visible parent!
            collapsed_children: set[str] = set()
            for aid, a in filtered_matched.items():
                if _is_pack(a):
                    emitted_assets[aid] = a
                    # Boost packs slightly on explicit product_phrase or exact product title
                    if intent_reason in ("product_phrase", "product_id"):
                        eff_rank[aid] = eff_rank.get(aid, 0.0) - 20.0
            # When a visible parent pack matches directly OR intent is product_phrase/broad_browse, collapse its children
            for pid, mems in matched_members_by_parent.items():
                if pid in emitted_assets:
                    for m in mems:
                        collapsed_children.add(m.id)
                elif not q_clean and pid in visible_parents:
                    # Empty browse: show the pack card instead of flooding with its inner members
                    emitted_assets[pid] = visible_parents[pid]
                    for m in mems:
                        collapsed_children.add(m.id)
                elif intent_reason == "product_phrase" and pid in visible_parents:
                    emitted_assets[pid] = visible_parents[pid]
                    best_mem_rank = min(eff_rank.get(m.id, 0.0) for m in mems)
                    eff_rank[pid] = min(eff_rank.get(pid, 0.0), best_mem_rank - 5.0)
                    for m in mems:
                        collapsed_children.add(m.id)
            for aid, a in filtered_matched.items():
                if aid in collapsed_children:
                    continue
                emitted_assets.setdefault(aid, a)

    # Sort emitted assets deterministically with stable Asset.id tie-breaker
    def _sort_key(a):
        if sort == "relevance" and q_clean:
            return (eff_rank.get(a.id, 0.0), (a.title or "").casefold(), a.id)
        if sort == "name_asc":
            return ((a.title or "").casefold(), a.id)
        if sort == "name_desc":
            return (tuple(-ord(c) for c in (a.title or "").casefold()), a.id)
        if sort == "size_desc":
            return (-(a.total_size_bytes or 0), (a.title or "").casefold(), a.id)
        if sort == "size_asc":
            return (a.total_size_bytes or 0, (a.title or "").casefold(), a.id)
        if sort == "popular":
            return (-(a.download_count or 0), -(a.view_count or 0), a.id)
        if sort == "modified_desc":
            return (-(a.source_mtime or 0.0), a.id)
        # recent
        ts = a.indexed_at.timestamp() if a.indexed_at else 0.0
        return (-ts, (a.title or "").casefold(), a.id)

    ordered = sorted(emitted_assets.values(), key=_sort_key)
    photo_ids: dict[str, str] = {}
    photo_matches: dict[str, list[str]] = {}
    if photo_membership_cte is not None and emitted_assets:
        membership_rows = db.execute(
            select(photo_membership_cte.c.asset_id, photo_membership_cte.c.group_id)
            .where(photo_membership_cte.c.asset_id.in_(_id_values(emitted_assets)))
            .distinct()
        )
        by_asset: dict[str, set[str]] = defaultdict(set)
        for aid, gid in membership_rows:
            by_asset[aid].add(gid)
        seen_groups: set[str] = set()
        visible = []
        for asset in ordered:
            groups = by_asset.get(asset.id, set())
            if len(groups) == 1:
                gid = next(iter(groups))
                photo_matches.setdefault(gid, []).append(asset.id)
                if gid in seen_groups:
                    continue
                seen_groups.add(gid)
                photo_ids[asset.id] = gid
            visible.append(asset)
        ordered = visible
    if virtual_hits and requested_result_mode == "combined":
        grouped_frames = {aid for sequence in virtual_hits for aid in sequence.member_asset_ids}
        ordered = [asset for asset in ordered if asset.id not in grouped_frames]
    for sequence in virtual_hits:
        eff_rank[sequence.id] = min((eff_rank.get(aid, 0.0) for aid in sequence.member_asset_ids), default=0.0) - 0.1
    projected = sorted([*ordered, *virtual_hits], key=_sort_key) if virtual_hits else ordered
    total = len(projected)
    effective_offset = _anchor_offset((row.id for row in projected), anchor, effective_offset)
    page_rows = projected[effective_offset : effective_offset + page_size]
    physical_page = [row for row in page_rows if not isinstance(row, _VirtualSearchHit)]
    page_items = []
    if physical_page:
        hydrated = {asset.id: asset for asset in db.scalars(select(Asset).where(
            Asset.id.in_([row.id for row in physical_page])
        ).options(
            *_asset_summary_eager_options()
        ))}
        page_items = [hydrated[row.id] for row in physical_page if row.id in hydrated]
    item_ids_for_sources = [row.item_id for row in physical_page if row.item_id is not None]
    assoc_by_item: dict[str, str] = {}
    if item_ids_for_sources:
        for sid_item, astate in db.execute(
            select(CatalogProductSource.item_id, CatalogProductSource.association_state)
            .where(CatalogProductSource.item_id.in_(item_ids_for_sources))
        ):
            if assoc_by_item.get(sid_item) not in ("verified_local", "confirmed"):
                assoc_by_item[sid_item] = astate

    # Build authorized per-item metadata (parent_context, matched_member_count, matching_members)
    result_meta: dict[str, dict[str, Any]] = {}
    for a in physical_page:
        iid = a.item_id or a.id
        # Authorized parent context (nearest visible parent only; omitted completely if denied!)
        parent_ctx = None
        for pid, role in child_to_parents.get(a.id, ()):
            p_asset = visible_parents.get(pid)
            if p_asset is not None:
                parent_ctx = {
                    "item_id": p_asset.item_id or p_asset.id,
                    "asset_id": p_asset.id,
                    "title": p_asset.title,
                    "product_kind": p_asset.product_kind,
                    "role": role,
                }
                break

        # Expandable matched members preview (up to 3 authorized useful hits)
        mems = matched_members_by_parent.get(a.id, [])
        mems_sorted = sorted(mems, key=lambda m: (eff_rank.get(m.id, 0.0), (m.original_name or "").casefold(), m.id))
        matching_preview = [
            {
                "item_id": m.item_id or m.id,
                "asset_id": m.id,
                "title": m.title,
                "original_name": m.original_name,
                "format": m.package_format,
                "size_bytes": m.total_size_bytes,
            }
            for m in mems_sorted[:3]
        ]
        result_meta[a.id] = {
            "item_id": iid,
            "result_kind": "pack" if _is_pack(a) else "file",
            "product_kind": a.product_kind,
            "parent_context": parent_ctx,
            "matched_member_count": len(mems_sorted),
            "matching_members": matching_preview,
            "matching_members_cursor": cursor_for(3, mems_sorted[2].id, "files") if len(mems_sorted) > 3 else None,
            "association_status": assoc_by_item.get(iid),
        }

    has_more = (effective_offset + len(page_rows)) < total
    next_cursor = cursor_for(effective_offset + len(page_rows), page_rows[-1].id) if has_more and page_rows else None

    return {
        "items": page_items,
        "virtual_ids": [row.id for row in page_rows if isinstance(row, _VirtualSearchHit)],
        "page_order": [row.id for row in page_rows],
        "photo_group_ids": photo_ids,
        "photo_group_matches": photo_matches,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size if total > 0 else 0,
        "facets": _compute_facets(
            db, viewer_id, group_photos=group_photos, library_id=library_id, member_ids=member_ids,
            projected_ids=None if catalog_facets else [asset.id for asset in ordered],
            sequences=[] if catalog_facets else virtual_hits,
        ) if include_facets else {},
        "search_mode_actual": search_mode_actual,
        "fallback_reason": fallback_reason,
        "retrieval_evidence": retrieval_evidence,
        "result_mode": requested_result_mode,
        "requested_result_mode": requested_result_mode,
        "intent_reason": intent_reason,
        "catalog_generation": generation,
        "next_cursor": next_cursor,
        "result_meta": result_meta,
    }


def _grouped_page(db, stmt, membership, sort, rank_map, offset, page_size, anchor):
    # An ambiguous file cannot collapse results across multiple groups.
    eligible_members = select(
        membership.c.asset_id, func.min(membership.c.group_id).label("group_id"),
    ).group_by(membership.c.asset_id).having(func.count(func.distinct(membership.c.group_id)) == 1).subquery()
    group = eligible_members.c.group_id
    keys = _sort_columns(sort, grouped=True)
    if sort == "relevance" and rank_map:
        values = func.json_each(json.dumps(rank_map, separators=(",", ":"))).table_valued("key", "value")
        ranks = select(values.c.key, values.c.value).cte("photo_ranks").prefix_with("MATERIALIZED")
        stmt = stmt.outerjoin(ranks, ranks.c.key == Asset.id)
        keys = ((func.coalesce(ranks.c.value, 0.0), False), (Asset.id, False))
    projected = [field.label(f"sort_{idx}") for idx, (field, _) in enumerate(keys)]
    ranked = (
        stmt.outerjoin(eligible_members, eligible_members.c.asset_id == Asset.id)
        .with_only_columns(
            Asset.id.label("asset_id"), group, *projected,
            func.row_number().over(
                partition_by=func.coalesce(group, Asset.id),
                order_by=_sort_order(keys),
            ).label("row_number"),
        )
    ).subquery()
    winning = select(ranked).where(ranked.c.row_number == 1)
    winning_ids = winning.with_only_columns(ranked.c.asset_id)
    total = db.scalar(select(func.count()).select_from(winning.subquery())) or 0
    winning_keys = [(ranked.c[f"sort_{idx}"], reverse) for idx, (_, reverse) in enumerate(keys)]
    if anchor is not None:
        anchor_values = db.execute(winning.with_only_columns(*(field for field, _ in winning_keys)).where(
            ranked.c.asset_id == anchor,
        )).one_or_none()
        winning = winning.where(_after_sort_key(winning_keys, anchor_values))
    else:
        winning = winning.offset(offset)
    rows = db.execute(winning.order_by(*_sort_order(winning_keys)).limit(page_size + 1)).all()
    has_more = len(rows) > page_size
    rows = rows[:page_size]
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
    return [assets[row.asset_id] for row in rows], ids, matches, total, has_more, winning_ids


def search_components(
    db: Session,
    *,
    q: str | None = None,
    library_id: str | None = None,
    library_set_id: str | None = None,
    folder: str | None = None,
    folder_recursive: bool = True,
    kind: str | None = None,
    package_format: str | None = None,
    application: str | None = None,
    page: int = 1,
    page_size: int = 36,
    viewer_id: str | None = None,
    container_filters: tuple = (),
    min_size: int | None = None,
    max_size: int | None = None,
    include_facets: bool = False,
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
            CatalogOccurrence.state == "available",
            Asset.package_format == "zip",
            Asset.availability_status != "missing",
            *container_filters,
        )
    )
    if viewer_id is not None:
        stmt = stmt.where(
            asset_access(viewer_id, Operation.SEARCH),
            occurrence_access(CatalogOccurrence, Operation.SEARCH),
        )
    member_ids = member_scope(db, library_set_id, viewer_id, library_id)
    if member_ids is not None:
        stmt = stmt.where(Asset.library_id.in_(member_ids))
    if library_id:
        stmt = stmt.where(Asset.library_id == library_id)
    if folder:
        stmt = stmt.where(_folder_prefix_filter(folder, Library, recursive=folder_recursive))
    elif not folder_recursive:
        stmt = stmt.where(func.instr(Asset.relative_path, "/") == 0)
    if kind:
        stmt = stmt.where(CatalogItem.kind == kind)
    if package_format:
        stmt = stmt.where(CatalogItem.format == package_format)
    if application:
        stmt = stmt.where(CatalogItem.id.in_(select(CatalogApplication.item_id).where(
            CatalogApplication.application == application,
        )))
    if min_size is not None or max_size is not None:
        size = func.json_extract(CatalogItem.technical_json, "$.size_bytes")
        if min_size is not None:
            stmt = stmt.where(size >= min_size)
        if max_size is not None:
            stmt = stmt.where(size <= max_size)
    if q and q.strip():
        tokens = re.findall(r"[\w.+-]+", q.strip(), flags=re.UNICODE)[:12]
        for tok in tokens:
            stmt = stmt.where(or_(
                func.lower(CatalogOccurrence.member_key).contains(tok.lower(), autoescape=True),
                func.lower(Asset.title).contains(tok.lower(), autoescape=True),
                func.lower(Asset.relative_path).contains(tok.lower(), autoescape=True),
                func.lower(CatalogItem.kind).contains(tok.lower(), autoescape=True),
                func.lower(CatalogItem.format).contains(tok.lower(), autoescape=True),
            ))

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(
        stmt.order_by(asc(Asset.relative_path), asc(CatalogOccurrence.member_key), asc(CatalogOccurrence.id))
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    facets: dict[str, list] = {}
    if include_facets:
        kinds: Counter[str] = Counter()
        formats: Counter[str] = Counter()
        for kind, fmt, count in db.execute(
            stmt.with_only_columns(CatalogItem.kind, CatalogItem.format, func.count())
            .group_by(CatalogItem.kind, CatalogItem.format)
        ):
            kinds[kind] += count
            formats[fmt] += count
        facets = {
            "kinds": [{"value": value, "count": count} for value, count in sorted(kinds.items())],
            "formats": [{"value": value, "count": count} for value, count in sorted(formats.items())],
        }
    return {
        "rows": rows,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size if total > 0 else 0,
        "facets": facets,
    }


def _ue_version_sort(pair: tuple[str, int]) -> tuple[int, int]:
    try:
        major, minor = pair[0].split(".")
        return int(major), int(minor)
    except (AttributeError, ValueError):
        return 0, 0


def _counted_facets(db: Session, stmt, visible_library, library_id):
    """Aggregate ordinary file facets in SQLite without retaining one Python record per visible file."""
    rows = stmt.cte().prefix_with("MATERIALIZED")
    scoped = select(rows)
    if library_id:
        scoped = scoped.where(rows.c.library_id == library_id)
    members = scoped.cte().prefix_with("MATERIALIZED")
    directory = func.rtrim(func.rtrim(members.c.relative_path, func.replace(members.c.relative_path, "/", "")), "/")

    def counts(label, value):
        return select(literal(label), value, func.count()).where(value.is_not(None)).group_by(value)

    statement = counts("libraries", rows.c.library_id).union_all(
        counts("categories", members.c.category_id), counts("formats", members.c.package_format),
        counts("kinds", members.c.kind), counts("publishers", members.c.publisher),
        counts("versions", members.c.ue_versions_json), counts("directories", directory),
        select(literal("applications"), CatalogApplication.application, func.count(func.distinct(members.c.id)))
        .select_from(members).join(CatalogItem, CatalogItem.asset_id == members.c.id)
        .join(CatalogApplication, CatalogApplication.item_id == CatalogItem.id).group_by(CatalogApplication.application),
        select(literal("tags"), AssetTag.tag_id, func.count()).select_from(members)
        .join(AssetTag, AssetTag.asset_id == members.c.id).group_by(AssetTag.tag_id),
    )
    grouped = defaultdict(Counter)
    for label, key, count in db.execute(statement):
        if key:
            grouped[label][key] = count
    folders = Counter()
    for folder, count in grouped["directories"].items():
        while folder:
            folders[folder] += count
            folder = folder.rpartition("/")[0]
    versions = Counter()
    for raw, count in grouped["versions"].items():
        try:
            for version in json.loads(raw):
                versions[version] += count
        except (TypeError, ValueError):
            continue
    tags = []
    if grouped["tags"]:
        tags = [(slug, name, color, grouped["tags"][tid]) for tid, slug, name, color in db.execute(
            select(Tag.id, Tag.slug, Tag.name, Tag.color).where(Tag.id.in_(_id_values(grouped["tags"])))
        )]
        tags.sort(key=lambda row: (-row[3], row[1]))

    def values(pairs):
        return [{"value": key, "count": count} for key, count in pairs]

    by_count = lambda pair: (-pair[1], pair[0])
    return {
        "categories": [{"slug": slug, "name": name, "color": color, "count": grouped["categories"][cid]}
                       for cid, slug, name, color in db.execute(select(Category.id, Category.slug, Category.name,
                       Category.color).order_by(Category.sort_order, Category.name))],
        "libraries": [{"id": lid, "name": name, "health_status": health, "count": grouped["libraries"][lid]}
                      for lid, name, health in db.execute(select(Library.id, Library.name, Library.health_status)
                      .where(visible_library).order_by(Library.name))],
        "formats": values(sorted(grouped["formats"].items(), key=by_count)),
        "publishers": values(sorted(grouped["publishers"].items(), key=by_count)[:40]),
        "folders": values((key, folders[key]) for key in sorted(folders, key=str.casefold)[:100]),
        "kinds": values(sorted(grouped["kinds"].items())),
        "applications": values(sorted(grouped["applications"].items())),
        "ue_versions": values(sorted(versions.items(), key=_ue_version_sort, reverse=True)),
        "tags": [{"slug": slug, "name": name, "color": color, "count": n} for slug, name, color, n in tags[:50]],
    }


def _physical_facets(
    db: Session, visible, visible_library, library_id: str | None,
    group_photos: bool, projected_ids: Select | list[str] | None,
    sequences: list[_VirtualSearchHit],
    photo_cards: dict[str, set[str]],
) -> dict[str, Any]:
    """Read each visible physical facet row once and reuse its authorization for tags and applications."""
    stmt = (
        select(
            Asset.id, Asset.library_id, Asset.category_id, Asset.package_format, Asset.publisher,
            Asset.ue_versions_json, Asset.relative_path, CatalogItem.kind,
        )
        .outerjoin(CatalogItem, CatalogItem.asset_id == Asset.id)
    )
    if projected_ids is not None:
        stmt = stmt.where(Asset.id.in_(projected_ids if isinstance(projected_ids, Select) else _id_values(projected_ids)))
    else:
        stmt = stmt.where(visible)

    if not group_photos and not sequences:
        return _counted_facets(db, stmt, visible_library, library_id)
    rows = db.execute(stmt.execution_options(yield_per=256))
    library_cards: dict[str, set[str]] = defaultdict(set)
    categories: dict[str, set[str]] = defaultdict(set)
    formats: Counter[str] = Counter()
    publishers: Counter[str] = Counter()
    kinds: dict[str, set[str]] = defaultdict(set)
    versions: Counter[str] = Counter()
    paths: list[tuple[str]] = []
    asset_ids: list[str] = []
    card_ids: dict[str, str] = {}
    folder_cards: dict[str, set[str]] = defaultdict(set)
    visible_groups: set[str] = set()
    for asset_id, lib_id, category_id, fmt, publisher, ue_versions, path, kind in rows:
        is_card = not group_photos or kind != "photo_sidecar" or projected_ids is not None
        groups = photo_cards.get(asset_id, ())
        card_id = next(iter(groups)) if len(groups) == 1 else asset_id
        if is_card:
            library_cards[lib_id].add(card_id)
        if library_id and lib_id != library_id:
            continue
        asset_ids.append(asset_id)
        visible_groups.update(groups)
        if is_card:
            card_ids[asset_id] = card_id
            if photo_cards:
                if path:
                    pos = path.rfind("/")
                    while pos > 0:
                        folder_cards[path[:pos]].add(card_id)
                        pos = path.rfind("/", 0, pos)
            else:
                paths.append((path,))
            if category_id:
                categories[category_id].add(card_id)
            if kind:
                kinds[kind].add(card_id)
        if fmt:
            formats[fmt] += 1
        if publisher:
            publishers[publisher] += 1
        if ue_versions and ue_versions != "[]":
            try:
                versions.update(json.loads(ue_versions))
            except (TypeError, ValueError):
                pass
    for sequence in sequences:
        library_cards[sequence.library_id].add(sequence.id)
        if library_id and sequence.library_id != library_id:
            continue
        kinds[sequence.kind].add(sequence.id)
        formats[sequence.package_format] += 1
        if photo_cards:
            prefix = sequence.relative_path.rpartition("/")[0]
            while prefix:
                folder_cards[prefix].add(sequence.id)
                prefix = prefix.rpartition("/")[0]
        else:
            paths.append((sequence.relative_path,))

    tags = []
    applications: dict[str, set[str]] = defaultdict(set)
    if asset_ids:
        scoped_assets = func.json_each(json.dumps(asset_ids)).table_valued("value")
        tags = db.execute(
            select(Tag.slug, Tag.name, Tag.color, func.count(AssetTag.id))
            .join(AssetTag, AssetTag.tag_id == Tag.id)
            .where(AssetTag.asset_id.in_(select(scoped_assets.c.value)))
            .group_by(Tag.id)
            .order_by(desc(func.count(AssetTag.id)), Tag.name)
            .limit(50)
        ).all()
    if visible_groups:
        shared = db.execute(
            select(Tag.slug, Tag.name, Tag.color, func.count(func.distinct(AssetTag.item_id)))
            .join(AssetTag, AssetTag.tag_id == Tag.id)
            .where(AssetTag.asset_id.is_(None), AssetTag.item_id.in_(_id_values(visible_groups)))
            .group_by(Tag.id)
        )
        merged = {slug: (name, color, count) for slug, name, color, count in tags}
        for slug, name, color, count in shared:
            merged[slug] = (name, color, merged.get(slug, (name, color, 0))[2] + count)
        tags = [(slug, *values) for slug, values in sorted(merged.items(), key=lambda entry: (-entry[1][2], entry[1][0]))[:50]]
    if card_ids:
        for name, asset_id in db.execute(
            select(CatalogApplication.application, CatalogItem.asset_id)
            .join(CatalogItem, CatalogItem.id == CatalogApplication.item_id)
            .where(CatalogItem.asset_id.in_(_id_values(card_ids)))
            .distinct()
        ):
            applications[name].add(card_ids[asset_id])

    format_counts = sorted(formats.items(), key=lambda pair: (-pair[1], pair[0]))
    if group_photos and (raw_count := sum(formats[fmt] for fmt in RAW_FORMATS)):
        format_counts.insert(0, ("raw", raw_count))
    return {
        "categories": [
            {"slug": slug, "name": name, "color": color, "count": len(categories[cid])}
            for cid, slug, name, color in db.execute(
                select(Category.id, Category.slug, Category.name, Category.color)
                .order_by(Category.sort_order, Category.name)
            )
        ],
        "formats": [{"value": fmt, "count": count} for fmt, count in format_counts],
        "kinds": [{"value": kind, "count": len(kinds[kind])} for kind in sorted(kinds)],
        "applications": [{"value": name, "count": len(applications[name])} for name in sorted(applications)],
        "folders": [
            {"value": path, "count": len(folder_cards[path])}
            for path in sorted(folder_cards, key=str.casefold)[:100]
        ] if photo_cards else _rollup_folder_counts(paths),
        "publishers": [
            {"value": name, "count": count}
            for name, count in sorted(publishers.items(), key=lambda pair: (-pair[1], pair[0]))[:40]
        ],
        "libraries": [
            {"id": lid, "name": name, "health_status": health, "count": len(library_cards[lid])}
            for lid, name, health in db.execute(
                select(Library.id, Library.name, Library.health_status).where(visible_library).order_by(Library.name)
            )
        ],
        "tags": [{"slug": slug, "name": name, "color": color, "count": count} for slug, name, color, count in tags],
        "ue_versions": [
            {"value": version, "count": count}
            for version, count in sorted(versions.items(), key=_ue_version_sort, reverse=True)
        ],
    }


def _compute_facets(
    db: Session,
    viewer_id: str | None = None,
    *,
    group_photos: bool = False,
    library_id: str | None = None,
    member_ids: tuple[str, ...] | None = None,
    projected_ids: Select | list[str] | None = None,
    sequences: list[_VirtualSearchHit] | None = None,
) -> dict[str, Any]:
    visible = bulk_search_access(viewer_id) if viewer_id is not None else true()
    visible_library = library_access(Library.id, viewer_id) if viewer_id is not None else true()
    if member_ids is not None:
        visible = and_(visible, Asset.library_id.in_(member_ids))
        visible_library = and_(visible_library, Library.id.in_(member_ids))
    photo_cards: dict[str, set[str]] = defaultdict(set)
    if group_photos and viewer_id is not None and projected_ids is None and db.scalar(
        select(PhotoLink.group_id).limit(1)
    ) is not None:
        membership = photo_membership(viewer_id).subquery()
        for asset_id, group_id in db.execute(select(membership.c.asset_id, membership.c.group_id).distinct()):
            photo_cards[asset_id].add(group_id)
    return _physical_facets(
        db, visible, visible_library, library_id, group_photos, projected_ids, sequences or [], photo_cards,
    )
