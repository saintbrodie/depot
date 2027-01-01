"""Incremental, offline-safe, non-destructive asset indexer and library relocation service."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections import deque
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from PIL import Image
from sqlalchemy import and_, event, func, select, text
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.core.path_guard import PathSecurityError, check_library_accessibility, safe_resolve_under_root
from app.models.asset import Asset, AssetLink, AssetPreview, AssetVersion
from app.models.catalog import CatalogApplication, CatalogLegacyMapping, CatalogOccurrence, CatalogProduct, CatalogItem, CatalogScanCoverage
from app.models.library import Library, LibraryRelocationLog
from app.models.taxonomy import Category
from app.services.catalog import (
    deduplicated_storage_bytes,
    resolve_catalog_item,
    resolve_item_id_for_asset,
    sync_catalog_relationships,
    sync_discovered_groups,
    sync_legacy_sequence_frame,
    sync_physical_item,
    sync_product_sources_from_links,
    sync_zip_member_items,
)
from app.services.discovery import DiscoveredAsset
from app.services.format_inspection import queue_format_inspection
from app.services.handler_contracts import CoverageGap, DiscoveryRequest, ResourceLimits, ScanCoverage, ScanStatus
from app.services.handlers import library_reader, observe_library
from app.services.media_inspectors import (
    _inspect_font,
    _inspect_psd,
    _inspect_texture,
    extract_video_poster_webp,
    inspect_gif,
    sanitize_svg_bytes,
)
from app.core.managed_cache import stage_preview
from app.services.photo_groups import sync_photo_groups
from app.services.photography import PhotographyHandler, render_photo_preview
from app.services.search import sync_asset_fts
from app.services.source_observations import SourceObservations
from app.services.scope_rules import scope_visible
from app.services.catalog_access import refresh_scope_projection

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
    out_file = out_dir / f"{preview_id}.webp"
    try:
        Image.MAX_IMAGE_PIXELS = settings.max_image_pixels
        if source_path.suffix.casefold() == ".gif":
            poster = next(iter(inspect_gif(source_path).outputs), None)
            if not poster or not poster.content_bytes:
                return None, None, None
            with stage_preview(out_file) as output:
                output.write(poster.content_bytes)
            return f"{asset_id}/{preview_id}.webp", poster.width, poster.height
        with Image.open(source_path) as img:
            w, h = img.size
            if w <= 0 or h <= 0 or w * h > settings.max_image_pixels:
                logger.debug("Skipping local thumbnail exceeding pixel limit (%dx%d) for %s", w, h, source_path)
                return None, None, None
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            if w > max_width:
                ratio = max_width / float(w)
                img = img.resize((max_width, max(1, int(h * ratio))), Image.Resampling.LANCZOS)
            with stage_preview(out_file) as output:
                img.save(output, format="WEBP", quality=82, method=4)
            tw, th = img.size
        rel_cache = f"{asset_id}/{preview_id}.webp"
        return rel_cache, tw, th
    except Exception as exc:
        logger.debug("Thumbnail conversion failed for %s: %s", source_path, exc)
        return None, None, None


def _refresh_photo_preview(
    db: Session, library: Library, asset: Asset, disc: DiscoveredAsset, *, is_new: bool = False,
) -> None:
    photo_previews = [] if is_new else [preview for preview in asset.previews if preview.origin == "photography"]
    preview = photo_previews[0] if photo_previews else None
    cached_path = f"{asset.id}/{disc.content_fingerprint}.webp"
    cache_root = get_settings().thumbnails_dir
    if (
        preview and preview.cached_filename == cached_path
        and safe_resolve_under_root(str(cache_root), cached_path).is_file()
    ):
        return
    dimensions = None
    if disc.previews:
        try:
            source = library_reader(library.id, library.root_path, policy=library.discovery_config_json).resolve_path(disc.relative_path)
            dimensions = render_photo_preview(source, safe_resolve_under_root(str(cache_root), cached_path))
        except (OSError, ValueError):
            logger.info("Photo preview unavailable for %s", asset.id)
    if dimensions is None:
        for existing in photo_previews:
            db.delete(existing)
        if disc.previews:
            details = json.loads(asset.technical_metadata_json)
            details["photography"]["preview_status"] = "invalid_or_unsupported"
            asset.technical_metadata_json = json.dumps(details)
        return
    if preview is None:
        preview = AssetPreview(asset_id=asset.id, media_type="image", origin="photography",
                               mime_type="image/webp", is_primary=True, sort_order=0)
        db.add(preview)
    preview.width, preview.height = dimensions
    preview.cached_filename = cached_path


def _ensure_quick_local_preview(
    db: Session,
    library: Library,
    asset: Asset,
    disc: DiscoveredAsset,
    *,
    is_new: bool = False,
) -> None:
    """Generate fast, safe scan-time local previews for SVGs, Fonts, PSD/TGA, and Videos."""
    fmt = (disc.package_format or "").casefold()
    if fmt not in {"svg", "ttf", "otf", "ttc", "psd", "tga", "mov", "mp4", "webm", "avi", "mkv"}:
        return

    settings = get_settings()
    if not is_new:
        for existing in asset.previews:
            if existing.media_type == "image" and existing.is_primary and existing.cached_filename:
                try:
                    cached = safe_resolve_under_root(str(settings.thumbnails_dir), existing.cached_filename)
                    if cached.is_file():
                        if "/quick-" in existing.cached_filename and existing.source_revision != disc.content_fingerprint:
                            break
                        # Upgrade legacy Pillow-rasterized SVG WebPs to crisp sanitized native SVG previews
                        if fmt == "svg" and existing.mime_type != "image/svg+xml":
                            break
                        return
                except PathSecurityError:
                    pass

    # Determine source path (for webfont_kit bundles, point to the lead TTF/OTF file)
    rel_source = disc.relative_path
    platform_meta = (disc.technical_metadata or {}).get("platform")
    if isinstance(platform_meta, dict) and platform_meta.get("lead_font_relative_path"):
        rel_source = str(platform_meta["lead_font_relative_path"])

    try:
        source = safe_resolve_under_root(library.root_path, rel_source)
        if not source.is_file():
            return
    except (OSError, PathSecurityError):
        return

    origin: str
    mime_type: str
    suffix: str
    payload: bytes | None = None
    width: int | None = None
    height: int | None = None

    try:
        if fmt == "svg":
            payload, width, height, _meta, _active = sanitize_svg_bytes(source)
            origin, mime_type, suffix = "derivative_vector", "image/svg+xml", ".svg"
        elif fmt in {"ttf", "otf", "ttc"}:
            if not settings.optional_decoders_enabled:
                return
            res = _inspect_font(source)
            if not res.outputs or not res.outputs[0].content_bytes:
                return
            out = res.outputs[0]
            payload, width, height = out.content_bytes, out.width, out.height
            origin, mime_type, suffix = "derivative_font", "image/webp", ".webp"
        elif fmt == "psd":
            if not settings.optional_decoders_enabled:
                return
            res = _inspect_psd(source)
            if not res.outputs or not res.outputs[0].content_bytes:
                return
            out = res.outputs[0]
            payload, width, height = out.content_bytes, out.width, out.height
            origin, mime_type, suffix = "derivative_design", "image/webp", ".webp"
        elif fmt == "tga":
            if not settings.optional_decoders_enabled:
                return
            res = _inspect_texture(source, "tga")
            if not res.outputs or not res.outputs[0].content_bytes:
                return
            out = res.outputs[0]
            payload, width, height = out.content_bytes, out.width, out.height
            origin, mime_type, suffix = "derivative_texture", "image/webp", ".webp"
        else:
            extracted = extract_video_poster_webp(source, timeout=3.5)
            if not extracted:
                return
            payload, width, height = extracted
            origin, mime_type, suffix = "derivative_poster", "image/webp", ".webp"
    except Exception as exc:
        logger.debug("Quick preview skipped for %s (%s): %s", asset.relative_path, fmt, exc)
        return

    if not payload:
        return

    out_dir = settings.thumbnails_dir / asset.id
    out_dir.mkdir(parents=True, exist_ok=True)
    rel_cache = f"{asset.id}/quick-{origin}{suffix}"
    try:
        dest = safe_resolve_under_root(str(settings.thumbnails_dir), rel_cache)
        with stage_preview(dest) as output:
            output.write(payload)
    except (OSError, PathSecurityError):
        return

    if not is_new:
        for old in list(asset.previews):
            if old.origin == origin:
                db.delete(old)
    db.add(
        AssetPreview(
            asset_id=asset.id,
            media_type="image",
            origin=origin,
            cached_filename=rel_cache,
            source_revision=disc.content_fingerprint,
            mime_type=mime_type,
            width=width,
            height=height,
            is_primary=True,
            sort_order=0,
        )
    )


def _is_legacy_sequence_anchor(
    db: Session, asset: Asset, sequence_assets: set[str] | None = None,
) -> bool:
    """Return True if an existing Asset row is a pre-existing legacy image_sequence anchor."""
    if sequence_assets is None:
        sequence_assets = set(db.scalars(select(CatalogItem.asset_id).where(
            CatalogItem.asset_id == asset.id, CatalogItem.kind == "image_sequence",
        )))
    if asset.id in sequence_assets:
        return True
    try:
        tech = json.loads(asset.technical_metadata_json or "{}")
    except (TypeError, ValueError):
        tech = {}
    if isinstance(tech, dict):
        if tech.get("discovery_reason") == "image_sequence":
            return True
        if isinstance(tech.get("sequence"), dict):
            return True
        creative = tech.get("creative")
        if isinstance(creative, dict) and creative.get("kind") == "image_sequence":
            return True
    return False


def _upsert_discovered_asset(
    db: Session,
    library: Library,
    cat_map: dict[str, Category],
    disc: DiscoveredAsset,
    force: bool = False,
    coverage: ScanCoverage | None = None,
    reconcile_versions: bool = True,
    warnings: list[str] | None = None,
    scan_assets: dict[str, Asset] | None = None,
    sequence_assets: set[str] | None = None,
    verified_items: dict | None = None,
    known_applications: dict | None = None,
    source_observations: SourceObservations | None = None,
) -> str:
    """Upsert a discovered asset incrementally. Returns 'added' | 'updated' | 'skipped'."""
    existing = scan_assets.get(disc.relative_path) if scan_assets is not None else db.scalar(
        select(Asset).where(
            Asset.library_id == library.id,
            Asset.relative_path == disc.relative_path,
        )
    )
    now = _utcnow()

    is_new = existing is None
    if existing is not None:
        has_deferred_format = disc.package_format == "gif" or "workflow" in disc.technical_metadata
        if has_deferred_format:
            stored = json.loads(existing.technical_metadata_json or "{}")
            if existing.content_fingerprint == disc.content_fingerprint:
                observed_workflow = disc.technical_metadata.get("workflow", {})
                prior_workflow = stored.get("workflow", {})
                if observed_workflow.get("status") == "pending" and prior_workflow.get("status") not in (None, "pending"):
                    updates = {"workflow": prior_workflow}
                    if prior_workflow["status"] == "recognized":
                        updates.update(creative=stored["creative"], discovery_reason="workflow_structure")
                    disc = replace(
                        disc, kind="workflow" if prior_workflow["status"] == "recognized" else disc.kind,
                        applications=("comfyui",) if prior_workflow["status"] == "recognized" else disc.applications,
                        technical_metadata={**disc.technical_metadata, **updates},
                    )
                if not force:
                    queue_format_inspection(db, existing, stored)
            elif existing.package_format == "gif":
                for preview in existing.previews:
                    if preview.origin in {"derivative_gif", "derivative_proxy"}:
                        preview.state = "stale"
        elif existing.package_format == "gif":
            for preview in existing.previews:
                if preview.origin in {"derivative_gif", "derivative_proxy"}:
                    preview.state = "stale"
        # Phase 1A: Preserve pre-existing legacy image_sequence anchors occupying a frame's path;
        # skip conflicting frame overwrites with a review warning instead of destroying history.
        if disc.kind != "image_sequence" and _is_legacy_sequence_anchor(db, existing, sequence_assets):
            existing.availability_status = "available"
            if disc.file_count == 1 and disc.package_format == existing.package_format:
                sync_legacy_sequence_frame(db, existing, disc)
            msg = (
                f"Preserved legacy image_sequence anchor at {existing.relative_path}; "
                "retained the original link for review."
            )
            if warnings is not None and msg not in warnings:
                warnings.append(msg)
            logger.warning(msg)
            return "skipped"
        photo_status_changed = False
        reference_metadata_changed = False
        overrides = set(json.loads(existing.manual_override_fields_json or "[]"))
        if overrides:
            tech = json.loads(existing.technical_metadata_json or "{}")
            old_baseline = tech.get("manual_override_baseline") or {}
            resolved = cat_map.get(disc.category_slug) or cat_map.get("miscellaneous")
            observed = {
                "title": disc.title, "description": disc.description, "publisher": disc.publisher,
                "category_id": resolved.id if resolved else None, "subcategory": disc.subcategory,
                "ue_versions": json.dumps(disc.ue_versions),
            }
            baseline = {**old_baseline, **{
                name: value for name, value in observed.items()
                if name in overrides and (name not in {"description", "publisher"} or value or name not in old_baseline)
            }}
            if baseline != old_baseline:
                tech["manual_override_baseline"] = baseline
                existing.technical_metadata_json = json.dumps(tech)
        if disc.handler_id == "photography":
            prev_photo = json.loads(existing.technical_metadata_json or "{}").get("photography", {})
            next_photo = disc.technical_metadata.get("photography", {})
            photo_status_changed = (
                prev_photo.get("preview_status") != next_photo.get("preview_status")
                or prev_photo.get("metadata_status") != next_photo.get("metadata_status")
            )
        if disc.handler_id == "automatic" and disc.package_format in {"gltf", "mtl"}:
            previous = json.loads(existing.technical_metadata_json or "{}").get("creative", {})
            observed = disc.technical_metadata.get("creative", {})
            reference_metadata_changed = previous.get("referenced_paths") != observed.get("referenced_paths")
        available_versions = {version.relative_path for version in existing.versions
                              if version.availability_status == "available"}
        unchanged = (
            not force
            and not photo_status_changed
            and not reference_metadata_changed
            and existing.content_fingerprint == disc.content_fingerprint
            and existing.availability_status == "available"
            and (coverage is None or coverage.covers(disc.relative_path))
            and all(version.relative_path in available_versions for version in disc.versions)
        )
        if unchanged:
            cat_updated = False
            resolved_cat = None
            if "category_id" not in overrides:
                resolved_cat = cat_map.get(disc.category_slug) or cat_map.get("miscellaneous")
                expected_cat_id = resolved_cat.id if resolved_cat else None
                if existing.category_id != expected_cat_id:
                    existing.category_id = expected_cat_id
                    cat_updated = True
            if "subcategory" not in overrides and existing.subcategory != disc.subcategory:
                existing.subcategory = disc.subcategory
                cat_updated = True
            item_changed = _sync_item_observation(
                db, library, existing, disc, verified_items=verified_items, known_applications=known_applications,
            )
            if disc.handler_id == "photography":
                _refresh_photo_preview(db, library, existing, disc)
            else:
                if disc.previews or any(p.origin == "local" for p in existing.previews):
                    previews_changed = _refresh_discovered_previews(db, library, existing, disc)
                    item_changed = item_changed or previews_changed
                if not disc.previews:
                    _ensure_quick_local_preview(db, library, existing, disc, is_new=False)
            if library.library_type == "automatic" and disc.handler_id == "automatic" and disc.package_format == "zip":
                cfg = json.loads(library.discovery_config_json or "{}")
                members_changed = sync_zip_member_items(
                    db, library, existing,
                    allow_software=bool(cfg.get("allow_software", False)),
                    coverage=coverage,
                    source_observations=source_observations,
                )
                item_changed = item_changed or members_changed
            if cat_updated:
                sync_asset_fts(
                    db, existing.id, is_new=False, asset=existing,
                    cat_name=resolved_cat.name if resolved_cat else "",
                )
                return "updated"
            return "updated" if item_changed else "skipped"

        if "title" not in overrides:
            existing.title = disc.title
        if "description" not in overrides and disc.description and not existing.description:
            existing.description = disc.description
        if "publisher" not in overrides and disc.publisher and not existing.publisher:
            existing.publisher = disc.publisher
        resolved_cat = None
        if "category_id" not in overrides:
            resolved_cat = cat_map.get(disc.category_slug) or cat_map.get("miscellaneous")
            existing.category_id = resolved_cat.id if resolved_cat else None
        elif existing.category_id:
            resolved_cat = next((c for c in cat_map.values() if c.id == existing.category_id), None)
        if "subcategory" not in overrides:
            existing.subcategory = disc.subcategory

        existing.original_name = disc.original_name
        if "title" not in overrides:
            existing.slug = disc.slug
        existing.package_format = disc.package_format
        existing.total_size_bytes = disc.total_size_bytes
        existing.file_count = disc.file_count
        existing.source_mtime = disc.source_mtime
        source_changed = existing.content_fingerprint != disc.content_fingerprint
        existing.content_fingerprint = disc.content_fingerprint
        if "ue_versions" not in overrides:
            existing.ue_versions_json = json.dumps(disc.ue_versions)
        # Preserve enriched technical metadata keys
        merged_meta = json.loads(existing.technical_metadata_json or "{}")
        if source_changed and merged_meta.get("creative", {}).get("adapter") in {"gif", "comfyui"}:
            merged_meta.pop("workflow", None)
            merged_meta.pop("media", None)
        merged_meta.update(disc.technical_metadata)
        existing.technical_metadata_json = json.dumps(merged_meta)
        existing.availability_status = "available"
        existing.indexed_at = now
        asset = existing
        cat_name = resolved_cat.name if resolved_cat else ""
        outcome = "updated"
    else:
        cat = cat_map.get(disc.category_slug) or cat_map.get("miscellaneous")
        cat_name = cat.name if cat else ""
        asset = Asset(
            id=str(uuid4()),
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
        if scan_assets is not None:
            scan_assets[disc.relative_path] = asset
        outcome = "added"

    _sync_item_observation(db, library, asset, disc, is_new=is_new)
    if library.library_type == "automatic" and disc.handler_id == "automatic" and disc.package_format == "zip":
        cfg = json.loads(library.discovery_config_json or "{}")
        sync_zip_member_items(
            db, library, asset,
            allow_software=bool(cfg.get("allow_software", False)),
            coverage=coverage,
            source_observations=source_observations,
        )

    # Sync versions (skip lazy SELECT on brand-new assets)
    existing_vers = {} if is_new else {v.relative_path: v for v in asset.versions}
    seen_ver_paths: set[str] = set()
    for dv in disc.versions:
        seen_ver_paths.add(dv.relative_path)
        ev = existing_vers.get(dv.relative_path)
        if ev:
            ev.label = dv.label
            ev.ue_version = dv.ue_version
            ev.package_format = dv.package_format
            previous_parts = json.loads(ev.part_paths_json or "[]")
            # A rescan cannot establish that a previously observed part is optional.
            ev.part_paths_json = json.dumps(list(dict.fromkeys([*dv.part_paths, *previous_parts]))
                                           if len(previous_parts) > 1 else dv.part_paths)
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
    if reconcile_versions and not is_new:
        _reconcile_versions(asset, seen_ver_paths, coverage)

    # A complete specialist observation can retire a local shortcut without losing its ID or review history.
    if (disc.links or library.library_type == "unreal" or disc.handler_id == "unreal"
            or (not is_new and disc.technical_metadata.get("platform"))):
        existing_links = {} if is_new else {link.normalized_url: link for link in asset.links}
        observed_urls = set()
        active_links: list[AssetLink] = []
        for dl in disc.links:
            if dl.normalized_url in observed_urls:
                continue
            observed_urls.add(dl.normalized_url)
            link = existing_links.get(dl.normalized_url)
            if link is None:
                link = AssetLink(
                    asset_id=asset.id,
                    url=dl.url,
                    normalized_url=dl.normalized_url,
                    marketplace=dl.marketplace,
                    source_file=dl.source_file,
                    title_hint=dl.title_hint,
                    status="broken" if dl.suspected_dead else "unchecked",
                    last_error="Shortcut title suggests listing is no longer found" if dl.suspected_dead else None,
                )
                db.add(link)
                active_links.append(link)
            elif link.status == "stale":
                link.source_file = dl.source_file
                link.title_hint = dl.title_hint
                link.status = "broken" if dl.suspected_dead else "unchecked"
                link.http_status = None
                link.last_error = "Shortcut title suggests listing is no longer found" if dl.suspected_dead else None
                link.last_checked_at = None
                active_links.append(link)
            else:
                active_links.append(link)
        retired_ids = []
        if coverage is not None and coverage.can_reconcile and coverage.covers(disc.relative_path):
            for normalized_url, link in existing_links.items():
                if (
                    normalized_url not in observed_urls and link.status != "stale"
                    and (link.source_file or "").lower().endswith((".url", ".webloc"))
                ):
                    link.status = "stale"
                    retired_ids.append(link.id)
        if active_links or retired_ids:
            db.flush()
            item_id = resolve_item_id_for_asset(db, asset.id) or asset.id
            sync_product_sources_from_links(db, item_id, active_links, retired_ids)

    version_paths = [dv.relative_path for dv in disc.versions]

    # Sync local previews (generate WebP thumbnails into separate Depot cache)
    if disc.handler_id == "photography":
        _refresh_photo_preview(db, library, asset, disc, is_new=is_new)
        sync_asset_fts(
            db, asset.id, is_new=is_new, asset=asset, cat_name=cat_name, version_paths=version_paths,
        )
        return outcome

    if disc.previews or any(p.origin == "local" for p in asset.previews):
        _refresh_discovered_previews(db, library, asset, disc)
    if not disc.previews:
        _ensure_quick_local_preview(db, library, asset, disc, is_new=is_new)

    if disc.package_format == "gif" or "workflow" in disc.technical_metadata:
        queue_format_inspection(db, asset, json.loads(asset.technical_metadata_json or "{}"))
    sync_asset_fts(
        db, asset.id, is_new=is_new, asset=asset, cat_name=cat_name, version_paths=version_paths,
    )
    return outcome


def _refresh_discovered_previews(
    db: Session, library: Library, asset: Asset, disc: DiscoveredAsset,
) -> bool:
    from app.services.folder_delivery import BundleError, regular_file_revision

    existing = {p.source_relative_path: p for p in asset.previews if p.origin == "local"}
    identity = None
    changed = False
    for index, candidate in enumerate(disc.previews):
        saved = existing.pop(candidate.relative_path, None)
        try:
            path = library_reader(library.id, library.root_path, policy=library.discovery_config_json).resolve_path(candidate.relative_path)
            revision = f"local-file:{regular_file_revision(path)}"
        except (OSError, BundleError, PathSecurityError):
            if saved is not None and saved.state != "stale":
                saved.state = "stale"
                changed = True
            continue
        if saved and saved.state == "ready" and saved.source_revision == revision:
            if candidate.media_type != "image" or (
                saved.cached_filename and (get_settings().thumbnails_dir / saved.cached_filename).is_file()
            ):
                continue
        if identity is None:
            identity = resolve_catalog_item(db, asset.id)
        item, _, occurrence = identity
        changed = True
        preview = saved
        if saved is None:
            preview = AssetPreview(
                asset_id=asset.id,
                item_id=item.id if item else None,
                input_occurrence_id=occurrence.id if occurrence else None,
                media_type=candidate.media_type,
                origin="local",
                source_relative_path=candidate.relative_path,
                mime_type="video/mp4" if candidate.media_type == "video" else "image/webp",
                is_primary=candidate.is_primary and not any(p.is_primary for p in asset.previews),
                sort_order=index,
                profile="local_thumb",
            )
            db.add(preview)
            db.flush()
        preview.source_revision = revision
        preview.state = "ready"
        if preview.media_type == "image":
            cached, width, height = _generate_local_thumbnail(path, asset.id, preview.id)
            preview.cached_filename = cached
            preview.width = width
            preview.height = height
            if not cached:
                preview.state = "stale"
            elif item and preview.is_primary:
                product = db.get(CatalogProduct, item.id)
                if product is not None:
                    product.cover_preview_id = preview.id
    for removed in existing.values():
        if removed.state != "stale":
            removed.state = "stale"
            changed = True
    return changed


def _sync_item_observation(
    db: Session, library: Library, asset: Asset, disc: DiscoveredAsset, *, is_new: bool = False,
    verified_items: dict | None = None, known_applications: dict | None = None,
) -> bool:
    applications = disc.applications if library.library_type == "automatic" else None
    handler_revision = disc.technical_metadata.get("creative", {}).get("revision", "1")
    capabilities = None
    if disc.handler_id == "automatic":
        capabilities = {
            "cataloging": "available", "metadata": "unsupported",
            "preview": "unsupported", "native_export": "unsupported",
        }
        if disc.kind == "workflow":
            capabilities["metadata"] = "available"
        if disc.package_format == "gif":
            media = json.loads(asset.technical_metadata_json or "{}").get("media", {})
            if media.get("provenance", {}).get("asset_revision") == disc.content_fingerprint:
                capabilities.update(media.get("capabilities", {}))
    elif disc.handler_id == "photography":
        data = disc.technical_metadata["photography"]
        capabilities = {
            "cataloging": "available",
            "metadata": "available" if data.get("provenance") else data.get("metadata_status", "unsupported"),
            "preview": data["preview_status"],
            "native_export": "unsupported",
        }
    if verified_items is not None and (record := verified_items.get(asset.id)) is not None:
        handler = disc.handler_id or ("unreal" if library.library_type == "unreal" else "legacy")
        expected = (
            disc.kind, asset.package_format, handler, handler_revision,
            json.dumps(capabilities or {"cataloging": "available", "native_export": "unsupported"}),
            asset.content_fingerprint or "", asset.availability_status or "available", asset.total_size_bytes,
        )
        observed_apps = (known_applications or {}).get(record.item_id, {})
        if (
            tuple(record)[2:] == expected
            and (handler != "unreal" or "unreal" in observed_apps)
            and (
                applications is None or (
                    set(applications) <= observed_apps.keys()
                    and all(name in applications or evidence != "Automatic format classification"
                            for name, evidence in observed_apps.items())
                )
            )
        ):
            return False
    sync_physical_item(
        db, library, asset, kind=disc.kind, handler_id=disc.handler_id,
        handler_revision=handler_revision, applications=applications, is_new=is_new, capabilities=capabilities,
    )
    return True


def _reconcile_versions(asset: Asset, seen: set[str], coverage: ScanCoverage | None) -> None:
    if coverage is None or not coverage.can_reconcile:
        return
    for version in asset.versions:
        if version.relative_path in seen or version.availability_status == "missing":
            continue
        paths = [version.relative_path, *json.loads(version.part_paths_json or "[]")]
        if all(coverage.covers(path) for path in paths):
            version.availability_status = "missing"


def _record_scan_coverage(db: Session, library: Library, coverage: ScanCoverage) -> None:
    db.add(CatalogScanCoverage(
        id=str(uuid4()), library_id=library.id, handler_id=library.library_type,
        status=coverage.status.value, coverage_json=json.dumps(asdict(coverage)), finished_at=_utcnow().isoformat(),
    ))


def _read_mount_sentinel(library: Library) -> str | None:
    try:
        cfg = json.loads(library.discovery_config_json or "{}")
    except (TypeError, ValueError):
        return None
    sentinel = cfg.get("mount_sentinel") if isinstance(cfg, dict) else None
    return sentinel.strip() if isinstance(sentinel, str) and sentinel.strip() else None


def _check_scan_root(library: Library, root: str, sentinel: str | None):
    from app.services.scope_rules import compiled_scope

    policy = library.discovery_config_json or "{}"
    if '"scope_version"' in policy and compiled_scope(policy).mode == "selected":
        return check_library_accessibility(root, mount_sentinel=sentinel, count_entries=False)
    return check_library_accessibility(root, mount_sentinel=sentinel)


def _selected_catalog_assets(library: Library, assets):
    policy = library.discovery_config_json or "{}"
    if '"scope_version"' in policy:
        return [a for a in assets if scope_visible(policy, a.relative_path)]
    return assets


def _load_scan_batch(db: Session, library: Library, paths: list[str]):
    if not paths:
        return {}, {}, {}
    scan_assets = {asset.relative_path: asset for asset in db.scalars(
        select(Asset).where(Asset.library_id == library.id, Asset.relative_path.in_(paths))
        .options(selectinload(Asset.versions), selectinload(Asset.previews))
    )}
    if not scan_assets:
        return scan_assets, {}, {}
    ids = [asset.id for asset in scan_assets.values()]
    verified_items = {
        row.asset_id: row for row in db.execute(
            select(
                CatalogItem.asset_id, CatalogItem.id.label("item_id"), CatalogItem.kind, CatalogItem.format,
                CatalogItem.handler_id, CatalogItem.handler_revision, CatalogItem.capability_json,
                CatalogOccurrence.source_revision, CatalogOccurrence.state, CatalogOccurrence.observed_size_bytes,
            )
            .join(CatalogOccurrence, and_(
                CatalogOccurrence.item_id == CatalogItem.id,
                CatalogOccurrence.container_asset_id == CatalogItem.asset_id, CatalogOccurrence.member_key == "",
            ))
            .join(CatalogProduct, CatalogProduct.item_id == CatalogItem.id)
            .join(CatalogLegacyMapping, and_(
                CatalogLegacyMapping.legacy_kind == "asset", CatalogLegacyMapping.legacy_id == CatalogItem.asset_id,
                CatalogLegacyMapping.item_id == CatalogItem.id, CatalogLegacyMapping.occurrence_id == CatalogOccurrence.id,
            ))
            .where(CatalogItem.asset_id.in_(ids))
        )
    }
    known_applications: dict[str, dict[str, str]] = {}
    for item_id, name, evidence in db.execute(
        select(CatalogApplication.item_id, CatalogApplication.application, CatalogApplication.evidence)
        .where(CatalogApplication.item_id.in_([r.item_id for r in verified_items.values()]), CatalogApplication.version == "")
    ):
        known_applications.setdefault(item_id, {})[name] = evidence
    return scan_assets, verified_items, known_applications


def scan_library(
    db: Session,
    library_id: str,
    force: bool = False,
    compute_dir_sizes: bool | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
    limits: ResourceLimits | None = None,
    allow_empty_root: bool = False,
    details_cb: Callable[[dict[str, Any]], None] | None = None,
    subtree: str | None = None,
    scope_stamp: str | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Perform an incremental, offline-safe, non-destructive scan of a library."""
    library = db.get(Library, library_id)
    if library is None:
        raise ValueError(f"Library not found: {library_id}")

    if subtree is not None:
        from app.services.scan_scope import scoped_scan

        subtree, current_stamp = scoped_scan(db, library, subtree)
        if scope_stamp and current_stamp != scope_stamp:
            raise ValueError("The reviewed scan folder, mount or policy changed. Request a fresh scan.")
        scope_stamp = current_stamp
    if details_cb:
        details_cb({"phase": "checking", "phase_label": "Checking storage"})
    if progress_cb:
        progress_cb(0, 0, "Checking read-only storage health")

    reader = library_reader(library.id, library.root_path)
    mount_sentinel = _read_mount_sentinel(library)
    access = _check_scan_root(library, str(reader.configured_root), mount_sentinel)
    if access.resolved_unc and not library.unc_path:
        library.unc_path = access.resolved_unc

    if subtree and (not access.accessible or access.entry_count == 0):
        coverage = ScanCoverage(ScanStatus.OFFLINE, subtree, (CoverageGap(subtree, "mount_unavailable"),))
        _record_scan_coverage(db, library, coverage)
        db.commit()
        return {"status": "offline", "coverage": asdict(coverage), "marked_missing": 0}
    if not access.accessible:
        library.last_health_check_at = _utcnow()
        # CRITICAL: Never delete catalog records when a network share goes offline!
        library.health_status = "offline"
        library.last_error = access.error
        existing_assets = db.scalars(select(Asset).where(Asset.library_id == library.id)).all()
        for a in _selected_catalog_assets(library, existing_assets):
            a.availability_status = "offline"
        _record_scan_coverage(db, library, ScanCoverage(ScanStatus.OFFLINE))
        db.commit()
        return {
            "status": "offline",
            "coverage": asdict(ScanCoverage(ScanStatus.OFFLINE)),
            "error": access.error,
            "preserved_assets": len(existing_assets),
            "added": 0,
            "updated": 0,
            "skipped": 0,
            "marked_missing": 0,
        }

    if access.entry_count == 0 and not allow_empty_root:
        active_count = db.scalar(
            select(func.count(Asset.id)).where(
                Asset.library_id == library.id,
                Asset.is_demo.is_(False),
                Asset.availability_status != "missing",
            )
        ) or 0
        if active_count > 0:
            library.last_health_check_at = _utcnow()
            # Classic unmounted Linux/Docker NAS mountpoint: directory exists locally but is empty.
            guard_msg = (
                "Library root directory is empty while catalog contains active assets; "
                "possible unmounted or disconnected network share. Catalog state preserved."
            )
            library.health_status = "offline"
            library.last_error = guard_msg
            existing_assets = db.scalars(select(Asset).where(Asset.library_id == library.id)).all()
            for a in _selected_catalog_assets(library, existing_assets):
                a.availability_status = "offline"
            guard_coverage = ScanCoverage(
                ScanStatus.OFFLINE,
                gaps=(CoverageGap("", "empty_mount_guard"),),
            )
            _record_scan_coverage(db, library, guard_coverage)
            db.commit()
            return {
                "status": "offline",
                "reason": "empty_mount_guard",
                "coverage": asdict(guard_coverage),
                "error": guard_msg,
                "preserved_assets": len(existing_assets),
                "added": 0,
                "updated": 0,
                "skipped": 0,
                "marked_missing": 0,
            }

    library.health_status = access.status
    library.last_error = None
    if db.is_modified(library):
        db.commit()

    settings = get_settings()
    override = json.loads(library.discovery_config_json or "{}")
    if compute_dir_sizes is not None:
        override["compute_dir_sizes"] = compute_dir_sizes
    elif "compute_dir_sizes" not in override:
        override["compute_dir_sizes"] = settings.compute_dir_sizes
    override.setdefault("dir_size_timeout_sec", settings.dir_size_timeout_sec)
    override.setdefault("scan_concurrency", library.scan_concurrency or settings.scan_concurrency)

    if details_cb:
        details_cb({
            "phase": "discovering",
            "phase_label": "Discovering files",
            "current_path": "",
            "dirs_scanned": 0,
            "entries_scanned": 0,
            "assets_found": 0,
            "excluded_count": 0,
            "recent_items": [],
        })
    if progress_cb:
        progress_cb(0, 0, f"Discovering assets under {library.root_path}")

    def _on_discovery_progress(details: dict[str, Any]) -> None:
        if details_cb:
            details_cb(details)
        if progress_cb:
            found = int(details.get("assets_found") or 0)
            dirs_count = int(details.get("dirs_scanned") or 0)
            entries_count = int(details.get("entries_scanned") or 0)
            cur_path = str(details.get("current_path") or "")
            stage = f"Discovering · {found:,} assets found ({dirs_count:,} folders, {entries_count:,} items)"
            if cur_path:
                tail = "/".join(cur_path.split("/")[-2:])
                if len(tail) > 55:
                    tail = "…" + tail[-54:]
                stage = f"{stage} — {tail}"
            progress_cb(0, 0, stage)

    source_observations = SourceObservations(reader.configured_root, reuse=not force)
    from app.services.scan_checkpoint import ScanCheckpoint, scan_binding
    from app.services.search import bump_catalog_generation, rebuild_folder_index

    scan_limits = limits or ResourceLimits()
    binding = scan_binding(library, reader, override, subtree, scan_limits)
    checkpoint = ScanCheckpoint(db, job_id, library, binding, subtree) if job_id else None
    cat_map = {c.slug: c for c in db.scalars(select(Category)).all()}
    early_paths: set[str] = set()

    def publish_inventory(batch, closed, pending):
        if cancelled():
            return
        # Publish only newly discovered stand-alone files during traversal.
        # Package decisions, changed inputs and negative observations wait for
        # the handler's final coverage. An interrupted batch rolls back whole.
        loose = [disc for disc in batch if disc.handler_id == "automatic" and disc.file_count == 1
                 and disc.kind not in {"archive", "package", "image_sequence"} and not disc.links
                 and disc.package_format != "zip"]
        previous_count = len(early_paths)
        if loose:
            existing = set(db.scalars(select(Asset.relative_path).where(
                Asset.library_id == library.id, Asset.relative_path.in_([d.relative_path for d in loose]),
            )))
            for disc in loose:
                if disc.relative_path in existing:
                    continue
                _upsert_discovered_asset(db, library, cat_map, disc, coverage=ScanCoverage(ScanStatus.PARTIAL),
                                         reconcile_versions=False, scan_assets={}, source_observations=source_observations)
                existing.add(disc.relative_path)
                early_paths.add(disc.relative_path)
        if len(early_paths) != previous_count:
            bump_catalog_generation(db)
        checkpoint.record(len(batch), closed, pending)
        db.commit()
        if details_cb:
            details_cb({"phase": "inventory", "phase_label": "Publishing inventory",
                        "run_id": job_id, "recovery": checkpoint.state["recovery"],
                        "dirs_scanned": len(checkpoint.closed), "pending_dirs": len(pending),
                        "assets_found": checkpoint.state["observed"], "added": len(early_paths)})
        if progress_cb:
            progress_cb(checkpoint.state["observed"], 0, "Publishing inventory")

    if checkpoint:
        checkpoint.save()
        db.commit()
    result = observe_library(
        library,
        DiscoveryRequest(
            subtree=subtree or "",
            limits=scan_limits,
            cancelled=cancelled,
            on_progress=_on_discovery_progress if (details_cb or progress_cb) else None,
            source_observations=source_observations,
            on_inventory=publish_inventory if checkpoint and library.library_type == "automatic" else None,
            resume_pending=checkpoint.resume_pending if checkpoint else frozenset(),
        ),
        options=override,
    )
    discovered, warnings, coverage = result.assets, list(result.warnings), result.coverage
    total = len(discovered)
    if checkpoint and checkpoint.state["recovery"] == "replan" and coverage.can_reconcile:
        coverage = replace(coverage, status=ScanStatus.PARTIAL,
                           gaps=(*coverage.gaps, CoverageGap(subtree or "", "checkpoint_changed")))
        warnings.append("The mount, policy or handler changed since interruption. Run a fresh scan to reconcile missing files.")

    added = len(early_paths)
    updated = 0
    skipped = 0
    seen_rel_paths: set[str] = set()
    index_started = time.monotonic()
    last_index_report = 0.0
    recent_indexed: deque[str] = deque(maxlen=8)
    sequence_assets = set(db.scalars(select(CatalogItem.asset_id).where(
        CatalogItem.library_id == library.id,
        CatalogItem.kind == "image_sequence",
        CatalogItem.asset_id.is_not(None),
    )))

    # Commit positive observations first. No version reconciliation runs during this pass.
    if coverage.status == ScanStatus.CANCELLED:
        discovered = ()
    for idx, disc in enumerate(discovered, start=1):
        if cancelled():
            coverage = replace(coverage, status=ScanStatus.CANCELLED)
            break
        if (idx - 1) % 100 == 0:
            paths = [item.relative_path for item in discovered[idx - 1:idx + 99] if item.relative_path not in early_paths]
            scan_assets, verified_items, known_applications = _load_scan_batch(db, library, paths)
        seen_rel_paths.add(disc.relative_path)
        if disc.relative_path in early_paths:
            continue
        res = _upsert_discovered_asset(
            db, library, cat_map, disc, force=force, coverage=coverage,
            reconcile_versions=False, warnings=warnings, scan_assets=scan_assets, sequence_assets=sequence_assets,
            verified_items=verified_items, known_applications=known_applications,
            source_observations=source_observations,
        )
        if res == "added":
            added += 1
        elif res == "updated":
            updated += 1
        else:
            skipped += 1
        recent_indexed.append(disc.relative_path[:140])

        now = time.monotonic()
        if idx == 1 or idx % 100 == 0 or idx == total or (now - last_index_report >= 1.2):
            last_index_report = now
            elapsed = max(0.01, now - index_started)
            rate = round(idx / elapsed, 1)
            eta = int(round((total - idx) / rate)) if rate > 0 and idx < total else 0
            if details_cb:
                details_cb({
                    "phase": "indexing",
                    "phase_label": "Indexing assets",
                    "current_path": disc.relative_path[:180],
                    "assets_found": total,
                    "added": added,
                    "updated": updated,
                    "skipped": skipped,
                    "rate_per_sec": rate,
                    "rate_unit": "assets/s",
                    "eta_seconds": eta,
                    "recent_items": list(reversed(recent_indexed)),
                })
            if db.new or db.deleted or any(db.is_modified(row) for row in db.dirty):
                bump_catalog_generation(db)
                db.commit()
            if progress_cb:
                progress_cb(idx, total, f"Indexing {idx:,}/{total:,} ({added:,} new, {updated:,} updated)")

    if cancelled():
        coverage = replace(coverage, status=ScanStatus.CANCELLED)
    elif coverage.can_reconcile:
        checked = _check_scan_root(library, str(reader.configured_root), mount_sentinel)
        if not checked.accessible or checked.entry_count != access.entry_count:
            coverage = replace(coverage, status=ScanStatus.PARTIAL, gaps=(CoverageGap("", "root_changed_during_scan"),))
        else:
            try:
                current_binding = scan_binding(library, reader, override, subtree, scan_limits)
            except (ValueError, OSError):
                current_binding = None
            if current_binding != binding:
                coverage = replace(coverage, status=ScanStatus.PARTIAL, gaps=(CoverageGap(subtree or "", "mount_changed"),))
        if coverage.can_reconcile and subtree:
            try:
                _, final_stamp = scoped_scan(db, library, subtree)
            except (OSError, ValueError):
                final_stamp = None
            if final_stamp != scope_stamp:
                coverage = replace(coverage, status=ScanStatus.PARTIAL, gaps=(CoverageGap(subtree, "scan_scope_changed"),))
    # Only complete coverage can mark an unseen version or asset missing.
    marked_missing = 0
    scope_query = select(Asset).where(Asset.library_id == library.id)
    has_assets = total > 0 or db.scalar(scope_query.with_only_columns(Asset.id).limit(1)) is not None
    if has_assets and not cancelled():
        if details_cb:
            details_cb({
                "phase": "reconciling",
                "phase_label": "Checking removed files",
                "assets_found": total,
                "added": added,
                "updated": updated,
                "skipped": skipped,
                "eta_seconds": None,
                "recent_items": list(reversed(recent_indexed)),
            })
        if progress_cb:
            progress_cb(total, total, "Checking for removed or moved files")
    by_path = {disc.relative_path: disc for disc in discovered}
    # Build fast lookup structures for superseded boundary detection (collapsed packs, sequences, expanded containers)
    seen_prefixes_ci = {p.casefold() + "/" for p in seen_rel_paths}
    seen_ancestors_ci: set[str] = set()
    for p in seen_rel_paths:
        parts = p.split("/")
        for depth in range(1, len(parts)):
            seen_ancestors_ci.add("/".join(parts[:depth]).casefold())
    sequence_dirs_ci: set[tuple[str, str]] = set()
    for disc in discovered:
        if disc.kind == "image_sequence":
            parent_dir = disc.relative_path.rsplit("/", 1)[0].casefold() if "/" in disc.relative_path else ""
            seq_meta = (disc.technical_metadata or {}).get("sequence") or {}
            first_name = str(seq_meta.get("first_frame") or "")
            stem_prefix = first_name.rsplit(".", 1)[0].rstrip("0123456789 _.-").casefold()
            if stem_prefix:
                sequence_dirs_ci.add((parent_dir, stem_prefix))
    excluded_companion_prefixes_ci = {
        ex.relative_path.casefold() + "/"
        for ex in coverage.exclusions
        if ex.reason in {"html_companion_dir"} and ex.relative_path
    }

    def _is_superseded_boundary(rel: str) -> bool:
        low = rel.casefold()
        # 1. Previously indexed child now collapsed inside a discovered directory pack
        parts = low.split("/")
        for depth in range(1, len(parts)):
            if "/".join(parts[:depth]) + "/" in seen_prefixes_ci:
                return True
        # 2. Previously collapsed container now expanded into discovered child assets (e.g. old single-row 'Unreal')
        if low in seen_ancestors_ci:
            return True
        # 3. Frame collapsed into a discovered image_sequence in the same directory
        if sequence_dirs_ci:
            parent_dir = low.rsplit("/", 1)[0] if "/" in low else ""
            fname = low.rsplit("/", 1)[-1]
            stem_prefix = fname.rsplit(".", 1)[0].rstrip("0123456789 _.-")
            if (parent_dir, stem_prefix) in sequence_dirs_ci:
                return True
        # 4. Inside an excluded HTML companion *_files/ folder
        for pref in excluded_companion_prefixes_ci:
            if low.startswith(pref):
                return True
        return False

    confirmed_absent: set[str] = set()
    boundary_conflicts: list[str] = []
    for a in db.execute(scope_query.with_only_columns(Asset.relative_path, Asset.is_demo)):
        if a.is_demo or a.relative_path in seen_rel_paths or not coverage.covers(a.relative_path):
            continue
        try:
            reader.resolve_path(a.relative_path)
        except FileNotFoundError:
            confirmed_absent.add(a.relative_path)
        except (OSError, PathSecurityError):
            coverage = replace(coverage, status=ScanStatus.PARTIAL,
                               gaps=(*coverage.gaps, CoverageGap(a.relative_path, "absence_unverified")))
            break
        else:
            if (
                library.library_type == "automatic"
                and coverage.can_reconcile
                and _is_superseded_boundary(a.relative_path)
            ):
                # Phase 1A: Preserve existing records across boundary changes instead of hard-deleting.
                boundary_conflicts.append(a.relative_path)
    if boundary_conflicts:
        warnings.append(
            f"Preserved {len(boundary_conflicts)} existing record(s) under changed boundaries (review required): "
            + ", ".join(boundary_conflicts[:5])
        )
    if coverage.can_reconcile and library.library_type in {"automatic", "photography", "mixed"} and has_assets:
        if details_cb:
            details_cb({
                "phase": "grouping",
                "phase_label": "Grouping assets",
                "assets_found": total,
                "added": added,
                "updated": updated,
                "skipped": skipped,
                "eta_seconds": None,
                "recent_items": list(reversed(recent_indexed)),
            })
        if progress_cb:
            progress_cb(total, total, "Grouping related assets")

    # Progress callbacks may commit the job row. Apply the reconciliation after
    # the last committed progress update so membership and generation stay atomic.
    if cancelled():
        coverage = replace(coverage, status=ScanStatus.CANCELLED)
    reconcile_query = scope_query.options(selectinload(Asset.versions)).execution_options(yield_per=100)
    for a in db.scalars(reconcile_query) if coverage.can_reconcile else ():
        if not coverage.covers(a.relative_path) or a.is_demo:
            continue
        if a.relative_path in confirmed_absent:
            if a.availability_status != "missing":
                a.availability_status = "missing"
                marked_missing += 1
            _reconcile_versions(a, set(), coverage)
        elif a.relative_path in seen_rel_paths and not _is_legacy_sequence_anchor(db, a, sequence_assets):
            _reconcile_versions(a, {version.relative_path for version in by_path[a.relative_path].versions}, coverage)
    pruned_superseded = 0

    changed = bool(added or updated or marked_missing)

    def detect_changes(session, _context, _instances) -> None:
        nonlocal changed
        changed = changed or bool(session.new or session.deleted or any(
            not isinstance(row, Library) and session.is_modified(row) for row in session.dirty
        ))

    event.listen(db, "before_flush", detect_changes)
    try:
        if subtree:
            # An enclosing product or photograph may have members outside this
            # inventory. Keep its last complete membership until a full scan.
            pass
        elif coverage.can_reconcile and library.library_type == "automatic":
            from app.services.automatic_discovery import AutomaticDiscoveryHandler

            group = AutomaticDiscoveryHandler(override, None).group(tuple(discovered))
            sync_photo_groups(db, library, group.relationships, coverage)
            sync_catalog_relationships(db, library, group.relationships, coverage)
            sync_discovered_groups(db, library, result.groups, coverage, force=force)
        elif library.library_type == "automatic" and result.groups:
            sync_discovered_groups(db, library, result.groups, coverage, force=force)
        elif coverage.can_reconcile and library.library_type in {"photography", "mixed"}:
            group = PhotographyHandler().group(tuple(discovered))
            sync_photo_groups(db, library, group.relationships, coverage)
        db.flush()
    finally:
        event.remove(db, "before_flush", detect_changes)

    # Recompute rollup stats without double-counting nested packages and members
    if has_assets and not cancelled():
        if details_cb:
            details_cb({
                "phase": "finalizing",
                "phase_label": "Finalizing",
                "assets_found": total,
                "added": added,
                "updated": updated,
                "skipped": skipped,
                "eta_seconds": None,
                "recent_items": list(reversed(recent_indexed)),
            })
        if progress_cb:
            progress_cb(total, total, "Updating library statistics")
    reconciliation_cancelled = coverage.can_reconcile and cancelled()
    if reconciliation_cancelled:
        db.rollback()
        coverage = replace(coverage, status=ScanStatus.CANCELLED)
        marked_missing = 0
        changed = bool(added or updated)
    if coverage.can_reconcile and not subtree:
        library.last_scan_at = _utcnow()
    library.last_health_check_at = _utcnow()
    if not reconciliation_cancelled:
        library.asset_count = db.scalar(select(func.count()).select_from(scope_query.with_only_columns(Asset.id).subquery()))
        library_rows = db.execute(scope_query.with_only_columns(
            Asset.library_id, Asset.relative_path, Asset.total_size_bytes,
        ).execution_options(yield_per=512))
        library.total_size_bytes = deduplicated_storage_bytes(library_rows)
    _record_scan_coverage(db, library, coverage)
    if added:
        rebuild_folder_index(db, library.id)
    if changed:
        bump_catalog_generation(db)
    refresh_scope_projection(db, library)
    if checkpoint:
        checkpoint.finish(coverage.status.value)
    db.commit()

    # Phase 5: Bounded automatic AI queue refill when library opted into automatic processing
    try:
        from app.services.inference import get_library_ai_policy_record, refill_automatic_queues

        pol = get_library_ai_policy_record(db, library.id)
        if pol["allow_inference"] and pol["processing_mode"] == "automatic":
            refill_automatic_queues(db, library_id=library.id)
    except Exception:
        logger.debug("Skipped post-scan automatic inference refill for library %s", library.id, exc_info=True)

    return {
        "status": "completed" if coverage.can_reconcile else coverage.status.value,
        "coverage": asdict(coverage),
        "discovered": total,
        "grouping_deferred": bool(subtree),
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "marked_missing": marked_missing,
        "pruned": pruned_superseded,
        "warnings": warnings[:50],
        "asset_count": library.asset_count,
        "total_size_bytes": library.total_size_bytes,
    }


def reindex_single_asset(
    db: Session, asset_id: str, *, cancelled: Callable[[], bool] = lambda: False,
) -> dict[str, Any]:
    """Refresh a single asset record from read-only storage without scanning the whole library."""
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise ValueError("Asset not found")
    library = db.get(Library, asset.library_id)
    if library is None:
        raise ValueError("Library not found")

    policy = library.discovery_config_json or "{}"
    if '"scope_version"' in policy and not scope_visible(policy, asset.relative_path):
        return {"status": "partial", "warnings": ["Outside the current folder selection."]}

    if cancelled():
        return {"status": "cancelled"}
    reader = library_reader(library.id, library.root_path)
    mount_sentinel = _read_mount_sentinel(library)
    access = _check_scan_root(library, str(reader.configured_root), mount_sentinel)
    if cancelled():
        return {"status": "cancelled"}
    if not access.accessible or access.entry_count == 0:
        error = access.error or "Library root is empty while a cataloged asset exists."
        asset.availability_status = "offline"
        library.health_status = "offline"
        library.last_error = error
        db.commit()
        return {"status": "offline", "error": error}

    def root_is_current() -> bool:
        checked = _check_scan_root(library, str(reader.configured_root), mount_sentinel)
        return checked.accessible and checked.entry_count == access.entry_count

    request = DiscoveryRequest(subtree=asset.relative_path, cancelled=cancelled)
    item = db.get(CatalogItem, asset.id)
    if item and item.handler_id == "photography" and '"scope_version"' not in policy:
        return _reindex_photo_folder(db, library, asset, cancelled, root_is_current)
    observation = observe_library(library, request, target=asset.relative_path)
    if cancelled():
        return {"status": "cancelled"}
    if observation.coverage.can_reconcile and not root_is_current():
        return {"status": "partial", "warnings": ["Library changed during reindex."]}
    if not observation.coverage.covers(asset.relative_path):
        return {"status": "partial" if observation.coverage.can_reconcile else observation.coverage.status.value,
                "coverage": asdict(observation.coverage), "warnings": list(observation.warnings)}
    if not observation.assets:
        try:
            reader.resolve_path(asset.relative_path)
        except FileNotFoundError:
            pass
        except (OSError, PathSecurityError):
            return {"status": "partial", "warnings": ["Unable to verify source availability."]}
        else:
            return {"status": "partial", "warnings": ["Source still exists outside the current package boundaries."]}
        if cancelled():
            return {"status": "cancelled"}
        asset.availability_status = "missing"
        _reconcile_versions(asset, set(), observation.coverage)
        db.commit()
        return {"status": "missing", "coverage": asdict(observation.coverage)}
    categories = {c.slug: c for c in db.scalars(select(Category)).all()}
    reindex_warnings = list(observation.warnings)
    outcome = _upsert_discovered_asset(
        db, library, categories, observation.assets[0], force=True, coverage=observation.coverage,
        warnings=reindex_warnings,
    )
    if cancelled():
        db.rollback()
        return {"status": "cancelled"}
    db.commit()
    return {"status": "completed", "outcome": outcome, "warnings": reindex_warnings}


def _reindex_photo_folder(
    db: Session, library: Library, asset: Asset,
    cancelled: Callable[[], bool], root_is_current: Callable[[], bool],
) -> dict[str, Any]:
    subtree = asset.relative_path.rpartition("/")[0]
    result = observe_library(library, DiscoveryRequest(subtree=subtree, cancelled=cancelled))
    if cancelled():
        return {"status": "cancelled"}
    if result.coverage.can_reconcile and not root_is_current():
        return {"status": "partial", "warnings": ["Library changed during reindex."]}
    if not result.coverage.covers(asset.relative_path):
        return {"status": "partial", "coverage": asdict(result.coverage), "warnings": list(result.warnings)}
    categories = {c.slug: c for c in db.scalars(select(Category)).all()}
    observed = set()
    for disc in result.assets:
        if cancelled():
            db.rollback()
            return {"status": "cancelled"}
        if disc.handler_id == "photography":
            _upsert_discovered_asset(db, library, categories, disc,
                                    force=disc.relative_path == asset.relative_path, coverage=result.coverage)
            observed.add(disc.relative_path)
    if asset.relative_path not in observed:
        reader = library_reader(library.id, library.root_path)
        try:
            reader.resolve_path(asset.relative_path)
        except FileNotFoundError:
            asset.availability_status = "missing"
        except (OSError, PathSecurityError):
            db.rollback()
            return {"status": "partial", "warnings": ["Unable to verify photograph availability."]}
    sync_photo_groups(db, library, PhotographyHandler().group(result.assets).relationships, result.coverage)
    if cancelled():
        db.rollback()
        return {"status": "cancelled"}
    db.commit()
    return {"status": "completed" if asset.relative_path in observed else asset.availability_status}


def _compare_relocation_samples(library: Library, new_reader, existing_assets, observed: dict) -> tuple[int, list[str]]:
    """Compare a bounded sample from both readable roots without relying on mount timestamps."""
    from app.services.folder_delivery import BundleError, file_revision, readonly_source_opener, regular_file_revision
    from app.services.schema import CatalogSchemaError

    try:
        old_reader = library_reader(library.id, library.root_path, policy=library.discovery_config_json)
        if not old_reader.configured_root.is_dir():
            return 0, []
    except (OSError, PathSecurityError, CatalogSchemaError):
        return 0, []

    paths = sorted({
        path
        for asset in existing_assets if not asset.is_demo and asset.availability_status != "missing"
        for path in [asset.relative_path, *(version.relative_path for version in asset.versions)]
        if asset.relative_path in observed
    })
    checked = 0
    changed: list[str] = []

    def digest(path: Path, revision: tuple[int, ...]) -> bytes:
        with open(path, "rb", opener=readonly_source_opener) as handle:
            if file_revision(os.fstat(handle.fileno())) != revision:
                raise OSError("File changed before relocation sampling")
            checksum = hashlib.file_digest(handle, "sha256").digest()
            if file_revision(os.fstat(handle.fileno())) != revision:
                raise OSError("File changed during relocation sampling")
            return checksum

    for relative in paths:
        if checked >= 24:
            break
        try:
            old_path = old_reader.resolve_path(relative)
            old_rev = regular_file_revision(old_path)
        except (FileNotFoundError, BundleError):
            continue
        except (OSError, PathSecurityError):
            changed.append(relative)
            continue
        try:
            new_path = new_reader.resolve_path(relative)
            new_rev = regular_file_revision(new_path)
        except FileNotFoundError:
            continue  # The coverage and version inventory already account for absent paths.
        except (OSError, BundleError, PathSecurityError):
            changed.append(relative)
            checked += 1
            continue
        if old_rev[2] != new_rev[2]:
            changed.append(relative)
        elif old_rev[2] <= 8 * 1024**2:
            try:
                if digest(old_path, old_rev) != digest(new_path, new_rev):
                    changed.append(relative)
            except OSError:
                changed.append(relative)
        else:
            continue
        checked += 1
    return checked, changed


def _inspect_relocation(db: Session, library: Library, new_root_path: str):
    """Verify a proposed new library root path and reconcile against existing relative paths."""
    reader = library_reader(library.id, new_root_path, policy=library.discovery_config_json)
    mount_sentinel = _read_mount_sentinel(library)
    access = _check_scan_root(library, str(reader.configured_root), mount_sentinel)
    if not access.accessible:
        return {
            "accessible": False,
            "error": access.error,
            "old_root_path": library.root_path,
            "new_root_path": new_root_path,
            "resolved_unc": access.resolved_unc,
            "detected_case_sensitive": None,
            "matched_count": 0,
            "missing_count": 0,
            "new_count": 0,
        }, set(), ScanCoverage(ScanStatus.OFFLINE)

    existing_assets = db.scalars(
        select(Asset).where(Asset.library_id == library.id).options(selectinload(Asset.versions)),
    ).all()
    existing_assets = _selected_catalog_assets(library, existing_assets)
    if access.entry_count == 0 and any(not a.is_demo and a.availability_status != "missing" for a in existing_assets):
        return {
            "accessible": False,
            "reason": "empty_mount_guard",
            "error": (
                "Target root directory is empty while the library has active catalog records; "
                "possible unmounted or disconnected network share."
            ),
            "old_root_path": library.root_path,
            "new_root_path": new_root_path,
            "resolved_unc": access.resolved_unc,
            "detected_case_sensitive": access.case_sensitive,
            "matched_count": 0,
            "missing_count": 0,
            "new_count": 0,
        }, set(), ScanCoverage(ScanStatus.OFFLINE, gaps=(CoverageGap("", "empty_mount_guard"),))
    existing_rels = {a.relative_path for a in existing_assets}

    cfg = json.loads(library.discovery_config_json or "{}")
    cfg["compute_dir_sizes"] = False
    observation = observe_library(library, DiscoveryRequest(), root=new_root_path, options=cfg)
    observed = {item.relative_path: item for item in observation.assets}
    coverage = observation.coverage
    checked = _check_scan_root(library, str(reader.configured_root), mount_sentinel)
    if not checked.accessible or checked.entry_count != access.entry_count:
        coverage = replace(coverage, status=ScanStatus.PARTIAL, gaps=(*coverage.gaps, CoverageGap("", "root_changed_during_scan")))
    missing: list[str] = []
    for path in sorted(existing_rels - observed.keys()):
        if not coverage.covers(path):
            continue
        try:
            reader.resolve_path(path)
        except FileNotFoundError:
            missing.append(path)
        except (OSError, PathSecurityError):
            coverage = replace(
                coverage, status=ScanStatus.PARTIAL, gaps=(*coverage.gaps, CoverageGap(path, "absence_unverified")),
            )
            missing.clear()
            break
        else:
            # The file is still present even if the handler now classifies its parent as a package.
            observed[path] = None
    matched = len(observed.keys() & existing_rels)
    sampled, changed = _compare_relocation_samples(library, reader, existing_assets, observed) if coverage.can_reconcile else (0, [])

    return ({
        "accessible": True,
        "latency_ms": access.latency_ms,
        "old_root_path": library.root_path,
        "new_root_path": new_root_path,
        "resolved_unc": access.resolved_unc,
        "detected_case_sensitive": access.case_sensitive,
        "total_existing": len(existing_assets),
        "matched_count": matched,
        "missing_count": len(missing),
        "unknown_count": len(existing_assets) - matched - len(missing),
        "new_count": len(observed.keys() - existing_rels),
        "missing_samples": missing[:25],
        "new_samples": sorted(observed.keys() - existing_rels)[:25],
        "compared_files": sampled,
        "changed_samples": changed[:25],
        "coverage": asdict(coverage),
    }, observed, coverage)


def preview_library_relocation(db: Session, library_id: str, new_root_path: str) -> dict[str, Any]:
    library = db.get(Library, library_id)
    if library is None:
        raise ValueError("Library not found")
    report, _, _ = _inspect_relocation(db, library, new_root_path)
    return report


def apply_library_relocation(
    db: Session,
    library_id: str,
    new_root_path: str,
    new_unc_path: str | None = None,
    performed_by: str | None = None,
    before_write: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Relocate a library root in-place, preserving 100% of asset IDs, tags, collections, previews & history."""
    library = db.get(Library, library_id)
    if library is None:
        raise ValueError("Library not found")

    preview, observed, coverage = _inspect_relocation(db, library, new_root_path)
    if not preview["accessible"]:
        raise ValueError(f"New path is not accessible: {preview.get('error')}")
    if not coverage.can_reconcile or preview["unknown_count"]:
        raise ValueError("Relocation requires complete coverage of existing assets.")
    if preview["changed_samples"]:
        raise ValueError("Relocation sample contains changed files. Verify the target root before switching.")

    if before_write is not None:
        before_write()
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
        if a.relative_path in observed:
            a.availability_status = "available"
            discovery = observed[a.relative_path]
            if discovery is None:
                continue
            versions = {version.relative_path for version in discovery.versions}
            _reconcile_versions(a, versions, coverage)
            for version in a.versions:
                if version.relative_path in versions:
                    version.availability_status = "available"
        elif coverage.covers(a.relative_path) and not a.is_demo:
            a.availability_status = "missing"
            _reconcile_versions(a, set(), coverage)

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
