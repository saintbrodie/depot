"""Incremental, offline-safe, non-destructive asset indexer and library relocation service."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.services.catalog import sync_physical_item

from app.config import get_settings
from app.core.path_guard import check_library_accessibility, safe_resolve_under_root
from app.models.asset import Asset, AssetLink, AssetPreview, AssetVersion
from app.models.library import Library, LibraryRelocationLog
from app.models.taxonomy import Category
from app.services.discovery import DiscoveredAsset, discover_assets, merge_discovery_config
from app.services.search import sync_asset_fts

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _generate_local_thumbnail(
    source_path: Path,
    asset_id: str,
    preview_id: str,
    max_width: int = 800,
) -> tuple[str | None, int | None, int | None]:
    """Read an image from read-only source storage and save a WebP thumbnail in Depot's cache."""
    settings = get_settings()
    out_dir = settings.thumbnails_dir / asset_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{preview_id}.webp"
    try:
        with Image.open(source_path) as img:
            w, h = img.size
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            if w > max_width:
                ratio = max_width / float(w)
                img = img.resize((max_width, max(1, int(h * ratio))), Image.Resampling.LANCZOS)
            img.save(out_file, format="WEBP", quality=82, method=4)
            tw, th = img.size
        rel_cache = f"{asset_id}/{preview_id}.webp"
        return rel_cache, tw, th
    except Exception as exc:
        logger.debug("Thumbnail conversion failed for %s: %s", source_path, exc)
        return None, None, None


def _upsert_discovered_asset(
    db: Session,
    library: Library,
    cat_map: dict[str, Category],
    disc: DiscoveredAsset,
    force: bool = False,
) -> str:
    """Upsert a discovered asset incrementally. Returns 'added' | 'updated' | 'skipped'."""
    existing = db.scalar(
        select(Asset).where(
            Asset.library_id == library.id,
            Asset.relative_path == disc.relative_path,
        )
    )
    now = _utcnow()

    if existing is not None:
        was_offline = existing.availability_status != "available"
        unchanged = (
            not force
            and existing.content_fingerprint == disc.content_fingerprint
            and existing.availability_status == "available"
        )
        if unchanged:
            sync_physical_item(db, library, existing)
            return "skipped"

        overrides = set(json.loads(existing.manual_override_fields_json or "[]"))
        if "title" not in overrides:
            existing.title = disc.title
        if "description" not in overrides and disc.description and not existing.description:
            existing.description = disc.description
        if "publisher" not in overrides and disc.publisher and not existing.publisher:
            existing.publisher = disc.publisher
        if "category_id" not in overrides:
            cat = cat_map.get(disc.category_slug) or cat_map.get("miscellaneous")
            existing.category_id = cat.id if cat else None
        if "subcategory" not in overrides:
            existing.subcategory = disc.subcategory

        existing.original_name = disc.original_name
        existing.slug = disc.slug
        existing.package_format = disc.package_format
        existing.total_size_bytes = disc.total_size_bytes
        existing.file_count = disc.file_count
        existing.source_mtime = disc.source_mtime
        existing.content_fingerprint = disc.content_fingerprint
        existing.ue_versions_json = json.dumps(disc.ue_versions)
        # Preserve enriched technical metadata keys
        merged_meta = json.loads(existing.technical_metadata_json or "{}")
        merged_meta.update(disc.technical_metadata)
        existing.technical_metadata_json = json.dumps(merged_meta)
        existing.availability_status = "available"
        existing.indexed_at = now
        asset = existing
        outcome = "updated" if not was_offline else "updated"
    else:
        cat = cat_map.get(disc.category_slug) or cat_map.get("miscellaneous")
        asset = Asset(
            library_id=library.id,
            relative_path=disc.relative_path,
            slug=disc.slug,
            title=disc.title,
            original_name=disc.original_name,
            description=disc.description,
            publisher=disc.publisher,
            category_id=cat.id if cat else None,
            subcategory=disc.subcategory,
            package_format=disc.package_format,
            total_size_bytes=disc.total_size_bytes,
            file_count=disc.file_count,
            source_mtime=disc.source_mtime,
            content_fingerprint=disc.content_fingerprint,
            ue_versions_json=json.dumps(disc.ue_versions),
            technical_metadata_json=json.dumps(disc.technical_metadata),
            availability_status="available",
            enrichment_status="pending" if disc.links else "no_link",
            indexed_at=now,
        )
        db.add(asset)
        db.flush()
        outcome = "added"

    sync_physical_item(db, library, asset)

    # Sync versions
    existing_vers = {v.relative_path: v for v in asset.versions}
    seen_ver_paths: set[str] = set()
    for dv in disc.versions:
        seen_ver_paths.add(dv.relative_path)
        ev = existing_vers.get(dv.relative_path)
        if ev:
            ev.label = dv.label
            ev.ue_version = dv.ue_version
            ev.package_format = dv.package_format
            ev.part_paths_json = json.dumps(dv.part_paths)
            ev.size_bytes = dv.size_bytes
            ev.source_mtime = dv.source_mtime
            ev.is_primary = dv.is_primary
            ev.availability_status = "available"
        else:
            db.add(
                AssetVersion(
                    asset_id=asset.id,
                    label=dv.label,
                    ue_version=dv.ue_version,
                    package_format=dv.package_format,
                    relative_path=dv.relative_path,
                    part_paths_json=json.dumps(dv.part_paths),
                    size_bytes=dv.size_bytes,
                    source_mtime=dv.source_mtime,
                    is_primary=dv.is_primary,
                    availability_status="available",
                )
            )
    for rel_p, ev in existing_vers.items():
        if rel_p not in seen_ver_paths:
            ev.availability_status = "missing"

    # Sync links (never overwrite status of already-checked links)
    existing_urls = {lnk.normalized_url for lnk in asset.links}
    for dl in disc.links:
        if dl.normalized_url not in existing_urls:
            db.add(
                AssetLink(
                    asset_id=asset.id,
                    url=dl.url,
                    normalized_url=dl.normalized_url,
                    marketplace=dl.marketplace,
                    source_file=dl.source_file,
                    title_hint=dl.title_hint,
                    status="broken" if dl.suspected_dead else "unchecked",
                    last_error="Shortcut title suggests listing is no longer found" if dl.suspected_dead else None,
                )
            )
            existing_urls.add(dl.normalized_url)

    # Sync local previews (generate WebP thumbnails into separate Depot cache)
    existing_previews = {
        p.source_relative_path: p for p in asset.previews if p.source_relative_path
    }
    has_primary_img = any(p.is_primary and p.media_type == "image" for p in asset.previews)
    for idx, dp in enumerate(disc.previews):
        if dp.relative_path in existing_previews:
            continue
        preview = AssetPreview(
            asset_id=asset.id,
            media_type=dp.media_type,
            origin="local",
            source_relative_path=dp.relative_path,
            mime_type="video/mp4" if dp.media_type == "video" else "image/webp",
            is_primary=(dp.is_primary and not has_primary_img),
            sort_order=idx,
        )
        db.add(preview)
        db.flush()
        if dp.media_type == "image":
            try:
                abs_img = safe_resolve_under_root(library.root_path, dp.relative_path)
                if abs_img.is_file():
                    cached_rel, w, h = _generate_local_thumbnail(abs_img, asset.id, preview.id)
                    if cached_rel:
                        preview.cached_filename = cached_rel
                        preview.width = w
                        preview.height = h
                        if preview.is_primary:
                            has_primary_img = True
            except Exception:
                pass

    sync_asset_fts(db, asset.id)
    return outcome


def scan_library(
    db: Session,
    library_id: str,
    force: bool = False,
    compute_dir_sizes: bool | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Perform an incremental, offline-safe, non-destructive scan of a library."""
    library = db.get(Library, library_id)
    if library is None:
        raise ValueError(f"Library not found: {library_id}")

    if progress_cb:
        progress_cb(0, 0, "Checking read-only storage health")

    access = check_library_accessibility(library.root_path)
    library.last_health_check_at = _utcnow()
    if access.resolved_unc and not library.unc_path:
        library.unc_path = access.resolved_unc

    if not access.accessible:
        # CRITICAL: Never delete catalog records when a network share goes offline!
        library.health_status = "offline"
        library.last_error = access.error
        existing_assets = db.scalars(select(Asset).where(Asset.library_id == library.id)).all()
        for a in existing_assets:
            a.availability_status = "offline"
        db.commit()
        return {
            "status": "offline",
            "error": access.error,
            "preserved_assets": len(existing_assets),
            "added": 0,
            "updated": 0,
            "skipped": 0,
            "marked_missing": 0,
        }

    library.health_status = access.status
    library.last_error = None
    db.commit()

    settings = get_settings()
    override = json.loads(library.discovery_config_json or "{}")
    if compute_dir_sizes is not None:
        override["compute_dir_sizes"] = compute_dir_sizes
    elif "compute_dir_sizes" not in override:
        override["compute_dir_sizes"] = settings.compute_dir_sizes
    override.setdefault("dir_size_timeout_sec", settings.dir_size_timeout_sec)

    if progress_cb:
        progress_cb(0, 0, f"Discovering assets under {library.root_path}")

    discovered, warnings = discover_assets(library.root_path, config_override=override)
    total = len(discovered)

    cat_map = {c.slug: c for c in db.scalars(select(Category)).all()}
    added = 0
    updated = 0
    skipped = 0
    seen_rel_paths: set[str] = set()

    for idx, disc in enumerate(discovered, start=1):
        seen_rel_paths.add(disc.relative_path)
        res = _upsert_discovered_asset(db, library, cat_map, disc, force=force)
        if res == "added":
            added += 1
        elif res == "updated":
            updated += 1
        else:
            skipped += 1

        if idx % 20 == 0 or idx == total:
            db.commit()
            if progress_cb:
                progress_cb(idx, total, f"Indexed {idx}/{total} assets ({added} new, {updated} updated)")

    # Mark assets no longer present on this healthy online share as 'missing' (never auto-delete!)
    marked_missing = 0
    all_lib_assets = db.scalars(select(Asset).where(Asset.library_id == library.id)).all()
    for a in all_lib_assets:
        if a.relative_path not in seen_rel_paths and not a.is_demo:
            if a.availability_status != "missing":
                a.availability_status = "missing"
                marked_missing += 1

    # Recompute rollup stats
    library.last_scan_at = _utcnow()
    library.asset_count = db.scalar(select(func.count(Asset.id)).where(Asset.library_id == library.id)) or 0
    library.total_size_bytes = (
        db.scalar(select(func.coalesce(func.sum(Asset.total_size_bytes), 0)).where(Asset.library_id == library.id))
        or 0
    )
    db.commit()

    return {
        "status": "completed",
        "discovered": total,
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "marked_missing": marked_missing,
        "warnings": warnings[:50],
        "asset_count": library.asset_count,
        "total_size_bytes": library.total_size_bytes,
    }


def reindex_single_asset(db: Session, asset_id: str) -> dict[str, Any]:
    """Refresh a single asset record from read-only storage without scanning the whole library."""
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise ValueError("Asset not found")
    library = db.get(Library, asset.library_id)
    if library is None:
        raise ValueError("Library not found")

    access = check_library_accessibility(library.root_path)
    if not access.accessible:
        asset.availability_status = "offline"
        library.health_status = "offline"
        library.last_error = access.error
        db.commit()
        return {"status": "offline", "error": access.error}

    try:
        abs_path = safe_resolve_under_root(library.root_path, asset.relative_path)
    except Exception as exc:
        return {"status": "error", "error": str(exc)}

    if not abs_path.exists():
        asset.availability_status = "missing"
        db.commit()
        return {"status": "missing"}

    cfg = merge_discovery_config(json.loads(library.discovery_config_json or "{}"))
    cat_map = {c.slug: c for c in db.scalars(select(Category)).all()}
    warnings: list[str] = []

    from app.services.discovery import (
        _build_asset_from_archive_group,
        _build_asset_from_directory,
        _classify_directory,
    )

    if abs_path.is_dir():
        rel_parts = asset.relative_path.split("/")
        _, descriptor, links, reason = _classify_directory(abs_path, rel_parts, cfg)
        disc = _build_asset_from_directory(
            Path(library.root_path), abs_path, rel_parts, descriptor, links, reason, cfg, warnings
        )
    else:
        class _FakeEntry:
            def __init__(self, p: Path):
                self.name = p.name
                self.path = str(p)
            def stat(self, follow_symlinks=False):
                return abs_path.stat()
        disc = _build_asset_from_archive_group(Path(library.root_path), abs_path.name, [_FakeEntry(abs_path)], cfg)  # type: ignore[arg-type]

    outcome = _upsert_discovered_asset(db, library, cat_map, disc, force=True)
    db.commit()
    return {"status": "completed", "outcome": outcome, "warnings": warnings}


def preview_library_relocation(db: Session, library_id: str, new_root_path: str) -> dict[str, Any]:
    """Verify a proposed new library root path and reconcile against existing relative paths."""
    library = db.get(Library, library_id)
    if library is None:
        raise ValueError("Library not found")

    access = check_library_accessibility(new_root_path)
    if not access.accessible:
        return {
            "accessible": False,
            "error": access.error,
            "old_root_path": library.root_path,
            "new_root_path": new_root_path,
            "resolved_unc": access.resolved_unc,
            "matched_count": 0,
            "missing_count": 0,
            "new_count": 0,
        }

    existing_assets = db.scalars(select(Asset).where(Asset.library_id == library.id)).all()
    existing_rels = {a.relative_path for a in existing_assets}

    matched = 0
    missing_samples: list[str] = []
    for a in existing_assets:
        try:
            cand = safe_resolve_under_root(new_root_path, a.relative_path)
            if cand.exists():
                matched += 1
            else:
                if len(missing_samples) < 25:
                    missing_samples.append(a.relative_path)
        except Exception:
            if len(missing_samples) < 25:
                missing_samples.append(a.relative_path)

    cfg = json.loads(library.discovery_config_json or "{}")
    cfg["compute_dir_sizes"] = False
    discovered, _ = discover_assets(new_root_path, config_override=cfg)
    new_paths = [d.relative_path for d in discovered if d.relative_path not in existing_rels]

    return {
        "accessible": True,
        "latency_ms": access.latency_ms,
        "old_root_path": library.root_path,
        "new_root_path": new_root_path,
        "resolved_unc": access.resolved_unc,
        "total_existing": len(existing_assets),
        "matched_count": matched,
        "missing_count": len(existing_assets) - matched,
        "new_count": len(new_paths),
        "missing_samples": missing_samples,
        "new_samples": new_paths[:25],
    }


def apply_library_relocation(
    db: Session,
    library_id: str,
    new_root_path: str,
    new_unc_path: str | None = None,
    performed_by: str | None = None,
) -> dict[str, Any]:
    """Relocate a library root in-place, preserving 100% of asset IDs, tags, collections, previews & history."""
    library = db.get(Library, library_id)
    if library is None:
        raise ValueError("Library not found")

    preview = preview_library_relocation(db, library_id, new_root_path)
    if not preview["accessible"]:
        raise ValueError(f"New path is not accessible: {preview.get('error')}")

    old_root = library.root_path
    old_unc = library.unc_path
    final_unc = (new_unc_path or "").strip() or preview.get("resolved_unc")

    library.root_path = new_root_path.strip()
    library.unc_path = final_unc
    library.health_status = "online"
    library.last_health_check_at = _utcnow()
    library.last_error = None

    # Update availability of existing assets without touching IDs, tags, collections, notes, previews, or history
    existing_assets = db.scalars(select(Asset).where(Asset.library_id == library.id)).all()
    for a in existing_assets:
        try:
            cand = safe_resolve_under_root(library.root_path, a.relative_path)
            a.availability_status = "available" if cand.exists() else "missing"
        except Exception:
            a.availability_status = "missing"

    log = LibraryRelocationLog(
        library_id=library.id,
        old_root_path=old_root,
        new_root_path=library.root_path,
        old_unc_path=old_unc,
        new_unc_path=final_unc,
        matched_count=preview["matched_count"],
        missing_count=preview["missing_count"],
        new_count=preview["new_count"],
        performed_by=performed_by,
    )
    db.add(log)
    db.commit()

    return {
        "status": "relocated",
        "library_id": library.id,
        "old_root_path": old_root,
        "new_root_path": library.root_path,
        "new_unc_path": final_unc,
        "matched_count": preview["matched_count"],
        "missing_count": preview["missing_count"],
        "new_count": preview["new_count"],
    }
