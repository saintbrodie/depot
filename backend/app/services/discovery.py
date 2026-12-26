"""Configurable, strictly read-only asset discovery heuristics engine."""

from __future__ import annotations

import copy
import fnmatch
import hashlib
import os
import stat
import re
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.path_guard import normalize_relative_path
from app.services.handler_contracts import (
    CoverageGap, DiscoveryRequest, DiscoveryResult, ScanCoverage, ScanExclusion, ScanStatus,
)
from app.services.descriptors import (
    DescriptorInfo,
    clean_asset_title,
    extract_ue_versions,
    is_epic_vault_manifest,
    parse_ue_descriptor,
    slugify,
)
from app.services.shortcuts import ParsedLink, parse_shortcut_file

ARCHIVE_EXTENSIONS = {".zip", ".rar", ".7z", ".tar", ".tgz", ".gz"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov"}
SHORTCUT_EXTENSIONS = {".url", ".webloc"}
DESCRIPTOR_EXTENSIONS = {".uproject", ".uplugin"}

MULTIPART_FIRST_RE = re.compile(r"^(?P<base>.+?\.(?:7z|zip|rar))\.(?P<part>001)$", re.IGNORECASE)
MULTIPART_CONT_RE = re.compile(r"^(?P<base>.+?\.(?:7z|zip|rar))\.(?P<part>\d{3})$", re.IGNORECASE)
RAR_PART_FIRST_RE = re.compile(r"^(?P<base>.+?)\.part0*1\.rar$", re.IGNORECASE)
RAR_PART_CONT_RE = re.compile(r"^(?P<base>.+?)\.part(?P<part>\d+)\.rar$", re.IGNORECASE)


def ordered_archive_parts(paths: list[str]) -> list[str]:
    """Return one contiguous series starting at part 1, or an empty list."""
    numbered: list[tuple[int, str]] = []
    series: set[tuple[str, str, bool]] = set()
    for path in paths:
        parent, _, name = path.rpartition("/")
        rar = RAR_PART_CONT_RE.fullmatch(name)
        match = rar or MULTIPART_CONT_RE.fullmatch(name)
        if match is None:
            return []
        series.add((parent, match["base"].casefold(), rar is not None))
        numbered.append((int(match["part"]), path))
    numbered.sort()
    if len(series) != 1 or [part for part, _ in numbered] != list(range(1, len(paths) + 1)):
        return []
    return [path for _, path in numbered]

UE_CONTENT_SUBDIRS = {
    "content",
    "config",
    "maps",
    "materials",
    "meshes",
    "textures",
    "blueprints",
    "animations",
    "demo",
    "demomaps",
    "audio",
    "sounds",
    "fx",
    "vfx",
    "niagara",
    "particles",
    "characters",
    "skeletalmeshes",
    "staticmeshes",
    "mesh",
    "data",
    "source",
    "binaries",
    "intermediate",
    "resources",
    "overview",
    "showcase",
    "sample",
    "samples",
    "documentation",
    "docs",
    "levels",
    "geometry",
    "props",
    "foliage",
    "landscape",
    "decals",
    "ui",
    "widgets",
    "hud",
    "shaders",
    "postprocess",
    "sequences",
    "cinematics",
    "models",
    "prefabs",
    "scenes",
    "environment",
    "environments",
    "assets",
    "thirdparty",
    "saved",
    "deriveddatacache",
    "plugins",
}

DEFAULT_RUNTIME_EXCLUDE_NAMES: tuple[str, ...] = (
    "__pycache__",
    "node_modules",
    "site-packages",
    "dist-packages",
    ".venv",
    "venv",
    ".virtualenv",
    ".git",
    ".hg",
    ".svn",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".next",
    ".nuxt",
    ".turbo",
    ".parcel-cache",
    ".gradle",
    ".cache",
)

OPTIONAL_BUILD_CACHE_EXCLUDE_NAMES: tuple[str, ...] = (
    "build",
    "dist",
    "target",
    "obj",
    "out",
    "DerivedDataCache",
    "Intermediate",
    "Saved",
)

DEFAULT_DISCOVERY_CONFIG: dict[str, Any] = {
    "ignore_names": [".DS_Store", "Thumbs.db", "desktop.ini", "__MACOSX"],
    "ignore_globs": ["._*"],
    "category_aliases": {
        "animations": "animations",
        "animation": "animations",
        "blueprints": "blueprints",
        "blueprint": "blueprints",
        "characters": "characters",
        "character": "characters",
        "drones": "vehicles",
        "environments": "environments",
        "enviroments": "environments",  # observed folder spelling
        "environment": "environments",
        "gamedev": "blueprints",
        "gui": "blueprints",
        "ui": "blueprints",
        "materials": "materials",
        "material": "materials",
        "plug-ins": "plugins",
        "plugins": "plugins",
        "plugin": "plugins",
        "polygon": "environments",
        "post process": "vfx",
        "postprocess": "vfx",
        "props": "props",
        "prop": "props",
        "textures": "textures",
        "texture": "textures",
        "unsorted": "miscellaneous",
        "vehicles": "vehicles",
        "vehicle": "vehicles",
        "vfx": "vfx",
        "fx": "vfx",
        "vigilante": "vehicles",
        "vr": "blueprints",
        "weapons": "weapons",
        "weapon": "weapons",
        "audio": "audio",
        "music": "audio",
        "sfx": "audio",
        "complete projects": "complete-projects",
    },
    # Top-level directories that are always container categories (even if they hold archives)
    "known_container_dirs": [
        "animations",
        "blueprints",
        "characters",
        "drones",
        "enviroments",
        "environments",
        "gamedev",
        "gui",
        "materials",
        "plug-ins",
        "plugins",
        "polygon",
        "post process",
        "props",
        "unsorted",
        "vehicles",
        "vfx",
        "vigilante",
        "vr",
        "weapons",
        "audio",
        "textures",
    ],
    # Maximum folder nesting depth to treat directories as containers (safety guard)
    "max_container_depth": 4,
    "compute_dir_sizes": True,
    "dir_size_timeout_sec": 2.5,
    "max_preview_depth": 2,
}


def merge_discovery_config(override: dict[str, Any] | None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_DISCOVERY_CONFIG)
    if not override:
        return cfg
    for k, v in override.items():
        if k == "category_aliases" and isinstance(v, dict):
            cfg["category_aliases"].update({ak.lower(): av for ak, av in v.items()})
        elif k in cfg:
            cfg[k] = v
    return cfg


@dataclass
class DiscoveredVersion:
    label: str
    ue_version: str | None
    package_format: str
    relative_path: str
    part_paths: list[str]
    size_bytes: int
    source_mtime: float | None
    is_primary: bool = False


@dataclass
class DiscoveredPreview:
    media_type: str  # image | video
    relative_path: str
    is_primary: bool = False


@dataclass
class DiscoveredAsset:
    relative_path: str
    title: str
    original_name: str
    slug: str
    category_slug: str
    subcategory: str | None
    package_format: str
    total_size_bytes: int
    file_count: int
    source_mtime: float | None
    content_fingerprint: str
    ue_versions: list[str] = field(default_factory=list)
    publisher: str | None = None
    description: str = ""
    technical_metadata: dict[str, Any] = field(default_factory=dict)
    versions: list[DiscoveredVersion] = field(default_factory=list)
    links: list[ParsedLink] = field(default_factory=list)
    previews: list[DiscoveredPreview] = field(default_factory=list)
    kind: str = "package"
    handler_id: str | None = None
    applications: tuple[str, ...] = ()


@dataclass
class DryRunReport:
    root_path: str
    elapsed_ms: int
    total_assets: int
    total_versions: int
    total_size_bytes: int
    category_counts: dict[str, int]
    format_counts: dict[str, int]
    links_found: int
    assets_with_links: int
    suspected_dead_links: int
    assets_with_local_previews: int
    assets_with_videos: int
    assets_with_descriptors: int
    warnings: list[str]
    sample_assets: list[dict[str, Any]]
    assets: list[DiscoveredAsset] = field(default_factory=list)
    coverage: ScanCoverage | None = None


class TraversalStopped(Exception):
    def __init__(self, status: ScanStatus):
        self.status = status


class DiscoveryTraversal:
    """Record filesystem observations for one scan, including failed or omitted paths."""

    def __init__(self, root: Path, request: DiscoveryRequest):
        self.root = root
        self.request = request
        self.started = time.monotonic()
        self.entries = 0
        self.dirs_scanned = 0
        self.assets_found = 0
        self.current_path = ""
        self.recent_items: deque[str] = deque(maxlen=8)
        self.gaps: dict[str, str] = {}
        self.exclusions: dict[str, str] = {}
        self.status = ScanStatus.COMPLETE
        self.last_cancellation_check = float("-inf")
        self._last_progress_report = float("-inf")

    def _rel_display(self, path: Path) -> str:
        try:
            rel = os.path.relpath(path, self.root).replace("\\", "/")
        except (ValueError, OSError):
            return ""
        if rel in ("", ".") or rel.startswith("../"):
            return ""
        return rel[:180]

    def note_dir(self, relative: str) -> None:
        self.dirs_scanned += 1
        self.current_path = (relative or "").replace("\\", "/")[:180]
        self.maybe_report()

    def note_asset(self, relative: str) -> None:
        self.assets_found += 1
        clean = (relative or "").replace("\\", "/")
        self.current_path = clean[:180]
        if clean:
            self.recent_items.append(clean[:140])
        self.maybe_report()

    def maybe_report(self, *, force: bool = False) -> None:
        if self.request.on_progress is None:
            return
        now = time.monotonic()
        if not force and now - self._last_progress_report < 0.5:
            return
        self._last_progress_report = now
        elapsed = max(0.01, now - self.started)
        self.request.on_progress({
            "phase": "discovering",
            "phase_label": "Discovering files",
            "current_path": self.current_path,
            "dirs_scanned": self.dirs_scanned,
            "entries_scanned": self.entries,
            "assets_found": self.assets_found,
            "excluded_count": len(self.exclusions),
            "rate_per_sec": round(self.entries / elapsed, 1),
            "rate_unit": "entries/s",
            "eta_seconds": None,
            "recent_items": list(reversed(self.recent_items)),
        })

    def check(self, path: Path, *, entry: bool = False) -> None:
        now = time.monotonic()
        if not entry or now - self.last_cancellation_check >= 0.25:
            self.last_cancellation_check = now
            if self.request.cancelled():
                self.gap(path, "cancelled")
                raise TraversalStopped(ScanStatus.CANCELLED)
        limits = self.request.limits
        if limits.timeout_seconds is not None and now - self.started > limits.timeout_seconds:
            self.gap(path, "timeout")
            raise TraversalStopped(ScanStatus.PARTIAL)
        if entry:
            self.entries += 1
            if limits.max_entries is not None and self.entries > limits.max_entries:
                self.gap(path, "entry_limit")
                raise TraversalStopped(ScanStatus.PARTIAL)
            if self.request.on_progress is not None and now - self._last_progress_report >= 0.5:
                self.current_path = self._rel_display(path)
                self.maybe_report()

    def gap(self, path: Path, reason: str) -> None:
        self.gaps.setdefault(normalize_relative_path(os.path.relpath(path, self.root)), reason)

    def exclude(self, path: Path, reason: str) -> None:
        self.exclusions.setdefault(normalize_relative_path(os.path.relpath(path, self.root)), reason)

    def coverage(self) -> ScanCoverage:
        status = self.status
        if status == ScanStatus.COMPLETE and self.gaps:
            status = ScanStatus.PARTIAL
        return ScanCoverage(
            status=status, subtree=self.request.subtree,
            gaps=tuple(CoverageGap(path, reason) for path, reason in self.gaps.items()),
            exclusions=tuple(ScanExclusion(path, reason) for path, reason in self.exclusions.items()),
        )


def _is_ignored(name: str, cfg: dict[str, Any]) -> bool:
    if name in cfg["ignore_names"]:
        return True
    for pat in cfg["ignore_globs"]:
        if fnmatch.fnmatch(name, pat):
            return True
    return False


def _is_archive_filename(name: str) -> bool:
    lower = name.lower()
    if lower.endswith(".tar.gz"):
        return True
    return Path(name).suffix.lower() in ARCHIVE_EXTENSIONS


def _archive_format(name: str) -> str:
    lower = name.lower()
    if MULTIPART_CONT_RE.match(name):
        if ".7z." in lower:
            return "multipart_7z"
        if ".zip." in lower:
            return "multipart_zip"
        return "multipart_archive"
    if RAR_PART_CONT_RE.match(name):
        return "multipart_rar"
    if lower.endswith(".tar.gz") or lower.endswith(".tgz"):
        return "tar_gz"
    ext = Path(name).suffix.lower().lstrip(".")
    return ext or "archive"


def _group_files_and_archives(
    file_entries: list[os.DirEntry],
) -> tuple[list[tuple[str, list[os.DirEntry]]], list[os.DirEntry]]:
    """Group multi-part archives together; return (archive_groups, other_files)."""
    multipart_buckets: dict[str, list[os.DirEntry]] = {}
    single_archives: list[os.DirEntry] = []
    other_files: list[os.DirEntry] = []

    for entry in sorted(file_entries, key=lambda e: e.name.lower()):
        name = entry.name
        m_mp = MULTIPART_CONT_RE.match(name)
        if m_mp:
            key = m_mp.group("base").lower()
            multipart_buckets.setdefault(key, []).append(entry)
            continue
        m_rar = RAR_PART_CONT_RE.match(name)
        if m_rar:
            key = f"{m_rar.group('base').lower()}.part.rar"
            multipart_buckets.setdefault(key, []).append(entry)
            continue
        if _is_archive_filename(name):
            single_archives.append(entry)
        else:
            other_files.append(entry)

    groups: list[tuple[str, list[os.DirEntry]]] = []
    for _key, parts in sorted(multipart_buckets.items()):
        parts_sorted = sorted(parts, key=lambda e: e.name.lower())
        groups.append((parts_sorted[0].name, parts_sorted))
    for arch in single_archives:
        groups.append((arch.name, [arch]))
    return groups, other_files


def _fast_scandir_size(
    dir_path: Path, timeout_sec: float = 2.5, traversal: DiscoveryTraversal | None = None,
) -> tuple[int, int, bool]:
    """Bounded read-only recursive size calculation so huge directories never stall scans."""
    t0 = time.monotonic()
    total_bytes = 0
    file_count = 0
    truncated = False
    stack = [str(dir_path)]

    while stack:
        if time.monotonic() - t0 > timeout_sec:
            truncated = True
            break
        cur = stack.pop()
        if traversal:
            traversal.check(Path(cur))
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if traversal:
                        traversal.check(Path(entry.path), entry=True)
                    if time.monotonic() - t0 > timeout_sec:
                        truncated = True
                        break
                    try:
                        if _unsafe_source_entry(entry):
                            if traversal:
                                traversal.exclude(Path(entry.path), "linked_or_unsafe_source")
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                            file_count += 1
                    except OSError:
                        if traversal:
                            traversal.gap(Path(entry.path), "entry_unreadable")
        except OSError:
            if traversal:
                traversal.gap(Path(cur), "directory_unreadable")
    return total_bytes, file_count, truncated


def _compute_fingerprint(rel_path: str, mtime: float | None, size: int, extra: str = "") -> str:
    h = hashlib.sha256()
    h.update(f"{rel_path}|{mtime or 0:.3f}|{size}|{extra}".encode("utf-8", errors="ignore"))
    return h.hexdigest()[:32]


def _resolve_category_and_subcat(rel_parts: list[str], cfg: dict[str, Any]) -> tuple[str, str | None]:
    if not rel_parts:
        return "miscellaneous", None
    top = rel_parts[0]
    aliases: dict[str, str] = cfg["category_aliases"]
    cat_slug = aliases.get(top.lower(), "miscellaneous")
    # If asset is nested inside e.g. Enviroments/Desert/Arid Landscape -> subcategory = "Desert"
    if len(rel_parts) >= 3:
        subcat = rel_parts[1].replace("_", " ").strip()
    elif len(rel_parts) == 2 and top.lower() in aliases and rel_parts[1].lower() not in ("",):
        # e.g. Characters/Military or Vigilante/West/archive.zip
        # Keep subcategory only if this is a container directory above asset
        subcat = None
    else:
        subcat = None
    return cat_slug, subcat


def _unsafe_source_entry(entry: os.DirEntry) -> bool:
    if entry.is_symlink() or entry.name != entry.name.strip():
        return True
    if os.name != "nt":
        return "\\" in entry.name
    return bool(
        ":" in entry.name or entry.name.rstrip(" .") != entry.name
        or entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _scan_dir_children(dir_path: Path, cfg: dict[str, Any]) -> tuple[list[os.DirEntry], list[os.DirEntry]]:
    dirs: list[os.DirEntry] = []
    files: list[os.DirEntry] = []
    traversal: DiscoveryTraversal | None = cfg.get("_traversal")
    if traversal:
        traversal.check(dir_path)
    try:
        with os.scandir(str(dir_path)) as it:
            for entry in it:
                path = Path(entry.path)
                if traversal:
                    traversal.check(path, entry=True)
                excluded = cfg.get("_exclude_source")
                if excluded is not None and excluded(path):
                    if traversal:
                        traversal.exclude(path, "excluded_by_connection")
                    continue
                if _is_ignored(entry.name, cfg):
                    if traversal:
                        traversal.exclude(path, "ignored_by_library")
                    continue
                try:
                    if _unsafe_source_entry(entry):
                        if traversal:
                            traversal.exclude(path, "linked_or_unsafe_source")
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        dirs.append(entry)
                    elif entry.is_file(follow_symlinks=False):
                        files.append(entry)
                except OSError:
                    if traversal:
                        traversal.gap(path, "entry_unreadable")
    except OSError:
        if traversal:
            traversal.gap(dir_path, "directory_unreadable")
    dirs.sort(key=lambda e: e.name.lower())
    files.sort(key=lambda e: e.name.lower())
    return dirs, files


def _looks_like_ue_payload_dir(dir_path: Path, cfg: dict[str, Any]) -> tuple[bool, DescriptorInfo | None]:
    """Quickly inspect a child directory (depth 1) to see if it's a UE content/plugin/vault payload."""
    sub_dirs, sub_files = _scan_dir_children(dir_path, cfg)
    sub_dir_names = {d.name.lower() for d in sub_dirs}
    sub_file_names = {f.name.lower() for f in sub_files}

    for f in sub_files:
        if Path(f.name).suffix.lower() in DESCRIPTOR_EXTENSIONS:
            return True, parse_ue_descriptor(Path(f.path))

    # Epic VaultCache: data/ + manifest
    if "data" in sub_dir_names and "manifest" in sub_file_names:
        manifest_entry = next(f for f in sub_files if f.name.lower() == "manifest")
        if is_epic_vault_manifest(Path(manifest_entry.path)):
            return True, DescriptorInfo(descriptor_type="vaultcache", file_name=manifest_entry.name)

    # Classic UE content subdirectories
    ue_hits = sub_dir_names & UE_CONTENT_SUBDIRS
    if len(ue_hits) >= 2:
        return True, None
    if "content" in sub_dir_names:
        return True, None

    # Check if child itself holds a .uplugin/.uproject one more level down (e.g. CityBLD/CityBLD/CityBLD/CityBLD.uplugin)
    for d in sub_dirs:
        if d.name.lower() == dir_path.name.lower() or len(sub_dirs) <= 4:
            _, deep_files = _scan_dir_children(Path(d.path), cfg)
            for df in deep_files:
                if Path(df.name).suffix.lower() in DESCRIPTOR_EXTENSIONS:
                    return True, parse_ue_descriptor(Path(df.path))

    return False, None


def _collect_local_previews(
    asset_dir: Path,
    root_path: Path,
    max_depth: int,
    cfg: dict[str, Any],
) -> list[DiscoveredPreview]:
    """Find local preview images/videos without crawling deep inside Content/."""
    previews: list[DiscoveredPreview] = []
    seen_rel: set[str] = set()

    def _walk(cur: Path, depth: int) -> None:
        if depth > max_depth:
            return
        dirs, files = _scan_dir_children(cur, cfg)
        for f in files:
            ext = Path(f.name).suffix.lower()
            rel = normalize_relative_path(os.path.relpath(f.path, str(root_path)))
            if rel in seen_rel:
                continue
            if ext in IMAGE_EXTENSIONS:
                seen_rel.add(rel)
                previews.append(DiscoveredPreview(media_type="image", relative_path=rel))
            elif ext in VIDEO_EXTENSIONS:
                seen_rel.add(rel)
                previews.append(DiscoveredPreview(media_type="video", relative_path=rel))
        for d in dirs:
            dn = d.name.lower()
            # Never crawl inside massive UE binary Content/, VaultCache data/, or AE (Footage)/ folders
            if dn in ("content", "data", "deriveddatacache", "saved", "binaries", "intermediate", "(footage)"):
                continue
            # Always check Resources/ for Icon128.png!
            _walk(Path(d.path), depth + 1)

    _walk(asset_dir, 0)

    # Prioritize cover/preview/thumbnail images over generic Icon128.png
    def _img_rank(p: DiscoveredPreview) -> tuple[int, int, str]:
        name = Path(p.relative_path).name.lower()
        if p.media_type == "video":
            return (2, 0, name)
        if any(k in name for k in ("cover", "preview", "thumb", "banner", "screenshot")):
            return (0, 0, name)
        if "icon" in name:
            return (1, 1, name)
        return (0, 1, name)

    previews.sort(key=_img_rank)
    for p in previews:
        if p.media_type == "image":
            p.is_primary = True
            break
    return previews[:20]


def _classify_directory(
    dir_path: Path,
    rel_parts: list[str],
    cfg: dict[str, Any],
) -> tuple[bool, DescriptorInfo | None, list[ParsedLink], str]:
    """Decide whether `dir_path` is a single Asset package or a container of child assets."""
    dirs, files = _scan_dir_children(dir_path, cfg)
    dir_name_lower = dir_path.name.lower()
    depth = len(rel_parts)

    # 1. Explicit root or known category container directory
    if depth == 0:
        return False, None, [], "root"
    if depth == 1 and dir_name_lower in {c.lower() for c in cfg["known_container_dirs"]}:
        return False, None, [], "known_category"

    # 2. Parse direct shortcuts and descriptors
    links: list[ParsedLink] = []
    descriptor: DescriptorInfo | None = None
    for f in files:
        ext = Path(f.name).suffix.lower()
        if ext in SHORTCUT_EXTENSIONS:
            parsed = parse_shortcut_file(Path(f.path))
            if parsed:
                links.append(parsed)
        elif ext in DESCRIPTOR_EXTENSIONS and descriptor is None:
            descriptor = parse_ue_descriptor(Path(f.path))

    # 3. Direct .uproject or .uplugin in this folder => definitely a single asset
    if descriptor is not None:
        return True, descriptor, links, "descriptor"

    dir_names = {d.name.lower() for d in dirs}
    file_names = {f.name.lower() for f in files}

    # 4. Epic VaultCache directly in this folder
    if "data" in dir_names and "manifest" in file_names:
        manifest_entry = next(f for f in files if f.name.lower() == "manifest")
        if is_epic_vault_manifest(Path(manifest_entry.path)):
            return (
                True,
                DescriptorInfo(descriptor_type="vaultcache", file_name=manifest_entry.name),
                links,
                "vaultcache",
            )

    # 5. Direct UE content structure in this folder (Content/, Maps+Materials+Meshes, etc.)
    if "content" in dir_names or len(dir_names & UE_CONTENT_SUBDIRS) >= 2:
        return True, None, links, "ue_content"

    archive_groups, _other = _group_files_and_archives(files)

    # 6. Folder has a shortcut (.url/.webloc) => almost always a single asset wrapper folder
    if links and (dirs or archive_groups):
        # Grab descriptor from inside child payload if present
        for d in dirs[:3]:
            is_pay, sub_desc = _looks_like_ue_payload_dir(Path(d.path), cfg)
            if is_pay and sub_desc is not None:
                descriptor = sub_desc
                break
        return True, descriptor, links, "shortcut_wrapper"

    # 7. Folder holds archives only (no child directories) => version-grouped single asset or container
    if archive_groups and not dirs:
        if len(archive_groups) == 1:
            return True, None, links, "single_archive_dir"
        # Compare normalized base stems (stripping version numbers like v2.6.5, UE 5.4, etc.)
        def _base_stem(name: str) -> str:
            t = clean_asset_title(name).lower()
            t = re.sub(r"\bv?\d+\.\d+(?:\.\d+)?\b", "", t)
            t = re.sub(r"\bue\b", "", t)
            return slugify(t)

        stems = {_base_stem(name) for name, _ in archive_groups}
        # Only group multiple archives into one asset when they genuinely share the same base name
        if len(stems) == 1:
            return True, None, links, "multi_version_archives"
        # Distinct archives (like Vigilante/West) => container so each archive becomes an asset!
        return False, None, links, "archive_collection"

    # 8. Folder has 1-2 child folders that look like UE payloads (e.g. CityBLD/{CityBLD, CityBLD Learning})
    if dirs and not archive_groups:
        payload_hits = 0
        for d in dirs[:4]:
            is_pay, sub_desc = _looks_like_ue_payload_dir(Path(d.path), cfg)
            if is_pay:
                payload_hits += 1
                if descriptor is None and sub_desc is not None:
                    descriptor = sub_desc
        if payload_hits >= 1 and len(dirs) <= 2:
            # Also collect shortcuts sitting one level inside the payload
            for d in dirs:
                _, sub_files = _scan_dir_children(Path(d.path), cfg)
                for sf in sub_files:
                    if Path(sf.name).suffix.lower() in SHORTCUT_EXTENSIONS:
                        parsed = parse_shortcut_file(Path(sf.path))
                        if parsed:
                            links.append(parsed)
            return True, descriptor, links, "payload_wrapper"

    # 9. Empty folder => ignore (not an asset)
    if not dirs and not files:
        return False, None, [], "empty"

    # 10. Safety depth stop
    if depth >= int(cfg.get("max_container_depth", 4)):
        return True, descriptor, links, "max_depth"

    # Otherwise recurse as container directory (e.g. Enviroments/Desert, Characters/Military)
    return False, None, [], "container"


def _build_asset_from_archive_group(
    root_path: Path,
    lead_name: str,
    parts: list[os.DirEntry],
    cfg: dict[str, Any],
) -> DiscoveredAsset:
    lead_entry = parts[0]
    rel_path = normalize_relative_path(os.path.relpath(lead_entry.path, str(root_path)))
    rel_parts = rel_path.split("/")
    cat_slug, subcat = _resolve_category_and_subcat(rel_parts, cfg)
    pkg_fmt = _archive_format(lead_name)
    total_size = 0
    latest_mtime: float | None = None
    part_rel_paths: list[str] = []
    for p in parts:
        st = p.stat(follow_symlinks=False)
        total_size += st.st_size
        if latest_mtime is None or st.st_mtime > latest_mtime:
            latest_mtime = st.st_mtime
        part_rel_paths.append(normalize_relative_path(os.path.relpath(p.path, str(root_path))))

    title = clean_asset_title(lead_name)
    ue_versions = extract_ue_versions(lead_name)
    ver_label = f"UE {', '.join(ue_versions)}" if ue_versions else pkg_fmt.upper()

    version = DiscoveredVersion(
        label=ver_label,
        ue_version=ue_versions[-1] if ue_versions else None,
        package_format=pkg_fmt,
        relative_path=rel_path,
        part_paths=part_rel_paths,
        size_bytes=total_size,
        source_mtime=latest_mtime,
        is_primary=True,
    )
    fp = _compute_fingerprint(rel_path, latest_mtime, total_size, f"parts={len(parts)}")
    return DiscoveredAsset(
        relative_path=rel_path,
        title=title,
        original_name=lead_name,
        slug=slugify(title),
        category_slug=cat_slug,
        subcategory=subcat,
        package_format=pkg_fmt,
        total_size_bytes=total_size,
        file_count=len(parts),
        source_mtime=latest_mtime,
        content_fingerprint=fp,
        ue_versions=ue_versions,
        technical_metadata={"is_multipart": len(parts) > 1, "part_count": len(parts)},
        versions=[version],
    )


def _build_asset_from_directory(
    root_path: Path,
    dir_path: Path,
    rel_parts: list[str],
    descriptor: DescriptorInfo | None,
    links: list[ParsedLink],
    reason: str,
    cfg: dict[str, Any],
    warnings: list[str],
) -> DiscoveredAsset:
    rel_path = normalize_relative_path("/".join(rel_parts))
    cat_slug, subcat = _resolve_category_and_subcat(rel_parts, cfg)
    dirs, files = _scan_dir_children(dir_path, cfg)
    archive_groups, _other = _group_files_and_archives(files)

    try:
        dir_mtime = dir_path.stat().st_mtime
    except OSError:
        if traversal := cfg.get("_traversal"):
            traversal.gap(dir_path, "directory_unreadable")
        dir_mtime = None

    versions: list[DiscoveredVersion] = []
    ue_versions_set: set[str] = set(extract_ue_versions(dir_path.name))
    total_size = 0
    file_count = len(files)
    latest_mtime = dir_mtime
    size_truncated = False

    if archive_groups and not dirs:
        # Multi-version or single-archive wrapper directory
        for lead_name, parts in archive_groups:
            p_size = 0
            p_mtime: float | None = None
            p_rels: list[str] = []
            for p in parts:
                try:
                    st = p.stat(follow_symlinks=False)
                    p_size += st.st_size
                    if p_mtime is None or st.st_mtime > p_mtime:
                        p_mtime = st.st_mtime
                except OSError:
                    if traversal := cfg.get("_traversal"):
                        traversal.gap(Path(p.path), "entry_unreadable")
                p_rels.append(normalize_relative_path(os.path.relpath(p.path, str(root_path))))
            total_size += p_size
            if p_mtime and (latest_mtime is None or p_mtime > latest_mtime):
                latest_mtime = p_mtime
            vers = extract_ue_versions(lead_name)
            ue_versions_set.update(vers)
            pkg_fmt = _archive_format(lead_name)
            versions.append(
                DiscoveredVersion(
                    label=clean_asset_title(lead_name) if not vers else f"UE {', '.join(vers)}",
                    ue_version=vers[-1] if vers else None,
                    package_format=pkg_fmt,
                    relative_path=p_rels[0],
                    part_paths=p_rels,
                    size_bytes=p_size,
                    source_mtime=p_mtime,
                )
            )
        # Mark highest UE version (or largest) as primary
        versions.sort(key=lambda v: (v.ue_version or "0.0", v.size_bytes), reverse=True)
        versions[0].is_primary = True
        pkg_format = "mixed" if len({v.package_format for v in versions}) > 1 else versions[0].package_format
    else:
        # Extracted directory (project / plugin / vaultcache / content folder)
        if cfg.get("compute_dir_sizes", True):
            total_size, file_count, size_truncated = _fast_scandir_size(
                dir_path, timeout_sec=float(cfg.get("dir_size_timeout_sec", 2.5)), traversal=cfg.get("_traversal"),
            )
            if size_truncated:
                warnings.append(f"Directory size scan timed out (estimated): {rel_path}")
                if traversal := cfg.get("_traversal"):
                    traversal.gap(dir_path, "size_scan_timeout")
        if descriptor:
            if descriptor.descriptor_type == "uproject":
                pkg_format = "uproject"
            elif descriptor.descriptor_type == "uplugin":
                pkg_format = "uplugin"
            elif descriptor.descriptor_type == "vaultcache":
                pkg_format = "vaultcache"
            else:
                pkg_format = "extracted_folder"
            if descriptor.engine_version:
                ue_versions_set.add(descriptor.engine_version)
        else:
            pkg_format = "extracted_folder"

        # Add primary extracted folder version
        vers_sorted = sorted(ue_versions_set)
        versions.append(
            DiscoveredVersion(
                label=f"Extracted Folder ({', '.join(vers_sorted)})" if vers_sorted else "Extracted Folder",
                ue_version=vers_sorted[-1] if vers_sorted else None,
                package_format=pkg_format,
                relative_path=rel_path,
                part_paths=[],
                size_bytes=total_size,
                source_mtime=latest_mtime,
                is_primary=True,
            )
        )
        # Also attach any top-level archives living alongside the extracted folder
        for lead_name, parts in archive_groups:
            p_rels = [normalize_relative_path(os.path.relpath(p.path, str(root_path))) for p in parts]
            p_size = sum(p.stat(follow_symlinks=False).st_size for p in parts if p.path)
            p_vers = extract_ue_versions(lead_name)
            ue_versions_set.update(p_vers)
            versions.append(
                DiscoveredVersion(
                    label=clean_asset_title(lead_name),
                    ue_version=p_vers[-1] if p_vers else None,
                    package_format=_archive_format(lead_name),
                    relative_path=p_rels[0],
                    part_paths=p_rels,
                    size_bytes=p_size,
                    source_mtime=latest_mtime,
                    is_primary=False,
                )
            )

    # Deduplicate links & add descriptor MarketplaceURL if present
    seen_urls = {lnk.normalized_url for lnk in links}
    if descriptor and descriptor.marketplace_url:
        from app.services.shortcuts import detect_marketplace, normalize_url

        norm_m = normalize_url(descriptor.marketplace_url)
        if norm_m and norm_m not in seen_urls:
            seen_urls.add(norm_m)
            links.append(
                ParsedLink(
                    url=descriptor.marketplace_url,
                    normalized_url=norm_m,
                    marketplace=detect_marketplace(norm_m),
                    source_file=descriptor.file_name,
                    title_hint=descriptor.friendly_name,
                )
            )

    # Local previews (images & videos)
    previews = _collect_local_previews(
        dir_path,
        root_path,
        max_depth=int(cfg.get("max_preview_depth", 2)),
        cfg=cfg,
    )

    # Determine best title, description, publisher
    title = clean_asset_title(dir_path.name)
    if descriptor and descriptor.friendly_name and len(descriptor.friendly_name) >= 3:
        title = descriptor.friendly_name
    elif links and links[0].title_hint and len(title) < 4:
        title = links[0].title_hint

    description = descriptor.description if (descriptor and descriptor.description) else ""
    publisher = descriptor.author if (descriptor and descriptor.author) else None

    tech_meta: dict[str, Any] = {
        "discovery_reason": reason,
        "size_truncated": size_truncated,
    }
    if descriptor and descriptor.raw_summary:
        tech_meta.update(descriptor.raw_summary)

    # Refine category for plugins/projects detected by descriptor when folder was ambiguous
    if cat_slug == "miscellaneous" and pkg_format == "uplugin":
        cat_slug = "plugins"
    elif cat_slug == "miscellaneous" and pkg_format == "uproject":
        cat_slug = "complete-projects"

    ue_versions = sorted(ue_versions_set)
    link_revision = hashlib.sha256("\0".join(sorted(link.normalized_url for link in links)).encode()).hexdigest()
    extra_fp = f"v={len(versions)}|l={link_revision}|p={len(previews)}|trunc={size_truncated}"
    fp = _compute_fingerprint(rel_path, latest_mtime, total_size, extra_fp)

    return DiscoveredAsset(
        relative_path=rel_path,
        title=title,
        original_name=dir_path.name,
        slug=slugify(title),
        category_slug=cat_slug,
        subcategory=subcat,
        package_format=pkg_format,
        total_size_bytes=total_size,
        file_count=file_count,
        source_mtime=latest_mtime,
        content_fingerprint=fp,
        ue_versions=ue_versions,
        publisher=publisher,
        description=description,
        technical_metadata=tech_meta,
        versions=versions,
        links=links,
        previews=previews,
    )


def discover_assets(
    root_path: str,
    config_override: dict[str, Any] | None = None,
    max_items: int | None = None,
) -> tuple[list[DiscoveredAsset], list[str]]:
    """Compatibility entry point for Unreal discovery consumers."""
    result = discover_unreal(Path(root_path), DiscoveryRequest(), config_override=config_override, max_items=max_items)
    return list(result.assets), list(result.warnings)


def discover_unreal(
    root: Path,
    request: DiscoveryRequest,
    *,
    config_override: dict[str, Any] | None = None,
    max_items: int | None = None,
    target: str | None = None,
) -> DiscoveryResult:
    """Observe Unreal boundaries and report whether absence can be reconciled."""
    cfg = merge_discovery_config(config_override)
    subtree = normalize_relative_path(request.subtree)
    scoped = root if target is not None else root / subtree
    traversal = DiscoveryTraversal(root, request)
    cfg["_traversal"] = traversal
    assets: list[DiscoveredAsset] = []
    warnings: list[str] = []

    def _walk(cur_dir: Path, rel_parts: list[str]) -> None:
        if max_items is not None and len(assets) >= max_items:
            traversal.gap(cur_dir, "sample_limit")
            return
        traversal.note_dir("/".join(rel_parts))
        dirs, files = _scan_dir_children(cur_dir, cfg)
        archive_groups, _other_files = _group_files_and_archives(files)

        # At container levels (including root), emit standalone archives / multipart archives as individual assets
        for lead_name, parts in archive_groups:
            if target is not None and "/".join([*rel_parts, lead_name]) != target:
                continue
            if max_items is not None and len(assets) >= max_items:
                traversal.gap(cur_dir, "sample_limit")
                return
            try:
                built = _build_asset_from_archive_group(root, lead_name, parts, cfg)
                assets.append(built)
                traversal.note_asset(built.relative_path)
            except OSError as exc:
                traversal.gap(cur_dir / lead_name, "archive_unreadable")
                warnings.append(f"Failed inspecting archive {lead_name}: {exc}")

        for d in dirs:
            child_rel = rel_parts + [d.name]
            child_key = "/".join(child_rel)
            if target is not None and target != child_key and not target.startswith(child_key + "/"):
                continue
            if max_items is not None and len(assets) >= max_items:
                traversal.gap(cur_dir, "sample_limit")
                return
            child_path = Path(d.path)
            try:
                is_asset, descriptor, links, reason = _classify_directory(child_path, child_rel, cfg)
            except OSError as exc:
                traversal.gap(child_path, "directory_unreadable")
                warnings.append(f"Failed inspecting directory {'/'.join(child_rel)}: {exc}")
                continue

            if reason == "empty":
                continue
            if is_asset:
                if target is not None and child_key != target:
                    traversal.exclude(child_path, "inside_other_package")
                    continue
                try:
                    built = _build_asset_from_directory(
                        root, child_path, child_rel, descriptor, links, reason, cfg, warnings
                    )
                    assets.append(built)
                    traversal.note_asset(built.relative_path)
                except OSError as exc:
                    traversal.gap(child_path, "package_unreadable")
                    warnings.append(f"Failed indexing asset {'/'.join(child_rel)}: {exc}")
            else:
                _walk(child_path, child_rel)

    try:
        _walk(scoped, subtree.split("/") if subtree and target is None else [])
        traversal.check(scoped)
    except TraversalStopped as stopped:
        traversal.status = stopped.status
    traversal.maybe_report(force=True)
    coverage = traversal.coverage()
    warnings.extend(f"{gap.reason}: {gap.relative_path or '.'}" for gap in coverage.gaps if len(warnings) < 50)
    return DiscoveryResult(tuple(assets), coverage, tuple(warnings))


def run_dry_run_discovery(
    root_path: str,
    config_override: dict[str, Any] | None = None,
    max_items: int | None = None,
    sample_limit: int = 100,
) -> DryRunReport:
    """Execute a fast read-only dry-run report without modifying the database or source library."""
    started = time.perf_counter()
    result = discover_unreal(Path(root_path), DiscoveryRequest(), config_override=config_override, max_items=max_items)
    return describe_discovery(root_path, result, started, sample_limit)


def describe_discovery(
    root_path: str, result: DiscoveryResult, started: float, sample_limit: int = 100,
) -> DryRunReport:
    assets, warnings = list(result.assets), list(result.warnings)
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    cat_counts = Counter(a.category_slug for a in assets)
    fmt_counts = Counter(a.package_format for a in assets)
    links_found = sum(len(a.links) for a in assets)
    assets_with_links = sum(1 for a in assets if a.links)
    dead_links = sum(1 for a in assets for l in a.links if l.suspected_dead)
    with_previews = sum(1 for a in assets if any(p.media_type == "image" for p in a.previews))
    with_videos = sum(1 for a in assets if any(p.media_type == "video" for p in a.previews))
    with_desc = sum(1 for a in assets if a.technical_metadata.get("descriptor_type"))

    samples = [
        {
            "title": a.title,
            "relative_path": a.relative_path,
            "category": a.category_slug,
            "subcategory": a.subcategory,
            "package_format": a.package_format,
            "total_size_bytes": a.total_size_bytes,
            "ue_versions": a.ue_versions,
            "version_count": len(a.versions),
            "link_count": len(a.links),
            "preview_count": len(a.previews),
            "publisher": a.publisher,
            "kind": a.kind,
            "applications": a.applications,
            "reason": a.technical_metadata.get("discovery_reason"),
        }
        for a in assets[:sample_limit]
    ]

    from app.services.catalog import deduplicated_storage_bytes

    return DryRunReport(
        root_path=root_path,
        elapsed_ms=elapsed_ms,
        total_assets=len(assets),
        total_versions=sum(len(a.versions) for a in assets),
        total_size_bytes=deduplicated_storage_bytes(("", a.relative_path, a.total_size_bytes) for a in assets),
        category_counts=dict(cat_counts.most_common()),
        format_counts=dict(fmt_counts.most_common()),
        links_found=links_found,
        assets_with_links=assets_with_links,
        suspected_dead_links=dead_links,
        assets_with_local_previews=with_previews,
        assets_with_videos=with_videos,
        assets_with_descriptors=with_desc,
        warnings=warnings[:50],
        sample_assets=samples,
        assets=assets,
        coverage=result.coverage,
    )
