"""Read-only archive manifest inspection and streaming on-demand ZIP generation with LRU disk cache."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import subprocess
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.path_guard import safe_resolve_under_root
from app.models.asset import Asset, AssetFileManifest, AssetVersion
from app.models.library import Library
from app.services.handlers import library_reader

logger = logging.getLogger(__name__)


def _regular_source(path: Path, *, directory: bool = False) -> bool:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    return expected(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT

_compression_semaphore: asyncio.Semaphore | None = None


def get_compression_semaphore() -> asyncio.Semaphore:
    global _compression_semaphore
    if _compression_semaphore is None:
        settings = get_settings()
        _compression_semaphore = asyncio.Semaphore(settings.max_concurrent_compressions)
    return _compression_semaphore


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _list_zip_manifest(zip_path: Path, max_entries: int) -> tuple[list[dict[str, Any]], int, bool]:
    entries: list[dict[str, Any]] = []
    truncated = False
    total = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            total += 1
            if len(entries) < max_entries:
                entries.append(
                    {
                        "path": info.filename,
                        "size": info.file_size,
                        "compressed_size": info.compress_size,
                        "is_dir": info.is_dir(),
                    }
                )
            else:
                truncated = True
    return entries, total, truncated


def _list_7z_manifest(arch_path: Path, max_entries: int) -> tuple[list[dict[str, Any]], int, bool]:
    settings = get_settings()
    sevenz = settings.resolved_sevenzip_path
    if not sevenz:
        return [], 0, False
    try:
        proc = subprocess.run(
            [sevenz, "l", "-slt", "-ba", str(arch_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
            check=False,
        )
    except Exception as exc:
        logger.warning("7z manifest listing failed for %s: %s", arch_path, exc)
        return [], 0, False

    if proc.returncode != 0 and not proc.stdout.strip():
        return [], 0, False

    entries: list[dict[str, Any]] = []
    total = 0
    truncated = False
    cur: dict[str, str] = {}

    def _flush() -> None:
        nonlocal total, truncated
        p = cur.get("Path")
        if not p:
            return
        total += 1
        if len(entries) < max_entries:
            is_dir = cur.get("Attributes", "").startswith("D") or cur.get("Folder") == "+"
            try:
                sz = int(cur.get("Size") or 0)
            except ValueError:
                sz = 0
            entries.append({"path": p.replace("\\", "/"), "size": sz, "is_dir": is_dir})
        else:
            truncated = True

    for line in proc.stdout.splitlines():
        if not line.strip():
            _flush()
            cur = {}
            continue
        if " = " in line:
            k, v = line.split(" = ", 1)
            cur[k.strip()] = v.strip()
    if cur:
        _flush()
    return entries, total, truncated


def _list_dir_manifest(dir_path: Path, max_entries: int, timeout_sec: float = 4.0) -> tuple[list[dict[str, Any]], int, bool]:
    t0 = time.monotonic()
    entries: list[dict[str, Any]] = []
    total = 0
    truncated = False
    root_str = str(dir_path)
    stack = [root_str]

    while stack:
        if time.monotonic() - t0 > timeout_sec:
            truncated = True
            break
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if time.monotonic() - t0 > timeout_sec:
                        truncated = True
                        break
                    try:
                        path = Path(entry.path)
                        rel = os.path.relpath(entry.path, root_str).replace("\\", "/")
                        if _regular_source(path, directory=True):
                            stack.append(entry.path)
                        elif _regular_source(path):
                            total += 1
                            if len(entries) < max_entries:
                                entries.append(
                                    {
                                        "path": rel,
                                        "size": entry.stat(follow_symlinks=False).st_size,
                                        "is_dir": False,
                                    }
                                )
                            else:
                                truncated = True
                    except OSError:
                        truncated = True
        except OSError:
            truncated = True
    entries.sort(key=lambda e: e["path"].lower())
    return entries, total, truncated


def get_or_build_manifest(db: Session, asset: Asset, library: Library, refresh: bool = False) -> dict[str, Any]:
    """Return cached or freshly inspected read-only file manifest for an asset."""
    if asset.manifest and not refresh:
        return {
            "asset_id": asset.id,
            "entry_count": asset.manifest.entry_count,
            "truncated": asset.manifest.truncated,
            "scanned_at": asset.manifest.scanned_at.isoformat(),
            "entries": json.loads(asset.manifest.entries_json or "[]"),
        }

    settings = get_settings()
    reader = library_reader(library.id, library.root_path, policy=library.discovery_config_json)
    try:
        target = reader.resolve_path(asset.relative_path)
    except OSError:
        return {"asset_id": asset.id, "entry_count": 0, "truncated": False, "entries": [], "error": "Source unavailable"}

    entries: list[dict[str, Any]] = []
    total = 0
    truncated = False

    if target.is_dir():
        # If wrapper dir contains a primary archive, inspect that archive instead
        primary_ver = next((v for v in asset.versions if v.is_primary), None)
        if primary_ver and primary_ver.package_format in ("zip", "7z", "rar", "multipart_7z", "multipart_zip", "multipart_rar"):
            arch = reader.resolve_path(primary_ver.relative_path)
            if arch.is_file():
                if primary_ver.package_format == "zip":
                    entries, total, truncated = _list_zip_manifest(arch, settings.max_manifest_entries)
                else:
                    entries, total, truncated = _list_7z_manifest(arch, settings.max_manifest_entries)
        else:
            entries, total, truncated = _list_dir_manifest(target, settings.max_manifest_entries)
    elif target.is_file():
        if asset.package_format == "zip" or target.suffix.lower() == ".zip":
            entries, total, truncated = _list_zip_manifest(target, settings.max_manifest_entries)
        else:
            entries, total, truncated = _list_7z_manifest(target, settings.max_manifest_entries)

    if asset.manifest:
        asset.manifest.entries_json = json.dumps(entries)
        asset.manifest.entry_count = total
        asset.manifest.truncated = truncated
        asset.manifest.scanned_at = _utcnow()
    else:
        db.add(
            AssetFileManifest(
                asset_id=asset.id,
                entries_json=json.dumps(entries),
                entry_count=total,
                truncated=truncated,
                scanned_at=_utcnow(),
            )
        )
    db.commit()
    return {
        "asset_id": asset.id,
        "entry_count": total,
        "truncated": truncated,
        "scanned_at": _utcnow().isoformat(),
        "entries": entries,
    }


def get_archive_cache_stats() -> dict[str, Any]:
    settings = get_settings()
    cache_dir = settings.archive_cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    files = []
    total_bytes = 0
    for f in cache_dir.glob("*.zip"):
        try:
            st = f.stat()
            total_bytes += st.st_size
            files.append({"name": f.name, "size": st.st_size, "mtime": st.st_mtime})
        except OSError:
            continue
    max_bytes = int(settings.archive_cache_max_gb * (1024**3))
    return {
        "file_count": len(files),
        "used_bytes": total_bytes,
        "max_bytes": max_bytes,
        "used_percent": round((total_bytes / max_bytes) * 100, 1) if max_bytes > 0 else 0.0,
        "cache_dir": str(cache_dir),
    }


def enforce_archive_cache_limit(max_bytes_override: int | None = None) -> dict[str, Any]:
    """LRU cleanup of Depot's separate archive cache directory."""
    settings = get_settings()
    cache_dir = settings.archive_cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    max_bytes = max_bytes_override if max_bytes_override is not None else int(settings.archive_cache_max_gb * (1024**3))

    items: list[tuple[float, int, Path]] = []
    total = 0
    for f in cache_dir.glob("*.zip"):
        try:
            st = f.stat()
            items.append((st.st_atime or st.st_mtime, st.st_size, f))
            total += st.st_size
        except OSError:
            continue

    removed_files = 0
    removed_bytes = 0
    # Oldest accessed first
    items.sort(key=lambda x: x[0])
    for _atime, size, path in items:
        if total <= max_bytes:
            break
        try:
            path.unlink()
            total -= size
            removed_files += 1
            removed_bytes += size
        except OSError:
            continue

    return {"removed_files": removed_files, "removed_bytes": removed_bytes, "remaining_bytes": total}


def clear_archive_cache() -> dict[str, Any]:
    return enforce_archive_cache_limit(max_bytes_override=0)


def _collect_verified_directory_entries(source_dir: Path) -> list[tuple[Path, str, tuple[int, ...]]]:
    """Deterministically enumerate regular files under source_dir, failing closed on any unsafe or unreadable entry."""
    from app.services.folder_delivery import BundleError, regular_file_revision

    try:
        if not _regular_source(source_dir, directory=True):
            raise BundleError("Source directory is unavailable or linked", 403)
    except OSError as exc:
        raise BundleError("Source directory is unavailable", 503) from exc

    entries: list[tuple[Path, str, tuple[int, ...]]] = []
    stack: list[Path] = [source_dir]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(str(current)) as it:
                children = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            raise BundleError("Failed reading source directory during delivery", 503) from exc

        subdirs: list[Path] = []
        for entry in children:
            name = entry.name
            if name in (".DS_Store", "Thumbs.db") or name.startswith("._"):
                continue
            full_p = Path(entry.path)
            try:
                info = full_p.lstat()
            except OSError as exc:
                raise BundleError("Failed reading source entry during delivery", 503) from exc
            if stat.S_ISLNK(info.st_mode) or (
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                # Exclude symlinks/junctions safely without ever traversing or including them.
                continue
            rel_inside = os.path.relpath(str(full_p), str(source_dir)).replace("\\", "/")
            safe_resolve_under_root(str(source_dir), rel_inside)
            if stat.S_ISDIR(info.st_mode):
                subdirs.append(full_p)
            elif stat.S_ISREG(info.st_mode):
                entries.append((full_p, rel_inside, regular_file_revision(full_p)))
            else:
                raise BundleError("Unsupported special file encountered during delivery", 422)
        for sd in reversed(subdirs):
            stack.append(sd)
    entries.sort(key=lambda item: item[1])
    return entries


def stage_verified_directory_zip(
    source_dir: Path,
    asset: Asset,
    version: AssetVersion | None = None,
):
    """Build a fresh verified ZIP of source_dir in private temporary storage.

    Phase 1B: Bypasses weak parent-mtime directory ZIP cache reuse, validates every
    input file revision before and after reading, and fails closed on any read error
    or concurrent modification. Caller owns the returned open BinaryIO handle.
    """
    import tempfile

    from app.services.folder_delivery import (
        BundleError,
        file_revision,
        readonly_source_opener,
        regular_file_revision,
    )

    settings = get_settings()
    cache_dir = settings.archive_cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)

    sources = _collect_verified_directory_entries(source_dir)
    comp_method = zipfile.ZIP_STORED if settings.archive_compression_level == 0 else zipfile.ZIP_DEFLATED
    comp_level = None if settings.archive_compression_level == 0 else settings.archive_compression_level
    arc_root = source_dir.name
    chunk_size = 1024 * 1024

    output = tempfile.TemporaryFile(mode="w+b", dir=cache_dir)
    try:
        with zipfile.ZipFile(
            output, "w", compression=comp_method, compresslevel=comp_level, allowZip64=True
        ) as zf:
            for full_p, rel_inside, expected in sources:
                arcname = f"{arc_root}/{rel_inside}"
                try:
                    with open(full_p, "rb", opener=readonly_source_opener) as src, zf.open(arcname, "w") as dst:
                        if file_revision(os.fstat(src.fileno())) != expected:
                            raise BundleError("Source file changed during delivery", 409)
                        remaining = expected[2]
                        while remaining > 0:
                            chunk = src.read(min(chunk_size, remaining))
                            if not chunk:
                                raise BundleError("Source file truncated during delivery", 409)
                            dst.write(chunk)
                            remaining -= len(chunk)
                        extra = src.read(1)
                        if extra:
                            raise BundleError("Source file grew during delivery", 409)
                        if file_revision(os.fstat(src.fileno())) != expected:
                            raise BundleError("Source file changed during delivery", 409)
                except BundleError:
                    raise
                except OSError as exc:
                    raise BundleError("Source file became unreadable during delivery", 503) from exc

        # Re-enumerate and verify every entry still matches before publishing bytes.
        after_sources = _collect_verified_directory_entries(source_dir)
        if [(rel, rev) for _, rel, rev in after_sources] != [(rel, rev) for _, rel, rev in sources]:
            raise BundleError("Source directory changed during delivery", 409)

        output.flush()
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise


def build_cached_zip_for_directory(
    source_dir: Path,
    asset: Asset,
    version: AssetVersion | None = None,
) -> Path:
    """Create a freshly verified ZIP of an extracted directory without reusing weak parent-mtime cache keys."""
    settings = get_settings()
    cache_dir = settings.archive_cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)

    ver_key = version.id if version else "root"
    unique_nonce = f"{time.time_ns()}"
    final_path = cache_dir / f"{asset.id}_{ver_key}_{unique_nonce}.zip"
    tmp_path = cache_dir / f".tmp_{asset.id}_{ver_key}_{unique_nonce}.zip"

    try:
        with stage_verified_directory_zip(source_dir, asset, version) as staged:
            with tmp_path.open("wb") as out:
                while True:
                    chunk = staged.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
        tmp_path.replace(final_path)
    except BaseException:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    enforce_archive_cache_limit()
    return final_path
