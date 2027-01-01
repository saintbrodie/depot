"""Full-text FTS5 search engine, faceted filtering, and pluggable semantic search hook."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import Future
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PurePosixPath
from threading import Lock
from typing import Any, Protocol
from weakref import ref

from sqlalchemy import Integer, Select, and_, asc, case, column, desc, exists, func, literal, literal_column, or_, select, table, text, true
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
_FACET_CACHE_SIZE = 32
_facet_cache = OrderedDict()
_facet_cache_lock = Lock()
_pack_searches: dict[tuple, Future] = {}
_pack_searches_lock = Lock()


def _read_catalog_generation(db: Session) -> int | None:
    try:
        raw = db.execute(
            text("SELECT value_text FROM catalog_search_meta WHERE key = 'catalog_generation'")
        ).scalar()
        return int(raw) if raw is not None else None
    except Exception:
        return None


def get_catalog_generation(db: Session) -> int:
    generation = _read_catalog_generation(db)
    return generation if generation is not None else 1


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
    rels = db.scalars(select(Asset.relative_path).where(Asset.library_id == library_id).execution_options(yield_per=512))
    counts: dict[str, int] = {}
    for rel in rels:
        if not rel or "/" not in rel:
            continue
        folder = rel.rsplit("/", 1)[0]
        counts[folder] = counts.get(folder, 0) + 1
        parts = folder.split("/")
        for depth in range(1, len(parts)):
            counts.setdefault("/".join(parts[:depth]), 0)
    if counts:
        db.execute(
            text(
                "INSERT INTO catalog_folder_index "
                "(library_id, folder_path, parent_folder, depth, direct_item_count, updated_at) "
                "VALUES (:lid, :fp, :pf, :d, :cnt, :now)"
            ),
            [{"lid": library_id, "fp": folder, "pf": folder.rpartition("/")[0],
              "d": folder.count("/") + 1, "cnt": count, "now": now_iso} for folder, count in counts.items()],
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


def _casefold_sql(value):
    # Keep the Unicode sort while handling ASCII entirely in SQLite.
    return case((value.op("GLOB")("*[^ -~]*"), func.depot_casefold(value)), else_=func.lower(value))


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
    sql_rank = None
    if q and q.strip() and mode == "keyword" and not include_unreviewed:
        expression = _build_fts_match_expr(q)
        if expression:
            fts = table("assets_fts", column("asset_id"))
            score = literal_column("bm25(assets_fts, 10.0, 6.0, 3.0, 4.0, 3.0, 2.0, 5.0, 3.0, 2.0, 1.0)")
            matches = select(fts.c.asset_id, score.label("rank")).where(
                text("assets_fts MATCH :expr").bindparams(expr=expression),
            ).cte("keyword_matches").prefix_with("MATERIALIZED")
            clean = q.strip().casefold()
            exact_file = or_(func.lower(Asset.original_name) == clean, func.lower(Asset.relative_path) == clean)
            exact_title = func.lower(Asset.title) == clean
            exact = select(Asset.id.label("asset_id"), case((exact_file, -1000.0), else_=-500.0).label("rank")).where(
                or_(exact_file, exact_title),
            )
            if library_id:
                exact = exact.where(Asset.library_id == library_id)
            if member_ids is not None:
                exact = exact.where(Asset.library_id.in_(member_ids))
            hits = select(matches).union_all(exact).subquery()
            ranks = select(hits.c.asset_id, func.min(hits.c.rank).label("rank")).group_by(hits.c.asset_id).cte(
                "keyword_ranks",
            ).prefix_with("MATERIALIZED")
            stmt = stmt.join(ranks, ranks.c.asset_id == Asset.id)
            sql_rank = ranks.c.rank
        else:
            stmt = stmt.where(False)
    elif q and q.strip():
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

    def find_virtual_hits():
        if not (
            include_sequences and requested_result_mode != "files"
            and (intent != "file" or kind in {"image_sequence", "variant", "variant_kit", "font_family", "material_set"})
            and kind in (None, "image_sequence", "variant", "variant_kit", "font_family", "material_set")
            and not any((category_slug, subcategory, publisher, ue_version, application, has_link, has_preview is not None))
            and availability in (None, "available")
            and search_mode_actual != "semantic"
        ):
            return []
        return _search_virtual_groups(
            db, q=q, viewer_id=viewer_id, library_id=library_id, member_ids=member_ids, folder=folder, kind=kind,
            folder_recursive=folder_recursive, package_format=package_format, dimensions=dimensions, collection_id=collection_id,
            favorites_user_id=favorites_user_id, tag_slugs=tag_slugs, min_size=min_size, max_size=max_size,
        )

    virtual_hits = None if has_pack_graph else find_virtual_hits()
    needs_mode_projection = has_pack_graph or bool(virtual_hits) or requested_result_mode in ("packs", "files")
    if membership is not None and not needs_mode_projection:
        items, group_ids, matches, total, has_more, winning_ids = _grouped_page(
            db, stmt, membership, sort, rank_map, effective_offset, page_size, anchor, sql_rank=sql_rank,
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
            q=q,
            rank_map=rank_map,
            sql_rank=sql_rank,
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
            find_virtual_hits=find_virtual_hits,
            shared_query=(filters_hash, sort, requested_result_mode, page_size, effective_offset, anchor) if (
                has_pack_graph and viewer_id and sql_rank is not None and sort == "relevance"
                and catalog_facets and not group_photos and not anchor
                and library_set_id is None and collection_id is None and favorites_user_id is None and has_preview is None
            ) else None,
            current_policy_hash=current_policy_hash,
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
        total = db.scalar(select(func.count()).select_from(stmt.with_only_columns(Asset.id).subquery())) or 0
        keys = ((sql_rank, False), (Asset.id, False)) if sql_rank is not None and sort == "relevance" else _sort_columns(sort)
        if anchor is not None:
            anchor_values = db.execute(stmt.with_only_columns(*(field for field, _ in keys)).where(
                Asset.id == anchor,
            )).one_or_none()
            stmt = stmt.where(_after_sort_key(keys, anchor_values))
        else:
            stmt = stmt.offset(effective_offset)
        page_ids = list(db.scalars(stmt.with_only_columns(Asset.id).order_by(*_sort_order(keys)).limit(page_size + 1)))
        has_more = len(page_ids) > page_size
        page_ids = page_ids[:page_size]
        by_id = {asset.id: asset for asset in db.scalars(
            select(Asset).where(Asset.id.in_(page_ids)).options(*eager),
        )} if page_ids else {}
        items = [by_id[aid] for aid in page_ids if aid in by_id]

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


def _project_pack_page(
    db, stmt, *, sql_rank, rank_map, viewer_id, library_id, member_ids, result_mode,
    intent, intent_reason, q_clean, package_format, kind, photo_membership_cte, virtual_hits, sort, offset, anchor, page_size,
):
    """Rank, collapse and page physical and virtual cards in SQLite."""
    edges = (
        select(CatalogItem.asset_id.label("parent_id"), CatalogOccurrence.container_asset_id.label("child_id"),
               CatalogMembership.role, CatalogMembership.sort_order)
        .select_from(CatalogMembership)
        .join(CatalogItem, CatalogItem.id == CatalogMembership.parent_item_id)
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
        # Drive from the sparse memberships rather than the root occurrence index.
        .where(CatalogMembership.state == "active", func.length(CatalogOccurrence.member_key) == 0,
               CatalogItem.asset_id.is_not(None))
        .cte("pack_edges").prefix_with("MATERIALIZED")
    )
    ancillary = ("sidecar", "documentation")
    useful = select(edges).where(edges.c.role.not_in(ancillary)).cte("useful_pack_edges")
    wrapper = Asset.id.in_(select(edges.c.parent_id))
    lead = Asset.id.in_(select(edges.c.child_id).where(edges.c.role == "lead"))
    product_kind = func.coalesce(CatalogProduct.product_kind, "standalone")
    pack = or_(wrapper, and_(~lead, or_(product_kind.in_(_PACK_PRODUCT_KINDS), Library.library_type == "unreal")))
    item_columns = (Asset.id, CatalogItem.id.label("item_id"), product_kind.label("product_kind"))

    def with_products(query):
        return (query.join(Library, Library.id == Asset.library_id)
                .outerjoin(CatalogItem, CatalogItem.asset_id == Asset.id)
                .outerjoin(CatalogProduct, CatalogProduct.item_id == CatalogItem.id))

    # Keep Unicode title ordering consistent with the product projection.
    sort_columns = (
        _casefold_sql(Asset.title).label("title_key"), Asset.indexed_at,
        func.coalesce(Asset.source_mtime, 0).label("mtime_key"), Asset.total_size_bytes,
        Asset.view_count, Asset.download_count,
    )
    if rank_map:
        values = func.json_each(json.dumps(rank_map, separators=(",", ":"))).table_valued("key", "value")
        ranks = select(values.c.key, values.c.value).cte("retrieval_ranks").prefix_with("MATERIALIZED")
        stmt = stmt.join(ranks, ranks.c.key == Asset.id)
        sql_rank = ranks.c.value
    rank = sql_rank if sql_rank is not None else literal(0.0)
    if result_mode == "combined":
        if intent == "file":
            rank = rank - case((wrapper, 0.0), else_=5.0)
        elif intent_reason in ("product_phrase", "product_id"):
            rank = rank - case((pack, 20.0), else_=0.0)
    if not package_format and kind not in ("document", "photo_sidecar"):
        sidecar = or_(
            func.lower(Asset.original_name).in_(_SIDECAR_FILENAMES),
            func.lower(Asset.package_format).in_(_SIDECAR_EXTS),
            and_(Asset.id.in_(select(edges.c.child_id)), Asset.id.not_in(select(useful.c.child_id))),
        )
        if intent_reason == "exact_filename":
            sidecar = and_(sidecar, func.depot_casefold(Asset.original_name) != q_clean,
                           func.depot_casefold(Asset.relative_path) != q_clean)
        stmt = stmt.where(~sidecar)
    matched = with_products(stmt.with_only_columns(
        *item_columns, *sort_columns, pack.label("is_pack"), rank.label("rank"),
    )).cte("matched_pack_cards").prefix_with("MATERIALIZED")

    parent_conditions = []
    if viewer_id is not None:
        parent_conditions.append(asset_access(viewer_id))
    if member_ids is not None:
        parent_conditions.append(Asset.library_id.in_(member_ids))
    if library_id:
        parent_conditions.append(Asset.library_id == library_id)

    emitted = select(matched)
    if result_mode == "files":
        versions = select(1).where(AssetVersion.asset_id == matched.c.id).correlate(matched)
        emitted = emitted.where(
            matched.c.id.not_in(select(edges.c.parent_id)),
            ~and_(matched.c.is_pack, exists(versions),
                  ~exists(versions.where(AssetVersion.package_format != "extracted_folder"))),
        )
    elif result_mode == "packs" or intent != "file":
        promote = result_mode == "packs" or not q_clean or intent_reason == "product_phrase"
        direct_packs = select(matched.c.id).where(matched.c.is_pack)
        if promote:
            member_rank = select(useful.c.parent_id, func.min(matched.c.rank).label("best")).join(
                matched, matched.c.id == useful.c.child_id,
            ).where(useful.c.parent_id.not_in(direct_packs)).group_by(useful.c.parent_id).cte("pack_member_rank")
            promoted = with_products(select(
                *item_columns, *sort_columns, true().label("is_pack"),
                func.min(0.0, member_rank.c.best + (0.5 if result_mode == "packs" else -5.0)).label("rank"),
            ).join(member_rank, member_rank.c.parent_id == Asset.id).where(*parent_conditions)).cte("promoted_packs")
            all_packs = direct_packs.union_all(select(promoted.c.id))
        else:
            all_packs = direct_packs
        if result_mode == "packs":
            emitted = emitted.where(matched.c.is_pack)
        else:
            collapsed = select(useful.c.child_id).where(useful.c.parent_id.in_(all_packs))
            emitted = emitted.where(or_(matched.c.is_pack, matched.c.id.not_in(collapsed)))
            if promote:
                emitted = emitted.where(matched.c.id.not_in(select(promoted.c.id)))
        if promote:
            emitted = emitted.union_all(select(promoted))
    cards = emitted.cte("emitted_pack_cards")

    def order(cards):
        title = (cards.c.title_key, False)
        keys = {
            "name_asc": (title,),
            "name_desc": ((cards.c.title_key, True),),
            "size_desc": ((cards.c.total_size_bytes, True), title),
            "size_asc": ((cards.c.total_size_bytes, False), title),
            "popular": ((cards.c.download_count, True), (cards.c.view_count, True)),
            "modified_desc": ((cards.c.mtime_key, True),),
        }
        if sort == "relevance" and q_clean:
            return ((cards.c.rank, False), title, (cards.c.id, False))
        return (*keys.get(sort, ((cards.c.indexed_at, True), title)), (cards.c.id, False))

    projected = select(cards, literal(None).label("group_id"))
    photo_rows = None
    if photo_membership_cte is not None:
        eligible = select(photo_membership_cte.c.asset_id, func.min(photo_membership_cte.c.group_id).label("group_id")).group_by(
            photo_membership_cte.c.asset_id,
        ).having(func.count(func.distinct(photo_membership_cte.c.group_id)) == 1).cte("pack_photo_groups")
        group = eligible.c.group_id
        photo_rows = select(cards, group, func.row_number().over(
            partition_by=func.coalesce(group, cards.c.id), order_by=_sort_order(order(cards)),
        ).label("photo_position")).outerjoin(eligible, eligible.c.asset_id == cards.c.id).cte("pack_photo_cards")
        projected = select(*(photo_rows.c[c.key] for c in cards.c), photo_rows.c.group_id).where(
            photo_rows.c.photo_position == 1,
        )
    if virtual_hits:
        virtual_data = json.dumps([[
            hit.id, hit.title.casefold(), hit.indexed_at.isoformat(" ", timespec="microseconds") if hit.indexed_at else None,
            hit.source_mtime or 0, hit.total_size_bytes,
        ] for hit in virtual_hits], separators=(",", ":"))
        values = func.json_each(virtual_data).table_valued("value")
        virtual = select(*(func.json_extract(values.c.value, f"$[{index}]").label(name) for index, name in enumerate(
            ("id", "title_key", "indexed_at", "mtime_key", "total_size_bytes"),
        ))).cte("virtual_cards")
        frame_data = json.dumps({hit.id: hit.member_asset_ids for hit in virtual_hits}, separators=(",", ":"))
        groups = func.json_each(frame_data).table_valued("key", "value")
        frames = func.json_each(groups.c.value).table_valued("value")
        grouped_frames = select(groups.c.key.label("group_id"), frames.c.value.label("asset_id")).select_from(
            groups.join(frames, true()),
        ).cte("virtual_card_frames")
        frame_ranks = select(grouped_frames.c.group_id, func.min(func.coalesce(matched.c.rank, 0.0)).label("rank")).outerjoin(
            matched, matched.c.id == grouped_frames.c.asset_id,
        ).group_by(grouped_frames.c.group_id).cte("virtual_card_ranks")
        physical = photo_rows if photo_rows is not None else cards
        if result_mode == "combined":
            projected = projected.where(physical.c.id.not_in(select(grouped_frames.c.asset_id)))
        projected = projected.union_all(select(
            virtual.c.id, literal(None), literal("standalone"), virtual.c.title_key, virtual.c.indexed_at,
            virtual.c.mtime_key, virtual.c.total_size_bytes, literal(0), literal(0), literal(False),
            func.coalesce(frame_ranks.c.rank, 0.0) - 0.1, literal(None),
        ).outerjoin(frame_ranks, frame_ranks.c.group_id == virtual.c.id))
    projected = projected.cte("projected_pack_cards")
    keys = order(projected)
    sort_order = _sort_order(keys)
    if anchor is not None:
        numbered = select(projected, func.row_number().over(order_by=sort_order).label("position")).cte("pack_positions")
        position = select(numbered.c.position).where(numbered.c.id == anchor).scalar_subquery()
        # Resolve the anchor against the same projection used to page the results.
        page = select(numbered).where(numbered.c.position > position).order_by(numbered.c.position).limit(page_size)
        page = page.cte("pack_page")
        totals = select(func.count().label("total"), position.label("anchor_position")).select_from(numbered).cte()
        page_order = [page.c.position]
    else:
        page = select(projected).order_by(*sort_order).offset(offset).limit(page_size).cte("pack_page")
        totals = select(func.count().label("total"), literal(None, Integer).label("anchor_position")).select_from(projected).cte()
        page_order = _sort_order(order(page))
    # Reuse the matched CTE to collect at most three children for each page pack.
    member_rows = select(
        useful.c.parent_id, matched.c.item_id, Asset.id, Asset.title, Asset.original_name,
        Asset.package_format, Asset.total_size_bytes,
        func.count().over(partition_by=useful.c.parent_id).label("member_count"),
        func.row_number().over(partition_by=useful.c.parent_id, order_by=(
            matched.c.rank, _casefold_sql(Asset.original_name), Asset.id,
        )).label("position"),
    ).select_from(useful).join(matched, matched.c.id == useful.c.child_id).join(Asset, Asset.id == matched.c.id).where(
        useful.c.parent_id.in_(select(page.c.id).where(page.c.is_pack)),
    ).subquery()
    member_preview = select(
        member_rows.c.parent_id, func.max(member_rows.c.member_count).label("member_count"),
        func.json_group_array(func.json_array(
            member_rows.c.position, member_rows.c.item_id, member_rows.c.id, member_rows.c.title,
            member_rows.c.original_name, member_rows.c.package_format, member_rows.c.total_size_bytes,
        )).label("members_json"),
    ).where(member_rows.c.position <= 3).group_by(member_rows.c.parent_id).subquery()
    rows = db.execute(
        select(page, totals, member_preview.c.member_count, member_preview.c.members_json)
        .select_from(totals.outerjoin(page, true()).outerjoin(member_preview, member_preview.c.parent_id == page.c.id))
        .order_by(*page_order),
    ).all()
    total = rows[0].total
    if anchor is not None:
        offset = rows[0].anchor_position
        if offset is None:
            raise CursorMismatchError("Cursor anchor is no longer visible; restart_required")
    rows = [row for row in rows if row.id is not None]
    virtual_ids = {hit.id for hit in virtual_hits}
    photo_ids = {row.id: row.group_id for row in rows if row.group_id}
    photo_matches = defaultdict(list)
    if photo_ids:
        for aid, gid in db.execute(select(photo_rows.c.id, photo_rows.c.group_id).where(
            photo_rows.c.group_id.in_(set(photo_ids.values())),
        ).order_by(photo_rows.c.group_id, photo_rows.c.photo_position)):
            photo_matches[gid].append(aid)
    return rows, photo_ids, photo_matches, total, offset, select(projected.c.id).where(
        projected.c.id.not_in(virtual_ids),
    )


def _load_pack_cards(db, rows, virtual_ids, viewer_id, member_ids, library_id):
    ids = [row.id for row in rows if row.id not in virtual_ids]
    assets = {asset.id: asset for asset in db.scalars(
        select(Asset).where(Asset.id.in_(ids)).options(*_asset_summary_eager_options()),
    )} if ids else {}

    parents = {}
    if ids:
        page_edges = db.execute(
            select(CatalogOccurrence.container_asset_id.label("child_id"), CatalogItem.asset_id.label("parent_id"),
                   CatalogMembership.role)
            .select_from(CatalogOccurrence)
            .join(CatalogMembership, CatalogMembership.occurrence_id == CatalogOccurrence.id)
            .join(CatalogItem, CatalogItem.id == CatalogMembership.parent_item_id)
            .where(CatalogOccurrence.container_asset_id.in_(ids), func.length(CatalogOccurrence.member_key) == 0,
                   CatalogMembership.state == "active", CatalogItem.asset_id.is_not(None))
            .order_by(CatalogMembership.sort_order, CatalogItem.asset_id, CatalogMembership.role),
        ).all()
        if page_edges:
            statement = (
                select(Asset.id, CatalogItem.id.label("item_id"), Asset.title,
                       func.coalesce(CatalogProduct.product_kind, "standalone").label("product_kind"))
                .outerjoin(CatalogItem, CatalogItem.asset_id == Asset.id)
                .outerjoin(CatalogProduct, CatalogProduct.item_id == CatalogItem.id)
                .where(Asset.id.in_({edge.parent_id for edge in page_edges}))
            )
            if viewer_id is not None:
                statement = statement.where(asset_access(viewer_id))
            if member_ids is not None:
                statement = statement.where(Asset.library_id.in_(member_ids))
            if library_id:
                statement = statement.where(Asset.library_id == library_id)
            allowed = {row.id: row for row in db.execute(statement)}
            for edge in page_edges:
                parent = allowed.get(edge.parent_id)
                if parent is not None:
                    parents.setdefault(edge.child_id, {
                        "item_id": parent.item_id or parent.id, "asset_id": parent.id, "title": parent.title,
                        "product_kind": parent.product_kind, "role": edge.role,
                    })
    return assets, parents


def _share_pack_projection(key, project):
    """Coalesce overlapping reads of one authorized page without caching results after the read."""
    with _pack_searches_lock:
        pending = _pack_searches.get(key)
        owner = None
        if pending is None and len(_pack_searches) < _FACET_CACHE_SIZE:
            owner = _pack_searches[key] = Future()
    if pending is not None:
        return pending.result()
    if owner is None:
        return project()
    try:
        result = project()
        owner.set_result(result)
        return result
    except BaseException as exc:
        owner.set_exception(exc)
        raise
    finally:
        with _pack_searches_lock:
            del _pack_searches[key]


def _execute_product_aware_search(
    db: Session,
    *,
    stmt,
    q: str | None,
    rank_map: dict[str, float],
    sql_rank,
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
    virtual_hits: list[_VirtualSearchHit] | None,
    find_virtual_hits,
    shared_query,
    current_policy_hash,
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

    def project():
        hits = find_virtual_hits() if virtual_hits is None else virtual_hits
        projection = _project_pack_page(
            db, stmt, sql_rank=sql_rank, rank_map=rank_map, viewer_id=viewer_id, library_id=library_id,
            member_ids=member_ids, result_mode=requested_result_mode, intent=intent, intent_reason=intent_reason,
            q_clean=q_clean, package_format=package_format, kind=kind, photo_membership_cte=photo_membership_cte,
            virtual_hits=hits, sort=sort, offset=effective_offset, anchor=anchor, page_size=page_size,
        )
        return projection, hits

    with _search_snapshot(db, enabled=shared_query is not None) as engine:
        if engine is not None and _read_catalog_generation(db) == generation:
            key = (ref(engine), viewer_id, generation, current_policy_hash(), *shared_query)
            projection, hits = _share_pack_projection(key, project)
        else:
            projection, hits = project()
        rows, photo_ids, photo_matches, total, effective_offset, facet_ids = projection
        virtual_ids = {hit.id for hit in hits}
        assets, parents = _load_pack_cards(db, rows, virtual_ids, viewer_id, member_ids, library_id)
        facets = _compute_facets(
            db, viewer_id, group_photos=group_photos, library_id=library_id, member_ids=member_ids,
            projected_ids=None if catalog_facets else facet_ids,
            sequences=[] if catalog_facets else hits,
        ) if include_facets else {}
    physical_rows = [row for row in rows if row.id in assets]
    associations = _page_associations(db, physical_rows)
    meta = {}
    for row in physical_rows:
        matched = sorted(json.loads(row.members_json)) if row.members_json else []
        count = row.member_count or 0
        meta[row.id] = {
            "item_id": row.item_id or row.id, "result_kind": "pack" if row.is_pack else "file",
            "product_kind": row.product_kind, "parent_context": parents.get(row.id),
            "matched_member_count": count, "matching_members": [{
                "item_id": item_id or asset_id, "asset_id": asset_id, "title": title,
                "original_name": name, "format": package, "size_bytes": size,
            } for _, item_id, asset_id, title, name, package, size in matched],
            "matching_members_cursor": cursor_for(3, matched[2][2], "files") if count > 3 else None,
            "association_status": associations.get(row.item_id),
        }
    end = effective_offset + len(rows)
    return {
        "items": [assets[row.id] for row in physical_rows],
        "virtual_ids": [row.id for row in rows if row.id in virtual_ids],
        "page_order": [row.id for row in rows],
        "photo_group_ids": photo_ids, "photo_group_matches": photo_matches,
        "total": total, "page": page, "page_size": page_size, "total_pages": (total + page_size - 1) // page_size,
        "facets": facets,
        "search_mode_actual": search_mode_actual, "fallback_reason": fallback_reason,
        "retrieval_evidence": retrieval_evidence, "result_mode": requested_result_mode,
        "requested_result_mode": requested_result_mode, "intent_reason": intent_reason,
        "catalog_generation": generation, "result_meta": meta,
        "next_cursor": cursor_for(end, rows[-1].id) if rows and end < total else None,
    }


def _grouped_page(db, stmt, membership, sort, rank_map, offset, page_size, anchor, *, sql_rank=None):
    # An ambiguous file cannot collapse results across multiple groups.
    eligible_members = select(
        membership.c.asset_id, func.min(membership.c.group_id).label("group_id"),
    ).group_by(membership.c.asset_id).having(func.count(func.distinct(membership.c.group_id)) == 1).subquery()
    group = eligible_members.c.group_id
    keys = _sort_columns(sort, grouped=True)
    if sort == "relevance" and sql_rank is not None:
        keys = ((sql_rank, False), (Asset.id, False))
    elif sort == "relevance" and rank_map:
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


def _page_associations(db, rows):
    item_ids = [row.item_id for row in rows if row.item_id is not None]
    associations = {}
    if item_ids:
        for item_id, state in db.execute(
            select(CatalogProductSource.item_id, CatalogProductSource.association_state)
            .where(CatalogProductSource.item_id.in_(item_ids))
        ):
            if associations.get(item_id) not in ("verified_local", "confirmed"):
                associations[item_id] = state
    return associations


@contextmanager
def _search_snapshot(db: Session, *, enabled=True):
    """Read revision keys and results from the same committed SQLite snapshot."""
    if not enabled or db.new or db.dirty or db.deleted:
        yield None
        return
    connection = db.connection()
    if db.info.get("search_read_snapshot"):
        yield connection.engine
        return
    driver = connection.connection.driver_connection
    if connection.dialect.name != "sqlite" or driver.in_transaction:
        yield None
        return
    driver.execute("BEGIN").close()
    db.info["search_read_snapshot"] = True
    try:
        yield connection.engine
    finally:
        db.info.pop("search_read_snapshot")
        driver.rollback()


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
    cacheable = projected_ids is None and not sequences and viewer_id is not None
    with _search_snapshot(db, enabled=cacheable) as engine:
        if engine is None:
            return _read_facets(db, viewer_id, group_photos, library_id, member_ids, projected_ids, sequences)
        generation = _read_catalog_generation(db)
        if generation is None:
            return _read_facets(db, viewer_id, group_photos, library_id, member_ids, projected_ids, sequences)
        revision = permission_revision(
            db, viewer_id, library_id, frozenset({Operation.SEARCH}), member_ids,
            include_library_metadata=True, include_photo_permissions=group_photos,
        )
        key = (ref(engine), viewer_id, library_id, member_ids, group_photos, generation, revision)
        with _facet_cache_lock:
            cached = _facet_cache.get(key)
            if cached is not None:
                _facet_cache.move_to_end(key)
        if cached is not None:
            return deepcopy(cached)
        facets = _read_facets(db, viewer_id, group_photos, library_id, member_ids, None, None)
        with _facet_cache_lock:
            _facet_cache[key] = deepcopy(facets)
            _facet_cache.move_to_end(key)
            if len(_facet_cache) > _FACET_CACHE_SIZE:
                _facet_cache.popitem(last=False)
        return facets


def _read_facets(db, viewer_id, group_photos, library_id, member_ids, projected_ids, sequences):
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
