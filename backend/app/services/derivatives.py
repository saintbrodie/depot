"""Bounded derivative worker service, scratch cleanup, and cache quota enforcement."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.playback import PLAYBACK_PROFILE, playback_revision
from app.config import get_settings
from app.core.path_guard import PathSecurityError, safe_resolve_under_root
from app.models.asset import Asset, AssetPreview
from app.models.catalog import CatalogItem
from app.models.library import Library
from app.services.catalog_access import discovery_path_access
from app.services.folder_delivery import regular_file_revision
from app.services.handlers import library_reader
from app.services.media_inspectors import (
    DerivativeCancelled,
    DerivativeTimeout,
    SOFTWARE_FORMATS,
    inspect_and_render_media,
)
from app.services.schema import CatalogSchemaError
from app.services.search import sync_asset_fts
from app.services.source_observations import SourceObservations

DERIVATIVE_JOB_TYPES = frozenset({"generate_derivatives", "generate_library_derivatives"})
_SCRATCH_NAME = ".scratch"
_cache_lock = threading.Lock()
_active_paths: set[Path] = set()
logger = logging.getLogger(__name__)


class DerivativeError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _scratch_dir() -> Path:
    return get_settings().thumbnails_dir / _SCRATCH_NAME


def clean_abandoned_derivative_scratch() -> None:
    scratch = _scratch_dir()
    if not scratch.is_dir():
        return
    for entry in scratch.iterdir():
        try:
            if entry.is_file() or entry.is_symlink():
                entry.unlink(missing_ok=True)
            elif entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            logger.warning("Could not remove abandoned derivative scratch entry: %s", entry.name)


def enforce_derivative_cache_limit(allocation: int, protected: set[Path] | frozenset[Path] = frozenset()) -> None:
    """Enforce thumbnails_dir disk quota by evicting oldest unprotected derivative files."""
    settings = get_settings()
    root = settings.thumbnails_dir
    ceiling = settings.derivative_cache_max_mib * 1024**2
    if allocation > ceiling:
        raise DerivativeError("Derivative exceeds configured cache limit", 413)
    if not root.is_dir():
        return
    protected_resolved = {p.resolve() for p in protected} | {p.resolve() for p in _active_paths}
    files: list[tuple[float, int, Path]] = []
    total = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if _SCRATCH_NAME in path.relative_to(root).parts:
            continue
        try:
            info = path.stat()
        except OSError:
            continue
        total += info.st_size
        files.append((info.st_mtime, info.st_size, resolved))

    if total + allocation <= ceiling:
        return
    for _, size, resolved in sorted(files, key=lambda item: item[0]):
        if total + allocation <= ceiling:
            break
        if resolved in protected_resolved:
            continue
        try:
            resolved.unlink(missing_ok=True)
            total -= size
        except OSError:
            continue
    if total + allocation > ceiling:
        raise DerivativeError("Derivative cache limit exceeded", 413)


def generate_asset_derivatives(
    db: Session,
    asset_id: str,
    *,
    include_video_proxy: bool | None = None,
    expected_revision: str | None = None,
    observations: SourceObservations | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> dict[str, Any]:
    """Generate bounded, metadata-free derivatives for one cataloged asset."""
    settings = get_settings()
    asset = db.scalar(select(Asset).where(Asset.id == asset_id, discovery_path_access()))
    if asset is None:
        return {"status": "not_found"}
    if expected_revision is not None and expected_revision != asset.content_fingerprint:
        return {"status": "stale"}
    library = db.get(Library, asset.library_id)
    if library is None:
        return {"status": "not_found"}
    if asset.availability_status != "available":
        return {"status": "unavailable", "availability_status": asset.availability_status}
    item = db.get(CatalogItem, asset.id)
    ext = (asset.package_format or Path(asset.relative_path).suffix.removeprefix(".")).casefold()
    if (item and item.kind == "software") or ext in SOFTWARE_FORMATS:
        return {"status": "unsupported", "reason": "software_executable"}

    try:
        reader = library_reader(library.id, library.root_path, policy=library.discovery_config_json)
        source = reader.resolve_path(asset.relative_path)
        before_rev = regular_file_revision(source)
    except (OSError, PathSecurityError, CatalogSchemaError, ValueError):
        return {"status": "offline"}

    source_size = before_rev[2]
    if source_size > settings.derivative_max_input_mib * 1024**2:
        return {"status": "input_limit"}

    proxy_enabled = settings.video_proxy_enabled if include_video_proxy is None else bool(include_video_proxy)
    cache_key = revision = None
    if observations and ext in {"wav", "flac", "mp3", "mp4", "mov", "webm", "mkv", "avi", "m4a"}:
        try:
            revision = observations.revision(source, source.stat())
        except OSError:
            return {"status": "stale"}
        if revision is not None:
            tools = []
            for binary in (settings.resolved_ffmpeg_path, settings.resolved_ffprobe_path):
                if binary:
                    try:
                        info = Path(binary).stat()
                    except OSError:
                        continue
                    tools.append((binary, info.st_size, info.st_mtime_ns))
            cache_key = ("derivatives", asset.id, source, ext, PLAYBACK_PROFILE, proxy_enabled,
                         settings.optional_decoders_enabled, tuple(tools))
            cached = observations.lookup(cache_key, revision)
            if cached:
                preview_ids, summary = cached
                previews = db.scalars(select(AssetPreview).where(
                    AssetPreview.id.in_(preview_ids), AssetPreview.asset_id == asset.id, AssetPreview.state == "ready",
                )).all()
                try:
                    intact = len(previews) == len(preview_ids) and all(
                        row.cached_filename and safe_resolve_under_root(str(settings.thumbnails_dir), row.cached_filename).is_file()
                        for row in previews)
                except (PathSecurityError, OSError):
                    intact = False
                if intact:
                    return {**summary, "reused": True}
    scratch = _scratch_dir()
    scratch.mkdir(parents=True, exist_ok=True)

    outputs_to_clean: list[Path] = []
    try:
        result = inspect_and_render_media(
            source,
            ext,
            scratch,
            relative_path=asset.relative_path,
            reader=reader,
            include_video_proxy=proxy_enabled,
            timeout=settings.derivative_timeout_seconds,
            cancelled=cancelled,
        )
        for out in result.outputs:
            if out.temp_path is not None:
                outputs_to_clean.append(out.temp_path)

        if cancelled():
            return {"status": "cancelled"}
        try:
            after_rev = regular_file_revision(source)
        except (OSError, PathSecurityError, ValueError):
            return {"status": "stale"}
        if after_rev != before_rev or not db.scalar(select(Asset.id).where(Asset.id == asset.id, discovery_path_access())):
            return {"status": "stale"}

        renderer = result.tool_version or "unsupported"
        rev_hash = hashlib.sha256(
            f"{asset.id}:{before_rev}:{proxy_enabled}:{renderer}".encode()
        ).hexdigest()[:16]
        out_dir = settings.thumbnails_dir / asset.id
        out_dir.mkdir(parents=True, exist_ok=True)

        existing_derivatives = list(
            db.scalars(
                select(AssetPreview).where(
                    AssetPreview.asset_id == asset.id,
                    AssetPreview.origin.like("derivative_%"),
                )
            ).all()
        )
        from app.services.catalog import resolve_catalog_item
        from app.models.catalog import CatalogProduct

        resolved_item, _, resolved_occ = resolve_catalog_item(db, asset.id)
        item_id_val = resolved_item.id if resolved_item is not None else None
        occ_id_val = resolved_occ.id if resolved_occ is not None else None
        published_paths: list[Path] = []
        new_preview_rows: list[AssetPreview] = []

        with _cache_lock:
            for out in result.outputs:
                if out.content_bytes is not None:
                    size = len(out.content_bytes)
                elif out.temp_path is not None and out.temp_path.is_file():
                    size = out.temp_path.stat().st_size
                else:
                    continue
                rel_name = f"{asset.id}/{out.origin}-{rev_hash}{out.file_suffix}"
                dest = safe_resolve_under_root(str(settings.thumbnails_dir), rel_name)
                enforce_derivative_cache_limit(size, protected=set(published_paths))
                fd, tmp_name = tempfile.mkstemp(dir=out_dir, prefix=".drv-", suffix=".tmp")
                tmp_path = Path(tmp_name)
                try:
                    if out.content_bytes is not None:
                        with os.fdopen(fd, "wb") as handle:
                            handle.write(out.content_bytes)
                    else:
                        os.close(fd)
                        assert out.temp_path is not None
                        shutil.move(str(out.temp_path), str(tmp_path))
                    tmp_path.replace(dest)
                finally:
                    tmp_path.unlink(missing_ok=True)
                published_paths.append(dest)
                timed = out.media_type in {"audio", "video"}
                new_preview_rows.append(AssetPreview(
                    asset_id=asset.id,
                    item_id=item_id_val,
                    input_occurrence_id=occ_id_val,
                    media_type=out.media_type,
                    origin=out.origin,
                    cached_filename=rel_name,
                    mime_type=out.mime_type,
                    width=out.width,
                    height=out.height,
                    is_primary=out.is_primary,
                    sort_order=out.sort_order,
                    source_revision=playback_revision(asset.id, before_rev) if timed or out.origin == "derivative_gif" else rev_hash,
                    profile=PLAYBACK_PROFILE if timed else out.origin,
                    generator_revision=renderer[:64],
                    state="ready",
                ))

            published_resolved = {p.resolve() for p in published_paths}
            for old in existing_derivatives:
                if old.cached_filename:
                    try:
                        old_path = safe_resolve_under_root(str(settings.thumbnails_dir), old.cached_filename)
                        if old_path.resolve() not in published_resolved and old_path.resolve() not in _active_paths:
                            old_path.unlink(missing_ok=True)
                    except (PathSecurityError, OSError):
                        pass
                db.delete(old)

        db.flush()
        for row in new_preview_rows:
            db.add(row)
        db.flush()
        if item_id_val and new_preview_rows:
            prod = db.get(CatalogProduct, item_id_val)
            if prod is not None and not prod.cover_preview_id:
                primary_img = next((r for r in new_preview_rows if r.media_type == "image" and r.is_primary), None) or next(
                    (r for r in new_preview_rows if r.media_type == "image"), None
                )
                if primary_img is not None:
                    prod.cover_preview_id = primary_img.id

        tech = json.loads(asset.technical_metadata_json or "{}")
        media_entry = dict(result.metadata)
        if ext == "gif":
            media_entry["capabilities"] = result.capabilities
        media_entry["provenance"] = {
            "tool_version": renderer,
            "extracted_at": datetime.now(timezone.utc).isoformat(),
            "source_revision": rev_hash,
            "asset_revision": asset.content_fingerprint,
            "decoder_enabled": settings.optional_decoders_enabled,
        }
        if result.warnings:
            media_entry["warnings"] = result.warnings[:20]
        tech["media"] = media_entry
        asset.technical_metadata_json = json.dumps(tech)

        if item is not None:
            caps = json.loads(item.capability_json or "{}")
            caps.update(result.capabilities)
            item.capability_json = json.dumps(caps)

        db.flush()
        sync_asset_fts(db, asset.id)
        db.commit()
        try:
            from app.models.ai import InferenceHost
            from app.services.inference import enqueue_inference_for_asset, get_library_ai_policy_record

            pol = get_library_ai_policy_record(db, asset.library_id)
            if pol["allow_inference"] and pol["processing_mode"] == "automatic":
                hosts = db.scalars(
                    select(InferenceHost).where(
                        InferenceHost.enabled.is_(True),
                        InferenceHost.paused.is_(False),
                        InferenceHost.schedule_mode != "manual",
                    )
                ).all()
                enq_any = False
                for h in hosts:
                    if enqueue_inference_for_asset(db, h, asset, trigger_mode="immediate"):
                        enq_any = True
                if enq_any:
                    db.commit()
        except Exception:
            logger.debug("Skipped post-derivative automatic inference enqueue for %s", asset.id, exc_info=True)
        summary = {
            "status": "completed",
            "asset_id": asset.id,
            "outputs": len(new_preview_rows),
            "preview_status": result.capabilities.get("preview", "unsupported"),
            "warnings": result.warnings[:10],
        }
        if observations and cache_key and new_preview_rows and not result.warnings:
            try:
                unchanged = revision == observations.revision(source, source.stat())
            except OSError:
                unchanged = False
            if unchanged:
                observations.remember(cache_key, revision, (tuple(row.id for row in new_preview_rows), summary))
        return summary
    except DerivativeCancelled:
        return {"status": "cancelled", "asset_id": asset.id}
    except DerivativeTimeout as exc:
        return {"status": "timeout", "asset_id": asset.id, "error": str(exc)}
    except DerivativeError as exc:
        return {"status": "failed", "asset_id": asset.id, "error": str(exc)}
    except Exception as exc:
        logger.exception("Derivative generation failed for asset %s", asset.id)
        return {"status": "failed", "asset_id": asset.id, "error": str(exc)[:300]}
    finally:
        for temp in outputs_to_clean:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def generate_library_derivatives(
    db: Session,
    library_id: str,
    *,
    include_video_proxy: bool | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
    details_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Generate derivatives for eligible available assets in one library."""
    rows = list(db.execute(
        select(Asset.id, Asset.relative_path)
        .where(Asset.library_id == library_id, Asset.availability_status == "available", discovery_path_access())
        .order_by(Asset.last_viewed_at.desc().nullslast(), Asset.previews.any(AssetPreview.is_primary.is_(True)),
                  Asset.relative_path, Asset.id)
    ).all())
    total = len(rows)
    counts = {"status": "completed", "total": total, "completed": 0, "unsupported": 0, "failed": 0, "stale": 0}
    if total == 0:
        if progress_cb:
            progress_cb(0, 0, "No eligible assets")
        return counts
    started = time.monotonic()
    library = db.get(Library, library_id)
    observations = SourceObservations(Path(library.root_path).resolve(), reuse=True)
    recent_items: deque[str] = deque(maxlen=8)
    for idx, (aid, rel_path) in enumerate(rows, start=1):
        if cancelled():
            counts["status"] = "cancelled"
            return counts
        res = generate_asset_derivatives(
            db, aid, include_video_proxy=include_video_proxy, cancelled=cancelled, observations=observations,
        )
        st = res.get("status")
        if st == "cancelled":
            counts["status"] = "cancelled"
            return counts
        if st == "completed":
            counts["completed"] += 1
        elif st in {"unsupported", "unavailable", "input_limit"}:
            counts["unsupported"] += 1
        elif st == "stale":
            counts["stale"] += 1
        else:
            counts["failed"] += 1
        clean_path = (rel_path or "")[:180]
        if clean_path:
            recent_items.append(clean_path[:140])
        elapsed = max(0.01, time.monotonic() - started)
        rate = round(idx / elapsed, 1)
        eta = int(round((total - idx) / rate)) if rate > 0 and idx < total else 0
        if details_cb:
            details_cb({
                "phase": "derivatives",
                "phase_label": "Generating previews",
                "current_path": clean_path,
                "completed": counts["completed"],
                "unsupported": counts["unsupported"],
                "failed": counts["failed"],
                "rate_per_sec": rate,
                "rate_unit": "assets/s",
                "eta_seconds": eta,
                "recent_items": list(reversed(recent_items)),
            })
        if progress_cb:
            label = clean_path.rsplit("/", 1)[-1][:48] if clean_path else aid
            progress_cb(idx, total, f"Previews {idx:,}/{total:,} — {label}")
    return counts
